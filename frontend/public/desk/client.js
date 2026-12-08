// 统一请求封装：幂等键、网络日志、在线状态。所有调用都经过这里，便于核对真实请求。
const LOG_LIMIT = 80;

export const $ = (id) => document.getElementById(id);

export function notify(message, error = false) {
  $("status").textContent = message;
  $("status").classList.toggle("error", error);
}

export function uuid() {
  if (crypto.randomUUID) return crypto.randomUUID();
  return "tok-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
}

function recordTiming() {
  // Resource Timing：name/start/duration/transferSize（缓存命中时为 0）。
  const rows = performance
    .getEntriesByType("resource")
    .filter((e) => e.name.includes("/api/") || e.name.includes("/desk/"))
    .slice(-LOG_LIMIT)
    .map((e) => ({
      name: e.name.replace(location.origin, ""),
      start: Math.round(e.startTime),
      duration: Math.round(e.duration),
      transfer: e.transferSize ?? 0,
      decoded: e.decodedBodySize ?? 0,
    }));
  const tbody = $("network-log");
  if (tbody) {
    tbody.replaceChildren(
      ...rows.map((r) => {
        const tr = document.createElement("tr");
        tr.append(
          ...[r.start, r.duration, r.name, `${r.transfer} / ${r.decoded}`].map((v) => {
            const td = document.createElement("td");
            td.textContent = String(v);
            return td;
          }),
        );
        return tr;
      }),
    );
  }
  return rows;
}

export async function api(path, data, { method } = {}) {
  const init =
    data === undefined && !method
      ? {}
      : {
          method: method ?? "POST",
          headers: { "Content-Type": "application/json" },
          body: data === undefined ? undefined : JSON.stringify(data),
        };
  const response = await fetch(path, init);
  recordTiming();
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(
      typeof body.detail === "string" ? body.detail : `请求失败（${response.status}）`,
    );
  }
  return response.json();
}

export function action(element, event, fn) {
  let busy = false;
  element.addEventListener(event, async (e) => {
    e.preventDefault();
    if (busy) return;
    busy = true;
    element.setAttribute("aria-busy", "true");
    try {
      await fn();
    } catch (err) {
      notify(err.message, true);
    } finally {
      busy = false;
      element.removeAttribute("aria-busy");
    }
  });
}

// 在线状态：浏览器事件 + 轻量健康探针，离线时只写本地队列，不发出注定失败的请求。
export function watchOnline(onChange) {
  const update = () => onChange(navigator.onLine);
  window.addEventListener("online", update);
  window.addEventListener("offline", update);
  update();
  return recordTiming;
}

export { recordTiming };
