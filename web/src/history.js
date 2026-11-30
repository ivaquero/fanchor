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
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error("打不开本机数据库"));
  });
}

/** 一个事务，成功取 request.result，失败按事务错误拒绝。 */
function run(db, mode, work) {
  return new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, mode);
    const req = work(tx.objectStore(STORE));
    tx.oncomplete = () => resolve(req ? req.result : undefined);
    tx.onerror = () => reject(tx.error || new Error("本机数据库操作失败"));
    tx.onabort = () => reject(tx.error || new Error("本机数据库事务被中止"));
  });
}

function hex(bytes) {
  return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
}

/** `20261130-145354-a2ada1`：按时间可排序，跟之前服务端生成的 id 长一个样。 */
export function newId(date = new Date()) {
  const pad = (n) => String(n).padStart(2, "0");
  const stamp = [date.getFullYear(), pad(date.getMonth() + 1), pad(date.getDate())].join("");
  const clock = [pad(date.getHours()), pad(date.getMinutes()), pad(date.getSeconds())].join("");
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

/** 列表不带正文：80 份脚本的 Markdown 没必要一次读进内存。 */
export async function listRuns(limit = 80) {
  const db = await openDb();
  let rows;
  try {
    rows = await run(db, "readonly", (store) => store.getAll());
  } finally {
    db.close();
  }
  return rows
    .sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)))
    .slice(0, limit)
    .map(({ id, created_at, lang, title, slug, mock, stats }) => ({
      id,
      created_at,
      lang,
      title,
      slug,
      mock: Boolean(mock),
      questions: stats?.questions ?? 0,
      minutes: stats?.minutes ?? 0,
    }));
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
