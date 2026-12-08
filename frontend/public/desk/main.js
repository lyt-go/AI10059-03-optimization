// 薄引导：等待 index.html 内联脚本早已发出的首读 Promise，避免任何重复的近期列表请求。
import { notify, recordTiming } from "./client.js";
import { start } from "./app.js";

const boot = window.__boot;
const bootMs = boot ? Math.round(performance.now() - boot.t0) : 0;

try {
  const data = boot ? await boot.recentPromise : null;
  if (boot?.recentError) throw boot.recentError;
  await start(data);
  const rows = recordTiming();
  const firstApi = rows.find((r) => r.name.includes("/api/intent/recent"));
  if (firstApi) {
    // 首份近期列表请求在模块执行前就已并行发出，这里只做可观测性记录。
    console.info(
      `[desk] 首份近期列表请求开始于 +${firstApi.start}ms（页面引导后 ${bootMs}ms 模块就绪）`,
    );
  }
} catch (err) {
  notify(err.message || String(err), true);
}
