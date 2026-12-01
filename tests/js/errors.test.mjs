// 报错翻译测试：node --test tests/js/
// 目标不是覆盖每一句文案，而是锁住「必须指向具体字段」这条约定。
// 每种失败都要能回答：哪一项错了（field）、为什么（title/detail）、怎么修（action）。

import assert from "node:assert/strict";
import path from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..", "..");
const errors = await import(pathToFileURL(path.join(root, "web/errors.js")).href);

const { explain, brief, uiError, UiError } = errors;

function ghError(message, status, extra = {}) {
  const error = new Error(message);
  error.status = status;
  Object.assign(error, extra);
  return error;
}

// 任何一句给人看的话都得有动作，否则等于没说。
function assertActionable(ui) {
  assert.ok(ui instanceof UiError, "应返回 UiError");
  assert.ok(ui.title && ui.title.length >= 4, "标题不能为空");
  assert.ok(ui.action && ui.action.length >= 6, "必须给出「怎么做」");
  assert.ok(!/^HTTP \d+$/.test(ui.title), "标题不能只有状态码");
}

test("401 指向 token 那一格，并给出重建路径", () => {
  const ui = explain(ghError("Bad credentials", 401), { repo: "maroubao/wxread" });
  assertActionable(ui);
  assert.equal(ui.field, "token");
  assert.match(ui.title, /token/);
  assert.match(ui.action, /maroubao\/wxread/);
  assert.match(ui.action, /Contents/);
});

test("403 分得清限流和权限不足", () => {
  const limited = explain(ghError("API rate limit exceeded", 403, { rateLimitRemaining: "0", rateLimitReset: "1764576000" }));
  assertActionable(limited);
  assert.equal(limited.field, "", "限流不是用户填错，别把某一格标红");
  assert.match(limited.title, /次数/);
  assert.match(limited.action, /重置|换一个 token/);

  const denied = explain(ghError("Resource not accessible by personal access token", 403));
  assertActionable(denied);
  assert.equal(denied.field, "token");
  assert.match(denied.title, /权限/);
});

test("404 按发生位置指向分支或仓库", () => {
  const branch = explain(ghError("Not Found", 404), { on: "branch", branch: "wxread-state" });
  assertActionable(branch);
  assert.equal(branch.field, "branch");
  assert.match(branch.title, /wxread-state/);

  const repo = explain(ghError("Not Found", 404), { on: "repo", repo: "me/nope" });
  assertActionable(repo);
  assert.equal(repo.field, "repo");
  assert.match(repo.detail, /me\/nope/);
});

test("状态密钥长度错误指向密钥格，并说清正确长度", () => {
  const ui = explain(new Error("状态密钥必须是 32 字节"));
  assertActionable(ui);
  assert.equal(ui.field, "statekey");
  assert.match(ui.detail, /44/);
});

test("解密失败要区分「拿错钥」和「仓库/分支换了」", () => {
  const wrongKey = explain(new Error("状态解密失败（错钥或已被篡改）"));
  assertActionable(wrongKey);
  assert.equal(wrongKey.field, "statekey");

  const wrongScope = explain(new Error("状态密文上下文不符（跨仓库/跨版本搬运）"), { repo: "a/b", branch: "wxread-state" });
  assertActionable(wrongScope);
  assert.equal(wrongScope.field, "repo");
  assert.match(wrongScope.action, /a\/b/);
});

test("用户主动中断不做提示", () => {
  const error = new DOMException("连接已结束", "AbortError");
  assert.equal(explain(error), null);
  assert.equal(brief(error), "");
});

test("未知错误也给出兜底标题与动作", () => {
  const ui = explain(new Error("something odd happened"));
  assertActionable(ui);
  assert.match(ui.detail, /something odd happened/, "原信息要保留，方便排查");
});

test("已翻译过的错误不重复包裹", () => {
  const once = uiError("token", "token 无效", "细节", "重建 token");
  assert.equal(explain(once), once);
});

test("brief 是一行版：标题 + 动作", () => {
  const line = brief(ghError("Bad credentials", 401), { repo: "maroubao/wxread" });
  assert.ok(line.includes("→"));
  assert.ok(!line.includes("\n"));
  assert.match(line, /token/);
});
