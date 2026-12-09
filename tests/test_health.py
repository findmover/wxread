"""wxread.health 判定逻辑测试：缺 read、read 超 26h、read 恢复、warm 超 3h、
无启用账户、非法时间字符串。全部为纯函数调用，注入 now，不依赖真实时钟。"""

from datetime import datetime, timedelta, timezone

from wxread.health import (
    WARM_THRESHOLD_HOURS,
    READ_THRESHOLD_HOURS,
    STATUS_MISSING,
    STATUS_OK,
    STATUS_STALE,
    evaluate_health,
)

NOW = datetime(2026, 12, 9, 13, 7, 0, tzinfo=timezone.utc)


def _data(read_at, warm_at):
    return {
        "read": {
            "at": read_at,
            "batch_id": "batch-001",
            "run_id": "read-run-001",
        },
        "warm": {"at": warm_at, "run_id": "warm-run-001"},
    }


def test_read_missing():
    report = evaluate_health(
        {"warm": {"at": NOW - timedelta(hours=1), "run_id": "w1"}},
        NOW,
        has_enabled_accounts=True,
    )
    assert report.status == STATUS_MISSING
    assert report.read.at is None
    assert report.read_age_seconds is None
    assert "read_missing" in report.reasons
    assert report.alert_required is True


def test_read_stale_over_26_hours():
    read_at = NOW - timedelta(hours=26, minutes=1)
    report = evaluate_health(_data(read_at, NOW - timedelta(minutes=30)), NOW, has_enabled_accounts=True)
    assert report.status == STATUS_STALE
    assert report.read_age_seconds == 26 * 3600 + 60
    assert report.alert_required is True


def test_read_recovers():
    fresh_read = NOW - timedelta(hours=1)
    report = evaluate_health(_data(fresh_read, NOW - timedelta(hours=1)), NOW, has_enabled_accounts=True)
    assert report.status == STATUS_OK
    assert report.alert_required is False
    assert report.read.run_id == "read-run-001"
    assert report.read.batch_id == "batch-001"
    assert report.read.at == fresh_read


def test_warm_stale_over_3_hours():
    report = evaluate_health(_data(NOW - timedelta(hours=2), NOW - timedelta(hours=3, minutes=1)), NOW, has_enabled_accounts=True)
    assert report.status == STATUS_STALE
    assert report.warm_age_seconds == 3 * 3600 + 60
    assert report.read_age_seconds == 2 * 3600
    assert "warm_stale" in "".join(report.reasons)
    assert report.alert_required is True


def test_no_enabled_accounts():
    report = evaluate_health({}, NOW, has_enabled_accounts=False)
    assert report.enabled_accounts is False
    assert report.status == STATUS_MISSING
    assert report.alert_required is False
    assert report.read.at is None and report.warm.at is None


def test_malformed_time_string_does_not_raise():
    report = evaluate_health(_data("not-a-date", "2026-13-45T99:99:99Z"), NOW, has_enabled_accounts=True)
    assert report.status == STATUS_MISSING
    assert report.read.at is None
    assert report.warm.at is None
    assert report.read.malformed and report.warm.malformed
    assert "read_malformed" in report.reasons
    assert "warm_malformed" in report.reasons
    assert report.alert_required is True


def test_thresholds_are_defaults_and_overridable():
    assert READ_THRESHOLD_HOURS == 26.0
    assert WARM_THRESHOLD_HOURS == 3.0
    report = evaluate_health(
        _data(NOW - timedelta(hours=30), NOW - timedelta(hours=4)),
        NOW,
        has_enabled_accounts=True,
        read_threshold_hours=48.0,
        warm_threshold_hours=10.0,
    )
    assert report.status == STATUS_OK
    assert report.thresholds == (48.0, 10.0)


def test_none_and_garbage_inputs_do_not_raise():
    for data in (None, [], 42, "oops", {"read": None, "warm": "x"}):
        report = evaluate_health(data, NOW, has_enabled_accounts=True)
        assert report.status == STATUS_MISSING
        assert report.alert_required is True
