"""能力中心：拿到一张图和要评的能力，找到对应实现、调用、换算分数、记录过程。

这是整个框架的核心。对话外壳（dsh、内置命令行、网页）都通过 tools.py 调用这里，
自己不直接碰模型。

对应的需求：
- F1 / F2 / F3  笼统评估评全部，点名只评一项，目录里没有的如实说明
- F4            分数统一换算到 0–100
- F7            偏向（偏暗 / 偏亮、偏暖 / 偏冷）
- F9            同一张图重复评估结果一致（缓存）
- F10           单项失败不影响其他项
- F16 / F17     每次评估的过程和版本都记录到 data/runs/
- F18           不满足适用条件时不给结论并说明原因

挂载：能力目录里的项目（整体质量和各属性）都默认启用。实验室自己的模型在网页“特色模型”页上显示为特色模型卡片，
默认挂载；用户取消挂载后，该项改由基础实现来评。取消挂载的记录存在 data/mounts.json，所有外壳共用。
"""

import csv
import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from PIL import Image

from .catalog import Capability, Catalog
from .config import Settings, load_settings
from .implementations import Implementation, choose_implementation, load_implementations

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp"}

# 单项结果的状态
OK = "ok"                          # 取得结果
FAILED = "failed"                  # 调用失败（F10）
NOT_APPLICABLE = "not_applicable"  # 不满足适用条件（F18）
NO_IMPLEMENTATION = "no_implementation"  # 目录里有这项能力，但还没有可用的实现
NOT_MOUNTED = "not_mounted"       # 这项能力只有实验室模型，而用户取消了挂载


@dataclass
class CapabilityResult:
    capability: str
    name: str
    status: str
    score: Optional[int] = None          # 0–100
    direction: Optional[str] = None      # 中文，例如 偏暗
    explanation: Optional[str] = None    # 模型自带的文字解释
    reason: Optional[str] = None         # 失败或不适用的原因
    # 以下只写进记录，不给大脑和观众看（F4 不展示原始分数）
    implementation: Optional[str] = None
    implementation_version: Optional[str] = None
    definition_version: Optional[str] = None
    procedure_version: Optional[str] = None
    raw_output: Optional[Dict[str, Any]] = None
    elapsed_ms: Optional[int] = None
    mock: bool = False                   # 结果是否来自 mock 实现

    def public_view(self) -> Dict[str, Any]:
        view = {"capability": self.capability, "name": self.name, "status": self.status}
        for key in ("score", "direction", "explanation", "reason"):
            value = getattr(self, key)
            if value is not None:
                view[key] = value
        return view


@dataclass
class Assessment:
    id: str
    created_at: str
    image_path: str
    image_sha256: str
    width: int
    height: int
    image_format: str
    results: List[CapabilityResult] = field(default_factory=list)
    not_supported: List[str] = field(default_factory=list)   # 用户问到、但目录里没有的能力（F3）

    def public_view(self) -> Dict[str, Any]:
        """给大脑和用户看的结果：只有统一分制的分数、偏向、解释，没有原始输出。"""
        view = {
            "assessment_id": self.id,
            "image": self.image_path,
            "size": f"{self.width}x{self.height}",
            "results": [r.public_view() for r in self.results],
        }
        if self.not_supported:
            view["not_supported"] = self.not_supported
        if any(r.mock for r in self.results):
            view["note"] = "部分或全部结果来自 mock 实现，仅用于演示框架，不代表真实模型的判断"
        return view

    def record_view(self) -> Dict[str, Any]:
        """写进记录的完整内容，包括原始输出和各项版本。"""
        return asdict(self)

    @classmethod
    def from_record(cls, data: Dict[str, Any]) -> "Assessment":
        results = [CapabilityResult(**r) for r in data.pop("results", [])]
        return cls(results=results, **data)


class Hub:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.catalog = Catalog.load(settings.capabilities_dir)
        self.implementations: List[Implementation] = load_implementations(settings.implementations_dir)
        self._cache: Dict[tuple, CapabilityResult] = {}
        self._assessments: Dict[str, Assessment] = {}

    @classmethod
    def from_env(cls) -> "Hub":
        return cls(load_settings())

    # ---------- 查询 ----------

    def implementations_for(self, capability_id: str) -> List[Implementation]:
        return [impl for impl in self.implementations if impl.capability == capability_id]

    def overview(self) -> Dict[str, Any]:
        """目前能评什么。给大脑用来判断能不能做、追问时给什么选项（F3、F24）。"""
        capabilities = []
        for cap in self.catalog.capabilities.values():
            impl = self.choose(cap.id)
            capabilities.append({
                "id": cap.id,
                "name": cap.name,
                "task": cap.task_name,
                "description": cap.description,
                "aliases": cap.aliases,
                "outputs_direction": list(cap.direction_labels.values()) or None,
                "in_general_assessment": cap.include_in_general,
                "available": impl is not None,
            })
        return {"capabilities": capabilities, "glossary": self.catalog.glossary}

    def choose(self, capability_id: str, respect_mounts: bool = True) -> Optional[Implementation]:
        """这项能力现在由哪个实现来评。"""
        unmounted = self.unmounted_ids() if respect_mounts else []
        return choose_implementation(self.implementations_for(capability_id), unmounted)

    def capability_page(self) -> Dict[str, Any]:
        """网页“特色模型”页的内容：特色模型卡片，以及各项能力目前由谁来评。只给用户看，不给大脑。"""
        unmounted = self.unmounted_ids()
        cards = []
        for impl in self.implementations:
            cap = self.catalog.get(impl.capability)
            if not impl.is_card or not impl.enabled or cap is None:
                continue
            cards.append({
                "id": impl.id, "name": impl.name, "description": impl.description,
                "capability": cap.id, "capability_name": cap.name,
                "version": impl.version, "author": impl.author, "source": impl.source,
                "mock": impl.mock, "mounted": impl.id not in unmounted,
            })
        capabilities = []
        for cap in self.catalog.capabilities.values():
            impl = self.choose(cap.id)
            capabilities.append({
                "id": cap.id, "name": cap.name, "task": cap.task_name, "description": cap.description,
                "evaluated_by": None if impl is None else {
                    "name": impl.name, "is_card": impl.is_card, "mock": impl.mock},
            })
        return {"cards": cards, "capabilities": capabilities}

    # ---------- 挂载（只针对实验室模型的特色模型卡片） ----------

    @property
    def mounts_file(self) -> Path:
        return self.settings.data_dir / "mounts.json"

    def unmounted_ids(self) -> List[str]:
        """用户取消挂载的实现 id。每次都重新读文件，这样网页里改了，dsh 那边的服务也立刻知道。"""
        if not self.mounts_file.exists():
            return []  # 默认全部挂载
        return json.loads(self.mounts_file.read_text(encoding="utf-8")).get("unmounted", [])

    def set_mounted(self, implementation_id: str, mounted: bool) -> None:
        impl = next((i for i in self.implementations if i.id == implementation_id), None)
        if impl is None or not impl.is_card:
            raise KeyError(f"没有名为 {implementation_id} 的实验室模型")
        ids = [i for i in self.unmounted_ids() if i != implementation_id]
        if not mounted:
            ids.append(implementation_id)
        self.mounts_file.parent.mkdir(parents=True, exist_ok=True)
        self.mounts_file.write_text(json.dumps({"unmounted": ids}, ensure_ascii=False, indent=2), encoding="utf-8")

    def resolve_path(self, path: str) -> Path:
        """用户给的路径可能是相对路径或带 ~，统一成绝对路径。"""
        p = Path(path.strip().strip("'\"")).expanduser()
        if not p.is_absolute():
            p = self.settings.workspace / p
        return p.resolve()

    # ---------- 单图评估 ----------

    def assess(self, image_path: str, capabilities: Optional[List[str]] = None,
               respect_mounts: bool = True) -> Assessment:
        """评估一张图。capabilities 为空时按笼统评估处理（F1），否则只评点名的（F2）。
        respect_mounts=False 时不看挂载状态（命令行 iqagent assess 用来调试）。"""
        path = self.resolve_path(image_path)
        if not path.is_file():
            raise FileNotFoundError(f"找不到图片：{path}")
        width, height, image_format = _read_image_info(path)
        sha256 = _file_sha256(path)

        selected, not_supported = self._select_capabilities(capabilities)
        assessment = Assessment(
            id=_new_assessment_id(),
            created_at=datetime.now().isoformat(timespec="seconds"),
            image_path=str(path),
            image_sha256=sha256,
            width=width,
            height=height,
            image_format=image_format,
            not_supported=not_supported,
        )
        for cap in selected:
            assessment.results.append(self._assess_one(cap, path, sha256, width, height, image_format, respect_mounts))

        self._save(assessment)
        return assessment

    def _select_capabilities(self, requested: Optional[List[str]]):
        if not requested:
            return self.catalog.general_set(), []
        selected, not_supported = [], []
        for item in requested:
            cap = self.catalog.find(item)
            if cap is None:
                not_supported.append(item)
            elif cap not in selected:
                selected.append(cap)
        return selected, not_supported

    def _assess_one(self, cap: Capability, path: Path, sha256: str,
                    width: int, height: int, image_format: str, respect_mounts: bool = True) -> CapabilityResult:
        result = CapabilityResult(capability=cap.id, name=cap.name, status=OK,
                                  definition_version=cap.version, procedure_version=cap.procedure_version)

        impl = self.choose(cap.id, respect_mounts)
        if impl is None:
            if self.choose(cap.id, respect_mounts=False) is not None:
                result.status = NOT_MOUNTED
                result.reason = f"{cap.name}只有实验室模型，而它已被取消挂载；可以在网页的“特色模型”页重新挂载"
            else:
                result.status = NO_IMPLEMENTATION
                result.reason = "这项能力目前还没有可用的实现"
            return result
        result.implementation = impl.id
        result.implementation_version = impl.version
        result.mock = impl.mock

        reason = impl.check_applicable(width, height, image_format)
        if reason:
            result.status = NOT_APPLICABLE
            result.reason = reason
            return result

        cache_key = (sha256, cap.id, cap.procedure_version, impl.id, impl.version)
        if cache_key in self._cache:
            return self._cache[cache_key]

        started = time.monotonic()
        try:
            raw = impl.run(path)
            parsed = impl.parse(raw)
        except Exception as error:  # 单项失败不影响其他项（F10）
            result.status = FAILED
            result.reason = f"该项本次未取得结果（{type(error).__name__}: {error}）"
            result.elapsed_ms = int((time.monotonic() - started) * 1000)
            return result

        result.elapsed_ms = int((time.monotonic() - started) * 1000)
        result.raw_output = raw
        result.score = parsed.score
        result.explanation = parsed.explanation
        if parsed.direction is not None:
            result.direction = cap.direction_labels.get(parsed.direction, parsed.direction)
        self._cache[cache_key] = result
        return result

    # ---------- 批量评估 ----------

    def collect_images(self, paths: Iterable[str]) -> List[Path]:
        """把文件和文件夹展开成图片列表。文件夹只看第一层。"""
        images: List[Path] = []
        for item in paths:
            p = self.resolve_path(item)
            if p.is_dir():
                images.extend(sorted(f for f in p.iterdir() if f.suffix.lower() in IMAGE_EXTENSIONS))
            elif p.is_file():
                images.append(p)
            else:
                raise FileNotFoundError(f"找不到：{p}")
        return images

    def assess_batch(self, paths: List[str], capabilities: Optional[List[str]] = None) -> Dict[str, Any]:
        """批量评估，结果写成一张 CSV 表，返回汇总。"""
        images = self.collect_images(paths)
        if not images:
            raise ValueError("没有找到图片")

        assessments, errors = [], []
        for image in images:
            try:
                assessments.append(self.assess(str(image), capabilities))
            except Exception as error:
                errors.append({"image": str(image), "reason": str(error)})

        csv_path = self._write_batch_csv(assessments)
        return {
            "image_count": len(images),
            "assessed": len(assessments),
            "errors": errors,
            "csv": str(csv_path),
            "summary": _summarize_batch(assessments),
            "assessment_ids": [a.id for a in assessments],
        }

    def _write_batch_csv(self, assessments: List[Assessment]) -> Path:
        self.settings.reports_dir.mkdir(parents=True, exist_ok=True)
        path = self.settings.reports_dir / f"batch-{datetime.now():%Y%m%d-%H%M%S}.csv"
        names = []
        for a in assessments:
            for r in a.results:
                if r.name not in names:
                    names.append(r.name)
        with path.open("w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig：Excel 打开不乱码
            writer = csv.writer(f)
            writer.writerow(["图片", "评估编号"] + names)
            for a in assessments:
                by_name = {r.name: r for r in a.results}
                row = [a.image_path, a.id]
                for name in names:
                    r = by_name.get(name)
                    row.append(_cell_text(r))
                writer.writerow(row)
        return path

    # ---------- 记录 ----------

    def _save(self, assessment: Assessment) -> None:
        self._assessments[assessment.id] = assessment
        self.settings.runs_dir.mkdir(parents=True, exist_ok=True)
        path = self.settings.runs_dir / f"{assessment.id}.json"
        path.write_text(json.dumps(assessment.record_view(), ensure_ascii=False, indent=2), encoding="utf-8")

    def get(self, assessment_id: str) -> Assessment:
        """取回之前的评估结果，用于追问时不重新评估（F22）。"""
        if assessment_id in self._assessments:
            return self._assessments[assessment_id]
        path = self.settings.runs_dir / f"{assessment_id}.json"
        if not path.exists():
            raise KeyError(f"找不到评估记录 {assessment_id}")
        assessment = Assessment.from_record(json.loads(path.read_text(encoding="utf-8")))
        self._assessments[assessment_id] = assessment
        return assessment


# ---------- 小工具函数 ----------

def _read_image_info(path: Path):
    """只读文件头取尺寸和格式，不解码整张图，大图也很快。"""
    try:
        with Image.open(path) as img:
            return img.width, img.height, (img.format or path.suffix.lstrip(".")).lower()
    except Exception as error:
        raise ValueError(f"无法读取图片 {path.name}：{error}") from error


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _new_assessment_id() -> str:
    return f"{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


def _cell_text(result: Optional[CapabilityResult]) -> str:
    if result is None:
        return ""
    if result.status != OK:
        return {FAILED: "未取得结果", NOT_APPLICABLE: "不适用", NO_IMPLEMENTATION: "暂无实现",
            NOT_MOUNTED: "未挂载"}[result.status]
    text = str(result.score) if result.score is not None else ""
    if result.direction:
        text += f"（{result.direction}）"
    return text


def _summarize_batch(assessments: List[Assessment]) -> List[Dict[str, Any]]:
    """每项能力的平均分，以及分数最低的 5 张图。"""
    by_capability: Dict[str, List] = {}
    for a in assessments:
        for r in a.results:
            if r.status == OK and r.score is not None:
                by_capability.setdefault(r.name, []).append((r.score, a.image_path))
    summary = []
    for name, items in by_capability.items():
        items.sort()
        summary.append({
            "name": name,
            "count": len(items),
            "average": round(sum(s for s, _ in items) / len(items), 1),
            "lowest": [{"image": img, "score": s} for s, img in items[:5]],
        })
    return summary
