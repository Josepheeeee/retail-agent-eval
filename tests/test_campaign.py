from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from retail_eval.agent import _execute_locally, run_tau_task
from retail_eval.campaign import (admission_record, assert_arm_contrast, freeze_campaign,
                                  init_campaign, matrix_plan, plan_body, reserve_budget)
from retail_eval.data import clean_trace, derived_variant
from retail_eval.optimize import render_revision, revise_rounds
from retail_eval.report import arm_phenomena
from retail_eval.run import cli_parser, config_at, execute
from retail_eval.schema import Grade, LayerGrade, Trace, digest, read_jsonl, validate_grade


def _factors(**updates):
    base = {"model": "m", "runtime": "deepagents", "executor": "tau", "prompt_sha256": "p",
            "rubric_profile": "layered", "cleaning_profile": "C0"}
    base.update(updates)
    return base


def test_claude_code_and_vendor_products_fail_admission():
    record = admission_record()
    by_name = {row["runtime"]: row for row in record["runtimes"]}
    assert by_name["deepagents"]["admitted"] and by_name["thin"]["admitted"]
    assert not by_name["claude-code"]["admitted"]
    assert not by_name["claude-code"]["tau_executes"]
    assert not by_name["vendor-agent-sdk"]["admitted"]
    assert record["pass_rate_runtimes"] == ["deepagents", "thin"]


def test_compare_rejects_more_than_one_factor(tmp_path):
    changed = assert_arm_contrast([{"factors": _factors()}], [{"factors": _factors(runtime="thin")}])
    assert changed == ["runtime"]
    with pytest.raises(ValueError, match="more than one factor"):
        assert_arm_contrast([{"factors": _factors()}], [{"factors": _factors(runtime="thin", model="other")}])
    left, right = tmp_path / "left", tmp_path / "right"
    for path, factors in ((left, _factors()), (right, _factors(runtime="thin", cleaning_profile="C1"))):
        path.mkdir()
        (path / "manifest.json").write_text(json.dumps({
            "status": "complete", "benchmark_complete": True, "split": "test", "factors": factors,
            "config": {}, "hashes": {}, "endpoints": {}, "source_hashes": {}, "packages": {}}), encoding="utf-8")
    args = cli_parser().parse_args(["compare", "--a", str(left), "--b", str(right)])
    with pytest.raises(ValueError, match="more than one factor"):
        execute(args, config_at(), {})


def test_campaign_plan_init_budget_and_freeze(tmp_path):
    cfg = config_at()
    splits = {"train": ["a"], "dev": ["b"], "test": ["c"]}
    body = plan_body(cfg, splits)
    assert body["task_slots_per_automatic_arm"] == 1 + 3 * (10 + 1)
    assert "A2" in body["legacy_groups"] and "A2" not in body["agent_arms"]
    path = init_campaign(cfg, splits, tmp_path / "camp", {"agent.md": "start"})
    assert (path / "baseline.lock.json").exists()
    with pytest.raises(ValueError, match="budget"):
        reserve_budget({"budget": {"max_task_runs": 2}}, [{"planned": 2}], 1)
    freeze_campaign(path)
    with pytest.raises(ValueError, match="already frozen"):
        freeze_campaign(path)
    assert [row["id"] for row in matrix_plan(False, False)] == ["J_INITIAL", "J_CLEAN", "J_OVERALL"]
    assert "J_FINAL" in {row["id"] for row in matrix_plan(True, True)}


def test_drop_failed_calls_hides_the_failure_and_keeps_event_ids():
    trace = Trace.model_validate(read_jsonl(Path(__file__).parents[1] / "data/fixtures/traces.jsonl")[0])
    trace.events[2].content = '{"status":"error","message":"rejected"}'
    kept = clean_trace(trace, "C0")
    assert any(event.id == "e2" for event in kept.events)
    dropped = clean_trace(trace, "drop-failed-calls")
    assert "e2" not in {event.id for event in dropped.events}
    assert dropped.metadata["cleaning"]["dropped_failed_calls"] == ["e2"]
    assert {event.id for event in dropped.events if event.id != "e2"} <= {event.id for event in trace.events}


def test_open_layers_allow_a_later_pass_and_overall_records_missing_ids():
    trace = Trace.model_validate(read_jsonl(Path(__file__).parents[1] / "data/fixtures/traces.jsonl")[0])
    layers = {name: LayerGrade(status="pass", rule="r", reason="ok") for name in ("CTX", "OOSR", "OOC", "TCC", "CNT", "RED")}
    layers["CTX"] = LayerGrade(status="fail", rule="r", reason="missing", evidence=["e0"])
    layers["CNT"] = LayerGrade(status="pass", rule="r", reason="later")
    grade = Grade(trace_id=trace.trace_id, judge_version="v", profile="funnel-off", overall="fail",
                  layers=layers, error_type="unclassified", attribution_uncertainty="high")
    with pytest.raises(ValueError, match="insufficient evidence"):
        validate_grade(grade, trace)
    layers["CTX"] = LayerGrade(status="abstain", rule="r", reason="thin")
    grade.layers = layers
    grade.overall = "abstain"
    validate_grade(grade, trace)
    assert arm_phenomena([grade])["pass_after_earlier_fail"] == 0
    layers["TCC"] = LayerGrade(status="fail", rule="r", reason="wrote", evidence=["e1"])
    layers["CNT"] = LayerGrade(status="pass", rule="r", reason="later")
    grade.layers = layers
    grade.overall = "fail"
    grade.error_type = "unconfirmed_write"
    validate_grade(grade, trace)
    assert arm_phenomena([grade])["pass_after_earlier_fail"] == 1
    blocked = grade.model_copy(deep=True)
    blocked.layers["CNT"] = LayerGrade(status="blocked", rule="r", reason="stopped")
    with pytest.raises(ValueError, match="cannot be blocked"):
        validate_grade(blocked, trace)
    overall = Grade(trace_id=trace.trace_id, judge_version="v", profile="overall-only", overall="pass",
                    cited_evidence=["not-an-event"])
    validate_grade(overall, trace)
    assert overall.unsupported_evidence == ["not-an-event"]
    overall.overall = "abstain"
    with pytest.raises(ValueError, match="cannot abstain"):
        validate_grade(overall, trace)


def test_revision_renders_share_facts_until_locations_are_removed():
    diagnosis = {"overall": "fail", "official_reward": 0, "cause": "agent", "location": "agent.md",
                 "earliest": "e1", "recommendation": "state the tool result",
                 "facts": [{"layer": "CNT", "status": "fail", "rule": "ground claims", "reason": "said arrived",
                            "evidence": ["e1"]}]}
    natural, layered = render_revision(diagnosis, "N"), render_revision(diagnosis, "L")
    assert "ground claims" in natural["prose"] and layered["facts"][0]["evidence"] == ["e1"]
    assert "evidence" not in render_revision(diagnosis, "L_NO_LOCATION")["facts"][0]
    leaked = {**diagnosis, "recommendation": "see e1"}
    with pytest.raises(ValueError, match="location leakage"):
        render_revision(leaked, "L_NO_LOCATION")
    saved = revise_rounds("start", [{"task_id": "t", "split": "train", "diagnosis": diagnosis}], "O", 42,
                          lambda current, rendered, round_id: current + f"\nround {round_id}")
    assert len(saved) == 3 and saved[-1]["prompt"].count("round") == 3


def test_pressure_variants_stay_on_train_and_double_execution_is_local():
    trace = Trace.model_validate(read_jsonl(Path(__file__).parents[1] / "data/fixtures/traces.jsonl")[2])
    train = trace.model_copy(update={"source": "live", "split": "train", "task_id": "parent"})
    variant = derived_variant(train, "missing_evidence")
    assert variant.source == "derived" and variant.metadata["removed_event"]
    with pytest.raises(ValueError, match="train"):
        derived_variant(trace.model_copy(update={"split": "dev", "source": "live"}), "stale_turn")

    class Env:
        def __init__(self):
            self.calls = []
        def use_tool(self, tool_name, **kwargs):
            self.calls.append((tool_name, kwargs))
    env = Env()
    holder = {"environment": env, "local_calls": []}
    _execute_locally(holder, [SimpleNamespace(name="refund", arguments={"order_id": "F1"})])
    assert env.calls == [("refund", {"order_id": "F1"})]
    assert holder["local_calls"][0]["name"] == "refund"
    with pytest.raises(ValueError, match="double execution"):
        run_tau_task(Path("missing"), "t", "dev", "p", "g", 0, 1, {}, executor="both")


def test_thin_loop_exposes_only_retail_tools_and_lets_tau_execute():
    pytest.importorskip("langchain_openai")
    ref = Path(__file__).parents[1] / "external/tau-bench"
    if not ref.exists():
        pytest.skip("fetch tau reference")
    from retail_eval.agent import load_tau, make_thin_agent_class
    from retail_eval.judge import ModelEndpoint
    load_tau(ref)
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage
    from pydantic import PrivateAttr
    from tau2.data_model.message import ToolMessage, UserMessage
    from tau2.domains.retail.environment import get_environment
    env = get_environment()
    uid = next(iter(env.tools.db.users))

    class Scripted(FakeMessagesListChatModel):
        _names: list = PrivateAttr(default_factory=list)
        def bind_tools(self, tools, **kwargs):
            self._names.append([t.get("function", {}).get("name", t.get("name")) if isinstance(t, dict) else t.name for t in tools])
            return self

    def factory(**kwargs):
        return Scripted(responses=[AIMessage(content="", tool_calls=[{"id": "c1", "name": "get_user_details", "args": {"user_id": uid}}]),
                                   AIMessage(content="I found your account.")])

    cls = make_thin_agent_class("retail prompt", ModelEndpoint("agent", "scripted", "http://localhost/v1", "dummy"), config_at(), factory)
    agent = cls(env.get_tools(), env.get_policy())
    state = agent.get_init_state()
    message, state = agent.generate_next_message(UserMessage(role="user", content="Find my account " + uid), state)
    assert message.tool_calls[0].name == "get_user_details"
    result = env.use_tool("get_user_details", user_id=uid)
    result_text = result.model_dump_json() if hasattr(result, "model_dump_json") else json.dumps(result)
    response, _ = agent.generate_next_message(ToolMessage(role="tool", id="c1", content=result_text), state)
    assert response.content == "I found your account."
    assert all(set(names) <= {t.name for t in env.get_tools()} for names in agent.model._names)
    assert not any(name in {"read_file", "write_file", "task", "execute", "write_todos"} for names in agent.model._names for name in names)


def test_prompt_hash_stable():
    assert digest("same") == digest("same")
