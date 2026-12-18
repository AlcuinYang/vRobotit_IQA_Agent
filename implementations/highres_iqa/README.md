# 高分辨率IQA

负责人：李志博。实现ID：`highres-iqa`。接入协议版本：`1.0.0`。能力：`overall.single`。这是HTTP接入实现；所有深度学习依赖保留在作者模型环境。没有修改公共能力定义、路由优先级或其他人的实现。

`manifest.yaml`将`result.overall_quality`的0–10名义分数线性换算到0–100整数，越高越好；原始浮点数保存在运行记录中。原模型是无硬限幅的回归网络，超范围值由IQAgent的现有换算规则裁剪。`explanation`是原函数的分数复述，不能据此声称有失真解释或定位能力。模型依赖全图视图，因此`supports_region: false`。短边至少480、长边最多8192，服务另限制4000万像素、单帧图片和20MiB上传量。一次单图评估进行一次模型推理，单图包含三个内部特征分支。

## 目录

- `manifest.yaml`：HTTP字段映射及适用限制。
- `verify_integration.py`：从原始CLI到HTTP、`check`、默认路由、隔离路由及记录核对的可重复验收。
- `model_adapter/`：可公开的模型侧薄封装、启动工具、原始CLI对照及依赖。
- `install_model_adapter.py`：将封装装入作者模型工程；遇到已有不同文件会在写入前退出。
- `test_manifest.py`：分数换算和适用条件回归测试。
- `handoff.yaml`：机器可读交接信息。
- `VALIDATION.md`：脱敏参考结果、评估编号和实测资源。
- `PR_SUMMARY.md`：可移交的PR说明，尚未提交或推送。
- `iqagent-requirements.lock.txt`：IQAgent侧验证环境快照；安装本仓库时再执行`pip install -e .`。

模型工程的`iqagent_integration/`保留服务、原始推理对照、启停工具及依赖文件。本任务分支的`model_adapter/`提供相同的公开适配源码。模型原有网络和推理函数由作者工程提供；本PR不包含原模型源码快照、权重、Token、样图、个人绝对路径或原始日志。

## 安装与配置

在个人IQAgent副本根目录，使用Python3.10或兼容解释器建立独立环境：

```bash
python3.10 -m venv .venv
.venv/bin/python -m pip install -r implementations/highres_iqa/iqagent-requirements.lock.txt
.venv/bin/python -m pip install -e .
export IQAGENT_ROOT="$PWD"
export IQAGENT_CAPABILITIES_DIR="$IQAGENT_ROOT/capabilities"
export IQAGENT_IMPLEMENTATIONS_DIR="$IQAGENT_ROOT/implementations"
export IQAGENT_DATA_DIR="$(mktemp -d)"
export IQAGENT_MAX_WORKERS=1
export IQAGENT_LLM_API_KEY='' IQAGENT_VLM_API_KEY='' DEEPSEEK_API_KEY=''
export IQAGENT_SEGMENT_URL='' IQAGENT_SEGMENT_TOKEN=''
.venv/bin/python -m iqagent list
```

将公开封装安装到作者现有工程，先核对已有文件，再复制缺失文件：

```bash
.venv/bin/python implementations/highres_iqa/install_model_adapter.py --model-root "$MODEL_ROOT" --check-only
.venv/bin/python implementations/highres_iqa/install_model_adapter.py --model-root "$MODEL_ROOT"
```

安装器不覆盖已有不同文件，不改原模型代码，不安装权重或深度学习依赖。服务启停说明也可直接阅读本实现中的`model_adapter/README.md`。

配置文件来自当前个人副本的`.env`；本次副本没有`.env`，测试显式清空外部API连接凭据。无需配置大脑或基础视觉API。HTTP服务的URL及随机Token仅通过`HIGHRES_IQA_URL`、`HIGHRES_IQA_TOKEN`注入个人调用进程。不要填写到manifest中。模型启动方法见模型工程`iqagent_integration/README.md`。

```bash
# 先按模型侧说明启动服务，得到本机HIGHRES_IQA_URL并保留HIGHRES_IQA_TOKEN。
.venv/bin/python -m iqagent check highres-iqa --image /absolute/path/to/authorized-image.jpg
.venv/bin/python -m iqagent assess /absolute/path/to/authorized-image.jpg --cap overall.single
.venv/bin/python -m iqagent inspect ASSESSMENT_ID
```

实际值只用于个人环境。生产数据目录、共享密钥与正式服务不参与本次接入。`check`直接发起两次真实调用，不使用缓存；首次`assess`也必须使用新数据目录。重复`assess`可能命中框架缓存，应结合服务调用计数和原始`request_id`识别，不把缓存时间当作推理时间。

## 一次完成验收

在IQAgent根目录运行，下列变量在本人shell中配置，不写入交付文件。选择3–5张授权图片的绝对路径。

```bash
.venv/bin/python implementations/highres_iqa/verify_integration.py \
  --model-root "$MODEL_ROOT" --model-python "$MODEL_PYTHON" \
  --weights "$HIGHRES_IQA_WEIGHTS" --work-dir "$PRIVATE_ACCEPTANCE_DIR" \
  --device cuda:0 --cuda-visible-devices 3 \
  /absolute/path/to/image-a.jpg /absolute/path/to/image-b.jpg \
  /absolute/path/to/image-c.jpg /absolute/path/to/image-d.jpg
```

CPU复测时去掉GPU两个参数。脚本会自动执行原模型CLI、健康与认证/失败响应、逐图对照、`list/check/assess/inspect`；分别在默认实现目录和仅包含本实现的隔离目录中评估。逐条断言`capability`、`implementation`、版本、`status=ok`、`mock=false`、原始浮点结果与换算整数，并用服务审计记录核对每个评估的`request_id`。对照误差容许值为0–10分尺度上的`1e-5`，各设备均与同设备原始推理比较。无图片外传、付费调用或Token消耗。脚本退出时停止本次服务，不改变公共优先级。

本次默认路由与隔离验证均真实命中本实现。未来若同能力出现其他真实实验室实现，不应改公共优先级来强行通过；继续报告默认路由结果，并使用隔离目录验证本实现。
