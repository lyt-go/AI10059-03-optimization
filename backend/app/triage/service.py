"""分类台业务服务：预测/复核/送达凭据/离线双席同步/冲突裁决/版本重演。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from fastapi import HTTPException

from app.triage import db
from app.triage.classifier import BASE_SAMPLES, classify

DEFAULT_SEAT = "desk"


# ---------- 通用读取 ----------

def _labels() -> list[str]:
    return list(BASE_SAMPLES)


def _get_record(db_conn: sqlite3.Connection, record_id: int) -> sqlite3.Row:
    row = db_conn.execute("SELECT * FROM records WHERE id=?", (record_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "记录不存在")
    return row


def _server_ticks(db_conn: sqlite3.Connection) -> dict[str, int]:
    return {
        "lastDeliveryId": db_conn.execute("SELECT COALESCE(MAX(id),0) AS v FROM deliveries").fetchone()["v"],
        "lastRecordId": db_conn.execute("SELECT COALESCE(MAX(id),0) AS v FROM records").fetchone()["v"],
        "lastVersion": db.latest_corpus_version(db_conn),
    }


def _register_delivery(
    db_conn: sqlite3.Connection,
    record_id: int,
    seat_id: str,
    corpus_version: int,
    payload: dict[str, Any],
    state_seq: int,
) -> int:
    cursor = db_conn.execute(
        "INSERT INTO deliveries(record_id,seat_id,corpus_version,state_seq,payload,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (
            record_id,
            seat_id,
            corpus_version,
            state_seq,
            json.dumps(payload, ensure_ascii=False),
            db.utc_now(),
        ),
    )
    return int(cursor.lastrowid)


def _deliver_missing(
    db_conn: sqlite3.Connection, seat_id: str, last_delivery_id: int
) -> list[dict[str, Any]]:
    """增量送达：只补发该席位还没拿到的反馈，已送达且未变化的不重复登记/重传。

    以 state_seq 判定：记录每次有效更新自增；席位最后送达的序号落后即视为欠缺，
    新记录从未送达也欠缺。断线重试因此只补欠缺，绝不整库重下。
    """
    rows = db_conn.execute(
        "SELECT r.* FROM records r LEFT JOIN ("
        "  SELECT record_id, MAX(state_seq) AS last_seq FROM deliveries "
        "  WHERE seat_id=? GROUP BY record_id"
        ") d ON d.record_id=r.id "
        "WHERE d.last_seq IS NULL OR d.last_seq < r.state_seq ORDER BY r.id",
        (seat_id,),
    ).fetchall()
    delivered = []
    for row in rows:
        payload = db.record_payload(row)
        delivery_id = _register_delivery(
            db_conn, row["id"], seat_id, row["corpus_version"], payload, row["state_seq"]
        )
        item = {**payload, "deliveryId": delivery_id}
        item["presentation"] = {
            "deliveryId": delivery_id,
            "corpusVersion": row["corpus_version"],
            "stateSeq": row["state_seq"],
            "suggested": payload["suggested"],
            "score": payload["score"],
            "example": payload["example"],
        }
        delivered.append(item)
    return delivered


# ---------- 在线预测 / 列表 / 详情 ----------

def predict(text: str, seat_id: str = DEFAULT_SEAT) -> dict[str, Any]:
    with db.session() as db_conn:
        snapshot = db.corpus_snapshot(db_conn)
        examples = [(item["text"], item["label"]) for item in snapshot]
        label, score, source = classify(text, examples)
        accept_no = db.next_accept_no(db_conn)
        ref_no = db.referenced_accept_no(db_conn, text)
        version = db.latest_corpus_version(db_conn)
        cursor = db_conn.execute(
            "INSERT INTO records(accept_no,ref_no,text,suggested,score,example,"
            "reviewed,corpus_version,created_at,updated_at) VALUES(?,?,?,?,?,?,NULL,?,?,?)",
            (accept_no, ref_no, text, label, score, source, version, db.utc_now(), db.utc_now()),
        )
        row = _get_record(db_conn, cursor.lastrowid)
        payload = db.record_payload(row)
        delivery_id = _register_delivery(
            db_conn, row["id"], seat_id, version, payload, row["state_seq"]
        )
        return {**payload, "deliveryId": delivery_id, "serverTicks": _server_ticks(db_conn)}


def _attach_presentation(
    db_conn: sqlite3.Connection, item: dict[str, Any], record_id: int, seat_id: str
) -> dict[str, Any]:
    """在 canonical 记录上附加该席位最后一次实际看到的呈现块（分数/近邻冻结）。"""
    delivery = db_conn.execute(
        "SELECT id,corpus_version,state_seq,payload,created_at FROM deliveries "
        "WHERE record_id=? AND seat_id=? ORDER BY id DESC LIMIT 1",
        (record_id, seat_id),
    ).fetchone()
    if delivery is not None:
        presented = json.loads(delivery["payload"])
        item["presentation"] = {
            "deliveryId": delivery["id"],
            "deliveredAt": delivery["created_at"],
            "corpusVersion": delivery["corpus_version"],
            "stateSeq": delivery["state_seq"],
            "suggested": presented["suggested"],
            "score": presented["score"],
            "example": presented["example"],
        }
    return item


def recent(seat_id: str = DEFAULT_SEAT, after_delivery_id: int = 0) -> dict[str, Any]:
    """首轮读取：顺带登记该席位本轮实际收到的送达，供复核回执核对。"""
    with db.session() as db_conn:
        delivered = _deliver_missing(db_conn, seat_id, after_delivery_id)
        rows = db_conn.execute(
            "SELECT * FROM records ORDER BY id DESC LIMIT 25"
        ).fetchall()
        items = []
        for row in rows:
            item = db.record_payload(row)
            _attach_presentation(db_conn, item, row["id"], seat_id)
            items.append(item)
        return {
            "labels": _labels(),
            "items": items,
            "newDeliveries": delivered,
            "serverTicks": _server_ticks(db_conn),
        }


def detail(record_id: int, seat_id: str = DEFAULT_SEAT) -> dict[str, Any]:
    """详情：canonical 字段反映当前真相，presentation 冻结该席位实际看到的近邻。

    工作台与详情对同一席位返回完全相同的呈现块，保证原客户端看到的近邻一致；
    而 reviewed 等结论字段始终是最新值，别席/质检改判后不会被旧送达遮住。
    """
    with db.session() as db_conn:
        row = _get_record(db_conn, record_id)
        item = db.record_payload(row)
        _attach_presentation(db_conn, item, record_id, seat_id)
        item["serverTicks"] = _server_ticks(db_conn)
        return item


# ---------- 人工复核与送达凭据核对 ----------

def review(
    record_id: int,
    label: str,
    seat_id: str = DEFAULT_SEAT,
    delivery_id: int | None = None,
    client_token: str | None = None,
) -> dict[str, Any]:
    if label not in BASE_SAMPLES:
        raise HTTPException(422, "未知标签")
    with db.session() as db_conn:
        return _review_within(db_conn, record_id, label, seat_id, delivery_id, client_token)


def _review_within(
    db_conn: sqlite3.Connection,
    record_id: int,
    label: str,
    seat_id: str,
    delivery_id: int | None,
    client_token: str | None = None,
) -> dict[str, Any]:
    """在既有事务内完成复核，供同步/冲突受理复用同一连接，避免写锁嵌套。"""
    row = _get_record(db_conn, record_id)
    provenance = _check_delivery(db_conn, record_id, seat_id, delivery_id)
    new_version = db.latest_corpus_version(db_conn) + 1
    stamp = db.utc_now()
    db_conn.execute(
        "UPDATE records SET reviewed=?,corpus_version=?,reviewed_at=?,updated_at=?,"
        "state_seq=state_seq+1 WHERE id=?",
        (label, new_version, stamp, stamp, record_id),
    )
    snapshot = db.corpus_snapshot(db_conn)
    db_conn.execute(
        "INSERT INTO corpus_versions(version,record_id,text,label,snapshot,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (
            new_version,
            record_id,
            row["text"],
            label,
            json.dumps(snapshot, ensure_ascii=False),
            db.utc_now(),
        ),
    )
    updated = _get_record(db_conn, record_id)
    payload = db.record_payload(updated)
    feedback_delivery = _register_delivery(
        db_conn, record_id, seat_id, new_version, payload, updated["state_seq"]
    )
    return {
        **payload,
        "deliveryId": feedback_delivery,
        "basedOnDelivery": provenance,
        "serverTicks": _server_ticks(db_conn),
        "clientToken": client_token,
    }


def _check_delivery(
    db_conn: sqlite3.Connection, record_id: int, seat_id: str, delivery_id: int | None
) -> dict[str, Any] | None:
    """核对复核回执引用的送达：必须是该席位收到过、且指向同一记录的反馈。"""
    if not delivery_id:
        return None
    delivery = db_conn.execute(
        "SELECT * FROM deliveries WHERE id=?", (delivery_id,)
    ).fetchone()
    if delivery is None:
        raise HTTPException(409, "回执引用的送达不存在，无法核对确认依据")
    if delivery["record_id"] != record_id:
        raise HTTPException(409, "回执与当前受理号不一致，确认已过期")
    if delivery["seat_id"] != seat_id:
        raise HTTPException(409, "该送达属于其他席位，不能作为本席确认依据")
    return {
        "deliveryId": delivery["id"],
        "seatId": delivery["seat_id"],
        "corpusVersion": delivery["corpus_version"],
        "deliveredAt": delivery["created_at"],
    }


def reopen(record_id: int, seat_id: str = DEFAULT_SEAT) -> dict[str, Any]:
    """坐席立即改判：先撤销自己的复核，记录回到待判断（不产生新语料版本）。"""
    with db.session() as db_conn:
        return _reopen_within(db_conn, record_id, seat_id)


def _reopen_within(
    db_conn: sqlite3.Connection, record_id: int, seat_id: str
) -> dict[str, Any]:
    row = _get_record(db_conn, record_id)
    if row["reviewed"] is None:
        raise HTTPException(409, "该受理号尚未复核，无需撤销")
    db_conn.execute(
        "UPDATE records SET reviewed=NULL,reviewed_at=NULL,updated_at=?,"
        "state_seq=state_seq+1 WHERE id=?",
        (db.utc_now(), record_id),
    )
    updated = _get_record(db_conn, record_id)
    payload = db.record_payload(updated)
    delivery_id = _register_delivery(
        db_conn, record_id, seat_id, row["corpus_version"], payload, updated["state_seq"]
    )
    return {**payload, "deliveryId": delivery_id, "serverTicks": _server_ticks(db_conn)}


# ---------- 离线队列：席位断线期间把操作留在本地，恢复后补传 ----------

def queue_offline(
    seat_id: str,
    kind: str,
    payload: dict[str, Any],
    client_token: str,
) -> dict[str, Any]:
    if kind not in ("predict", "review"):
        raise HTTPException(422, "未知离线操作类型")
    with db.session() as db_conn:
        existing = db_conn.execute(
            "SELECT id,status FROM offline_queues WHERE seat_id=? AND client_token=?",
            (seat_id, client_token),
        ).fetchone()
        if existing is not None:
            # 断线重试是幂等的：同一客户端凭据只入队一次。
            return {"queuedId": existing["id"], "status": existing["status"], "deduplicated": True}
        cursor = db_conn.execute(
            "INSERT INTO offline_queues(seat_id,kind,payload,client_token,created_at) "
            "VALUES(?,?,?,?,?)",
            (seat_id, kind, json.dumps(payload, ensure_ascii=False), client_token, db.utc_now()),
        )
        return {"queuedId": cursor.lastrowid, "status": "待处理", "deduplicated": False}


def sync(seat_id: str, last_delivery_id: int) -> dict[str, Any]:
    """恢复联网：只补读欠缺的反馈 + 顺序重放本席离线队列，不做全量重下。"""
    with db.session() as db_conn:
        missing = _deliver_missing(db_conn, seat_id, last_delivery_id)
        queue = db_conn.execute(
            "SELECT * FROM offline_queues WHERE seat_id=? AND status='待处理' ORDER BY id",
            (seat_id,),
        ).fetchall()
        # 客户端临时 id -> 中心受理号，离线复核引用的本地 id 在此映射。
        id_map: dict[str, int] = {}
        results: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        for queued in queue:
            payload = json.loads(queued["payload"])
            token = queued["client_token"]
            try:
                if queued["kind"] == "predict":
                    outcome = _apply_offline_predict(db_conn, seat_id, payload, token)
                    if payload.get("clientId") is not None:
                        id_map[str(payload["clientId"])] = outcome["record"]["id"]
                    results.append({"clientToken": token, "ok": True, "record": outcome["record"]})
                    db_conn.execute(
                        "UPDATE offline_queues SET status='已同步',record_id=?,synced_at=? WHERE id=?",
                        (outcome["record"]["id"], db.utc_now(), queued["id"]),
                    )
                else:
                    outcome = _apply_offline_review(db_conn, seat_id, payload, token, id_map)
                    results.append({"clientToken": token, "ok": True, **outcome})
                    if "conflict" in outcome:
                        conflicts.append(outcome["conflict"])
                    db_conn.execute(
                        "UPDATE offline_queues SET status='已同步',record_id=?,synced_at=? WHERE id=?",
                        (outcome["recordId"], db.utc_now(), queued["id"]),
                    )
            except HTTPException as exc:
                db_conn.execute(
                    "UPDATE offline_queues SET status='失败',synced_at=? WHERE id=?",
                    (db.utc_now(), queued["id"]),
                )
                results.append({"clientToken": token, "ok": False, "message": exc.detail})
        return {
            "seatId": seat_id,
            "missingDeliveries": missing,
            "applied": results,
            "conflicts": conflicts,
            "serverTicks": _server_ticks(db_conn),
        }


def _apply_offline_predict(
    db_conn: sqlite3.Connection,
    seat_id: str,
    payload: dict[str, Any],
    token: str,
) -> dict[str, Any]:
    text = str(payload.get("text", "")).strip()
    if len(text) < 2:
        raise HTTPException(422, "请至少输入两个字符")
    snapshot = db.corpus_snapshot(db_conn)
    label, score, source = classify(text, [(s["text"], s["label"]) for s in snapshot])
    accept_no = db.next_accept_no(db_conn)
    ref_no = db.referenced_accept_no(db_conn, text)
    version = db.latest_corpus_version(db_conn)
    cursor = db_conn.execute(
        "INSERT INTO records(accept_no,ref_no,text,suggested,score,example,"
        "reviewed,corpus_version,created_at,updated_at) VALUES(?,?,?,?,?,?,NULL,?,?,?)",
        (accept_no, ref_no, text, label, score, source, version, db.utc_now(), db.utc_now()),
    )
    row = _get_record(db_conn, cursor.lastrowid)
    record = db.record_payload(row)
    record["deliveryId"] = _register_delivery(
        db_conn, row["id"], seat_id, version, record, row["state_seq"]
    )
    record["clientToken"] = token
    return {"record": record}


def _apply_offline_review(
    db_conn: sqlite3.Connection,
    seat_id: str,
    payload: dict[str, Any],
    token: str,
    id_map: dict[str, int],
) -> dict[str, Any]:
    raw_ref = payload.get("recordId")
    record_id = id_map.get(str(raw_ref), raw_ref if isinstance(raw_ref, int) else None)
    if record_id is None:
        raise HTTPException(422, "离线复核找不到对应的中心受理号")
    label = str(payload.get("label", ""))
    if label not in BASE_SAMPLES:
        raise HTTPException(422, "未知标签")
    row = _get_record(db_conn, record_id)
    receipt = str(payload.get("receipt") or token)
    delivery_ref = payload.get("deliveryId")
    conflict = _maybe_register_conflict(
        db_conn, row, seat_id, label, delivery_ref, receipt
    )
    outcome = _review_within(
        db_conn, record_id, label, seat_id, delivery_ref, client_token=token
    )
    result = {"recordId": record_id, "acceptNo": outcome["acceptNo"], "review": outcome}
    if conflict is not None:
        db_conn.execute(
            "UPDATE offline_queues SET conflict_id=? WHERE id IN "
            "(SELECT id FROM offline_queues WHERE seat_id=? AND client_token=?)",
            (conflict["id"], seat_id, token),
        )
        result["conflict"] = conflict
    return result


def _maybe_register_conflict(
    db_conn: sqlite3.Connection,
    row: sqlite3.Row,
    seat_id: str,
    label: str,
    delivery_ref: int | None,
    receipt: str,
) -> dict[str, Any] | None:
    """同文不同判：另一席位已持有独立凭据并给出不同标签时登记冲突。

    中心先收到谁不代表谁实际最后答复客户，因此只登记不自动定胜负；
    两侧分别保留各自的送达/客户签收凭据，供复核与退回补证核对。
    """
    if row["reviewed"] is None or row["reviewed"] == label:
        return None
    other = db_conn.execute(
        "SELECT seat_id FROM deliveries WHERE record_id=? AND seat_id<>? LIMIT 1",
        (row["id"], seat_id),
    ).fetchone()
    if other is None:
        return None
    existing = db_conn.execute(
        "SELECT id FROM conflicts WHERE record_id=? AND resolution='待复核' LIMIT 1",
        (row["id"],),
    ).fetchone()
    if existing is not None:
        return db_conflict_payload(db_conn, existing["id"])
    side_a = db_conn.execute(
        "SELECT id,seat_id,created_at FROM deliveries WHERE record_id=? AND seat_id=? "
        "ORDER BY id DESC LIMIT 1",
        (row["id"], other["seat_id"]),
    ).fetchone()
    cursor = db_conn.execute(
        "INSERT INTO conflicts(record_id,accept_no,text,seat_a,label_a,delivery_a,"
        "receipt_a,seat_b,label_b,delivery_b,receipt_b,owner_seat,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            row["id"],
            row["accept_no"],
            row["text"],
            other["seat_id"],
            row["reviewed"],
            side_a["id"] if side_a else None,
            side_a["created_at"] if side_a else None,
            seat_id,
            label,
            delivery_ref,
            receipt,
            other["seat_id"],
            db.utc_now(),
        ),
    )
    return db_conflict_payload(db_conn, cursor.lastrowid)


def db_conflict_payload(db_conn: sqlite3.Connection, conflict_id: int) -> dict[str, Any]:
    row = db_conn.execute("SELECT * FROM conflicts WHERE id=?", (conflict_id,)).fetchone()
    return dict(row) if row is not None else {}


def list_conflicts() -> list[dict[str, Any]]:
    with db.session() as db_conn:
        rows = db_conn.execute("SELECT * FROM conflicts ORDER BY id DESC").fetchall()
        return [dict(row) for row in rows]


def resolve_conflict(
    conflict_id: int,
    mode: str,
    winner: str | None,
    decided_by: str,
) -> dict[str, Any]:
    """两种受理方式：
    - review（先入复核）：质检员立即改判，winner 指向采纳的席位；原客户仍由原坐席负责回复。
    - remand（分别退回原坐席补证）：两席各自撤销/补证后再复核，质检员不直接改判。
    """
    if mode not in ("review", "remand"):
        raise HTTPException(422, "受理方式必须是 review 或 remand")
    with db.session() as db_conn:
        row = db_conn.execute("SELECT * FROM conflicts WHERE id=?", (conflict_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "冲突不存在")
        if row["resolution"] != "待复核":
            raise HTTPException(409, "该冲突已受理")
        if mode == "review":
            if winner not in (row["seat_a"], row["seat_b"]):
                raise HTTPException(422, "必须指定持有独立凭据的一个席位")
            winning_label = row["label_a"] if winner == row["seat_a"] else row["label_b"]
            _review_within(
                db_conn, row["record_id"], winning_label, decided_by, None
            )
            db_conn.execute(
                "UPDATE conflicts SET resolution='复核采纳',winner=?,decided_by=?,"
                "decided_at=? WHERE id=?",
                (winner, decided_by, db.utc_now(), conflict_id),
            )
        else:
            # 退回补证：撤销当前线上复核（记录只有一个 reviewed 字段，撤销一次即可），
            # 再给两席各自登记一条送达，让双方都看到“待补证”的同一份呈现。
            current = _get_record(db_conn, row["record_id"])
            if current["reviewed"] is not None:
                _reopen_within(db_conn, row["record_id"], row["seat_a"])
            pending = _get_record(db_conn, row["record_id"])
            for seat in (row["seat_a"], row["seat_b"]):
                if seat == row["seat_a"] and current["reviewed"] is not None:
                    continue  # reopen 已经给 seat_a 登记过送达
                _register_delivery(
                    db_conn, row["record_id"], seat, pending["corpus_version"],
                    db.record_payload(pending), pending["state_seq"],
                )
            db_conn.execute(
                "UPDATE conflicts SET resolution='退回补证',decided_by=?,decided_at=? WHERE id=?",
                (decided_by, db.utc_now(), conflict_id),
            )
        return db_conflict_payload(db_conn, conflict_id)


# ---------- 按语料版本重演：质检用当时从未输入的问法核对两席分数 ----------

def replay(text: str, version: int | None = None) -> dict[str, Any]:
    with db.session() as db_conn:
        version = db.latest_corpus_version(db_conn) if version is None else version
        try:
            snapshot = db.corpus_snapshot(db_conn, version)
        except KeyError:
            raise HTTPException(404, f"语料版本 {version} 不存在")
        label, score, source = classify(text, [(s["text"], s["label"]) for s in snapshot])
        return {
            "text": text,
            "corpusVersion": version,
            "suggested": label,
            "score": score,
            "example": source,
            "snapshotSize": len(snapshot),
        }


def corpus_versions(limit: int = 20) -> list[dict[str, Any]]:
    with db.session() as db_conn:
        rows = db_conn.execute(
            "SELECT version,record_id,text,label,created_at FROM corpus_versions "
            "ORDER BY version DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]
