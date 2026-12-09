from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def triggers(workflow: dict) -> dict:
    # YAML 1.1 会把未加引号的 `on` 解析成布尔 True。
    return workflow.get("on", workflow.get(True))


def test_read_wires_plan_to_deadline_and_report_to_planned_accounts():
    workflow = load("read.yml")
    assert triggers(workflow)["schedule"] == [{"cron": "7 17 * * *"}]
    assert workflow["concurrency"]["group"] == "wxread-session"
    outputs = workflow["jobs"]["plan"]["outputs"]
    for key in ("matrix", "count", "allowed", "planned_ids", "deadline_utc", "config_corrupt"):
        assert key in outputs

    read_env = workflow["jobs"]["read"]["steps"][-1]["env"]
    assert read_env["WXREAD_PLANNED_IDS"] == "${{ needs.plan.outputs.planned_ids }}"
    assert read_env["WXREAD_BATCH_DEADLINE_UTC"] == "${{ needs.plan.outputs.deadline_utc }}"
    assert read_env["WXREAD_REPORT_MODE"] == "defer"

    report = workflow["jobs"]["report"]
    assert "config_corrupt" in report["if"]
    assert report["steps"][-1]["env"]["WXREAD_PLANNED_IDS"] == "${{ needs.plan.outputs.planned_ids }}"


def test_warm_runs_hourly_and_heartbeat_is_independent():
    warm = load("warm.yml")
    assert triggers(warm)["schedule"] == [{"cron": "0 * * * *"}]
    assert warm["concurrency"]["group"] == "wxread-session"

    heartbeat = load("heartbeat.yml")
    assert triggers(heartbeat)["schedule"] == [{"cron": "*/15 * * * *"}]
    assert heartbeat["concurrency"]["group"] == "wxread-scheduler-heartbeat"
    assert heartbeat["jobs"]["heartbeat"]["steps"][-1]["run"] == "python -m wxread.worker heartbeat"
    assert heartbeat["permissions"]["contents"] == "write"