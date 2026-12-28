# config.py 自定义配置,包括阅读次数、推送token的填写
import json
import os
import re


def _env_int(name, default):
    """读取整数环境变量，非法值回退默认值"""
    value = os.getenv(name)
    if value in (None, ''):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


"""
可修改区域
默认使用本地值如果不存在从环境变量中获取值
"""

# 阅读次数 默认40次/20分钟
READ_NUM = int(os.getenv('READ_NUM') or 40)
# 官方 Skill API Key（wrk- 开头），配置后按今日阅读时长判断是否继续阅读
WEREAD_API_KEY = (os.getenv('WEREAD_API_KEY') or '').strip()
# 今日目标阅读时长（分钟），0 表示不启用，仍按 READ_NUM 固定次数执行
DAILY_TARGET_MINUTES = max(0, _env_int('DAILY_TARGET_MINUTES', 0))
# 固定只读抓包命令里的书：0=原来的随机书籍逻辑（默认），1=只读 curl 里的书
PIN_BOOK = (os.getenv('PIN_BOOK') or '0').strip().lower() in ('1', 'true', 'yes', 'on')
# 需要推送时可选，可选pushplus、wxpusher、telegram
PUSH_METHOD = "" or os.getenv('PUSH_METHOD')
# pushplus推送时需填
PUSHPLUS_TOKEN = "" or os.getenv("PUSHPLUS_TOKEN")
# telegram推送时需填
TELEGRAM_BOT_TOKEN = "" or os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = "" or os.getenv("TELEGRAM_CHAT_ID")
# wxpusher推送时需填
WXPUSHER_SPT = "" or os.getenv("WXPUSHER_SPT")
# SeverChan推送时需填
SERVERCHAN_SPT = "" or os.getenv("SERVERCHAN_SPT")
# SMTP 邮件推送时需填
SMTP_SERVER = os.getenv("SMTP_SERVER") or ""
SMTP_SSL = (os.getenv("SMTP_SSL") or "true").strip().lower() in ("1", "true", "yes", "on")
SMTP_EMAIL = os.getenv("SMTP_EMAIL") or ""
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD") or ""
SMTP_NAME = (os.getenv("SMTP_NAME") or "WeRead").strip() or "WeRead"


# read接口的bash命令，本地部署时可对应替换headers、cookies
curl_str = os.getenv('WXREAD_CURL_BASH')

# headers、cookies是一个省略模版，本地或者docker部署时对应替换
cookies = {
    'RK': 'oxEY1bTnXf',
    'ptcz': '53e3b35a9486dd63c4d06430b05aa169402117fc407dc5cc9329b41e59f62e2b',
    'pac_uid': '0_e63870bcecc18',
    'iip': '0',
    '_qimei_uuid42': '183070d3135100ee797b08bc922054dc3062834291',
    'wr_avatar': 'https%3A%2F%2Fthirdwx.qlogo.cn%2Fmmopen%2Fvi_32%2FeEOpSbFh2Mb1bUxMW9Y3FRPfXwWvOLaNlsjWIkcKeeNg6vlVS5kOVuhNKGQ1M8zaggLqMPmpE5qIUdqEXlQgYg%2F132',
    'wr_gender': '0',
}

headers = {
    'accept': 'application/json, text/plain, */*',
    'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6,ko;q=0.5',
    'baggage': 'sentry-environment=production,sentry-release=dev-1730698697208,sentry-public_key=ed67ed71f7804a038e898ba54bd66e44,sentry-trace_id=1ff5a0725f8841088b42f97109c45862',
    'user-agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0',
}


# 书籍
book = [
    "36d322f07186022636daa5e","6f932ec05dd9eb6f96f14b9","43f3229071984b9343f04a4","d7732ea0813ab7d58g0184b8",
    "3d03298058a9443d052d409","4fc328a0729350754fc56d4","a743220058a92aa746632c0","140329d0716ce81f140468e",
    "1d9321c0718ff5e11d9afe8","ff132750727dc0f6ff1f7b5","e8532a40719c4eb7e851cbe","9b13257072562b5c9b1c8d6"
]

# 章节
chapter = [
    "ecc32f3013eccbc87e4b62e","a87322c014a87ff679a21ea","e4d32d5015e4da3b7fbb1fa","16732dc0161679091c5aeb1",
    "8f132430178f14e45fce0f7","c9f326d018c9f0f895fb5e4","45c322601945c48cce2e120","d3d322001ad3d9446802347",
    "65132ca01b6512bd43d90e3","c20321001cc20ad4d76f5ae","c51323901dc51ce410c121b","aab325601eaab3238922e53",
    "9bf32f301f9bf31c7ff0a60","c7432af0210c74d97b01b1c","70e32fb021170efdf2eca12","6f4322302126f4922f45dec"
]

"""
建议保留区域|默认读三体，其它书籍自行测试时间是否增加
"""
data = {
    "appId": "wb182564874603h266381671",
    "b": "ce032b305a9bc1ce0b0dd2a",
    "c": "7f632b502707f6ffaa6bf2e",
    "ci": 27,
    "co": 389,
    "sm": "19聚会《三体》网友的聚会地点是一处僻静",
    "pr": 74,
    "rt": 15,
    "ts": 1744264311434,
    "rn": 466,
    "sg": "2b2ec618394b99deea35104168b86381da9f8946d4bc234e062fa320155409fb",
    "ct": 1744264311,
    "ps": "4ee326507a65a465g015fae",
    "pc": "aab32e207a65a466g010615",
    "s": "36cc0815"
}


def convert(curl_command):
    """提取bash接口中的headers与cookies
    支持 -H 'Cookie: xxx' 和 -b 'xxx' 两种方式的cookie提取
    """
    # 提取 headers
    headers_temp = {}
    for match in re.findall(r"-H '([^:]+): ([^']+)'", curl_command):
        headers_temp[match[0]] = match[1]

    # 提取 cookies
    cookies = {}
    
    # 从 -H 'Cookie: xxx' 提取
    cookie_header = next((v for k, v in headers_temp.items() 
                         if k.lower() == 'cookie'), '')
    
    # 从 -b 'xxx' 提取
    cookie_b = re.search(r"-b '([^']+)'", curl_command)
    cookie_string = cookie_b.group(1) if cookie_b else cookie_header
    
    # 解析 cookie 字符串
    if cookie_string:
        for cookie in cookie_string.split('; '):
            if '=' in cookie:
                key, value = cookie.split('=', 1)
                cookies[key.strip()] = value.strip()
    
    # 移除 headers 中的 Cookie/cookie
    headers = {k: v for k, v in headers_temp.items() 
              if k.lower() != 'cookie'}

    return headers, cookies


# read 请求 body 中与“哪本书、哪一章”相关的字段
CURL_BODY_FIELDS = ('b', 'c', 'ci', 'co', 'sm', 'pr', 'ps', 'pc')


def extract_curl_body(curl_command):
    """从 curl 命令中提取 read 接口的 JSON body

    优先按 JSON 解析；解析失败时用正则兜底提取关键字段。
    """
    if not curl_command:
        return {}

    patterns = (
        r"--data-raw\s+\$?'([^']*)'",
        r'--data-raw\s+"([^"]*)"',
        r"--data-binary\s+\$?'([^']*)'",
        r'--data-binary\s+"([^"]*)"',
        r"--data\s+\$?'([^']*)'",
        r'--data\s+"([^"]*)"',
        r"(?:^|\s)-d\s+\$?'([^']*)'",
        r'(?:^|\s)-d\s+"([^"]*)"',
    )
    raw = ""
    for pattern in patterns:
        match = re.search(pattern, curl_command, re.S)
        if match:
            raw = match.group(1)
            break
    if not raw:
        return {}

    try:
        body = json.loads(raw)
    except json.JSONDecodeError:
        body = {}
        for key in CURL_BODY_FIELDS:
            match = re.search(rf'"{key}"\s*:\s*"([^"]*)"', raw)
            if match:
                body[key] = match.group(1)
                continue
            match = re.search(rf'"{key}"\s*:\s*(-?\d+)', raw)
            if match:
                body[key] = int(match.group(1))
    return body if isinstance(body, dict) else {}


headers, cookies = convert(curl_str) if curl_str else (headers, cookies)
curl_body = extract_curl_body(curl_str)

# 抓包 body 里的书籍信息，PIN_BOOK=1 时使用
PIN_DATA = {
    key: curl_body[key]
    for key in CURL_BODY_FIELDS
    if curl_body.get(key) not in (None, '')
}
