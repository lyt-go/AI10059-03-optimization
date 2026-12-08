// 分类台渲染与事件：所有数据来自 store 单数据源，每次批处理只渲染一轮。
import { $, action, notify, watchOnline } from "./client.js";
import { store } from "./state.js";
import { network } from "./network.js";
import { loadSeatId, queueSize, saveSeatId } from "./seat.js";

const provenance = new Map(); // recordId -> 最近一次复核回执核对到的送达

function pct(score) {
  return Math.round((score ?? 0) * 100) + "%";
}

function renderItems(snap) {
  const nodes = snap.items.map((row) => {
    const article = document.createElement("article");
    const head = document.createElement("p");
    head.innerHTML = "";
    const no = document.createElement("strong");
    no.textContent = row.acceptNo;
    head.append(no);
    if (row.refNo) {
      const ref = document.createElement("small");
      ref.textContent = `　续办自 ${row.refNo}`;
      head.append(ref);
    }
    const text = document.createElement("p");
    text.textContent = row.text;
    const meta = document.createElement("p");
    const pres = row.presentation || {};
    meta.textContent = `本席所见：${pres.suggested || "证据不足，待人工复核"} · 相似度 ${pct(pres.score)}` +
      (pres.example ? ` · 近邻「${pres.example}」` : " · 无相同文本特征");
    const open = document.createElement("button");
    open.className = "secondary";
    open.textContent = row.reviewed ? `查看复核 · ${row.reviewed}` : `复核 · ${(row.presentation || {}).suggested || "待判断"}`;
    open.onclick = () => store.select(row.id);
    article.append(head, text, meta, open);
    return article;
  });
  $("items").replaceChildren(...(nodes.length ? nodes : "尚无反馈。"));
}

function renderResult(snap) {
  const row = snap.items.find((i) => i.id === snap.selectedId);
  if (!row) {
    $("result").hidden = true;
    return;
  }
  $("result").hidden = false;
  const pres = row.presentation || {};
  $("prediction").textContent =
    `${pres.suggested || "证据不足，待人工复核"} · 本席所见相似度 ${pct(pres.score)}`;
  $("example").textContent = pres.example ? `相近样本（冻结于送达 v${pres.corpusVersion}）：${pres.example}` : "没有相同的文本特征";
  $("accept-meta").textContent = `受理号 ${row.acceptNo}${row.refNo ? "，续办自 " + row.refNo : ""}` +
    `；当前结论：${row.reviewed || "待判断"}（语料 v${row.corpusVersion}）`;
  const base = provenance.get(row.id);
  $("provenance").textContent = base
    ? `本笔确认依据：送达 #${base.deliveryId}（${base.seatId}，${base.deliveredAt}）`
    : `本席最近送达：#${pres.deliveryId ?? "-"}（${pres.deliveredAt ?? "尚未送达"}），保存复核时将回传核对`;
  if (!$("label").options.length) {
    $("label").replaceChildren(
      new Option("请选择主题", ""),
      ...snap.labels.map((t) => new Option(t, t)),
    );
  }
  $("label").value = row.reviewed || pres.suggested || "";
}

function renderConflicts(snap) {
  const section = $("conflict-section");
  const pending = snap.conflicts.filter((c) => c.resolution === "待复核");
  section.hidden = pending.length === 0;
  if (!pending.length) {
    $("conflicts").replaceChildren();
    return;
  }
  const cards = pending.map((c) => {
    const card = document.createElement("article");
    const title = document.createElement("p");
    title.innerHTML = `<strong>${c.accept_no}</strong>　${c.text}`;
    const sides = document.createElement("p");
    sides.textContent =
      `A 席 ${c.seat_a} → ${c.label_a}（送达 #${c.delivery_a}，凭据 ${c.receipt_a}）\n` +
      `B 席 ${c.seat_b} → ${c.label_b}（送达 #${c.delivery_b}，凭据 ${c.receipt_b}）`;
    sides.style.whiteSpace = "pre-line";
    const role = document.createElement("small");
    role.textContent = "先入复核：质检员可立即改判，原坐席仍对该客户负责；退回补证：两席各自补证，质检员不直接改判。";
    const winner = document.createElement("select");
    winner.append(new Option(`采纳 A 席（${c.seat_a}：${c.label_a}）`, c.seat_a));
    winner.append(new Option(`采纳 B 席（${c.seat_b}：${c.label_b}）`, c.seat_b));
    const btnReview = document.createElement("button");
    btnReview.textContent = "先入复核并改判";
    btnReview.onclick = async () => {
      await network.resolveConflict(c.id, { mode: "review", winner: winner.value, decidedBy: snap.seatId });
      notify("复核结论已回写训练清单，下一通咨询将命中该判据");
    };
    const btnRemand = document.createElement("button");
    btnRemand.className = "secondary";
    btnRemand.textContent = "退回两席补证";
    btnRemand.onclick = async () => {
      await network.resolveConflict(c.id, { mode: "remand", decidedBy: snap.seatId });
      notify("已退回原坐席补证，线上复核暂撤，等待两席重新提交");
    };
    const controls = document.createElement("div");
    controls.className = "controls";
    controls.append(winner, btnReview, btnRemand);
    card.append(title, sides, role, controls);
    return card;
  });
  $("conflicts").replaceChildren(...cards);
}

function renderVersions(snap) {
  const select = $("replay-version");
  const current = select.value;
  select.replaceChildren(
    new Option("当前在线语料", ""),
    ...snap.versions.map((v) => new Option(v === 0 ? "v0 出厂基线" : `v${v}`, String(v))),
  );
  if (current) select.value = current;
}

function renderChrome(snap) {
  const pill = $("online-pill");
  pill.textContent = snap.online ? `在线 · ${snap.seatId}` : `离线 · ${snap.seatId}（待补传 ${queueSize()} 条）`;
  pill.classList.toggle("offline", !snap.online);
}

function render(snap) {
  renderChrome(snap);
  renderItems(snap);
  renderResult(snap);
  renderConflicts(snap);
  renderVersions(snap);
}

export async function start(bootData) {
  store.setSeat(loadSeatId());
  $("seat-id").value = store.raw.seatId;
  if (bootData) {
    store.setLabels(bootData.labels);
    store.mergeItems(bootData.items);
    store.mergeItems(bootData.newDeliveries);
  } else {
    await network.recent(0);
  }
  store.subscribe(render);
  await Promise.all([network.refreshConflicts(), network.refreshVersions()]);

  watchOnline((online) => {
    store.setOnline(online);
    if (online) network.syncNow().catch((e) => notify(e.message, true));
  });

  $("seat-id").addEventListener("change", async (e) => {
    const seatId = e.target.value.trim() || "desk";
    saveSeatId(seatId);
    store.setSeat(seatId);
    await network.recent(0);
  });
  $("sync-btn").addEventListener("click", () =>
    network.syncNow().catch((e) => notify(e.message, true)),
  );

  action($("form"), "submit", async () => {
    const text = $("message").value;
    if (navigator.onLine) {
      const item = await network.predictOnline(text);
      notify(`预测已保存（受理号 ${item.acceptNo}），列表已合并为一次渲染`);
    } else {
      network.predictOffline(text);
    }
  });

  action($("review"), "submit", async () => {
    const label = $("label").value;
    if (!label) throw new Error("请选择确认的主题");
    const row = store.get().items.find((i) => i.id === store.raw.selectedId);
    const deliveryId = row?.presentation?.deliveryId;
    if (navigator.onLine) {
      const result = await network.reviewOnline(row.id, label, deliveryId);
      if (result.basedOnDelivery) provenance.set(row.id, result.basedOnDelivery);
      notify("复核已保存并回写训练清单，本笔确认依据的送达已可核对");
    } else {
      network.reviewOffline(row.id, label, deliveryId);
    }
  });

  $("reopen-btn").addEventListener("click", async () => {
    const row = store.get().items.find((i) => i.id === store.raw.selectedId);
    if (!row) return;
    await network.reopenOnline(row.id);
    provenance.delete(row.id);
    notify("已撤销复核，坐席可立即改判（不产生新语料版本）");
  });

  $("replay-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = $("replay-text").value.trim();
    const version = $("replay-version").value;
    if (text.length < 2) return;
    const out = await network.replay(text, version ? Number(version) : null);
    $("replay-out").textContent =
      `v${out.corpusVersion}（样本 ${out.snapshotSize} 条）：${out.suggested || "弃权"} · ` +
      `相似度 ${pct(out.score)}${out.example ? " · 近邻「" + out.example + "」" : ""}`;
  });
}
