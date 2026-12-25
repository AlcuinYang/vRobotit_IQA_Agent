# IQAgent

IQAgent 是一个承载实验室图像质量评价（IQA）能力的框架。它把实验室过往项目和已发表论文中的模型集中到一个平台上，通过对话调用这些模型，用于对外交流时展示，并最终面向工业场景的评测需求。

当前状态：基础框架已搭好。配置了 API key 时，各项属性由多模态 API 基础实现评估；没有 key 或离线时用 mock。清晰度已接入 P2R-ICANet HTTP 适配器，需配置服务并点名调用。另有演示用的 mock 卡片。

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

# 用真正的大模型做大脑：复制 .env.example 为 .env，填入 IQAGENT_LLM_API_KEY 等
cp .env.example .env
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

注意：配置了 API key 时，图片会发送到 `.env` 里配置的接口（大脑和基础实现默认共用一个中转接口）。不希望图片外传时用 `--offline`。

## 桌面客户端

不想装 Python 的同学用客户端：

- macOS：打开 `IQAgent-<版本>-mac-<架构>.dmg`，把 IQAgent 拖进“应用程序”，双击打开。
- Windows：解压 `IQAgent-<版本>-windows.zip`，双击里面的 `IQAgent.exe`。

- 第一次打开是离线演示模式；在左下角“设置”里填写 API key 后切换到大模型。
- 设置和数据（评估记录、报告、上传的图片）存在 `~/Library/Application Support/IQAgent`（Windows：`%APPDATA%\IQAgent`），设置页里可以直接打开这个文件夹。
- 安装包没有签名，第一次打开会被系统拦下。macOS 到“系统设置 → 隐私与安全性”点“仍要打开”；Windows 在提示框里点“更多信息 → 仍要运行”。

打包方法：macOS 运行 `scripts/build_mac.sh`，Windows 在 Windows 电脑上运行 `scripts\build_windows.bat`，说明见 [docs/FRAMEWORK.md](docs/FRAMEWORK.md) §6。

## 任务形式

| 任务 | 怎么用 | 说明 |
|---|---|---|
| 单图评价 | 给一张图 | 评整体质量和各项属性 |
| 局部区域评价 | 给图并说明区域（坐标或网页上框选） | 按原始分辨率裁剪后评估 |
| 双图对比 | 给两张图，如处理前后 | 给出每项两图的分数、差值和哪张更好 |
| 批量评估 | 给一个文件夹或多张图 | 先确认范围再执行；作业可中断后续跑，结果汇总成表格 |

每次评估都会保存，网页左侧“评估记录”页可以查看当时的评分卡和报告；命令行用 `iqagent runs` / `iqagent inspect <id>`。

## 接入能力

实验室成员先填写 [模型交接表](docs/MODEL-HANDOFF.yaml)，由集成组按 [融合试点](docs/MODEL-FUSION.md) 复现和合并环境。已有服务可先联调，步骤为 `iqagent new` → 填写接入文件 → `iqagent check`。详见 [docs/INTEGRATION-GUIDE.md](docs/INTEGRATION-GUIDE.md)。

## 目录

| 位置 | 内容 |
|---|---|
| `iqagent/` | 框架代码，说明见 [docs/FRAMEWORK.md](docs/FRAMEWORK.md) |
| `capabilities/` | 能力目录（实验室维护）：每项能力的定义、口语词表 |
| `implementations/` | 能力实现：`skill_*` 是多模态 API 基础实现，`mock_*` 是离线 mock（`mock_lab_*` 为演示用的特色模型卡片），`_template/` 是接入模板 |
| `examples/images/` | 示例图片 |
| `tests/` | 测试 |
| `data/` | 运行时数据：评估记录、批量作业、会话、缓存、导出的报告、上传的图片（不提交） |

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
| [docs/PRD.md](docs/PRD.md) | 产品需求文档 v2.7（当前版本） |
| [docs/FRAMEWORK.md](docs/FRAMEWORK.md) | 基础框架说明：结构、外壳、需求落实情况、目前的限制 |
| [docs/INTEGRATION-GUIDE.md](docs/INTEGRATION-GUIDE.md) | 能力接入指南（给模型作者） |
| [docs/DEMAND-RESEARCH.md](docs/DEMAND-RESEARCH.md) | 画质评估的需求侧调研 |
| [docs/COMPETITIVE-RESEARCH.md](docs/COMPETITIVE-RESEARCH.md) | 商业竞品调研 |
| [docs/BRIEFING-MARKET-2026-09.md](docs/BRIEFING-MARKET-2026-09.md) | 竞品调研的汇报材料 |
| [docs/RELATED-WORK.md](docs/RELATED-WORK.md) | 相关工作精读：AgenticIQA 与 IQA-T1 |
| [docs/archive/PRD-v1.md](docs/archive/PRD-v1.md) | PRD v1，仅存档 |

## 校园网访客试用

**来访同学**在校园网内使用浏览器打开管理员提供的完整邀请链接，上传自己设备上的图片，输入“评估这张图的画质”。同一条回复下的重新生成按钮可以对原图再评一次。访客无需安装软件或填写密钥。图片、会话和评估记录按浏览器 Cookie 分开；换浏览器、清除 Cookie 或使用新的无痕窗口会获得新的工作区。在线模式会将图片预览发送到管理员配置的模型接口，调用计入管理员账户。请通过可信渠道分享邀请链接。

**自行运行**时，在含本节的完整项目目录安装 Python 3.9+，执行以下命令（macOS / Linux）：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -m iqagent web
```

Windows 可使用 `.venv\Scripts\python.exe` 代替 `.venv/bin/python`。在本机浏览器打开终端显示的地址，进入设置填写自己的 DeepSeek API key、接口 `https://api.deepseek.com` 和模型 `deepseek-flash`。无密钥可使用 `web --offline` 体验演示评分。

**向同学开放**时，在主机上把下面的 IP 替换为其校园网网卡地址，选择空闲端口：

```bash
.venv/bin/python -m iqagent web --guest --host 10.112.242.164 --port 54126
```

把终端打印的完整邀请链接发给同学。主机要保持运行，校园网络须能访问该 TCP 端口。此监听器对所有来访者都使用访客权限；管理设置可另启默认的回环监听器。服务默认每次启动生成新邀请，也可由管理员设置环境变量 `IQAGENT_GUEST_INVITE` 保持邀请链接有效。访客身份保存在各自的浏览器；已有访客可在 Cookie 有效期内继续访问。该 HTTP 入口适用于受信校园网络。
