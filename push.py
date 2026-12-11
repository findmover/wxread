import json
import logging
import os
import random
import time

import requests

from config import (
    PUSHPLUS_TOKEN,
    SERVERCHAN_SPT,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    WXPUSHER_SPT,
)

logger = logging.getLogger(__name__)


def _mask(text, *secrets):
    """把文本中的敏感信息（token / sendkey）替换为 ***，避免写进日志。"""
    result = str(text)
    for secret in secrets:
        if secret:
            result = result.replace(str(secret), "***")
    return result


class PushNotification:
    def __init__(self):
        self.pushplus_url = "https://www.pushplus.plus/send"
        self.telegram_url = "https://api.telegram.org/bot{}/sendMessage"
        self.server_chan_url = "https://sctapi.ftqq.com/{}.send"
        self.wxpusher_simple_url = "https://wxpusher.zjiecode.com/api/send/message/{}/{}"
        self.headers = {"Content-Type": "application/json"}
        # 代理只给 Telegram 用：从 TELEGRAM_PROXY 读取，默认不启用。
        # 不使用全局 http_proxy/https_proxy，避免影响其它推送渠道和主阅读逻辑。
        tg_proxy = (os.getenv("TELEGRAM_PROXY") or "").strip()
        self.telegram_proxies = {"http": tg_proxy, "https": tg_proxy} if tg_proxy else None

    def push_pushplus(self, content, token, is_success):
        attempts = 5
        title = f"微信阅读-{'成功' if is_success else '失败'}"
        for attempt in range(attempts):
            try:
                response = requests.post(
                    self.pushplus_url,
                    data=json.dumps({"token": token, "title": title,"content": content,}).encode("utf-8"),headers=self.headers,timeout=10,)
                response.raise_for_status()
                logger.info("PushPlus 响应: %s", _mask(response.text, token))
                return True
            except requests.exceptions.RequestException as exc:
                logger.error("PushPlus 推送失败: %s", _mask(exc, token))
                if attempt < attempts - 1:
                    sleep_time = random.randint(180, 360)
                    logger.info("%d 秒后重试...", sleep_time)
                    time.sleep(sleep_time)
        return False

    def push_telegram(self, content, bot_token, chat_id):
        url = self.telegram_url.format(bot_token)
        payload = {"chat_id": chat_id, "text": content}

        try:
            response = requests.post(url, json=payload, proxies=self.telegram_proxies, timeout=30)
            logger.info("Telegram 响应: %s", _mask(response.text, bot_token))
            response.raise_for_status()
            return True
        except Exception as exc:
            logger.error("Telegram 代理发送失败: %s", _mask(exc, bot_token))
            try:
                response = requests.post(url, json=payload, timeout=30)
                response.raise_for_status()
                return True
            except Exception as inner_exc:
                logger.error("Telegram 发送失败: %s", _mask(inner_exc, bot_token))
                return False

    def push_wxpusher(self, content, spt):
        attempts = 5
        url = self.wxpusher_simple_url.format(spt, content)

        for attempt in range(attempts):
            try:
                response = requests.get(url, timeout=10)
                response.raise_for_status()
                logger.info("WxPusher 响应: %s", _mask(response.text, spt))
                return True
            except requests.exceptions.RequestException as exc:
                logger.error("WxPusher 推送失败: %s", _mask(exc, spt))
                if attempt < attempts - 1:
                    sleep_time = random.randint(180, 360)
                    logger.info("%d 秒后重试...", sleep_time)
                    time.sleep(sleep_time)
        return False

    def push_serverChan(self, content, spt, is_success):
        attempts = 5
        url = self.server_chan_url.format(spt)

        title = f"微信阅读-{'成功' if is_success else '失败'}"

        for attempt in range(attempts):
            try:
                response = requests.post(
                    url,
                    data=json.dumps({"title": title, "desp": content}).encode("utf-8"),
                    headers=self.headers,
                    timeout=10,
                )
                response.raise_for_status()
                logger.info("ServerChan 响应: %s", _mask(response.text, spt))
                return True
            except requests.exceptions.RequestException as exc:
                logger.error("ServerChan 推送失败: %s", _mask(exc, spt))
                if attempt < attempts - 1:
                    sleep_time = random.randint(180, 360)
                    logger.info("%d 秒后重试...", sleep_time)
                    time.sleep(sleep_time)
        return False


def push(content, method, is_success = True):
    """按 method 推送，支持逗号分隔的多渠道。

    method 可以是单个渠道，也可以是逗号分隔的多个渠道，
    例如 "serverchan,telegram"。每个渠道独立调用，某一渠道
    抛异常不会影响其它渠道继续推送；任一渠道成功即返回 True。
    """
    notifier = PushNotification()

    if method in (None, ""):
        logger.warning("未配置推送渠道，跳过推送。")
        return False

    # 同时兼容中英文逗号
    methods = [
        m.strip().lower()
        for m in str(method).replace('，', ',').split(',')
        if m.strip()
    ]
    if not methods:
        logger.warning("未配置有效的推送渠道，跳过推送。")
        return False

    handlers = {
        "pushplus": lambda: notifier.push_pushplus(content, PUSHPLUS_TOKEN, is_success),
        "telegram": lambda: notifier.push_telegram(content, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID),
        "wxpusher": lambda: notifier.push_wxpusher(content, WXPUSHER_SPT),
        "serverchan": lambda: notifier.push_serverChan(content, SERVERCHAN_SPT, is_success),
    }

    results = []
    for m in methods:
        handler = handlers.get(m)
        if handler is None:
            logger.warning("无效的通知渠道 '%s'，已跳过。支持：pushplus、telegram、wxpusher、serverchan", m)
            results.append(False)
            continue
        try:
            results.append(bool(handler()))
        except Exception as exc:
            # 单个渠道异常不应中断其它渠道；日志统一脱敏
            logger.error("推送渠道 '%s' 发生未预期错误，已跳过：%s", m, _mask(exc, PUSHPLUS_TOKEN, SERVERCHAN_SPT, TELEGRAM_BOT_TOKEN, WXPUSHER_SPT))
            results.append(False)

    logger.info("推送结果：%s", results)
    return any(results)  # 只要有一个渠道成功即视为成功
