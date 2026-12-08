"""分类台 HTTP 路由：在线分类台 + 离线双席同步 + 冲突受理 + 版本重演。"""
from __future__ import annotations

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.triage import service
from app.triage.service import DEFAULT_SEAT

router = APIRouter(prefix="/api/intent", tags=["意图分类器"])


class Input(BaseModel):
    text: str = Field(min_length=2, max_length=1500, pattern=r"\S")
    seatId: str = DEFAULT_SEAT


class ReviewPayload(BaseModel):
    label: str
    seatId: str = DEFAULT_SEAT
    deliveryId: int | None = None
    clientToken: str | None = None
    receipt: str | None = None


class SeatQuery(BaseModel):
    seatId: str = DEFAULT_SEAT


class OfflinePredict(BaseModel):
    text: str
    clientId: str | int | None = None


class OfflineReview(BaseModel):
    recordId: int | str
    label: str
    deliveryId: int | None = None
    receipt: str | None = None


class OfflineEnvelope(BaseModel):
    seatId: str
    clientToken: str
    kind: str
    payload: dict


class SyncQuery(BaseModel):
    seatId: str
    lastDeliveryId: int = 0


class ResolvePayload(BaseModel):
    mode: str
    winner: str | None = None
    decidedBy: str


class ReplayPayload(BaseModel):
    text: str = Field(min_length=2, max_length=1500, pattern=r"\S")


@router.post("/predict")
def predict(item: Input):
    return service.predict(item.text.strip(), item.seatId)


@router.get("/recent")
def recent(
    seatId: str = DEFAULT_SEAT,
    after: int = Query(default=0, description="席位已收到的最大送达 id，仅补欠缺部分"),
):
    return service.recent(seatId, after)


@router.get("/items/{item_id}")
def detail(item_id: int, seatId: str = DEFAULT_SEAT):
    return service.detail(item_id, seatId)


@router.post("/{item_id}/review")
def review(item_id: int, item: ReviewPayload):
    return service.review(
        item_id, item.label, item.seatId, item.deliveryId, item.clientToken
    )


@router.post("/{item_id}/reopen")
def reopen(item_id: int, item: SeatQuery):
    return service.reopen(item_id, item.seatId)


# ---------- 离线双席 ----------

@router.post("/offline/queue")
def queue(item: OfflineEnvelope):
    return service.queue_offline(item.seatId, item.kind, item.payload, item.clientToken)


@router.post("/sync")
def sync(item: SyncQuery):
    return service.sync(item.seatId, item.lastDeliveryId)


@router.get("/conflicts")
def conflicts():
    return {"items": service.list_conflicts()}


@router.post("/conflicts/{conflict_id}/resolve")
def resolve(conflict_id: int, item: ResolvePayload):
    return service.resolve_conflict(
        conflict_id, item.mode, item.winner, item.decidedBy
    )


# ---------- 语料版本与重演 ----------

@router.get("/corpus/versions")
def versions(limit: int = 20):
    return {"items": service.corpus_versions(limit)}


@router.post("/replay")
def replay(item: ReplayPayload, version: int | None = Query(default=None)):
    return service.replay(item.text.strip(), version)
