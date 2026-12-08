// 验证微任务批处理：同一轮事件循环里的连续多次写只触发一次渲染。
// 运行：node scripts/test_render_batch.mjs
import assert from "node:assert";

// 最小浏览器环境桩
globalThis.document = { getElementById: () => null };
if (!globalThis.performance.getEntriesByType) {
  globalThis.performance.getEntriesByType = () => [];
}
if (typeof globalThis.navigator === "undefined") {
  globalThis.navigator = { onLine: true };
} else if (globalThis.navigator.onLine === undefined) {
  Object.defineProperty(globalThis.navigator, "onLine", { value: true, configurable: true });
}

const { store } = await import("/workspace/frontend/public/desk/state.js");

let renders = 0;
store.subscribe(() => {
  renders += 1;
});
const baseline = renders;

// 模拟“预测后刷新”：一次 predict 返回 + recent 列表合并，全部同步连续发生。
store.mergeItems([
  { id: 1, acceptNo: "SL-20261208-0001", stateSeq: 1, reviewed: null, presentation: { deliveryId: 7, score: 0.5, example: "x" } },
]);
store.mergeItems([
  { id: 1, acceptNo: "SL-20261208-0001", stateSeq: 1, reviewed: null, presentation: { deliveryId: 7, score: 0.5, example: "x" } },
  { id: 2, acceptNo: "SL-20261208-0002", stateSeq: 1, reviewed: null, presentation: { deliveryId: 8 } },
]);
store.setLabels(["查询订单", "账户问题"]);

await new Promise((r) => setTimeout(r, 0));
assert.equal(renders, baseline + 1, `同轮多次写只应渲染 1 次，实际 ${renders - baseline} 次`);
console.log("✓ 连续 3 次写合并为 1 次渲染");

// 下一轮的真实变更仍会再渲染。
store.mergeItems([{ id: 1, stateSeq: 2, reviewed: "账户问题", presentation: { deliveryId: 9 } }]);
await new Promise((r) => setTimeout(r, 0));
assert.equal(renders, baseline + 2, "新的有效更新应再渲染一次");
console.log("✓ 下一轮有效更新正常再渲染");

// 无变化的重复合并不渲染。
const before = renders;
store.mergeItems([{ id: 1, stateSeq: 2, reviewed: "账户问题", presentation: { deliveryId: 9 } }]);
await new Promise((r) => setTimeout(r, 0));
assert.equal(renders, before, "无变化不应触发渲染");
console.log("✓ 无变化的重复合并不渲染");

// 切席位（stateSeq 相同但 deliveryId 不同）要刷新呈现。
store.mergeItems([{ id: 1, stateSeq: 2, reviewed: "账户问题", presentation: { deliveryId: 99 } }]);
await new Promise((r) => setTimeout(r, 0));
assert.equal(renders, before + 1, "切换席位凭据应刷新呈现");
const row = store.get().items.find((i) => i.id === 1);
assert.equal(row.presentation.deliveryId, 99);
console.log("✓ 切换席位后呈现块更新为新席位凭据");

console.log("\nRENDER_BATCH_OK");
