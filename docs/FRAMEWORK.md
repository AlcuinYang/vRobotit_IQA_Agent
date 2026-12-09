# 基础框架说明

本文写给维护基础框架的同学，说明框架由哪几部分组成、各部分对应 PRD 的哪些需求、外壳怎么接，以及目前的限制。

模型作者接入能力请看 [INTEGRATION-GUIDE.md](INTEGRATION-GUIDE.md)。

---

## 1. 整体结构

```
   外壳（负责对话和界面）                       IQAgent（本仓库）
 ┌──────────────────────────┐
 │ dsh Web UI / 命令行        │── MCP ──┐
 │ Claude Code / Codex       │── MCP ──┤
 └──────────────────────────┘         │     ┌────────────┐   ┌──────────────┐   ┌───────────────────┐
 ┌──────────────────────────┐         ├────▶│  tools.py   │──▶│   hub.py     │──▶│ implementations/   │
 │ 内置命令行 iqagent chat    │── 直接调用 ┤     │ 5 个工具     │   │ 能力中心       │   │ 能力实现（模型作者） │
 │ 内置网页   iqagent web     │─────────┘     └────────────┘   └──────────────┘   └───────────────────┘
 └──────────────────────────┘                                        │
            ▲                                                         ▼
            │ 系统提示词                                       capabilities/
     instructions.py（对话规则 + 报告规则，从能力目录生成）        能力目录（实验室维护）
```

- **外壳**负责对话、界面、调用大模型（大脑）。按 PRD v2.5 的“套壳”思路，外壳可以换。
- **tools.py** 是外壳和能力中心之间唯一的接口。不管用哪个外壳，大脑能调用的工具完全相同。
- **hub.py** 负责评估本身：选实现、检查适用条件、调用、换算分数、缓存、记录。
- **instructions.py** 是给大脑的工作说明（PRD §5.1 对话规则 + §5.2 报告规则）。其中“能评什么”和口语词表从能力目录实时生成，新增能力不用改它。

---

## 2. 文件一览

| 文件 | 职责 | 对应需求 |
|---|---|---|
| `iqagent/config.py` | 目录位置、大脑的连接信息，都可用环境变量覆盖 | — |
| `iqagent/catalog.py` | 读取能力目录和口语词表 | §3.5、F23、F24 |
| `iqagent/implementations.py` | 读取接入文件，按 python / http 调用实现，读输出、换算分数、检查适用条件、选择实现 | F4、F12、F15、F18 |
| `iqagent/hub.py` | 单图评估、批量评估、缓存、记录 | F1–F3、F7、F9、F10、F16、F17 |
| `iqagent/report.py` | 导出报告：PDF、Word、HTML、Markdown | F11 |
| `iqagent/tools.py` | 5 个工具：list_capabilities、assess_image、assess_batch、get_assessment、export_report | — |
| `iqagent/instructions.py` | 对话规则和报告规则 | F1–F3、F5–F8、F19–F24 |
| `iqagent/mcp_server.py` | MCP 服务（stdio），供 dsh / Claude Code / Codex 挂载 | — |
| `iqagent/agent.py` | 内置外壳的对话循环：大脑 → 工具 → 大脑 | — |
| `iqagent/brains.py` | 大脑：LLMBrain（OpenAI 兼容接口，默认 DeepSeek）和 OfflineBrain（离线演示用的关键词规则） | — |
| `iqagent/cli.py` | 命令行入口 | — |
| `iqagent/web/` | 本地网页版（标准库 HTTP 服务 + 单个 HTML 页面） | — |
| `capabilities/` | 能力目录：5 项能力的定义 + 口语词表 | §3 |
| `implementations/` | 能力实现：5 个 mock + 接入模板 `_template/` | — |
| `tests/` | 测试，覆盖主要路径（不是全覆盖） | — |

---

## 3. 三种外壳

| 外壳 | 启动方式 | 适合 | 状态 |
|---|---|---|---|
| 内置命令行 | `iqagent chat` | 本地使用；大图、多图直接写路径或拖进终端，不用上传 | 已测试 |
| 内置网页 | `iqagent web`，打开 http://127.0.0.1:8765 | 本地使用的对话页面；可以上传，也可以直接写本地路径；左侧“特色模型”页展示实验室模型的特色模型卡片并可取消挂载；评估结果下方有四种格式的导出按钮 | 接口已测试；页面未在浏览器里实际打开过 |
| dsh | 见下文 | 正式的对话界面（Web UI、会话管理、过程回看） | 配置已生成；**未在本机实测** |

加 `--offline` 时内置外壳使用离线演示大脑，不需要 API key，但只能处理几种固定说法。去掉 `--offline` 并设置 `DEEPSEEK_API_KEY` 就会使用真正的大模型。换用其他 OpenAI 兼容接口时，设置 `IQAGENT_LLM_BASE_URL` 和 `IQAGENT_LLM_MODEL`。

### 接到 dsh 上

dsh 需要 Node.js ≥ 24.9。本机没有 Node，而这次搭建时下载可执行文件的操作被权限拦截，所以 dsh 这一路只完成了配置，没有实际运行过。步骤：

1. 安装 Node.js 24 和 dsh：`npm install -g @deepseek-ai/dsh`
2. 运行 `.venv/bin/iqagent mcp-config`，它会按本机路径打印配置。把 dsh 那一段保存为 `iqagent.cordis.yml`
3. 启动：`dsh web --patch /路径/iqagent.cordis.yml`，在“设置 → 模型”里填 DeepSeek API key
4. 在 dsh 的“选择工作区”里选图片所在的目录。对话时写相对路径或绝对路径，评估工具直接读本地原图

dsh 会把 MCP 服务的 instructions（即对话规则和报告规则）加进系统提示词，工具以 `mcp__iqagent__assess_image` 等名字出现。

**待验证**：在 dsh Web UI 里直接上传的图片，工具能否拿到文件路径。如果拿不到，就需要把图片放在工作区目录里，或者再加一个接收图片内容的工具。

`mcp-config` 也会打印 Claude Code 和 Codex 的配置，可以用它们临时充当外壳做对照测试。

---

## 4. 数据存放

所有运行时数据都在 `data/` 下（已加入 .gitignore，可用 `IQAGENT_DATA_DIR` 改位置）：

| 目录 | 内容 |
|---|---|
| `data/runs/` | 每次评估一个 JSON：图片哈希、各项的原始输出、换算后分数、定义 / 规程 / 实现的版本、耗时（F16、F17） |
| `data/reports/` | 导出的报告、批量评估的 CSV |
| `data/uploads/` | 网页上传的图片（原样保存） |
| `data/mounts.json` | 用户取消挂载的实验室模型。所有外壳共用，每次评估时重新读取 |

---

## 5. 需求落实情况

| 需求 | 做法 |
|---|---|
| F1 / F2 笼统评全部，点名只评一项 | assess_image 不填 capabilities 时评 `include_in_general: true` 的全部能力；填了只评填的 |
| 特色模型卡片与挂载 | `kind: lab_model` 的实现显示为特色模型卡片，默认挂载；取消挂载的实现在选择时跳过，该项改由基础实现来评；一项只剩被取消挂载的模型时标为 not_mounted。`iqagent assess` 是调试命令，不看挂载状态 |
| F3 没有的能力如实说明 | 目录里找不到的放进 `not_supported`；对话规则要求如实说明 |
| F4 统一分制 | 按实现登记的 `score_range` 线性换算到 0–100；给大脑的结果里没有原始分数 |
| F5–F8 报告 | 由大脑按报告规则撰写；规则写在 instructions.py |
| F7 偏向 | 能力定义里列出偏向取值，实现输出后换成中文 |
| F9 一致性 | 按（图片哈希、能力、规程版本、实现、实现版本）缓存；check 命令检查实现本身是否稳定 |
| F10 单项失败 | 每项单独 try，失败的标为 failed 并给出原因，其余照常 |
| F11 导出 | export_report 工具和网页的导出按钮；PDF（reportlab，嵌入系统黑体）、Word（python-docx）、HTML（内嵌缩略图）、Markdown，由用户选，对话中没说格式时先问 |
| F12 实现替换与并存 | 真实实现优先于 mock；同类真实实现并存时 `iqagent list` 提示替换 |
| F15 作者自行接入 | 接入文件 + `iqagent new` + `iqagent check`；http 方式不用写代码 |
| F16 / F17 过程与版本记录 | data/runs/ 下的 JSON |
| F18 适用条件 | 接入文件里的 `applicability`，不满足时标为 not_applicable 并说明原因 |
| F19 代价高先确认 | 对话规则 + assess_batch 的工具说明要求先确认范围 |
| F20–F24 对话规则 | instructions.py；“能评什么”和口语词表从能力目录生成 |

---

## 6. 目前的简化和限制

- **能力全部是 mock**：`implementations/mock_*` 用亮度、标准差等简单统计量模拟，结果不代表真实模型。评估结果会带一条说明，报告中也会写明。
- **dsh 未实测**：原因见第 3 节。
- **分制按默认处理**：PRD §10 的待确认问题 1（分制）还没定，现在用的是 0–100 分。改分制只涉及 `implementations.normalize_score` 和报告规则里的分数档位。
- **Word 报告未在 Word 里打开过**：本机没有 Office，只用 macOS 预览看过（预览里表格列宽显示偏窄，文件里已设置固定列宽）。
- **PDF 的中文字体**：优先嵌入 macOS 的黑体或 Windows 的微软雅黑；都没有时用 reportlab 自带的宋体（不嵌入，个别阅读器可能缺字体）。
- **路由很简单**：一项能力有多个实现时，按“真实优先于 mock，再按类型优先级”选第一个。PRD 把路由列为以后再设计。
- **只有单图评价 + 一个基础的批量评估**：双图、局部评估还没有对应的能力定义和实现。批量评估在当前进程里逐张执行，没有断点续跑。
- **内置网页的会话只存在内存里**：服务重启后，旧会话的对话历史会丢失（页面上的记录还在）。回复不是流式输出，大脑思考期间只显示“正在处理”。
- **离线演示大脑只是关键词规则**：用于没有 API key 时演示流程和自动化测试，不是产品的一部分。
- **MCP 服务是手写的**：官方 Python SDK 需要 Python ≥ 3.10，本机只有 3.9。手写部分只实现了工具相关的最小子集（initialize、tools/list、tools/call、ping）。以后换到 3.10+ 时，可以改用官方 SDK。
