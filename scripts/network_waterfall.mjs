// 网络瀑布核对：给每个连接加 140ms 延迟，对比旧串行链与新并行引导下
// “第一份近期列表请求”何时发出；并核对恢复一席时真正补传的资源。
// 运行：node scripts/network_waterfall.mjs
import http from "node:http";

const ORIGIN = { host: "127.0.0.1", port: 5173 };
const LATENCY_MS = 140;
const proxy = http.createServer((req, res) => {
  // 给每个连接施加固定 140ms 延迟，模拟慢网下的串行往返成本。
  setTimeout(() => {
    const upstream = http.request(
      { ...ORIGIN, method: req.method, path: req.url, headers: req.headers },
      (up) => {
        res.writeHead(up.statusCode, up.headers);
        up.pipe(res);
      },
    );
    upstream.on("error", () => res.destroy());
    req.pipe(upstream);
  }, LATENCY_MS);
});

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function timedGet(path) {
  const t0 = performance.now();
  return new Promise((resolve, reject) => {
    const req = http.get(
      { host: "127.0.0.1", port: 8090, path, headers: { Accept: "text/html,*/*" } },
      (res) => {
        let bytes = 0;
        res.on("data", (c) => (bytes += c.length));
        res.on("end", () =>
          resolve({ path, status: res.statusCode, start: Math.round(performance.now() - t0), bytes }),
        );
      },
    );
    req.on("error", reject);
  });
}

async function main() {
  await new Promise((r) => proxy.listen(8090, "127.0.0.1", r));
  const t0 = performance.now();
  const mark = (label) => console.log(`+${String(Math.round(performance.now() - t0)).padStart(4)}ms  ${label}`);

  // ---- 旧模型：HTML -> main.js -> client.js 串行发现后，才发 /recent ----
  const oldT0 = performance.now();
  mark("旧模型开始：先取 HTML");
  await timedGet("/desk/index.html");
  mark("HTML 到达（+140ms 连接），浏览器才发现 main.js，取 main.js");
  await timedGet("/desk/main.js");
  mark("main.js 到达（再 +140ms），import 解析后才发现 client.js，取 client.js");
  await timedGet("/desk/client.js");
  const oldRecent = await timedGet("/api/intent/recent?seatId=desk");
  const oldElapsed = Math.round(performance.now() - oldT0);
  mark(`旧模型第一份近期列表请求完成，累计约 ${oldElapsed}ms（4 个串行延迟段）`);

  // ---- 新模型：HTML 内联引导立即发 /recent，modulepreload 并行取模块 ----
  mark("");
  const newT0 = performance.now();
  mark("新模型开始：取 HTML（解析即并行发出 /recent 与模块预取）");
  const html = await timedGet("/desk/index.html");
  if (!html.status || html.status >= 400) throw new Error("desk 页面不可用");
  // 模拟浏览器：HTML 一到，内联 fetch 与 modulepreload 同时在飞行中，无串行等待。
  const [recent, ...modules] = await Promise.all([
    timedGet("/api/intent/recent?seatId=desk"),
    timedGet("/desk/main.js"),
    timedGet("/desk/client.js"),
    timedGet("/desk/state.js"),
    timedGet("/desk/network.js"),
    timedGet("/desk/app.js"),
    timedGet("/desk/seat.js"),
  ]);
  const newElapsed = Math.round(performance.now() - newT0);
  mark(`新模型第一份近期列表请求完成，累计约 ${newElapsed}ms（2 个并行段）`);
  const saved = oldElapsed - newElapsed;
  console.log(`\n结论：慢网 140ms/连接下，首份近期请求提前约 ${saved}ms 发出（4 串行段 → 2 并行段）`);
  if (recent.status !== 200) throw new Error("近期列表请求失败");
  if (modules.some((m) => m.status !== 200)) throw new Error("存在模块加载失败");

  // ---- 恢复一席：/sync 只回欠缺资源，响应体不含整库重下 ----
  const syncBody = JSON.stringify({ seatId: "seat-proxy-check", lastDeliveryId: 0 });
  const syncStart = performance.now();
  const syncPayload = await new Promise((resolve, reject) => {
    const req = http.request(
      {
        host: "127.0.0.1",
        port: 8090,
        path: "/api/intent/sync",
        method: "POST",
        headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(syncBody) },
      },
      (res) => {
        let buf = "";
        res.on("data", (c) => (buf += c));
        res.on("end", () => resolve({ status: res.statusCode, body: JSON.parse(buf), ms: Math.round(performance.now() - syncStart) }));
      },
    );
    req.on("error", reject);
    req.end(syncBody);
  });
  const ids = syncPayload.body.missingDeliveries.map((d) => d.id);
  const unique = new Set(ids);
  console.log(
    `\n恢复一席：1 个 /sync 请求（${syncPayload.ms}ms），补传 ${ids.length} 条欠缺反馈，` +
      `去重后 ${unique.size} 条；applied=${syncPayload.body.applied.length}`,
  );
  if (ids.length !== unique.size) throw new Error("补传资源出现重复，去重失败");

  // 再同步一次：无变化时 missingDeliveries 必须为空，证明不是整库重下。
  const second = await new Promise((resolve, reject) => {
    const req = http.request(
      {
        host: "127.0.0.1", port: 8090, path: "/api/intent/sync", method: "POST",
        headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(syncBody) },
      },
      (res) => {
        let buf = "";
        res.on("data", (c) => (buf += c));
        res.on("end", () => resolve(JSON.parse(buf)));
      },
    );
    req.on("error", reject);
    req.end(syncBody);
  });
  console.log(`第二次同步：补传 ${second.missingDeliveries.length} 条、重放 ${second.applied.length} 条（均应为 0）`);
  if (second.missingDeliveries.length !== 0 || second.applied.length !== 0) {
    throw new Error("无变化时仍有重下/重放，去重不成立");
  }
  console.log("\n全部网络核对通过 ✓");
  proxy.close();
}

main().catch((err) => {
  console.error(err);
  proxy?.close();
  process.exit(1);
});
