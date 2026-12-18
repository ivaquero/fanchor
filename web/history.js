// 本机历史：IndexedDB。服务端不存任何记录 —— 生成完的脚本只落在这台浏览器里，
// 发布、重启、换沙箱都不会把它弄丢，代价是换浏览器就等于换了一个人。
//
// 单独成模块是为了能被测到：`tests/js/history.test.mjs` 注入一个假的 indexedDB
// 直接跑这里的读写，不依赖浏览器，也不需要 npm 依赖。

const DB_NAME = "fanchor.history";
const DB_VERSION = 1;
const STORE = "runs";

function openDb() {
  return new Promise((resolve, reject) => {
    if (!globalThis.indexedDB) {
      reject(new Error("这台浏览器不允许本地存储（IndexedDB 不可用）"));
      return;
    }
    let req;
    try {
      req = globalThis.indexedDB.open(DB_NAME, DB_VERSION);
    } catch (err) {
      reject(err instanceof Error ? err : new Error("打不开本机数据库"));
      return;
    }
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(STORE)) {
        db.createObjectStore(STORE, { keyPath: "id" });
      }
    };
    // 另一个标签页持有旧连接时，升级请求会永远挂起且不 reject。明确报错，
    // 让调用方提示「关掉其它标签页」，而不是让历史读写 Promise 永不 settle。
    req.onblocked = () => reject(new Error("本机数据库被其它标签页占用，请关掉后重试"));
    req.onsuccess = () => {
      const db = req.result;
      db.onversionchange = () => db.close();
      resolve(db);
    };
    req.onerror = () => reject(req.error || new Error("打不开本机数据库"));
  });
}

/** 一个事务，成功取 request.result，失败按事务错误拒绝。
 *  work 也可返回 Promise（游标遍历）：此时以 Promise 结果为准，事务完成只负责收尾。 */
function run(db, mode, work) {
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, mode);
    const outcome = work(tx.objectStore(STORE));
    const isPromise = outcome && typeof outcome.then === "function";
    // 事务被中止时 oncomplete 根本不触发，只在里面挂处理会让内层 Promise 的拒绝
    // 无人接管（表现为 unhandledRejection）。先占一个处理位：失败判定仍由
    // onerror / onabort 给事务错误（比内层的「读取历史失败」更准），这里只负责接管。
    if (isPromise) outcome.catch(() => {});
    tx.oncomplete = () => {
      if (isPromise) outcome.then(resolve, reject);
      else resolve(outcome ? outcome.result : undefined);
    };
    tx.onerror = () => reject(tx.error || new Error("本机数据库操作失败"));
    tx.onabort = () => reject(tx.error || new Error("本机数据库事务被中止"));
  });
}

function hex(bytes) {
  return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** `20261130-145354-a2ada1`：跟之前服务端生成的 id 长一个样。
 *  时间分量取 UTC —— `created_at` 存的是 `toISOString()`（UTC），排序也按它走；
 *  用本地分量会让 id 前缀比真实时刻偏一个时区（东八区偏 8 小时）。 */
export function newId(date = new Date()) {
  const pad = (n) => String(n).padStart(2, "0");
  const ymd = [date.getUTCFullYear(), pad(date.getUTCMonth() + 1), pad(date.getUTCDate())];
  const hms = [pad(date.getUTCHours()), pad(date.getUTCMinutes()), pad(date.getUTCSeconds())];
  const stamp = ymd.join("");
  const clock = hms.join("");
  const bytes = new Uint8Array(3);
  if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(bytes);
  else for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  return `${stamp}-${clock}-${hex(bytes)}`;
}

/** 一条记录：正文、统计、答题参数都留在本机，服务端只参与渲染。 */
export async function saveRun(record) {
  const created = record.created_at || new Date().toISOString();
  const row = { ...record, id: record.id || newId(new Date(created)), created_at: created };
  const db = await openDb();
  try {
    await run(db, "readwrite", (store) => store.put(row));
  } finally {
    db.close();
  }
  return { id: row.id, created_at: row.created_at };
}

/** 一条记录的列表投影：只留展示需要的字段，正文一律不带。 */
function toListItem(row) {
  if (!row || typeof row !== "object") return null;
  const { id, created_at, lang, title, slug, mock, stats } = row;
  return {
    id,
    created_at,
    lang,
    title,
    slug,
    mock: Boolean(mock),
    questions: stats?.questions ?? 0,
    minutes: stats?.minutes ?? 0,
  };
}

/** 列表不带正文：倒序游标只取最新的 limit 条，不把整库记录（每条都含 md）都反序列化。 */
export async function listRuns(limit = 80) {
  const db = await openDb();
  try {
    // 两条分支都返回「投影后的条目数组」交给 run()（run 认 thenable，等它 settle）。
    // getAll() 返回的是 IDBRequest 而不是 Promise —— 在它上面 .then 会 TypeError，
    // 必须像游标分支那样挂 onsuccess / onerror。
    const items = await run(db, "readonly", (store) => {
      if (typeof store.openCursor !== "function") {
        // 退化路径（老浏览器 / 精简实现）：整表一次读进内存再投影，仍可用，
        // 只是内存峰值高一些。
        return new Promise((resolve, reject) => {
          const req = store.getAll();
          req.onerror = () => reject(req.error || new Error("读取历史失败"));
          req.onsuccess = () => resolve(req.result.map(toListItem).filter(Boolean));
        });
      }
      return new Promise((resolve, reject) => {
        const out = [];
        // id 以 UTC 时间戳开头（`YYYYMMDD-HHMMSS-…`），倒序游标即「新 → 旧」，
        // 取满 limit 就停 —— 正向游标会把整库扫一遍，记录多了越来越慢。
        const req = store.openCursor(null, "prev");
        req.onerror = () => reject(req.error || new Error("读取历史失败"));
        req.onsuccess = () => {
          const cursor = req.result;
          if (!cursor || out.length >= limit) return resolve(out);
          const item = toListItem(cursor.value);
          if (item) out.push(item);
          cursor.continue();
        };
      });
    });
    return items
      .sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)))
      .slice(0, limit);
  } finally {
    db.close();
  }
}

export async function getRun(id) {
  const db = await openDb();
  try {
    return await run(db, "readonly", (store) => store.get(id));
  } finally {
    db.close();
  }
}

export async function deleteRun(id) {
  const db = await openDb();
  try {
    await run(db, "readwrite", (store) => store.delete(id));
  } finally {
    db.close();
  }
}
