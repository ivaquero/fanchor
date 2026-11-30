// 极小的 IndexedDB 替身：只实现 history.js 用到的那几个方法。
//
// 不模拟真实语义（异步时序、事务隔离、配额），目的只是让读写逻辑能被断言。
// 数据放在模块级 Map 里，模拟「关掉连接数据还在」；每次 makeFakeIndexedDb()
// 拿到的是一个空库。

export function makeFakeIndexedDb() {
  const databases = new Map();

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
    }
    put(value) {
      this.rows.set(value[this.keyPath], structuredClone(value));
      return new Request(value[this.keyPath]);
    }
    getAll() {
      return new Request([...this.rows.values()].map((row) => structuredClone(row)));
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
      queueMicrotask(() => this.oncomplete?.());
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
