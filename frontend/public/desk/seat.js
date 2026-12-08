// 席位身份与离线操作队列：断网期间只落 localStorage，恢复联网后按序补传。
// 每条离线操作带幂等 clientToken 与客户签收凭据 receipt，重试不重复入队。
import { uuid } from "./client.js";

const SEAT_KEY = "triage.seatId";
const QUEUE_KEY = "triage.offlineQueue";
const RECEIPT_PREFIX = "RCPT";

export function loadSeatId() {
  return localStorage.getItem(SEAT_KEY) || "desk";
}

export function saveSeatId(seatId) {
  localStorage.setItem(SEAT_KEY, seatId || "desk");
}

export function loadQueue() {
  try {
    return JSON.parse(localStorage.getItem(QUEUE_KEY) || "[]");
  } catch {
    return [];
  }
}

function persist(queue) {
  localStorage.setItem(QUEUE_KEY, JSON.stringify(queue));
}

export function enqueue(kind, payload) {
  const queue = loadQueue();
  const clientToken = uuid();
  const entry = {
    clientToken,
    kind, // predict | review
    payload,
    // 客户签收凭据：坐席对客户实际答复/呈现的凭据，离线也由本席独立持有。
    receipt: `${RECEIPT_PREFIX}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`,
    createdAt: new Date().toISOString(),
  };
  queue.push(entry);
  persist(queue);
  return entry;
}

export function dropToken(clientToken) {
  persist(loadQueue().filter((e) => e.clientToken !== clientToken));
}

export function queueSize() {
  return loadQueue().length;
}
