"""最小回归：jobs batch deadline 的 late_start 记录，与通知 ledger 同批次日报
只发一次、failed 可重发。全部使用内存后端，不依赖真实网络。"""

from wxread import notify, worker
from wxread.accounts import account_from_curl
from wxread.jobs import LATE_MARGIN_SECONDS, JobRunner
from support import CURL_SAMPLE
from test_jobs import env_base, make_store
from test_reader import FakeTransport, ok


def test_late_start_records_without_requests_and_batch_continues():
    _backend, store = make_store(env_base())
    account = account_from_curl(CURL_SAMPLE, label="迟启动账户")
    account.target_count = 6
    transport = FakeTransport([ok()])
    # margin = pace*2 + 120 = 130；剩余 129 < 130 → 不发请求，只落 late_start
    late_runner = JobRunner(store, transport_factory=lambda: transport, clock=lambda: 1000.0,
                            pace=5.0, batch_deadline=1129.0, sleep=lambda _s: None)
    assert late_runner._late_margin() == 5.0 * 2 + LATE_MARGIN_SECONDS == 130.0
    assert late_runner.run([account]) == []
    assert transport.calls == []

    # 同一批次放宽截止（剩余 130 == margin）后账户照常执行，批次继续
    transport.calls.clear()
    runner = JobRunner(store, transport_factory=lambda: transport, clock=lambda: 1000.0,
                       pace=5.0, batch_deadline=1130.0, sleep=lambda _s: None)
    records = runner.run([account])
    assert len(records) == 1
    assert records[0]["account_id"] == account.id
    assert records[0]["read_count"] == account.target_count
    assert transport.calls

    runs = store.recent_runs(limit=50)
    late = [record for record in runs if record.get("reason") == "late_start"]
    assert len(late) == 1
    assert late[0]["account_id"] == account.id
    assert late[0]["level"] == "L1"
    assert late[0]["exit_code"] == 0
    assert late[0]["read_count"] == 0
    assert late[0]["target_count"] == account.target_count
    assert late[0]["remaining_seconds"] == round(1129.0 - 1000.0, 1)
    executed = [record for record in runs if record.get("reason") != "late_start"]
    assert len(executed) == 1
    assert executed[0]["account_id"] == account.id


def test_daily_summary_ledger_sends_once_per_batch_and_retries_after_failure(monkeypatch):
    _backend, store = make_store(env_base(WXREAD_BATCH_ID="b-ledger"))
    store.save_settings({"notifications": {"enabled": True, "channels": ["feishu"], "feishu": {"webhook": "fixture"}}})
    sent: list[tuple[str, str]] = []

    def dispatch(settings, title, text, channels=None):
        sent.append((title, text))
        return [notify.NotifyResult("feishu", True)]

    monkeypatch.setattr(notify, "dispatch", dispatch)
    key = worker._daily_report_ledger_key("b-ledger")
    env = env_base(WXREAD_BATCH_ID="b-ledger")

    assert worker._send_daily_summary(store, env, [], []) == "sent"
    assert len(sent) == 1
    assert store.notification_status(key)["status"] == "sent"

    # 同批次再次汇总：ledger 已 sent，直接跳过，不再发送
    assert worker._send_daily_summary(store, env, [], []) == "sent"
    assert len(sent) == 1

    # 上次发送标记为 failed 后允许重发
    store.record_notification(key, "failed", batch_id="b-ledger", detail="timeout")
    assert worker._send_daily_summary(store, env, [], []) == "sent"
    assert len(sent) == 2
    assert store.notification_status(key)["status"] == "sent"
