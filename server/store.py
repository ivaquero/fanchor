"""生成记录：SQLite 一张表，按时间倒序列出，按 id 取全文。

为什么不放浏览器
    浏览器只有一个 `localStorage`，换台机器就没了，也没法让团队互相看到。放进服务端
    库之后，同一份记录在哪台设备上都能打开。

为什么是 SQLite
    发布沙箱只给一个端口和一个进程，没有可外接的数据库；`sqlite3` 是标准库，零依赖。
    写入量是「一次生成一条」，并发上限由 WAL + 10 秒忙等待兜住。

⚠️ 沙箱的文件系统不保证跨发布保留。要真正长期留存，得换成云数据库 —— 云服务激活
被拒，所以这里先落在 `ANCHOR_DATA_DIR`，接口形状按「可替换的存储」设计。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from .identity import data_dir

__all__ = ["DB_NAME", "delete", "get", "list_runs", "save"]

DB_NAME = "history.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id          TEXT PRIMARY KEY,
    created_at  TEXT NOT NULL,
    member      TEXT NOT NULL,
    lang        TEXT NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    slug        TEXT NOT NULL DEFAULT '',
    mock        INTEGER NOT NULL DEFAULT 0,
    questions   INTEGER NOT NULL DEFAULT 0,
    minutes     INTEGER NOT NULL DEFAULT 0,
    stats       TEXT NOT NULL DEFAULT '{}',
    answers     TEXT NOT NULL DEFAULT '{}',
    md          TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS runs_by_time ON runs (created_at DESC);
"""


def _db() -> Path:
    return data_dir() / DB_NAME


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(_db(), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    return conn


@contextmanager
def _session() -> Generator[sqlite3.Connection]:
    """一次连接、一次事务、一定关闭。

    `sqlite3.Connection` 的上下文管理器只管提交/回滚，**不关连接**；Windows 上没关
    的连接会把 `-wal` 文件攥住，连删除工作目录都会失败。所以这里显式关。
    """
    conn = _connect()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _row(row: sqlite3.Row, *, full: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": row["id"],
        "created_at": row["created_at"],
        "member": row["member"],
        "lang": row["lang"],
        "title": row["title"],
        "slug": row["slug"],
        "mock": bool(row["mock"]),
        "questions": row["questions"],
        "minutes": row["minutes"],
        "stats": json.loads(row["stats"] or "{}"),
    }
    if full:
        out["answers"] = json.loads(row["answers"] or "{}")
        out["md"] = row["md"]
    return out


def save(
    *,
    member: str,
    lang: str,
    md: str,
    stats: dict[str, Any] | None = None,
    answers: dict[str, Any] | None = None,
    title: str = "",
    slug: str = "",
    mock: bool = False,
) -> dict[str, Any]:
    """写一条记录，返回 `{id, created_at}`。id 带时间前缀，方便肉眼看顺序。"""
    stats = stats or {}
    now = datetime.now(UTC)
    run_id = f"{now:%Y%m%d-%H%M%S}-{uuid4().hex[:6]}"
    created = now.isoformat(timespec="seconds")
    with _session() as conn:
        conn.execute(
            "INSERT INTO runs (id, created_at, member, lang, title, slug, mock,"
            " questions, minutes, stats, answers, md)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                created,
                member,
                lang,
                title,
                slug,
                int(bool(mock)),
                int(stats.get("questions") or 0),
                int(stats.get("minutes") or 0),
                json.dumps(stats, ensure_ascii=False),
                json.dumps(answers or {}, ensure_ascii=False),
                md,
            ),
        )
    return {"id": run_id, "created_at": created}


def list_runs(limit: int = 60, *, member: str | None = None) -> list[dict[str, Any]]:
    """按时间倒序列出记录。给了 `member` 就只列他的 —— 现在身份是本机 uid。"""
    sql = "SELECT * FROM runs"
    args: tuple[Any, ...] = ()
    if member is not None:
        sql += " WHERE member = ?"
        args = (member,)
    sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
    args += (max(1, min(int(limit), 200)),)
    with _session() as conn:
        rows = conn.execute(sql, args).fetchall()
    return [_row(r, full=False) for r in rows]


def get(run_id: str) -> dict[str, Any] | None:
    with _session() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    return _row(row, full=True) if row else None


def delete(run_id: str) -> str | None:
    """删一条，返回它的署名；没这条记录就返回 `None`。"""
    with _session() as conn:
        row = conn.execute("SELECT member FROM runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
    return str(row["member"])
