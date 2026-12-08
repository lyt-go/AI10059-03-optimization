"""分类台 SQLite 数据层：记录、语料版本、送达凭据、离线同步水位与冲突登记。

设计要点
- records：每条咨询一个可核对受理号（续办引用原受理号，同文新咨询另发新号）。
- corpus_versions：每次有效复核产生一个新语料版本，快照可重放当时分数。
- deliveries：每次把反馈送到浏览器都登记一条，复核回执带回 delivery_id，
  因此可以查明“一笔确认到底用了哪次送达浏览器的反馈”。
- sync_cursors / offline_queues / conflicts：两台离线培训席的增量同步与冲突。
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Iterator

SCHEMA_VERSION = 3

# 旧案续办：正文中引用既有受理号，例如 SL-20261208-0007 / WO-2026-11。
REF_PATTERN = re.compile(r"(?:SL-\d{8}-\d{4}|WO-\d{4}-\d+)")
ACCEPT_PREFIX = "SL"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def today_compact() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d")


def connect() -> sqlite3.Connection:
    path = Path(os.environ.get("INTENT_DB", "runtime/intent.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    _migrate(db)
    return db


@contextmanager
def session() -> Iterator[sqlite3.Connection]:
    with closing(connect()) as db, db:
        yield db


def _migrate(db: sqlite3.Connection) -> None:
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS records (
            id INTEGER PRIMARY KEY,
            accept_no TEXT NOT NULL UNIQUE,
            ref_no TEXT,
            text TEXT NOT NULL,
            suggested TEXT,
            score REAL,
            example TEXT,
            reviewed TEXT,
            corpus_version INTEGER NOT NULL DEFAULT 0,
            state_seq INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            reviewed_at TEXT
        );
        CREATE TABLE IF NOT EXISTS corpus_versions (
            version INTEGER PRIMARY KEY,
            record_id INTEGER NOT NULL REFERENCES records(id),
            text TEXT NOT NULL,
            label TEXT NOT NULL,
            snapshot TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS deliveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            record_id INTEGER NOT NULL REFERENCES records(id),
            seat_id TEXT NOT NULL,
            corpus_version INTEGER NOT NULL,
            state_seq INTEGER NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sync_cursors (
            seat_id TEXT PRIMARY KEY,
            last_delivery_id INTEGER NOT NULL DEFAULT 0,
            last_record_id INTEGER NOT NULL DEFAULT 0,
            last_version INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS offline_queues (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            seat_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            client_token TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT '待处理',
            record_id INTEGER,
            conflict_id INTEGER,
            created_at TEXT NOT NULL,
            synced_at TEXT,
            UNIQUE(seat_id, client_token)
        );
        CREATE TABLE IF NOT EXISTS conflicts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            record_id INTEGER NOT NULL REFERENCES records(id),
            accept_no TEXT NOT NULL,
            text TEXT NOT NULL,
            seat_a TEXT NOT NULL,
            label_a TEXT NOT NULL,
            delivery_a INTEGER,
            receipt_a TEXT,
            seat_b TEXT NOT NULL,
            label_b TEXT NOT NULL,
            delivery_b INTEGER,
            receipt_b TEXT,
            owner_seat TEXT,
            winner TEXT,
            resolution TEXT NOT NULL DEFAULT '待复核',
            decided_by TEXT,
            decided_at TEXT,
            created_at TEXT NOT NULL
        );
        """
    )
    row = db.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()
    version = int(row["value"]) if row else 0
    if version < 1:
        _migrate_legacy_records(db)
    if version < SCHEMA_VERSION:
        db.execute(
            "INSERT INTO schema_meta(key,value) VALUES('version',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(SCHEMA_VERSION),),
        )


def _migrate_legacy_records(db: sqlite3.Connection) -> None:
    """把只有 id/text/... 的旧表数据补成带受理号与时间戳的新结构。"""
    columns = {r[1] for r in db.execute("PRAGMA table_info(records)")}
    if {"accept_no", "created_at"}.issubset(columns):
        return
    legacy = db.execute(
        "SELECT id,text,suggested,score,example,reviewed FROM records ORDER BY id"
    ).fetchall()
    if not legacy:
        return
    day = today_compact()
    db.execute("ALTER TABLE records RENAME TO records_legacy")
    db.execute(
        "CREATE TABLE records ("
        "id INTEGER PRIMARY KEY, accept_no TEXT NOT NULL UNIQUE, ref_no TEXT, "
        "text TEXT NOT NULL, suggested TEXT, score REAL, example TEXT, reviewed TEXT, "
        "corpus_version INTEGER NOT NULL DEFAULT 0, state_seq INTEGER NOT NULL DEFAULT 1, "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, reviewed_at TEXT)"
    )
    for row in legacy:
        accept_no = f"{ACCEPT_PREFIX}-{day}-{int(row['id']):04d}"
        ref = REF_PATTERN.search(row["text"] or "")
        stamp = utc_now()
        db.execute(
            "INSERT INTO records(id,accept_no,ref_no,text,suggested,score,example,"
            "reviewed,corpus_version,state_seq,created_at,updated_at,reviewed_at) "
            "VALUES(?,?,?,?,?,?,?,?,0,1,?,?,?)",
            (
                row["id"],
                accept_no,
                ref.group(0) if ref else None,
                row["text"],
                row["suggested"],
                row["score"],
                row["example"],
                row["reviewed"],
                stamp,
                stamp,
                stamp if row["reviewed"] else None,
            ),
        )
    db.execute("DROP TABLE records_legacy")


def next_accept_no(db: sqlite3.Connection) -> str:
    day = today_compact()
    row = db.execute(
        "SELECT COUNT(*) AS n FROM records WHERE accept_no LIKE ?", (f"{ACCEPT_PREFIX}-{day}-%",)
    ).fetchone()
    return f"{ACCEPT_PREFIX}-{day}-{row['n'] + 1:04d}"


def referenced_accept_no(db: sqlite3.Connection, text: str) -> str | None:
    """旧案续办：正文引用的受理号在库中存在时沿用，否则按新咨询发新号。"""
    match = REF_PATTERN.search(text)
    if not match:
        return None
    ref = match.group(0)
    found = db.execute("SELECT 1 FROM records WHERE accept_no=?", (ref,)).fetchone()
    return ref if found else None


def latest_corpus_version(db: sqlite3.Connection) -> int:
    row = db.execute("SELECT MAX(version) AS v FROM corpus_versions").fetchone()
    return int(row["v"] or 0)


def corpus_snapshot(db: sqlite3.Connection, version: int | None = None) -> list[dict[str, str]]:
    """取某个语料版本的快照；version 为空时取当前在线语料（基线+全部有效复核）。

    version=0 是隐式的出厂基线版本（尚无任何复核），不要求有版本行。
    """
    if version is None:
        from app.triage.classifier import baseline_corpus

        snapshot = [{"text": text, "label": label} for text, label in baseline_corpus()]
        rows = db.execute(
            "SELECT text,reviewed FROM records WHERE reviewed IS NOT NULL ORDER BY id"
        )
        for row in rows:
            snapshot.append({"text": row["text"], "label": row["reviewed"]})
        return snapshot
    if version == 0:
        from app.triage.classifier import baseline_corpus

        return [{"text": text, "label": label} for text, label in baseline_corpus()]
    row = db.execute(
        "SELECT snapshot FROM corpus_versions WHERE version=?", (version,)
    ).fetchone()
    if row is None:
        raise KeyError(version)
    return json.loads(row["snapshot"])


def record_payload(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "acceptNo": row["accept_no"],
        "refNo": row["ref_no"],
        "text": row["text"],
        "suggested": row["suggested"],
        "score": row["score"],
        "example": row["example"],
        "reviewed": row["reviewed"],
        "corpusVersion": row["corpus_version"],
        "stateSeq": row["state_seq"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "reviewedAt": row["reviewed_at"],
    }
