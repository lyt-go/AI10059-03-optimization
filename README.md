# 智能客服意图分类训练系统

对客服对话进行意图标注和分类模型训练，标注员标注用户意图和槽位信息，训练模型后上线实时意图分类服务，经运营复核后持续优化模型效果。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   ├── public/desk/          原生 ES 模块分类台（无框架、无打包）
│   │   ├── index.html        内联引导首读 + modulepreload，消除串行资源链
│   │   ├── client.js         统一 fetch、幂等键、Resource Timing 网络记录
│   │   ├── state.js          单数据源 + 微任务批处理，一次有效更新只渲染一次
│   │   ├── seat.js           席位身份与离线操作队列（localStorage）
│   │   ├── network.js        在线直发/离线入队/恢复后增量同步
│   │   └── app.js            渲染、冲突受理、版本重演
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/triage/           分类台子系统（原 triage_feature.py 拆分）
│   │   ├── classifier.py     TF-IDF 打分，可按语料快照重演
│   │   ├── db.py             SQLite 表结构、旧库迁移、受理号、送达凭据
│   │   ├── service.py        预测/复核/离线同步/冲突受理/版本重演
│   │   └── router.py         /api/intent/* HTTP 路由
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── scripts/                  可重复执行的核对脚本（标准库，无需第三方依赖）
│   ├── e2e_triage.py         分类台端到端核对
│   ├── network_waterfall.mjs 140ms 慢网瀑布与增量去重核对
│   ├── test_render_batch.mjs 单次渲染批处理核对
│   └── test_legacy_migration.py 旧版数据库自动迁移核对
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 对话源管理 | `conversation_source` | 对话来源 | 来源名称、接入渠道、数据格式 |
| 意图分类 | `intent_taxonomy` | 意图类别 | 类别编码、意图名称、父级类别 |
| 槽位定义 | `slot_define` | 槽位模板 | 槽位名称、槽位类型、取值约束 |
| 标注任务 | `annotation_task` | 标注批次 | 批次名称、对话数量、标注指南 |
| 标注审核 | `annotation_audit` | 审核复核记录 | 审核对象、审核人、合格率 |
| 训练语料 | `training_corpus` | 训练样本 | 样本ID、对话摘要、意图标签 |
| 模型注册 | `model_registry` | 模型版本 | 版本号、模型架构、训练数据量 |
| 训练管道 | `training_pipeline` | 训练任务 | 任务名称、模型类型、训练样本量 |
| 模型评估 | `model_evaluation` | 评估报告 | 评估模型、测试集、准确率 |
| 意图服务 | `intent_service` | 识别请求 | 请求编号、原始对话、识别结果 |
| 服务复核 | `service_review` | 复核复核记录 | 复核编号、关联请求、机识结果 |
| 反馈闭环 | `feedback_loop` | 反馈记录 | 请求编号、原始识别、用户反馈 |
| 意图看板 | `intent_dashboard` | 监控面板 | 看板名称、意图分类、识别量 |
| 规则配置 | `rule_config` | 业务规则 | 规则名称、适用意图、触发条件 |
| 告警通知 | `alert_notify` | 告警记录 | 告警级别、关联意图、告警内容 |
| 数据报告 | `data_report` | 分析报告 | 报告名称、覆盖周期、意图分布 |
| AB测试 | `model_ab_test` | 测试方案 | 方案名称、对照组模型、实验组模型 |
| 语料导出 | `corpus_export` | 导出任务 | 任务名称、导出范围、数据格式 |
| 系统设置 | `system_settings` | 系统参数 | 参数名称、参数值、参数说明 |
| 数据清理 | `data_cleanup` | 清理任务 | 任务名称、清理类型、数据范围 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 工作台使用

分类器在本机用带标签的反馈样本构建 TF-IDF 向量，按余弦相似度寻找邻近样本。样本不足或类别分数接近时转人工复核，复核记录会进入后续预测。无需模型密钥。

### 受理号与送达凭据

- 每条咨询都有可核对受理号 `SL-YYYYMMDD-序号`；正文引用既有受理号（`SL-…` 或 `WO-…`）时记为旧案续办（`refNo` 指回原案），同文新来咨询仍另发新号。
- 每次把反馈送到某席位都在 `deliveries` 留一条送达凭据；人工复核必须回传 `deliveryId`，服务端核对“该席位、该记录、该次送达”，伪造或别席凭据返回 409。复核响应里的 `basedOnDelivery` 可查明一笔确认到底用了哪次送达。
- 每条记录带 `stateSeq`，每次有效更新自增；席位最后送达的序号落后即视为欠缺。

### 三类请求的网络效率

首轮读取、预测后刷新、人工确认后刷新都汇入 `state.js` 的微任务批处理，同一次有效更新只渲染一次；`index.html` 内联引导在解析阶段就并行发出首份 `/recent` 并 `modulepreload` 全部模块，不再等待 `main.js → client.js` 串行发现。140ms/连接慢网下，首份近期列表请求由约 4 个串行段降为 2 个并行段（见 `scripts/network_waterfall.mjs`）。

### 离线双席与同文冲突

两台离线培训席各自只持有自己的呈现与客户签收凭据（`receipt`），断网期间操作落本地队列、带幂等 `clientToken`。恢复联网时 `/api/intent/sync` 只补 `stateSeq` 落后的欠缺反馈并重放本席队列，不整库重下；同文不同判登记为冲突，中心先收到哪一端都不自动定胜负。两种受理方式：

- **先入复核（mode=review）**：质检员可立即改判，`winner` 指向采纳的席位；原坐席继续对原客户负责。
- **退回补证（mode=remand）**：不直接改判，撤销线上复核并通知两席各自补证后重新提交。

### 语料版本与重演

每次有效复核产生一个语料版本（含快照），复核结果回写训练清单后下一通在线来电即沿用新判据。`POST /api/intent/replay?version=N` 可用当时从未输入的问法，按各席位交付时的样本分别重演分数；`version=0` 是出厂基线。工作台与详情对同一席位返回相同的 `presentation` 块（近邻/分数冻结在送达时），`reviewed` 等结论字段始终保持当前真相。

### 核对脚本

```bash
# 后端运行中（uvicorn 监听 8000）
python3 -I scripts/e2e_triage.py            # 37 项端到端断言（自隔离，可重复执行）
backend/.venv/bin/python -I scripts/test_legacy_migration.py  # 旧库自动迁移
# 前端 dev server 运行中（5173）
node scripts/network_waterfall.mjs          # 慢网瀑布 + 增量去重
node scripts/test_render_batch.mjs          # 单次渲染批处理
```

分类台界面的“网络记录”折叠面板用 Resource Timing 展示真实请求的开始时间、耗时与 `transferSize`（缓存命中为 0），可在生产浏览器里直接核对。
