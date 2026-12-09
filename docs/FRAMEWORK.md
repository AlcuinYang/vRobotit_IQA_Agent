# 基础框架说明

本文写给维护基础框架的同学，说明框架架构、多任务编排设计、三种界面/外壳定位、持久化机制以及当前已知限制。

模型作者接入能力请看 [INTEGRATION-GUIDE.md](INTEGRATION-GUIDE.md)。

---

## 1. 整体结构与外壳定位

```
   对外展示与调用外壳                             IQAgent 核心框架
 ┌──────────────────────────────┐
 │ 内置网页版（一等公民，Vue 3）  │── 直接调用 + SSE ──┐
 │   iqagent web                │                    │     ┌──────────┐   ┌──────────┐   ┌────────────────────┐
 │ 内置命令行 iqagent chat       │── 直接调用 + 流式 ──┼────▶│ tools.py │──▶│  hub.py  │──▶│  implementations/  │
 │ dsh / Claude Code / Codex    │── MCP (stdio) ─────┘     │ 6 个工具  │   │ 能力中心  │   │  能力实现（HTTP/Py） │
 └──────────────────────────────┘                          └──────────┘   └──────────┘   └────────────────────┘
               ▲                                                                │                   │
               │ 系统提示词                                                     ▼                   ▼
        instructions.py                                                  capabilities/       data/cache.sqlite3
   （对话规则 + 报告规则，由能力目录动态生成）                             能力目录与词表        持久化缓存 / runs / sessions
```

- **内置网页版（一等公民）**：面向对外交流展示与交互的主界面。采用本地内置 Vue 3 ESM 组件化架构（无需安装 Node.js、离线可用），提供 SSE 实时流式对话、IQA 评分卡片、RGB/亮度直方图检视器、100% 原始像素查看、交互式框选局部评估、双图 A/B 滑块对比、特色模型挂载页和 F16 过程回看抽屉。
- **内置命令行 & MCP 服务**：并行保留，面向终端用户与外部 Agent 客户端（dsh / Claude Code / Codex），共享完全一致的 `tools.py` 工具集与 `instructions.py` 规则。

---

## 2. 文件一览

| 文件 / 目录 | 职责 | 对应需求 |
|---|---|---|
| `iqagent/config.py` | 全局目录、并发线程数、LLM/VLM 连接配置，支持 `.env` 与环境变量覆盖 | — |
| `iqagent/cache.py` | 基于 SQLite (WAL) 的线程安全持久化缓存，服务于能力结果与 VLM 推理缓存 | F9 |
| `iqagent/catalog.py` | 读取能力目录（支持 `single` / `pair` / `region`）和口语词表 | §3.5、F23、F24 |
| `iqagent/implementations.py` | 读取 `manifest.yaml`，支持多任务 `TaskInput` / `RegionBox`、HTTP（推荐，支持 `${ENV}` 插值）与 Python 调用、分数换算、适用条件校验及路由选择 | F4、F12、F15、F18 |
| `iqagent/hub.py` | 能力中心：并发单图/局部/双图对比评估、能力组合降级、持久化缓存、批量并发与断点续跑、F16 过程与大脑合成记录 | F1–F3、F7、F9、F10、F16、F17 |
| `iqagent/vlm_skill.py` | 多模态基础视觉底座（原图客观像素统计 + 限幅预览图合并推理 + Singleflight 并发防重 + 持久化缓存 + 直方图提取） | §3.3 |
| `iqagent/report.py` | 导出四格式报告（PDF、Word、HTML、Markdown），兼容单图、局部（绘制 ROI 选区框）和双图对比（并排预览与对比表） | F11 |
| `iqagent/tools.py` | 6 个统一工具：`list_capabilities`、`assess_image`（支持 `region`）、`compare_images`、`assess_batch`（支持 `batch_id` 续跑）、`get_assessment`、`export_report` | — |
| `iqagent/instructions.py` | 对话规则与报告规则（由能力目录动态生成） | F1–F3、F5–F8、F19–F24 |
| `iqagent/brains.py` | `LLMBrain`（OpenAI 兼容接口，支持 `stream=True` 流式输出）与 `OfflineBrain`（离线规则引擎） | — |
| `iqagent/agent.py` | 内置外壳对话循环，支持流式事件推送，并在生成报告后自动回写 F16 合成记录 | F16 |
| `iqagent/mcp_server.py` | MCP stdio 服务 | — |
| `iqagent/cli.py` | 命令行入口（含 `runs` / `inspect` 过程回看命令及 `assess --compare / --region`） | F16 |
| `iqagent/web/server.py` | Web 服务端：静态资源托管、SSE 流式对话、LRU+磁盘持久化会话、异步批量作业、图片路径安全白名单、直方图统计 API | — |
| `iqagent/web/static/` | 模块化 Vue 3 前端（`styles/`、`js/`、`components/`、`vendor/vue.esm-browser.prod.js`） | — |

---

## 3. 多任务架构与能力组合（单图 / 局部 / 双图）

框架通过 `TaskInput` 与 `Assessment.task` 统一承载多种任务形式，避免单图写死：

- **单图评价（`single`）**：多项能力通过线程池并发执行；若全部走 `vlm_skill`，Singleflight 锁保证同一张图严格只发 1 次多模态请求。
- **局部区域评价（`region`）**：
  - 优先调用原生 `<object>.region` 实现；
  - 无原生实现时，自动按 100% 原图分辨率无损裁剪为临时 PNG，校验 `applicability.supports_region` 与裁剪后 `min_side`，再复用 `<object>.single` 实现组合评估（标记 `composed: true`）。
- **双图对比（`pair`）**：
  - 优先调用原生 `<object>.pair` 实现；
  - 无原生实现时，自动按 `single × 2 + notable_diff 差异阈值` 组合判定优胜方（`a` / `b` / `tie`）、分差（`delta = score_b - score_a`）与偏向变化。

---

## 4. 数据存放与持久化

所有运行时数据位于 `data/`（已加入 `.gitignore`，可通过 `IQAGENT_DATA_DIR` 修改）：

| 位置 | 内容 |
|---|---|
| `data/runs/` | 每次评估一个 JSON：图片哈希、各项原始输出、换算后分数、定义/规程/实现三方版本、耗时，以及**大脑合成报告与非阻塞一致性核查记录**（F16、F17） |
| `data/cache.sqlite3` | SQLite 持久化缓存（能力级结果 + VLM 合并推理结果），跨进程重启保持 F9 一致性 |
| `data/sessions/` | 网页对话历史持久化文件，配合内存 LRU（上限 64），服务重启后追问不丢失上下文 |
| `data/batches/` | 批量评估任务状态与已完成图片映射，支持中断后按 `batch_id` 断点续跑 |
| `data/reports/` | 导出的四格式报告与批量评估 CSV |
| `data/uploads/` | 网页上传的原图 |
| `data/mounts.json` | 实验室特色模型挂载状态（`unmounted` / `forced`），Web、CLI、MCP 共用 |

---

## 5. 已知问题与演进记录

- **报告防幻觉（F8）当前采用 Prompt 软约束 + F16 非阻塞核查**：
  - 现状：目前主要通过 `instructions.py` 中的规则提示词约束大脑不改写分数、不夸大程度、不擅自给参数级调优建议，不引入可能误伤自然语言表达的硬拦截。
  - 辅助排查：每次对话生成的报告都会写入 `data/runs/<id>.json` 的 `syntheses` 字段，并自动做轻量一致性核查（分数对齐检查、不支持项声明检查、违规调参建议提示），可在网页“过程回看”抽屉或 `iqagent inspect <id>` 中查看。
  - 后续候选方案：结构化引用绑定（每句结论绑定工具字段 ID）、或引入独立的后置事实验证器。
- **统一分制（F4）当前采用线性换算**：按 `score_range` 线性映射到 0–100，现阶段以搭好框架为主；后续接入非线性分布模型（如无界指标或聚集型 MOS）时，可扩展分段标定曲线。
- **批量回归（PRD 场景 C）**：当前已具备并发、进度跟踪与断点续跑；版本间基线对比（V2 vs V1 成对 Diff、按场景分组统计）留待后续阶段。
- **dsh 外壳**：配置与 MCP 协议已就绪，尚未在安装 Node 24 的环境中做端到端实测。
