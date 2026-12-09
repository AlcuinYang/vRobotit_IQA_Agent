"""大脑：根据对话决定调用哪些工具、怎么回复用户。

- LLMBrain：真正的大脑，调用 OpenAI 兼容接口（默认 DeepSeek），需要 API key。
- OfflineBrain：离线演示用的规则大脑，不需要 API key。只会按关键词处理几种固定说法，
  用于没有 key 时演示整个流程，以及自动化测试。它不是产品的一部分。

两种大脑的接口相同：complete(messages, tools) 返回一条 assistant 消息（OpenAI 消息格式）。
"""

import json
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from .catalog import Catalog


class Brain:
    def complete(self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]]) -> Dict[str, Any]:
        raise NotImplementedError


# ====================================================================
# 真正的大脑：OpenAI 兼容接口
# ====================================================================

class LLMBrain(Brain):
    def __init__(self, api_key: str, base_url: str, model: str):
        from openai import OpenAI  # 只有用到时才导入

        if not api_key:
            raise ValueError("没有设置大脑的 API key。请设置环境变量 DEEPSEEK_API_KEY（或 IQAGENT_LLM_API_KEY），"
                             "或者加 --offline 使用离线演示模式。")
        self.client = OpenAI(api_key=api_key, base_url=base_url)
        self.model = model

    def complete(self, messages, tools):
        response = self.client.chat.completions.create(model=self.model, messages=messages, tools=tools)
        message = response.choices[0].message
        reply: Dict[str, Any] = {"role": "assistant", "content": message.content or ""}
        if message.tool_calls:
            reply["tool_calls"] = [
                {"id": c.id, "type": "function",
                 "function": {"name": c.function.name, "arguments": c.function.arguments}}
                for c in message.tool_calls
            ]
        return reply


# ====================================================================
# 离线演示大脑：按关键词处理固定的几种说法
# ====================================================================

IMAGE_PATH_PATTERN = re.compile(r"[^\s'\"，。、；：（）()]+\.(?:jpe?g|png|bmp|tiff?|webp)", re.IGNORECASE)
# 目录里没有、但用户常问的方面（F3）
UNSUPPORTED_WORDS = ["噪声", "噪点", "模糊", "清晰度", "锐度", "压缩", "伪影", "美学", "构图"]


def _level(score: int) -> str:
    if score >= 80:
        return "好"
    if score >= 60:
        return "中等"
    return "偏低"


class OfflineBrain(Brain):
    def __init__(self, catalog: Catalog):
        self.catalog = catalog

    # ---------- 入口 ----------

    def complete(self, messages, tools):
        last = messages[-1]
        if last["role"] == "tool":
            return self._reply_from_tool_results(messages)
        return self._decide(messages, last["content"])

    # ---------- 读懂用户的话 ----------

    def _decide(self, messages, text: str) -> Dict[str, Any]:
        paths = self._find_paths(text)
        last_id = self._last_assessment_id(messages)

        fmt = _find_format(text)
        asked_format = "哪种格式" in self._last_assistant_text(messages)
        if last_id and ("导出" in text or (asked_format and fmt)):
            if not fmt:  # 格式由用户选，没说就问一次
                return _text("导出成哪种格式？可选 PDF、Word、HTML、Markdown，直接回复格式即可（默认 PDF）。")
            report_text = self._last_report_text(messages)
            return _call("export_report", {"assessment_id": last_id, "report_text": report_text, "format": fmt})

        capabilities = self._find_capabilities(text)
        unsupported = [w for w in UNSUPPORTED_WORDS if w in text]

        if not paths and last_id and not capabilities and not unsupported:
            return _call("get_assessment", {"assessment_id": last_id})

        if not paths:
            paths = self._earlier_paths(messages)

        if unsupported and not capabilities:
            names = "、".join(c.name for c in self.catalog.capabilities.values())
            return _text(f"目前还不支持{unsupported[0]}的评估，无法对这一项给出判断。目前能评估的项目有：{names}。")

        if not paths:
            return _text("好的，请上传要评估的图片，或者直接给出图片路径。")

        if len(paths) > 1 or Path(paths[0]).expanduser().is_dir():
            if "确认" in text:
                return _call("assess_batch", {"paths": paths, "capabilities": capabilities or None})
            return _text(f"这次要评估 {len(paths)} 个路径下的图片，耗时可能较长。"
                         f"评估范围：{'、'.join(paths)}；评估项目：{'、'.join(capabilities) or '全部默认项'}。"
                         f"回复“确认”开始。")

        return _call("assess_image", {"image_path": paths[0], "capabilities": capabilities or None})

    def _find_paths(self, text: str) -> List[str]:
        paths = IMAGE_PATH_PATTERN.findall(text)
        for token in re.split(r"[\s，。；]+", text):
            token = token.strip("'\"[]")
            if token and ("/" in token or token.startswith("~")) and Path(token).expanduser().is_dir():
                paths.append(token)
        return paths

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
    def _last_assessment_id(messages) -> Optional[str]:
        for message in reversed(messages):
            if message["role"] == "tool":
                data = json.loads(message["content"])
                if "assessment_id" in data:
                    return data["assessment_id"]
        return None

    @staticmethod
    def _last_report_text(messages) -> str:
        """最近一次带分数表的回复，去掉分数表（导出的文件里会单独生成分数表）。"""
        for message in reversed(messages):
            content = message.get("content") or ""
            if message["role"] == "assistant" and content.startswith("|"):
                return "\n".join(line for line in content.splitlines() if not line.startswith("|"))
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
        if "results" in data:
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
            missing.append(f"{r['name']}本次没有结果（{r.get('reason', '')}）")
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


def _batch_text(data: Dict[str, Any]) -> str:
    lines = [f"共 {data['image_count']} 张图，完成 {data['assessed']} 张。结果表：{data['csv']}"]
    for item in data["summary"]:
        lowest = item["lowest"][0]
        lines.append(f"- {item['name']}：平均 {item['average']}，最低 {lowest['score']}（{Path(lowest['image']).name}）")
    for error in data["errors"]:
        lines.append(f"- 未完成：{error['image']}（{error['reason']}）")
    return "\n".join(lines)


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
