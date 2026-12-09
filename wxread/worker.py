"""worker：GitHub Actions 里的唯一入口。

子命令：
    read      读今天的量（P2）
    warm      只续期（P4 补齐）
    migrate   把旧 secret 迁成账户文件（P1/P2 共用）

环境变量（全部在此读取，其它模块不得碰 os.environ）：
    GITHUB_REPOSITORY        owner/repo（Actions 自带）
    GITHUB_TOKEN             状态分支写入令牌
    WXREAD_STATE_KEY         base64 的 32 字节状态密钥
    WXREAD_STATE_BRANCH      默认 wxread-state
    WXREAD_MODE              legacy|v4（默认 legacy：只迁移不跑新流程）
    WXREAD_CURL_BASH         旧配置，迁移用
    WXREAD_ACCOUNTS_JSON     旧配置（多账户数组），迁移用
    WXREAD_TARGET_COUNT      覆盖账户默认目标数
    WXREAD_PACE              两次阅读间隔秒数（测试用，默认 30）
    WXREAD_DEADLINE          单账户上限秒数（0 按目标与请求余量计算）
    WXREAD_KEYS              轮换期旧密钥，形如 "1:<b64>,2:<b64>"
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import math
import os
import signal
import sys
import threading
from datetime import datetime, timezone
from typing import Mapping

from .accounts import Account, AccountError, MissingFieldsError, clamp_target_count, from_legacy
from .crypto import CryptoFailure, b64d
from .health import READ_THRESHOLD_HOURS, STATUS_OK, evaluate_health
from .jobs import JobEvent, JobRunner, parse_batch_deadline
from .logsafe import scrub
from .reader import DEFAULT_PACE, reading_deadline
from .state import DEFAULT_BRANCH, GitHubContents, StateError, StateStore, utcnow_iso

log = logging.getLogger("wxread.worker")

EXIT_OK = 0
EXIT_ALL_FAILED = 1
EXIT_CONFIG = 2
EXIT_STATE = 4


class ConfigError(RuntimeError):
    """环境变量缺失或格式错误。"""


def _env(env: Mapping[str, str], name: str, default: str | None = None) -> str | None:
    value = env.get(name)
    if value is None or value == "":
        return default
    return value


def decode_state_key(raw: str) -> bytes:
    text = raw.strip()
    if len(text) == 64 and all(char in "0123456789abcdefABCDEF" for char in text):
        key = bytes.fromhex(text)  # 纯 hex 一定是 hex（64 个 hex 字符也是合法 base64，不能先试 base64）
    else:
        try:
            key = base64.b64decode(text, validate=True)
        except (ValueError, TypeError):
            try:
                key = bytes.fromhex(text)
            except ValueError as exc:
                raise ConfigError("WXREAD_STATE_KEY 既不是 base64 也不是 hex") from exc
    if len(key) != 32:
        raise ConfigError(f"WXREAD_STATE_KEY 必须是 32 字节，实际 {len(key)}")
    return key


def parse_old_keys(raw: str | None) -> dict[int, bytes]:
    result: dict[int, bytes] = {}
    for chunk in (raw or "").split(","):
        chunk = chunk.strip()
        if not chunk or ":" not in chunk:
            continue
        version, _, value = chunk.partition(":")
        try:
            result[int(version)] = decode_state_key(value)
        except (ValueError, ConfigError) as exc:
            raise ConfigError(f"WXREAD_KEYS 解析失败：{chunk}") from exc
    return result


def build_backend(env: Mapping[str, str]) -> GitHubContents:
    repo = _env(env, "GITHUB_REPOSITORY")
    token = _env(env, "GITHUB_TOKEN")
    if not repo or not token:
        raise ConfigError("缺少 GITHUB_REPOSITORY 或 GITHUB_TOKEN")
    branch = _env(env, "WXREAD_STATE_BRANCH", DEFAULT_BRANCH) or DEFAULT_BRANCH
    return GitHubContents(repo, token, branch=branch)


def build_store(env: Mapping[str, str], backend=None) -> StateStore:
    repo = _env(env, "GITHUB_REPOSITORY")
    if not repo:
        raise ConfigError("缺少 GITHUB_REPOSITORY")
    raw_key = _env(env, "WXREAD_STATE_KEY")
    if not raw_key:
        raise ConfigError("缺少 WXREAD_STATE_KEY")
    store = StateStore(
        backend or build_backend(env),
        decode_state_key(raw_key),
        repo,
        key_version=1,
        old_keys=parse_old_keys(_env(env, "WXREAD_KEYS")),
    )
    control = store.load_control()
    if control:
        try:
            store.key_version = int(control.get("key_version", 1))
        except (TypeError, ValueError):
            raise ConfigError("control.json 的 key_version 不是整数")
    return store


def load_accounts_result(store: StateStore, env: Mapping[str, str]) -> tuple[list[Account], list[str]]:
    """加载账户，同时报告损坏账户；返回 (accounts, errors)。

    errors 是脱敏后的损坏原因列表，只用于日志和退出码判定，不含凭据内容。
    兼容入口 `load_accounts` 仍然只返回列表。
    """
    accounts: list[Account] = []
    errors: list[str] = []
    account_ids = store.list_account_ids()
    for account_id in account_ids:
        try:
            payload = store.load_account(account_id)
            if payload is None:
                continue
            accounts.append(Account.from_dict(payload, account_id))
        except (AccountError, StateError, ValueError, TypeError) as exc:
            errors.append(scrub(f"{account_id}: {exc}"))
            log.error("账户 %s 数据损坏：%s", account_id, scrub(str(exc)))
    if account_ids:
        return sorted(accounts, key=lambda item: item.id), errors

    legacy_curl = _env(env, "WXREAD_CURL_BASH")
    legacy_json = _env(env, "WXREAD_ACCOUNTS_JSON")
    if not legacy_curl and not legacy_json:
        return [], errors
    if store.load_settings().get("legacy_import_disabled"):
        return [], errors
    try:
        migrated = from_legacy(legacy_curl, legacy_json)
    except (AccountError, MissingFieldsError) as exc:
        raise ConfigError(f"旧配置无法迁移：{scrub(str(exc))}") from exc
    for account in migrated:
        store.save_account(account.to_dict(), f"chore(state): migrate {account.id}")
        log.info("已迁移账户 %s（%s）", account.id, account.label)
    store.mutate_settings(lambda settings: {**settings, "legacy_import_disabled": True})
    return sorted(migrated, key=lambda item: item.id), errors


def load_accounts(store: StateStore, env: Mapping[str, str]) -> list[Account]:
    """状态分支里已有的账户优先；为空时才读旧 secret（并迁移）。"""
    return load_accounts_result(store, env)[0]


def apply_env_overrides(accounts: list[Account], env: Mapping[str, str]) -> None:
    target = _env(env, "WXREAD_TARGET_COUNT")
    if target:
        try:
            value = clamp_target_count(target)
        except AccountError as exc:
            raise ConfigError(str(exc)) from exc
        for account in accounts:
            account.target_count = value


def _print_event(event: JobEvent) -> None:
    if event.kind == "progress":
        done = event.data.get("read_count")
        total = event.data.get("target_count")
        log.info("[%s] %s/%s", event.account_id, done, total)
        if done is not None and total is not None:
            print(f"::notice::read {done}/{total}", flush=True)
        return
    log.info("事件 %s %s %s", event.kind, event.account_id, scrub(str(event.data)))


def cmd_migrate(store: StateStore, env: Mapping[str, str]) -> int:
    accounts = load_accounts(store, env)
    if not accounts:
        log.warning("没有可迁移的账户")
        return EXIT_OK
    for account in accounts:
        store.save_account(account.to_dict(), f"chore(state): migrate {account.id}")
    print(f"::notice::migrated {len(accounts)} account(s)", flush=True)
    return EXIT_OK


def schedule_gate(store: StateStore, mode: str, *, automatic: bool = True) -> str:
    """`settings.schedule` 的运行时开关：cron 写死在 workflow 里，只能在这里拦。

    返回空串表示放行，否则返回拦截原因（调用方打 notice 后正常退出）。
    """
    if not automatic:
        return ""
    try:
        settings = store.load_settings()
    except StateError as exc:  # 设置读失败不该让定时任务全挂
        log.warning("读取 settings 失败，按放行处理：%s", scrub(str(exc)))
        return ""
    schedule = (settings or {}).get("schedule") or {}
    if schedule.get("enabled") is False:
        return "自动运行已在控制台关闭"
    if mode == "warm" and int(schedule.get("warm_hours", 1) or 0) == 0:
        return "保活间隔设为 0（已关闭）"
    return ""


def notification_settings(store: StateStore, env: Mapping[str, str]) -> dict:
    settings = store.load_settings()
    webhook = _env(env, "FEISHU_WEBHOOK") or _env(env, "WXREAD_FEISHU_WEBHOOK")
    block = settings.get("notifications")
    if webhook and (block is None or ("feishu" in block.get("channels", []) and not (block.get("feishu") or {}).get("webhook"))):
        def migrate(current: dict) -> dict:
            notifications = dict(current.get("notifications") or {"enabled": True, "channels": ["feishu"]})
            feishu = dict(notifications.get("feishu") or {})
            feishu.setdefault("webhook", webhook)
            notifications["feishu"] = feishu
            current["notifications"] = notifications
            return current
        settings = store.mutate_settings(migrate)
        log.info("deprecated: FEISHU_WEBHOOK已迁入加密通知配置")
    return settings


def _alert_channels(settings: Mapping) -> list[str]:
    """告警渠道：尊重用户配置，但已配置飞书 webhook 时确保失败告警能到飞书。"""
    notifications = settings.get("notifications") or {}
    if not notifications.get("enabled"):
        return []
    channels = [str(channel) for channel in notifications.get("channels") or []]
    feishu = notifications.get("feishu") or {}
    if "feishu" not in channels and feishu.get("webhook"):
        channels.append("feishu")
    return channels


def read_options(env: Mapping[str, str]) -> tuple[float, float | None]:
    try:
        pace = float(_env(env, "WXREAD_PACE", str(DEFAULT_PACE)))
        deadline = float(_env(env, "WXREAD_DEADLINE", "0"))
    except (ValueError, TypeError) as exc:
        raise ConfigError("读取参数必须是数字") from exc
    if not math.isfinite(pace) or not 0 <= pace <= 30:
        raise ConfigError("读取间隔必须在0到30秒之间")
    if not math.isfinite(deadline) or not 0 <= deadline <= 19800:
        raise ConfigError("读取截止时间必须在0到19800秒之间")
    return pace, deadline or None


def _shards(accounts: list[Account], pace: float, deadline: float | None) -> list[tuple[list[str], float]]:
    """与 read_matrix 同口径的分片：每片最多 5 个账户、预算不超过 330 分钟。

    返回 [(account_ids, 预算秒)]，顺序与 read_matrix 一致；停用/需扫码账户不进片。
    """
    groups: list[tuple[list[str], float]] = []
    ids: list[str] = []
    seconds = 0.0
    for account in accounts:
        if not account.enabled or account.status != "ok":
            continue
        budget = reading_deadline(account, pace, deadline)
        if ids and (len(ids) >= 5 or seconds + budget > 330 * 60):
            groups.append((ids, seconds))
            ids, seconds = [], 0.0
        ids.append(account.id)
        seconds += budget
    if ids:
        groups.append((ids, seconds))
    return groups


def read_matrix(accounts: list[Account], pace: float, deadline: float | None) -> dict:
    return {
        "include": [
            {"account_ids": ",".join(ids), "timeout_minutes": math.ceil(seconds / 60) + 3}
            for ids, seconds in _shards(accounts, pace, deadline)
        ]
    }


def _planned_ids(env: Mapping[str, str], accounts: list[Account]) -> list[str]:
    """本次批次的计划账户集合：WXREAD_PLANNED_IDS 优先；否则只取实际会进 read matrix 的账户。

    回退集合过滤到 enabled 且 status=="ok"，避免把停用/需扫码账户误报成 not_run。
    """
    raw = (_env(env, "WXREAD_PLANNED_IDS") or "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = raw
        if isinstance(parsed, list):
            items = [str(item).strip() for item in parsed if str(item).strip()]
        else:
            items = [item.strip() for item in str(parsed).split(",") if item.strip()]
    else:
        items = [account.id for account in accounts if account.enabled and account.status == "ok"]
    seen: set[str] = set()
    planned: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            planned.append(item)
    return planned


def _run_created_at(store: StateStore, env: Mapping[str, str]) -> int | None:
    """调度运行时 GitHub 接收本次 run 的时间（epoch 秒）；手动运行/读取失败返回 None。"""
    run_id = _env(env, "GITHUB_RUN_ID")
    if not run_id or not str(run_id).isdigit():
        return None
    created = getattr(store.backend, "run_created_at", None)
    if not callable(created):
        return None
    try:
        return int(created(str(run_id)))
    except (StateError, ValueError, TypeError) as exc:
        log.warning("读取 run created_at 失败，不设绝对截止：%s", scrub(str(exc)))
        return None


def _safe_heartbeat(store: StateStore, env: Mapping[str, str], mode: str) -> None:
    """写批处理心跳；失败只记日志，不让阅读/保活因此失败。"""
    try:
        store.save_heartbeat(
            mode,
            batch_id=str(_env(env, "WXREAD_BATCH_ID") or _env(env, "GITHUB_RUN_ID") or ""),
            run_id=_env(env, "GITHUB_RUN_ID") or "",
        )
    except StateError as exc:
        log.warning("%s 心跳写入失败：%s", mode, scrub(str(exc)))


DAILY_REPORT_LEDGER = "daily_report"
READ_STALL_LEDGER = "read_stall"
HEARTBEAT_MIN_INTERVAL = 600  # scheduler 心跳最小写入间隔（秒）


def _daily_report_ledger_key(batch_id: str) -> str:
    return f"daily:{batch_id}:{DAILY_REPORT_LEDGER}"


def _send_daily_summary(store: StateStore, env: Mapping[str, str], records: list[Mapping], accounts: list[Mapping]) -> str:
    """渲染并发送飞书日报，结果写 notification ledger；返回 sent/skipped/failed。

    同批次只发一次：ledger 已 sent 直接跳过；failed 允许重发；skipped 记原因。
    发送失败不抛出、不吞阅读结果，由调用方决定退出码。
    """
    from . import notify

    batch_id = str(_env(env, "WXREAD_BATCH_ID") or _env(env, "GITHUB_RUN_ID") or "")
    key = _daily_report_ledger_key(batch_id)
    try:
        existing = store.notification_status(key)
    except StateError as exc:
        log.warning("读取通知 ledger 失败，按未发送处理：%s", scrub(str(exc)))
        existing = None
    if existing and existing.get("status") == "sent":
        log.info("批次 %s 日报已发送，跳过重发", batch_id)
        return "sent"
    title, message = notify.render_daily_report(records, accounts)
    settings = notification_settings(store, env)
    notifications = settings.get("notifications") or {}
    if not notifications.get("enabled") or "feishu" not in notifications.get("channels", []):
        _record_ledger(store, key, "skipped", batch_id=batch_id, detail="飞书日报未启用")
        log.info("飞书日报未启用，跳过本批发送")
        return "skipped"
    deliveries = notify.dispatch(settings, title, message, channels=["feishu"])
    accepted = bool(deliveries) and all(delivery.ok for delivery in deliveries)
    detail = "; ".join(scrub(delivery.detail) for delivery in deliveries if not delivery.ok)
    _record_ledger(store, key, "sent" if accepted else "failed", batch_id=batch_id, detail=detail)
    return "sent" if accepted else "failed"


def _record_ledger(store: StateStore, key: str, status: str, *, batch_id: str = "", detail: str = "") -> None:
    try:
        store.record_notification(key, status, batch_id=batch_id, detail=detail[:300])
    except StateError as exc:
        log.warning("通知 ledger 写入失败：%s", scrub(str(exc)))


def _read_stall_alert(store: StateStore, env: Mapping[str, str], accounts: list[Account]) -> None:
    """read 心跳记录存在但超 26 小时（或 at 无效/缺失）、且有启用账户时，发一条异常提醒。

    “从未记录过 read 心跳”（health 缺失、或 health.read 不是 dict）只记录调度健康状态，
    不发 read_stall 告警，也不用当天日期造 ledger key——首次启用不应被当成停摆。
    warm 过期只展示、不额外告警；本函数吞掉状态层错误，不影响阅读/保活结果。
    """
    from . import notify

    try:
        health = store.load_health()
    except StateError as exc:
        log.warning("读取 health 失败，跳过停摆检查：%s", scrub(str(exc)))
        return
    raw_read = health.get("read") if isinstance(health, dict) else None
    now = datetime.now(timezone.utc)
    report = evaluate_health(health, now, has_enabled_accounts=any(account.enabled for account in accounts))
    if report.status != STATUS_OK:
        log.info("调度健康：%s（%s）", report.status, "，".join(report.reasons))
    read = report.read
    if not isinstance(raw_read, dict):
        # 从未记录过 read 心跳：不告警、不写 ledger
        return
    read_stalled = read.at is None or (report.read_age_seconds is not None and report.read_age_seconds > READ_THRESHOLD_HOURS * 3600)
    if not read_stalled or not any(account.enabled for account in accounts):
        return
    valid_at = read.at is not None
    read_date = read.at.astimezone(timezone.utc).date().isoformat() if valid_at else now.date().isoformat()
    key = f"daily:{read_date}:{READ_STALL_LEDGER}"
    try:
        existing = store.notification_status(key)
    except StateError:
        existing = None
    if existing and existing.get("status") == "sent":
        return
    settings = notification_settings(store, env)
    alert_channels = _alert_channels(settings)
    if not alert_channels:
        _record_ledger(store, key, "skipped", detail="未配置告警渠道")
        return
    label = f"{READ_THRESHOLD_HOURS:g} 小时"
    if valid_at:
        reason = f"read 心跳已超过 {label}（最后心跳：{read_date}）"
    else:
        reason = "read 心跳记录缺失或损坏"
    title, message = notify.render_failure(
        "调度停摆",
        reason,
        "请检查 read workflow 是否连续失败，以及账户是否需要重新扫码",
        subject="阅读停摆提醒",
    )
    deliveries = notify.dispatch(settings, title, message, channels=alert_channels)
    accepted = bool(deliveries) and all(delivery.ok for delivery in deliveries)
    detail = "; ".join(scrub(delivery.detail) for delivery in deliveries if not delivery.ok)
    _record_ledger(store, key, "sent" if accepted else "failed", detail=detail)
    if not accepted:
        log.warning("阅读停摆提醒发送失败：%s", detail)


def cmd_plan(store: StateStore, env: Mapping[str, str]) -> int:
    automatic = env.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
    allowed = not schedule_gate(store, "read", automatic=automatic)
    accounts: list[Account] = []
    errors: list[str] = []
    if allowed:
        accounts, errors = load_accounts_result(store, env)
        apply_env_overrides(accounts, env)
        selected = [item.strip() for item in (_env(env, "WXREAD_ACCOUNT_IDS") or "").split(",") if item.strip()]
        if selected:
            accounts = [account for account in accounts if account.id in selected]
    pace, deadline = read_options(env)
    matrix = read_matrix(accounts, pace, deadline)
    config_corrupt = bool(errors) and not accounts
    # 工作流契约：没有可运行的账户（空库或全部损坏）时 allowed=false；
    # “全部损坏”与“空账户”靠 config_corrupt 区分，两者 planned_ids 都是 []。
    allowed = allowed and bool(accounts)
    planned: list[str] = [] if not allowed or config_corrupt else _planned_ids(env, accounts)
    deadline_utc = ""
    if allowed and not config_corrupt and planned and automatic and _env(env, "GITHUB_RUN_ID"):
        shards = _shards(accounts, pace, deadline)
        created = _run_created_at(store, env)
        if shards and created is not None:
            # 分片最多 3 路并行：按“最慢的一片”起算，不按全账户预算总和膨胀
            budget = max(seconds for _, seconds in shards)
            deadline_utc = datetime.fromtimestamp(created + budget + 1800, timezone.utc).isoformat().replace("+00:00", "Z")
    payload = {
        "matrix": matrix,
        "count": len(matrix["include"]),
        "allowed": allowed,
        "planned_ids": planned,
        "deadline_utc": deadline_utc,
        "config_corrupt": config_corrupt,
    }
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    if env.get("GITHUB_OUTPUT"):
        with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(
                f"matrix={json.dumps(matrix, separators=(',', ':'), ensure_ascii=False)}\n"
                f"count={len(matrix['include'])}\n"
                f"allowed={str(allowed).lower()}\n"
                f"planned_ids={json.dumps(planned, ensure_ascii=False)}\n"
                f"deadline_utc={deadline_utc}\n"
                f"config_corrupt={str(config_corrupt).lower()}\n"
            )
    print(text, flush=True)
    return EXIT_OK


def cmd_report(store: StateStore, env: Mapping[str, str]) -> int:
    """批末日报：用 WXREAD_PLANNED_IDS 确定计划集合，按 batch 内 progress 区分未运行/中断。"""
    batch_id = str(_env(env, "WXREAD_BATCH_ID") or _env(env, "GITHUB_RUN_ID") or "")
    accounts, _errors = load_accounts_result(store, env)
    selected = [item.strip() for item in (_env(env, "WXREAD_ACCOUNT_IDS") or "").split(",") if item.strip()]
    if selected:
        accounts = [account for account in accounts if account.id in selected]
    planned = _planned_ids(env, accounts)
    records = [record for record in store.recent_runs(limit=200) if record.get("batch_id") == batch_id]
    known = {record.get("run_id") for record in records}
    report_accounts: list[Mapping] = []
    for account in accounts:
        if planned and account.id not in planned:
            continue
        data = account.to_dict()
        progress = account.extra.get("progress") or {}
        if progress.get("batch_id") == batch_id and progress.get("run_id") not in known:
            interrupted = bool(progress.get("read_count"))
            records.append(
                {
                    **progress,
                    "account_id": account.id,
                    "label": account.label,
                    "level": "L2",
                    "reason": "interrupted_timeout" if interrupted else "not_run",
                    "exit_code": 2 if interrupted else 0,
                }
            )
        elif progress.get("batch_id") != batch_id:
            extra = dict(data.get("extra") or {})
            extra.pop("progress", None)
            data["extra"] = extra
        report_accounts.append(data)
    outcome = _send_daily_summary(store, env, records, report_accounts)
    print(f"::notice::feishu summary status={outcome} records={len(records)}", flush=True)
    return EXIT_ALL_FAILED if outcome == "failed" else EXIT_OK


def cmd_read(store: StateStore, env: Mapping[str, str], transport_factory=None, sleep=None) -> int:
    blocked = schedule_gate(store, "read", automatic=env.get("GITHUB_EVENT_NAME") != "workflow_dispatch")
    if blocked:
        log.info("跳过本次阅读：%s", blocked)
        print(f"::notice::read skipped: {blocked}", flush=True)
        return EXIT_OK
    accounts, errors = load_accounts_result(store, env)
    apply_env_overrides(accounts, env)
    selected = [item.strip() for item in (_env(env, "WXREAD_ACCOUNT_IDS") or "").split(",") if item.strip()]
    if selected:
        accounts = [account for account in accounts if account.id in selected]
    if not accounts:
        if errors:
            log.error("全部 %d 个账户数据损坏，本次阅读中止：%s", len(errors), "; ".join(errors[:3]))
            print(f"::error title=账户数据损坏::全部 {len(errors)} 个账户数据损坏，请在控制台重新扫码绑定", flush=True)
        else:
            log.error("没有任何账户：先在控制台扫码绑定")
            print("::error title=没有账户::没有任何账户，请先在控制台扫码绑定", flush=True)
        return EXIT_CONFIG
    pace, deadline = read_options(env)
    try:
        batch_deadline = parse_batch_deadline(_env(env, "WXREAD_BATCH_DEADLINE_UTC"))
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    _safe_heartbeat(store, env, "read")
    runner = JobRunner(
        store,
        transport_factory=transport_factory,
        pace=pace,
        deadline=deadline,
        batch_deadline=batch_deadline,
        on_event=_print_event,
        batch_id=str(_env(env, "WXREAD_BATCH_ID") or _env(env, "GITHUB_RUN_ID") or ""),
        existing_only=True,
        **({"sleep": sleep} if sleep is not None else {}),
    )
    started = utcnow_iso()
    previous_handlers = {}
    if threading.current_thread() is threading.main_thread():
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(signum, lambda _signum, _frame: runner.cancel())
    try:
        records = runner.run(accounts)
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
        _safe_heartbeat(store, env, "read")
    total = sum(int(record.get("read_count", 0)) for record in records)
    failed = [record for record in records if int(record.get("exit_code", 0)) not in (0, 2)]
    state_errors = [record for record in records if int(record.get("exit_code", 0)) == EXIT_STATE]
    log.info("本次共读 %s 次，账户 %s 个，失败 %s 个", total, len(records), len(failed))
    print(f"::notice::session done reads={total} accounts={len(records)} failed={len(failed)} since={started}", flush=True)
    alerts = [record for record in records if record.get("level") in {"L2", "L3"} and record.get("reason") != "cancelled"]
    if records or alerts:
        try:
            settings = notification_settings(store, env)
            channels = list((settings.get("notifications") or {}).get("channels") or [])
            if "feishu" in channels and _env(env, "WXREAD_REPORT_MODE") != "defer":
                _send_daily_summary(store, env, records, [account.to_dict() for account in accounts])
            alert_channels = _alert_channels(settings)
            for record in alerts:
                if not alert_channels:
                    continue
                from . import notify

                title, message = notify.render_read_alert(record)
                for delivery in notify.dispatch(settings, title, message, channels=alert_channels):
                    if not delivery.ok:
                        log.warning("通知 %s 发送失败：%s", delivery.channel, scrub(delivery.detail))
        except Exception as exc:  # 通知失败不得吞掉阅读结果和退出码
            log.warning("通知发送失败（不影响阅读结果）：%s", scrub(str(exc)))
    if state_errors:
        return EXIT_STATE
    if records and len(failed) == len(records):
        return EXIT_ALL_FAILED
    return EXIT_OK


def cmd_warm(store: StateStore, env: Mapping[str, str], transport_factory=None, now_iso=None) -> int:
    """只续期：每小时跑一次，保持会话不过冷（GitHub 计划任务会漂移，靠频率兜底）。"""
    from . import warm as warm_mod
    from .reader import RequestsTransport

    blocked = schedule_gate(store, "warm", automatic=env.get("GITHUB_EVENT_NAME") != "workflow_dispatch")
    if blocked:
        log.info("跳过本次保活：%s", blocked)
        print(f"::notice::warm skipped: {blocked}", flush=True)
        return EXIT_OK
    accounts, errors = load_accounts_result(store, env)
    if not accounts:
        if errors:
            log.error("全部 %d 个账户数据损坏，本次保活中止：%s", len(errors), "; ".join(errors[:3]))
            print(f"::error title=账户数据损坏::全部 {len(errors)} 个账户数据损坏，请在控制台重新扫码绑定", flush=True)
        else:
            log.error("没有任何账户，先在控制台扫码绑定")
            print("::error title=没有账户::没有任何账户，请先在控制台扫码绑定", flush=True)
        return EXIT_CONFIG
    _safe_heartbeat(store, env, "warm")
    summary = warm_mod.warm_all(
        store,
        transport_factory=transport_factory or RequestsTransport,
        now_iso=now_iso or utcnow_iso,
        accounts=accounts,
    )
    _safe_heartbeat(store, env, "warm")
    text = warm_mod.render_summary(summary)
    log.info(text.replace("\n", " / "))
    print(f"::notice::warm done ok={summary.warmed} failed={summary.failed} skipped={summary.skipped}", flush=True)
    for result in summary.results:
        if result.reason == warm_mod.WARM_REASON_FAILED:
            level = "warning" if result.warning else "error"
            title = "wxread 保活预警" if result.warning else "wxread 保活失败"
            print(f"::{level} title={title}::{result.label or result.account_id} {result.note}", flush=True)
    # read 停摆检查：只有 read 缺失/超26小时且有启用账户才发一条异常提醒；warm 过期只展示
    try:
        _read_stall_alert(store, env, accounts)
    except Exception as exc:  # 告警失败不影响保活结果
        log.warning("停摆检查失败：%s", scrub(str(exc)))
    pending = [result for result in summary.results if result.notify]
    if pending:
        from . import notify
        settings = notification_settings(store, env)

        def mark_warned(current: dict | None) -> dict | None:
            if current is not None and int(current.get("warm_failures", 0)) == 1:
                current["warm_warned"] = True
            return current

        def mark_notified(current: dict | None) -> dict | None:
            if current is not None and current.get("status") == "needs_login" and int(current.get("warm_failures", 0)) >= 2:
                current["warm_notified"] = True
            return current

        for result in pending:
            if result.warning:
                title, message = notify.render_failure(
                    result.label or result.account_id,
                    result.note,
                    "本次仍按原会话继续；下一次保活仍失败就需要在控制台重新扫码",
                    subject="保活预警",
                )
                after_send = mark_warned
            else:
                title, message = notify.render_failure(result.label or result.account_id, result.note, "重新扫码后会恢复每日阅读")
                after_send = mark_notified
            deliveries = notify.dispatch(settings, title, message)
            if all(delivery.ok for delivery in deliveries):
                store.mutate_account(result.account_id, after_send, "chore(state): warm notification")
    if any(result.reason == warm_mod.WARM_REASON_STATE for result in summary.results):
        return EXIT_STATE
    return EXIT_ALL_FAILED if summary.failed and not summary.warmed else EXIT_OK


def cmd_heartbeat(store: StateStore, env: Mapping[str, str]) -> int:
    """独立调度心跳：只写 scheduler 心跳 + 检查 read 停摆，不跑 read/warm、不碰账户正文。"""
    run_id = _env(env, "GITHUB_RUN_ID") or ""
    batch_id = str(_env(env, "WXREAD_BATCH_ID") or run_id)
    health = None
    try:
        health = store.load_health()
    except StateError as exc:
        log.warning("读取 health 失败，按缺失处理：%s", scrub(str(exc)))
    scheduler = (health or {}).get("scheduler")
    last = scheduler.get("at") if isinstance(scheduler, dict) else None
    if isinstance(last, str) and last.strip():
        try:
            moment = datetime.fromisoformat(last.replace("Z", "+00:00"))
        except ValueError:
            moment = None
        if moment is not None:
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - moment).total_seconds() < HEARTBEAT_MIN_INTERVAL:
                log.info("scheduler 心跳距上次写入不足 %d 秒，跳过", HEARTBEAT_MIN_INTERVAL)
                return EXIT_OK
    store.save_heartbeat("scheduler", run_id=run_id, source="github-actions", batch_id=batch_id)
    log.info("scheduler 心跳已写入 run=%s", run_id or "(无)")
    print(f"::notice::heartbeat scheduler written run={run_id or '(none)'}", flush=True)
    # read 停摆检查：失败只记日志，不影响心跳命令退出码
    try:
        accounts, _errors = load_accounts_result(store, env)
        _read_stall_alert(store, env, accounts)
    except Exception as exc:
        log.warning("read 停摆检查失败：%s", scrub(str(exc)))
    return EXIT_OK


def qr_frame_path(session: str, seq: int, fingerprint: str) -> str:
    """二维码帧名带会话与序号：网页只挑本次会话的帧，历史帧（可能带过期浮层）永远不会被显示。"""
    return f"responses/qr-{session}-{seq:03d}-{fingerprint}.png"


def purge_stale_qr(store: StateStore, keep_session: str) -> int:
    """删掉别的会话留下的二维码帧，避免状态分支越积越多、也避免旧帧被误当成新码。"""
    try:
        names = store.backend.list("responses")
    except (StateError, NotImplementedError):
        return 0
    removed = 0
    protected: dict[str, bool] = {}
    for name in names:
        base = name.rsplit("/", 1)[-1]
        if not (base.startswith("qr-") and base.endswith(".png")):
            continue
        if base.startswith(f"qr-{keep_session}-"):
            continue
        session = base.rsplit("-", 2)[0][3:]
        if session not in protected:
            try:
                claim = store.read_encrypted(store.session_path(session))
                claimed = datetime.fromisoformat(claim["claimed_at"].replace("Z", "+00:00")) if claim else None
                protected[session] = bool(claimed and (datetime.now(timezone.utc) - claimed).total_seconds() < 1800)
            except (StateError, ValueError, TypeError, KeyError):
                protected[session] = True
        if protected[session]:
            continue
        try:
            store.backend.delete(f"responses/{base}", f"chore(state): drop stale qr {base}")
            removed += 1
        except StateError:
            continue
    return removed


def cmd_control(store: StateStore, env: Mapping[str, str], *, qr_page_factory=None, notify_send=None, sleep=None) -> int:
    """`control.yml` 入口：init 建密钥对，或用密文指令执行管理动作。"""
    from . import control as control_mod

    session = (_env(env, "WXREAD_SESSION") or "local").strip() or "local"
    seq = {"n": 0}

    action = (_env(env, "WXREAD_CONTROL") or "instruction").strip().lower()
    qr_seconds = float(_env(env, "WXREAD_QR_SECONDS", str(control_mod.qr.DEFAULT_TIMEOUT)))

    qr_dir = _env(env, "WXREAD_QR_DIR")

    def on_qr(shot) -> None:
        seq["n"] += 1
        path = qr_frame_path(session, seq["n"], shot.fingerprint)
        try:
            store.put_raw(path, shot.png, f"chore(state): qr {shot.fingerprint}")
            raw = f"{store.backend.repo}/blob/{store.backend.branch}/{path}"
            log.info("二维码已更新：%s", raw)
            print(f"::notice::qr updated {raw}", flush=True)
        except StateError as exc:  # 写二维码失败不致命，页面还能靠回执轮询
            log.warning("二维码落盘失败：%s", scrub(str(exc)))
        if qr_dir:  # 同时落一份到 runner 本地，供 artifact 兜底（私有仓库的 blob 链接不好点）
            try:
                os.makedirs(qr_dir, exist_ok=True)
                with open(os.path.join(qr_dir, f"qr-{shot.fingerprint}.png"), "wb") as fh:
                    fh.write(shot.png)
            except OSError as exc:
                log.warning("二维码本地落盘失败：%s", scrub(str(exc)))

    ctx = control_mod.ControlContext(
        store=store,
        qr_page_factory=qr_page_factory,
        qr_timeout=qr_seconds,
        qr_out=on_qr if _env(env, "WXREAD_QR_UPLOAD", "1") != "0" else None,
        notify_send=notify_send,
    )
    if action == "init":
        # 私钥绝不出现在日志里：public 仓库的 Actions 日志是全网可见的。
        # 密钥对在本机用 scripts/keygen.py 生成，只有公钥进 workflow 输入。
        supplied = _env(env, "WXREAD_INIT_PUBLIC_KEY")
        existing = store.load_control()
        if not supplied and not (existing and existing.get("public_key")):
            raise ConfigError(
                "init 需要 public_key：先在本机跑 python scripts/keygen.py，把输出的 public_key "
                "填进 workflow 的 public_key 输入，private_key 存进 Secret WXREAD_CONTROL_SK"
            )
        result = control_mod.handle_init(ctx, {"public_key": supplied} if supplied else {})
        print(
            f"::notice::control public_key={result['public_key']} key_version={result['key_version']}",
            flush=True,
        )
        if result.get("rotated"):
            print("::notice::control 公钥已替换，旧私钥失效；请更新 Secret WXREAD_CONTROL_SK", flush=True)
        return EXIT_OK

    instruction_text = _env(env, "WXREAD_INSTRUCTION")
    secret_text = _env(env, "WXREAD_CONTROL_SK")
    if not instruction_text or not secret_text:
        raise ConfigError("instruction 模式需要 WXREAD_INSTRUCTION 与 WXREAD_CONTROL_SK")
    try:
        envelope = json.loads(instruction_text)
        secret_key = b64d(secret_text)
        instruction = control_mod.decode(envelope, secret_key)
    except (ValueError, CryptoFailure, control_mod.ControlError) as exc:
        raise ConfigError(f"指令无法解封：{scrub(str(exc))}") from exc
    if _env(env, "WXREAD_SESSION") and session != instruction.session_id:
        raise ConfigError("workflow 的 session_id 与密文指令不一致")
    session = instruction.session_id
    try:
        if len(b64d(instruction.reply_key)) != 32:
            raise ConfigError("指令需要32字节回执公钥")
    except CryptoFailure as exc:
        raise ConfigError("指令回执公钥无效") from exc
    if getattr(instruction, "action", "") == "qr":
        dropped = purge_stale_qr(store, session)
        if dropped:
            log.info("清掉 %d 张旧二维码帧", dropped)
    received_at = store.backend.run_created_at(str(env["GITHUB_RUN_ID"])) if env.get("GITHUB_RUN_ID") else None
    try:
        receipt = control_mod.execute(
            ctx, instruction, now=received_at, skew=int(_env(env, "WXREAD_SKEW", str(control_mod.DEFAULT_SKEW)))
        )
    except control_mod.ControlError as exc:
        log.warning("指令被拒绝：%s", scrub(str(exc)))
        return EXIT_ALL_FAILED
    log.info("回执：%s", control_mod.summary(receipt))
    print(f"::notice::control {control_mod.summary(receipt)}", flush=True)
    return EXIT_OK if receipt.get("ok") else EXIT_ALL_FAILED


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wxread.worker")
    parser.add_argument("command", choices=("read", "warm", "migrate", "control", "plan", "report", "heartbeat"))
    parser.add_argument("--verbose", action="store_true")
    return parser


def main(argv: list[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    env = env or os.environ
    logging.basicConfig(
        level=logging.DEBUG if args.verbose or _env(env, "WXREAD_DEBUG") else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        store = build_store(env)
    except (ConfigError, StateError) as exc:
        log.error("初始化失败：%s", scrub(str(exc)))
        return EXIT_CONFIG
    try:
        if args.command == "migrate":
            return cmd_migrate(store, env)
        if args.command == "read":
            return cmd_read(store, env)
        if args.command == "plan":
            return cmd_plan(store, env)
        if args.command == "report":
            return cmd_report(store, env)
        if args.command == "control":
            return cmd_control(store, env)
        if args.command == "heartbeat":
            return cmd_heartbeat(store, env)
        return cmd_warm(store, env)
    except (ConfigError, StateError) as exc:
        log.error("执行失败：%s", scrub(str(exc)))
        return EXIT_CONFIG


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
