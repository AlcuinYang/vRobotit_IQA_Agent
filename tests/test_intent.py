"""需求理解（Intent）模块单元测试。

覆盖三步流水线（确定性预解析 → 共享基础模型结构化抽取/降级 → 程序校验与最小追问），
以及验收清单中的六类典型提问与边界场景。
"""

import json
from pathlib import Path
from typing import Any, Dict, List

from PIL import Image
import pytest

from iqagent.agent import Agent
from iqagent.brains import Brain, OfflineBrain
from iqagent.intent import (
    IntentParser,
    TaskSpec,
    extract_task_spec_draft,
    parse_intent,
    preparse_input,
    validate_and_finalize,
)


class _StubBrain(Brain):
    """用于测试第二步 LLM 抽取与第三步校验的桩大脑。"""

    model_name = "stub-llm"

    def __init__(self, reply: Dict[str, Any] = None, *, error: Exception = None):
        self._reply = reply or {"role": "assistant", "content": "{}"}
        self._error = error
        self.seen_messages: List[List[Dict[str, Any]]] = []
        self.seen_tools: List[List[Dict[str, Any]]] = []

    def complete(self, messages, tools):
        self.seen_messages.append(messages)
        self.seen_tools.append(tools)
        if self._error is not None:
            raise self._error
        return self._reply


def _make_session_messages(image_path: str, assessment_id: str = "20261221-150000-abc123") -> List[Dict[str, Any]]:
    """构造包含一次整图评估历史记录的会话消息列表。"""
    tool_output = {
        "assessment_id": assessment_id,
        "image": image_path,
        "size": "320x240",
        "results": [
            {"capability": "overall.single", "name": "整体质量", "status": "ok", "score": 68},
            {"capability": "exposure.single", "name": "曝光", "status": "ok", "score": 48, "direction": "偏暗"},
            {"capability": "contrast.single", "name": "对比度", "status": "ok", "score": 72},
            {"capability": "white_balance.single", "name": "白平衡", "status": "ok", "score": 82, "direction": "无明显偏色"},
            {"capability": "color.single", "name": "色彩", "status": "ok", "score": 75},
        ],
    }
    return [
        {"role": "system", "content": "system"},
        {"role": "user", "content": f"评估一下画质\n[已上传图片: {image_path}]"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_prev_1",
                    "type": "function",
                    "function": {"name": "assess_image", "arguments": json.dumps({"image_path": image_path})},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_prev_1", "content": json.dumps(tool_output, ensure_ascii=False)},
        {"role": "assistant", "content": "曝光 48 分（偏暗），其余表现正常。"},
    ]


# ====================================================================
# 验收核心：六类典型提问解析
# ====================================================================


def test_case1_strict_clarity_only(hub, images):
    """验收 1：“只给清晰度分” → mode='standard', strict_scope=True, allow_recheck=False。"""
    spec = parse_intent(
        f"只给清晰度分\n[已上传图片: {images['dark']}]",
        hub.catalog,
    )
    assert spec.mode == "standard"
    assert spec.strict_scope is True
    assert spec.constraints.allow_recheck is False
    assert spec.constraints.max_extra_steps == 0
    assert spec.constraints.allow_scope_expansion is False
    assert spec.attributes == ["clarity.single"]
    assert spec.unsupported_attributes == []
    assert spec.clarification_needed is False
    assert spec.input_cardinality == "single"


def test_case2_full_inspection(hub, images):
    """验收 2：“全面看一下这张图” → mode='inspect', strict_scope=False。"""
    spec = parse_intent(
        "全面看一下这张图",
        hub.catalog,
        image_paths=[str(images["warm"])],
    )
    assert spec.mode == "inspect"
    assert spec.strict_scope is False
    assert spec.constraints.allow_recheck is True
    assert spec.constraints.max_extra_steps >= 1
    expected_general = {c.id for c in hub.catalog.general_set("single")}
    assert expected_general.issubset(set(spec.attributes))
    assert spec.clarification_needed is False


def test_case3_diagnose_night_portrait_blur_and_denoise_hypothesis(hub, images):
    """验收 3：“夜景人像为什么糊，是降噪太强吗？” → mode='diagnose'，正确拆离观察现象与用户假设。"""
    spec = parse_intent(
        "夜景人像为什么糊，是降噪太强吗？",
        hub.catalog,
        image_paths=[str(images["dark"])],
    )
    assert spec.mode == "diagnose"
    assert spec.strict_scope is False
    assert spec.user_observation is not None
    assert "糊" in spec.user_observation
    assert "降噪太强" not in spec.user_observation
    assert any("降噪太强" in h for h in spec.user_hypotheses)
    assert "clarity.single" in spec.attributes
    assert any("降噪" in u or "噪声" in u for u in spec.unsupported_attributes)
    assert any(t in spec.targets for t in ("人像", "人脸"))
    assert "夜景" in spec.scene_hints
    assert spec.constraints.allow_recheck is True
    assert spec.constraints.allow_causal_claim is False
    assert spec.clarification_needed is False


def test_case4_followup_why_exposure_low(hub, images):
    """验收 4：“为什么刚才曝光分低？”（带已有记录上下文）→ mode='followup' 并关联已有 assessment_id。"""
    aid = "20261221-150000-exp001"
    history = _make_session_messages(str(images["dark"]), assessment_id=aid)

    spec = parse_intent(
        "为什么刚才曝光分低？",
        hub.catalog,
        messages=history,
    )
    assert spec.mode == "followup"
    assert spec.referenced_assessment_id == aid
    assert aid in spec.existing_assessment_ids
    assert spec.attributes == ["exposure.single"]
    assert spec.needs_additional_check is False
    assert spec.constraints.allow_recheck is False
    assert spec.clarification_needed is False

    # 显式再次传入同图路径 + existing_assessments 时同样识别为 followup
    explicit_spec = parse_intent(
        "为什么刚才曝光分低？",
        hub.catalog,
        image_paths=[str(images["dark"])],
        existing_assessments=[
            {
                "assessment_id": aid,
                "image": str(images["dark"]),
                "evaluated_capabilities": ["overall.single", "exposure.single"],
            }
        ],
    )
    assert explicit_spec.mode == "followup"
    assert explicit_spec.referenced_assessment_id == aid
    assert explicit_spec.constraints.allow_recheck is False


def test_leading_hypothesis_not_echoed_as_fact(hub, images):
    """诱导性提问（如“这肯定是降噪太强吧”）应识别为 diagnose，分离假设且禁止直接下因果结论。"""
    spec = parse_intent("这肯定是降噪太强吧", hub.catalog, image_paths=[str(images["dark"])])
    assert spec.mode == "diagnose"
    assert any("降噪太强" in h for h in spec.user_hypotheses)
    assert spec.constraints.allow_causal_claim is False
    assert spec.constraints.allow_recheck is True


def test_case5_new_spatial_hypothesis_sky_only_bright(hub, images):
    """验收 5：“是不是只有天空过亮？”（引入新空间假设）→ 识别出需补查天空与局部，不能停留在旧整图分。"""
    aid = "20261221-150000-whole1"
    history = _make_session_messages(str(images["warm"]), assessment_id=aid)

    spec = parse_intent(
        "是不是只有天空过亮？",
        hub.catalog,
        messages=history,
    )
    # 即使有旧的整图 assessment_id，也不能退化成只读旧整图分的 followup
    assert spec.mode == "diagnose"
    assert spec.referenced_assessment_id == aid
    assert spec.needs_additional_check is True
    assert spec.requires_region_analysis is True
    assert "天空" in spec.targets
    assert "其他区域" in spec.targets
    assert "exposure.single" in spec.attributes
    assert any("只有天空过亮" in h for h in spec.user_hypotheses)
    assert spec.constraints.allow_recheck is True
    assert spec.clarification_needed is False


def test_case6_batch_regression_triggers_scope_confirmation(hub, images):
    """验收 6：“这批新版有没有退步？”（多图）→ mode='batch' 并触发范围确认。"""
    spec = parse_intent(
        "这批新版有没有退步？",
        hub.catalog,
        image_paths=[str(images["dark"]), str(images["warm"]), str(images["tiny"])],
    )
    assert spec.mode == "batch"
    assert spec.input_cardinality == "batch"
    assert len(spec.images) == 3
    assert spec.clarification_needed is True
    assert spec.clarification_question is not None
    assert "确认" in spec.clarification_question
    assert "batch_scope_unconfirmed" in spec.clarification_reasons
    assert "regression_baseline_unconfirmed" in spec.clarification_reasons
    assert spec.constraints.require_confirmation is True
    assert spec.constraints.allow_recheck is False


# ====================================================================
# 第一步：确定性程序预解析测试
# ====================================================================


def test_step1_preparse_metadata_exif_and_manual_region(hub, tmp_path):
    """验证第一步零幻觉提取图片尺寸、格式、EXIF 方向、手工选区以及安全处理坏文件。"""
    portrait_via_exif = tmp_path / "rotated.jpg"
    img = Image.new("RGB", (400, 200), (100, 120, 140))
    exif = img.getexif()
    exif[274] = 6  # Rotate 90 CW → 视觉方向应为 portrait
    img.save(portrait_via_exif, format="JPEG", exif=exif.tobytes())

    facts = preparse_input(
        f"看看这里曝光\n[已上传图片: {portrait_via_exif}]\n[局部区域: x=10, y=20, width=100, height=80]",
        hub.catalog,
    )
    assert facts.input_cardinality == "single"
    assert facts.cleaned_query == "看看这里曝光"
    assert len(facts.images) == 1
    meta = facts.images[0]
    assert meta.exists is True
    assert meta.width == 400 and meta.height == 200
    assert meta.format == "JPEG"
    assert meta.exif_orientation == 6
    assert meta.orientation == "portrait"
    assert facts.manual_region is not None
    assert (facts.manual_region.x, facts.manual_region.y, facts.manual_region.width, facts.manual_region.height) == (
        10.0, 20.0, 100.0, 80.0
    )

    # 不存在或损坏的图片不抛异常
    corrupt = tmp_path / "broken.jpg"
    corrupt.write_bytes(b"not-a-valid-image")
    bad_facts = preparse_input("看看画质", hub.catalog, image_paths=[str(corrupt), str(tmp_path / "missing.png")])
    assert bad_facts.input_cardinality == "pair"
    assert bad_facts.images[0].exists is True and bad_facts.images[0].error is not None
    assert bad_facts.images[1].exists is False


def test_step1_preparse_directory_batch_and_same_image_records(hub, images):
    """目录输入应识别为 batch 并统计图数；同图历史记录应精确匹配。"""
    dir_facts = preparse_input(f"评估这个目录 {images['folder']}", hub.catalog)
    assert dir_facts.input_cardinality == "batch"
    assert dir_facts.has_directory is True
    assert dir_facts.images[0].is_dir is True
    assert dir_facts.images[0].image_count == 3

    aid = "run-same-img-42"
    facts = preparse_input(
        "再看下刚才的结果",
        hub.catalog,
        image_paths=[str(images["dark"])],
        existing_assessments=[
            {
                "assessment_id": aid,
                "image": str(images["dark"]),
                "results": [{"capability": "exposure.single"}],
            }
        ],
    )
    assert facts.same_image_assessment_ids == [aid]
    assert facts.latest_assessment_id == aid


# ====================================================================
# 第二步与第三步：LLM 结构化抽取、安全降级、目录校验与最小追问
# ====================================================================


def test_step2_llm_tool_call_and_step3_hard_guardrails(hub, images):
    """验证 LLM 通过 tool_call 输出 TaskSpec，且第三步会拦截 LLM 幻觉维度、伪造 ID 与越权扩项。"""
    llm_payload = {
        "mode": "standard",
        "strict_scope": True,
        "goal": "只评估清晰度",
        "targets": [],
        "attributes": ["清晰度", "noise.single"],          # 包含中文别名 + 目录不存在的幻觉能力
        "unsupported_attributes": [],
        "user_observation": None,
        "user_hypotheses": [],
        "referenced_assessment_id": "hallucinated-id-999",  # 会话中并不存在
        "constraints": {
            "allow_recheck": True,                          # 试图违背 strict_scope
            "max_extra_steps": 4,
            "allow_scope_expansion": True,
        },
    }
    stub = _StubBrain(
        reply={
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_intent_1",
                    "type": "function",
                    "function": {"name": "submit_task_spec", "arguments": json.dumps(llm_payload, ensure_ascii=False)},
                }
            ],
        }
    )

    spec = IntentParser(hub.catalog, brain=stub).parse(
        "只给清晰度分",
        image_paths=[str(images["dark"])],
    )
    assert spec.extraction_source == "llm"
    assert spec.fallback_reason is None
    assert len(stub.seen_messages) == 1
    assert stub.seen_tools[0][0]["function"]["name"] == "submit_task_spec"
    # 第三步规范化并拦截幻觉/越权
    assert spec.attributes == ["clarity.single"]
    assert "noise.single" in spec.unsupported_attributes
    assert spec.referenced_assessment_id is None
    assert spec.strict_scope is True
    assert spec.constraints.allow_recheck is False
    assert spec.constraints.max_extra_steps == 0
    assert spec.constraints.allow_scope_expansion is False
    assert len(spec.validation_notes) >= 2


def test_step2_llm_fenced_json_and_spatial_followup_override(hub, images):
    """LLM 若以 ```json 返回且把“是不是只有天空过亮？”误判为 followup，第三步必须强制升级为 diagnose。"""
    aid = "20261221-151000-whole2"
    history = _make_session_messages(str(images["warm"]), assessment_id=aid)

    lazy_llm_json = {
        "mode": "followup",
        "strict_scope": False,
        "targets": ["天空"],
        "attributes": ["exposure.single"],
        "user_observation": "天空过亮",
        "user_hypotheses": ["只有天空过亮"],
        "referenced_assessment_id": aid,
        "needs_additional_check": False,
        "requires_region_analysis": False,
        "constraints": {"allow_recheck": False, "max_extra_steps": 0},
    }
    stub = _StubBrain(
        reply={
            "role": "assistant",
            "content": "```json\n" + json.dumps(lazy_llm_json, ensure_ascii=False) + "\n```",
        }
    )

    spec = parse_intent("是不是只有天空过亮？", hub.catalog, brain=stub, messages=history)
    assert spec.extraction_source == "llm"
    assert spec.mode == "diagnose"
    assert spec.referenced_assessment_id == aid
    assert spec.needs_additional_check is True
    assert spec.requires_region_analysis is True
    assert "天空" in spec.targets and "其他区域" in spec.targets
    assert spec.constraints.allow_recheck is True


def test_step2_fallback_on_llm_error_malformed_json_and_offline_brain(hub, images):
    """LLM 异常、非 JSON 输出或 OfflineBrain 时均应安全降级，保证结果可用。"""
    err_brain = _StubBrain(error=RuntimeError("network timeout"))
    spec_err = parse_intent("只给清晰度分", hub.catalog, brain=err_brain, image_paths=[str(images["dark"])])
    assert spec_err.extraction_source == "fallback"
    assert spec_err.fallback_reason and "RuntimeError" in spec_err.fallback_reason
    assert spec_err.mode == "standard" and spec_err.strict_scope is True

    bad_json_brain = _StubBrain(reply={"role": "assistant", "content": "这不是 JSON"})
    spec_bad = parse_intent("全面看一下这张图", hub.catalog, brain=bad_json_brain, image_paths=[str(images["warm"])])
    assert spec_bad.extraction_source == "fallback"
    assert spec_bad.mode == "inspect" and spec_bad.strict_scope is False

    spec_offline = parse_intent(
        "夜景人像为什么糊，是降噪太强吗？",
        hub.catalog,
        brain=OfflineBrain(hub.catalog),
        image_paths=[str(images["dark"])],
    )
    assert spec_offline.extraction_source == "fallback"
    assert spec_offline.fallback_reason == "offline_brain"
    assert spec_offline.mode == "diagnose"


def test_glossary_mapping_and_unsupported_capabilities(hub, images):
    """口语词表（如“发灰”）保留多个候选维度；未支持维度显式记录为 unsupported_attributes。"""
    gray_spec = parse_intent("这张图看起来有点发灰", hub.catalog, image_paths=[str(images["dark"])])
    assert "发灰" in gray_spec.glossary_mappings
    assert {"contrast.single", "color.single"}.issubset(set(gray_spec.attributes))
    assert gray_spec.user_observation and "发灰" in gray_spec.user_observation
    assert gray_spec.clarification_needed is False

    mixed_spec = parse_intent("评一下构图和曝光", hub.catalog, image_paths=[str(images["warm"])])
    assert mixed_spec.attributes == ["exposure.single"]
    assert any("构图" in u or "美学" in u for u in mixed_spec.unsupported_attributes)
    assert mixed_spec.clarification_needed is False


def test_minimal_clarification_policy(hub, images, tmp_path):
    """最小追问策略：缺图、未确认批量、未明确基准的回归双图对比才追问；其余默认执行。"""
    # 1) 缺少图片 → 追问
    no_img = parse_intent("全面看一下这张图", hub.catalog)
    assert no_img.clarification_needed is True
    assert "missing_image" in no_img.clarification_reasons
    assert no_img.clarification_question

    # 2) 双图常规对比（无方向性基准依赖）→ 默认执行不追问
    neutral_pair = parse_intent(
        "这两张图哪张更好？",
        hub.catalog,
        image_paths=[str(images["dark"]), str(images["warm"])],
    )
    assert neutral_pair.mode == "compare"
    assert neutral_pair.clarification_needed is False
    assert neutral_pair.defaults_applied

    # 3) 双图版本退步/改善对比但未指明基准 → 追问基准
    ambiguous_pair = parse_intent(
        "对比一下新版有没有退步？",
        hub.catalog,
        image_paths=[str(images["dark"]), str(images["warm"])],
    )
    assert ambiguous_pair.mode == "compare"
    assert ambiguous_pair.clarification_needed is True
    assert "compare_baseline_unclear" in ambiguous_pair.clarification_reasons
    assert ambiguous_pair.clarification_question and "基准" in ambiguous_pair.clarification_question

    # 4) 双图版本对比已指明基准（文本或文件名）→ 不追问
    explicit_pair = parse_intent(
        "第一张是旧版，第二张是新版，看有没有退步",
        hub.catalog,
        image_paths=[str(images["dark"]), str(images["warm"])],
    )
    assert explicit_pair.mode == "compare"
    assert explicit_pair.clarification_needed is False

    orig_img = tmp_path / "scene_orig.png"
    new_img = tmp_path / "scene_new.png"
    Image.new("RGB", (64, 64), (80, 80, 80)).save(orig_img)
    Image.new("RGB", (64, 64), (120, 120, 120)).save(new_img)
    named_pair = parse_intent("看新版有没有改善", hub.catalog, image_paths=[str(orig_img), str(new_img)])
    assert named_pair.mode == "compare"
    assert named_pair.clarification_needed is False

    # 5) 批量任务确认后 → 不再追问
    confirmed_batch = parse_intent(
        "确认，按全部默认项开始评估这批图",
        hub.catalog,
        image_paths=[str(images["dark"]), str(images["warm"]), str(images["tiny"])],
    )
    assert confirmed_batch.mode == "batch"
    assert confirmed_batch.clarification_needed is False
    assert confirmed_batch.constraints.require_confirmation is False


def test_task_spec_serialization_roundtrip(hub, images):
    """TaskSpec 完整 JSON 序列化与反序列化应无损还原。"""
    spec = parse_intent(
        f"夜景人像为什么糊，是降噪太强吗？\n[已上传图片: {images['dark']}]\n[局部区域: x=10, y=10, width=80, height=80]",
        hub.catalog,
    )
    serialized = spec.to_json()
    restored = TaskSpec.from_json(serialized)
    assert restored == spec
    assert restored.to_dict() == spec.to_dict()


def test_agent_understand_intent_integration(hub, images):
    """集成测试：在真实 Agent 评估完一轮后，understand_intent 能区分纯追问与新空间假设。"""
    agent = Agent(hub, OfflineBrain(hub.catalog))
    reply = agent.ask(f"评估一下 {images['dark']}")
    assert "评估编号" in reply

    followup_spec = agent.understand_intent("为什么刚才曝光分低？")
    assert followup_spec.mode == "followup"
    assert followup_spec.referenced_assessment_id is not None
    assert followup_spec.needs_additional_check is False
    assert agent.last_task_spec is followup_spec

    spatial_spec = agent.understand_intent("是不是只有天空过亮？")
    assert spatial_spec.mode == "diagnose"
    assert spatial_spec.referenced_assessment_id == followup_spec.referenced_assessment_id
    assert spatial_spec.needs_additional_check is True
    assert spatial_spec.requires_region_analysis is True
    assert "天空" in spatial_spec.targets and "其他区域" in spatial_spec.targets
