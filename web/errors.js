// 把底层异常翻译成「哪一项错了 / 为什么 / 下一步做什么」。
// 约定：面向用户的文案不直接透出 GitHub 英文原文，但保留原始信息放在 detail 里，方便排查。
// 这里不 import gh.js：避免模块实例带不同 ?v= 时 instanceof 失效，改用结构化判断。

export const FIELD_LABELS = {
  repo: "仓库（owner/repo）",
  token: "GitHub token",
  statekey: "状态密钥",
  branch: "状态分支",
};

export class UiError extends Error {
  constructor({ field = "", title, detail = "", action = "" }) {
    super(title);
    this.name = "UiError";
    this.field = field;
    this.title = title;
    this.detail = detail;
    this.action = action;
  }
}

export function uiError(field, title, detail = "", action = "") {
  return new UiError({ field, title, detail, action });
}

function withHint(error, hint) {
  return new UiError({
    field: hint.field || "",
    title: hint.title,
    detail: hint.detail ? `${hint.detail}（原信息：${error.message}）` : `原信息：${error.message}`,
    action: hint.action || "",
  });
}

function tokenHint(repo) {
  const target = repo ? `只勾选仓库 ${repo}` : "只勾选这个仓库";
  return `到 GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens 重新生成，权限给 Contents: Read and write、Actions: Read and write，${target}，生成后整串粘回来`;
}

function resetHint(error) {
  const reset = Number(error?.rateLimitReset);
  if (!reset) return "等几分钟再试；GitHub 对每个 token 有每小时请求上限。";
  const when = new Date(reset * 1000);
  const hhmm = `${String(when.getHours()).padStart(2, "0")}:${String(when.getMinutes()).padStart(2, "0")}`;
  return `额度会在 ${hhmm}（本机时间）重置，到时候再试；想立刻恢复就换一个 token。`;
}

/**
 * 统一错误翻译。
 * ctx: { repo, branch, on: "repo"|"branch"|"file"|"write"|"workflow" }
 * 返回 UiError；对「用户主动中断」返回 null，由调用方静默处理。
 */
export function explain(error, ctx = {}) {
  if (!error) return null;
  if (error.name === "AbortError") return null;
  if (error instanceof UiError) return error;

  const message = String(error.message || "");
  const repo = ctx.repo || "";
  const branch = ctx.branch || "wxread-state";

  // ---- 密钥/密文：本地就能判断，先说清楚是哪一格 ----
  if (/状态密钥必须是 32 字节/.test(message)) {
    return new UiError({
      field: "statekey",
      title: "状态密钥长度不对",
      detail: "正确的一行是 44 个字符（32 字节的 base64）。当前这串不是 44 位，可能少了字符或粘进了别的行。",
      action: "打开保存密钥的文本文件，整行复制（到换行为止），不要带引号或空格。",
    });
  }
  if (/base64 解码失败|期望 base64 字符串/.test(message)) {
    return new UiError({
      field: "statekey",
      title: "状态密钥不是 base64",
      detail: "这一格应该只包含 A–Z a–z 0–9 + / = 这些字符。",
      action: "重新从密钥文件整行复制；不要把密钥填进 token 那一格。",
    });
  }
  if (/状态解密失败（错钥或已被篡改）/.test(message)) {
    return new UiError({
      field: "statekey",
      title: "状态密钥和云端的不一致",
      detail: "分支上的数据是用另一把密钥加密的，所以解不开。密钥本身没坏，是拿错了。",
      action: "粘贴与仓库 Secret WXREAD_STATE_KEY 完全相同的那一行（44 位）；如果你刚重置过密钥，用最新写入文件的那一把。",
    });
  }
  if (/状态密文上下文不符/.test(message)) {
    return new UiError({
      field: "repo",
      title: "仓库或分支换了，旧数据读不出来",
      detail: "密文绑定了仓库名和密钥版本，换仓库/换分支/换密钥版本都会这样。",
      action: `确认仓库填的是 ${repo || "owner/repo"}、状态分支填的是 ${branch}，与产生数据时一致。`,
    });
  }
  if (/不支持的密文版本|不支持的封套版本/.test(message)) {
    return new UiError({
      field: "",
      title: "云端数据比页面新",
      detail: message,
      action: "刷新页面（Ctrl+Shift+R）拿最新前端；还不行说明 workflow 与页面版本不一致，需要更新仓库。",
    });
  }
  if (/封套解密失败/.test(message)) {
    return new UiError({
      field: "",
      title: "指令密钥对不上",
      detail: "扫码/控制指令的封套用的是 control.json 里的公钥，对应私钥必须和 Secret WXREAD_CONTROL_SK 一致。",
      action: "核对 control.json 的 public_key 与 WXREAD_CONTROL_SK 是否同一对；不一致时重新运行 control.yml 的 init。",
    });
  }
  if (/tweetnacl 未加载/.test(message)) {
    return new UiError({
      field: "",
      title: "页面没加载完整",
      detail: message,
      action: "硬刷新（Ctrl+Shift+R）重试；如果仍出现，说明 Pages 上的 assets 缺失。",
    });
  }

  // ---- GitHub API ----
  if (typeof error.status === "number") {
    const status = Number(error.status || 0);
    if (status === 0 && /超时/.test(message)) {
      return new UiError({
        field: "",
        title: "连不上 GitHub（请求超时）",
        detail: "15 秒内没有收到 api.github.com 的响应。",
        action: "检查网络、代理或 VPN 是否拦截 api.github.com，再点一次连接。",
      });
    }
    if (status === 401) {
      // "Bad credentials" 对用户没有信息量，正文只留状态码；其它 401 原文仍保留
      const raw = /^bad credentials$/i.test(message.trim()) ? "" : message.trim();
      return new UiError({
        field: "token",
        title: "GitHub token 无效或已过期",
        detail: `GitHub 明确拒绝了这串 token（401${raw ? " " + raw : ""}）。token 过期、被撤销、或者复制时少了几位都会这样。`,
        action: tokenHint(repo),
      });
    }
    if (status === 403) {
      if (/rate limit/i.test(message) || Number(error.rateLimitRemaining) === 0) {
        return new UiError({
          field: "",
          title: "GitHub 请求次数用完了",
          detail: "这个 token 本小时的 API 额度已耗尽，不是权限问题。",
          action: resetHint(error),
        });
      }
      return new UiError({
        field: "token",
        title: "token 权限不够",
        detail: `GitHub 返回 403 ${message}。常见原因是这个仓库没被勾选，或者 Contents / Actions 只有 Read。`,
        action: tokenHint(repo),
      });
    }
    if (status === 404) {
      if (ctx.on === "branch") {
        return new UiError({
          field: "branch",
          title: `状态分支 ${branch} 不存在`,
          detail: "仓库里找不到这个分支，token 也可能看不到它。",
          action: "先在 Actions 里运行一次 control.yml 的 init 建分支；或者展开「状态分支」把它改成实际名称。",
        });
      }
      if (ctx.on === "file") {
        return new UiError({
          field: "branch",
          title: "状态分支还没初始化",
          detail: `分支 ${branch} 上没有 ${ctx.path || "control.json"}，说明分支刚建好但没跑过 init。`,
          action: "运行 control.yml 的 init；或在控制台用「添加账户」触发一次初始化。",
        });
      }
      return new UiError({
        field: "repo",
        title: "仓库不存在，或 token 看不到它",
        detail: `GitHub 返回 404：仓库 ${repo || "(空)"} 找不到。仓库名写错、私有仓库没授权给这个 token、或者拼错大小写都会这样。`,
        action: `确认写成 owner/repo（例如 maroubao/wxread），并让 token 覆盖这个仓库。`,
      });
    }
    if (status === 409 || status === 422) {
      return new UiError({
        field: "",
        title: "写入被 GitHub 拒绝",
        detail: `HTTP ${status}：${message}`,
        action: "点「刷新」后重试一次；连续出现说明分支内容被并发改过，把这句话发我可以定位。",
      });
    }
    if (status >= 500) {
      return new UiError({
        field: "",
        title: "GitHub 服务端出错",
        detail: `HTTP ${status}：${message}`,
        action: "这是 GitHub 自己的故障，等一两分钟再试。",
      });
    }
    if (status) {
      return withHint(error, {
        title: `GitHub 请求失败（HTTP ${status}）`,
        action: "点「刷新」重试；连续失败时把这句原信息发我可以定位。",
      });
    }
  }

  if (/状态明文不是合法 JSON|Unexpected token|JSON/.test(message)) {
    return withHint(error, {
      title: "状态文件内容损坏",
      detail: "解出来的内容不是合法 JSON。",
      action: "在控制台重新保存一次设置；还是不行就用备份恢复状态分支。",
    });
  }
  if (/Failed to fetch|NetworkError|load failed/i.test(message)) {
    return new UiError({
      field: "",
      title: "浏览器发不出请求",
      detail: `${message}（通常是断网、代理、或浏览器拦截了 api.github.com）`,
      action: "换用正常网络/关掉代理后重试。",
    });
  }
  return withHint(error, { title: "操作没成功", action: "把这句原信息发我可以定位。" });
}

/** 一行版：给底部提示条用。 */
export function brief(error, ctx = {}) {
  const ui = explain(error, ctx);
  if (!ui) return "";
  return ui.action ? `${ui.title} → ${ui.action}` : ui.title;
}
