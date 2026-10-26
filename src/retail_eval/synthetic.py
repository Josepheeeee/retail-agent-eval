"""Train-parent task drafts and the screen that keeps only executable ones."""
from __future__ import annotations

import json
from pathlib import Path

from .schema import digest, write_jsonl

REQUIRED = ("user_request", "initial_state", "tools", "end_state")


def paired_drafts(parent_task_id: str, user_request: str, tools: list[str], end_state: dict) -> list[dict]:
    shared = {"parent_task_id": parent_task_id, "user_request": user_request, "draft_sha256": digest(user_request)}
    executable = {**shared, "kind": "executable", "initial_state": {"orders": []}, "tools": list(tools),
                  "end_state": end_state, "reference_actions": []}
    qa = {**shared, "kind": "qa", "reference_reply": "The order has been updated."}
    return [executable, qa]


def screen_draft(draft: dict, train_ids: set[str], executor=None, parent_signature: str | None = None) -> dict:
    parent = draft.get("parent_task_id")
    record = {"parent_task_id": parent, "kind": draft.get("kind"), "draft_sha256": digest(draft), "accepted": False}
    if parent not in train_ids:
        record["reason"] = "parent_not_in_train"
        return record
    if draft.get("kind") == "qa":
        record["reason"] = "no_executable_end_state"
        return record
    if draft.get("kind") != "executable":
        record["reason"] = "unknown_kind"
        return record
    missing = [field for field in REQUIRED if field not in draft]
    if missing:
        record["reason"] = "missing:" + ",".join(missing)
        return record
    signature = digest({"end_state": draft["end_state"], "tools": draft["tools"]})
    if parent_signature is not None and signature == parent_signature:
        record["reason"] = "same_end_state_as_parent"
        return record
    if executor is not None:
        reached = executor(draft)
        if reached is not True:
            record["reason"] = "end_state_not_reached"
            return record
    record["accepted"] = True
    record["reason"] = "structural" if executor is None else "end_state_reached"
    return record


def screen_file(path: Path, train_ids: set[str], output: Path, executor=None) -> dict:
    drafts = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = [screen_draft(draft, train_ids, executor) for draft in drafts]
    write_jsonl(output, rows)
    return {"drafts": len(rows), "accepted": sum(row["accepted"] for row in rows),
            "rejected": sum(not row["accepted"] for row in rows)}
