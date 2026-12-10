# 能力接入指南

本文写给要把自己的模型接入 IQAgent 的同学。你**不需要**了解 agent 怎么对话、报告怎么写、前端怎么做，只需要告诉框架两件事：**你的模型评的是哪一项能力**，以及**怎么调用它、输出怎么读**。

> **想用 AI 助手快速完成接入？** 直接打开 [AI-INTEGRATION-PROMPT.md](AI-INTEGRATION-PROMPT.md)，把里面的 Prompt 复制给 Claude Code / Cursor / Codex / Antigravity，按提示提供你的模型信息即可自动完成建分支、写配置、自查和生成 PR 说明。

---

## 一、推荐接入路径（远程服务器 HTTP API，三步完成）

**强烈推荐将 PyTorch / 深度学习模型部署在实验室 GPU 服务器上，以 HTTP 接口方式接入 IQAgent。** 这样可以彻底避免不同论文模型之间的 Python / CUDA 依赖冲突与单卡 GPU 显存争抢，接入者甚至不需要在 IQAgent 仓库里写任何 Python 推理代码。

```bash
# 1. 从模板新建一个实现，指明它对应哪项能力
.venv/bin/iqagent new zhang-exposure --capability exposure.single

# 2. 修改 implementations/zhang_exposure/manifest.yaml（配置 HTTP URL 与输出字段映射）
#    服务端参考模板见 examples/http_model_server_example.py

# 3. 自查（验证连通性、字段映射、分数换算与一致性）
.venv/bin/iqagent check zhang-exposure
```

自查通过后，你的模型就已经接入。如果 `kind` 是 `lab_model`（实验室模型），网页“特色模型”页会自动出现你的模型卡片并默认优先于基础实现。

---

## 二、两个概念：能力和实现

| | 能力 | 实现 |
|---|---|---|
| 是什么 | “评什么”：评价对象 × 任务形式（如 `exposure.single`、`exposure.pair`） | “谁来评”：一个具体的实验室模型、算法或闭源 API + skill |
| 放在哪 | `capabilities/*.yaml` | `implementations/<你的文件夹>/` |
| 谁维护 | 实验室统一维护 | 模型作者（你） |

查看现有能力与已接入的实现：

```bash
.venv/bin/iqagent list
```

目前基础能力及输出要求：

| 能力 id | 名称 | 必须提供 | 偏向的取值 |
|---|---|---|---|
| `overall.single` | 整体质量 | 分数、文字解释 | — |
| `exposure.single` | 曝光 | 分数、偏向 | `dark` 偏暗 / `normal` 曝光正常 / `bright` 偏亮 |
| `contrast.single` | 对比度 | 分数 | — |
| `white_balance.single` | 白平衡 | 分数、偏向 | `warm` 偏暖 / `neutral` 无明显偏色 / `cool` 偏冷 |
| `color.single` | 色彩 | 分数 | — |

---

## 三、接入文件 `manifest.yaml`（推荐 HTTP 配置）

```yaml
id: zhang-exposure              # 实现的唯一名字（小写字母、数字、-）
capability: exposure.single     # 对应哪项能力
kind: lab_model                 # lab_model 实验室模型 / algorithm 传统算法 / api_skill 闭源 API + skill
name: 曝光评估模型               # 显示在网页“特色模型”卡片上的名称
description: 一句话说明模型原理与优势   # 显示在特色模型卡片上的简介
version: 1.0.0                  # 模型版本（更新时递增）
author: 张三
source: 某某论文（CVPR 2026）    # 出处（显示在特色模型卡片上，不写入对外报告）

call:
  type: http
  url: ${ZHANG_EXPOSURE_URL:-http://10.0.0.8:9000/predict}
  file_field: image             # 单图上传字段名（原图直接上传，不缩放不压缩）
  file_field_b: image_b         # 仅原生双图对比（*.pair）需要：第二张图字段名
  headers:                      # 支持 ${ENV_VAR} 环境变量插值，避免密钥进 git
    Authorization: "Bearer ${ZHANG_EXPOSURE_TOKEN:-}"
  timeout: 60

output:
  score: score                  # 嵌套字段支持点号写法，如 data.quality
  score_range: [0, 1]           # 原始分数的 [下限, 上限]，线性换算到 0–100
  higher_is_better: true        # 越高越好填 true，越低越好填 false
  notable_diff: 5               # 双图对比时换算后分差阈值（可选，默认 5）
  direction: direction          # 能力要求偏向时必填
  # direction_map:              # 若模型返回非标准偏向词，在此映射
  #   暗: dark

applicability:
  min_side: 224                 # 图片（或局部裁剪区域）短边最小像素
  supports_region: true         # 是否支持局部裁剪图打分（依赖全图构图请填 false）
```

---

## 四、调用方式说明

### 方式一：HTTP 远程服务（推荐首选）
- 参考 [examples/http_model_server_example.py](file:///Volumes/ResearchData/vRobotit_IQA_Agent/IQAgent/examples/http_model_server_example.py) 在 GPU 服务器上启动你的模型服务。
- 框架以 `multipart/form-data` POST 上传原图文件（绝不做缩放或二次压缩），期望接口返回 JSON。
- `url` 与 `headers` 均支持 `${ENV_VAR}` 或 `${ENV_VAR:-default}` 语法读取环境变量，安全共享 `manifest.yaml`。

### 方式二：Python 本地函数（仅适合轻量、无依赖冲突的算法）
在 `impl.py` 中实现 `evaluate`：
- 单图 / 裁剪局部：`def evaluate(image_path: str) -> dict:`
- 原生双图对比（`*.pair`）：`def evaluate(image_a: str, image_b: str) -> dict:`
- 原生局部评估（`*.region`）：`def evaluate(image_path: str, region: dict) -> dict:`

---

## 五、多任务支持（局部评价与双图对比）

- **自动组合**：只要你接入了某评价对象的 `*.single` 实现，框架就**自动具备**该属性的局部区域评价（原图无损裁剪 + 单图）与双图对比（单图 × 2 + `notable_diff` 差异判定）能力。
  - 如果你的模型依赖全图构图、不适合在裁剪块上打分，务必在 `applicability` 中设置 `supports_region: false`。
- **原生双图实现**：如果实验室有专门的成对比较（Pairwise）模型，在能力目录新增 `<object>.pair` 后，可在 `output` 段配置 `winner`（`"a"` / `"b"` / `"tie"`）、`score_a`、`score_b` 与 `explanation`，框架会优先调用原生对比实现。

---

## 六、自查、评估记录与提交

```bash
# 自查接入配置、连通性与一致性（F9）
.venv/bin/iqagent check zhang-exposure
.venv/bin/iqagent check zhang-exposure --image examples/images/dark.jpg

# 直接调试单图 / 局部 / 双图对比
.venv/bin/iqagent assess examples/images/dark.jpg --cap exposure.single
.venv/bin/iqagent assess examples/images/dark.jpg --region 0.2,0.2,0.6,0.6
.venv/bin/iqagent assess examples/images/dark.jpg --compare examples/images/normal.jpg

# 查看 F16 完整原始输出与版本记录
.venv/bin/iqagent runs
.venv/bin/iqagent inspect <评估编号>
```

确认通过后，只提交你的 `implementations/<你的文件夹>/` 即可（不要提交 `data/`、`.env` 或大体积模型权重）。
