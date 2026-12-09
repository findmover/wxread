import assert from "node:assert/strict";
import test from "node:test";
import * as vm from "../../web/view-model.js";

const now = Date.parse("2026-11-23T18:00:00Z");
const ready = { id: "a", enabled: true, status: "ok", target_count: 40, read_payload: { appId: "app", ps: "ps", pc: "pc", b: "book", c: "chapter" } };

test("今日统计以北京时间归属，01点运行不能落到昨天", () => {
  const run = { account_id: "a", started_at: "2026-11-23T17:07:00Z", read_count: 40, target_count: 40, exit_code: 0 };
  const data = vm.summary([ready], [run], now);
  assert.equal(vm.dayKey(run.started_at), "2026-11-24");
  assert.equal(data.readCount, 40);
  assert.equal(data.completed, 1);
});

test("近七日跨月时读取两份UTC月份记录", () => {
  assert.deepEqual(vm.stateMonths(Date.parse("2026-11-01T04:00:00Z")), ["2026-11", "2026-10"]);
});

test("后端降序数组仍取真正的最新记录", () => {
  const recent = { started_at: "2026-11-23T17:07:00Z", finished_at: "2026-11-23T17:27:00Z" };
  const old = { started_at: "2026-11-22T17:07:00Z" };
  assert.equal(vm.summary([], [recent, old], now).lastRun, recent);
});

test("同一run的落盘记录和进度不会重复累计", () => {
  const run = { run_id: "one", account_id: "a", started_at: "2026-11-23T17:07:00Z", read_count: 40, target_count: 40 };
  const account = { ...ready, progress: { ...run, updated_at: run.started_at } };
  assert.equal(vm.summary([account], [run], now).readCount, 40);
});

test("尚未写入记录的运行进度会显示在今日统计", () => {
  const account = { ...ready, progress: { run_id: "live", status: "running", started_at: "2026-11-23T17:07:00Z", updated_at: "2026-11-23T17:17:00Z", read_count: 18, target_count: 40 } };
  assert.equal(vm.summary([account], [], now).readCount, 18);
});

test("L2自愈完成目标计为成功", () => {
  const run = { account_id: "a", started_at: "2026-11-23T17:07:00Z", read_count: 40, target_count: 40, level: "L2", exit_code: 0 };
  assert.equal(vm.summary([ready], [run], now).successRate, 100);
});

test("无记录和实际读取零次保持不同图表语义", () => {
  const run = { account_id: "a", started_at: "2026-11-23T17:07:00Z", read_count: 0, target_count: 40 };
  const days = vm.chartData([ready], [run], now);
  assert.equal(days[5].value, null);
  assert.equal(days[6].value, 0);
});

test("调度心跳区分关闭、正常和过期，并同时给出阅读与保活年龄", () => {
  const schedule = { enabled: true, read: { cron: "7 17 * * *" }, warm: { cron: "0 * * * *" } };
  const readAt = "2026-11-22T17:00:00Z";
  const recent = vm.schedulerStatus({ scheduler: { at: now - 5 * 60000 }, lastReadAt: readAt, lastWarmAt: now - 30 * 60000 }, schedule, now);
  assert.equal(recent.state, "ok");
  assert.equal(recent.lastReadAt, readAt);
  assert.equal(recent.ageHours, 25);
  assert.equal(recent.readAgeHours, 25);
  assert.equal(recent.schedulerAgeHours, 5 / 60);
  assert.equal(recent.readStale, false);
  assert.equal(recent.schedulerStale, false);
  assert.equal(recent.warmAgeHours, 0.5);

  assert.equal(vm.schedulerStatus({ scheduler: { at: now - 5 * 60000 }, lastReadAt: now - 26 * 3600000 }, schedule, now).state, "ok");
  const stale = vm.schedulerStatus({ scheduler: { at: now - 5 * 60000 }, lastReadAt: now - 26.01 * 3600000 }, schedule, now);
  assert.equal(stale.state, "stale");
  assert.equal(stale.readStale, true);
  assert.equal(stale.schedulerStale, false);
  assert.equal(stale.warmAgeHours, null);

  const schedulerStale = vm.schedulerStatus({ scheduler: { at: now - 46 * 60000 }, lastReadAt: now - 60 * 60000 }, schedule, now);
  assert.equal(schedulerStale.state, "stale");
  assert.equal(schedulerStale.readStale, false);
  assert.equal(schedulerStale.schedulerStale, true);

  const off = vm.schedulerStatus({ scheduler: { at: now - 30 * 3600000 }, lastReadAt: now - 30 * 3600000 }, { enabled: false }, now);
  assert.equal(off.state, "off");
  assert.equal(off.ageHours, null);
});

test("兼容后端嵌套心跳结构，保留原始时间字符串", () => {
  const readAt = "2026-11-22T18:00:00Z";
  const warmAt = "2026-11-23T17:30:00Z";
  const status = vm.schedulerStatus(
    { scheduler: { at: now - 5 * 60000, run_id: "hb-1" }, read: { at: readAt, batch_id: "42", run_id: "read-1" }, warm: { at: warmAt, run_id: "warm-1" } },
    { enabled: true },
    now,
  );
  assert.equal(status.state, "ok");
  assert.equal(status.ageHours, 24);
  assert.equal(status.lastReadAt, readAt);
  assert.equal(status.lastWarmAt, warmAt);
  assert.equal(status.lastSchedulerAt, new Date(now - 5 * 60000).toISOString());
  assert.equal(status.warmAgeHours, 0.5);
  assert.equal(vm.schedulerStatus({ read: { at: "bad" }, read_at: readAt }, { enabled: true }, now).state, "unknown");
});

test("未知心跳不能当成零小时，未来或非法时间也不产生有效年龄", () => {
  const schedule = { enabled: true };
  assert.deepEqual(vm.schedulerStatus(null, schedule, now), {
    state: "unknown", ageHours: null, readAgeHours: null, schedulerAgeHours: null,
    readStale: false, schedulerStale: false, lastReadAt: null, lastWarmAt: null,
    lastSchedulerAt: null, warmAgeHours: null,
  });
  assert.equal(vm.schedulerStatus({ scheduler: { at: now - 60000 }, lastReadAt: null }, schedule, now).ageHours, null);
  assert.equal(vm.schedulerStatus({ scheduler: { at: now - 60000 }, lastReadAt: now + 60000 }, schedule, now).state, "unknown");
  assert.equal(vm.schedulerStatus({ scheduler: { at: now - 60000 }, lastReadAt: "not-a-date" }, schedule, now).state, "unknown");
  const epoch = vm.schedulerStatus({ scheduler: { at: now - 60000 }, lastReadAt: 0 }, schedule, now);
  assert.equal(typeof epoch.lastReadAt, "string");
  assert.equal(epoch.lastReadAt, "1970-01-01T00:00:00.000Z");
});
