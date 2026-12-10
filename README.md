# 更新第三版，提高读书稳定程度，最大限量保持cookie有效时间，欢迎fork！

## 项目介绍 📚

这个脚本主要是为了在微信读书的阅读**挑战赛中刷时长**和**保持天数**。由于本人偶尔看书时未能及时签到，导致入场费打了水漂。网上找了一些，发现高赞的自动阅读需要挂阅读器模拟或者用ADB模拟，实现一点也不优雅。因此，我决定编写一个自动化脚本。通过对官网接口的抓包和JS逆向分析实现。

该脚本具备以下功能：

- **阅读时长调节**：默认计入排行榜和挑战赛，时长可调节，默认 20 分钟（40 次）。
- **今日时长智能补差**：配置官方 Skill API Key 后，先查询今日累计阅读时长，只补差额；已达标直接跳过。
- **固定书籍（可选）**：配置 `PIN_BOOK=1` 后，只读抓包命令里的那本书，不再随机切换；默认 `0` 仍保持原来的随机书籍/章节逻辑。
- **失败通知**：固定书籍时若解析不到书籍信息，或连续 3 次阅读失败，脚本会报错并推送通知，而不是静默继续。
- **定时运行推送**：可部署在GitHub Action/服务器上，支持每天定时运行并推送结果到微信。
- **Cookie自动更新**：脚本能自动获取并更新Cookie，一次部署后面无需其它操作。
- **轻量化设计**：本脚本实现了轻量化的编写，部署服务器/GIthub action后到点运行，无需额外硬件。

***
## 操作步骤 🛠️

### 抓包准备

脚本逻辑还是比较简单的，`main.py`与`push.py`代码不需要改动。在微信阅读官网 [微信读书](https://weread.qq.com/) 搜索【三体】点开阅读点击下一页进行抓包，抓到`read`接口 `https://weread.qq.com/web/book/read`，如果返回格式正常（如：

```json
{
  "succ": 1,
  "synckey": 564589834
}
```
右键复制为Bash格式。

> **书籍提示**：默认保持原来的随机书籍/章节逻辑；若设置 `PIN_BOOK=1`，脚本只使用这条 curl 请求里的 `b`（书籍）和 `c`（章节），不会读取其他书。此时请先在**你想固定的那本书**的阅读页面抓包；想换书时，重新在该书页面抓一次 `read` 请求并更新 `WXREAD_CURL_BASH` 即可。若 `PIN_BOOK=1` 但 curl 中解析不到 `b`/`c`，脚本会报错并推送通知，不会继续阅读。

### 方法一： GitHub Action部署运行（GitHub运行）


- Fork这个仓库后，先打开 fork 的 **Actions** 页面，启用 `wxread` workflow；公开仓库 fork 后，定时 workflow 默认不会自动启用。
- 在仓库 **Settings** -> 左侧列表中的 **Secrets and variables** -> **Actions**，然后在右侧的 **Repository secrets** 中添加如下值：
  - `WXREAD_CURL_BASH`：上面抓read接口后转换为curl_bash的数据。
  - `WEREAD_API_KEY`（可选）：微信读书官方 Skill API Key（`wrk-` 开头），配置后启用“今日阅读时长”判断。
  - `PUSH_METHOD`：推送方法，4选1推送方式（pushplus、wxpusher、telegram、serverChan）。
  - `PUSHPLUS_TOKEN` or `WXPUSHER_SPT` or `TELEGRAM_BOT_TOKEN`&`TELEGRAM_CHAT_ID` or `SERVERCHAN_SPT`: 选择推送后填写对应token。
  
- 在 **Variables** 部分，最下方添加变量：
  - `READ_NUM`：设定每次阅读的目标次数（未启用今日时长目标时使用）。
  - `DAILY_TARGET_MINUTES`：今日目标阅读时长（分钟），`0` 表示不启用。
  - `PIN_BOOK`：是否只读抓包里的书，`0`=随机书籍（默认），`1`=只读抓包书。


- 基本释义：

| key                        | Value                               | 说明                                                         | 属性      |
| ------------------------- | ---------------------------------- | ------------------------------------------------------------ | --------- |
| `WXREAD_CURL_BASH`         | `read` 接口 `curl_bash`数据 | **必填**，必须提供有效指令                                   | secrets   |
| `READ_NUM`                 | 阅读次数（每次 30 秒）              | **可选**，阅读时长，默认 20 分钟                           | variables |
| `WEREAD_API_KEY`           | `wrk-` 开头的 API Key              | **可选**，官方 Skill Key；配置后启用今日时长判断 | secrets   |
| `DAILY_TARGET_MINUTES`     | 分钟数，如 `30`                     | **可选**，今日目标时长，`0`=不启用 | variables |
| `PIN_BOOK`                 | `0` / `1`                          | **可选**，`0`=随机书籍（默认），`1`=只读抓包里的书 | variables |
| `PUSH_METHOD`              | `pushplus`/`wxpusher`/`telegram`/`serverchan`    | **可选**，推送方式，4选1，默认不推送                                       |    secrets     |
| `PUSHPLUS_TOKEN`           | PushPlus 的 token                   | 当 `PUSH_METHOD=pushplus` 时必填，[获取地址](https://www.pushplus.plus/uc.html) | secrets   |
| `WXPUSHER_SPT`             | WxPusher 的token                    | 当 `PUSH_METHOD=wxpusher` 时必填，[获取地址](https://wxpusher.zjiecode.com/docs/#/?id=获取spt) | secrets   |
| `TELEGRAM_BOT_TOKEN`  <br>`TELEGRAM_CHAT_ID`   <br>`http_proxy`/`https_proxy`（可选）| 群组id以及机器人token                 | 当 `PUSH_METHOD=telegram` 时必填，[配置文档](https://www.nodeseek.com/post-22475-1) | secrets   |
| `SERVERCHAN_SPT`          | serverchan 的 SendKey               | 当 `PUSH_METHOD=serverchan` 时必填，[获取地址](https://sct.ftqq.com/sendkey) | secrets   |

**重要：除了按上表标注配置在 variables 的项，其它都配置在 secrets 里；需要推送时 `PUSH_METHOD` 是必填的。**

**今日阅读时长说明：** 该功能通过微信读书官方 Skill 接口（`/readdata/detail`）查询今日累计阅读/收听时长。只配置 `WEREAD_API_KEY` 不会改变行为；还需要把 `DAILY_TARGET_MINUTES` 设为大于 0。未配置 API Key 时脚本完全回退到旧的 `READ_NUM` 固定次数逻辑。每次阅读按 30 秒估算，每 5 次重新校准一次，所以通常只会比目标多读几十秒。

**固定书籍说明：** 默认 `PIN_BOOK=0`，保持原来的随机书籍/章节逻辑；设置 `PIN_BOOK=1` 后每次请求都使用 `WXREAD_CURL_BASH` 里的 `b`/`c`。若 curl 中解析不到书籍信息，启动即报错并推送；若固定书目连续 3 次阅读接口失败，也会报错并推送，不会静默继续。

### 视频教程

[![视频教程](https://github.com/user-attachments/assets/ec144869-3dbb-40fe-9bc5-f8bf1b5fce3c)](https://www.bilibili.com/video/BV1kJ6gY3En3/ "点击查看视频")


### 方法二： 服务器运行（docker部署）

**步骤1：** 创建 docker-compose.yml 文件

```yaml
services:
  wxread:
    image: ghcr.io/findmover/wxread:latest
    container_name: wxread
    restart: unless-stopped

    environment:
      TZ: "Asia/Shanghai"
      
      # 阅读次数（每次 30 秒），默认40为20分钟
      READ_NUM: 40

      # 官方 Skill API Key（可选）；配合 DAILY_TARGET_MINUTES 使用
      WEREAD_API_KEY: ""
      # 今日目标阅读时长（分钟），0=不启用
      DAILY_TARGET_MINUTES: 0
      # 只读抓包里的书：0=随机（默认），1=只读 curl 里的书（解析不到会报错推送）
      PIN_BOOK: 0
      
      # 微信读书 curl bash 命令（必需）
      # 默认随机书籍；PIN_BOOK=1 时只读这条 curl 里的书，换书请重新抓包
      # 使用 | 表示多行字符串，下一行开始粘贴完整的 curl 命令
      WXREAD_CURL_BASH: |
        curl 'https://weread.qq.com/web/book/read' \
        -H 'accept: application/json, text/plain, */*' \
        .....
      
      # 定时任务时间（Cron 表达式）
      CRON_SCHEDULE: "0 1 * * *"
      
      # 可选配置：推送方式 (bark/pushplus/wxpusher/telegram/serverchan)
      PUSH_METHOD: ""
      # Bark 推送配置
      BARK_DEVICE_KEY: ""
      BARK_SERVER_URL: "https://api.day.app"
      BARK_LEVEL: "active"
      # PushPlus 推送配置
      PUSHPLUS_TOKEN: ""
      # Telegram 推送配置
      TELEGRAM_BOT_TOKEN: ""
      TELEGRAM_CHAT_ID: ""
      # WxPusher 推送配置
      WXPUSHER_SPT: ""
      # ServerChan 推送配置
      SERVERCHAN_SPT: ""
```

**Cron 定时任务配置：**
- `0 1 * * *` - 每天凌晨1点（默认）
- `0 */6 * * *` - 每6小时
- `30 8 * * *` - 每天早上8:30

**步骤2：** 启动容器

```bash
docker-compose up -d
```

**步骤3：** 查看日志和测试

```bash
# 查看日志
docker-compose logs -f

# 测试运行
docker-compose exec wxread python /app/main.py
```

**Docker 说明：**
- 镜像地址：`ghcr.io/findmover/wxread:latest`
- 支持多架构：linux/amd64 和 linux/arm64
- 推送代码到仓库会自动构建最新镜像

***
## Attention 📢

1. **签到次数调整**：只需签到完成挑战赛可以将`num`次数从120调整为2，每次`num`为30秒，200即100分钟。
   
2. **解决阅读时间问题**：对于issue中提出的“阅读时间没有增加”，“增加时间与刷的时间不对等”建议保留`config.py`中的【data】字段，默认阅读三体，其它书籍自行测试。

3. **GitHub Action部署/本地部署**：主要配置config.py即可，Action部署使用环境变量，本地部署修改config.py里的阅读次数、headers、cookies即可。

4. **推送**：pushplus推送偶尔出问题，猜测是GitHub action环境问题，增加重试机制。并增加wxpusher的极简推送方式。

5. **官方 Skill API Key**：在微信读书 App「我 → 设置 → 微信读书 Skill」或 [这里](https://weread.qq.com/r/weread-skills) 获取，形如 `wrk-xxxx`。官方接口仅提供阅读数据查询，不提供上报阅读时长，因此刷时长仍依赖 `WXREAD_CURL_BASH` 中的 cookie。

6. **固定书籍/换书**：默认随机书籍/章节，行为与旧版一致。设置 `PIN_BOOK=1` 后，书籍完全来自 `WXREAD_CURL_BASH` 的请求 body；想换书就打开目标书、抓一条新的 `read` 请求替换原变量。若 `PIN_BOOK=1` 但解析不到 `b`/`c`，或固定书目连续 3 次阅读失败，会报错并推送通知。


***
## 字段解释 🔍

| 字段 | 示例值 | 解释 |
| --- | --- | --- |
| `appId` | `"wbxxxxxxxxxxxxxxxxxxxxxxxx"` | 应用的唯一标识符。 |
| `b` | `"ce032b305a9bc1ce0b0dd2a"` | 书籍或章节的唯一标识符。 |
| `c` | `"0723244023c072b030ba601"` | 内容的唯一标识符，可能是页面或具体段落。 |
| `ci` | `60` | 章节或部分的索引。 |
| `co` | `336` | 内容的具体位置或页码。 |
| `sm` | `"[插图]威慑纪元61年，执剑人在一棵巨树"` | 当前阅读的内容描述或摘要。 |
| `pr` | `65` | 页码或段落索引。 |
| `rt` | `88` | 阅读时长或阅读进度。 |
| `ts` | `1727580815581` | 时间戳，表示请求发送的具体时间（毫秒级）。 |
| `rn` | `114` | 随机数或请求编号，用于标识唯一的请求。 |
| `sg` | `"bfdf7de2fe1673546ca079e2f02b79b937901ef789ed5ae16e7b43fb9e22e724"` | 安全签名，用于验证请求的合法性和完整性。 |
| `ct` | `1727580815` | 时间戳，表示请求发送的具体时间（秒级）。 |
| `ps` | `"xxxxxxxxxxxxxxxxxxxxxxxx"` | 用户标识符或会话标识符，用于追踪用户或会话。 |
| `pc` | `"xxxxxxxxxxxxxxxxxxxxxxxx"` | 设备标识符或客户端标识符，用于标识用户的设备或客户端。 |
| `s` | `"fadcb9de"` | 校验和或哈希值，用于验证请求数据的完整性。 |



### Bark 结果通知

在仓库 Settings → Secrets and variables → Actions 中设置 Secret `PUSH_METHOD=bark` 和 `BARK_DEVICE_KEY`（Bark App 中的设备 Key）。可选 Variables `BARK_SERVER_URL` 默认 `https://api.day.app`，`BARK_LEVEL` 默认 `active`。本地或 Docker 部署使用同名环境变量，示例见 `.env.example` 和 `docker-compose.yml`。

阅读完成及现有错误处理流程调用推送时，Bark 会收到对应的成功或失败标题与结果正文；通知按 `wxread` 分组。请求使用 JSON POST，设备 Key 不放在 URL 中。HTTP 错误、网络错误及无效 JSON 最多尝试三次；服务端返回非 200 业务码时报告失败。通知发送失败返回 `False`，不抛出异常。
