# Flare Agent 接入 IQAgent

Flare Agent 0.1.0 针对指定类型的眩光生成整图掩膜。当前适配使用原配置的 `petal_flare` 权重和默认工作流。UFO 生成粗分割，Qwen3-VL 审核掩膜，SAMRefiner 按原模型的判断触发。原模型以分割和掩膜审核为任务，交付字段包括目标配置、粗分割边界框、原始最终 PNG 掩膜、最终审核结论和原文审核意见。Qwen 的审核结论和意见评价的是掩膜质量，IQAgent 此实现的分数字段为空。

## 在模型主机启动

在原 Flare Agent 工程里检查原配置、权重和设备。两个原生服务均绑定 `127.0.0.1`，请在个人配置中将 `ufo.worker_url` 指向此次的 worker，并确认模型主 API 的 `/health` 可达。保留原配置选择的 Qwen 和 SAMRefiner 在本机运行。

在模型根目录准备个人配置副本。`FLARE_UFO_PYTHON`、`FLARE_PYTHON` 指向各自原环境的解释器，`FLARE_CONFIG` 指向个人副本，`FLARE_UFO_PORT`、`FLARE_NATIVE_PORT` 指向个人服务端口。个人配置中的 `qwen.device_map` 与 `sam.device` 按进程可见设备编号填写，权重和其余推理参数沿用原配置。在两个终端分别执行以下前台命令，结束时在各终端按 `Ctrl+C`。

```bash
PYTHONPATH=src CUDA_VISIBLE_DEVICES="$FLARE_UFO_GPU" "$FLARE_UFO_PYTHON" \
  -m flare_agent.cli serve-ufo-worker --app-config "$FLARE_CONFIG" \
  --host 127.0.0.1 --port "$FLARE_UFO_PORT" --device cuda:0

PYTHONPATH=src CUDA_VISIBLE_DEVICES="$FLARE_MAIN_GPUS" "$FLARE_PYTHON" \
  "$IQAGENT_ROOT/implementations/flare_agent/model_adapter/native_api.py" \
  --config "$FLARE_CONFIG" --port "$FLARE_NATIVE_PORT"
```

`native_api.py` 以原 Flare API 创建个人进程，在每次请求中以图像原字节的 SHA-256 设置 Qwen 的随机种子。原采样配置、提示、模型权重及分割流程继续由 Flare Agent 执行。相同图像的独立请求会各自实际推理。直接比较原有随机运行时，模型审核文字或精修路径可能不同。

生成仅供当前会话使用的 token，在 IQAgent 仓库根目录启动适配器。`FLARE_NATIVE_BASE_URL` 指向个人原生 Flare API 的回环地址。

```bash
export FLARE_AGENT_TOKEN=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
"$FLARE_PYTHON" implementations/flare_agent/model_adapter/server.py \
  --native-url "$FLARE_NATIVE_BASE_URL" --profile petal_flare --port 0
```

适配器使用原 Flare Python 环境中的 Pillow。首行 stdout 是实际 `/predict` 地址，将其赋值给 `FLARE_AGENT_URL`，并在 IQAgent 测试进程注入同一个 `FLARE_AGENT_TOKEN`。通过 `Ctrl+C` 停止前台适配器。原生服务的启停由启动它们的进程各自负责。

`GET /health` 检查原生 API 与 UFO worker。`POST /predict` 使用 Bearer 认证，接收单个 `image` 文件字段，支持 JPEG 和 PNG。上传含表单头限制为 24 MiB，解码上限为 3600 万像素。输入原字节和每次预测的临时输出保存在同一个独立目录，请求完成后清理。响应的 `final_mask_png_base64` 可解码为原模型生成的 PNG，`coarse_bbox` 对应该次 UFO 粗分割。适配器保留原模型路径和请求内容在本机进程内。IQAgent 的 `inspect` 记录含模型的原始输出和掩膜，仅保存在授权存储。

## 在独立 IQAgent 环境验收

`flare.single` 能力草案位于 `capability/flare.single.yaml`。联调时把草案复制到个人临时能力目录，保留仓库的其他能力文件。

```bash
FLARE_TEST_ROOT=$(mktemp -d)
cp -a capabilities "$FLARE_TEST_ROOT/capabilities"
cp implementations/flare_agent/capability/flare.single.yaml "$FLARE_TEST_ROOT/capabilities/"
export IQAGENT_CAPABILITIES_DIR="$FLARE_TEST_ROOT/capabilities"
export IQAGENT_DATA_DIR="$FLARE_TEST_ROOT/data"
export FLARE_AGENT_URL
export FLARE_AGENT_TOKEN
.venv/bin/python -m iqagent list
.venv/bin/python -m iqagent check flare-agent --image "$FLARE_TEST_IMAGE"
.venv/bin/python -m iqagent assess "$FLARE_TEST_IMAGE" --cap flare.single
.venv/bin/python -m iqagent inspect "$FLARE_ASSESSMENT_ID"
```

使用相同样图和 `petal_flare` 配置直接调用专用原生 API 的 `POST /v1/skills/flare.segment`。请求为 JSON，其中 `image_path` 和 `output_dir` 分别为样图和个人测试输出的绝对路径，`ufo_profile` 为 `petal_flare`。逐图核对原始最终掩膜的字节哈希、粗分割边界框、最终审核结论和审核原文。`inspect` 中应为 `implementation: flare-agent`、`implementation_version: 0.1.0`、`status: ok`、`mock: false`。原生 Qwen 权重的生成配置启用了采样，需检查独立调用的审核意见和分割是否一致。原始报告和样图只保存在模型主机的授权位置。
