"""大脑：根据对话决定调用哪些工具、怎么回复用户，支持同步与流式（SSE）两种输出模式。

- LLMBrain：真正的大脑，调用 OpenAI 兼容接口（默认 DeepSeek），支持 stream=True 逐字流式生成。
- OfflineBrain：离线演示用的规则大脑，不需要 API key。支持单图、局部区域、双图对比、批量确认、
  追问解读与四格式报告导出，用于没有 key 时演示完整流程及自动化测试。

两种大脑的接口完全一致：
- complete(messages, tools) -> assistant message dict
- complete_stream(messages, tools, on_text_delta) -> assistant message dict
"""

import json
import re
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .catalog import Catalog

TextDeltaCallback = Callable[[str], None]


class Brain:
    model_name: str = "brain"

    def complete(self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]]) -> Dict[str, Any]:
        raise NotImplementedError

    def complete_stream(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        on_text_delta: Optional[TextDeltaCallback] = None,
    ) -> Dict[str, Any]:
        """流式生成回复。子类未覆盖时默认调用 complete() 并一次性推送全文。"""
        reply = self.complete(messages, tools)
        content = reply.get("content") or ""
        if content and on_text_delta is not None and not reply.get("tool_calls"):
            on_text_delta(content)
        return reply


# ====================================================================
# 真正的大脑：OpenAI 兼容接口（支持流式输出与工具调用分片拼接）
# ====================================================================

class LLMBrain(Brain):
    def __init__(self, api_key: str, base_url: str, model: str):
        from openai import OpenAI  # 只有用到时才导入

        if not api_key:
            raise ValueError("没有设置大脑的 API key。请设置环境变量 DEEPSEEK_API_KEY（或 IQAGENT_LLM_API_KEY），"
                             "或者加 --offline 使用离线演示模式。")
        self.client = OpenAI(api_key=api_key, base_url=base_url)
        self.model = model
        self.model_name = model

    def complete(self, messages, tools):
        kwargs: Dict[str, Any] = {"model": self.model, "messages": messages}
        if tools:
            kwargs["tools"] = tools
        response = self.client.chat.completions.create(**kwargs)
        message = response.choices[0].message
        reply: Dict[str, Any] = {"role": "assistant", "content": message.content or ""}
        if message.tool_calls:
            reply["tool_calls"] = [
                {"id": c.id, "type": "function",
                 "function": {"name": c.function.name, "arguments": c.function.arguments}}
                for c in message.tool_calls
            ]
        return reply

    def complete_stream(self, messages, tools, on_text_delta=None):
        try:
            kwargs: Dict[str, Any] = {"model": self.model, "messages": messages, "stream": True}
            if tools:
                kwargs["tools"] = tools
            stream = self.client.chat.completions.create(**kwargs)
        except Exception:
            # 个别兼容网关或伪测试端点若未实现 SSE 流，平滑回退同步调用
            return super().complete_stream(messages, tools, on_text_delta=on_text_delta)

        content_parts: List[str] = []
        tool_calls_by_idx: Dict[int, Dict[str, Any]] = {}

        try:
            for chunk in stream:
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                if delta is None:
                    continue

                piece = getattr(delta, "content", None)
                if piece:
                    content_parts.append(piece)
                    if on_text_delta is not None:
                        on_text_delta(piece)

                tc_deltas = getattr(delta, "tool_calls", None) or []
                for tc in tc_deltas:
                    idx = getattr(tc, "index", 0) or 0
                    entry = tool_calls_by_idx.setdefault(
                        idx,
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if getattr(tc, "id", None):
                        entry["id"] = tc.id
                    fn = getattr(tc, "function", None)
                    if fn is not None:
                        if getattr(fn, "name", None):
                            entry["function"]["name"] += fn.name
                        if getattr(fn, "arguments", None):
                            entry["function"]["arguments"] += fn.arguments
        except Exception:
            if not content_parts and not tool_calls_by_idx:
                return super().complete_stream(messages, tools, on_text_delta=on_text_delta)
            raise

        reply: Dict[str, Any] = {"role": "assistant", "content": "".join(content_parts)}
        if tool_calls_by_idx:
            ordered = []
            for idx in sorted(tool_calls_by_idx):
                item = tool_calls_by_idx[idx]
                if not item["id"]:
                    item["id"] = f"call_{uuid.uuid4().hex[:8]}"
                ordered.append(item)
            reply["tool_calls"] = ordered
        return reply


# ====================================================================
# 离线演示大脑：按关键词处理单图、局部、双图对比、追问、批量确认与导出
# ====================================================================

IMAGE_PATH_PATTERN = re.compile(r"[^\s'\"，。、；：（）()]+\.(?:jpe?g|png|bmp|tiff?|webp)", re.IGNORECASE)
UPLOADED_TAG_PATTERN = re.compile(r"\[已上传图片:\s*([^\]]+)\]")
REGION_TAG_PATTERN = re.compile(
    r"\[局部区域:\s*x=([\d.]+)\s*,\s*y=([\d.]+)\s*,\s*(?:width|w)=([\d.]+)\s*,\s*(?:height|h)=([\d.]+)\s*\]",
    re.IGNORECASE,
)
FOLLOWUP_WORDS = ["为什么", "原因", "详细", "解读", "怎么看", "情况"]
COMPARE_WORDS = ["对比", "比较", "哪张", "哪个好", "差别", "差异", "这两张", "前后", "vs", "VS"]
REGION_ANALYZE_WORDS = ["区域级", "哪些区域", "哪里过曝", "哪里欠曝", "哪里亮", "哪里暗", "过曝区域", "欠曝区域", "分区域"]
# 目录里没有、但用户常问的方面（F3）
UNSUPPORTED_WORDS = ["噪声", "噪点", "压缩", "伪影", "美学", "构图"]


def _level(score: int) -> str:
    if score >= 80:
        return "好"
    if score >= 60:
        return "中等"
    return "偏低"


class OfflineBrain(Brain):
    model_name = "offline-demo"

    def __init__(self, catalog: Catalog, *, scenario_id: Optional[str] = None):
        self.scenario_id = scenario_id
        self.catalog = catalog

    def complete(self, messages, tools):
        last = messages[-1]
        if last["role"] == "tool":
            return self._reply_from_tool_results(messages)
        return self._decide(messages, last["content"])

    def complete_stream(self, messages, tools, on_text_delta=None):
        reply = self.complete(messages, tools)
        content = reply.get("content") or ""
        if content and on_text_delta is not None and not reply.get("tool_calls"):
            # 按行/句切分推送，让离线模式在网页上也具备自然的流式渲染体验
            step = 18
            for i in range(0, len(content), step):
                on_text_delta(content[i:i + step])
        return reply

    # ---------- 读懂用户的话 ----------

    def _decide(self, messages, text: str) -> Dict[str, Any]:
        paths = self._find_paths(text)
        region = self._find_region(text)
        last_id = self._last_assessment_id(messages)

        if self.scenario_id == "screening" and any(
            word in text for word in ("值得保留", "该删", "帮我删", "哪张好看", "哪张更好看", "审美打分", "能否修复", "能救", "能不能救")
        ):
            return _text("批量画质质检仅检查技术风险。整图分数无法判断照片的保留价值或修复潜力。可以逐张检查曝光和清晰度。")

        if self.scenario_id == "screening" and "人脸" in text and any(
            word in text for word in ("模糊", "失焦", "虚化", "清晰")
        ):
            return _text("离线质检未接入人脸清晰度检测，不能用整图分数排除背景虚化。请先逐张放大核对人脸。")

        fmt = _find_format(text)
        asked_format = "哪种格式" in self._last_assistant_text(messages)
        if last_id and ("导出" in text or (asked_format and fmt)):
            if not fmt:  # 格式由用户选，没说就问一次
                return _text("导出成哪种格式？可选 PDF、Word、HTML、Markdown，直接回复格式即可（默认 PDF）。")
            report_text = self._last_report_text(messages)
            return _call("export_report", {"assessment_id": last_id, "report_text": report_text, "format": fmt})

        capabilities = self._find_capabilities(text)
        unsupported = [w for w in UNSUPPORTED_WORDS if w in text]
        last_data = self._last_assessment_data(messages)
        evaluated_ids = {r.get("capability") for r in (last_data or {}).get("results", [])}
        wants_full = ("全面" in text or "全部" in text) and len(evaluated_ids) < len(self.catalog.general_set())

        # A new batch confirmation must not reopen an older assessment.
        pending_batch = self._last_assistant_text(messages).endswith("回复“确认”开始。")
        confirmed = "确认" in text if not self.scenario_id else (
            pending_batch and not paths and re.fullmatch(r"确认(?:开始)?[。！! ]*", text.strip()) is not None
        )
        if self.scenario_id and confirmed:
            previous = next((m["content"] for m in reversed(messages[:-1]) if m["role"] == "user"), "")
            capabilities = self._find_capabilities(previous)
            text = previous
        elif not paths and not region and last_id and not unsupported and not wants_full:
            is_followup = any(w in text for w in FOLLOWUP_WORDS)
            if not capabilities or (is_followup and set(capabilities).issubset(evaluated_ids)):
                return _call("get_assessment", {"assessment_id": last_id})

        if not paths:
            paths = self._earlier_paths(messages)

        if unsupported and not capabilities:
            names = "、".join(c.name for c in self.catalog.capabilities.values())
            return _text(f"目前还不支持{unsupported[0]}的评估，无法对这一项给出判断。目前能评估的项目有：{names}。")

        if not paths:
            return _text("好的，请上传要评估的图片，或者直接给出图片路径。")

        query = UPLOADED_TAG_PATTERN.sub("", text)
        if self.scenario_id and len(paths) > 1:
            selected = re.search(r"只(?:看|评估|评|查|分析)第([一二三四五六七八九])张", query)
            if selected:
                index = "一二三四五六七八九".index(selected[1])
                if index >= len(paths):
                    return _text("没有对应的图片，请确认要评估第几张。")
                paths = [paths[index]]
        screening = self.scenario_id == "screening" and not any(
            word in query for word in ("比较", "对比", "哪张更", "哪个好", "差异", "差别")
        )
        if (self.scenario_id == "competitive" and len(paths) >= 2 and not capabilities
                and not any(w in query for w in ("全面", "全部", "全项"))):
            capabilities = ["exposure.single", "clarity.single", "color.single", "contrast.single"]
        if screening and not region and not capabilities and not any(
            word in query for word in [*REGION_ANALYZE_WORDS, "全面", "全部", "全项"]
        ):
            capabilities = ["exposure.single", "clarity.single"]

        # 恰有两张图片文件且非文件夹：默认按双图对比处理（除非用户明确说“批量”）
        if (
            not screening
            and len(paths) == 2
            and not Path(paths[0]).expanduser().is_dir()
            and not Path(paths[1]).expanduser().is_dir()
            and "批量" not in text
            and not confirmed
        ):
            if any(w in text for w in COMPARE_WORDS) or "分别" not in text:
                return _call("compare_images", {
                    "image_a": paths[0],
                    "image_b": paths[1],
                    "capabilities": capabilities or None,
                })

        if len(paths) > 1 or Path(paths[0]).expanduser().is_dir():
            if confirmed:
                return _call("assess_batch", {"paths": paths, "capabilities": capabilities or None})
            note = ""
            if self.scenario_id == "competitive":
                note = "多图将逐张评分。请在结果卡核对场景和机型后查看排名。"
            return _text(note + f"这次要评估 {len(paths)} 个路径下的图片，耗时可能较长。"
                         f"评估范围：{'、'.join(paths)}；评估项目：{'、'.join(capabilities) or '全部默认项'}。"
                         f"回复“确认”开始。")

        if not region and any(w in text for w in REGION_ANALYZE_WORDS):
            return _call("analyze_regions", {
                "image_path": paths[0],
                "capabilities": capabilities or ["exposure.single"],
            })

        return _call("assess_image", {
            "image_path": paths[0],
            "capabilities": capabilities or None,
            "region": region,
        })

    def _find_paths(self, text: str) -> List[str]:
        tagged = [p.strip() for p in UPLOADED_TAG_PATTERN.findall(text) if p.strip()]
        cleaned = UPLOADED_TAG_PATTERN.sub(" ", text)
        cleaned = REGION_TAG_PATTERN.sub(" ", cleaned)
        paths = tagged + [p for p in IMAGE_PATH_PATTERN.findall(cleaned) if p not in tagged]
        for token in re.split(r"[\s，。；]+", cleaned):
            token = token.strip("'\"[]")
            if token and ("/" in token or token.startswith("~")) and Path(token).expanduser().is_dir():
                paths.append(token)
        return paths

    @staticmethod
    def _find_region(text: str) -> Optional[Dict[str, float]]:
        m = REGION_TAG_PATTERN.search(text)
        if not m:
            return None
        vals = [float(m.group(i)) for i in range(1, 5)]
        return {"x": vals[0], "y": vals[1], "width": vals[2], "height": vals[3]}

    def _find_capabilities(self, text: str) -> List[str]:
        found: List[str] = []
        for cap in self.catalog.capabilities.values():
            if cap.id == "overall.single":
                continue  # “画质”“质量”这类词表示笼统评估，不当作点名
            if any(word in text for word in [cap.name] + cap.aliases):
                found.append(cap.id)
        for phrase, ids in self.catalog.glossary.items():
            if phrase in text:
                found.extend(i for i in ids if i not in found)
        return found

    def _earlier_paths(self, messages) -> List[str]:
        for message in reversed(messages[:-1]):
            if message["role"] == "user":
                paths = self._find_paths(message["content"])
                if paths:
                    return paths
        return []

    @staticmethod
    def _last_assessment_data(messages) -> Optional[Dict[str, Any]]:
        for message in reversed(messages):
            if message["role"] == "tool":
                data = json.loads(message["content"])
                if "assessment_id" in data and "results" in data:
                    return data
        return None

    @staticmethod
    def _last_assessment_id(messages) -> Optional[str]:
        data = OfflineBrain._last_assessment_data(messages)
        return data["assessment_id"] if data else None

    @staticmethod
    def _last_report_text(messages) -> str:
        """最近一次带分数表的回复，去掉分数表（导出的文件里会单独生成分数表）。"""
        for message in reversed(messages):
            content = message.get("content") or ""
            if message["role"] == "assistant" and "|" in content:
                return "\n".join(line for line in content.splitlines() if not line.strip().startswith("|")).strip()
        return ""

    @staticmethod
    def _last_assistant_text(messages) -> str:
        for message in reversed(messages):
            if message["role"] == "assistant" and message.get("content"):
                return message["content"]
        return ""

    # ---------- 根据工具结果写回复 ----------

    def _reply_from_tool_results(self, messages) -> Dict[str, Any]:
        data = json.loads(messages[-1]["content"])
        if "error" in data:
            return _text(f"评估没有完成：{data['error']}")
        if "path" in data:
            return _text(f"报告已导出：{data['path']}")
        if "csv" in data:
            return _text(_batch_text(data))
        if data.get("task") == "regions" and "regions" in data:
            return _text(_regions_text(data))
        if "results" in data:
            tool_name = ""
            if len(messages) >= 2:
                calls = messages[-2].get("tool_calls") or []
                if calls:
                    tool_name = calls[0].get("function", {}).get("name", "")
            if tool_name == "get_assessment":
                user_text = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
                return _text(_followup_text(data, self._find_capabilities(user_text), user_text))
            if data.get("task") == "pair":
                return _text(self._glossary_note(messages) + _pair_assessment_text(data))
            return _text(self._glossary_note(messages) + _assessment_text(data))
        return _text(json.dumps(data, ensure_ascii=False))

    def _glossary_note(self, messages) -> str:
        """用户用了口语说法时，说明它对应哪些项目（F23）。"""
        user_text = next(m["content"] for m in reversed(messages) if m["role"] == "user")
        notes = []
        for phrase, ids in self.catalog.glossary.items():
            if phrase in user_text:
                names = "、".join(self.catalog.get(i).name for i in ids if self.catalog.get(i))
                notes.append(f"“{phrase}”通常和{names}有关，以下是这几项的结果。")
        return "".join(notes) + "\n\n" if notes else ""


def _assessment_text(data: Dict[str, Any]) -> str:
    rows = ["| 项目 | 分数 |", "|---|---|"]
    good, bad, leaned, missing, explanation = [], [], [], [], ""
    for r in data["results"]:
        if r["status"] == "not_mounted":
            rows.append(f"| {r['name']} | 未挂载 |")
            missing.append(r["reason"] + "。")
            continue
        if r["status"] != "ok":
            rows.append(f"| {r['name']} | 本次没有结果 |")
            missing.append(f"{r['name']}本次没有结果（{r.get('reason', '')}）。")
            continue
        value = f"{r['score']}" + (f"（{r['direction']}）" if r.get("direction") else "")
        rows.append(f"| {r['name']} | {value} |")
        if r.get("explanation"):
            explanation = r["explanation"]
        if r["name"] == "整体质量":
            continue
        direction = r.get("direction") or ""
        leaning = direction and "正常" not in direction and "无明显" not in direction
        if r["score"] < 60:
            bad.append(r["name"] + (direction if leaning else ""))
        elif leaning:
            leaned.append(f"{r['name']}{direction}（{r['score']} 分，{_level(r['score'])}）")
        else:
            good.append(r["name"])

    sentences = []
    if data.get("task") == "region" and data.get("region"):
        reg = data["region"]
        sentences.append(f"本次针对局部区域（x={reg['x']}, y={reg['y']}, {reg['width']}×{reg['height']}）进行评估。")
    overall = next((r for r in data["results"] if r["name"] == "整体质量" and r["status"] == "ok"), None)
    if overall:
        sentences.append(f"这张图整体质量{_level(overall['score'])}。{explanation}")
    if bad:
        sentences.append(f"分项来看，{'、'.join(bad)}，得分偏低，是主要的扣分项。")
    if leaned:
        sentences.append(f"{'、'.join(leaned)}。")
    if good:
        sentences.append(f"{'、'.join(good)}表现正常。")
    sentences += missing
    if data.get("not_supported"):
        sentences.append(f"目前还不支持{'、'.join(data['not_supported'])}的评估。")
    if data.get("note"):
        sentences.append(f"（注：{data['note']}）")
    sentences.append(f"\n评估编号 {data['assessment_id']}。可以单独问我某一项，或者说“导出报告”。")
    return "\n".join(rows) + "\n\n" + "".join(sentences)


def _pair_assessment_text(data: Dict[str, Any]) -> str:
    name_a = Path(data.get("image", "图A")).name
    name_b = Path(data.get("image_b", "图B")).name
    rows = [f"| 项目 | 图 A ({name_a}) | 图 B ({name_b}) | 对比结论 |", "|---|---|---|---|"]
    better_a, better_b, ties, missing = [], [], [], []

    for r in data["results"]:
        if r["status"] != "ok":
            rows.append(f"| {r['name']} | — | — | {r.get('reason', '本次没有结果')} |")
            missing.append(f"{r['name']}本次未取得对比结果（{r.get('reason', '')}）。")
            continue
        sa = f"{r['score_a']}" + (f"（{r['direction_a']}）" if r.get("direction_a") else "")
        sb = f"{r['score_b']}" + (f"（{r['direction_b']}）" if r.get("direction_b") else "")
        delta = r.get("delta", 0)
        winner = r.get("winner", "tie")
        if winner == "b":
            verdict = f"图 B 占优 ({delta:+d})"
            better_b.append(f"{r['name']}（{delta:+d} 分）")
        elif winner == "a":
            verdict = f"图 A 占优 ({delta:+d})"
            better_a.append(f"{r['name']}（{delta:+d} 分）")
        else:
            verdict = f"表现接近 ({delta:+d})"
            ties.append(r["name"])
        rows.append(f"| {r['name']} | {sa} | {sb} | {verdict} |")

    sentences = [f"已按双图对比评估图 A（{name_a}）与图 B（{name_b}）。"]
    if better_b:
        sentences.append(f"图 B 在{'、'.join(better_b)}方面表现更优。")
    if better_a:
        sentences.append(f"图 A 在{'、'.join(better_a)}方面表现更优。")
    if ties:
        sentences.append(f"两图在{'、'.join(ties)}方面表现接近，无显著差异。")
    sentences += missing
    if data.get("not_supported"):
        sentences.append(f"目前还不支持{'、'.join(data['not_supported'])}的对比评估。")
    if data.get("note"):
        sentences.append(f"（注：{data['note']}）")
    sentences.append(f"\n评估编号 {data['assessment_id']}。可以继续追问具体差异，或者说“导出报告”。")
    return "\n".join(rows) + "\n\n" + "".join(sentences)


def _followup_text(data: Dict[str, Any], cap_ids: List[str], user_text: str) -> str:
    """基于已有评估结果回答追问，不重新评估（F22 / U8）。"""
    results = data.get("results") or []
    target_objects = {cid.split(".")[0] for cid in cap_ids}
    targets = [r for r in results if r.get("capability", "").split(".")[0] in target_objects] if target_objects else results

    if data.get("task") == "pair":
        parts = []
        for r in targets:
            if r.get("status") != "ok":
                parts.append(f"- **{r['name']}**：本次未取得对比结果（{r.get('reason', '')}）。")
            else:
                parts.append(f"- **{r['name']}**：{r.get('explanation', '')}")
        return "基于刚才的双图对比记录（不重复计分）：\n\n" + "\n".join(parts)

    overall = next((r for r in results if r.get("capability") == "overall.single" and r.get("status") == "ok"), None)
    parts: List[str] = []
    for r in targets:
        if r.get("status") != "ok":
            parts.append(f"**{r['name']}**本次未取得有效分数（{r.get('reason', r.get('status'))}）。")
            continue
        score = r["score"]
        lvl = _level(score)
        direction = f"，偏向为**{r['direction']}**" if r.get("direction") else ""
        detail = f"（{r['explanation']}）" if r.get("explanation") else ""
        if score < 60:
            verdict = "处于偏低区间（60 分以下），是当前画面的主要短板"
        elif score < 80:
            verdict = "处于中等区间（60–79 分），整体尚可但仍有余量"
        else:
            verdict = "处于良好区间（80 分以上），表现稳定"
        parts.append(f"- **{r['name']}**：**{score} 分**（{lvl}{direction}）——{verdict}。{detail}")

    if overall and overall.get("explanation") and not any(r.get("capability") == "overall.single" for r in targets):
        parts.append(f"\n结合整体质量评估的观察：{overall['explanation']}")
    return "基于刚才的评估记录（不重复计分）：\n\n" + "\n".join(parts)


def _batch_text(data: Dict[str, Any]) -> str:
    lines = [f"共 {data['image_count']} 张图，完成 {data['assessed']} 张（批次编号 {data.get('batch_id', '—')}）。结果表：{data['csv']}"]
    for item in data["summary"]:
        lowest = item["lowest"][0]
        lines.append(f"- {item['name']}：平均 {item['average']}，最低 {lowest['score']}（{Path(lowest['image']).name}）")
    for error in data["errors"]:
        lines.append(f"- 未完成：{error['image']}（{error['reason']}）")
    return "\n".join(lines)


def _regions_text(data: Dict[str, Any]) -> str:
    regions = data.get("regions") or []
    if not regions:
        text = data.get("summary") or "未检测到明显的过曝或欠曝集中区域，画面整体亮度分布较均匀。"
        if data.get("note"):
            text += f"\n（注：{data['note']}）"
        return text
    rows = ["| 区域 | 类型与位置 | 面积占比 | 评估结果 |", "|---|---|---|---|"]
    issue_names = {"overexposed": "过曝", "underexposed": "欠曝", "semantic": "语义目标"}
    summaries = []
    for reg in regions:
        scores = []
        for r in reg.get("results") or []:
            if r.get("status") == "ok":
                s = f"{r['name']} {r['score']}" + (f"（{r['direction']}）" if r.get("direction") else "")
                scores.append(s)
            else:
                scores.append(f"{r['name']} 未取得结果")
        score_str = "；".join(scores) or "—"
        rows.append(f"| {reg['id']} | {reg['label']} | {reg.get('area_pct', 0)}% | {score_str} |")
        summaries.append(f"{reg['id']}（{reg['label']}，{issue_names.get(reg.get('issue'), '局部')}，占比 {reg.get('area_pct', 0)}%）：{score_str}")
    text = "\n".join(rows) + "\n\n区域级评估完成：" + "；".join(summaries) + "。"
    scope_notes = [f"{reg['id']}：{reg['scope_note']}" for reg in regions if reg.get("scope_note")]
    if scope_notes:
        text += "\n\n评估范围：" + "；".join(scope_notes) + "。"
    if data.get("note"):
        text += f"\n（注：{data['note']}）"
    return text


def _find_format(text: str) -> Optional[str]:
    lowered = text.lower()
    for words, fmt in [(["pdf"], "pdf"), (["word", "docx", "doc"], "docx"),
                       (["markdown", "md"], "md"), (["html", "网页"], "html")]:
        if any(w in lowered for w in words):
            return fmt
    return None


def _call(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    arguments = {k: v for k, v in arguments.items() if v is not None}
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": f"call_{uuid.uuid4().hex[:8]}", "type": "function",
                        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}],
    }


def _text(content: str) -> Dict[str, Any]:
    return {"role": "assistant", "content": content}


def make_brain(settings, catalog: Catalog, offline: bool) -> Brain:
    if offline:
        return OfflineBrain(catalog)
    return LLMBrain(settings.llm_api_key, settings.llm_base_url, settings.llm_model)
