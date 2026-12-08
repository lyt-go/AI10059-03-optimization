#!/usr/bin/env python3
"""分类台端到端核对：受理号、送达凭据、离线双席冲突、增量去重、版本重演。

自隔离设计：每次运行生成唯一 runId，席位、幂等键都带 runId 后缀，
断言使用“相对增量”而非绝对版本号，因此可在任意数据库状态下重复执行。
用标准库 urllib，通过 HTTP 打真实运行中的服务。
运行：python3 -I scripts/e2e_triage.py
"""
from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request
import uuid

BASE = "http://127.0.0.1:8000/api/intent"
ACCEPT_RE = re.compile(r"^SL-\d{8}-\d{4}$")
RUN = uuid.uuid4().hex[:8]
DESK = f"desk-{RUN}"
SEAT_A = f"seat-alpha-{RUN}"
SEAT_B = f"seat-beta-{RUN}"
PASS = 0
FAIL = 0


def call(method: str, path: str, body: dict | None = None, expect: int = 200):
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read())
            assert resp.status == expect, f"{path} 状态 {resp.status} != {expect}"
            return payload
    except urllib.error.HTTPError as exc:
        payload = json.loads(exc.read())
        assert exc.code == expect, f"{path} 状态 {exc.code} != {expect}: {payload}"
        return payload


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        print(f"  ✗ {name} {detail}")


def latest_version() -> int:
    items = call("GET", "/corpus/versions?limit=100")["items"]
    return max((v["version"] for v in items), default=0)


def main() -> int:
    print(f"== 运行隔离 runId={RUN} ==")
    ver0 = latest_version()

    print("== 1. 受理号：新来咨询 / 旧案续办 / 同文新咨询 ==")
    first = call("POST", "/predict", {"text": "登录页面收不到验证码", "seatId": DESK})
    no1 = first["acceptNo"]
    check("首条咨询拿到受理号", bool(ACCEPT_RE.match(no1)), no1)
    check("预测返回送达凭据 deliveryId", isinstance(first["deliveryId"], int))

    renewal = call("POST", "/predict",
                   {"text": f"旧案续办：{no1} 的验证码问题还没解决", "seatId": DESK})
    check("旧案续办引用原受理号", renewal["refNo"] == no1, str(renewal))
    check("续办本身另发新受理号", renewal["acceptNo"] != no1)

    same_text = call("POST", "/predict", {"text": "登录页面收不到验证码", "seatId": DESK})
    check("同文新来咨询另发受理号", same_text["acceptNo"] not in (no1, renewal["acceptNo"]))

    print("== 2. 首轮读取登记送达，重复读取不重复送达 ==")
    recent = call("GET", f"/recent?seatId={DESK}")
    listed = next(i for i in recent["items"] if i["id"] == first["id"])
    check("近期列表带送达凭据",
          listed.get("presentation", {}).get("deliveryId") == first["deliveryId"])
    again = call("GET", f"/recent?seatId={DESK}&after={recent['serverTicks']['lastDeliveryId']}")
    check("再次轮询没有新送达（去重）", again["newDeliveries"] == [])

    print("== 3. 复核回执必须能对上某次送达 ==")
    review = call("POST", f"/{first['id']}/review",
                  {"label": "账户问题", "seatId": DESK, "deliveryId": first["deliveryId"]})
    check("复核结果注明依据的送达",
          review["basedOnDelivery"] and review["basedOnDelivery"]["deliveryId"] == first["deliveryId"],
          str(review))
    check("有效复核产生新语料版本（latest+1）", review["corpusVersion"] == ver0 + 1)
    bad = call("POST", f"/{first['id']}/review",
               {"label": "账户问题", "seatId": DESK, "deliveryId": 999999}, expect=409)
    check("伪造送达凭据被拒绝", "送达" in bad["detail"], str(bad))
    other_seat = call("POST", f"/{first['id']}/review",
                      {"label": "账户问题", "seatId": f"intruder-{RUN}",
                       "deliveryId": first["deliveryId"]}, expect=409)
    check("别席凭据不能作为本席依据", "其他席位" in other_seat["detail"], str(other_seat))

    print("== 4. 工作台与详情对同一席位呈现一致 ==")
    detail = call("GET", f"/items/{first['id']}?seatId={DESK}")
    check("详情近邻/分数与列表送达一致",
          detail["presentation"]["example"] == listed["presentation"]["example"]
          and detail["presentation"]["score"] == listed["presentation"]["score"],
          f"{detail.get('presentation')} vs {listed.get('presentation')}")
    check("详情结论字段保持当前真相",
          detail["reviewed"] == "账户问题" and detail["corpusVersion"] == ver0 + 1)

    print("== 5. 离线双席：同一来电、不同判断、各自独立凭据 ==")
    call_text = f"怎么开通会员自动续费（演练{RUN}）"
    online = call("POST", "/predict", {"text": call_text, "seatId": SEAT_A})
    beta_view = call("GET", f"/recent?seatId={SEAT_B}")
    beta_delivery = next(i["presentation"]["deliveryId"]
                         for i in beta_view["newDeliveries"] if i["id"] == online["id"])
    alpha_delivery = online["deliveryId"]
    check("两席凭据彼此独立", beta_delivery != alpha_delivery)

    tok_a1, tok_b1 = f"{RUN}-alpha-r1", f"{RUN}-beta-r1"
    call("POST", "/offline/queue", {
        "seatId": SEAT_A, "clientToken": tok_a1, "kind": "review",
        "payload": {"recordId": online["id"], "label": "功能咨询",
                    "deliveryId": alpha_delivery, "receipt": f"签收-{RUN}-A-001"}})
    dup = call("POST", "/offline/queue", {
        "seatId": SEAT_A, "clientToken": tok_a1, "kind": "review",
        "payload": {"recordId": online["id"], "label": "功能咨询", "deliveryId": alpha_delivery}})
    check("断线重试幂等去重", dup.get("deduplicated") is True)
    call("POST", "/offline/queue", {
        "seatId": SEAT_B, "clientToken": tok_b1, "kind": "review",
        "payload": {"recordId": online["id"], "label": "投诉建议",
                    "deliveryId": beta_delivery, "receipt": f"签收-{RUN}-B-002"}})

    print("== 6. 恢复联网：beta 先到、alpha 后到，顺序不决定谁对 ==")
    sync_beta = call("POST", "/sync", {"seatId": SEAT_B, "lastDeliveryId": 0})
    check("beta 同步成功", any(r["ok"] and r["clientToken"] == tok_b1 for r in sync_beta["applied"]))
    check("beta 只补欠缺的送达", all(d["id"] <= online["id"] for d in sync_beta["missingDeliveries"]))
    sync_alpha = call("POST", "/sync", {"seatId": SEAT_A, "lastDeliveryId": alpha_delivery})
    check("alpha 同步后登记冲突", len(sync_alpha["conflicts"]) == 1, str(sync_alpha))
    conflict = sync_alpha["conflicts"][0]
    check("冲突保留两席各自标签", conflict["label_a"] != conflict["label_b"])
    check("冲突保留两席各自凭据", conflict["delivery_a"] and conflict["delivery_b"])
    check("冲突初始为待复核", conflict["resolution"] == "待复核")

    sync_again = call("POST", "/sync", {"seatId": SEAT_B, "lastDeliveryId": 999999})
    check("离线队列不重复重放",
          all(r["clientToken"] not in (tok_a1, tok_b1) for r in sync_again["applied"]))
    missing_ids = [d["id"] for d in sync_again["missingDeliveries"]]
    check("只补真正欠缺的反馈、不整库重下",
          all(i <= online["id"] for i in missing_ids) and len(missing_ids) == len(set(missing_ids)),
          str(missing_ids))

    print("== 7. 受理方式一：先入复核，质检员可立即改判 ==")
    ver_before_qc = latest_version()
    resolved = call("POST", f"/conflicts/{conflict['id']}/resolve",
                    {"mode": "review", "winner": SEAT_B, "decidedBy": f"qc-{RUN}"})
    check("复核采纳 beta 判据",
          resolved["resolution"] == "复核采纳" and resolved["winner"] == SEAT_B)
    after = call("GET", f"/items/{online['id']}?seatId={SEAT_B}")
    check("改判立即落到记录", after["reviewed"] == "投诉建议")
    check("改判产生新语料版本", after["corpusVersion"] > ver_before_qc)
    resync = call("POST", "/sync", {"seatId": SEAT_B, "lastDeliveryId": 999999})
    refreshed = next(i for i in resync["missingDeliveries"] if i["id"] == online["id"])
    check("跨席改判通过增量送达补到本席", refreshed["reviewed"] == "投诉建议")

    print("== 8. 受理方式二：退回原坐席补证 ==")
    second = call("POST", "/predict",
                  {"text": f"优惠券如何使用不了（演练{RUN}）", "seatId": SEAT_A})
    call("GET", f"/recent?seatId={SEAT_B}")
    beta_delivery2 = next(i["presentation"]["deliveryId"]
                          for i in call("GET", f"/recent?seatId={SEAT_B}")["items"]
                          if i["id"] == second["id"])
    call("POST", f"/{second['id']}/review",
         {"label": "功能咨询", "seatId": SEAT_A, "deliveryId": second["deliveryId"]})
    call("POST", "/offline/queue", {
        "seatId": SEAT_B, "clientToken": f"{RUN}-beta-r2", "kind": "review",
        "payload": {"recordId": second["id"], "label": "退款申请", "deliveryId": beta_delivery2}})
    sync2 = call("POST", "/sync", {"seatId": SEAT_B, "lastDeliveryId": 0})
    cid2 = sync2["conflicts"][0]["id"]
    remand = call("POST", f"/conflicts/{cid2}/resolve",
                  {"mode": "remand", "decidedBy": f"qc-{RUN}"})
    check("退回补证受理", remand["resolution"] == "退回补证")
    remanded = call("GET", f"/items/{second['id']}?seatId={SEAT_A}")
    check("线上复核被撤销、等待两席补证", remanded["reviewed"] is None)

    print("== 8.5 离线预测入队，恢复后重放并拿到中心受理号 ==")
    local_id = f"local-{RUN}"
    tok_p = f"{RUN}-alpha-p1"
    call("POST", "/offline/queue", {
        "seatId": SEAT_A, "clientToken": tok_p, "kind": "predict",
        "payload": {"text": f"退货地址是什么来着（演练{RUN}）", "clientId": local_id}})
    sync3 = call("POST", "/sync", {"seatId": SEAT_A, "lastDeliveryId": 0})
    pred_applied = next(r for r in sync3["applied"] if r["clientToken"] == tok_p)
    check("离线预测重放成功并受理",
          pred_applied["ok"] and ACCEPT_RE.match(pred_applied["record"]["acceptNo"]))
    sync3b = call("POST", "/sync", {"seatId": SEAT_A, "lastDeliveryId": 0})
    check("已同步队列不重复重放", all(r["clientToken"] != tok_p for r in sync3b["applied"]))
    offline_rec = next(i for i in call("GET", f"/recent?seatId={SEAT_A}")["items"]
                       if i["text"] == f"退货地址是什么来着（演练{RUN}）")
    check("离线预测在中心有独立受理号",
          offline_rec["acceptNo"] == pred_applied["record"]["acceptNo"])

    print("== 9. 语料版本重演：新问法按交付时样本分别打分 ==")
    wording = f"会员扣费能不能关掉（{RUN}）"  # 本次运行从未输入过的问法
    v0 = call("POST", "/replay?version=0", {"text": wording})
    v_now = call("POST", "/replay", {"text": wording})
    check("可重演交付时（v0 出厂基线 20 条）",
          v0["corpusVersion"] == 0 and v0["snapshotSize"] == 20)
    check("当前在线语料已含复核样本", v_now["snapshotSize"] > 20)
    check("新问法在两版本下可比较",
          v0["score"] != v_now["score"] or v0["example"] != v_now["example"])
    next_call = call("POST", "/predict", {"text": wording, "seatId": DESK})
    check("下一通在线来电沿用最新判据",
          next_call["corpusVersion"] == v_now["corpusVersion"])
    check("每次有效更正都有版本可查", latest_version() >= ver0 + 1)

    print(f"\n结果：{PASS} 通过，{FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
