"""_planned_ids / cmd_plan / cmd_report 回归：空库 allowed=false；全账户损坏
config_corrupt=true 且 planned_ids=[]；部分损坏仍按计划账户运行；report 用
WXREAD_PLANNED_IDS 区分 not_run 与 interrupted_timeout。"""

import json

from wxread import notify, worker
from wxread.accounts import account_from_curl
from support import CURL_SAMPLE
from test_jobs import env_base


def _account(vid: str, status: str = "ok", enabled: bool = True):
    account = account_from_curl(CURL_SAMPLE.replace("wr_vid=1234567890", f"wr_vid={vid}"))
    account.status = status
    account.enabled = enabled
    return account


def _plan_values(store, env, tmp_path) -> dict:
    out = tmp_path / "github_output"
    assert worker.cmd_plan(store, {**env, "GITHUB_OUTPUT": str(out)}) == worker.EXIT_OK
    values: dict[str, str] = {}
    for line in out.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        values[key] = value
    return values


def test_plan_empty_store_is_not_allowed(store, tmp_path):
    values = _plan_values(store, env_base(), tmp_path)
    assert values["allowed"] == "false"
    assert values["config_corrupt"] == "false"
    assert json.loads(values["planned_ids"]) == []
    assert values["count"] == "0"
    assert values["deadline_utc"] == ""


def test_plan_all_accounts_corrupt_marks_config_corrupt(store, tmp_path):
    store.save_account({"id": "bad", "cookies": "not-an-object"})
    values = _plan_values(store, env_base(), tmp_path)
    assert values["allowed"] == "false"
    assert values["config_corrupt"] == "true"
    assert json.loads(values["planned_ids"]) == []


def test_plan_partial_corruption_keeps_good_accounts_planned(store, tmp_path):
    good = _account("111")
    store.save_account(good.to_dict())
    store.save_account({"id": "bad", "cookies": "not-an-object"})
    values = _plan_values(store, env_base(), tmp_path)
    assert values["allowed"] == "true"
    assert values["config_corrupt"] == "false"
    assert json.loads(values["planned_ids"]) == [good.id]
    matrix = json.loads(values["matrix"])
    assert matrix["include"][0]["account_ids"] == good.id


def test_planned_ids_prefers_env_json_list_and_deduplicates():
    accounts = [_account("111"), _account("222")]
    raw = json.dumps(["b-id", "a-id", "b-id", ""])
    assert worker._planned_ids({"WXREAD_PLANNED_IDS": raw}, accounts) == ["b-id", "a-id"]


def test_planned_ids_accepts_csv_string():
    assert worker._planned_ids({"WXREAD_PLANNED_IDS": " x, y , "}, []) == ["x", "y"]


def test_planned_ids_fallback_filters_disabled_and_needs_login():
    ok_account = _account("111")
    assert worker._planned_ids({}, [ok_account, _account("222", enabled=False), _account("333", status="needs_login")]) == [ok_account.id]


def _saved_account(store, vid: str, label: str, target: int = 6, progress=None):
    account = _account(vid)
    account.label = label
    account.target_count = target
    if progress is not None:
        account.extra["progress"] = progress
    store.save_account(account.to_dict())
    return account


def _feishu(store):
    store.save_settings({"notifications": {"enabled": True, "channels": ["feishu"], "feishu": {"webhook": "fixture"}}})


def test_report_separates_not_run_from_interrupted_timeout(store, monkeypatch):
    batch = "b-9"
    interrupted = _saved_account(store, "111", "中断号", progress={"run_id": "ghost-1", "batch_id": batch, "read_count": 3, "target_count": 6})
    idle = _saved_account(store, "222", "未跑号", progress={"run_id": "ghost-2", "batch_id": batch, "read_count": 0, "target_count": 6})
    excluded = _saved_account(store, "333", "计划外")
    _feishu(store)
    monkeypatch.setattr(notify, "send", lambda channel, cfg, title, text: notify.NotifyResult(channel, True))
    captured: dict = {}

    def render(records, accounts):
        captured["records"] = records
        captured["accounts"] = accounts
        return "title", "body"

    monkeypatch.setattr(notify, "render_daily_report", render)
    env = env_base(WXREAD_BATCH_ID=batch, WXREAD_PLANNED_IDS=json.dumps([interrupted.id, idle.id]))
    assert worker.cmd_report(store, env) == worker.EXIT_OK

    by_account = {record["account_id"]: record for record in captured["records"]}
    assert by_account[interrupted.id]["reason"] == "interrupted_timeout"
    assert by_account[interrupted.id]["exit_code"] == 2
    assert by_account[idle.id]["reason"] == "not_run"
    assert by_account[idle.id]["exit_code"] == 0
    assert excluded.id not in by_account
    assert excluded.id not in {account["id"] for account in captured["accounts"]}
    entry = store.notification_status(f"daily:{batch}:daily_report")
    assert entry and entry["status"] == "sent"
