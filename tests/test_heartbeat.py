"""cmd_heartbeat 回归：近期 scheduler 心跳跳过并返回 0；超 600 秒写入
scheduler.at/run_id/source/batch_id；状态写入失败返回非零；read_stall 检查
异常不影响心跳退出码。全部使用内存后端，不依赖真实网络。"""

from datetime import datetime, timedelta, timezone

from support import MemoryContents
from test_jobs import env_base
from wxread import worker
from wxread.state import StateError, StateStore, StateWriteError

NOW = datetime.now(timezone.utc)
STALE_AT = (NOW - timedelta(hours=20)).isoformat()


def _health(store) -> dict:
    return store.load_health() or {}


def test_recent_scheduler_heartbeat_skips_write(store):
    recent = (NOW - timedelta(minutes=5)).isoformat()
    store.save_heartbeat("scheduler", at=recent, run_id="r-old", source="github-actions", batch_id="b-old")
    before = store.load_health()
    commits = len(store.backend.commits)
    assert worker.cmd_heartbeat(store, env_base(GITHUB_RUN_ID="r-new")) == worker.EXIT_OK
    # 距上次写入不足 600 秒：不写健康文件、不产生新提交
    assert store.load_health() == before
    assert len(store.backend.commits) == commits


def test_stale_scheduler_heartbeat_writes_run_source_and_batch(store):
    store.save_heartbeat("scheduler", at=STALE_AT, run_id="r-old", batch_id="b-old")
    assert worker.cmd_heartbeat(store, env_base(GITHUB_RUN_ID="r-42", WXREAD_BATCH_ID="b-42")) == worker.EXIT_OK
    entry = _health(store)["scheduler"]
    assert entry["run_id"] == "r-42"
    assert entry["source"] == "github-actions"
    assert entry["batch_id"] == "b-42"
    written = datetime.fromisoformat(entry["at"].replace("Z", "+00:00"))
    assert (datetime.now(timezone.utc) - written).total_seconds() < 60
    assert entry["at"] != STALE_AT


def test_scheduler_batch_id_falls_back_to_run_id(store):
    store.save_heartbeat("scheduler", at=STALE_AT)
    assert worker.cmd_heartbeat(store, env_base(GITHUB_RUN_ID="r-7")) == worker.EXIT_OK
    assert _health(store)["scheduler"]["batch_id"] == "r-7"


def test_corrupt_scheduler_at_is_rewritten(store):
    store.save_heartbeat("scheduler", at="garbage-not-a-date", run_id="r-old")
    assert worker.cmd_heartbeat(store, env_base(GITHUB_RUN_ID="r-8")) == worker.EXIT_OK
    entry = _health(store)["scheduler"]
    assert entry["at"] != "garbage-not-a-date"
    assert entry["run_id"] == "r-8"


def test_state_write_failure_returns_nonzero(monkeypatch):
    store = StateStore(MemoryContents(), b"k" * 32, owner_repo="owner/repo", key_version=1)

    def fail(*args, **kwargs):
        raise StateWriteError("state write failed")

    monkeypatch.setattr(store, "save_heartbeat", fail)
    monkeypatch.setattr(worker, "build_store", lambda env: store)
    code = worker.main(["heartbeat"], env={"GITHUB_REPOSITORY": "owner/repo", "GITHUB_TOKEN": "t"})
    assert code != worker.EXIT_OK


def test_health_read_failure_still_writes_heartbeat(store, monkeypatch):
    def fail(*args, **kwargs):
        raise StateError("health read failed")

    monkeypatch.setattr(store, "load_health", fail)
    assert worker.cmd_heartbeat(store, env_base(GITHUB_RUN_ID="r-9")) == worker.EXIT_OK
    assert "health.enc.json" in store.backend.files


def test_read_stall_check_exception_does_not_change_exit_code(store, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("stall check failed")

    monkeypatch.setattr(worker, "_read_stall_alert", boom)
    store.save_heartbeat("scheduler", at=STALE_AT)
    assert worker.cmd_heartbeat(store, env_base()) == worker.EXIT_OK
    assert _health(store)["scheduler"]["at"] != STALE_AT
