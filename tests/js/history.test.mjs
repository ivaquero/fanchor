// 本机历史（IndexedDB 层）的读写测试：不需要浏览器，也不需要 npm 依赖。
//
//     node --test tests/js
//
// 注入 tests/js/fake-idb.mjs 的假库再 import 真模块，测的是真代码。

import assert from "node:assert/strict";
import { beforeEach, describe, it } from "node:test";

import { makeFakeIndexedDb } from "./fake-idb.mjs";
import * as db from "../../web/src/history.js";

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
    const stamp = new Date("2026-11-30T14:53:54");
    const ids = new Set(Array.from({ length: 20 }, () => db.newId(stamp)));
    assert.equal(ids.size, 20);
    assert.ok(db.newId(stamp).startsWith("20261130-145354-"));
  });

  it("浏览器不给 IndexedDB 时说人话，而不是抛原生 TypeError", async () => {
    delete globalThis.indexedDB;
    await assert.rejects(() => db.listRuns(), /本地存储/);
  });
});
