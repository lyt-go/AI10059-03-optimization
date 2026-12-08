// 单数据源 + 微任务批处理：任意连续多次 mutate 在同一轮事件循环里只触发一次渲染。
// 首轮读取、预测后刷新、人工确认后刷新都汇入这里，杜绝一次有效更新渲染多次。
import { recordTiming } from "./client.js";

const state = {
  seatId: "desk",
  online: navigator.onLine,
  labels: [],
  items: new Map(), // id -> canonical 记录（含 presentation 块）
  selectedId: null,
  conflicts: [],
  versions: [0],
  lastDeliveryId: 0,
  renderCount: 0,
};

let queued = false;
const listeners = new Set();

function scheduleRender() {
  if (queued) return;
  queued = true;
  queueMicrotask(() => {
    queued = false;
    state.renderCount += 1;
    const snapshot = snapshotOf();
    listeners.forEach((fn) => fn(snapshot));
    recordTiming();
  });
}

function snapshotOf() {
  return {
    ...state,
    items: [...state.items.values()].sort((a, b) => b.id - a.id),
  };
}

export const store = {
  get: snapshotOf,
  raw: state,

  subscribe(fn) {
    listeners.add(fn);
    fn(snapshotOf());
    return () => listeners.delete(fn);
  },

  // 以下所有写操作只改状态、排一次渲染；连续合并（如预测后应用 recent）不会渲染两次。
  setSeat(seatId) {
    state.seatId = seatId || "desk";
    scheduleRender();
  },
  setOnline(online) {
    state.online = online;
    scheduleRender();
  },
  setLabels(labels) {
    state.labels = labels ?? state.labels;
    scheduleRender();
  },
  mergeItems(items) {
    if (!items?.length) return;
    let changed = false;
    for (const item of items) {
      const prev = state.items.get(item.id);
      const prevDelivery = prev?.presentation?.deliveryId ?? prev?.deliveryId;
      const nextDelivery = item.presentation?.deliveryId ?? item.deliveryId;
      // 切席位时 stateSeq 可能不变，但送达凭据不同，呈现块必须换成新席位的。
      if (
        !prev ||
        prev.stateSeq !== item.stateSeq ||
        prev.reviewed !== item.reviewed ||
        prevDelivery !== nextDelivery
      ) {
        state.items.set(item.id, { ...(prev || {}), ...item });
        changed = true;
      }
      if (nextDelivery) state.lastDeliveryId = Math.max(state.lastDeliveryId, nextDelivery);
    }
    if (changed) scheduleRender();
  },
  select(id) {
    state.selectedId = id;
    scheduleRender();
  },
  setConflicts(conflicts) {
    state.conflicts = conflicts ?? [];
    scheduleRender();
  },
  setVersions(versions) {
    state.versions = versions;
    scheduleRender();
  },
};
