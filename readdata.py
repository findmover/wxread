# readdata.py 通过微信读书官方 Agent Gateway 查询阅读统计
import json
import logging
import time
from datetime import datetime, timedelta, timezone

import requests

GATEWAY_URL = "https://i.weread.qq.com/api/agent/gateway"
READDATA_API = "/readdata/detail"
# 与官方 Skill 的版本保持一致，服务端升级时同步修改
SKILL_VERSION = "1.0.6"
# 微信读书统计按中国时区计算，固定 UTC+8，避免容器缺少 tzdata
CHINA_TZ = timezone(timedelta(hours=8))
REQUEST_TIMEOUT = (10, 30)
QUERY_RETRIES = 3
RETRY_DELAY = 5


class ReadDataError(RuntimeError):
    """阅读统计查询失败"""


def today_start_timestamp(now=None):
    """返回中国时区今天 00:00 的时间戳（秒）"""
    if now is None:
        now = datetime.now(CHINA_TZ)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=CHINA_TZ)
    start = now.astimezone(CHINA_TZ).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return int(start.timestamp())


def _to_seconds(value):
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


def _bucket_timestamp(key):
    try:
        timestamp = int(float(key))
    except (TypeError, ValueError):
        return None
    if timestamp > 10 ** 11:  # 兼容毫秒时间戳
        timestamp //= 1000
    return timestamp


def parse_today_seconds(payload, now=None):
    """从 /readdata/detail 回包中解析今日阅读时长（秒）

    官方接口的 readTimes 按天分桶，key 为当天 00:00 的时间戳，value 为秒数。
    其中包含文字阅读与听书时长，统计口径以官方服务端为准。
    """
    if not isinstance(payload, dict):
        return 0

    body = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    read_times = body.get("readTimes")
    if not isinstance(read_times, dict) or not read_times:
        read_times = body.get("dailyReadTimes")
    if not isinstance(read_times, dict):
        return 0

    today = datetime.fromtimestamp(today_start_timestamp(now), CHINA_TZ).date()
    total = 0
    for key, value in read_times.items():
        timestamp = _bucket_timestamp(key)
        if timestamp is None:
            continue
        if datetime.fromtimestamp(timestamp, CHINA_TZ).date() == today:
            total += _to_seconds(value)
    return total


def _extract_error(payload):
    """兼容顶层和 data 内层的错误码"""
    candidates = [payload]
    if isinstance(payload.get("data"), dict):
        candidates.append(payload["data"])
    for item in candidates:
        errcode = item.get("errcode", item.get("errCode"))
        if errcode not in (None, 0, "0"):
            message = (
                item.get("errmsg") or item.get("errMsg") or item.get("msg") or ""
            )
            return errcode, message
    return None, ""


def query_readdata(api_key, mode="weekly", base_time=0):
    """调用官方 Agent Gateway 查询阅读统计详情"""
    if not api_key:
        raise ReadDataError("未配置 WEREAD_API_KEY")

    request_body = {
        "api_name": READDATA_API,
        "mode": mode,
        "baseTime": int(base_time),
        "skill_version": SKILL_VERSION,
    }
    request_headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    last_error = None
    for attempt in range(1, QUERY_RETRIES + 1):
        try:
            response = requests.post(
                GATEWAY_URL,
                headers=request_headers,
                data=json.dumps(request_body, ensure_ascii=False).encode("utf-8"),
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            logging.warning(
                "阅读统计查询失败（%d/%d）：%s", attempt, QUERY_RETRIES, exc
            )
            if attempt < QUERY_RETRIES:
                time.sleep(RETRY_DELAY * attempt)
            continue

        if not isinstance(payload, dict):
            raise ReadDataError(
                f"阅读统计接口返回了非对象响应：{type(payload).__name__}"
            )

        errcode, errmsg = _extract_error(payload)
        if errcode is not None:
            raise ReadDataError(
                f"阅读统计接口返回错误：errcode={errcode}，{errmsg}".strip()
            )
        logging.debug("readdata response: %s", payload)
        return payload

    raise ReadDataError(f"阅读统计接口请求失败：{last_error}")


def get_today_read_seconds(api_key, now=None):
    """查询今日阅读/收听时长（秒）"""
    payload = query_readdata(api_key, mode="weekly")
    return parse_today_seconds(payload, now=now)


def plan_read_rounds(today_seconds, target_seconds, seconds_per_round, max_rounds=0):
    """按剩余时长计算本次需要阅读的次数，返回 (次数, 剩余秒数)"""
    remaining = max(0, int(target_seconds) - int(today_seconds))
    if remaining <= 0:
        return 0, 0

    seconds_per_round = max(1, int(seconds_per_round))
    rounds = (remaining + seconds_per_round - 1) // seconds_per_round
    if max_rounds > 0:
        rounds = min(rounds, max_rounds)
    return max(1, rounds), remaining


def format_duration(seconds):
    """把秒数格式化为便于阅读的中文时长"""
    seconds = max(0, int(seconds))
    hours, remainder = divmod(seconds, 3600)
    minutes = remainder // 60
    if hours and minutes:
        return f"{hours} 小时 {minutes} 分钟"
    if hours:
        return f"{hours} 小时"
    if minutes:
        return f"{minutes} 分钟"
    return f"{seconds} 秒"
