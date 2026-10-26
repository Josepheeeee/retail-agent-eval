"""Experiment registration, budgets and single-factor contrasts. No model calls."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .schema import digest, write_json

FACTORS = ("model", "runtime", "executor", "prompt_sha256", "rubric_profile", "cleaning_profile")
LEGACY_GROUPS = ("A2", "A3", "A3_no_layer", "A3_no_evidence")
CURRENT_ARMS = ("B", "O", "N", "L", "L_NO_LOCATION", "L_SYNTHETIC", "H")
AUTOMATIC_ARMS = ("O", "N", "L", "L_NO_LOCATION", "L_SYNTHETIC")
RULER_IDS = ("J_INITIAL", "J_CLEAN", "J_PROMPT", "J_RUBRIC", "J_FINAL", "J_OVERALL")


def admission_record() -> dict:
    """Why this runtime is used. A failed check is the result, not a missing run."""
    rows = [
        {"runtime": "deepagents", "model_swappable": True, "retail_tools_only": True, "tau_executes": True,
         "admitted": True, "reason": "Open-source loop. The model, retail tool list and tau write can be held fixed."},
        {"runtime": "thin", "model_swappable": True, "retail_tools_only": True, "tau_executes": True,
         "admitted": True, "reason": "Same model and retail tools, without the DeepAgents graph."},
        {"runtime": "claude-code", "model_swappable": False, "retail_tools_only": False, "tau_executes": False,
         "admitted": False, "reason": "Claude Code keeps its own model and file/shell actions, and it executes those actions itself. It cannot hand a retail write to tau."},
        {"runtime": "vendor-agent-sdk", "model_swappable": False, "retail_tools_only": False, "tau_executes": False,
         "admitted": False, "reason": "A vendor agent product that binds its own model or executes tools inside the product fails admission. No official reward is computed for it."},
    ]
    return {"checked_utc": datetime.now(timezone.utc).isoformat(), "runtimes": rows,
            "pass_rate_runtimes": [row["runtime"] for row in rows if row["admitted"]]}


def factor_diff(left: dict, right: dict) -> list[str]:
    return [key for key in FACTORS if left.get(key) != right.get(key)]


def assert_arm_contrast(arm_a: list[dict], arm_b: list[dict]) -> list[str]:
    if not arm_a or not arm_b:
        raise ValueError("each arm needs a run")
    for name, arm in (("A", arm_a), ("B", arm_b)):
        for manifest in arm:
            if "factors" not in manifest:
                raise ValueError("comparison requires a factor record")
        for manifest in arm[1:]:
            if factor_diff(arm[0]["factors"], manifest["factors"]):
                raise ValueError(f"arm {name} is not one method")
    changed = factor_diff(arm_a[0]["factors"], arm_b[0]["factors"])
    if len(changed) > 1:
        raise ValueError("comparison changes more than one factor: " + ", ".join(changed))
    return changed


def plan_body(cfg: dict, splits: dict) -> dict:
    train, dev, test = (len(splits[name]) for name in ("train", "dev", "test"))
    per_arm = dev + 3 * (10 + dev)
    return {"seeds": list(cfg["optimization_seeds"]), "trial_seeds": list(cfg["trial_seeds"]),
            "rounds": 3, "train_tasks_per_round": 10, "dev_tasks": dev, "train_tasks": train, "test_tasks": test,
            "ruler": list(RULER_IDS), "agent_arms": list(CURRENT_ARMS), "automatic_arms": list(AUTOMATIC_ARMS),
            "legacy_groups": list(LEGACY_GROUPS), "task_slots_per_automatic_arm": per_arm,
            "hard_cap": cfg["max_metric_calls"], "note": "GEPA groups stay callable as legacy and are not a current comparison."}


def init_campaign(cfg: dict, splits: dict, output: Path, snapshots: dict[str, str]) -> Path:
    if output.exists():
        raise ValueError("campaign directory already exists")
    output.mkdir(parents=True)
    plan = plan_body(cfg, splits)
    write_json(output / "campaign.json", {"created_utc": datetime.now(timezone.utc).isoformat(),
                                          "config_sha256": digest(cfg), "plan": plan})
    write_json(output / "plan.json", plan)
    write_json(output / "baseline.lock.json", {"snapshots": snapshots, "snapshot_sha256": digest(snapshots)})
    (output / "run_index.jsonl").write_text("", encoding="utf-8")
    (output / "budget_ledger.jsonl").write_text("", encoding="utf-8")
    return output


def reserve_budget(cfg: dict, ledger: list[dict], planned: int) -> dict:
    limit = int(cfg.get("budget", {}).get("max_task_runs") or 0)
    spent = sum(int(row.get("planned", 0)) for row in ledger)
    if limit and spent + planned > limit:
        raise ValueError(f"registered budget exceeded: {spent + planned} > {limit} task runs")
    return {"planned": planned, "spent_before": spent, "limit": limit}


def matrix_plan(has_prompt_snapshot: bool, has_rubric_snapshot: bool) -> list[dict]:
    rows = [
        {"id": "J_INITIAL", "cleaning": "C0", "profile": "layered", "prompt": "judge", "rubric": "work"},
        {"id": "J_CLEAN", "cleaning": "C1", "profile": "layered", "prompt": "judge", "rubric": "work"},
        {"id": "J_OVERALL", "cleaning": "C1", "profile": "overall-only", "prompt": "overall", "rubric": "work"},
    ]
    if has_prompt_snapshot:
        rows.append({"id": "J_PROMPT", "cleaning": "C1", "profile": "layered", "prompt": "snapshot", "rubric": "work"})
    if has_rubric_snapshot:
        rows.append({"id": "J_RUBRIC", "cleaning": "C1", "profile": "layered", "prompt": "judge", "rubric": "snapshot"})
    if has_prompt_snapshot and has_rubric_snapshot:
        rows.append({"id": "J_FINAL", "cleaning": "C1", "profile": "layered", "prompt": "snapshot", "rubric": "snapshot"})
    return rows


def freeze_campaign(path: Path) -> Path:
    campaign = path / "campaign.json"
    baseline = path / "baseline.lock.json"
    plan = path / "plan.json"
    if not campaign.exists() or not baseline.exists() or not plan.exists():
        raise ValueError("freeze requires campaign, baseline and plan files")
    target = path / "campaign.lock.json"
    if target.exists():
        raise ValueError("campaign already frozen")
    write_json(target, {"frozen_utc": datetime.now(timezone.utc).isoformat(),
                        "campaign_sha256": digest(campaign.read_text(encoding="utf-8")),
                        "baseline_sha256": digest(baseline.read_text(encoding="utf-8")),
                        "plan_sha256": digest(plan.read_text(encoding="utf-8"))})
    return target
