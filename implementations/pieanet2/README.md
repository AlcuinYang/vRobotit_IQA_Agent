# P-IEANet2 像素级曝光评价

本实现通过同机 HTTP 调用 P-IEANet2 K8/J2。服务使用 IID v1 初始化、FastSAM ZEP 分区和原论文权重，返回原模型坐标下的有符号 RGB 曝光残差和 ZEP 掩膜。模型接收原始图片文件，沿用原版的 EXIF 方向校正和 256 × 256 预处理。

原生输出是像素级连续值。本适配保留整图分数和整图偏向为空，并在原始记录中提供残差数组。默认能力 `exposure.single` 要求整图分数和偏向。供维护者审核的 `capability-draft.yaml` 定义了单独的 `exposure-pixel.single`，默认排除在通用评估之外。

## 启动与停机

在授权的 CUDA 服务器上解压模型包。模型包由负责人交付，包含原推理工程、项目依赖、P-IEANet2 主权重、IID 初始化权重和 FastSAM。任选维护者分配的 GPU，在个人目录建立两个 Python 环境。验收使用 Python 3.9.25。

```sh
uv venv --python 3.9 .model-venv
uv pip install --python .model-venv/bin/python \
  --index-url https://download.pytorch.org/whl/cu118 \
  'torch==2.5.0+cu118' 'torchvision==0.20.0+cu118'
uv pip install --python .model-venv/bin/python \
  -r implementations/pieanet2/requirements-model.txt

uv venv --python 3.9 .agent-venv
uv pip install --python .agent-venv/bin/python -e .
```

在两个终端之间安全传递相同的临时 `PIEANET2_TOKEN`。可用 `secrets.token_urlsafe(32)` 生成。模型服务启动需要 `PIEANET2_ROOT`、`PIEANET2_PYTHON`、`PIEANET2_GPU` 和 `PIEANET2_TOKEN`。根目录指向已解压的模型包，Python 指向模型环境解释器，GPU 指向分配的可见设备序号。设置变量后执行：

```sh
implementations/pieanet2/serve.sh
```

启动默认由系统分配回环端口，从 Uvicorn 日志读取端口。也可用 `PIEANET2_PORT` 指定已获分配的端口。按 Ctrl+C 停止当前服务。IQAgent 端的 `PIEANET2_URL` 应指向实际回环地址的 `/predict`，并设置相同的 `PIEANET2_TOKEN`。

## 输入和输出

- `GET /health` 在模型加载完成后返回状态、模型 ID 和版本。
- `POST /predict` 需要 Bearer Token、Content-Length 和 multipart 字段 `image`。接收 JPEG、PNG、WebP、BMP、TIFF，限制为 20 MiB、2500 万像素。单进程同一时间处理一个推理请求。
- `residual_rgb` 是模型原始 float32 数组，形状为 HWC `[256,256,3]`。负值对应过曝光，正值对应欠曝光。服务保留原始数值，均值字段仅供复核。
- `zep_optimized_masks` 是按暗部、中间调、亮部排列的 uint8 掩膜，形状为 `[3,256,256]`。两种数组都采用 Base64 包装 gzip 压缩的 NumPy NPY（解码时关闭 pickle）。
- `supports_region: false` 表示能力依赖整图分区。框架原始评估 JSON 保存残差和掩膜。热图渲染与公开路由待维护者评审。

## 同机复现

先用模型包原版 `run.py`、同一 GPU 和同一张输入保存基线。把 `capability-draft.yaml` 复制到个人临时能力目录，目录中也应有项目原有 `capabilities/*.yaml`。将 `IQAGENT_CAPABILITIES_DIR` 指向该副本，`IQAGENT_IMPLEMENTATIONS_DIR` 指向包含本实现的目录，`IQAGENT_DATA_DIR` 指向新的个人目录。使用具备模型内置权重的同一套环境运行，评估流程不调用外部评语服务。

```sh
.agent-venv/bin/python -m iqagent list
.agent-venv/bin/python -m iqagent check pieanet2 --image "$IMAGE"
.agent-venv/bin/python -m iqagent assess "$IMAGE" --cap exposure-pixel.single
.agent-venv/bin/python -m iqagent inspect "$RUN_ID"
.model-venv/bin/python implementations/pieanet2/verify_outputs.py \
  "$IQAGENT_DATA_DIR/runs/$RUN_ID.json" "$ORIGINAL_OUTPUT_DIR"
```

原始记录包含完整数组，建议仅保存在个人验收目录。复核脚本检查实现版本、真实调用状态、每像素 RGB 残差与 ZEP 掩膜。
