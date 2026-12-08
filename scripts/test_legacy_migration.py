#!/usr/bin/env python3
"""验证旧版 records 表（无受理号/时间戳）能自动迁移到新结构。运行：python3 -I 本脚本。"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, "/workspace/backend")

from app.triage import db  # noqa: E402


def main() -> int:
    tmp = tempfile.mkdtemp()
    dbp = os.path.join(tmp, "legacy.sqlite3")
    conn = sqlite3.connect(dbp)
    conn.execute(
        "CREATE TABLE records (id INTEGER PRIMARY KEY, text TEXT NOT NULL, "
        "suggested TEXT, score REAL, example TEXT, reviewed TEXT)"
    )
    conn.executemany(
        "INSERT INTO records(id,text,suggested,score,example,reviewed) VALUES(?,?,?,?,?,?)",
        [
            (1, "登录收不到验证码", "账户问题", 0.7, "登录收不到验证码", "账户问题"),
            (2, "帮我查下快递进度", None, 0.1, "我的订单到哪里了", None),
        ],
    )
    conn.commit()
    conn.close()

    os.environ["INTENT_DB"] = dbp
    with db.session() as c:
        rows = [db.record_payload(r) for r in c.execute("SELECT * FROM records ORDER BY id")]
        for r in rows:
            print(r["id"], r["acceptNo"], "ref=", r["refNo"], "reviewed=", r["reviewed"], "seq=", r["stateSeq"])
        assert len(rows[0]["acceptNo"]) == 16 and rows[0]["acceptNo"].startswith("SL-")
        assert rows[0]["stateSeq"] == 1 and rows[0]["updatedAt"] and rows[0]["createdAt"]
        assert rows[0]["reviewed"] == "账户问题" and rows[1]["reviewed"] is None
        version = c.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()[0]
        print("schema version =", version)
        assert int(version) == db.SCHEMA_VERSION

    # 迁移后再次打开应稳定，不重复迁移、不报错。
    with db.session() as c:
        assert c.execute("SELECT COUNT(*) FROM records").fetchone()[0] == 2
    print("LEGACY_MIGRATION_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
