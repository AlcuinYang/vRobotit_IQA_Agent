"""能力中心：拿到图片和要评的能力，找到对应实现、并发调用、换算分数、持久化缓存、记录完整过程。

这是整个框架的核心。对话外壳（内置网页、内置命令行、dsh / Claude Code 等 MCP 客户端）都通过 tools.py 调用这里，
自己不直接碰模型。

对应的需求：
- F1 / F2 / F3  笼统评估评全部，点名只评一项，目录里没有的如实说明
- F4            分数统一换算到 0–100
- F7            偏向（偏暗 / 偏亮、偏暖 / 偏冷）
- F9            同一张图重复评估结果一致（内存 + SQLite 持久化双层缓存）
- F10           单项失败不影响其他项
- F16 / F17     每次评估的过程（模型原始输出、版本、大脑合成报告与一致性核查）都记录到 data/runs/
- F18           不满足适用条件时不给结论并说明原因
- §3.4 / §6     多任务架构：原生或组合支持单图评价（single）、局部区域评价（region）、双图对比（pair）
                以及支持并发与断点续跑的批量评估（batch）
"""

import concurrent.futures
from contextvars import copy_context
import csv
import hashlib
import json
import os
import re
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

from PIL import Image

from .cache import PersistentCache, fresh_results
from .catalog import Capability, Catalog
from .config import Settings, load_settings
from .implementations import (
    Implementation,
    RegionBox,
    TaskInput,
    choose_implementation,
    load_implementations,
)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp"}

# 单项结果的状态
OK = "ok"                                # 取得结果
FAILED = "failed"                        # 调用失败（F10）
NOT_APPLICABLE = "not_applicable"        # 不满足适用条件（F18）
NO_IMPLEMENTATION = "no_implementation"  # 目录里有这项能力，但还没有可用的实现
NOT_MOUNTED = "not_mounted"              # 这项能力只有实验室模型，而用户取消了挂载

# 用于 F16 非阻塞排查的调优参数建议关键词（PRD F6：本阶段只描述画质表现，不给参数调整建议）
_ADVICE_HINT_WORDS = ("建议调", "拉高曲线", "降低ISO", "提高曝光补偿", "后期拉", "建议在Lightroom", "建议在PS")


@dataclass
class CapabilityResult:
    capability: str
    name: str
    status: str
    score: Optional[int] = None          # 0–100（单图 / 局部）
    direction: Optional[str] = None      # 中文，例如 偏暗
    explanation: Optional[str] = None    # 模型自带或组合生成的客观说明
    reason: Optional[str] = None         # 失败或不适用的原因
    # 双图对比扩展字段（task == "pair" 时使用）
    winner: Optional[str] = None         # "a" / "b" / "tie"
    score_a: Optional[int] = None
    score_b: Optional[int] = None
    delta: Optional[int] = None          # score_b - score_a
    direction_a: Optional[str] = None
    direction_b: Optional[str] = None
    # 能力组合标记（PRD §3.4）
    composed: bool = False
    composition: Optional[str] = None    # 例如 "crop+single" 或 "single_x2+diff"
    # 以下只写进记录供 F16 回看排查，不在 public_view 中暴露原始分数（F4）
    implementation: Optional[str] = None
    implementation_version: Optional[str] = None
    definition_version: Optional[str] = None
    procedure_version: Optional[str] = None
    raw_output: Optional[Dict[str, Any]] = None
    elapsed_ms: Optional[int] = None
    mock: bool = False                   # 结果是否来自 mock 实现

    def public_view(self) -> Dict[str, Any]:
        view: Dict[str, Any] = {"capability": self.capability, "name": self.name, "status": self.status}
        for key in (
            "score", "direction", "explanation", "reason",
            "winner", "score_a", "score_b", "delta", "direction_a", "direction_b",
        ):
            value = getattr(self, key)
            if value is not None:
                view[key] = value
        if self.composed:
            view["composed"] = True
            if self.composition is not None:
                view["composition"] = self.composition
        return view

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CapabilityResult":
        valid = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in data.items() if k in valid}
        return cls(**filtered)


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
    task: str = "single"                                     # single / region / pair
    second_image: Optional[Dict[str, Any]] = None            # pair 任务时的图 B 信息
    region: Optional[Dict[str, int]] = None                  # region 任务时的裁剪区域 {x, y, width, height}
    syntheses: List[Dict[str, Any]] = field(default_factory=list)  # F16：大脑整合生成的报告与一致性排查记录

    def public_view(self) -> Dict[str, Any]:
        """给大脑和用户看的结果：只有统一分制的分数、偏向、对比结论、解释，没有原始输出。"""
        view: Dict[str, Any] = {
            "assessment_id": self.id,
            "image": self.image_path,
            "size": f"{self.width}x{self.height}",
            "results": [r.public_view() for r in self.results],
        }
        if self.task != "single":
            view["task"] = self.task
        if self.region is not None:
            view["region"] = self.region
        if self.second_image is not None:
            view["image_b"] = self.second_image["image_path"]
            view["size_b"] = f"{self.second_image['width']}x{self.second_image['height']}"
        if self.not_supported:
            view["not_supported"] = self.not_supported
        if any(r.mock for r in self.results):
            view["note"] = "部分或全部结果来自 mock 实现，仅用于演示框架，不代表真实模型的判断"
        return view

    def record_view(self) -> Dict[str, Any]:
        """写进记录的完整内容，包括原始输出、各项版本及大脑合成记录（F16 / F17）。"""
        return asdict(self)

    @classmethod
    def from_record(cls, data: Dict[str, Any]) -> "Assessment":
        copied = dict(data)
        raw_results = copied.pop("results", [])
        results = [CapabilityResult.from_dict(r) for r in raw_results]
        valid = {f.name for f in fields(cls)} - {"results"}
        filtered = {k: v for k, v in copied.items() if k in valid}
        return cls(results=results, **filtered)


def _missing_targets(targets: List[str], regions: List[Any]) -> List[str]:
    """找出点名了但没有定位到的目标。区域名或去重并入的别名与目标名相同或互相包含，都算找到。"""
    names = []
    for reg in regions:
        names.append(reg.label)
        names.extend(reg.aliases)
    names = [n.strip() for n in names if n and n.strip()]
    return [t for t in targets if not any(t == n or t in n or n in t for n in names)]


class Hub:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.catalog = Catalog.load(settings.capabilities_dir)
        self.implementations: List[Implementation] = load_implementations(settings.implementations_dir)
        self._cache: Dict[tuple, CapabilityResult] = {}
        self._disk_cache = PersistentCache(settings.cache_db)
        self._assessments: Dict[str, Assessment] = {}
        self._lock = threading.RLock()

    @classmethod
    def from_env(cls) -> "Hub":
        return cls(load_settings())

    def go_offline(self) -> None:
        """离线模式：清空大模型的 key，不调用任何外部接口（多模态基础评估会自动让位给本地实现）。
        网页和命令行的 --offline 都走这里，保证两边行为一致。"""
        self.settings.llm_api_key = ""
        self.settings.vlm_api_key = ""

    # ---------- 查询 ----------

    def implementations_for(self, capability_id: str) -> List[Implementation]:
        return [impl for impl in self.implementations if impl.capability == capability_id]

    def _available_candidates(self, capability_id: str) -> List[Implementation]:
        candidates = [
            impl for impl in self.implementations_for(capability_id)
            if all(os.environ.get(key, "").strip() for key in impl.call.get("required_env", []))
        ]
        if not (self.settings.vlm_api_key or self.settings.llm_api_key):
            candidates = [impl for impl in candidates if impl.kind != "api_skill"]
        return candidates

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
        return {
            "capabilities": capabilities,
            "supported_tasks": [
                "单图评价 (assess_image)",
                "局部区域评价 (assess_image + region)",
                "主动式区域级分析与语义定位 (analyze_regions)",
                "双图对比 (compare_images)",
                "批量评估 (assess_batch)",
            ],
            "glossary": self.catalog.glossary,
        }

    def choose(self, capability_id: str, respect_mounts: bool = True) -> Optional[Implementation]:
        """这项能力现在由哪个实现来评。未配置 API key 时跳过 api_skill，自动回退到本地实现或 mock。"""
        state = self._read_mount_state() if respect_mounts else {"unmounted": [], "forced": []}
        candidates = self._available_candidates(capability_id)
        return choose_implementation(candidates, state["unmounted"], state["forced"])

    def _choose_for_images(self, cap_id, respect_mounts, images, *, is_region=False):
        """组合双图时，两张图必须共用一个适用的评分实现。"""
        state = self._read_mount_state() if respect_mounts else {"unmounted": [], "forced": []}
        candidates = self._available_candidates(cap_id)
        while candidates:
            impl = choose_implementation(candidates, state["unmounted"], state["forced"])
            if impl is None or not impl.applicability.get("fallback_if_unsupported"):
                return impl
            if all(impl.check_applicable(*image, is_region=is_region) is None for image in images):
                return impl
            candidates.remove(impl)
            if not choose_implementation(candidates, state["unmounted"], state["forced"]):
                return impl  # 保留不适用原因
        return None

    def capability_page(self) -> Dict[str, Any]:
        """网页“特色模型”页的内容：特色模型卡片，以及各项能力目前由谁来评。只给用户看，不给大脑。"""
        state = self._read_mount_state()
        unmounted = set(state["unmounted"])
        cards = []
        for impl in self.implementations:
            cap = self.catalog.get(impl.capability)
            if not impl.is_card or not impl.enabled or cap is None:
                continue
            chosen = self.choose(cap.id)
            is_active = chosen is not None and chosen.id == impl.id
            overridden_by = None
            if impl.id not in unmounted and not is_active and chosen is not None:
                # 例如在线模式下 mock: true 的示例卡片默认让位于真实多模态底座
                overridden_by = chosen.name
            cards.append({
                "id": impl.id,
                "name": impl.name,
                "description": impl.description,
                "capability": cap.id,
                "capability_name": cap.name,
                "version": impl.version,
                "author": impl.author,
                "source": impl.source,
                "mock": impl.mock,
                "mounted": is_active,
                "overridden_by": overridden_by,
            })
        capabilities = []
        for cap in self.catalog.capabilities.values():
            impl = self.choose(cap.id)
            capabilities.append({
                "id": cap.id,
                "name": cap.name,
                "task": cap.task_name,
                "description": cap.description,
                "evaluated_by": None if impl is None else {
                    "id": impl.id,
                    "name": impl.name,
                    "kind": impl.kind,
                    "is_card": impl.is_card,
                    "mock": impl.mock,
                },
            })
        return {"cards": cards, "capabilities": capabilities}

    # ---------- 挂载（只针对实验室模型的特色模型卡片） ----------

    @property
    def mounts_file(self) -> Path:
        return self.settings.data_dir / "mounts.json"

    def _read_mount_state(self) -> Dict[str, List[str]]:
        if not self.mounts_file.exists():
            return {"unmounted": [], "forced": []}
        try:
            raw = json.loads(self.mounts_file.read_text(encoding="utf-8"))
            return {
                "unmounted": list(raw.get("unmounted") or []),
                "forced": list(raw.get("forced") or []),
            }
        except Exception:
            return {"unmounted": [], "forced": []}

    def unmounted_ids(self) -> List[str]:
        """用户取消挂载的实现 id。每次重新读文件，网页修改后 CLI / MCP 服务立即同步。"""
        return self._read_mount_state()["unmounted"]

    def set_mounted(self, implementation_id: str, mounted: bool) -> None:
        impl = next((i for i in self.implementations if i.id == implementation_id), None)
        if impl is None or not impl.is_card:
            raise KeyError(f"没有名为 {implementation_id} 的实验室模型")

        state = self._read_mount_state()
        unmounted = [i for i in state["unmounted"] if i != implementation_id]
        forced = [i for i in state["forced"] if i != implementation_id]

        if not mounted:
            # 若该卡片原本是靠 forced 压过真实底座的 mock 卡片，移除 forced 即可让位；
            # 若没有真实底座（或本身就是真实 lab_model），记入 unmounted 以回退到基础实现。
            has_real_fallback = any(
                c.enabled and not c.mock and c.id != impl.id
                for c in self._available_candidates(impl.capability)
            )
            if not (impl.mock and has_real_fallback):
                unmounted.append(implementation_id)
        else:
            # 用户显式开启：若它是 mock 示例卡片且当前存在真实底座，记入 forced 使其真正生效
            has_real_competitor = any(
                c.enabled and not c.mock and c.id != impl.id
                for c in self._available_candidates(impl.capability)
            )
            if impl.mock and has_real_competitor:
                forced.append(implementation_id)

        payload: Dict[str, Any] = {"unmounted": unmounted}
        if forced:
            payload["forced"] = forced
        self.mounts_file.parent.mkdir(parents=True, exist_ok=True)
        self.mounts_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def resolve_path(self, path: str) -> Path:
        """用户给的路径可能是相对路径或带 ~，统一成绝对路径。"""
        p = Path(path.strip().strip("'\"")).expanduser()
        if not p.is_absolute():
            p = self.settings.workspace / p
        return p.resolve()

    # ---------- 单图评估与局部区域评估 ----------

    def assess(
        self,
        image_path: str,
        capabilities: Optional[List[str]] = None,
        respect_mounts: bool = True,
        region: Optional[Dict[str, Any]] = None,
    ) -> Assessment:
        """评估一张图（或图上的指定局部区域 region）。
        capabilities 为空时按笼统评估处理（F1），否则只评点名的（F2）。
        多项能力并发执行，保证顺序与单图多模型低延迟。
        """
        if region is not None:
            return self.assess_region(image_path, region, capabilities, respect_mounts=respect_mounts)

        path = self.resolve_path(image_path)
        if not path.is_file():
            raise FileNotFoundError(f"找不到图片：{path}")
        width, height, image_format = _read_image_info(path)
        sha256 = _file_sha256(path)

        selected, not_supported = self._select_capabilities(capabilities, task="single")
        assessment = Assessment(
            id=_new_assessment_id(),
            created_at=datetime.now().isoformat(timespec="seconds"),
            image_path=str(path),
            image_sha256=sha256,
            width=width,
            height=height,
            image_format=image_format,
            not_supported=not_supported,
            task="single",
        )

        assessment.results = self._run_concurrent(
            selected,
            lambda cap: self._assess_one(cap, path, sha256, width, height, image_format, respect_mounts),
        )
        self._save(assessment)
        return assessment

    def assess_region(
        self,
        image_path: str,
        region: Dict[str, Any],
        capabilities: Optional[List[str]] = None,
        *,
        respect_mounts: bool = True,
    ) -> Assessment:
        """评估图片上的指定矩形局部区域（PRD §3.4 / §6）。
        优先查找原生 <object>.region 能力与实现；若无，按原始分辨率无损裁剪后由支持局部输入的 single 实现组合评估。
        """
        path = self.resolve_path(image_path)
        if not path.is_file():
            raise FileNotFoundError(f"找不到图片：{path}")
        width, height, image_format = _read_image_info(path)
        sha256 = _file_sha256(path)
        box = RegionBox.from_spec(region, width, height)

        selected, not_supported = self._select_capabilities(capabilities, task="region")
        assessment = Assessment(
            id=_new_assessment_id(),
            created_at=datetime.now().isoformat(timespec="seconds"),
            image_path=str(path),
            image_sha256=sha256,
            width=width,
            height=height,
            image_format=image_format,
            not_supported=not_supported,
            task="region",
            region=box.to_dict(),
        )

        crop_path, crop_sha = _create_lossless_crop(path, box)
        try:
            def eval_cap(base_cap: Capability) -> CapabilityResult:
                native_cap = self.catalog.get_by_object_task(base_cap.object, "region")
                if native_cap and self.choose(native_cap.id, respect_mounts) is not None:
                    return self._assess_one(
                        native_cap,
                        path,
                        f"{sha256}:region:{box.x},{box.y},{box.width},{box.height}",
                        box.width,
                        box.height,
                        image_format,
                        respect_mounts,
                        task_input=TaskInput(task="region", image_path=path, region=box, pre_cropped=False),
                        is_region=True,
                    )
                # 组合降级：裁剪 + 单图评价（PRD §3.4）
                single_cap = (
                    base_cap if base_cap.task == "single"
                    else (self.catalog.get_by_object_task(base_cap.object, "single") or base_cap)
                )
                res = self._assess_one(
                    single_cap,
                    crop_path,
                    crop_sha,
                    box.width,
                    box.height,
                    "png",
                    respect_mounts,
                    task_input=TaskInput(task="region", image_path=crop_path, region=box, pre_cropped=True),
                    is_region=True,
                )
                res.composed = True
                res.composition = "crop+single"
                return res

            assessment.results = self._run_concurrent(selected, eval_cap)
        finally:
            try:
                crop_path.unlink(missing_ok=True)
            except TypeError:  # Python 3.7 fallback safety
                if crop_path.exists():
                    crop_path.unlink()

        self._save(assessment)
        return assessment

    def analyze_regions(
        self,
        image_path: str,
        capabilities: Optional[List[str]] = None,
        *,
        targets: Optional[List[str]] = None,
        target_queries: Optional[List[str]] = None,
        mode: str = "auto",
        max_regions: int = 4,
        respect_mounts: bool = True,
    ) -> Dict[str, Any]:
        """主动式区域级画质分析（统一集成路线 A 物理信号检测 + 路线 B 语义目标定位）。

        - targets 非空或 mode="semantic"：走路线 B（VLM 语义定位目标区域），离线无 Key 时平滑降级为路线 A；
        - targets 为空或 mode="signal"：走路线 A（原图亮度连通域检测过曝/欠曝区 + 在线可选 VLM 语义命名）；
        - mode="hybrid"：合并路线 A 的物理异常区与路线 B 的语义目标区；
        - 所有候选区域并发复用 assess_region() 打分，并生成带编号框与热力着色的叠加预览图。
        - target_queries 是与 targets 一一对应的英文检测词（由大脑给出），供分割服务使用。
        """
        from .regions import (
            choose_scoring_box,
            name_regions_with_vlm,
            propose_semantic_regions,
            propose_signal_regions,
            render_region_overlay,
            translate_target,
        )

        path = self.resolve_path(image_path)
        if not path.is_file():
            raise FileNotFoundError(f"找不到图片：{path}")
        width, height, _ = _read_image_info(path)

        req_caps = capabilities or ["exposure.single"]
        clean_targets = [str(t).strip() for t in (targets or []) if str(t).strip()]
        effective_mode = mode if mode in ("auto", "signal", "semantic", "hybrid") else "auto"
        if effective_mode == "auto":
            effective_mode = "semantic" if clean_targets else "signal"

        clean_queries = [str(q or "").strip() for q in (target_queries or [])]
        limit = max(1, min(8, int(max_regions)))

        proposed = []
        notes: List[str] = []
        missing_targets: List[str] = []

        if effective_mode in ("semantic", "hybrid") and clean_targets:
            try:
                semantic = propose_semantic_regions(path, clean_targets, self.settings, queries=clean_queries)
            except Exception as err:
                notes.append(f"语义目标定位不可用（{err}），已改用物理亮度检测")
                effective_mode = "signal"
            else:
                proposed.extend(semantic)
                missing_targets = _missing_targets(clean_targets, semantic)
                if missing_targets and semantic:
                    notes.append(f"图中没有找到：{'、'.join(missing_targets)}")
                if self.settings.segment_url:
                    vague = [t for i, t in enumerate(clean_targets)
                             if not translate_target(t, clean_queries[i] if i < len(clean_queries) else None)[1]]
                    if vague:
                        notes.append(f"「{'」「'.join(vague)}」没有对应的英文检测词，定位可能不准")

        if effective_mode in ("signal", "hybrid"):
            sig_regions = propose_signal_regions(path, max_regions=limit)
            for r in sig_regions:
                if len(proposed) >= limit:
                    break
                r.id = f"R{len(proposed) + 1}"
                proposed.append(r)

        # 同时做一次全图基准评估，方便大脑对照“全图 vs 各局部区域”
        full_assessment = self.assess(str(path), req_caps, respect_mounts=respect_mounts)

        if not proposed:
            if missing_targets:
                summary = f"图中没有找到：{'、'.join(missing_targets)}。"
            else:
                summary = "未检测到明显的高光过曝或暗部欠曝集中区域，画面整体亮度分布较均匀。"
            return {
                "assessment_id": full_assessment.id,
                "task": "regions",
                "mode": effective_mode,
                "image": str(path),
                "size": f"{width}x{height}",
                "overall_results": full_assessment.public_view().get("results", []),
                "regions": [],
                "summary": summary,
                **({"missing_targets": missing_targets} if missing_targets else {}),
                **({"note": "；".join(notes)} if notes else {}),
            }

        # 先定下每个区域实际打分的矩形（叠加图上也要画出来）
        for reg in proposed:
            choose_scoring_box(reg, (width, height))

        overlay_path = render_region_overlay(path, proposed, self.settings.reports_dir, full_assessment.id)

        # 路线 A 且配置了在线 VLM Key 时，为 R1/R2 编号框补充一句中文语义名
        if any(r.source == "signal" for r in proposed) and (self.settings.vlm_api_key or self.settings.llm_api_key):
            name_regions_with_vlm(overlay_path, proposed, self.settings)

        def score_one(reg):
            reg_assessment = self.assess_region(
                str(path), reg.score_bbox or reg.bbox, req_caps, respect_mounts=respect_mounts,
            )
            pub = reg_assessment.public_view()
            item = {
                "id": reg.id,
                "label": reg.label,
                "issue": reg.issue,
                "source": reg.source,
                "has_mask": reg.mask_png_bytes is not None,
                "bbox": reg.bbox,
                "score_bbox": reg.score_bbox or reg.bbox,
                "score_scope": reg.score_scope,
                "area_pct": reg.area_pct,
                "stats": reg.stats,
                "assessment_id": reg_assessment.id,
                "results": pub.get("results", []),
                "mock": any(r.mock for r in reg_assessment.results),
            }
            if reg.scope_note:
                item["scope_note"] = reg.scope_note
            return item

        workers = min(len(proposed), max(1, self.settings.max_workers))
        if workers <= 1:
            region_items = [score_one(r) for r in proposed]
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(copy_context().run, score_one, r) for r in proposed]
                region_items = [future.result() for future in futures]

        if any(item.get("mock") for item in region_items) or any(r.mock for r in full_assessment.results):
            notes.append("部分或全部结果来自 mock 实现，仅用于演示框架，不代表真实模型的判断")

        for item in region_items:
            item.pop("mock", None)

        out: Dict[str, Any] = {
            "assessment_id": full_assessment.id,
            "task": "regions",
            "mode": effective_mode,
            "image": str(path),
            "overlay_image": str(overlay_path),
            "size": f"{width}x{height}",
            "overall_results": full_assessment.public_view().get("results", []),
            "regions": region_items,
        }
        if missing_targets:
            out["missing_targets"] = missing_targets
        if notes:
            out["note"] = "；".join(notes)
        return out

    # ---------- 双图对比评估 ----------

    def compare(
        self,
        image_a: str,
        image_b: str,
        capabilities: Optional[List[str]] = None,
        *,
        respect_mounts: bool = True,
    ) -> Assessment:
        """双图质量对比（PRD §3.4 / §6）。
        优先调用原生 <object>.pair 实现；没有原生实现时自动由 单图评价 × 2 + 显著差异阈值判定 组合得到。
        """
        path_a = self.resolve_path(image_a)
        path_b = self.resolve_path(image_b)
        if not path_a.is_file():
            raise FileNotFoundError(f"找不到图片 A：{path_a}")
        if not path_b.is_file():
            raise FileNotFoundError(f"找不到图片 B：{path_b}")

        w_a, h_a, fmt_a = _read_image_info(path_a)
        w_b, h_b, fmt_b = _read_image_info(path_b)
        sha_a = _file_sha256(path_a)
        sha_b = _file_sha256(path_b)

        selected, not_supported = self._select_capabilities(capabilities, task="pair")
        assessment = Assessment(
            id=_new_assessment_id(),
            created_at=datetime.now().isoformat(timespec="seconds"),
            image_path=str(path_a),
            image_sha256=sha_a,
            width=w_a,
            height=h_a,
            image_format=fmt_a,
            not_supported=not_supported,
            task="pair",
            second_image={
                "image_path": str(path_b),
                "image_sha256": sha_b,
                "width": w_b,
                "height": h_b,
                "image_format": fmt_b,
            },
        )

        def compare_one(base_cap: Capability) -> CapabilityResult:
            native_pair = self.catalog.get_by_object_task(base_cap.object, "pair")
            if native_pair and self.choose(native_pair.id, respect_mounts) is not None:
                return self._assess_native_pair(
                    native_pair, path_a, sha_a, w_a, h_a, fmt_a,
                    path_b, sha_b, w_b, h_b, fmt_b, respect_mounts,
                )
            single_cap = (
                base_cap if base_cap.task == "single"
                else (self.catalog.get_by_object_task(base_cap.object, "single") or base_cap)
            )
            return self._compose_pair_from_single(
                single_cap, path_a, sha_a, w_a, h_a, fmt_a,
                path_b, sha_b, w_b, h_b, fmt_b, respect_mounts,
            )

        assessment.results = self._run_concurrent(selected, compare_one)
        self._save(assessment)
        return assessment

    def _assess_native_pair(
        self,
        cap: Capability,
        path_a: Path, sha_a: str, w_a: int, h_a: int, fmt_a: str,
        path_b: Path, sha_b: str, w_b: int, h_b: int, fmt_b: str,
        respect_mounts: bool,
    ) -> CapabilityResult:
        result = CapabilityResult(
            capability=cap.id,
            name=cap.name,
            status=OK,
            definition_version=cap.version,
            procedure_version=cap.procedure_version,
        )
        impl = self.choose(cap.id, respect_mounts)
        if impl is None:
            result.status = NO_IMPLEMENTATION
            result.reason = "这项对比能力目前还没有可用的实现"
            return result

        result.implementation = impl.id
        result.implementation_version = impl.version
        result.mock = impl.mock

        reason_a = impl.check_applicable(w_a, h_a, fmt_a)
        reason_b = impl.check_applicable(w_b, h_b, fmt_b)
        if reason_a or reason_b:
            result.status = NOT_APPLICABLE
            result.reason = f"图 A：{reason_a}" if reason_a else f"图 B：{reason_b}"
            return result

        cache_key = ("pair", sha_a, sha_b, cap.id, cap.procedure_version, impl.id, impl.version)
        cached = self._get_cached(cache_key)
        if cached is not None:
            return cached

        started = time.monotonic()
        try:
            raw = impl.run_task(TaskInput(task="pair", image_path=path_a, second_image_path=path_b))
            parsed = impl.parse(raw)
        except Exception as error:
            result.status = FAILED
            result.reason = f"该项对比本次未取得结果（{type(error).__name__}: {error}）"
            result.elapsed_ms = int((time.monotonic() - started) * 1000)
            return result

        result.elapsed_ms = int((time.monotonic() - started) * 1000)
        result.raw_output = raw
        result.score_a = parsed.score_a
        result.score_b = parsed.score_b
        result.delta = parsed.delta
        result.winner = parsed.winner
        result.explanation = parsed.explanation
        self._set_cached(cache_key, result)
        return result

    def _compose_pair_from_single(
        self,
        cap: Capability,
        path_a: Path, sha_a: str, w_a: int, h_a: int, fmt_a: str,
        path_b: Path, sha_b: str, w_b: int, h_b: int, fmt_b: str,
        respect_mounts: bool,
    ) -> CapabilityResult:
        impl = self._choose_for_images(cap.id, respect_mounts, [(w_a, h_a, fmt_a), (w_b, h_b, fmt_b)])
        res_a = self._assess_one(cap, path_a, sha_a, w_a, h_a, fmt_a, respect_mounts, selected=impl)
        res_b = self._assess_one(cap, path_b, sha_b, w_b, h_b, fmt_b, respect_mounts, selected=impl)

        pair_cap_id = f"{cap.object}.pair"
        result = CapabilityResult(
            capability=pair_cap_id,
            name=cap.name,
            status=OK,
            composed=True,
            composition="single_x2+diff",
            implementation=res_a.implementation or res_b.implementation,
            implementation_version=res_a.implementation_version or res_b.implementation_version,
            definition_version=cap.version,
            procedure_version=cap.procedure_version,
            mock=bool(res_a.mock or res_b.mock),
            elapsed_ms=(res_a.elapsed_ms or 0) + (res_b.elapsed_ms or 0),
        )

        if res_a.status != OK or res_b.status != OK:
            result.status = res_a.status if res_a.status != OK else res_b.status
            reasons = []
            if res_a.status != OK:
                reasons.append(f"图 A {res_a.reason or res_a.status}")
            if res_b.status != OK:
                reasons.append(f"图 B {res_b.reason or res_b.status}")
            result.reason = "；".join(reasons)
            return result

        threshold = (
            impl.notable_diff
            if (impl is not None and impl.notable_diff is not None)
            else cap.notable_diff
        )
        score_a = int(res_a.score or 0)
        score_b = int(res_b.score or 0)
        delta = score_b - score_a

        if abs(delta) < threshold:
            winner = "tie"
            verdict = f"两图表现接近（图 A {score_a} vs 图 B {score_b}，分差 {delta:+d} 在 ±{threshold} 阈值内）"
        elif delta > 0:
            winner = "b"
            verdict = f"图 B 优于图 A（图 A {score_a} → 图 B {score_b}，{delta:+d} 分）"
        else:
            winner = "a"
            verdict = f"图 A 优于图 B（图 A {score_a} → 图 B {score_b}，{delta:+d} 分）"

        if res_a.direction or res_b.direction:
            verdict += f"；偏向：图 A {res_a.direction or '—'} / 图 B {res_b.direction or '—'}"

        result.score_a = score_a
        result.score_b = score_b
        result.delta = delta
        result.winner = winner
        result.direction_a = res_a.direction
        result.direction_b = res_b.direction
        result.explanation = verdict
        result.raw_output = {
            "composed_from": cap.id,
            "notable_diff_threshold": threshold,
            "image_a": res_a.raw_output,
            "image_b": res_b.raw_output,
        }
        return result

    # ---------- 内部能力选择与并发执行 ----------

    def _select_capabilities(self, requested: Optional[List[str]], task: str = "single"):
        if not requested:
            return self.catalog.general_set(task=task), []
        selected: List[Capability] = []
        not_supported: List[str] = []
        seen_objects = set()
        for item in requested:
            cap = self.catalog.find(item, preferred_task=task)
            if cap is None:
                not_supported.append(item)
            elif (cap.object, task) not in seen_objects:
                seen_objects.add((cap.object, task))
                selected.append(cap)
        return selected, not_supported

    def _run_concurrent(
        self,
        items: List[Capability],
        worker_fn: Callable[[Capability], CapabilityResult],
    ) -> List[CapabilityResult]:
        if len(items) <= 1 or self.settings.max_workers <= 1:
            return [worker_fn(item) for item in items]
        workers = min(len(items), self.settings.max_workers)
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(copy_context().run, worker_fn, item) for item in items]
            return [fut.result() for fut in futures]

    def _get_cached(self, cache_key: tuple) -> Optional[CapabilityResult]:
        if fresh_results.get() is not None:
            return None
        with self._lock:
            if cache_key in self._cache:
                return CapabilityResult.from_dict(asdict(self._cache[cache_key]))
        disk_key = "|".join(str(x) for x in cache_key)
        payload = self._disk_cache.get("capability", disk_key)
        if payload is not None:
            res = CapabilityResult.from_dict(payload)
            with self._lock:
                self._cache[cache_key] = res
            return CapabilityResult.from_dict(payload)
        return None

    def _set_cached(self, cache_key: tuple, result: CapabilityResult) -> None:
        if result.status != OK:
            return
        payload = asdict(result)
        with self._lock:
            self._cache[cache_key] = CapabilityResult.from_dict(payload)
        disk_key = "|".join(str(x) for x in cache_key)
        self._disk_cache.set("capability", disk_key, payload)

    def _assess_one(
        self,
        cap: Capability,
        path: Path,
        sha256: str,
        width: int,
        height: int,
        image_format: str,
        respect_mounts: bool = True,
        *,
        task_input: Optional[TaskInput] = None,
        is_region: bool = False,
        selected: Optional[Implementation] = None,
    ) -> CapabilityResult:
        result = CapabilityResult(
            capability=cap.id,
            name=cap.name,
            status=OK,
            definition_version=cap.version,
            procedure_version=cap.procedure_version,
        )

        impl = selected or self._choose_for_images(
            cap.id, respect_mounts, [(width, height, image_format)], is_region=is_region
        )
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

        reason = impl.check_applicable(width, height, image_format, is_region=is_region)
        if reason:
            result.status = NOT_APPLICABLE
            result.reason = reason
            return result

        # 多模态基础评估（api_skill）自己按 模型 + 接口 + 提示词 缓存；这里再按实现版本缓存的话，
        # 换模型或改提示词后会一直拿到旧结果，所以这一层只缓存其他类型的实现
        use_cache = impl.kind != "api_skill"
        cache_key = (sha256, cap.id, cap.procedure_version, impl.id, impl.version)
        cached = self._get_cached(cache_key) if use_cache else None
        if cached is not None:
            return cached

        started = time.monotonic()
        try:
            raw = impl.run_task(task_input) if task_input is not None else impl.run(path)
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
        if use_cache:
            self._set_cached(cache_key, result)
        return result

    # ---------- 批量评估（并发 + 状态持久化 + 断点续跑） ----------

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

    def get_batch_status(self, batch_id: str) -> Dict[str, Any]:
        """查询批量评估作业的实时进度或最终结果。"""
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", batch_id)
        state_file = self.settings.batches_dir / f"{safe_id}.json"
        if not state_file.is_file():
            raise KeyError(f"找不到批量任务 {batch_id}")
        return json.loads(state_file.read_text(encoding="utf-8"))

    def assess_batch(
        self,
        paths: Optional[List[str]] = None,
        capabilities: Optional[List[str]] = None,
        *,
        batch_id: Optional[str] = None,
        max_workers: Optional[int] = None,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """批量评估，支持有界并发、实时进度回调和按 batch_id 断点续跑，结果写成一张 CSV 表。"""
        self.settings.batches_dir.mkdir(parents=True, exist_ok=True)
        existing_state: Dict[str, Any] = {}
        if batch_id:
            safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", batch_id)
            state_path = self.settings.batches_dir / f"{safe_id}.json"
            if state_path.is_file():
                existing_state = json.loads(state_path.read_text(encoding="utf-8"))
                if paths is None:
                    paths = existing_state.get("paths")
                if capabilities is None:
                    capabilities = existing_state.get("capabilities")
        else:
            safe_id = f"batch-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
            state_path = self.settings.batches_dir / f"{safe_id}.json"

        if not paths:
            raise ValueError("必须提供要评估的图片或文件夹路径")

        images = self.collect_images(paths)
        if not images:
            raise ValueError("没有找到图片")

        completed_map: Dict[str, str] = dict(existing_state.get("completed_map") or {})
        errors: List[Dict[str, str]] = []
        assessments_by_path: Dict[str, Assessment] = {}
        state_lock = threading.Lock()

        def save_state(status: str, csv_file: Optional[str] = None, summary: Optional[List[Dict[str, Any]]] = None):
            payload = {
                "batch_id": safe_id,
                "status": status,
                "created_at": existing_state.get("created_at") or datetime.now().isoformat(timespec="seconds"),
                "updated_at": datetime.now().isoformat(timespec="seconds"),
                "paths": list(paths),
                "capabilities": capabilities,
                "image_count": len(images),
                "completed": len(assessments_by_path),
                "errors": errors,
                "completed_map": completed_map,
                "csv": csv_file,
                "summary": summary or [],
            }
            tmp_file = state_path.with_suffix(".tmp")
            tmp_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_file.replace(state_path)
            return payload

        # 断点续跑：已完成的图片直接恢复，无需重算
        pending_images: List[Path] = []
        for img in images:
            key = str(img)
            prev_id = completed_map.get(key)
            if prev_id:
                try:
                    assessments_by_path[key] = self.get(prev_id)
                    continue
                except KeyError:
                    pass
            pending_images.append(img)

        save_state("running")

        workers = max(1, min(len(pending_images) or 1, max_workers or min(4, self.settings.max_workers)))

        def process_one(img: Path) -> None:
            key = str(img)
            try:
                assessment = self.assess(key, capabilities)
                with state_lock:
                    assessments_by_path[key] = assessment
                    completed_map[key] = assessment.id
                    snap = save_state("running")
            except Exception as error:
                with state_lock:
                    errors.append({"image": key, "reason": str(error)})
                    snap = save_state("running")
            if on_progress is not None:
                on_progress({
                    "batch_id": safe_id,
                    "completed": snap["completed"] + len(snap["errors"]),
                    "total": len(images),
                    "assessed": snap["completed"],
                    "image": key,
                })

        if workers <= 1:
            for img in pending_images:
                process_one(img)
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(copy_context().run, process_one, img) for img in pending_images]
                for future in futures:
                    future.result()

        ordered_assessments = [assessments_by_path[str(img)] for img in images if str(img) in assessments_by_path]
        csv_path = self._write_batch_csv(ordered_assessments, safe_id)
        summary = _summarize_batch(ordered_assessments)
        save_state("completed", csv_file=str(csv_path), summary=summary)

        return {
            "batch_id": safe_id,
            "image_count": len(images),
            "assessed": len(ordered_assessments),
            "errors": errors,
            "csv": str(csv_path),
            "summary": summary,
            "assessment_ids": [a.id for a in ordered_assessments],
        }

    def _write_batch_csv(self, assessments: List[Assessment], batch_id: str) -> Path:
        self.settings.reports_dir.mkdir(parents=True, exist_ok=True)
        path = self.settings.reports_dir / f"{batch_id}.csv"
        names: List[str] = []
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

    # ---------- 评估记录（F16 / F17） ----------

    def _save(self, assessment: Assessment) -> None:
        with self._lock:
            self._assessments[assessment.id] = assessment
            self.settings.runs_dir.mkdir(parents=True, exist_ok=True)
            path = self.settings.runs_dir / f"{assessment.id}.json"
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(assessment.record_view(), ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)

    def get(self, assessment_id: str) -> Assessment:
        """取回之前的评估结果，用于追问时不重新评估（F22）或查看评估记录（F16）。"""
        with self._lock:
            if assessment_id in self._assessments:
                return self._assessments[assessment_id]
        safe_id = Path(assessment_id).name
        path = self.settings.runs_dir / f"{safe_id}.json"
        if not path.exists():
            raise KeyError(f"找不到评估记录 {assessment_id}")
        assessment = Assessment.from_record(json.loads(path.read_text(encoding="utf-8")))
        with self._lock:
            self._assessments[assessment.id] = assessment
        return assessment

    def record_synthesis(
        self,
        assessment_id: str,
        *,
        report_text: str,
        user_prompt: str = "",
        brain_model: str = "",
        source: str = "agent",
        elapsed_ms: Optional[int] = None,
    ) -> Assessment:
        """把大脑整合出的最终报告及非阻塞一致性核查记录写回 data/runs/<id>.json，形成完整的 F16 排查闭环。"""
        assessment = self.get(assessment_id)
        cleaned = (report_text or "").strip()
        if not cleaned:
            return assessment

        # 避免 export_report 重复写入一模一样的报告正文
        if assessment.syntheses and assessment.syntheses[-1].get("report_text") == cleaned:
            return assessment

        checks = _audit_report_consistency(assessment, cleaned)
        entry: Dict[str, Any] = {
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "source": source,
            "brain_model": brain_model or "unknown",
            "user_prompt": user_prompt,
            "report_text": cleaned,
            "checks": checks,
        }
        if elapsed_ms is not None:
            entry["elapsed_ms"] = elapsed_ms

        with self._lock:
            assessment.syntheses.append(entry)
            self._save(assessment)
        return assessment

    def list_runs(self, limit: int = 50) -> List[Dict[str, Any]]:
        """列出最近的评估记录摘要，供 CLI `iqagent runs` 与网页“评估记录”页展示（F16）。"""
        if not self.settings.runs_dir.is_dir():
            return []
        files = sorted(self.settings.runs_dir.glob("*.json"), key=lambda p: p.name, reverse=True)
        items: List[Dict[str, Any]] = []
        for f in files[: max(1, limit)]:
            try:
                rec = Assessment.from_record(json.loads(f.read_text(encoding="utf-8")))
            except Exception:
                continue
            warnings_count = sum(
                1
                for s in rec.syntheses
                for c in (s.get("checks") or [])
                if c.get("level") == "warn"
            )
            overall = next((r for r in rec.results if r.capability.startswith("overall.") and r.status == OK), None)
            items.append({
                "id": rec.id,
                "created_at": rec.created_at,
                "task": rec.task,
                "image_path": rec.image_path,
                "image_name": Path(rec.image_path).name,
                "second_image_name": Path(rec.second_image["image_path"]).name if rec.second_image else None,
                "size": f"{rec.width}x{rec.height}",
                "region": rec.region,
                "overall_score": overall.score if overall else None,
                "capability_count": len(rec.results),
                "implementations": sorted({r.implementation for r in rec.results if r.implementation}),
                "mock": any(r.mock for r in rec.results),
                "has_synthesis": bool(rec.syntheses),
                "warnings_count": warnings_count,
            })
        return items

    def inspect_run(self, assessment_id: str) -> Dict[str, Any]:
        """返回单次评估的完整三层排查视图：原始输出 & 版本 → 统一分制视图 → 大脑报告与一致性核查（F16）。"""
        assessment = self.get(assessment_id)
        return {
            "record": assessment.record_view(),
            "public_view": assessment.public_view(),
        }

    def known_assessed_images(self) -> set:
        """返回历史评估记录中出现过的本地图片绝对路径集合，供网页图片预览安全白名单核验。"""
        allowed = set()
        with self._lock:
            for a in self._assessments.values():
                allowed.add(a.image_path)
                if a.second_image:
                    allowed.add(a.second_image.get("image_path", ""))
        if self.settings.runs_dir.is_dir():
            for f in self.settings.runs_dir.glob("*.json"):
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                    if data.get("image_path"):
                        allowed.add(data["image_path"])
                    if isinstance(data.get("second_image"), dict) and data["second_image"].get("image_path"):
                        allowed.add(data["second_image"]["image_path"])
                except Exception:
                    continue
        allowed.discard("")
        return allowed


# ---------- 小工具函数 ----------

def _read_image_info(path: Path):
    """只读文件头取尺寸和格式，不解码整张图，大图也很快。"""
    try:
        with Image.open(path) as img:
            return img.width, img.height, (img.format or path.suffix.lstrip(".")).lower()
    except Exception as error:
        raise ValueError(f"无法读取图片 {path.name}：{error}") from error


def _create_lossless_crop(path: Path, box: RegionBox):
    """按 100% 原始分辨率无损裁剪局部区域，存为临时 PNG 文件（避免 JPEG 二次有损压缩失真）。"""
    with Image.open(path) as img:
        cropped = img.crop((box.x, box.y, box.x + box.width, box.y + box.height))
        fd, tmp_name = tempfile.mkstemp(prefix="iqagent-region-", suffix=".png")
        tmp_path = Path(tmp_name)
        with open(fd, "wb") as f:
            cropped.save(f, format="PNG")
    return tmp_path, _file_sha256(tmp_path)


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
        return {
            FAILED: "未取得结果",
            NOT_APPLICABLE: "不适用",
            NO_IMPLEMENTATION: "暂无实现",
            NOT_MOUNTED: "未挂载",
        }.get(result.status, result.status)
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


def _audit_report_consistency(assessment: Assessment, report_text: str) -> List[Dict[str, str]]:
    """F16 / F8 轻量非阻塞一致性审计：帮助实验室成员快速核查大脑改写报告时是否引入了数值偏差或违规建议。"""
    checks: List[Dict[str, str]] = []

    # 1. 检查各项分数与偏向在报告中的体现
    for r in assessment.results:
        if r.status == OK and r.score is not None:
            # 查找属性名后紧跟的分数表达（如“曝光 48”或“曝光：48”）
            pattern = re.compile(rf"{re.escape(r.name)}[^\n\d]{{0,12}}(\d{{1,3}})")
            match = pattern.search(report_text)
            if match:
                mentioned = int(match.group(1))
                if mentioned != r.score:
                    checks.append({
                        "level": "warn",
                        "item": r.name,
                        "message": f"报告中提及 {r.name} 数值 {mentioned}，与工具换算分 {r.score} 不一致",
                    })
                else:
                    checks.append({
                        "level": "ok",
                        "item": r.name,
                        "message": f"{r.name} 分数 ({r.score}) 与工具输出一致",
                    })
            if r.direction and r.direction not in report_text and "正常" not in r.direction and "无明显" not in r.direction:
                checks.append({
                    "level": "warn",
                    "item": r.name,
                    "message": f"模型输出了偏向「{r.direction}」，但报告正文中未直接出现该词",
                })

    # 2. 不支持的能力是否如实说明
    for item in assessment.not_supported:
        if "不支持" not in report_text and "暂未" not in report_text and "无法" not in report_text:
            checks.append({
                "level": "warn",
                "item": item,
                "message": f"用户询问了不支持的「{item}」，但报告未明确声明暂不支持",
            })

    # 3. 是否擅自给出了参数级后期建议（PRD F6 本阶段只描述）
    hit_advice = [w for w in _ADVICE_HINT_WORDS if w in report_text]
    if hit_advice:
        checks.append({
            "level": "warn",
            "item": "报告边界 (F6)",
            "message": f"检测到疑似后期调优建议表述（{hit_advice[0]}），本阶段规范要求只做客观描述",
        })

    if not any(c["level"] == "warn" for c in checks):
        checks.append({
            "level": "ok",
            "item": "整体核查",
            "message": "未发现分数篡改或越界建议",
        })
    return checks
