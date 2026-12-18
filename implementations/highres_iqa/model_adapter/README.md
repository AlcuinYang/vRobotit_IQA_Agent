# 高分辨率IQA接入封装

此目录在现有模型工程旁提供HTTP薄封装。工程原有推理文件、评分公式、预处理和权重均不修改。负责人：李志博。接入协议版本：1.0.0；模型参数用完整权重文件的SHA-256标识，不将接入协议版本当作模型训练版本。

## 文件与依赖

- `runtime.py`：复用`overall_iqa/overall_iqa_eval.py`的初始化和单图推理函数。
- `server.py`：标准库HTTP服务，单进程、单推理并发。
- `manage.py`：启停本次服务，验证进程所属账号、PID启动时间和命令行身份。
- `baseline.py`：执行工程原有`test_single_image.py`，记录真实网络输出作对照。
- `test_protocol.py`：上传校验回归测试。
- `requirements.txt`：已验证的模型侧依赖；参考CLI额外需要SciPy和pandas。

优先复用模型原环境。验证环境为Python3.10.18、PyTorch2.8.0、torchvision0.23.0、NumPy2.2.6和Pillow11.3.0。IQAgent使用另一独立环境，无需安装PyTorch。环境完整快照仅保留在负责人个人验收目录中。

## 调用契约

`GET /health`返回已加载模型的标识、版本、权重摘要、加载耗时和真实推理累计次数，不返回凭据或个人文件路径。

`POST /predict`要求`Authorization: Bearer ...`，仅接收一个multipart字段`image`。响应的`result.overall_quality`直接来自现有函数，等于网络回归输出乘以10，越高越好；名义范围为0–10，模型回归头本身没有硬限幅。服务保留超范围原始值，IQAgent按既有规程换算为0–100整数并裁剪。`explanation`复用原函数的分数复述，不生成失真原因、类别、定位或改进建议。`locations`为空列表。

内部使用三个Swin-T特征提取分支，分别处理缩放后的全局视图、原尺寸网格片段和中心区域；融合后由线性回归层输出一项分数。三个分支都属于同一完整评分权重，没有额外显著性检测器、语言模型、外部API或付费调用。没有可关闭的独立评语生成步骤；分数复述无额外推理成本。

保留原有512缩放、480中心裁剪、15×15网格及480中心区域配置。初始化时不下载随后会被完整评分权重覆盖的骨干初始化参数，完整权重仍以严格模式加载。现有初始化函数默认参数会覆盖传入的模型路径，封装显式传入`pretrained_path=None`来避免该问题。参考原始单图CLI设置种子2，并保存模型构造完成后的CPU随机数状态，逐请求复用这一状态；片段采样及模型计算保持原样，每次请求真实推理，无结果缓存。

安全限制：只绑定127.0.0.1；Token至少32字符，要求在个人环境生成随机值；上传总大小最多20MiB；短边至少480、长边最多8192、总像素最多4000万；只接受单帧JPEG/PNG/WebP/BMP/TIFF；拒绝损坏文件、其他格式和多余字段；不信任上传文件名。原始字节仅写入本次请求的私有临时目录，请求结束清理。401表示认证失败，400表示无效文件或表单，413表示上传过大，415表示格式不支持，422表示尺寸或帧数不支持，500表示真实推理失败。

## 启停

下列路径为占位值，在个人shell内填写；不要把真实路径或Token提交到Git。GPU已授权时才设置物理GPU编号，逻辑设备固定为`cuda:0`。未分配GPU时用`--device cpu`。

```bash
export MODEL_ROOT=/path/to/author-model
export MODEL_PYTHON=/path/to/model-env/bin/python
export HIGHRES_IQA_WEIGHTS=/path/to/complete-checkpoint.pth
export HIGHRES_IQA_STATE_DIR="$(mktemp -d)"
export HIGHRES_IQA_TOKEN="$("$MODEL_PYTHON" -c 'import secrets; print(secrets.token_urlsafe(48))')"
export CUDA_VISIBLE_DEVICES=3
"$MODEL_PYTHON" "$MODEL_ROOT/iqagent_integration/manage.py" start \
  --weights "$HIGHRES_IQA_WEIGHTS" --state-dir "$HIGHRES_IQA_STATE_DIR" \
  --device cuda:0 --port 0
export HIGHRES_IQA_URL="$("$MODEL_PYTHON" -c 'import json,os; from pathlib import Path; print(json.loads((Path(os.environ["HIGHRES_IQA_STATE_DIR"])/"ready.json").read_text())["url"])')"
"$MODEL_PYTHON" "$MODEL_ROOT/iqagent_integration/manage.py" status --state-dir "$HIGHRES_IQA_STATE_DIR"
# 全部调用完成后：
"$MODEL_PYTHON" "$MODEL_ROOT/iqagent_integration/manage.py" stop --state-dir "$HIGHRES_IQA_STATE_DIR"
unset HIGHRES_IQA_TOKEN HIGHRES_IQA_URL
```

正式端口尚未分配。`--port 0`仅用于同机临时联调。IQAgent及模型进程必须运行在同一主机；此封装不提供公网监听。

## 验证

上传校验：在模型工程根目录运行`CUDA_VISIBLE_DEVICES='' "$MODEL_PYTHON" -m unittest discover -s iqagent_integration -p 'test_*.py' -v`。原始推理对照与完整接入验收使用IQAgent实现目录内的`verify_integration.py`，调用方法见其接入说明。该脚本会生成随机Token、使用全新数据目录、记录原始输出，完成后停止本次服务。原始日志和样图不随交付包提供。
