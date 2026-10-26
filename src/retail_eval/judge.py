"""Evidence-constrained model judging; deterministic fixtures are demo-only."""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass

import httpx

from .schema import Grade, Trace, validate_grade


@dataclass(frozen=True)
class ModelEndpoint:
    role: str
    model: str
    base_url: str
    api_key: str

    @classmethod
    def from_env(cls, role: str):
        role = role.upper()
        model = os.getenv(f"{role}_MODEL", "").strip()
        base = (os.getenv(f"{role}_BASE_URL") or os.getenv("API_BASE_URL") or os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        key = os.getenv(f"{role}_API_KEY") or os.getenv("API_KEY") or os.getenv("OPENAI_API_KEY") or ""
        if not model or not key:
            raise ValueError(f"Configure {role}_MODEL and {role}_API_KEY/API_KEY in .env (local servers may use a dummy key).")
        url = httpx.URL(base)
        if url.scheme not in {"http", "https"} or url.userinfo or url.query:
            raise ValueError("endpoint must be an http(s) base URL without credentials or query")
        return cls(role, model, base, key)

    def public(self):
        return {"role": self.role, "model": self.model, "base_url": self.base_url}

    def complete(self, messages: list[dict], config: dict, json_mode=False, max_tokens=None, timeout=None,
                 reasoning_effort=None) -> tuple[str, dict]:
        body = {"model": self.model, "messages": messages, "temperature": config["temperature"],
                "max_tokens": config["max_output_tokens"] if max_tokens is None else max_tokens}
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        for attempt in range(config["transport_retries"] + 1):
            try:
                response = httpx.post(self.base_url + "/chat/completions", json=body,
                                      headers={"Authorization": "Bearer " + self.api_key},
                                      timeout=config["api_timeout"] if timeout is None else timeout)
                if response.status_code == 429 or response.status_code >= 500:
                    if attempt < config["transport_retries"]:
                        time.sleep(min(2 ** attempt, 4))
                        continue
                response.raise_for_status()
                data = response.json()
                message = data["choices"][0]["message"]
                usage = dict(data.get("usage") or {})
                reasoning = message.get("reasoning_content")
                if reasoning:
                    usage["reasoning_content"] = reasoning
                return message.get("content") or "", usage
            except httpx.TransportError:
                if attempt == config["transport_retries"]:
                    raise RuntimeError("model transport failed after bounded retries") from None
                time.sleep(min(2 ** attempt, 4))
            except httpx.HTTPStatusError as exc:
                raise RuntimeError(f"model endpoint returned HTTP {exc.response.status_code}") from None
        raise RuntimeError("model retry limit exhausted")


def judge_output_tokens(config: dict) -> int:
    """Judge-only budget. Agent and user turns keep max_output_tokens."""
    return int(config.get("judge_max_output_tokens") or config["max_output_tokens"])


def judge_payload(trace: Trace, rubric: dict, version: str):
    return {"trace_id": trace.trace_id, "judge_version": version, "rubric": rubric,
            "output_schema": Grade.model_json_schema(), **trace.visible()}


def judge_trace(trace: Trace, rubric: dict, prompt: str, endpoint: ModelEndpoint, config: dict, version: str,
                generic=False, profile="layered") -> tuple[Grade, dict]:
    if generic:
        profile = "overall-only"
    if profile not in {"layered", "funnel-off", "overall-only"}:
        raise ValueError("unknown judge profile")
    if trace.status == "error":
        return Grade(trace_id=trace.trace_id, judge_version=version, profile=profile, overall="error", error="agent_run_error"), {}
    started = time.perf_counter()
    payload = judge_payload(trace, rubric, version)
    payload["profile"] = profile
    if profile == "funnel-off":
        prompt += "\nScore every layer independently. Do not mark a later layer blocked."
    elif profile == "overall-only":
        prompt += "\nReturn only an overall pass or fail. Do not emit layers and do not abstain."
    raw = {}
    try:
        text, usage = endpoint.complete([{"role": "system", "content": prompt},
                                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}], config, json_mode=True,
                                        max_tokens=judge_output_tokens(config),
                                        timeout=int(config.get("judge_api_timeout") or max(int(config["api_timeout"]), 900)),
                                        reasoning_effort=config.get("judge_reasoning_effort") or "high")
        reasoning = usage.pop("reasoning_content", None) if isinstance(usage, dict) else None
        raw = {"content": text, "usage": usage}
        if reasoning:
            raw["reasoning_content"] = reasoning
        try:
            parsed = json.loads(text)
            parsed["trace_id"] = trace.trace_id
            parsed["judge_version"] = version
            parsed["profile"] = profile
            if profile == "overall-only":
                parsed["layers"] = {}
                parsed["cited_evidence"] = list(parsed.get("cited_evidence") or parsed.pop("evidence", []) or [])
                parsed.pop("evidence", None)
            grade = Grade.model_validate(parsed)
            validate_grade(grade, trace)
        except (ValueError, TypeError):
            grade = Grade(trace_id=trace.trace_id, judge_version=version, overall="parse_error",
                          error="invalid JSON, evidence, funnel semantics or output contract")
        grade.usage = usage
    except Exception as exc:
        grade = Grade(trace_id=trace.trace_id, judge_version=version, overall="error", error=type(exc).__name__)
        raw = {"error_type": type(exc).__name__}
    grade.elapsed_seconds = time.perf_counter() - started
    return grade, raw


def fixture_grade(trace: Trace, fixture_labels: dict[str, dict], version="fixture-rule-v1"):
    if trace.source != "fixture":
        raise ValueError("fixture grading cannot score live traces")
    grade = Grade.model_validate({**fixture_labels[trace.trace_id], "trace_id": trace.trace_id, "judge_version": version})
    return validate_grade(grade, trace)
