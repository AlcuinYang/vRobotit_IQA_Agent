"""Optional chat presets. Only static metadata is shared with the client."""

SCENARIOS = (
    dict(id="competitive", label="竞品分析", hint="添加同场景样张，或按「场景__机型.jpg」命名多组样张…"),
    dict(id="screening", label="批量画质质检", hint="添加照片，逐张检查曝光和清晰度，仅标记技术风险…"),
    dict(id="video", label="视频画质监测", unavailable="尚未接入视频、直播流或摄像头。计划按时间窗口分档，标记相对基线的下降、恢复与持续区间。当前不支持连续监测、告警或定时报告。可取消场景后上传关键帧。"),
    dict(id="realtime", label="实时评估", unavailable="尚未接入桌面采集或设备 SDK，缺少经延迟验证的实时模型。目标是及时标记取景中的局部问题。当前不支持实时反馈或自动调参。可取消场景后手动对比调整前后的截图。"),
)

POLICIES = {
    "competitive": (
        ("compare_images", "analyze_regions", "assess_image"),
        "竞品分析，优先保证可比性。默认评曝光、清晰度、色彩和对比度，噪声没有工具时明确说明。两张同场景样张优先 compare_images，按属性对比，按需复核局部。"
        "多机型、多版本先核对样张对应关系，标记缺失组。不可将批量均分当作机型排名，不假设已配准。",
    ),
    "screening": (
        ("assess_batch", "assess_image", "analyze_regions"),
        "质量缺陷筛查。未指定指标时只查 exposure.single 和 clarity.single。逐张独立评估，"
        "两张图默认分别调用 assess_image，不做双图比较。批量任务仍需确认范围。仅指出技术风险及复核依据，"
        "仅报告实测技术风险和缺测项。整图低分不能证明主体失焦或照片不可用。不得据此建议保留、淘汰、删除或修复，不评价审美、照片价值或修复潜力。",
    ),
}


def scenario_error(scenario_id):
    if scenario_id is None:
        return None
    for entry in SCENARIOS:
        if scenario_id == entry["id"]:
            return entry.get("unavailable")
    return "未知评测场景，请取消后重试。"


def route_turn(scenario_id, messages, tools):
    """Apply soft priorities to this turn only. Keep all tools for explicit overrides."""
    if scenario_id is None:
        return messages, tools
    preferred, policy = POLICIES[scenario_id]
    priority = {name: i for i, name in enumerate(preferred)}
    ordered = sorted(tools, key=lambda t: priority.get(t["function"]["name"], len(priority)))
    system = dict(messages[0])
    system["content"] += (
        "\n本轮场景预设（覆盖一般默认策略，用户明确要求优先，保留批量确认和能力限制）：" + policy
        + "仅做质量评估与解释。不执行调参，不声称已监测视频或实时流。"
    )
    return [system, *messages[1:]], ordered


def scenario_rows(hub, events):
    """Project completed tool results into lightweight rows, never rerun inference."""
    rows = []
    seen = set()
    for event in events:
        if event.get("kind") != "tool_result" or not event.get("ok"):
            continue
        output = event["output"]
        if event["name"] == "assess_batch":
            ids = output["assessment_ids"]
            for failure in output.get("errors", []):
                rows.append({"path": failure["image"], "scores": [], "error": "图片评估失败"})
        elif event["name"] in ("compare_images", "assess_image") and not output.get("region"):
            ids = [output["assessment_id"]]
        else:
            continue
        for aid in ids:
            if aid in seen:
                continue
            seen.add(aid)
            record = hub.get(aid)
            pair = record.task == "pair"
            paths = [record.image_path]
            if pair:
                paths.append(record.second_image["image_path"])
            for side, path in zip(("a", "b"), paths):
                scores = []
                for result in record.results:
                    score = getattr(result, "score_" + side) if pair else result.score
                    direction = getattr(result, "direction_" + side) if pair else result.direction
                    scores.append(dict(name=result.name, key=result.capability.split(".")[0],
                                       score=score if result.status == "ok" else None,
                                       direction=direction, mock=result.mock,
                                       source=(result.implementation, result.implementation_version)))
                rows.append({"path": path, "scores": scores, "id": aid})
    return rows
