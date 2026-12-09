# 能力接入指南

本文写给要把自己的模型接入 IQAgent 的同学。读完大约 10 分钟，接入一个模型通常不超过半小时。

你**不需要**了解 agent 怎么对话、报告怎么写、界面怎么做。你只需要告诉框架两件事：**你的模型评的是哪一项**，以及**怎么调用你的模型、它的输出怎么读**。

---

## 一、最快的路径（三步）

```bash
# 0. 准备环境（只需一次）
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# 1. 从模板新建一个实现，指明它对应哪项能力
.venv/bin/iqagent new zhang-exposure --capability exposure.single

# 2. 按注释修改 implementations/zhang_exposure/manifest.yaml 和 impl.py

# 3. 自查
.venv/bin/iqagent check zhang-exposure
```

自查全部通过后，你的模型就已经接入了。打开对话（`iqagent chat` 或 `iqagent web`）问到这一项时，用的就是你的模型。如果 `kind` 是 `lab_model`（实验室模型），网页左侧“特色模型”页还会多出一张你的模型的特色模型卡片。

---

## 二、两个概念：能力和实现

| | 能力 | 实现 |
|---|---|---|
| 是什么 | “评什么”：评价对象 × 任务形式，例如“曝光 × 单图评价” | “谁来评”：一个具体的模型、算法或闭源 API + skill |
| 放在哪 | `capabilities/*.yaml` | `implementations/<你的文件夹>/` |
| 谁维护 | 实验室统一维护 | 模型作者（你） |

你只写实现。如果你的模型评的东西在能力目录里还没有（例如噪声），先请实验室在 `capabilities/` 里加一项能力（格式见第七节），再接入。

查看现有能力和已接入的实现：

```bash
.venv/bin/iqagent list
```

目前的能力，以及每项能力要求实现提供什么输出：

| 能力 id | 名称 | 必须提供 | 偏向的取值 |
|---|---|---|---|
| `overall.single` | 整体质量 | 分数、文字解释 | — |
| `exposure.single` | 曝光 | 分数、偏向 | `dark` 偏暗 / `normal` 正常 / `bright` 偏亮 |
| `contrast.single` | 对比度 | 分数 | — |
| `white_balance.single` | 白平衡 | 分数、偏向 | `warm` 偏暖 / `neutral` 无明显偏色 / `cool` 偏冷 |
| `color.single` | 色彩 | 分数 | — |

---

## 三、接入文件 manifest.yaml

每个实现文件夹里必须有一个 `manifest.yaml`。下面是一个完整的例子，各字段的含义见注释：

```yaml
id: zhang-exposure              # 实现的唯一名字（小写字母、数字、-）
capability: exposure.single     # 对应哪项能力
kind: lab_model                 # lab_model 实验室模型 / algorithm 传统算法 / api_skill 闭源 API + skill
name: 曝光评估模型               # 模型名，显示在特色模型卡片上
description: 一句话说明这个模型怎么评、有什么特点   # 显示在特色模型卡片上
version: 1.0.0                  # 你的模型版本
author: 张三
source: 某某论文（CVPR 2026）    # 出处，显示在特色模型卡片上（报告里不显示）

call:                           # 怎么调用，见第四节
  type: python
  function: impl.py:evaluate

output:                         # 输出怎么读，见第五节
  score: score
  score_range: [0, 1]
  higher_is_better: true
  direction: direction

applicability:                  # 适用条件，见第六节（可选）
  min_side: 224
```

---

## 四、调用方式：python 或 http，二选一

### 方式一：python

在 `impl.py` 里写一个函数：

```python
def evaluate(image_path: str) -> dict:
    # image_path 是原始图片文件的路径，没有经过缩放或重新压缩
    score, direction = my_model.predict(image_path)
    return {"score": score, "direction": direction}
```

- 返回一个 dict，字段名随你定，在 `output` 段里说明即可。
- 文件只会被加载一次，所以可以在文件顶部加载模型权重。
- 依赖的第三方包需要装进同一个虚拟环境。

### 方式二：http（模型已经部署成接口时）

不用写代码，`manifest.yaml` 的 `call` 段改成：

```yaml
call:
  type: http
  url: http://10.0.0.8:9000/predict
  file_field: image             # 图片在表单里的字段名
  params: {}                    # 额外的表单参数（可选）
  headers: {}                   # 请求头（可选）
  timeout: 60                   # 超时秒数
```

框架会发一个 `multipart/form-data` 的 POST 请求，图片按原文件上传（不缩放、不重新压缩），期望接口返回 JSON。返回的 JSON 里哪个字段是分数，在 `output` 段里说明。不需要 `impl.py`。

---

## 五、输出怎么读：output 段

| 字段 | 必填 | 含义 |
|---|---|---|
| `score` | 是 | 分数所在的字段名。嵌套字段用点号，例如接口返回 `{"data": {"quality": 3.2}}` 就写 `data.quality` |
| `score_range` | 是 | 原始分数的最小值和最大值，例如 `[1, 5]`。框架据此把分数线性换算到 0–100 |
| `higher_is_better` | 否 | 分数越高越好写 `true`（默认）；越低越好写 `false` |
| `direction` | 能力要求偏向时必填 | 偏向所在的字段名 |
| `direction_map` | 否 | 你的模型输出的偏向取值和能力定义不一样时，在这里做对应，例如 `{暗: dark, 亮: bright}` |
| `explanation` | 能力要求文字解释时必填 | 文字解释所在的字段名 |

用户看到的分数一律是换算后的 0–100，不会看到你的原始分数。原始输出会完整记录在 `data/runs/` 里，方便排查问题。

---

## 六、适用条件：applicability 段（可选）

如果你的模型对输入有要求，写在这里。不满足时，框架不调用你的模型，并告诉用户这一项为什么没有结果。

| 字段 | 含义 |
|---|---|
| `min_side` | 图片短边的最小像素数 |
| `max_side` | 图片长边的最大像素数 |
| `formats` | 支持的格式，例如 `[jpeg, png]` |

---

## 七、常见情况

**更新模型。** 直接修改你的实现，并把 `version` 升一级。每次评估都会记录所用实现的版本。

**替换 mock。** 目前每项能力都有一个基础实现（`implementations/mock_*`，用简单的图像统计量模拟），曝光和白平衡还各有一张示例特色模型卡片（`implementations/mock_lab_*`）。你接入真实模型后，框架会自动优先用你的，基础实现不用删；示例特色模型卡片请删掉，免得能力页上多一张卡。

**同一项能力有两个同类实现。** 同类实现应该直接替换：请把旧的那个在 manifest 里设为 `enabled: false`，或者删掉它的文件夹。`iqagent list` 会提示这种情况。不同类的实现（例如实验室模型和闭源 API + skill）可以并存。

**需要新的能力。** 请实验室在 `capabilities/` 里新增一个 yaml 文件，格式参照现有的文件，例如：

```yaml
id: noise.single
name: 噪声
object: noise
task: single
version: 1.0.0
order: 60
description: 画面噪点是否明显
include_in_general: true
aliases: [噪点, 颗粒感]
outputs:
  score: true
procedure:
  version: 1.0.0
  description: 模型原始分数按其登记的分数范围线性换算到 0–100，越高越好
```

新增后，对话中的大脑会自动知道这项能力，网页的“特色模型”页也会多出一张卡片，不需要改任何代码。

**特色模型卡片和挂载。** 实验室模型（`kind: lab_model`）会在网页“特色模型”页显示为一张特色模型卡片，卡上的模型名、简介、出处来自 manifest 的 `name`、`description`、`source`。特色模型卡片默认挂载，挂载时这一项由你的模型来评；用户取消挂载后，这一项改由基础实现（`implementations/mock_*`，以后是传统算法或闭源 API + skill）来评。同一项有了更新的模型时，新模型直接替换旧的（把旧的设为 `enabled: false` 或删掉文件夹），能力页上就是新卡替换旧卡。`iqagent assess` 和 `iqagent check` 不看挂载状态，可以直接用来调试。

---

## 八、自查和试用

```bash
# 自查：检查 manifest、实际调用一次、检查偏向取值、检查两次结果是否一致
.venv/bin/iqagent check zhang-exposure
.venv/bin/iqagent check zhang-exposure --image ~/Pictures/test.jpg

# 不经过大脑，直接看分数
.venv/bin/iqagent assess ~/Pictures/test.jpg
.venv/bin/iqagent assess ~/Pictures/test.jpg --cap exposure.single

# 在对话里试用（--offline 不需要 API key）
.venv/bin/iqagent chat --offline
```

自查的每一项都对应一条需求。没通过时按提示修改即可：

| 检查项 | 没通过时 |
|---|---|
| manifest 格式 | 缺了必填字段，或 `kind` 写错 |
| 对应能力 | `capability` 写的 id 不在能力目录里 |
| 偏向 | 能力要求偏向但没填 `direction`，或取值对不上（用 `direction_map` 对应） |
| 调用 | `evaluate()` 报错，或 http 接口不通 |
| 一致性 | 同一张图两次结果不同。用户重复评估时结果应当一致，请检查模型里是否有随机性 |

---

## 九、提交

接入完成、自查通过后，把你的实现文件夹提交到仓库即可（不要提交 `data/` 和 `.venv/`）。模型权重等大文件不要放进仓库，请在 `impl.py` 里从共享位置加载，或者把模型部署成接口后用 http 方式接入。
