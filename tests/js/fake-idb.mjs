// 极小的 IndexedDB 替身：只实现 history.js 用到的那几个方法。
//
// 不模拟真实语义（异步时序、事务隔离、配额），目的只是让读写逻辑能被断言。
// 数据放在模块级 Map 里，模拟「关掉连接数据还在」；每次 makeFakeIndexedDb()
// 拿到的是一个空库。

export function makeFakeIndexedDb(hooks = {}) {
  const databases = new Map();
  // hooks.openError / hooks.transactionError 供测试注入：打开失败、事务中止/配额满。
  // hooks.cursorError 让游标请求失败，与 transactionError 同时用可复现
  // 「事务中止 + 游标请求也报错」这条双失败路径。
  // hooks.noCursor 关掉游标，模拟不支持 openCursor 的老浏览器 / 精简实现，
  // 用来逼 history.js 的 getAll 退化分支上场。

  class Request {
    constructor(result) {
      this.result = result;
      this.error = null;
      this.onsuccess = null;
      this.onerror = null;
    }
  }

  class Store {
    constructor(rows, keyPath) {
      this.rows = rows;
      this.keyPath = keyPath;
      if (hooks.noCursor) this.openCursor = undefined;
    }
    put(value, key) {
      const id = key ?? value?.[this.keyPath];
      this.rows.set(id, value === null ? null : structuredClone(value));
      return new Request(id);
    }
    getAll() {
      const req = new Request([...this.rows.values()].map((row) => structuredClone(row)));
      // 真实 IDBRequest 是异步回调；history.js 的退化分支靠 onsuccess 取结果。
      queueMicrotask(() => req.onsuccess?.());
      return req;
    }
    openCursor(range, direction = "next") {
      // 真实 IndexedDB 的游标按 key 排序（不是插入顺序）；`prev` 倒序。history.js
      // 的倒序游标依赖这一点，假库必须照做，否则测不出「新 → 旧」。
      const rows = [...this.rows.entries()].sort((a, b) =>
        String(a[0]) < String(b[0]) ? -1 : String(a[0]) > String(b[0]) ? 1 : 0,
      );
      const values = rows.map(([, row]) => structuredClone(row));
      if (direction === "prev") values.reverse();
      const req = new Request(undefined);
      let i = 0;
      const step = () => {
        if (hooks.cursorError) {
          // 真实场景：事务被中止（配额满）时，在途的游标请求也会一起失败。
          req.error = new Error(hooks.cursorError);
          queueMicrotask(() => req.onerror?.());
          return;
        }
        if (i >= values.length) {
          req.result = null;
          queueMicrotask(() => req.onsuccess?.());
          return;
        }
        const value = values[i];
        i += 1;
        if (hooks.visited) hooks.visited.push(value?.id ?? null);
        req.result = { value, continue: () => queueMicrotask(step) };
        queueMicrotask(() => req.onsuccess?.());
      };
      queueMicrotask(step);
      return req;
    }
    get(key) {
      const row = this.rows.get(key);
      return new Request(row === undefined ? undefined : structuredClone(row));
    }
    delete(key) {
      this.rows.delete(key);
      return new Request(undefined);
    }
  }

  class Transaction {
    constructor(store) {
      this.store = store;
      this.oncomplete = null;
      this.onerror = null;
      this.onabort = null;
      // 真实实现里 complete 在请求成功之后、异步触发；这里用微任务对齐时序。
      // 注入错误时用 abort + error，模拟配额满 / 事务被中止。
      if (hooks.transactionError) {
        queueMicrotask(() => {
          this.error = new Error(hooks.transactionError);
          this.onerror?.(this.error);
          this.onabort?.(this.error);
        });
      } else {
        queueMicrotask(() => this.oncomplete?.());
      }
    }
    objectStore() {
      return this.store;
    }
  }

  class Database {
    constructor(rows) {
      this.rows = rows;
      this.keyPath = "id";
      this.closed = false;
    }
    get objectStoreNames() {
      const rows = this.rows;
      return { contains: (name) => rows.has(name), length: rows.size };
    }
    createObjectStore(name, options = {}) {
      const rows = new Map();
      this.rows.set(name, rows);
      const store = new Store(rows, options.keyPath);
      this.keyPath = options.keyPath;
      return store;
    }
    transaction(name) {
      return new Transaction(new Store(this.rows.get(name), this.keyPath));
    }
    close() {
      this.closed = true;
    }
  }

  return {
    open(name, version = 1) {
      const req = new Request(undefined);
      req.onupgradeneeded = null;
      queueMicrotask(() => {
        if (hooks.openError) {
          req.error = new Error(hooks.openError);
          req.onerror?.();
          return;
        }
        let entry = databases.get(name);
        const fresh = !entry || entry.version < version;
        if (!entry) {
          entry = { version, rows: new Map() };
          databases.set(name, entry);
        } else if (fresh) {
          entry.version = version;
        }
        req.result = new Database(entry.rows);
        if (fresh) req.onupgradeneeded?.();
        req.onsuccess?.();
      });
      return req;
    },
  };
}
