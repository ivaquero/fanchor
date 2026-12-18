// 本机历史（IndexedDB 层）的读写测试：不需要浏览器，也不需要 npm 依赖。
//
//     node --test tests/js
//
// 注入 tests/js/fake-idb.mjs 的假库再 import 真模块，测的是真代码。

import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";

import { makeFakeIndexedDb } from "./fake-idb.mjs";
import * as db from "../../web/history.js";

const row = (over = {}) => ({
  lang: "fr",
  md: "# 主持脚本\n\n正文",
  stats: { questions: 30, minutes: 90 },
  answers: { scenario: ["cafe"] },
  title: "咖啡馆里的圆桌",
  slug: "fr-cafe",
  mock: false,
  ...over,
});

describe("本机历史", () => {
  beforeEach(() => {
    globalThis.indexedDB = makeFakeIndexedDb();
  });

  it("空库返回空列表，不报错", async () => {
    assert.deepEqual(await db.listRuns(), []);
  });

  it("存进去能按 id 取回全文，列表里不带正文", async () => {
    const saved = await db.saveRun(row());
    assert.match(saved.id, /^\d{8}-\d{6}-[0-9a-f]{6}$/);

    const got = await db.getRun(saved.id);
    assert.equal(got.md, row().md);
    assert.deepEqual(got.answers, { scenario: ["cafe"] });

    const [item] = await db.listRuns();
    assert.equal(item.id, saved.id);
    assert.equal(item.title, "咖啡馆里的圆桌");
    assert.equal(item.questions, 30);
    assert.equal(item.minutes, 90);
    assert.equal(item.md, undefined, "列表不该把正文一起读出来");
  });

  it("按时间倒序，limit 生效", async () => {
    await db.saveRun(row({ created_at: "2026-11-01T10:00:00.000Z", title: "旧" }));
    await db.saveRun(row({ created_at: "2026-11-30T10:00:00.000Z", title: "新" }));
    await db.saveRun(row({ created_at: "2026-11-15T10:00:00.000Z", title: "中" }));

    const all = await db.listRuns();
    assert.deepEqual(
      all.map((run) => run.title),
      ["新", "中", "旧"],
    );
    assert.equal((await db.listRuns(2)).length, 2);
  });

  it("倒序游标只取最新 limit 条，不扫整库", async () => {
    const visited = [];
    globalThis.indexedDB = makeFakeIndexedDb({ visited });
    for (const day of ["01", "02", "03", "04", "05"]) {
      await db.saveRun(row({ created_at: `2026-11-${day}T10:00:00.000Z`, title: `r${day}` }));
    }
    const items = await db.listRuns(2);
    assert.deepEqual(
      items.map((run) => run.title),
      ["r05", "r04"],
    );
    assert.ok(visited.length < 5, `倒序游标应取满就停，实际读了 ${visited.length} 条`);
  });

  it("删掉之后取不到，列表也少一条", async () => {
    const kept = await db.saveRun(row({ title: "留着" }));
    const gone = await db.saveRun(row({ title: "删掉" }));

    await db.deleteRun(gone.id);
    assert.equal(await db.getRun(gone.id), undefined);
    assert.deepEqual(
      (await db.listRuns()).map((run) => run.id),
      [kept.id],
    );
  });

  it("id 由时间与随机后缀组成，同一毫秒也不撞", async () => {
    // 用 Z 结尾：newId 走 UTC 分量，这条断言在任何时区的机器上都成立。
    const stamp = new Date("2026-11-30T14:53:54Z");
    const ids = new Set(Array.from({ length: 20 }, () => db.newId(stamp)));
    assert.equal(ids.size, 20);
    assert.ok(db.newId(stamp).startsWith("20261130-145354-"));
  });

  it("id 前缀与 created_at 同为 UTC，换时区也不错位", async () => {
    const saved = await db.saveRun(row({ created_at: "2026-11-30T14:53:54.000Z" }));
    assert.ok(
      saved.id.startsWith("20261130-145354-"),
      `id 前缀应等于 created_at 的 UTC 时间，实际 ${saved.id}`,
    );
  });

  it("浏览器不给 IndexedDB 时说人话，而不是抛原生 TypeError", async () => {
    delete globalThis.indexedDB;
    await assert.rejects(() => db.listRuns(), /本地存储/);
  });

  it("打开数据库失败时拒绝，而不是永远挂起", async () => {
    globalThis.indexedDB = makeFakeIndexedDb({ openError: "存储被禁用" });
    await assert.rejects(() => db.listRuns(), /存储被禁用/);
  });

  it("事务中止（配额满）时拒绝，saveRun 不会假装成功", async () => {
    globalThis.indexedDB = makeFakeIndexedDb({ transactionError: "配额已满" });
    await assert.rejects(() => db.saveRun(row()), /配额已满/);
  });

  it("事务中止且游标请求同时失败：按事务错误拒绝，不产生未处理拒绝", async () => {
    const stray = [];
    const collect = (err) => stray.push(err);
    process.on("unhandledRejection", collect);
    try {
      globalThis.indexedDB = makeFakeIndexedDb({
        transactionError: "配额已满",
        cursorError: "游标读取失败",
      });
      // 外层以事务错误为准（onerror/onabort 一定触发）。
      await assert.rejects(() => db.listRuns(), /配额已满/);
      // 内层游标 Promise 的拒绝必须已被接管：让它有时间冒泡成未处理拒绝。
      await new Promise((resolve) => setTimeout(resolve, 20));
      assert.deepEqual(stray, [], `出现了未处理拒绝：${stray.map(String).join(", ")}`);
    } finally {
      process.off("unhandledRejection", collect);
    }
  });

  it("库不支持游标时走退化路径，列表照样可用", async () => {
    globalThis.indexedDB = makeFakeIndexedDb({ noCursor: true });
    await db.saveRun(row({ created_at: "2026-11-01T10:00:00.000Z", title: "旧" }));
    await db.saveRun(row({ created_at: "2026-11-30T10:00:00.000Z", title: "新" }));

    const items = await db.listRuns();
    assert.deepEqual(
      items.map((run) => run.title),
      ["新", "旧"],
    );
    assert.equal(items[0].md, undefined, "退化路径也不该把正文读进列表");
  });

  it("损坏的非对象记录被跳过，不拖垮整个列表", async () => {
    globalThis.indexedDB = makeFakeIndexedDb();
    await db.saveRun(row({ title: "好的" }));
    // 直接塞一条坏数据进底层 Map（模拟旧版本残留 / 手工改库）。
    const store = globalThis.indexedDB.open("fanchor.history", 1);
    await new Promise((resolve) => {
      store.onsuccess = () => resolve(store.result);
    });
    const dbHandle = store.result;
    const tx = dbHandle.transaction("runs", "readwrite");
    tx.objectStore("runs").put(null, "broken-1");
    await new Promise((resolve) => {
      tx.oncomplete = resolve;
      tx.onerror = resolve;
    });
    const items = await db.listRuns();
    assert.equal(items.length, 1);
    assert.equal(items[0].title, "好的");
  });
});
