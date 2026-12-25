# 把当前模型接入 IQAgent

## 同学使用说明

1. 用个人账号登录指定服务器，在自己的模型工程根目录打开能读写文件、运行终端的 AI 助手。确认助手的终端也在该服务器上。已有 GitHub 仓库邀请的同学先接受邀请，用本人账号完成 GitHub 登录。
2. 把整份文件拖给助手或粘贴全文，发送下面这句话。无需手动建分支或填写模板。

> 请按附件接入当前模型，先跑原模型再联调。验收通过后，允许将本次可公开的适配文件推送到 IQAgent 的任务分支，向 dev 提交 PR，把链接发给我。不要合并。

3. 按需补充推理命令、权重位置、样图及分配的 GPU。只想本地试跑时改发“按附件执行到本地验收，生成交接材料，不推送、不提 PR”。
4. 完成后把“模型名｜PR 链接｜实测结果｜待解决问题”发给负责人。PR 是合并请求，负责人审核后合入 dev 联调。收到修改意见后，在原来的对话中让助手“根据审核意见修改，复测后更新同一个 PR”。

---

## 以下为 AI 执行指令

请直接在当前模型工程中执行以下任务。目标是让 IQAgent 在指定实验室服务器上，通过模型作者的个人账号，真实调用当前模型并复核结果。请读代码、写适配器、运行测试、修复问题并生成交接材料。不要只给教程。本文整份可以作为提示词使用，无需预填。

## 1. 先检查，再一次问清缺失信息

先阅读项目说明和适用的 AGENTS.md，确认工作目录、当前账号、主机、Git 状态和已有改动。在当前工程及用户指定目录内定位推理入口、环境、权重、配置、样图和已有 API。根据真实代码判断输出的含义，列出内部调用的其他网络、外部 API、评语生成步骤及能否关闭。不要扫描其他用户目录或输出凭据。

仅在无法确认时，一次询问缺失项。可使用这段简表，自动填好已知值，请作者补空白。

- 模型名称、作者、版本、评价属性、分数范围及方向、是否支持局部裁剪
- 指定服务器是否为当前主机，若非当前主机，已授权的 SSH 别名及远端工程位置
- 可用推理环境、权重位置、已跑通命令、可共享的样图和预期结果
- 分配的 GPU 与端口、已有接口的配置变量名、受限资源或付费调用授权

只对阻塞的步骤等待答复。没有服务器权限时先完成本地适配并标明服务器待验。不要索要密码、私钥或 Token 明文，提醒作者在个人环境中设置。只在获准的设备上运行，不抢占其他作业，不创建用户，不用 sudo，不动正式服务、共享密钥或他人进程。

## 2. 准备个人接入副本

使用作者自己的 IQAgent 开发副本。若没有，在个人可写目录用已有 Git 权限克隆 https://github.com/AlcuinYang/vRobotit_IQA_Agent.git 到新的独立目录。认证受阻时请作者提供已有副本或开通权限，同时继续整理模型工程。保留原有改动，不重置、不覆盖。模型工程与 IQAgent 分别检查 Git 根目录。以下分支操作仅用于 IQAgent。检查 origin 的读取和推送地址均指向 AlcuinYang/vRobotit_IQA_Agent，禁止在作者的模型仓库执行。工作区有无关改动时保留现场，另用干净的个人副本。

从远端 dev 创建任务分支。实际执行时替换尖括号内容，模型 id 仅用小写字母、数字和连字符。首次接入示例为 feat/model-demo-iqa。

    git fetch origin
    git switch --no-track -c feat/model-<模型id> origin/dev

执行创建前先检查本地、远端同名分支和已有 PR。同一任务复用本人分支，仅远端存在则用 git switch --track origin/feat/model-<模型id>。已有其他人的分支或旧任务已合并时，从最新 origin/dev 新建带任务后缀的分支。已分叉时保留双方提交，禁止强推。核对当前分支为预期的 feat/*。无法获取 dev 时继续原模型复现，说明阻塞，禁止改用 main 发布。

在含 pyproject.toml、iqagent/、capabilities/ 的仓库根目录读取 docs/INTEGRATION-GUIDE.md、implementations/p2r_icanet/manifest.yaml、capabilities/clarity.single.yaml、implementations/_template/manifest.yaml 和 iqagent/cli.py。以当前代码为准。清晰度只示范接法，不沿用它的字段、量程、超时或凭据。

使用独立的 IQAgent 环境，已有可用环境优先。必要时用兼容的 Python 运行 python -m venv .venv 和 .venv/bin/python -m pip install -e . 。以下命令在此仓库根目录执行，按实际环境替换解释器及尖括号参数。确认配置目录指向个人副本。将 IQAGENT_DATA_DIR 指向新建的个人临时目录，禁止使用生产数据。运行 .venv/bin/python -m iqagent list 。

## 3. 先跑原模型，按现状选择最少改动的接法

用作者原环境、原权重和授权样图执行原始推理，记录原始输出作对照。优先使用 3–5 张不同样图，缺样图时先用可用图片并注明覆盖不足。不要改评分公式、预处理或权重，不编造偏向、解释和分数。

- 已有 HTTP 服务时复用现有接口，先核实请求字段、认证、返回 JSON 及失败响应。只有外部 API 权限时标记为外部依赖。
- 只有深度学习脚本时，在作者模型工程的独立接入子目录生成薄封装和启动脚本。复用原环境及原推理函数，启动时加载一次权重，单进程、单推理并发即可。提供 GET /health 和 POST /predict，后者收 multipart 字段 image，保留原始输出语义，失败返回明确的非成功状态。只监听 127.0.0.1，使用独立环境变量中的随机 Bearer Token，拒绝未授权推理，限制上传大小、校验图片、清理临时文件。不把重依赖装入 IQAgent。端口未分配时由操作系统分配临时端口，仅做同机联调，记录正式端口待定。只清理本次启动的临时服务，交付可重复启动和停止的方法。
- 纯 Python 轻量算法可直接实现 impl.py 的 evaluate(image_path)，返回字典，无需 HTTP 服务。

模型和 IQAgent 联调进程应在同一主机上运行。不同主机不要把 127.0.0.1 当成远端地址，也不要开放公网端口。涉及新增付费调用或向外部传图时，先说明用途、数据范围和预计次数并取得授权。

## 4. 接入 IQAgent

模型 id 只用小写字母、数字和连字符。选语义匹配的能力，已有同名目录先核对归属。新实现执行下列命令，已有实现只更新本人负责的文件。

    .venv/bin/python -m iqagent new <模型id> --capability <能力id>

目录名中的连字符会变成下划线。填写 implementations/<目录>/manifest.yaml 的 id、capability、kind（实验室模型用 lab_model）、name、author、source、version、description、call、output 和 applicability。HTTP 方式移除模板中的 Python call，URL 用 ${MY_MODEL_URL}，Authorization 用 "Bearer ${MY_MODEL_TOKEN}"，改成模型独有的变量名，实际值仅注入个人测试进程。删除或替换未使用的示例逻辑。按原始 JSON 设置嵌套字段、score_range、higher_is_better 和必要的 direction、direction_map、explanation。核对 supports_region、尺寸和格式限制。

若缺少对应能力，在临时副本中复制 capabilities/，设置 IQAGENT_CAPABILITIES_DIR 指向副本，参考现有 YAML 写真实能力草案，默认 include_in_general 为 false。先在临时目录验证，交付草案给维护者审核，注明正式能力和对话路由待合并。不要冒用其他能力或改公共路由。一个模型输出多项能力时逐项映射，注明是否重复推理。

## 5. 验收必须证明调用的是本模型

使用真实样图的绝对路径。先验证服务健康、认证失败及正常推理，再运行以下命令。纯 Python 跳过 HTTP 检查。check 会重复调用模型，原始输出和日志仅本地保留，分享时脱敏。

    .venv/bin/python -m iqagent check <模型id> --image <样图绝对路径>
    .venv/bin/python -m iqagent assess <样图绝对路径> --cap <能力id>
    .venv/bin/python -m iqagent inspect <上一步的评估编号>

检查 IQAGENT_DATA_DIR 下对应运行记录 results，确认 capability、implementation、implementation_version 与预期一致，status 为 ok 且 mock 为 false，并核对原始输出及换算分数。不能只看退出码。结合服务日志或函数调用记录确认真实推理。若同能力有其他实现抢先命中，单独复制本实现到临时 implementations 目录，将 IQAGENT_IMPLEMENTATIONS_DIR 指向该目录，用全新数据目录复测。分别报告隔离通过与默认路由结果，不改变公共优先级。若 check 两次输出不一致，定位原因并如实报告，不能用缓存、固定答案或关闭检查掩盖。

对照原模型逐图核对分数、分类、定位和允许误差。记录机器、设备、图片尺寸、样本数、首请求与稳定态时间，区分模型加载、请求往返和服务端推理。记录可取得的显存、外部请求次数和 Token，缓存命中单列。未采集的写“未测”，不把整卡显存算给单个模型。无需为填表反复消耗额度。

## 6. 完成交接

在本人实现目录生成 handoff.yaml 和接入说明。有 docs/MODEL-HANDOFF.yaml 时按模板填写，否则至少写明负责人、版本、能力、权重标识与获取权限、代码版本、最小推理依赖、环境快照、安装和启停命令、输入输出、内部模型依赖、参考结果、实测指标及缺件。封装代码、依赖和复现脚本保留在作者可交付的工程中，标明相对位置。敏感环境快照和样图放授权存储。没有提交权限也应提供可移交的脱敏文件。

检查两个工程的 git status、差异和新增文件。不要提交权重、密钥、内部地址、个人绝对路径、私有图片或原始日志。当前仓库公开。核对作者授权范围，未公开的模型源码、内部依赖和交接信息保留在授权存储，仓库仅放可公开版本。

## 7. 向 dev 提交合并请求

仅在同学明确授权推送和提 PR 时执行发布。上方使用说明里的示例句仅供复制，以同学实际发送的指令为准。仅本地试跑、验收失败或权限不足时，保留适配成果并给出差距和 PR 草稿。不得自行合并或部署。

1. 从 IQAgent 根目录核实分支名及 git diff origin/dev...HEAD。逐个暂存本次已审核可公开的文件，检查 git diff --cached、git diff --cached --check 和已有提交内容。禁止整仓暂存。确认无无关变更后提交。复测无新变化时复用已有提交。
2. 使用实际任务分支名替换下面的示例。确认当前分支与目标同名，只推送该分支，禁止直接推送 main 或 dev。

       git push -u origin HEAD:refs/heads/feat/model-demo-iqa

3. 查找同源分支已有的开放 PR。有则核对目标为 dev，推送后复用原链接。新建时用 GitHub 集成或以下命令，正文文件放在仓库外临时目录，写明能力、模型版本、实测证据、配置变量名、资源数据和未验项。

       gh pr create --repo AlcuinYang/vRobotit_IQA_Agent --base dev --head feat/model-demo-iqa --title "接入 demo-iqa 模型" --body-file <脱敏正文文件>

4. 重新核对 PR 的仓库、源分支、目标 dev、最新提交及链接。如果仅推送成功，提供 https://github.com/AlcuinYang/vRobotit_IQA_Agent/compare/dev...feat/model-demo-iqa 并替换成实际分支，明确标注“待创建 PR”。权限不足时列出需要负责人开通写权限的 GitHub 用户名。

最终用中文给出可直接发给负责人的回执。逐项列出模型与版本、能力、适配文件、原模型对照、check 结果、实际命中的模型及评估编号、耗时与资源、启动方式、所需环境变量名、交付位置、未完成事项。把“个人环境联调”“默认路由命中”“集成组独立复现”“正式上线”分别标记为通过、未通过或待验。附任务分支、PR 链接或未提交原因、脱敏 PR 摘要和下一步所需的最少信息。
