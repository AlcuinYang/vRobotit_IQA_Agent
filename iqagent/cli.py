"""命令行入口。

    iqagent chat [--offline]          在终端里流式对话（可以直接给图片路径，不用上传）
    iqagent web  [--offline]          启动对外展示的本地网页版（Vue 3 模块化界面 + SSE 流式）
    iqagent mcp                       作为 MCP 服务运行，供 dsh / Claude Code / Codex 挂载
    iqagent mcp-config                打印把 IQAgent 挂到 dsh / Claude Code / Codex 上的配置
    iqagent assess 图片...             不经过大脑，直接评估（支持 --compare 双图对比、--region 局部评估）
    iqagent runs [--limit 20]         查看最近评估记录列表（F16 评估记录）
    iqagent inspect 评估编号           查看单次评估完整链路：原始输出、版本、换算结果、大脑报告与核查（F16）
    iqagent list                      查看能力目录、挂载状态和已接入的实现
    iqagent mount 模型id... / all      挂载实验室模型（默认都已挂载；网页的“特色模型”页也可以操作）
    iqagent unmount 模型id... / all    取消挂载，该项改由基础实现来评
    iqagent new 实现名 --capability 能力id    从模板新建一个能力实现
    iqagent check 实现名 [--image 图片]       自查一个能力实现能否正常工作
"""

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

from .config import load_settings


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="iqagent", description="IQAgent 图像质量评估框架")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("chat", help="在终端里对话")
    p.add_argument("--offline", action="store_true", help="不连接大模型，用离线演示大脑")

    p = sub.add_parser("web", help="启动本地网页版")
    p.add_argument("--offline", action="store_true", help="不连接大模型，用离线演示大脑")
    p.add_argument("--guest", action="store_true", help="开启校园网访客模式，显示邀请链接")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)

    sub.add_parser("desktop", help="以桌面客户端方式打开（独立窗口，需要 pip install -e \".[desktop]\"）")

    sub.add_parser("mcp", help="作为 MCP 服务运行（stdio）")
    sub.add_parser("mcp-config", help="打印挂载到 dsh / Claude Code / Codex 的配置")

    p = sub.add_parser("assess", help="直接评估图片，不经过大脑，也不看挂载状态")
    p.add_argument("paths", nargs="+", help="图片或文件夹")
    p.add_argument("--cap", action="append", help="只评估某项能力，可重复")
    p.add_argument("--compare", help="与另一张图片进行双图对比（paths 只填图 A）")
    p.add_argument("--region", help="只评估局部区域，格式 x,y,width,height（像素或 0~1 比例）")

    p = sub.add_parser("runs", help="列出最近的评估记录（F16 评估记录）")
    p.add_argument("--limit", type=int, default=20, help="最多显示多少条记录")

    p = sub.add_parser("inspect", help="查看单次评估的完整原始输出、版本与大脑合成记录（F16）")
    p.add_argument("assessment_id", help="评估编号（可从 iqagent runs 获取）")

    sub.add_parser("list", help="查看能力目录、挂载状态和已接入的实现")

    p = sub.add_parser("mount", help="挂载实验室模型")
    p.add_argument("ids", nargs="+", help="模型 id（manifest 里的 id），all 表示全部")
    p = sub.add_parser("unmount", help="取消挂载实验室模型")
    p.add_argument("ids", nargs="+", help="模型 id（manifest 里的 id），all 表示全部")

    p = sub.add_parser("new", help="从模板新建一个能力实现")
    p.add_argument("name", help="实现名，只用小写字母、数字和 -")
    p.add_argument("--capability", required=True, help="对应的能力 id，见 iqagent list")

    p = sub.add_parser("check", help="自查一个能力实现")
    p.add_argument("name", help="实现名（manifest 里的 id）或实现文件夹名")
    p.add_argument("--image", help="用哪张图测试；不填则自动生成一张测试图")

    args = parser.parse_args(argv)
    handler = {
        "chat": cmd_chat, "web": cmd_web, "desktop": cmd_desktop, "mcp": cmd_mcp, "mcp-config": cmd_mcp_config,
        "assess": cmd_assess, "runs": cmd_runs, "inspect": cmd_inspect,
        "list": cmd_list, "mount": cmd_mount, "unmount": cmd_mount, "new": cmd_new, "check": cmd_check,
    }[args.command]
    sys.exit(handler(args) or 0)


# ---------------------------------------------------------------- 对话

def cmd_chat(args) -> int:
    from .agent import Agent
    from .brains import make_brain
    from .hub import Hub

    hub = Hub.from_env()
    if args.offline:
        hub.go_offline()  # 和网页版一致：离线时不调用任何外部接口
    try:
        brain = make_brain(hub.settings, hub.catalog, args.offline)
    except ValueError as error:
        print(error)
        return 1

    streamed = {"any": False}

    def show_event(kind, data):
        if kind == "tool_call":
            shown = ", ".join(f"{k}={v}" for k, v in data["arguments"].items())
            print(f"  ⏺ {data['name']}({shown})")
        elif kind == "tool_result":
            print("  ⎿ 完成" if data["ok"] else f"  ⎿ 出错：{data['error']}")
        elif kind == "text_delta":
            if not streamed["any"]:
                print()
                streamed["any"] = True
            sys.stdout.write(data.get("delta", ""))
            sys.stdout.flush()

    agent = Agent(hub, brain, on_event=show_event)
    mode = "离线演示模式" if args.offline else f"大脑：{hub.settings.llm_model}"
    print(f"IQAgent（{mode}）。直接输入问题，图片可以写路径或拖进终端。/new 新会话，/exit 退出。\n")

    while True:
        try:
            text = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            continue
        if text in ("/exit", "/quit"):
            return 0
        if text == "/new":
            agent = Agent(hub, brain, on_event=show_event)
            print("已开始新会话。\n")
            continue
        text = text.replace("\\ ", " ")  # 拖进终端的路径里，空格会被写成 "\ "
        streamed["any"] = False
        try:
            reply = agent.ask_stream(text, stream_tokens=True)
            if streamed["any"]:
                print("\n")
            else:
                print("\n" + reply + "\n")
        except Exception as error:
            print(f"\n出错了：{type(error).__name__}: {error}\n")


def cmd_web(args) -> int:
    from .web.server import run_server

    return run_server(args.host, args.port, args.offline, guest=args.guest)


def cmd_desktop(args) -> int:
    from .desktop import main as desktop_main

    return desktop_main()


def cmd_mcp(args) -> int:
    from .hub import Hub
    from .mcp_server import serve_stdio

    serve_stdio(Hub.from_env())
    return 0


def cmd_mcp_config(args) -> int:
    """按本机的实际路径生成配置，复制粘贴即可。"""
    python = sys.executable
    print(f"""# ===== dsh =====
# 保存为一个 .yml 文件（例如 iqagent.cordis.yml），启动时加 --patch：
#   dsh web --patch /路径/iqagent.cordis.yml
# 或者把下面的内容合并进 $DSH_HOME/profiles/web/cordis.patch.yml，以后每次启动都会加载。
- insert:
    - id: mcp-iqagent
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: iqagent
        transport: stdio
        command: {python}
        args: ['-m', 'iqagent', 'mcp']
        toolCallTimeoutMs: 600000   # 批量评估可能较慢

# ===== Claude Code =====
# 在项目根目录的 .mcp.json 里写：
{{"mcpServers": {{"iqagent": {{"command": "{python}", "args": ["-m", "iqagent", "mcp"]}}}}}}

# ===== Codex =====
# 在 ~/.codex/config.toml 里写：
[mcp_servers.iqagent]
command = "{python}"
args = ["-m", "iqagent", "mcp"]
""")
    return 0


# ---------------------------------------------------------------- 直接评估

def _parse_region_arg(raw: str):
    parts = [float(x.strip()) for x in raw.split(",")]
    if len(parts) != 4:
        raise ValueError("--region 格式应为 x,y,width,height")
    return {"x": parts[0], "y": parts[1], "width": parts[2], "height": parts[3]}


def cmd_assess(args) -> int:
    from .hub import Hub
    from .report import STATUS_TEXT

    hub = Hub.from_env()
    region = _parse_region_arg(args.region) if args.region else None

    if args.compare:
        if len(args.paths) != 1:
            print("使用 --compare 时，paths 请只传入一张基准图（图 A）")
            return 1
        assessment = hub.compare(args.paths[0], args.compare, args.cap, respect_mounts=False)
        print(f"\n双图对比：{assessment.image_path} vs {assessment.second_image['image_path']}  （评估编号 {assessment.id}）")
        for r in assessment.results:
            if r.status == "ok":
                print(f"  {r.name:<6} {r.explanation}")
            else:
                print(f"  {r.name:<6} {STATUS_TEXT.get(r.status, r.status)}：{r.reason}")
        return 0

    for image in hub.collect_images(args.paths):
        assessment = hub.assess(str(image), args.cap, respect_mounts=False, region=region)
        reg_str = f" [局部 {assessment.region}]" if assessment.region else ""
        print(f"\n{image}{reg_str}  （评估编号 {assessment.id}）")
        for r in assessment.results:
            if r.status == "ok":
                value = f"{r.score}" + (f"（{r.direction}）" if r.direction else "")
                if r.explanation:
                    value += f"  {r.explanation}"
            else:
                value = f"{STATUS_TEXT.get(r.status, r.status)}：{r.reason}"
            print(f"  {r.name:<6} {value}")
        for item in assessment.not_supported:
            print(f"  {item:<6} 暂不支持")
    return 0


# ---------------------------------------------------------------- 评估记录（F16 / F17）

def cmd_runs(args) -> int:
    from .hub import Hub

    hub = Hub.from_env()
    runs = hub.list_runs(limit=args.limit)
    if not runs:
        print("暂无评估记录。")
        return 0

    print(f"最近 {len(runs)} 条评估记录（完整文件位于 {hub.settings.runs_dir}）：\n")
    for r in runs:
        score = f"整体={r['overall_score']}" if r["overall_score"] is not None else f"{r['capability_count']}项"
        syn = "已记报告" if r["has_synthesis"] else "仅工具调用"
        warn = f" ⚠{r['warnings_count']}提示" if r["warnings_count"] else ""
        target = r["image_name"]
        if r["second_image_name"]:
            target += f" vs {r['second_image_name']}"
        print(f"  {r['id']}  [{r['task']:<6}]  {target:<26}  {score:<10}  {syn}{warn}")
    print("\n使用  iqagent inspect <评估编号>  查看原始输出、版本与大脑改写对照。")
    return 0


def cmd_inspect(args) -> int:
    from .hub import Hub

    hub = Hub.from_env()
    try:
        detail = hub.inspect_run(args.assessment_id)
    except KeyError as err:
        print(err)
        return 1

    rec = detail["record"]
    print(f"评估编号：{rec['id']}   任务形式：{rec.get('task', 'single')}   时间：{rec['created_at']}")
    print(f"主图路径：{rec['image_path']} ({rec['width']}x{rec['height']}, {rec['image_format']})")
    print(f"主图哈希：{rec['image_sha256']}")
    if rec.get("second_image"):
        sec = rec["second_image"]
        print(f"对比图 B：{sec['image_path']} ({sec['width']}x{sec['height']})")
    if rec.get("region"):
        print(f"局部区域：{rec['region']}")

    print("\n--- 1. 各能力原始输出与版本记录（F16 / F17） ---")
    for r in rec.get("results", []):
        ver = (
            f"定义 v{r.get('definition_version')} / 规程 v{r.get('procedure_version')} / "
            f"实现 {r.get('implementation') or '—'} v{r.get('implementation_version') or '—'}"
        )
        comp = f" [组合: {r.get('composition')}]" if r.get("composed") else ""
        cost = f" ({r['elapsed_ms']}ms)" if r.get("elapsed_ms") is not None else ""
        print(f"\n  [{r['name']} · {r['capability']}]{comp}{cost}")
        print(f"    版本：{ver}")
        if r["status"] != "ok":
            print(f"    状态：{r['status']} — {r.get('reason')}")
        else:
            if rec.get("task") == "pair":
                print(f"    换算对比：图A={r.get('score_a')} 图B={r.get('score_b')} 差值={r.get('delta')} 结论={r.get('winner')}")
            else:
                dir_str = f"（{r['direction']}）" if r.get("direction") else ""
                print(f"    换算结果：{r.get('score')} / 100{dir_str}")
            print(f"    原始输出：{json.dumps(r.get('raw_output'), ensure_ascii=False)}")

    print("\n--- 2. 发给大脑的脱敏标准视图（F4 不含原始分数） ---")
    print("  " + json.dumps(detail["public_view"], ensure_ascii=False))

    print("\n--- 3. 大脑合成报告与一致性核查（F16 / F8） ---")
    syntheses = rec.get("syntheses") or []
    if not syntheses:
        print("  （本次评估尚未记录大脑生成的报告，可能由 iqagent assess 直接调用）")
    for idx, syn in enumerate(syntheses, 1):
        print(f"\n  [记录 #{idx}] 时间：{syn.get('created_at')}  来源：{syn.get('source')}  大脑：{syn.get('brain_model')}")
        if syn.get("user_prompt"):
            print(f"  用户提问：{syn['user_prompt']}")
        print("  报告原文：")
        for line in (syn.get("report_text") or "").splitlines():
            print(f"    {line}")
        for chk in syn.get("checks") or []:
            mark = "⚠" if chk.get("level") == "warn" else "✓"
            print(f"  {mark} [{chk.get('item')}] {chk.get('message')}")
    return 0


# ---------------------------------------------------------------- 能力目录

def cmd_list(args) -> int:
    from .hub import Hub
    from .implementations import find_duplicates

    hub = Hub.from_env()
    print("能力目录（实验室维护，capabilities/）：")
    for cap in hub.catalog.capabilities.values():
        impls = hub.implementations_for(cap.id)
        chosen = hub.choose(cap.id)
        print(f"\n  {cap.id:<22} {cap.name} × {cap.task_name}  定义 v{cap.version} / 规程 v{cap.procedure_version}")
        if not impls:
            print("    （还没有实现）")
        for impl in impls:
            flags = []
            if impl is chosen:
                flags.append("当前使用")
            if not impl.enabled:
                flags.append("已停用")
            if impl.mock:
                flags.append("mock")
            if impl.is_card:
                is_active = chosen is not None and chosen.id == impl.id
                flags.append("特色模型·" + ("生效中" if is_active else "未生效"))
            print(f"    - {impl.id} v{impl.version}  [{impl.kind}]  {impl.folder.name}/  {' '.join(flags)}")
        for group in find_duplicates(impls):
            names = "、".join(i.id for i in group)
            print(f"    ⚠ {names} 是同类实现，应直接替换：请把旧的设为 enabled: false 或删除")

    orphans = [i for i in hub.implementations if hub.catalog.get(i.capability) is None]
    for impl in orphans:
        print(f"\n  ⚠ {impl.id} 声明的能力 {impl.capability} 不在能力目录里，不会被使用")
    return 0


def cmd_mount(args) -> int:
    from .hub import Hub

    hub = Hub.from_env()
    mounted = args.command == "mount"
    cards = [impl for impl in hub.implementations if impl.is_card]
    if args.ids != ["all"]:
        unknown = [i for i in args.ids if i not in {c.id for c in cards}]
        if unknown:
            print(f"没有这些实验室模型：{'、'.join(unknown)}。可用 iqagent list 查看（标有“特色模型”的）")
            return 1
        cards = [c for c in cards if c.id in args.ids]
    for card in cards:
        hub.set_mounted(card.id, mounted)
        print(f"{'已挂载' if mounted else '已取消挂载'}：{card.name}（{card.id}）")
    return 0


# ---------------------------------------------------------------- 接入

def cmd_new(args) -> int:
    settings = load_settings()
    template = settings.implementations_dir / "_template"
    folder_name = args.name.replace("-", "_")
    target = settings.implementations_dir / folder_name
    if target.exists():
        print(f"{target} 已存在")
        return 1

    from .catalog import Catalog
    catalog = Catalog.load(settings.capabilities_dir)
    if catalog.get(args.capability) is None:
        print(f"能力目录里没有 {args.capability}。现有能力：{', '.join(catalog.capabilities)}")
        print("需要新的能力时，先请实验室在 capabilities/ 里新增定义。")
        return 1

    shutil.copytree(template, target)
    manifest = target / "manifest.yaml"
    text = manifest.read_text(encoding="utf-8")
    text = text.replace("id: my-model ", f"id: {args.name} ", 1)
    text = text.replace("capability: exposure.single ", f"capability: {args.capability} ", 1)
    manifest.write_text(text, encoding="utf-8")
    print(f"已创建 {target}/")
    print("下一步：")
    print(f"  1. 修改 {folder_name}/manifest.yaml（按注释填写；推荐把模型部署在服务器上用 http 方式调用）")
    print(f"  2. 若用 http 方式，直接填好 call.url 即可；若在本地跑，在 {folder_name}/impl.py 里写 evaluate()")
    print(f"  3. 运行 iqagent check {args.name} 自查")
    return 0


def cmd_check(args) -> int:
    from .catalog import Catalog
    from .implementations import TaskInput, load_implementation, load_implementations

    settings = load_settings()
    problems = 0

    def ok(message):
        print(f"  ✓ {message}")

    def fail(message):
        nonlocal problems
        problems += 1
        print(f"  ✗ {message}")

    print(f"自查 {args.name}\n")

    # 1. 找到实现并读取 manifest
    folder = settings.implementations_dir / args.name
    try:
        if (folder / "manifest.yaml").exists():
            impl = load_implementation(folder)
        else:
            matches = [i for i in load_implementations(settings.implementations_dir) if i.id == args.name]
            if not matches:
                print(f"  ✗ 找不到实现 {args.name}（按文件夹名或 manifest 里的 id 查找）")
                return 1
            impl = matches[0]
        ok(f"manifest.yaml 格式正确（{impl.folder.name}/）")
    except Exception as error:
        print(f"  ✗ manifest.yaml 有问题：{error}")
        return 1

    # 2. 对应的能力是否存在
    catalog = Catalog.load(settings.capabilities_dir)
    cap = catalog.get(impl.capability)
    if cap is None:
        fail(f"能力目录里没有 {impl.capability}")
        return 1
    ok(f"对应能力：{cap.id}（{cap.name} × {cap.task_name}）")
    if not impl.enabled:
        print("  ! 这个实现目前是停用状态（enabled: false），不会被使用")

    # 3. 能力需要偏向时，实现是否提供
    if cap.task != "pair" and cap.direction_labels and not impl.output.get("direction"):
        fail(f"能力 {cap.id} 要求输出偏向（{'/'.join(cap.direction_labels)}），但 output 里没有填 direction")

    # 4. 实际跑一次（自动适配单图 / 双图能力）
    image = Path(args.image).expanduser() if args.image else _make_test_image()
    print(f"\n  测试图片：{image}")
    task_in = (
        TaskInput(task="pair", image_path=image, second_image_path=image)
        if cap.task == "pair"
        else TaskInput(task="single", image_path=image)
    )
    try:
        started = time.monotonic()
        raw = impl.run_task(task_in)
        elapsed = time.monotonic() - started
        ok(f"调用成功，用时 {elapsed:.2f} 秒")
        print(f"    原始输出：{json.dumps(raw, ensure_ascii=False)}")
    except Exception as error:
        fail(f"调用失败：{type(error).__name__}: {error}")
        return 1

    try:
        parsed = impl.parse(raw)
        if cap.task == "pair":
            ok(f"解析双图输出：winner={parsed.winner}, score_a={parsed.score_a}, score_b={parsed.score_b}, delta={parsed.delta}")
        else:
            ok(f"换算后的分数：{parsed.score}（0–100）")
    except Exception as error:
        fail(f"读取输出失败：{error}")
        return 1

    if cap.task != "pair" and cap.direction_labels and impl.output.get("direction"):
        if parsed.direction in cap.direction_labels:
            ok(f"偏向：{parsed.direction} → {cap.direction_labels[parsed.direction]}")
        else:
            fail(f"偏向取值 {parsed.direction!r} 不在能力定义的取值 {list(cap.direction_labels)} 里，"
                 f"请在 output.direction_map 里对应")
    if cap.has_explanation:
        if parsed.explanation:
            ok(f"文字解释：{parsed.explanation}")
        else:
            fail("能力要求文字解释，但没有取到（检查 output.explanation）")

    # 5. 一致性：同一张图再跑一次，结果应该相同（F9）
    if impl.parse(impl.run_task(task_in)) == parsed:
        ok("同一输入两次结果一致")
    else:
        fail("同一输入两次结果不一致（需求 F9 要求一致）")

    print("\n全部通过，可以使用了。" if problems == 0 else f"\n有 {problems} 个问题需要处理。")
    return 0 if problems == 0 else 1


def _make_test_image() -> Path:
    """生成一张 640×480 的渐变测试图。"""
    from PIL import Image

    path = Path(tempfile.gettempdir()) / "iqagent-check.png"
    img = Image.new("RGB", (640, 480))
    img.putdata([(x * 255 // 640, y * 255 // 480, 128) for y in range(480) for x in range(640)])
    img.save(path)
    return path
