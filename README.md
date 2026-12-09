# IQAgent

IQAgent 是一个承载实验室图像质量评价（IQA）能力的框架。它把实验室过往项目和已发表论文中的模型集中到一个平台上，通过对话调用这些模型，用于对外交流时展示，并最终面向工业场景的评测需求。

当前状态：基础框架已搭好，各项属性能力暂时是 mock，等待实验室成员接入真实模型。

## 定位

- **框架为主**：agent 本身不追求强大的能力，够用即可。价值在于把实验室的能力接进来、把结果呈现清楚。
- **编排能力，而不是编排模型**：一项能力 = 评价对象 × 任务形式（如“曝光 × 单图评价”），模型只是能力的一种实现。
- **实验室能力 + 闭源 API**：闭源大模型作为大脑，负责理解请求、调用能力、撰写报告；各项属性由实验室模型评估。
- **套壳**：对话界面由外壳提供（dsh、内置命令行、内置网页），能力通过统一的工具接口（MCP）提供。

## 快速开始

```bash
# 安装（Python 3.9+）
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 不经过大脑，直接评估示例图片
.venv/bin/iqagent assess examples/images

# 在终端里对话（--offline 不需要 API key，用离线演示大脑）
.venv/bin/iqagent chat --offline

# 用真正的大模型做大脑
export DEEPSEEK_API_KEY=你的key
.venv/bin/iqagent chat
.venv/bin/iqagent web          # 本地网页版，打开 http://127.0.0.1:8765

# 实验室模型（特色模型卡片）默认挂载；取消挂载后该项改由基础实现来评。网页左侧“特色模型”页也可以操作
.venv/bin/iqagent unmount lab-exposure-demo

# 挂到 dsh / Claude Code / Codex 上
.venv/bin/iqagent mcp-config   # 打印配置

# 运行测试
.venv/bin/pytest
```

图片很大或很多时不用上传：在对话里直接写本地路径（或把文件拖进终端），工具会直接读原图。

## 接入能力

实验室成员把自己的模型接进来，只需要三步：`iqagent new` → 填写接入文件 → `iqagent check`。详见 [docs/INTEGRATION-GUIDE.md](docs/INTEGRATION-GUIDE.md)。

## 目录

| 位置 | 内容 |
|---|---|
| `iqagent/` | 框架代码，说明见 [docs/FRAMEWORK.md](docs/FRAMEWORK.md) |
| `capabilities/` | 能力目录（实验室维护）：每项能力的定义、口语词表 |
| `implementations/` | 能力实现（模型作者提供）：目前是 5 个 mock 和接入模板 `_template/` |
| `examples/images/` | 示例图片 |
| `tests/` | 测试 |
| `data/` | 运行时数据：评估记录、导出的报告、上传的图片（不提交） |

## 本阶段覆盖的能力

| 能力 | 输出 |
|---|---|
| 整体质量 | 分数 + 文字解释 |
| 曝光 | 分数 + 偏向（偏暗 / 偏亮） |
| 对比度 | 分数 |
| 白平衡 | 分数 + 偏向（偏暖 / 偏冷） |
| 色彩 | 分数 |

## 文档

| 文件 | 内容 |
|---|---|
| [docs/PRD.md](docs/PRD.md) | 产品需求文档 v2.5（当前版本） |
| [docs/FRAMEWORK.md](docs/FRAMEWORK.md) | 基础框架说明：结构、外壳、需求落实情况、目前的限制 |
| [docs/INTEGRATION-GUIDE.md](docs/INTEGRATION-GUIDE.md) | 能力接入指南（给模型作者） |
| [docs/DEMAND-RESEARCH.md](docs/DEMAND-RESEARCH.md) | 画质评估的需求侧调研 |
| [docs/COMPETITIVE-RESEARCH.md](docs/COMPETITIVE-RESEARCH.md) | 商业竞品调研 |
| [docs/BRIEFING-MARKET-2026-09.md](docs/BRIEFING-MARKET-2026-09.md) | 竞品调研的汇报材料 |
| [docs/RELATED-WORK.md](docs/RELATED-WORK.md) | 相关工作精读：AgenticIQA 与 IQA-T1 |
| [docs/archive/PRD-v1.md](docs/archive/PRD-v1.md) | PRD v1，仅存档 |
