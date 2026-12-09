"""通知：邮件 / PushPlus / 飞书 / Telegram。

规则（`docs/THREAT-MODEL.md` T-09）：正文只允许账户 label、状态、读书数、原因码；
所有文本出站前过 `logsafe.scrub()`，任何渠道都**不接受** cookie/token 字样。

渠道统一接口 `send(channel_cfg, title, text) -> str`：成功返回空串，失败抛 `NotifyError`。
"""

from __future__ import annotations

import json
import base64
import hashlib
import hmac
import smtplib
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr
from typing import Mapping

from .logsafe import scrub

CHANNELS = ("email", "pushplus", "feishu", "telegram")
HTTP_TIMEOUT = 15
DEFAULT_SUBJECT_PREFIX = "[wxread]"


class NotifyError(RuntimeError):
    """渠道发送失败（网络、鉴权、配置缺失）。"""


@dataclass
class NotifyResult:
    channel: str
    ok: bool
    detail: str = ""

    def as_dict(self) -> dict:
        return {"channel": self.channel, "ok": self.ok, "detail": scrub(self.detail)}


def render_run_report(records: list[Mapping]) -> tuple[str, str]:
    """把一批 run 记录拼成简报：一行一账户，绝不带 cookie。"""
    total = len(records)
    ok = sum(1 for r in records if r.get("level") == "L0")
    read = sum(int(r.get("read_count") or 0) for r in records)
    title = f"{DEFAULT_SUBJECT_PREFIX} 阅读完成 {ok}/{total} 账户，+{read} 次"
    lines = []
    for record in records:
        label = record.get("label") or record.get("account_id") or "?"
        level = record.get("level") or "-"
        count = int(record.get("read_count") or 0)
        reason = record.get("reason") or ""
        tail = f"（{reason}）" if reason and level != "L0" else ""
        lines.append(f"{label}：{level} +{count}{tail}")
    return title, "\n".join(lines)


def render_daily_report(records: list[Mapping], accounts: list[Mapping]) -> tuple[str, str]:
    """日报：按账户给出 完成/已停止/未运行/中断/参数损坏/结果保存失败/需要重新扫码/未完成。

    状态保存失败（state_error）不计入完成；计划账户没有 run 记录时按 batch 内
    progress 区分未运行与中断；计划集合之外的账户不进入日报。
    """
    by_account: dict[str, Mapping] = {}
    for record in sorted(records, key=lambda item: str(item.get("started_at") or item.get("updated_at") or "")):
        by_account[str(record.get("account_id"))] = record
    enabled = [account for account in accounts if account.get("enabled", True)]
    completed = 0
    interrupted = 0
    not_run = 0
    total_reads = sum(int(record.get("read_count") or 0) for record in records)
    lines = []
    for account in enabled:
        account_id = str(account.get("id"))
        record = by_account.get(account_id, {})
        count = int(record.get("read_count") or 0)
        target = int(record.get("target_count") or account.get("target_count") or 40)
        ok = bool(record) and count >= target and int(record.get("exit_code", 0)) == 0 and not record.get("state_error")
        completed += int(ok)
        reason = str(record.get("reason") or "")
        status = "完成" if ok else "需要重新扫码" if account.get("status") == "needs_login" else "未完成"
        if not ok and record.get("state_error"):
            status = "结果保存失败"
        elif not ok and account.get("status") == "needs_login":
            status = "需要重新扫码"
        elif not ok and reason in {"cancelled", "superseded", "disabled", "interrupted"}:
            status = "已停止" if reason == "cancelled" else "中断"
            interrupted += 1
        elif not ok and reason in {"payload_invalid", "no_synckey"}:
            status = "参数损坏"
        elif not ok and reason in {"late_start", "deadline"}:
            status = "未运行"
            not_run += 1
        elif not record:
            progress = (account.get("extra") or {}).get("progress") or {}
            if progress.get("read_count"):
                status = "中断"
                interrupted += 1
            else:
                status = "未运行"
                not_run += 1
        lines.append(f"{account.get('label') or account.get('id')}：{count / 2:g} / {target / 2:g} 分，{status}")
    tail = f"，{interrupted} 中断，{not_run} 未运行" if interrupted or not_run else ""
    title = f"{DEFAULT_SUBJECT_PREFIX} 今日阅读 {completed}/{len(enabled)} 账户完成，{total_reads / 2:g} 分钟{tail}"
    return scrub(title), scrub("\n".join(lines) or "没有可运行账户，打开控制台扫码绑定。")


ALHAITHAM_MEME_LINK = "https://www.miyoushe.com/ys/article/61444429"
ALHAITHAM_LINES = {
    "rebind": "麻烦事。",
    "params": "失策。",
    "changed": "计划有变。",
    "state": "预期之外…",
    "stall": "一旦秩序被破坏，其后果会迅速蔓延。",
    "warm": "我需要多花点时间。",
    "fallback": "比起辞藻的包装，我更喜欢用事实说话。",
}


def _alhaitham_line(subject: str, reason: str = "", *, state_error: bool = False) -> str:
    if subject == "阅读停摆提醒":
        return ALHAITHAM_LINES["stall"]
    if subject.startswith("保活"):
        return ALHAITHAM_LINES["warm"]
    if state_error or subject == "阅读结果保存失败":
        return ALHAITHAM_LINES["state"]
    if reason in {"cancelled", "superseded", "disabled", "interrupted", "interrupted_timeout", "deadline", "late_start"}:
        return ALHAITHAM_LINES["changed"]
    if reason in {"payload_invalid", "no_synckey"}:
        return ALHAITHAM_LINES["params"]
    if subject in {"需要重新扫码", "阅读失败", "自动取参需重试"}:
        return ALHAITHAM_LINES["rebind"]
    return ALHAITHAM_LINES["fallback"]


def _alhaitham_hint(subject: str, reason: str) -> str:
    if reason in {"payload_invalid", "no_synckey"}:
        return "打开控制台，重新自动获取阅读参数后再试。"
    if subject == "阅读停摆提醒":
        return "检查 read / warm workflow 是否连续失败，以及账户是否需要重新扫码。"
    if reason in {"cancelled", "superseded", "disabled", "interrupted", "interrupted_timeout", "deadline", "late_start"}:
        return "本批已停止或被替换；下一次计划会重新尝试，无需重复扫码。"
    return "查看 read workflow 日志；若提示登录失效，请在控制台重新扫码。"


def render_failure(account_label: str, reason: str, hint: str = "", subject: str = "需要重新扫码") -> tuple[str, str]:
    title = f"{DEFAULT_SUBJECT_PREFIX} {subject}：{account_label}"
    lines = [f"账户：{account_label}", f"原因：{reason or '未提供'}"]
    if hint:
        lines.append(f"建议：{hint}")
    else:
        lines.append(f"建议：{_alhaitham_hint(subject, reason)}")
    lines.append(f"——艾尔海森：{_alhaitham_line(subject, reason)}")
    lines.append(f"Q版表情包：{ALHAITHAM_MEME_LINK}")
    return scrub(title), scrub("\n".join(lines))


def render_read_alert(record: Mapping) -> tuple[str, str]:
    label = str(record.get("label") or record.get("account_id") or "账户")
    reason = str(record.get("reason") or "")
    count = int(record.get("read_count") or 0)
    target = int(record.get("target_count") or 0)
    recovered = count >= target and int(record.get("exit_code", 0)) == 0
    if record.get("level") == "L3" and reason in {"payload_invalid", "no_synckey"}:
        status, subject = "自动取参需重试", "自动取参需重试"
    elif record.get("level") == "L3":
        status, subject = "需要重新扫码", "需要重新扫码"
    elif record.get("state_error"):
        status, subject = "阅读结果保存失败", "阅读失败"
    elif reason in {"payload_invalid", "no_synckey"}:
        status, subject = "参数损坏", "阅读失败"
    elif reason in {"cancelled", "superseded", "disabled", "interrupted", "interrupted_timeout", "deadline", "late_start"}:
        status, subject = "阅读已停止", "阅读失败"
    elif recovered:
        status, subject = "阅读已恢复", "阅读恢复"
    else:
        status, subject = "阅读未完成", "阅读失败"
    title = f"{DEFAULT_SUBJECT_PREFIX} {status}：{label}"
    lines = [
        f"状态：{status}",
        f"进度：{count}/{target} 次",
        f"原因：{reason or '未提供'}",
        f"建议：{_alhaitham_hint(subject, reason)}",
        f"——艾尔海森：{_alhaitham_line(subject, reason, state_error=bool(record.get('state_error')))}",
        f"Q版表情包：{ALHAITHAM_MEME_LINK}",
    ]
    return scrub(title), scrub("\n".join(lines))


def render_test(channel: str) -> tuple[str, str]:
    return f"{DEFAULT_SUBJECT_PREFIX} 测试通知（{channel}）", f"这是一条来自 wxread 的测试消息：{channel} 通道可用。"


def _post(url: str, body: bytes, headers: Mapping[str, str]) -> str:
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            return response.read(8192).decode("utf-8", "replace")
    except Exception as exc:  # 网络/证书/超时统一收口
        raise NotifyError(f"HTTP通知请求失败（{type(exc).__name__}）") from exc


def send_email(cfg: Mapping, title: str, text: str) -> str:
    host = (cfg.get("host") or "").strip()
    user = (cfg.get("user") or "").strip()
    password = cfg.get("password") or ""
    to = cfg.get("to") or user
    if not host or not user or not password:
        raise NotifyError("邮件配置缺少 host/user/password")
    port = int(cfg.get("port") or 465)
    message = MIMEText(scrub(text), "plain", "utf-8")
    message["Subject"] = Header(scrub(title), "utf-8")
    message["From"] = formataddr(("wxread", user))
    message["To"] = to
    try:
        if port == 587:
            server = smtplib.SMTP(host, port, timeout=HTTP_TIMEOUT)
            server.starttls()
        else:
            server = smtplib.SMTP_SSL(host, port, timeout=HTTP_TIMEOUT)
        with server:
            server.login(user, password)
            server.sendmail(user, [item.strip() for item in to.split(",") if item.strip()], message.as_string())
    except Exception as exc:
        raise NotifyError(f"{type(exc).__name__}: {exc}") from exc
    return ""


def send_pushplus(cfg: Mapping, title: str, text: str) -> str:
    token = (cfg.get("token") or "").strip()
    if not token:
        raise NotifyError("PushPlus 缺少 token")
    body = json.dumps(
        {"token": token, "title": scrub(title), "content": scrub(text), "template": "txt"},
        ensure_ascii=False,
    ).encode("utf-8")
    raw = _post("https://www.pushplus.plus/send", body, {"Content-Type": "application/json"})
    return "" if '"code":200' in raw.replace(" ", "") else raw[:200]


def send_feishu(cfg: Mapping, title: str, text: str) -> str:
    webhook = (cfg.get("webhook") or "").strip()
    if not webhook:
        raise NotifyError("飞书缺少 webhook")
    payload = {"msg_type": "text", "content": {"text": f"{scrub(title)}\n{scrub(text)}"}}
    secret = str(cfg.get("secret") or "")
    if secret:
        timestamp = str(int(time.time()))
        signing_key = f"{timestamp}\n{secret}".encode("utf-8")
        payload.update({"timestamp": timestamp, "sign": base64.b64encode(hmac.new(signing_key, b"", hashlib.sha256).digest()).decode()})
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    raw = _post(webhook, body, {"Content-Type": "application/json"})
    try:
        response = json.loads(raw)
    except ValueError:
        raise NotifyError("飞书响应不是JSON")
    return "" if response.get("code", response.get("StatusCode")) == 0 else str(response.get("msg") or response.get("StatusMessage") or "飞书接口返回失败")[:200]


def send_telegram(cfg: Mapping, title: str, text: str) -> str:
    token = (cfg.get("bot_token") or "").strip()
    chat_id = str(cfg.get("chat_id") or "").strip()
    if not token or not chat_id:
        raise NotifyError("Telegram 缺少 bot_token/chat_id")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = urllib.parse.urlencode(
        {"chat_id": chat_id, "text": f"{scrub(title)}\n{scrub(text)}", "disable_web_page_preview": "true"}
    ).encode("utf-8")
    raw = _post(url, body, {"Content-Type": "application/x-www-form-urlencoded"})
    return "" if '"ok":true' in raw.replace(" ", "") else raw[:200]


_SENDERS = {
    "email": send_email,
    "pushplus": send_pushplus,
    "feishu": send_feishu,
    "telegram": send_telegram,
}


def send(channel: str, cfg: Mapping, title: str, text: str) -> NotifyResult:
    sender = _SENDERS.get(channel)
    if sender is None:
        return NotifyResult(channel, False, f"未知渠道 {channel}")
    try:
        leftover = sender(cfg, title, text)
    except (NotifyError, ValueError, TypeError) as exc:
        return NotifyResult(channel, False, str(exc))
    if leftover:
        return NotifyResult(channel, False, f"接口返回异常：{leftover}")
    return NotifyResult(channel, True)


def dispatch(settings: Mapping, title: str, text: str, channels: list[str] | None = None) -> list[NotifyResult]:
    """按 settings.notifications 发一遍；未启用则返回空列表（不是错误）。"""
    block = dict(settings.get("notifications") or {})
    if not block.get("enabled"):
        return []
    wanted = channels or list(block.get("channels") or [])
    results: list[NotifyResult] = []
    for channel in wanted:
        if channel not in CHANNELS:
            results.append(NotifyResult(channel, False, "未支持的渠道"))
            continue
        try:
            results.append(send(channel, dict(block.get(channel) or {}), scrub(title), scrub(text)))
        except Exception as exc:
            results.append(NotifyResult(channel, False, scrub(str(exc))))
    return results
