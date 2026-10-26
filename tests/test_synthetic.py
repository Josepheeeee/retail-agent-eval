from __future__ import annotations

import json

from retail_eval.synthetic import paired_drafts, screen_draft, screen_file


def test_question_answer_drafts_fail_the_end_state_check(tmp_path):
    executable, qa = paired_drafts("parent-1", "Cancel order A", ["cancel_pending_order"], {"order": "cancelled"})
    train = {"parent-1"}
    accepted = screen_draft(executable, train, executor=lambda draft: draft["end_state"]["order"] == "cancelled")
    rejected = screen_draft(qa, train, executor=lambda draft: True)
    assert accepted["accepted"] and accepted["reason"] == "end_state_reached"
    assert not rejected["accepted"] and rejected["reason"] == "no_executable_end_state"
    outside = screen_draft(executable, {"other"}, executor=lambda draft: True)
    assert outside["reason"] == "parent_not_in_train"
    from retail_eval.schema import digest
    signature = digest({"end_state": executable["end_state"], "tools": executable["tools"]})
    duplicate = screen_draft(executable, train, parent_signature=signature)
    assert duplicate["reason"] == "same_end_state_as_parent"
    missed = screen_draft({**executable, "end_state": {"order": "open"}}, train,
                          executor=lambda draft: False)
    assert missed["reason"] == "end_state_not_reached"
    path = tmp_path / "drafts.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in (executable, qa)), encoding="utf-8")
    summary = screen_file(path, train, tmp_path / "screen.jsonl", executor=lambda draft: True)
    assert summary == {"drafts": 2, "accepted": 1, "rejected": 1}
