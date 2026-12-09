"""调度心跳与停摆告警判定（独立模块，纯函数，无第三方依赖）。

约定心跳数据结构（父任务后续集成时注入）::

    {
        "read": {"at": ..., "batch_id": ..., "run_id": ...},
        "warm": {"at": ..., "run_id": ...},
    }

``at`` 支持 ISO8601 字符串（含 ``Z`` 后缀）或 epoch 秒（int/float）。
缺失、损坏或非法数据一律结构化返回，不向调用方抛异常。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping

# 默认阈值（小时）
READ_THRESHOLD_HOURS = 26.0
WARM_THRESHOLD_HOURS = 3.0

STATUS_OK = "ok"
STATUS_MISSING = "missing"
STATUS_STALE = "stale"


def _parse_at(value: Any) -> datetime | None:
    """尽力解析 ``at`` 字段；解析失败返回 None，不抛异常。

    接受 epoch 秒（int/float，需有限且非负）与 ISO8601 字符串。
    naive 结果按本地时区处理；带时区的结果统一换算为 UTC 比较。
    """
    if isinstance(value, bool) or value is None:
        return None
    try:
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, (int, float)):
            if not (value >= 0 and value < 253402300800):  # 到公元 9999 年
                return None
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        elif isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            if text.endswith("Z") or text.endswith("z"):
                text = text[:-1] + "+00:00"
            dt = datetime.fromisoformat(text)
        else:
            return None
    except (ValueError, TypeError, OverflowError, OSError):
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.astimezone(timezone.utc)


@dataclass(frozen=True)
class Heartbeat:
    """单个心跳的解析结果。``at`` 为 None 表示缺失或损坏。"""

    kind: str  # "read" / "warm"
    at: datetime | None
    run_id: str | None = None
    batch_id: str | None = None
    raw: Any = field(repr=False, default=None)
    malformed: bool = False

    @property
    def present(self) -> bool:
        return self.at is not None


@dataclass(frozen=True)
class HealthReport:
    """结构化判定结果。status ∈ {"ok", "missing", "stale"}。"""

    status: str
    read: Heartbeat | None
    warm: Heartbeat | None
    read_age_seconds: float | None
    warm_age_seconds: float | None
    alert_required: bool
    enabled_accounts: bool
    reasons: tuple[str, ...]
    thresholds: tuple[float, float]  # (read 小时, warm 小时)


def _read_string(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        return text or None
    return None


def _heartbeat(kind: str, payload: Any) -> Heartbeat:
    if not isinstance(payload, Mapping):
        return Heartbeat(kind=kind, at=None, raw=payload, malformed=payload is not None)
    at = _parse_at(payload.get("at"))
    return Heartbeat(
        kind=kind,
        at=at,
        run_id=_read_string(payload.get("run_id")),
        batch_id=_read_string(payload.get("batch_id")),
        raw=payload,
        malformed=payload.get("at") is not None and at is None,
    )


def evaluate_health(
    data: Mapping[str, Any] | None,
    now: datetime,
    *,
    has_enabled_accounts: bool = False,
    read_threshold_hours: float = READ_THRESHOLD_HOURS,
    warm_threshold_hours: float = WARM_THRESHOLD_HOURS,
) -> HealthReport:
    """判定调度健康与是否需要告警。

    参数:
        data: 心跳映射 ``{"read": {...}, "warm": {...}}``，可为 None。
        now: 注入的“当前时间”（datetime）。naive 按本地时区，aware 按自身时区。
        has_enabled_accounts: 当前是否有启用的账户（由父任务提供）。
        read_threshold_hours / warm_threshold_hours: 默认 26 / 3 小时。

    返回 ``HealthReport``。read 或 warm 任一缺失/损坏 → missing；
    均有有效时间但任一超阈值 → stale；两者都在阈值内 → ok。
    ``alert_required`` 仅在存在启用账户且判定非 ok 时为 True
    （无启用账户时视为未配置，不产生停摆告警）。任何输入都不会抛异常。
    """
    reasons: list[str] = []

    if now.tzinfo is None:
        now = now.astimezone()
    now = now.astimezone(timezone.utc)

    payload = data if isinstance(data, Mapping) else {}
    read = _heartbeat("read", payload.get("read"))
    warm = _heartbeat("warm", payload.get("warm"))

    read_age = (now - read.at).total_seconds() if read.at is not None else None
    warm_age = (now - warm.at).total_seconds() if warm.at is not None else None

    read_limit = read_threshold_hours * 3600
    warm_limit = warm_threshold_hours * 3600

    read_missing = read.at is None
    warm_missing = warm.at is None
    read_stale = not read_missing and read_age > read_limit
    warm_stale = not warm_missing and warm_age > warm_limit

    if read_missing:
        reasons.append("read_missing")
        if read.malformed:
            reasons.append("read_malformed")
    elif read_stale:
        reasons.append(f"read_stale:{read_age:.0f}s>{read_limit:.0f}s")
    else:
        reasons.append(f"read_ok:{read_age:.0f}s")

    if warm_missing:
        reasons.append("warm_missing")
        if warm.malformed:
            reasons.append("warm_malformed")
    elif warm_stale:
        reasons.append(f"warm_stale:{warm_age:.0f}s>{warm_limit:.0f}s")
    else:
        reasons.append(f"warm_ok:{warm_age:.0f}s")

    if read_missing or warm_missing:
        status = STATUS_MISSING
    elif read_stale or warm_stale:
        status = STATUS_STALE
    else:
        status = STATUS_OK

    # 无启用账户时不产生停摆告警（没有需要监控的任务）；
    # 有启用账户且 read/warm 任一缺失、损坏或超阈值时告警。
    stalled = read_missing or warm_missing or read_stale or warm_stale
    alert_required = has_enabled_accounts and stalled

    return HealthReport(
        status=status,
        read=read,
        warm=warm,
        read_age_seconds=read_age,
        warm_age_seconds=warm_age,
        alert_required=alert_required,
        enabled_accounts=has_enabled_accounts,
        reasons=tuple(reasons),
        thresholds=(read_threshold_hours, warm_threshold_hours),
    )
