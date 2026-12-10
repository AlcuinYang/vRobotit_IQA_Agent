# 用 AI 助手一键接入你的模型（Prompt 模板）

> 适用工具：Claude Code / Cursor / Codex / Antigravity 等任意具备读写代码和终端能力的 AI 编程助手。
>
> **使用方法**：在 `IQAgent` 仓库根目录打开你的 AI 助手，把下面代码块里的内容**完整复制发送**，再按 AI 的提问把你的模型信息（接口地址或推理脚本、分数范围等）告诉它即可。

---

## 直接复制以下 Prompt 发送给 AI

```markdown
你现在要帮我把我的图像质量评价（IQA）模型接入到当前仓库（IQAgent）中，并准备好提交 PR。

### 第一步：先读文档，了解规范（不要猜）
请先阅读以下文件并查看现有能力列表：
1. `docs/INTEGRATION-GUIDE.md`
2. `examples/http_model_server_example.py`
3. `implementations/_template/manifest.yaml`
4. 检查 `.venv` 是否已安装（若未安装则提示或协助执行 `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"`），然后运行 `.venv/bin/iqagent list` 查看当前已有能力目录。

### 第二步：一次性向我收集必要信息
读完规范后，用简明列表一次性问我下面缺失的信息（如果我已经在对话里提供了就跳过）：
1. **对应能力**：我的模型评的是哪一项（如 `overall.single` / `exposure.single` / `contrast.single` / `white_balance.single` / `color.single`）？如果目前目录里没有，先提醒我联系仓库维护者在 `capabilities/` 新增，不要擅自修改核心代码。
2. **接入方式与模型来源**：
   - 已有远程 HTTP 服务：告诉我接口 URL、请求字段名、鉴权方式（如有）和返回 JSON 示例；
   - 还没有 HTTP 服务（只有本地/服务器推理脚本）：告诉我推理代码路径或调用方式，帮我基于 `examples/http_model_server_example.py` 生成一个独立的 HTTP 包装脚本（推荐部署在我的 GPU 服务器上，彻底隔离 PyTorch/CUDA 依赖）；
   - 仅轻量纯 Python 算法（无重依赖冲突）：说明 `evaluate(image_path)` 逻辑。
3. **输出与适用条件**：
   - 原始分数范围 `score_range`（如 `[0, 1]` / `[0, 5]` / `[0, 100]`）以及是否越高越好 `higher_is_better`；
   - 若该能力要求偏向（如曝光 `dark/normal/bright`、白平衡 `warm/neutral/cool`），我的模型是否输出偏向及具体取值；
   - 最小边长要求 `min_side` 和是否支持局部裁剪打分 `supports_region`。
4. **展示元信息**：模型展示名、作者、版本号、论文/项目出处（显示在网页“特色模型”卡片上）。

### 第三步：严格按规范执行接入
拿到我的确认后，请按以下步骤执行：
1. **切分支**：从最新 `main` 新建分支 `feat/model-<作者>-<能力>`（不要直接在 `main` 上改）。
2. **创建接入目录**：运行 `.venv/bin/iqagent new <模型id> --capability <能力id>` 生成标准目录。
3. **填写配置**：
   - 完善 `implementations/<目录>/manifest.yaml`（`kind: lab_model`）。
   - **安全红线**：任何 Token、密钥或私网地址优先使用 `${ENV_VAR:-default}` 环境变量占位，严禁把真实密钥写进 git 跟踪文件。
   - 如果采用 HTTP 方式，不需要改动 `impl.py`（或按模板清理无用代码），也不要把模型权重文件放进仓库。
   - 如果需要为我的 GPU 服务器生成独立的 HTTP 推理服务脚本，请放到仓库外（或提醒我不要提交进 IQAgent 的 PR）。
4. **自动自查与实测**：
   - 运行 `.venv/bin/iqagent check <模型id>` 验证连通性、字段映射、分数换算与一致性（F9）；
   - 如服务已启动，再跑一次 `.venv/bin/iqagent assess examples/images/dark.jpg --cap <能力id>` 展示实际打分结果给我确认。

### 第四步：PR 提交前安全核对
在提示我提交之前，必须先运行 `git status` 检查变更范围，确保：
- 只改动/新增了 `implementations/<我的目录>/` 下的文件；
- 没有误改 `iqagent/` 核心代码、`capabilities/`、`.env` 或提交 `data/` 与模型权重；
- 为我生成一段简明规范的 PR 描述（包含模型简介、对应能力、接入方式、`iqagent check` 通过结果，以及需要维护者配置的环境变量名）。
```

---

## 给同学的快速提示

- **如果你的模型在实验室 GPU 服务器上**：最稳妥的姿势是让 AI 帮你把模型包成一个独立的 FastAPI/HTTP 服务（参考 [examples/http_model_server_example.py](../examples/http_model_server_example.py)）跑在 GPU 服务器上，然后 IQAgent 仓库里只需要提交一个几十行的 `manifest.yaml`。
- **如果要接入的新能力目前不在 `capabilities/` 里**（例如清晰度、噪点、美学等）：先在群里联系维护者统一加能力定义，再走上面的 Prompt 接入实现。
