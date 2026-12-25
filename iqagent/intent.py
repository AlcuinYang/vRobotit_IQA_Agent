"""需求理解（Intent）模块：将用户输入、图像硬事实与会话上下文转为结构化 TaskSpec。

三步流水线（对应设计文档 §7 与 §14.1）：
1. 确定性程序预解析（preparse_input）：零幻觉提取图片列表、数量/基数、原图尺寸/格式/方向、
   前端手工选区坐标、会话中已有的同图 assessment_id，以及显式输入约束与词表命中。
2. 共享基础大模型结构化抽取（extract_task_spec_draft）：结合能力目录与口语词表，
   由 Brain 输出严格结构化的 TaskSpec（区分模式、严格限项、观测现象与用户假设、权限预算）；
   在无 LLM、离线大脑或解析失败时自动安全降级到确定性抽取逻辑。
3. 程序校验与“最小追问”策略（validate_and_finalize）：锚定第一步硬事实、依据 catalog.py
   校验并规范化维度（未支持项显式记录为 unsupported_attributes）、强制权限边界，
   并仅在“答案会改变下一步动作”时触发最小追问。
"""

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image

from .brains import (
    Brain,
    IMAGE_PATH_PATTERN,
    OfflineBrain,
    REGION_TAG_PATTERN,
    UPLOADED_TAG_PATTERN,
)
from .catalog import Catalog

VALID_MODES = ("standard", "inspect", "diagnose", "compare", "batch", "followup")
VALID_CARDINALITIES = ("none", "single", "pair", "batch")

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp"}

# EXIF Orientation tag ID (274); 5-8 表示宽和高在视觉上互换
_EXIF_ORIENTATION_TAG = 274
_EXIF_SWAPPED_ORIENTATIONS = {5, 6, 7, 8}

# ====================================================================
# 数据结构（全部可 JSON 序列化 / 反序列化）
# ====================================================================


@dataclass
class ImageMeta:
    """第一步预解析提取的单张图像（或目录）硬事实。"""

    path: str
    exists: bool = False
    is_dir: bool = False
    width: Optional[int] = None
    height: Optional[int] = None
    format: Optional[str] = None
    exif_orientation: Optional[int] = None
    orientation: Optional[str] = None  # "landscape" | "portrait" | "square"
    file_size_bytes: Optional[int] = None
    image_count: Optional[int] = None  # 当 path 为目录时，目录内图像文件数量
    source: str = "inline"             # "explicit" | "upload_tag" | "inline" | "history"
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ImageMeta":
        return cls(
            path=str(data.get("path", "")),
            exists=bool(data.get("exists", False)),
            is_dir=bool(data.get("is_dir", False)),
            width=data.get("width"),
            height=data.get("height"),
            format=data.get("format"),
            exif_orientation=data.get("exif_orientation"),
            orientation=data.get("orientation"),
            file_size_bytes=data.get("file_size_bytes"),
            image_count=data.get("image_count"),
            source=str(data.get("source", "inline")),
            error=data.get("error"),
        )


@dataclass
class RegionSpec:
    """前端或调用方传入的手工局部选区坐标。"""

    x: float
    y: float
    width: float
    height: float
    normalized: Optional[bool] = None
    source: str = "manual"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RegionSpec":
        return cls(
            x=float(data["x"]),
            y=float(data["y"]),
            width=float(data["width"]),
            height=float(data["height"]),
            normalized=data.get("normalized"),
            source=str(data.get("source", "manual")),
        )


@dataclass
class SessionAssessmentRef:
    """会话中已有的评估记录摘要。"""

    assessment_id: str
    task: str = "single"
    image_paths: List[str] = field(default_factory=list)
    evaluated_capabilities: List[str] = field(default_factory=list)
    region: Optional[Dict[str, Any]] = None
    has_regions_analysis: bool = False
    summary: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SessionAssessmentRef":
        return cls(
            assessment_id=str(data.get("assessment_id", "")),
            task=str(data.get("task", "single")),
            image_paths=list(data.get("image_paths") or []),
            evaluated_capabilities=list(data.get("evaluated_capabilities") or []),
            region=dict(data["region"]) if isinstance(data.get("region"), dict) else None,
            has_regions_analysis=bool(data.get("has_regions_analysis", False)),
            summary=data.get("summary"),
        )


@dataclass
class PreparseFacts:
    """第一步（确定性程序预解析）输出的客观事实集合。"""

    raw_query: str
    cleaned_query: str
    images: List[ImageMeta] = field(default_factory=list)
    current_turn_image_count: int = 0
    input_cardinality: str = "none"  # "none" | "single" | "pair" | "batch"
    has_directory: bool = False
    manual_region: Optional[RegionSpec] = None
    session_assessments: List[SessionAssessmentRef] = field(default_factory=list)
    same_image_assessment_ids: List[str] = field(default_factory=list)
    latest_assessment_id: Optional[str] = None
    explicit_constraints: Dict[str, Any] = field(default_factory=dict)
    glossary_hits: Dict[str, List[str]] = field(default_factory=dict)
    catalog_hits: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "raw_query": self.raw_query,
            "cleaned_query": self.cleaned_query,
            "images": [img.to_dict() for img in self.images],
            "current_turn_image_count": self.current_turn_image_count,
            "input_cardinality": self.input_cardinality,
            "has_directory": self.has_directory,
            "manual_region": self.manual_region.to_dict() if self.manual_region else None,
            "session_assessments": [a.to_dict() for a in self.session_assessments],
            "same_image_assessment_ids": list(self.same_image_assessment_ids),
            "latest_assessment_id": self.latest_assessment_id,
            "explicit_constraints": dict(self.explicit_constraints),
            "glossary_hits": {k: list(v) for k, v in self.glossary_hits.items()},
            "catalog_hits": list(self.catalog_hits),
        }

    def get_assessment(self, assessment_id: Optional[str]) -> Optional[SessionAssessmentRef]:
        if not assessment_id:
            return None
        for item in self.session_assessments:
            if item.assessment_id == assessment_id:
                return item
        return None


@dataclass
class TaskConstraints:
    """任务执行的权限与预算边界。"""

    allow_recheck: bool = False               # 是否允许首轮之外的自主补查（如局部/多尺度/反证）
    max_extra_steps: int = 0                  # 允许的额外补查步数上限
    allow_scope_expansion: bool = False       # 是否允许超出用户指定维度扩项
    require_original_resolution: bool = False # 是否需要原图/原像素复核
    require_confirmation: bool = False        # 执行前是否需用户确认（如批量任务）
    allow_causal_claim: bool = False          # 缺少对照材料时是否允许直接下因果结论

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "TaskConstraints":
        if not isinstance(data, dict):
            return cls()
        return cls(
            allow_recheck=bool(data.get("allow_recheck", False)),
            max_extra_steps=int(data.get("max_extra_steps", 0) or 0),
            allow_scope_expansion=bool(data.get("allow_scope_expansion", False)),
            require_original_resolution=bool(data.get("require_original_resolution", False)),
            require_confirmation=bool(data.get("require_confirmation", False)),
            allow_causal_claim=bool(data.get("allow_causal_claim", False)),
        )


@dataclass
class TaskSpec:
    """需求理解模块输出的结构化任务规格（可序列化、可重放）。"""

    mode: str                                                     # standard|inspect|diagnose|compare|batch|followup
    strict_scope: bool = False                                    # 明确限项时为 True，禁止扩项
    goal: str = ""                                                # 简洁任务目标描述
    raw_query: str = ""
    cleaned_query: str = ""

    targets: List[str] = field(default_factory=list)              # 目标对象/区域列表
    attributes: List[str] = field(default_factory=list)           # 经校验的标准能力 ID 列表
    unsupported_attributes: List[str] = field(default_factory=list)
    glossary_mappings: Dict[str, List[str]] = field(default_factory=dict)

    user_observation: Optional[str] = None                        # 用户报告的现象（待原图核实）
    user_hypotheses: List[str] = field(default_factory=list)      # 用户猜测的原因或空间假设（不顺着附和）
    scene_hints: List[str] = field(default_factory=list)          # 场景线索（如 夜景、人像）

    constraints: TaskConstraints = field(default_factory=TaskConstraints)

    # 第一步锚定的客观硬事实
    images: List[ImageMeta] = field(default_factory=list)
    input_cardinality: str = "none"                               # none | single | pair | batch
    manual_region: Optional[RegionSpec] = None
    referenced_assessment_id: Optional[str] = None
    existing_assessment_ids: List[str] = field(default_factory=list)

    # 补查与空间分析判定（区分纯历史追问与引入新空间假设）
    needs_additional_check: bool = False
    requires_region_analysis: bool = False

    # 第三步校验与最小追问结果
    clarification_needed: bool = False
    clarification_question: Optional[str] = None
    clarification_options: List[str] = field(default_factory=list)
    clarification_reasons: List[str] = field(default_factory=list)
    defaults_applied: List[str] = field(default_factory=list)

    # 追溯信息
    extraction_source: str = "fallback"                           # "llm" | "fallback"
    fallback_reason: Optional[str] = None
    validation_notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "strict_scope": self.strict_scope,
            "goal": self.goal,
            "raw_query": self.raw_query,
            "cleaned_query": self.cleaned_query,
            "targets": list(self.targets),
            "attributes": list(self.attributes),
            "unsupported_attributes": list(self.unsupported_attributes),
            "glossary_mappings": {k: list(v) for k, v in self.glossary_mappings.items()},
            "user_observation": self.user_observation,
            "user_hypotheses": list(self.user_hypotheses),
            "scene_hints": list(self.scene_hints),
            "constraints": self.constraints.to_dict(),
            "images": [img.to_dict() for img in self.images],
            "input_cardinality": self.input_cardinality,
            "manual_region": self.manual_region.to_dict() if self.manual_region else None,
            "referenced_assessment_id": self.referenced_assessment_id,
            "existing_assessment_ids": list(self.existing_assessment_ids),
            "needs_additional_check": self.needs_additional_check,
            "requires_region_analysis": self.requires_region_analysis,
            "clarification_needed": self.clarification_needed,
            "clarification_question": self.clarification_question,
            "clarification_options": list(self.clarification_options),
            "clarification_reasons": list(self.clarification_reasons),
            "defaults_applied": list(self.defaults_applied),
            "extraction_source": self.extraction_source,
            "fallback_reason": self.fallback_reason,
            "validation_notes": list(self.validation_notes),
        }

    def to_json(self, *, indent: Optional[int] = None) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TaskSpec":
        manual_raw = data.get("manual_region")
        return cls(
            mode=str(data.get("mode", "standard")),
            strict_scope=bool(data.get("strict_scope", False)),
            goal=str(data.get("goal", "")),
            raw_query=str(data.get("raw_query", "")),
            cleaned_query=str(data.get("cleaned_query", "")),
            targets=list(data.get("targets") or []),
            attributes=list(data.get("attributes") or []),
            unsupported_attributes=list(data.get("unsupported_attributes") or []),
            glossary_mappings={
                str(k): list(v)
                for k, v in (data.get("glossary_mappings") or {}).items()
                if isinstance(v, list)
            },
            user_observation=data.get("user_observation"),
            user_hypotheses=list(data.get("user_hypotheses") or []),
            scene_hints=list(data.get("scene_hints") or []),
            constraints=TaskConstraints.from_dict(data.get("constraints")),
            images=[ImageMeta.from_dict(i) for i in (data.get("images") or []) if isinstance(i, dict)],
            input_cardinality=str(data.get("input_cardinality", "none")),
            manual_region=RegionSpec.from_dict(manual_raw) if isinstance(manual_raw, dict) else None,
            referenced_assessment_id=data.get("referenced_assessment_id"),
            existing_assessment_ids=list(data.get("existing_assessment_ids") or []),
            needs_additional_check=bool(data.get("needs_additional_check", False)),
            requires_region_analysis=bool(data.get("requires_region_analysis", False)),
            clarification_needed=bool(data.get("clarification_needed", False)),
            clarification_question=data.get("clarification_question"),
            clarification_options=list(data.get("clarification_options") or []),
            clarification_reasons=list(data.get("clarification_reasons") or []),
            defaults_applied=list(data.get("defaults_applied") or []),
            extraction_source=str(data.get("extraction_source", "fallback")),
            fallback_reason=data.get("fallback_reason"),
            validation_notes=list(data.get("validation_notes") or []),
        )

    @classmethod
    def from_json(cls, raw: str) -> "TaskSpec":
        return cls.from_dict(json.loads(raw))


# ====================================================================
# 第一步：确定性程序预解析（零幻觉提取硬事实）
# ====================================================================

_STRICT_SCOPE_PATTERNS = [
    re.compile(r"(?:只给|只要|只看|只评|只测|只需|只需要|只打|仅给|仅看|仅评|仅测|仅仅给|仅仅看)"),
    re.compile(r"(?:不用评其他|别评其他|不需要其他|只要.*分|只给.*分)"),
    re.compile(r"\b(?:only|just)\b", re.IGNORECASE),
]

_INSPECT_WORDS = ("全面", "整体看看", "全面看", "全面评", "体检", "仔细看看", "全项", "综合看看", "完整看看")
_BATCH_WORDS = ("这批", "批量", "整批", "这一批", "文件夹", "目录", "多张", "所有图", "批处理")
_BATCH_CONFIRM_WORDS = ("确认", "开始批量", "确认开始", "按默认开始", "可以开始")
_COMPARE_WORDS = ("对比", "比较", "哪张", "哪个好", "差别", "差异", "这两张", "前后", "vs", "VS", "退步", "进步", "改善")
_DIRECTIONAL_COMPARE_WORDS = ("退步", "进步", "改善", "变好", "变差", "新版", "旧版", "优化后", "处理后", "调色后", "前后", "升级后")
_INDEPENDENT_SCORE_WORDS = ("分别打分", "分别评", "各自打分", "单独打分", "各自评")
_FOLLOWUP_WORDS = ("刚才", "刚刚", "上次", "之前", "前面", "分低", "分高", "得分低", "得分高", "这个分", "那个分", "解读", "为什么刚才", "为什么刚刚")
_DIAGNOSE_WORDS = ("为什么", "为何", "原因", "怎么会", "是不是", "是否", "难道", "导致", "引起", "造成", "太强", "过度")
_SPATIAL_EXCLUSIVITY_PATTERNS = [
    re.compile(r"(?:是不是|是否)?(?:只有|仅仅|只是|仅限于|只存在于|只在)"),
]

_BASELINE_TEXT_PATTERNS = [
    re.compile(r"(?:第一张|图\s*[Aa1]|前面那张|左图).{0,6}(?:是|为|作|作为).{0,4}(?:基准|原图|原版|旧版|处理前)"),
    re.compile(r"(?:第二张|图\s*[Bb2]|后面那张|右图).{0,6}(?:是|为|作|作为).{0,4}(?:基准|原图|原版|旧版|处理前|新版|处理后)"),
    re.compile(r"(?:以|拿|把).{1,16}(?:作为|作|当|为)(?:基准|对照|原版)"),
    re.compile(r"(?:基准|原版|旧版).{0,4}(?:是|为)"),
]

_BASELINE_FILENAME_PAIRS = (
    ({"orig", "original", "raw", "old", "before", "base", "baseline", "v1", "og", "原版", "原图", "旧版", "处理前"},
     {"new", "after", "edit", "edited", "cand", "candidate", "v2", "tuned", "新版", "处理后", "调色", "优化"}),
)

# 语义目标与局部区域词表（仅用于提取目标对象，不臆造评估结果）
_SEMANTIC_TARGETS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("天空", ("天空", "蓝天", "云层")),
    ("人像", ("人像", "人物")),
    ("人脸", ("人脸", "脸部", "面部", "脸")),
    ("眼部", ("眼部", "眼睛", "眼睫", "眼神")),
    ("发丝", ("发丝", "头发")),
    ("皮肤", ("皮肤", "肤质", "肤色")),
    ("主体", ("主体", "主角", "前景主体")),
    ("前景", ("前景",)),
    ("背景", ("背景",)),
    ("暗部", ("暗部", "阴影", "黑位")),
    ("高光", ("高光", "亮部", "反光")),
    ("建筑", ("建筑", "楼体", "大楼", "房屋")),
    ("湖泊", ("湖泊", "湖面", "水面")),
    ("草地", ("草地", "草坪")),
    ("文字", ("文字", "招牌", "字体")),
    ("边缘", ("边缘", "轮廓", "边线")),
    ("右上区域", ("右上", "右上方")),
    ("左上区域", ("左上", "左上方")),
    ("右下区域", ("右下", "右下方")),
    ("左下区域", ("左下", "左下方")),
)

_SCENE_HINTS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("夜景", ("夜景", "夜晚", "夜间", "暗光", "低照度", "夜拍")),
    ("人像", ("人像", "肖像", "自拍")),
    ("逆光", ("逆光", "背光")),
    ("雾景", ("雾景", "大雾", "起雾", "雾霾")),
    ("风光", ("风光", "风景", "户外", "山景", "海景")),
    ("室内", ("室内", "室内混光", "灯光下")),
)

# 扩展属性口语线索（补充 catalog aliases 与 glossary 中尚未列全的常见词）
_EXTRA_ATTRIBUTE_HINTS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("clarity", ("发糊", "糊了", "为什么糊", "糊", "虚了", "不清晰", "对焦", "解析力", "细节丢失", "涂抹")),
    ("exposure", ("过亮", "太亮", "偏亮", "偏暗", "过暗", "欠曝", "高光溢出", "死黑", "死白", "亮了", "暗了")),
    ("contrast", ("反差", "灰暗", "发闷", "层次感")),
    ("white_balance", ("偏暖", "偏冷", "发绿", "发红", "偏紫", "白平衡")),
    ("color", ("偏淡", "过饱和", "鲜艳", "色彩还原", "肤色")),
)

# 常见超出当前能力目录的 IQA 维度（第三步动态与 catalog 对照，若未来新增能力则自动变为支持）
_KNOWN_POTENTIALLY_UNSUPPORTED: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = (
    ("noise", "噪声/降噪", ("降噪", "噪声", "噪点", "颗粒感", "信噪比", "去噪")),
    ("artifact", "压缩/伪影", ("压缩", "伪影", "块效应", "色带", "紫边", "眩光", "鬼影", "光晕", "摩尔纹")),
    ("aesthetics", "美学/构图", ("美学", "构图", "审美", "意境")),
    ("dynamic_range", "动态范围", ("动态范围", "宽容度")),
)


def _dedupe(items: Sequence[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for item in items:
        val = item.strip()
        if val and val not in seen:
            seen.add(val)
            out.append(val)
    return out


def _normalize_path_key(raw_path: str) -> str:
    try:
        return str(Path(raw_path).expanduser().resolve())
    except Exception:
        return raw_path.strip()


def _paths_match(path_a: str, path_b: str) -> bool:
    if not path_a or not path_b:
        return False
    if path_a.strip() == path_b.strip():
        return True
    norm_a = _normalize_path_key(path_a)
    norm_b = _normalize_path_key(path_b)
    if norm_a == norm_b:
        return True
    # 相对路径 / 文件名回退匹配（仅当有一方不含目录或文件不存在时）
    name_a = Path(path_a).name
    name_b = Path(path_b).name
    if name_a and name_a == name_b and (not Path(norm_a).exists() or not Path(norm_b).exists()):
        return True
    return False


def _probe_image_meta(raw_path: str, *, source: str) -> ImageMeta:
    """安全读取单张图像或目录的客观元数据，绝不因文件不存在或损坏抛出异常。"""
    meta = ImageMeta(path=raw_path, source=source)
    try:
        expanded = Path(raw_path).expanduser()
    except Exception as exc:
        meta.error = f"路径无效: {exc}"
        return meta

    if not expanded.exists():
        meta.exists = False
        return meta

    meta.exists = True
    if expanded.is_dir():
        meta.is_dir = True
        try:
            count = sum(
                1 for child in expanded.iterdir()
                if child.is_file() and child.suffix.lower() in IMAGE_EXTENSIONS
            )
            meta.image_count = count
        except Exception as exc:
            meta.error = f"读取目录失败: {exc}"
        return meta

    try:
        meta.file_size_bytes = expanded.stat().st_size
    except Exception:
        pass

    try:
        with Image.open(expanded) as img:
            width, height = img.size
            meta.width = int(width)
            meta.height = int(height)
            meta.format = img.format or expanded.suffix.lstrip(".").upper() or None
            exif_orient: Optional[int] = None
            try:
                exif = img.getexif()
                raw_orient = exif.get(_EXIF_ORIENTATION_TAG) if exif else None
                if isinstance(raw_orient, int) and 1 <= raw_orient <= 8:
                    exif_orient = raw_orient
            except Exception:
                exif_orient = None
            meta.exif_orientation = exif_orient

            # 结合 EXIF 方向计算视觉宽高方向
            vis_w, vis_h = (height, width) if exif_orient in _EXIF_SWAPPED_ORIENTATIONS else (width, height)
            if vis_w > vis_h:
                meta.orientation = "landscape"
            elif vis_h > vis_w:
                meta.orientation = "portrait"
            else:
                meta.orientation = "square"
    except Exception as exc:
        meta.error = f"无法解析图像元数据: {exc}"
    return meta


def _extract_region_from_text_or_arg(
    text: str,
    explicit_region: Optional[Dict[str, Any]],
) -> Optional[RegionSpec]:
    if isinstance(explicit_region, dict):
        try:
            return RegionSpec(
                x=float(explicit_region["x"]),
                y=float(explicit_region["y"]),
                width=float(explicit_region.get("width", explicit_region.get("w"))),
                height=float(explicit_region.get("height", explicit_region.get("h"))),
                normalized=explicit_region.get("normalized"),
                source="explicit",
            )
        except (KeyError, TypeError, ValueError):
            pass

    match = REGION_TAG_PATTERN.search(text)
    if not match:
        return None
    vals = [float(match.group(i)) for i in range(1, 5)]
    is_norm = all(0.0 <= v <= 1.0 for v in vals)
    return RegionSpec(
        x=vals[0],
        y=vals[1],
        width=vals[2],
        height=vals[3],
        normalized=is_norm,
        source="tag",
    )


def _extract_paths_from_text(text: str) -> Tuple[List[Tuple[str, str]], str]:
    """提取文本中的图片/目录路径（保留来源标签）并返回去除标签后的纯净问题文本。"""
    results: List[Tuple[str, str]] = []
    seen = set()

    for tagged in UPLOADED_TAG_PATTERN.findall(text):
        p = tagged.strip()
        if p and p not in seen:
            seen.add(p)
            results.append((p, "upload_tag"))

    cleaned = UPLOADED_TAG_PATTERN.sub(" ", text)
    cleaned = REGION_TAG_PATTERN.sub(" ", cleaned)

    for inline in IMAGE_PATH_PATTERN.findall(cleaned):
        p = inline.strip()
        if p and p not in seen:
            seen.add(p)
            results.append((p, "inline"))

    for token in re.split(r"[\s，。；]+", cleaned):
        token = token.strip("'\"[]")
        if token and ("/" in token or token.startswith("~")):
            try:
                if Path(token).expanduser().is_dir() and token not in seen:
                    seen.add(token)
                    results.append((token, "inline"))
            except Exception:
                continue

    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return results, cleaned


def _parse_assessment_record(data: Dict[str, Any]) -> Optional[SessionAssessmentRef]:
    aid = data.get("assessment_id") or data.get("id")
    if not isinstance(aid, str) or not aid.strip():
        return None

    image_paths: List[str] = []
    for key in ("image", "image_path", "image_a", "image_b"):
        val = data.get(key)
        if isinstance(val, str) and val.strip() and val.strip() not in image_paths:
            image_paths.append(val.strip())
    if isinstance(data.get("image_paths"), list):
        for val in data["image_paths"]:
            if isinstance(val, str) and val.strip() and val.strip() not in image_paths:
                image_paths.append(val.strip())
    second = data.get("second_image")
    if isinstance(second, dict) and isinstance(second.get("image_path"), str):
        p = second["image_path"].strip()
        if p and p not in image_paths:
            image_paths.append(p)

    evaluated: List[str] = []
    if isinstance(data.get("evaluated_capabilities"), list):
        evaluated.extend(str(c) for c in data["evaluated_capabilities"] if c)
    for item in data.get("results") or []:
        if isinstance(item, dict) and isinstance(item.get("capability"), str):
            cap_id = item["capability"]
            if cap_id not in evaluated:
                evaluated.append(cap_id)

    has_regions = bool(data.get("has_regions_analysis")) or data.get("task") == "regions" or bool(data.get("regions"))
    if isinstance(data.get("regions"), list):
        for reg in data["regions"]:
            if isinstance(reg, dict):
                for item in reg.get("results") or []:
                    if isinstance(item, dict) and isinstance(item.get("capability"), str):
                        if item["capability"] not in evaluated:
                            evaluated.append(item["capability"])

    task = str(data.get("task") or ("pair" if len(image_paths) >= 2 else "single"))
    region = data.get("region") if isinstance(data.get("region"), dict) else None
    summary = data.get("summary") if isinstance(data.get("summary"), str) else None

    return SessionAssessmentRef(
        assessment_id=aid.strip(),
        task=task,
        image_paths=image_paths,
        evaluated_capabilities=evaluated,
        region=region,
        has_regions_analysis=has_regions,
        summary=summary,
    )


def _extract_session_assessments(
    messages: Optional[Sequence[Dict[str, Any]]],
    existing_assessments: Optional[Sequence[Dict[str, Any]]],
) -> Tuple[List[SessionAssessmentRef], List[str]]:
    """从对话历史与显式记录中提取已有评估记录及历史图片路径。"""
    refs_by_id: Dict[str, SessionAssessmentRef] = {}
    ordered_ids: List[str] = []
    history_paths: List[str] = []

    if messages:
        for msg in messages:
            role = msg.get("role")
            content = msg.get("content")
            if role == "user" and isinstance(content, str):
                found, _ = _extract_paths_from_text(content)
                for p, _ in found:
                    if p not in history_paths:
                        history_paths.append(p)
            elif role == "tool" and isinstance(content, str):
                try:
                    parsed = json.loads(content)
                except Exception:
                    continue
                if isinstance(parsed, dict):
                    ref = _parse_assessment_record(parsed)
                    if ref:
                        if ref.assessment_id not in refs_by_id:
                            ordered_ids.append(ref.assessment_id)
                        refs_by_id[ref.assessment_id] = ref
                        for p in ref.image_paths:
                            if p not in history_paths:
                                history_paths.append(p)

    if existing_assessments:
        for item in existing_assessments:
            if isinstance(item, SessionAssessmentRef):
                ref = item
            elif isinstance(item, dict):
                ref = _parse_assessment_record(item)
            else:
                ref = None
            if ref:
                if ref.assessment_id not in refs_by_id:
                    ordered_ids.append(ref.assessment_id)
                refs_by_id[ref.assessment_id] = ref
                for p in ref.image_paths:
                    if p not in history_paths:
                        history_paths.append(p)

    refs = [refs_by_id[aid] for aid in ordered_ids]
    return refs, history_paths


def _has_clear_baseline_filenames(images: Sequence[ImageMeta]) -> bool:
    if len(images) != 2:
        return False
    stem_a = Path(images[0].path).stem.lower()
    stem_b = Path(images[1].path).stem.lower()
    for base_tokens, cand_tokens in _BASELINE_FILENAME_PAIRS:
        a_base = any(tok in stem_a for tok in base_tokens)
        a_cand = any(tok in stem_a for tok in cand_tokens)
        b_base = any(tok in stem_b for tok in base_tokens)
        b_cand = any(tok in stem_b for tok in cand_tokens)
        if (a_base and b_cand) or (b_base and a_cand):
            return True
    return False


def _detect_catalog_and_glossary_hits(cleaned_query: str, catalog: Catalog) -> Tuple[List[str], Dict[str, List[str]]]:
    catalog_hits: List[str] = []
    for cap in catalog.capabilities.values():
        if cap.id == "overall.single":
            # “画质”“质量”等词表示笼统询问，不视为点名单一能力
            continue
        keywords = [cap.name] + list(cap.aliases)
        if any(word and word in cleaned_query for word in keywords):
            if cap.id not in catalog_hits:
                catalog_hits.append(cap.id)

    glossary_hits: Dict[str, List[str]] = {}
    for phrase, cap_ids in catalog.glossary.items():
        if phrase and phrase in cleaned_query:
            glossary_hits[phrase] = list(cap_ids)
            for cid in cap_ids:
                if cid not in catalog_hits:
                    catalog_hits.append(cid)

    # 补充口语表达映射到目录内已有对象（动态查 catalog，确保不引入未注册能力）
    for obj_name, cues in _EXTRA_ATTRIBUTE_HINTS:
        if any(cue in cleaned_query for cue in cues):
            cap = catalog.find(obj_name, preferred_task="single")
            if cap and cap.id not in catalog_hits:
                catalog_hits.append(cap.id)

    return catalog_hits, glossary_hits


def _extract_semantic_targets(cleaned_query: str) -> List[str]:
    targets: List[str] = []
    for canonical, cues in _SEMANTIC_TARGETS:
        if any(cue in cleaned_query for cue in cues):
            if canonical not in targets:
                targets.append(canonical)
    # 避免“人脸”被“脸”重复或“人像”与“人脸”冲突；保留二者在诊断中很有价值
    return targets


def _extract_scene_hints(cleaned_query: str) -> List[str]:
    hints: List[str] = []
    for label, cues in _SCENE_HINTS:
        if any(cue in cleaned_query for cue in cues):
            if label not in hints:
                hints.append(label)
    return hints


def preparse_input(
    user_text: str,
    catalog: Catalog,
    *,
    image_paths: Optional[Sequence[str]] = None,
    region: Optional[Dict[str, Any]] = None,
    messages: Optional[Sequence[Dict[str, Any]]] = None,
    existing_assessments: Optional[Sequence[Dict[str, Any]]] = None,
) -> PreparseFacts:
    """第一步：确定性程序预解析，零幻觉提取硬事实与显式输入约束。"""
    raw_query = user_text or ""
    extracted_paths, cleaned_query = _extract_paths_from_text(raw_query)
    manual_region = _extract_region_from_text_or_arg(raw_query, region)
    session_assessments, history_paths = _extract_session_assessments(messages, existing_assessments)

    # 合并本轮显式传入路径 + 文本中上传/内联路径（保持顺序、去重）
    current_paths: List[Tuple[str, str]] = []
    seen_paths = set()
    if image_paths:
        for p in image_paths:
            if isinstance(p, str) and p.strip():
                key = p.strip()
                if key not in seen_paths:
                    seen_paths.add(key)
                    current_paths.append((key, "explicit"))
    for p, src in extracted_paths:
        if p not in seen_paths:
            seen_paths.add(p)
            current_paths.append((p, src))

    current_turn_image_count = len(current_paths)

    # 若本轮未给新图片，则从会话最近一次评估或更早用户消息继承上下文图片
    effective_paths = list(current_paths)
    if not effective_paths:
        if session_assessments and session_assessments[-1].image_paths:
            effective_paths = [(p, "history") for p in session_assessments[-1].image_paths]
        elif history_paths:
            effective_paths = [(history_paths[-1], "history")]

    images = [_probe_image_meta(p, source=src) for p, src in effective_paths]
    has_directory = any(img.is_dir for img in images)

    # 判定输入基数：0 -> none, 目录或 ≥3 张 -> batch, 2 张 -> pair, 1 张 -> single
    if not images:
        cardinality = "none"
    elif has_directory or len(images) >= 3:
        cardinality = "batch"
    elif len(images) == 2:
        cardinality = "pair"
    else:
        cardinality = "single"

    # 匹配当前会话中同图的 assessment_id
    same_image_ids: List[str] = []
    for ref in session_assessments:
        if any(
            _paths_match(img.path, ref_path)
            for img in images
            for ref_path in ref.image_paths
        ):
            if ref.assessment_id not in same_image_ids:
                same_image_ids.append(ref.assessment_id)

    latest_assessment_id = session_assessments[-1].assessment_id if session_assessments else None
    catalog_hits, glossary_hits = _detect_catalog_and_glossary_hits(cleaned_query, catalog)
    semantic_targets = _extract_semantic_targets(cleaned_query)

    strict_scope_cue = any(p.search(cleaned_query) for p in _STRICT_SCOPE_PATTERNS)
    spatial_exclusivity_cue = any(p.search(cleaned_query) for p in _SPATIAL_EXCLUSIVITY_PATTERNS)
    # 注意：“只有天空过亮”里的“只有”是空间排他假设，不是“只评清晰度”的任务限项！
    if spatial_exclusivity_cue and semantic_targets and not re.search(r"(?:只给|只要|只看|只评|只测|只需|只打|仅给|仅评)", cleaned_query):
        strict_scope_cue = False

    directional_compare_cue = any(w in cleaned_query for w in _DIRECTIONAL_COMPARE_WORDS)
    baseline_specified = (
        any(p.search(cleaned_query) for p in _BASELINE_TEXT_PATTERNS)
        or _has_clear_baseline_filenames(images)
    )

    explicit_constraints: Dict[str, Any] = {
        "strict_scope_cue": strict_scope_cue,
        "inspect_cue": any(w in cleaned_query for w in _INSPECT_WORDS),
        "batch_cue": any(w in cleaned_query for w in _BATCH_WORDS),
        "batch_confirmed": any(w in cleaned_query for w in _BATCH_CONFIRM_WORDS),
        "compare_cue": any(w in cleaned_query for w in _COMPARE_WORDS),
        "directional_compare_cue": directional_compare_cue,
        "baseline_specified": baseline_specified,
        "independent_scoring_cue": any(w in cleaned_query for w in _INDEPENDENT_SCORE_WORDS),
        "followup_cue": any(w in cleaned_query for w in _FOLLOWUP_WORDS),
        "diagnose_cue": any(w in cleaned_query for w in _DIAGNOSE_WORDS),
        "spatial_exclusivity_cue": spatial_exclusivity_cue,
        "spatial_hypothesis_cue": bool(semantic_targets) and (
            spatial_exclusivity_cue
            or any(w in cleaned_query for w in ("是不是", "是否", "哪里", "哪块", "局部", "区域"))
        ),
        "semantic_targets": semantic_targets,
        "has_manual_region": manual_region is not None,
    }

    return PreparseFacts(
        raw_query=raw_query,
        cleaned_query=cleaned_query,
        images=images,
        current_turn_image_count=current_turn_image_count,
        input_cardinality=cardinality,
        has_directory=has_directory,
        manual_region=manual_region,
        session_assessments=session_assessments,
        same_image_assessment_ids=same_image_ids,
        latest_assessment_id=latest_assessment_id,
        explicit_constraints=explicit_constraints,
        glossary_hits=glossary_hits,
        catalog_hits=catalog_hits,
    )


# ====================================================================
# 第二步：共享基础大模型结构化抽取（含安全降级）
# ====================================================================

TASK_SPEC_TOOL_SCHEMA: Dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "submit_task_spec",
        "description": "提交结构化的图像质量评估任务规格（TaskSpec）。",
        "parameters": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": list(VALID_MODES),
                    "description": "任务模式：standard（标准指定/常规打分）、inspect（全面体检）、diagnose（问题诊断与假设验证）、compare（双图对比）、batch（批量评估）、followup（基于已有评估记录的解释追问）。",
                },
                "strict_scope": {
                    "type": "boolean",
                    "description": "用户明确限项（如“只给清晰度分”）时为 true，禁止扩项或追加检查。",
                },
                "goal": {"type": "string", "description": "一句话概括用户要解决的核心任务目标。"},
                "targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "涉及的目标对象或区域列表（如 ['人像', '人脸'] 或 ['天空', '其他区域']）。",
                },
                "attributes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "涉及的标准能力 ID 列表（必须来自能力目录，如 ['clarity.single']）。",
                },
                "unsupported_attributes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "用户提到但不在能力目录中的维度（如 ['噪声/降噪']）。",
                },
                "user_observation": {
                    "type": ["string", "null"],
                    "description": "用户报告的画面现象（待原图核实），严禁把用户猜测的原因混入此处。",
                },
                "user_hypotheses": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "用户猜测的原因或空间假设列表（与 user_observation 严格分开，不顺着附和）。",
                },
                "scene_hints": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "场景线索（如 ['夜景', '人像']）。",
                },
                "referenced_assessment_id": {
                    "type": ["string", "null"],
                    "description": "若关联已有评估记录，填其 assessment_id；否则 null。",
                },
                "needs_additional_check": {
                    "type": "boolean",
                    "description": "已有整图记录是否不足以回答当前问题（如引入新空间假设“是不是只有天空过亮”时为 true）。",
                },
                "requires_region_analysis": {
                    "type": "boolean",
                    "description": "是否需要局部/语义区域级分析（如检查天空与其他区域）。",
                },
                "constraints": {
                    "type": "object",
                    "properties": {
                        "allow_recheck": {"type": "boolean"},
                        "max_extra_steps": {"type": "integer"},
                        "allow_scope_expansion": {"type": "boolean"},
                        "require_original_resolution": {"type": "boolean"},
                        "require_confirmation": {"type": "boolean"},
                        "allow_causal_claim": {"type": "boolean"},
                    },
                },
            },
            "required": [
                "mode",
                "strict_scope",
                "targets",
                "attributes",
                "user_observation",
                "user_hypotheses",
                "constraints",
            ],
        },
    },
}


def build_intent_messages(facts: PreparseFacts, catalog: Catalog) -> List[Dict[str, Any]]:
    """构造第二步调用共享基础大模型（Brain）进行结构化 TaskSpec 抽取的提示词。"""
    cap_lines = []
    for cap in catalog.capabilities.values():
        aliases = f"（别名：{'、'.join(cap.aliases)}）" if cap.aliases else ""
        default_tag = "默认综合项" if cap.include_in_general else "仅点名/按需评估"
        cap_lines.append(f"- {cap.id} | {cap.name}{aliases} | {default_tag} | {cap.description}")

    glossary_lines = [
        f"- {phrase} → {', '.join(ids)}"
        for phrase, ids in catalog.glossary.items()
    ]

    system_prompt = "\n".join([
        "你是 IQAgent 的需求理解（Intent）模块，负责把用户问题与程序预解析的客观事实转换成严格结构化的 TaskSpec。",
        "请调用 submit_task_spec 工具提交结果（或直接输出纯 JSON 对象）。",
        "",
        "## 核心规则",
        "1. 严禁篡改预解析提供的客观事实（图片路径、数量、尺寸、手工选区、已有 assessment_id）。",
        "2. 模式选择（mode）：",
        "   - standard：明确限项评分（如“只给清晰度分”）或普通指定项打分；明确限项时 strict_scope=true, allow_recheck=false, max_extra_steps=0。",
        "   - inspect：全面体检（如“全面看一下这张图”），strict_scope=false, allow_recheck=true。",
        "   - diagnose：问题归因、异常核查或验证新空间假设（如“夜景人像为什么糊，是降噪太强吗？”“是不是只有天空过亮？”），allow_recheck=true。",
        "   - compare：两张图对比分析。",
        "   - batch：3 张及以上图片或文件夹的批量评估/批量回归。",
        "   - followup：对会话中已有评估分数的直接解释追问（如“为什么刚才曝光分低？”），不引入新空间/新维度假设，allow_recheck=false 并关联已有 assessment_id。",
        "3. 严格区分 user_observation（用户报告的现象，如“发糊”“过亮”，待原图核实）与 user_hypotheses（用户猜测的原因或排他假设，如“降噪太强”“只有天空过亮”），严禁混在一起或顺着附和。",
        "4. 若用户引入了新的空间假设（如“是不是只有天空过亮？”），即使已有整图评估记录，整图分也不够，必须设 mode='diagnose', needs_additional_check=true, requires_region_analysis=true，且 targets 同时包含被点名区域与其他局部区域。",
        "5. attributes 仅使用下方能力目录中的标准 capability id；口语词（如“发灰”）按口语词表保留多个候选；能力目录不支持的维度（如噪声/降噪/构图等）放入 unsupported_attributes。",
        "",
        "## 能力目录",
        *cap_lines,
        "",
        "## 口语词表",
        *(glossary_lines or ["- （无）"]),
    ])

    payload = {
        "cleaned_query": facts.cleaned_query,
        "input_cardinality": facts.input_cardinality,
        "images": [img.to_dict() for img in facts.images],
        "manual_region": facts.manual_region.to_dict() if facts.manual_region else None,
        "session_assessments": [a.to_dict() for a in facts.session_assessments],
        "same_image_assessment_ids": facts.same_image_assessment_ids,
        "latest_assessment_id": facts.latest_assessment_id,
        "glossary_hits": facts.glossary_hits,
        "catalog_hits": facts.catalog_hits,
        "explicit_constraints": facts.explicit_constraints,
    }
    user_prompt = "以下是第一步程序预解析得到的客观事实，请抽取结构化 TaskSpec：\n" + json.dumps(
        payload, ensure_ascii=False, indent=2
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def _extract_json_from_brain_reply(reply: Dict[str, Any]) -> Dict[str, Any]:
    """从 Brain 返回值（tool_calls 或 content 文本）中解析 JSON 字典。"""
    tool_calls = reply.get("tool_calls") or []
    for call in tool_calls:
        fn = call.get("function") or {}
        if fn.get("name") == "submit_task_spec" or len(tool_calls) == 1:
            raw_args = fn.get("arguments")
            if isinstance(raw_args, dict):
                return raw_args
            if isinstance(raw_args, str) and raw_args.strip():
                parsed = json.loads(raw_args)
                if isinstance(parsed, dict):
                    return parsed

    content = (reply.get("content") or "").strip()
    if not content:
        raise ValueError("LLM 返回内容为空，未包含 TaskSpec")

    # 剥离 ```json ... ``` 代码块
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", content, re.DOTALL | re.IGNORECASE)
    candidate = fence.group(1) if fence else content

    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        # 尝试截取最外层 JSON 对象
        start = candidate.find("{")
        end = candidate.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("LLM 返回文本中未找到合法 JSON 对象")
        parsed = json.loads(candidate[start:end + 1])

    if not isinstance(parsed, dict):
        raise ValueError("TaskSpec JSON 根节点必须为对象")
    return parsed


def _split_observation_and_hypotheses(
    cleaned_query: str,
    semantic_targets: Sequence[str],
    glossary_hits: Dict[str, List[str]],
) -> Tuple[Optional[str], List[str]]:
    """从自然语言提问中将“用户报告的现象”与“用户猜测的原因/空间假设”严格拆离。"""
    hypotheses: List[str] = []

    def add_hypothesis(raw: str) -> None:
        cleaned = raw.strip(" ，,。？！?!、的吧吗么")
        if cleaned and cleaned not in hypotheses:
            hypotheses.append(cleaned)

    # 1) “是不是...” 句式（如“是不是只有天空过亮？”）
    for match in re.finditer(r"是不是([^？?。！!]+)", cleaned_query):
        add_hypothesis(match.group(1))

    # 2) “是否...” 句式
    for match in re.finditer(r"是否([^？?。！!]+)", cleaned_query):
        add_hypothesis(match.group(1))

    # 3) 归因猜想：“是降噪太强吗？”、“这肯定是降噪太强吧”、“会不会是失焦？”
    for match in re.finditer(
        r"(?:难道是|会不会是|可能是|肯定是|应该是)([^？?，,。！!]+?)(?:吗|么|吧)?(?:[？?！!。]|$)",
        cleaned_query,
    ):
        cand = match.group(1).strip(" ，,。？！?!、")
        if cand and len(cand) >= 2 and not any(cand in h or h in cand for h in hypotheses):
            if not re.search(r"^(?:旧版|新版|原图|原版|基准)$", cand):
                add_hypothesis(cand)

    for match in re.finditer(
        r"(?:^|[，,；;？?\s])(?:还是|是)([^？?，,。！!]+?)(?:吗|么|吧)(?:[？?！!。]|$)",
        cleaned_query,
    ):
        cand = match.group(1).strip(" ，,。？！?!、")
        if not cand or len(cand) < 2:
            continue
        if any(cand in h or h in cand for h in hypotheses):
            continue
        if re.search(r"^(?:旧版|新版|原图|原版|基准)$", cand):
            continue
        add_hypothesis(cand)

    # 剥离假设子句，剩余部分用于提取用户观察到的客观现象
    obs_text = cleaned_query
    for h in hypotheses:
        obs_text = re.sub(
            r"(?:是不是|是否|难道是|会不会是|可能是|肯定是|应该是|是)?" + re.escape(h) + r"(?:吗|么|吧)?",
            " ",
            obs_text,
        )

    observations: List[str] = []

    def add_obs(text: str) -> None:
        val = text.strip()
        if val and val not in observations:
            observations.append(val)

    # 优先从非假设部分提取明确现象词
    phenomenon_rules: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
        ("发糊", ("发糊", "模糊", "糊了", "糊", "不清晰", "虚了")),
        ("过亮", ("过亮", "太亮", "偏亮", "过曝", "高光溢出", "死白")),
        ("偏暗", ("太暗", "偏暗", "过暗", "欠曝", "黑乎乎", "看不清暗部", "死黑")),
        ("发灰", ("发灰", "灰蒙蒙", "不通透", "发闷")),
        ("偏色", ("偏色", "发黄", "发蓝", "偏暖", "偏冷", "发绿", "色偏")),
        ("色彩异常", ("颜色寡淡", "颜色太艳", "过饱和", "偏淡")),
        ("噪点多", ("噪点", "噪声", "颗粒感")),
    )

    for label, cues in phenomenon_rules:
        if any(c in obs_text for c in cues):
            # 附加主体前缀更清晰（如“人像发糊”或“画面发糊”）
            if label == "发糊" and any(t in obs_text for t in ("人像", "人脸", "脸")):
                prefix = "人脸" if ("人脸" in obs_text or "脸" in obs_text) else "人像"
                add_obs(f"{prefix}发糊")
            else:
                add_obs(label)

    # 如果现象被包在“是不是只有天空过亮？”这样的单一问句中（剥离后 obs_text 为空），
    # 仍需把其中的可核实现象（如“天空过亮”）与排他假设（“只有天空过亮”）分开记录
    if not observations:
        for phrase in glossary_hits:
            add_obs(phrase)
        for label, cues in phenomenon_rules:
            if any(c in cleaned_query for c in cues):
                if semantic_targets and label in ("过亮", "偏暗", "发糊", "偏色"):
                    add_obs(f"{semantic_targets[0]}{label}")
                else:
                    add_obs(label)

    # 确保 user_observation 中不包含假设原因本身
    user_observation = "、".join(observations) if observations else None
    if user_observation:
        for h in hypotheses:
            if h == user_observation:
                # 仅在完全等同于排他假设时保留更基础的现象描述
                stripped = re.sub(r"^(?:只有|仅仅|只是)", "", h).strip()
                user_observation = stripped if stripped and stripped != h else None
                break

    return user_observation, hypotheses


def _detect_unsupported_terms(cleaned_query: str, catalog: Catalog) -> List[str]:
    """检测用户提及但当前能力目录不支持的维度。"""
    unsupported: List[str] = []
    for obj_key, label, cues in _KNOWN_POTENTIALLY_UNSUPPORTED:
        if any(cue in cleaned_query for cue in cues):
            if catalog.find(obj_key, preferred_task="single") is None and not any(
                catalog.find(cue, preferred_task="single") is not None for cue in cues
            ):
                if label not in unsupported:
                    unsupported.append(label)
    return unsupported


def _default_constraints_for_mode(
    mode: str,
    *,
    strict_scope: bool,
    batch_confirmed: bool = False,
    requires_region_analysis: bool = False,
    has_detail_defect: bool = False,
) -> TaskConstraints:
    if strict_scope or mode == "standard":
        return TaskConstraints(
            allow_recheck=False,
            max_extra_steps=0,
            allow_scope_expansion=False,
            require_original_resolution=has_detail_defect,
            require_confirmation=False,
            allow_causal_claim=False,
        )
    if mode == "inspect":
        return TaskConstraints(
            allow_recheck=True,
            max_extra_steps=2,
            allow_scope_expansion=True,
            require_original_resolution=False,
            require_confirmation=False,
            allow_causal_claim=False,
        )
    if mode == "diagnose":
        return TaskConstraints(
            allow_recheck=True,
            max_extra_steps=3,
            allow_scope_expansion=False,
            require_original_resolution=bool(requires_region_analysis or has_detail_defect),
            require_confirmation=False,
            allow_causal_claim=False,
        )
    if mode == "compare":
        return TaskConstraints(
            allow_recheck=False,
            max_extra_steps=0,
            allow_scope_expansion=False,
            require_original_resolution=False,
            require_confirmation=False,
            allow_causal_claim=False,
        )
    if mode == "batch":
        return TaskConstraints(
            allow_recheck=False,
            max_extra_steps=0,
            allow_scope_expansion=False,
            require_original_resolution=False,
            require_confirmation=not batch_confirmed,
            allow_causal_claim=False,
        )
    # followup
    return TaskConstraints(
        allow_recheck=False,
        max_extra_steps=0,
        allow_scope_expansion=False,
        require_original_resolution=False,
        require_confirmation=False,
        allow_causal_claim=False,
    )


def _extract_fallback(
    facts: PreparseFacts,
    catalog: Catalog,
    *,
    fallback_reason: Optional[str] = None,
) -> TaskSpec:
    """无 LLM 或 LLM 解析失败时的确定性安全降级抽取器。"""
    q = facts.cleaned_query
    ec = facts.explicit_constraints
    semantic_targets = list(ec.get("semantic_targets") or [])
    scene_hints = _extract_scene_hints(q)
    unsupported = _detect_unsupported_terms(q, catalog)
    user_observation, user_hypotheses = _split_observation_and_hypotheses(
        q, semantic_targets, facts.glossary_hits
    )

    # 选出最匹配的已有评估记录（优先同图，其次最近一次）
    matched_aid = (
        facts.same_image_assessment_ids[-1]
        if facts.same_image_assessment_ids
        else facts.latest_assessment_id
    )
    matched_ref = facts.get_assessment(matched_aid)
    evaluated_set = set(matched_ref.evaluated_capabilities) if matched_ref else set()

    # 判断是否引入了新空间假设（已有整图分不足以回答）
    introduces_new_spatial_check = bool(
        ec.get("spatial_hypothesis_cue")
        or (
            semantic_targets
            and matched_ref is not None
            and matched_ref.task == "single"
            and not matched_ref.has_regions_analysis
        )
    )
    if facts.manual_region is not None:
        introduces_new_spatial_check = False

    # 判定任务模式 mode
    strict_scope = bool(ec.get("strict_scope_cue"))
    needs_additional_check = False
    requires_region_analysis = False
    referenced_assessment_id: Optional[str] = None

    is_same_or_implicit_image = (facts.current_turn_image_count == 0) or bool(facts.same_image_assessment_ids)

    if facts.input_cardinality == "batch" or (ec.get("batch_cue") and facts.input_cardinality != "single"):
        mode = "batch"
    elif facts.input_cardinality == "pair" and not ec.get("independent_scoring_cue"):
        mode = "compare"
    elif strict_scope and not ec.get("diagnose_cue") and not introduces_new_spatial_check:
        mode = "standard"
    elif introduces_new_spatial_check:
        mode = "diagnose"
        needs_additional_check = True
        requires_region_analysis = True
        referenced_assessment_id = matched_aid
    elif (
        matched_ref is not None
        and is_same_or_implicit_image
        and facts.manual_region is None
        and not ec.get("inspect_cue")
        and not user_hypotheses
        and (
            ec.get("followup_cue")
            or (
                ec.get("diagnose_cue")
                and bool(facts.catalog_hits)
                and set(facts.catalog_hits).issubset(evaluated_set)
            )
            or (not facts.catalog_hits and not unsupported)
        )
    ):
        mode = "followup"
        referenced_assessment_id = matched_ref.assessment_id
        needs_additional_check = False
    elif ec.get("diagnose_cue") or bool(user_hypotheses):
        mode = "diagnose"
        needs_additional_check = True
        referenced_assessment_id = matched_aid if matched_ref else None
        if semantic_targets:
            requires_region_analysis = True
    elif ec.get("inspect_cue"):
        mode = "inspect"
        strict_scope = False
    else:
        mode = "standard"
        # 用户明确点名单个或少量维度且无全面/诊断语义时，偏向限项
        if facts.catalog_hits and not ec.get("inspect_cue") and ec.get("strict_scope_cue"):
            strict_scope = True

    # 组织 targets
    targets = list(semantic_targets)
    if facts.manual_region is not None:
        r = facts.manual_region
        targets.append(f"手工选区(x={r.x:g}, y={r.y:g}, w={r.width:g}, h={r.height:g})")

    # 空间排他假设（如“是不是只有天空过亮？”）必须同时检查被点名区域与其他局部区域
    if ec.get("spatial_exclusivity_cue") and semantic_targets:
        if "其他区域" not in targets:
            targets.append("其他区域")
        requires_region_analysis = True
        needs_additional_check = True

    # 人像模糊诊断时补全主体人脸关注目标（若仅写了“人像”未写“人脸”）
    if mode == "diagnose" and "人像" in targets and "人脸" not in targets:
        targets.append("人脸")

    # 组织 attributes
    attributes = list(facts.catalog_hits)
    if mode == "inspect" and not attributes:
        attributes = [c.id for c in catalog.general_set("single")]
    elif mode == "followup" and not attributes and matched_ref:
        attributes = list(matched_ref.evaluated_capabilities)

    has_detail_defect = bool(
        "clarity.single" in attributes
        or any(w in q for w in ("糊", "清晰", "细节", "发丝", "眼", "降噪", "噪点", "过亮", "过曝"))
    )

    constraints = _default_constraints_for_mode(
        mode,
        strict_scope=strict_scope,
        batch_confirmed=bool(ec.get("batch_confirmed")),
        requires_region_analysis=requires_region_analysis,
        has_detail_defect=has_detail_defect,
    )

    goal = _synthesize_goal(
        mode=mode,
        strict_scope=strict_scope,
        attributes=attributes,
        targets=targets,
        user_observation=user_observation,
        user_hypotheses=user_hypotheses,
        catalog=catalog,
        directional_compare=bool(ec.get("directional_compare_cue")),
    )

    return TaskSpec(
        mode=mode,
        strict_scope=strict_scope,
        goal=goal,
        raw_query=facts.raw_query,
        cleaned_query=facts.cleaned_query,
        targets=_dedupe(targets),
        attributes=_dedupe(attributes),
        unsupported_attributes=_dedupe(unsupported),
        glossary_mappings={k: list(v) for k, v in facts.glossary_hits.items()},
        user_observation=user_observation,
        user_hypotheses=_dedupe(user_hypotheses),
        scene_hints=scene_hints,
        constraints=constraints,
        images=list(facts.images),
        input_cardinality=facts.input_cardinality,
        manual_region=facts.manual_region,
        referenced_assessment_id=referenced_assessment_id,
        existing_assessment_ids=[a.assessment_id for a in facts.session_assessments],
        needs_additional_check=needs_additional_check,
        requires_region_analysis=requires_region_analysis,
        extraction_source="fallback",
        fallback_reason=fallback_reason,
    )


def _synthesize_goal(
    *,
    mode: str,
    strict_scope: bool,
    attributes: Sequence[str],
    targets: Sequence[str],
    user_observation: Optional[str],
    user_hypotheses: Sequence[str],
    catalog: Catalog,
    directional_compare: bool,
) -> str:
    attr_names = [
        catalog.get(cid).name if catalog.get(cid) else cid
        for cid in attributes
    ]
    attr_str = "、".join(attr_names) if attr_names else "默认综合画质"
    target_str = "、".join(targets) if targets else "整图"

    if mode == "standard":
        prefix = "仅评估" if strict_scope else "评估"
        return f"{prefix}{target_str}的{attr_str}"
    if mode == "inspect":
        return f"全面体检图像画质（{attr_str}），必要时按权限深入异常区域"
    if mode == "diagnose":
        obs_part = f"核查{user_observation}" if user_observation else f"诊断{target_str}的{attr_str}问题"
        hyp_part = f"，并独立检验假设（{'、'.join(user_hypotheses)}）" if user_hypotheses else ""
        return obs_part + hyp_part
    if mode == "compare":
        return "双图对比版本差异与优劣" if directional_compare else f"对比两张图的{attr_str}"
    if mode == "batch":
        return "批量版本回归检测与退步排查" if directional_compare else f"批量评估多张图像的{attr_str}"
    if mode == "followup":
        return f"基于已有评估记录解释{attr_str}结果"
    return f"评估{attr_str}"


def extract_task_spec_draft(
    facts: PreparseFacts,
    catalog: Catalog,
    brain: Optional[Brain] = None,
) -> TaskSpec:
    """第二步：通过共享基础大模型抽取结构化 TaskSpec，无 LLM 或失败时安全降级。"""
    if brain is None or isinstance(brain, OfflineBrain):
        reason = "no_llm_brain" if brain is None else "offline_brain"
        return _extract_fallback(facts, catalog, fallback_reason=reason)

    messages = build_intent_messages(facts, catalog)
    try:
        reply = brain.complete(messages, [TASK_SPEC_TOOL_SCHEMA])
        raw = _extract_json_from_brain_reply(reply)
    except Exception as exc:
        return _extract_fallback(facts, catalog, fallback_reason=f"llm_error: {type(exc).__name__}: {exc}")

    # 合并 LLM 结构化输出与第一步硬事实（硬事实以第一步为准）
    mode = str(raw.get("mode") or "standard").strip().lower()
    strict_scope = bool(raw.get("strict_scope", False))
    targets = [str(t).strip() for t in (raw.get("targets") or []) if str(t).strip()]
    attributes = [str(a).strip() for a in (raw.get("attributes") or []) if str(a).strip()]
    unsupported = [str(u).strip() for u in (raw.get("unsupported_attributes") or []) if str(u).strip()]

    user_obs_raw = raw.get("user_observation")
    user_observation = str(user_obs_raw).strip() if isinstance(user_obs_raw, str) and user_obs_raw.strip() else None
    user_hypotheses = [str(h).strip() for h in (raw.get("user_hypotheses") or []) if str(h).strip()]
    scene_hints = [str(s).strip() for s in (raw.get("scene_hints") or []) if str(s).strip()]

    raw_constraints = raw.get("constraints")
    if isinstance(raw_constraints, dict):
        constraints = TaskConstraints.from_dict(raw_constraints)
    else:
        constraints = _default_constraints_for_mode(
            mode if mode in VALID_MODES else "standard",
            strict_scope=strict_scope,
            batch_confirmed=bool(facts.explicit_constraints.get("batch_confirmed")),
        )

    ref_aid = raw.get("referenced_assessment_id")
    referenced_assessment_id = str(ref_aid).strip() if isinstance(ref_aid, str) and ref_aid.strip() else None

    return TaskSpec(
        mode=mode,
        strict_scope=strict_scope,
        goal=str(raw.get("goal") or "").strip(),
        raw_query=facts.raw_query,
        cleaned_query=facts.cleaned_query,
        targets=_dedupe(targets),
        attributes=_dedupe(attributes),
        unsupported_attributes=_dedupe(unsupported),
        glossary_mappings={k: list(v) for k, v in facts.glossary_hits.items()},
        user_observation=user_observation,
        user_hypotheses=_dedupe(user_hypotheses),
        scene_hints=_dedupe(scene_hints or _extract_scene_hints(facts.cleaned_query)),
        constraints=constraints,
        images=list(facts.images),
        input_cardinality=facts.input_cardinality,
        manual_region=facts.manual_region,
        referenced_assessment_id=referenced_assessment_id,
        existing_assessment_ids=[a.assessment_id for a in facts.session_assessments],
        needs_additional_check=bool(raw.get("needs_additional_check", False)),
        requires_region_analysis=bool(raw.get("requires_region_analysis", False)),
        extraction_source="llm",
        fallback_reason=None,
    )


# ====================================================================
# 第三步：程序校验与“最小追问”策略
# ====================================================================

_MAX_EXTRA_STEPS_CAP = 5


def validate_and_finalize(
    spec: TaskSpec,
    facts: PreparseFacts,
    catalog: Catalog,
) -> TaskSpec:
    """第三步：校验能力范围、强制硬事实与权限边界，并执行最小追问策略。"""
    notes = list(spec.validation_notes)
    defaults = list(spec.defaults_applied)
    ec = facts.explicit_constraints

    # 1) 重新锚定第一步硬事实，防止 LLM 改写客观元数据
    spec.raw_query = facts.raw_query
    spec.cleaned_query = facts.cleaned_query
    spec.images = list(facts.images)
    spec.input_cardinality = facts.input_cardinality
    spec.manual_region = facts.manual_region
    spec.existing_assessment_ids = [a.assessment_id for a in facts.session_assessments]
    if facts.glossary_hits:
        merged_glossary = dict(spec.glossary_mappings)
        for k, v in facts.glossary_hits.items():
            merged_glossary[k] = list(v)
        spec.glossary_mappings = merged_glossary

    # 2) 校验 mode 合法性与客观基数约束
    if spec.mode not in VALID_MODES:
        notes.append(f"非法模式 {spec.mode!r} 已回退为标准模式")
        spec.mode = "standard"

    if facts.input_cardinality == "batch" and spec.mode != "batch":
        notes.append(f"输入包含批量图像/目录，模式由 {spec.mode} 校正为 batch")
        spec.mode = "batch"
    elif facts.input_cardinality == "pair" and spec.mode in ("standard", "inspect") and not ec.get("independent_scoring_cue"):
        notes.append(f"检测到两张输入图片，模式由 {spec.mode} 校正为 compare")
        spec.mode = "compare"

    # 3) 校验并规范化 attributes 与 unsupported_attributes（严格对齐 catalog.py）
    preferred_task = "single"
    validated_attrs: List[str] = []
    unsupported_attrs: List[str] = []

    for raw_attr in spec.attributes:
        cap = catalog.find(raw_attr, preferred_task=preferred_task)
        if cap is not None:
            if cap.id not in validated_attrs:
                validated_attrs.append(cap.id)
        else:
            if raw_attr not in unsupported_attrs:
                unsupported_attrs.append(raw_attr)
            notes.append(f"请求维度 {raw_attr!r} 不在能力目录支持范围内，已移入 unsupported_attributes")

    for raw_unsup in spec.unsupported_attributes:
        cap = catalog.find(raw_unsup, preferred_task=preferred_task)
        if cap is not None:
            if cap.id not in validated_attrs:
                validated_attrs.append(cap.id)
            notes.append(f"维度 {raw_unsup!r} 实际已在能力目录中（{cap.id}），已移回 attributes")
        else:
            if raw_unsup not in unsupported_attrs:
                unsupported_attrs.append(raw_unsup)

    # 补全口语词表命中的候选维度（如“发灰”映射的多个候选）
    for phrase, cap_ids in facts.glossary_hits.items():
        for cid in cap_ids:
            cap = catalog.get(cid)
            if cap and cap.id not in validated_attrs:
                validated_attrs.append(cap.id)

    # 4) 校验 referenced_assessment_id，防止幻觉 ID；并拦截“新空间假设被误判为纯 followup”
    valid_session_ids = {a.assessment_id for a in facts.session_assessments}
    if spec.referenced_assessment_id and spec.referenced_assessment_id not in valid_session_ids:
        notes.append(f"忽略不存在的 assessment_id={spec.referenced_assessment_id!r}")
        spec.referenced_assessment_id = None

    if spec.referenced_assessment_id is None and spec.mode in ("followup", "diagnose"):
        if facts.same_image_assessment_ids:
            spec.referenced_assessment_id = facts.same_image_assessment_ids[-1]
        elif facts.latest_assessment_id and facts.current_turn_image_count == 0:
            spec.referenced_assessment_id = facts.latest_assessment_id

    ref = facts.get_assessment(spec.referenced_assessment_id)

    if spec.mode == "followup":
        if ref is None:
            notes.append("当前会话无可用历史评估记录，mode 由 followup 转为 standard")
            spec.mode = "standard"
        else:
            # 关键校验：若引入了新空间假设（如“是不是只有天空过亮？”），旧整图分不够，必须升级为 diagnose 补查局部
            has_new_spatial_need = bool(
                spec.needs_additional_check
                or spec.requires_region_analysis
                or ec.get("spatial_hypothesis_cue")
                or (
                    ec.get("semantic_targets")
                    and ref.task == "single"
                    and not ref.has_regions_analysis
                )
            )
            if has_new_spatial_need:
                notes.append("检测到新空间假设，已有整图记录不足以回答，已升级为 diagnose 并要求局部补查")
                spec.mode = "diagnose"
                spec.needs_additional_check = True
                spec.requires_region_analysis = True
                for t in ec.get("semantic_targets") or []:
                    if t not in spec.targets:
                        spec.targets.append(t)
                if ec.get("spatial_exclusivity_cue") and "其他区域" not in spec.targets:
                    spec.targets.append("其他区域")

    # 5) 填充默认评估维度（仅在非严格空项且并非纯不支持维度请求时）
    if not validated_attrs and not unsupported_attrs:
        if spec.mode == "followup" and ref and ref.evaluated_capabilities:
            validated_attrs = [c for c in ref.evaluated_capabilities if catalog.get(c)]
        elif spec.mode in ("inspect", "standard", "compare", "batch"):
            validated_attrs = [c.id for c in catalog.general_set("single")]
            defaults.append("未指定具体维度，默认评估能力目录中的全部综合默认项")

    spec.attributes = validated_attrs
    spec.unsupported_attributes = unsupported_attrs

    # 6) 强制执行权限与预算边界（程序硬护栏）
    if ec.get("strict_scope_cue") and spec.mode == "standard":
        spec.strict_scope = True

    if spec.strict_scope:
        if spec.constraints.allow_recheck or spec.constraints.max_extra_steps > 0 or spec.constraints.allow_scope_expansion:
            notes.append("strict_scope=True，已强制关闭 allow_recheck、allow_scope_expansion 并将 max_extra_steps 归零")
        spec.constraints.allow_recheck = False
        spec.constraints.max_extra_steps = 0
        spec.constraints.allow_scope_expansion = False
    elif spec.mode == "inspect":
        spec.strict_scope = False
        spec.constraints.allow_recheck = True
        if spec.constraints.max_extra_steps < 1:
            spec.constraints.max_extra_steps = 2
        spec.constraints.allow_scope_expansion = True
    elif spec.mode == "diagnose":
        spec.constraints.allow_recheck = True
        if spec.constraints.max_extra_steps < 1:
            spec.constraints.max_extra_steps = 3
        spec.constraints.allow_causal_claim = False
        spec.needs_additional_check = True
    elif spec.mode == "batch":
        spec.constraints.allow_recheck = False
        spec.constraints.max_extra_steps = 0
        spec.constraints.require_confirmation = not bool(ec.get("batch_confirmed"))
    elif spec.mode == "followup":
        spec.constraints.allow_recheck = False
        spec.constraints.max_extra_steps = 0
        spec.needs_additional_check = False

    spec.constraints.max_extra_steps = max(0, min(int(spec.constraints.max_extra_steps), _MAX_EXTRA_STEPS_CAP))

    # 手工选区确保进入 targets
    if spec.manual_region is not None and not any("手工选区" in t for t in spec.targets):
        r = spec.manual_region
        spec.targets.append(f"手工选区(x={r.x:g}, y={r.y:g}, w={r.width:g}, h={r.height:g})")

    # 补全 goal（若 LLM 留空）
    if not spec.goal:
        spec.goal = _synthesize_goal(
            mode=spec.mode,
            strict_scope=spec.strict_scope,
            attributes=spec.attributes,
            targets=spec.targets,
            user_observation=spec.user_observation,
            user_hypotheses=spec.user_hypotheses,
            catalog=catalog,
            directional_compare=bool(ec.get("directional_compare_cue")),
        )

    # 7) 最小追问策略：只有答案会改变下一步动作时才追问
    reasons: List[str] = []
    question: Optional[str] = None
    options: List[str] = []

    is_pure_unsupported = bool(spec.unsupported_attributes) and not spec.attributes

    if spec.input_cardinality == "none" and not (spec.mode == "followup" and spec.referenced_assessment_id) and not is_pure_unsupported:
        reasons.append("missing_image")
        if spec.mode == "batch":
            reasons.append("batch_scope_unconfirmed")
            question = "请先提供要批量评估的图片路径或文件夹，并确认评估范围与对比基准（默认评估全部综合项）。"
            options = [
                "提供文件夹路径并按全部默认项评估",
                "分别提供旧版基准目录与新版目录做回归对比",
            ]
        else:
            question = "请先上传需要评估的图片，或直接提供图片路径。"
            options = ["上传单张图片进行评估", "上传两张图片进行双图对比"]
    elif spec.mode == "batch" and spec.constraints.require_confirmation:
        reasons.append("batch_scope_unconfirmed")
        is_regression = bool(ec.get("directional_compare_cue"))
        if is_regression:
            reasons.append("regression_baseline_unconfirmed")
        total_hint = _format_batch_scope(spec.images)
        attr_names = "、".join(
            catalog.get(c).name if catalog.get(c) else c for c in spec.attributes
        ) or "全部默认项"
        if is_regression:
            question = (
                f"检测到批量回归任务（{total_hint}），当前拟评维度：{attr_names}。"
                f"请确认评估范围并说明旧版基准与新版图片的配对关系，确认后开始执行。"
            )
            options = [
                f"确认范围（{total_hint}），并补充旧版基准目录/配对规则后按 {attr_names} 执行",
                f"仅对当前这批图片按 {attr_names} 做统一基线评估（不做配对退步判定）",
                "仅评估指定维度（如清晰度、曝光）",
            ]
        else:
            question = (
                f"检测到批量评估任务（{total_hint}），耗时可能较长。拟评估维度：{attr_names}。"
                f"请回复“确认”开始，或指定要调整的图片范围/评估维度。"
            )
            options = [
                f"确认，按全部默认项（{attr_names}）评估",
                "调整评估维度后再开始",
            ]
    elif (
        spec.mode == "compare"
        and ec.get("directional_compare_cue")
        and not ec.get("baseline_specified")
        and len(spec.images) == 2
    ):
        reasons.append("compare_baseline_unclear")
        name_a = Path(spec.images[0].path).name or "图 A"
        name_b = Path(spec.images[1].path).name or "图 B"
        question = (
            f"双图版本对比需要明确哪张是基准（旧版/处理前）："
            f"默认将第一张（{name_a}）作为基准图 A、第二张（{name_b}）作为新版图 B，是否按此执行？"
        )
        options = [
            f"默认：{name_a} 为基准（图 A），{name_b} 为新版（图 B）",
            f"对调：{name_b} 为基准（图 A），{name_a} 为新版（图 B）",
            "不区分基准，直接对比两图各项画质差异",
        ]
    else:
        # 其余情况带默认条件直接继续，不打断用户
        if spec.mode == "compare" and len(spec.images) == 2 and not ec.get("baseline_specified"):
            name_a = Path(spec.images[0].path).name or "图 A"
            name_b = Path(spec.images[1].path).name or "图 B"
            defaults.append(f"默认按输入顺序将 {name_a} 作为图 A、{name_b} 作为图 B 进行对比")
        if spec.mode == "diagnose" and spec.input_cardinality == "single" and spec.user_hypotheses:
            defaults.append("当前为单图输入，将先核实可观测现象并检验替代解释，缺乏同源对照时保留成因不确定性")

    spec.clarification_needed = bool(reasons)
    spec.clarification_reasons = reasons
    spec.clarification_question = question
    spec.clarification_options = options
    spec.defaults_applied = _dedupe(defaults)
    spec.validation_notes = notes
    return spec


def _format_batch_scope(images: Sequence[ImageMeta]) -> str:
    dirs = [img for img in images if img.is_dir]
    files = [img for img in images if not img.is_dir]
    parts: List[str] = []
    if dirs:
        known_counts = [d.image_count for d in dirs if d.image_count is not None]
        if known_counts:
            parts.append(f"{len(dirs)} 个文件夹共 {sum(known_counts)} 张图")
        else:
            parts.append(f"{len(dirs)} 个文件夹")
    if files:
        parts.append(f"{len(files)} 张图片")
    return "、".join(parts) if parts else "待确认路径"


# ====================================================================
# 对外入口：IntentParser 与 parse_intent
# ====================================================================


class IntentParser:
    """IQAgent 三步需求理解流水线封装。"""

    def __init__(self, catalog: Catalog, brain: Optional[Brain] = None):
        self.catalog = catalog
        self.brain = brain

    def parse(
        self,
        user_text: str,
        *,
        image_paths: Optional[Sequence[str]] = None,
        region: Optional[Dict[str, Any]] = None,
        messages: Optional[Sequence[Dict[str, Any]]] = None,
        existing_assessments: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> TaskSpec:
        facts = preparse_input(
            user_text,
            self.catalog,
            image_paths=image_paths,
            region=region,
            messages=messages,
            existing_assessments=existing_assessments,
        )
        draft = extract_task_spec_draft(facts, self.catalog, brain=self.brain)
        return validate_and_finalize(draft, facts, self.catalog)


def parse_intent(
    user_text: str,
    catalog: Catalog,
    *,
    brain: Optional[Brain] = None,
    image_paths: Optional[Sequence[str]] = None,
    region: Optional[Dict[str, Any]] = None,
    messages: Optional[Sequence[Dict[str, Any]]] = None,
    existing_assessments: Optional[Sequence[Dict[str, Any]]] = None,
) -> TaskSpec:
    """一次性执行完整三步需求理解流水线，返回经过校验与最小追问判定的 TaskSpec。"""
    return IntentParser(catalog, brain=brain).parse(
        user_text,
        image_paths=image_paths,
        region=region,
        messages=messages,
        existing_assessments=existing_assessments,
    )
