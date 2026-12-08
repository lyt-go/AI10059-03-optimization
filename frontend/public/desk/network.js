// 在线直发、离线入队、恢复联网后的增量同步与冲突/版本刷新。
import { api, notify } from "./client.js";
import { store } from "./state.js";
import { dropToken, enqueue, loadQueue } from "./seat.js";

async function recent(after = 0) {
  const data = await api(`/api/intent/recent?seatId=${encodeURIComponent(store.raw.seatId)}&after=${after}`);
  store.setLabels(data.labels);
  store.mergeItems(data.items);
  store.mergeItems(data.newDeliveries);
  return data;
}

async function predictOnline(text) {
  const item = await api("/api/intent/predict", { text, seatId: store.raw.seatId });
  // 同一次有效更新只渲染一次：预测返回与随后的列表合并都进同一批处理。
  store.mergeItems([item]);
  await recent(store.raw.lastDeliveryId);
  store.select(item.id);
  return item;
}

async function reviewOnline(recordId, label, deliveryId) {
  const result = await api(`/api/intent/${recordId}/review`, {
    label,
    seatId: store.raw.seatId,
    deliveryId,
  });
  store.mergeItems([result]);
  await recent(store.raw.lastDeliveryId);
  return result;
}

async function reopenOnline(recordId) {
  const result = await api(`/api/intent/${recordId}/reopen`, { seatId: store.raw.seatId });
  store.mergeItems([result]);
  await recent(store.raw.lastDeliveryId);
  return result;
}

// 断网期间：不发请求，只把操作留在本席，恢复后补传。
function predictOffline(text) {
  const entry = enqueue("predict", { text, clientId: "local-" + Date.now().toString(36) });
  notify(`已离线保存预测（凭据 ${entry.clientToken.slice(0, 8)}），恢复联网后补传`);
}

function reviewOffline(recordId, label, deliveryId) {
  const entry = enqueue("review", { recordId, label, deliveryId });
  notify(`已离线保存复核（客户签收凭据 ${entry.receipt}），恢复联网后补传`);
}

async function refreshConflicts() {
  const data = await api("/api/intent/conflicts");
  store.setConflicts(data.items);
}

async function refreshVersions() {
  const data = await api("/api/intent/corpus/versions?limit=50");
  const versions = [0, ...data.items.map((v) => v.version)];
  store.setVersions([...new Set(versions)].sort((a, b) => a - b));
}

async function resolveConflict(conflictId, body) {
  const result = await api(`/api/intent/conflicts/${conflictId}/resolve`, body);
  await refreshConflicts();
  await recent(0);
  return result;
}

async function replay(text, version) {
  const qs = version ? `?version=${version}` : "";
  return api(`/api/intent/replay${qs}`, { text });
}

// 恢复联网：后端按 state_seq 只补欠缺的反馈；本地队列按序重放，幂等去重。
async function syncNow() {
  if (!navigator.onLine) {
    notify("当前仍处于离线状态，无法同步", true);
    return;
  }
  const seatId = store.raw.seatId;
  // 先把本地离线操作登记到中心队列（已登记的 token 会被去重）。
  for (const entry of loadQueue()) {
    await api("/api/intent/offline/queue", {
      seatId,
      clientToken: entry.clientToken,
      kind: entry.kind,
      payload: { ...entry.payload, receipt: entry.receipt },
    });
  }
  const result = await api("/api/intent/sync", {
    seatId,
    lastDeliveryId: store.raw.lastDeliveryId,
  });
  // 只合并欠缺的反馈，不触碰已呈现且未变化的记录（不整库重下）。
  store.mergeItems(result.missingDeliveries);
  for (const applied of result.applied || []) {
    if (applied.ok) dropToken(applied.clientToken);
    else notify(`离线操作 ${applied.clientToken.slice(0, 8)} 被拒绝：${applied.message}`, true);
  }
  if (result.conflicts?.length) {
    store.setConflicts([...new Map([...store.raw.conflicts, ...result.conflicts].map((c) => [c.id, c])).values()]);
    notify(`同步完成，登记 ${result.conflicts.length} 条同文冲突待受理`);
  } else {
    notify(`同步完成：补传 ${result.missingDeliveries.length} 条欠缺反馈，无整库重下`);
  }
  await Promise.all([refreshConflicts(), refreshVersions(), recent(store.raw.lastDeliveryId)]);
  return result;
}

export const network = {
  recent,
  predictOnline,
  reviewOnline,
  reopenOnline,
  predictOffline,
  reviewOffline,
  refreshConflicts,
  refreshVersions,
  resolveConflict,
  replay,
  syncNow,
};
