"""能力实现：读取模型作者提供的接入文件（implementations/<名字>/manifest.yaml）并调用。

核心设计：支持多任务形式（single 单图、region 局部区域、pair 双图对比），同时对最常见的单图实现保持最简契约：
- python：
  - 单图 / 裁剪后局部：evaluate(image_path: str) -> dict
  - 原生局部（可选）：evaluate(image_path: str, region: dict) -> dict
  - 原生双图对比：evaluate(image_a: str, image_b: str) -> dict
- http（服务器远程部署推荐方式）：
  - 单图 / 裁剪后局部：multipart POST 上传 file_field（默认 image）
  - 原生双图对比：multipart POST 同时上传 file_field（默认 image）和 file_field_b（默认 image_b）
  - url 与 headers 支持 ${ENV_VAR} 环境变量插值，避免把服务器密钥写死在 manifest.yaml 中。

原始输出里哪个字段是分数、分数的范围、哪个字段是偏向或对比胜负，都在 manifest.yaml 的 output 段里说明，
框架据此把分数换算到统一的 0–100 分（F4）。
"""

import importlib.util
import inspect
import json
import mimetypes
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import httpx
import yaml

MANIFEST_FILE = "manifest.yaml"

# 实现的类型（PRD §3.3）。同类实现直接替换，不同类实现可以并存。
KIND_PRIORITY = ["lab_model", "algorithm", "api_skill"]

# 实验室自己的模型在网页“特色模型”页上显示为一张特色模型卡片，用户可以取消挂载（默认挂载）。
CARD_KIND = "lab_model"

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def _expand_env(value: Any) -> Any:
    """展开字符串里的 ${VAR} 或 ${VAR:-default} 环境变量占位符。"""
    if isinstance(value, str):
        return _ENV_PATTERN.sub(
            lambda m: os.environ.get(m.group(1), m.group(2) if m.group(2) is not None else ""),
            value,
        )
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    return value


@dataclass
class RegionBox:
    """原图上的局部评估矩形区域（像素坐标）。"""
    x: int
    y: int
    width: int
    height: int

    def to_dict(self) -> Dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}

    @classmethod
    def from_spec(cls, spec: Dict[str, Any], image_width: int, image_height: int) -> "RegionBox":
        """支持像素坐标 {x, y, width/w, height/h}，也支持 0~1 归一化比例坐标（当全部值 <= 1.0 且宽高 > 0 时）。"""
        if not isinstance(spec, dict):
            raise ValueError("region 必须是包含 x, y, width, height 的对象")
        raw_x = float(spec.get("x", 0))
        raw_y = float(spec.get("y", 0))
        raw_w = float(spec.get("width") if "width" in spec else spec.get("w", 0))
        raw_h = float(spec.get("height") if "height" in spec else spec.get("h", 0))

        if raw_w <= 0 or raw_h <= 0:
            raise ValueError("局部区域的 width 和 height 必须大于 0")

        is_normalized = (
            0.0 <= raw_x <= 1.0
            and 0.0 <= raw_y <= 1.0
            and 0.0 < raw_w <= 1.0
            and 0.0 < raw_h <= 1.0
            and not (raw_w == 1.0 and raw_h == 1.0 and (raw_x > 0 or raw_y > 0))
        )
        # 若显式标记 normalized=False 且传入了 1 像素，允许像素模式；默认 <=1 按比例解释
        if spec.get("normalized") is False:
            is_normalized = False
        elif spec.get("normalized") is True:
            is_normalized = True

        if is_normalized:
            x = int(round(raw_x * image_width))
            y = int(round(raw_y * image_height))
            w = int(round(raw_w * image_width))
            h = int(round(raw_h * image_height))
        else:
            x, y, w, h = int(round(raw_x)), int(round(raw_y)), int(round(raw_w)), int(round(raw_h))

        x = max(0, min(x, image_width - 1))
        y = max(0, min(y, image_height - 1))
        w = max(1, min(w, image_width - x))
        h = max(1, min(h, image_height - y))
        return cls(x=x, y=y, width=w, height=h)


@dataclass
class TaskInput:
    """多任务统一输入载荷，屏蔽单图、局部、双图在参数传递上的差异。"""
    task: str = "single"                        # single / region / pair
    image_path: Optional[Path] = None           # 主图（若为裁剪后的局部评估，指向无损裁剪临时图或原图）
    second_image_path: Optional[Path] = None    # 双图对比时的第二张图（图 B）
    region: Optional[RegionBox] = None          # 局部评估时的 ROI 区域
    pre_cropped: bool = False                   # 框架是否已经把原图裁剪成了局部图


@dataclass
class ParsedOutput:
    """从原始输出里取出的标准结果。score 已换算到 0–100；支持单图/局部与原生双图对比输出。"""
    score: Optional[int] = None
    direction: Optional[str] = None      # 已对应到能力定义里的取值，例如 dark / normal / bright
    explanation: Optional[str] = None
    # 双图对比扩展字段（原生 pair 实现可直接产出；组合对比由 Hub 计算填充）
    winner: Optional[str] = None         # "a" / "b" / "tie"
    score_a: Optional[int] = None
    score_b: Optional[int] = None
    delta: Optional[int] = None          # score_b - score_a
    extra: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Implementation:
    id: str
    capability: str               # 实现的是哪项能力，例如 exposure.single / exposure.pair
    kind: str                     # lab_model / algorithm / api_skill
    version: str
    folder: Path
    call: Dict[str, Any]
    output: Dict[str, Any]
    applicability: Dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    mock: bool = False
    author: str = ""
    source: str = ""              # 出处：对应的论文或项目
    name: str = ""                # 模型名，显示在特色模型卡片上
    description: str = ""         # 一句话简介，显示在特色模型卡片上

    @property
    def is_card(self) -> bool:
        """是否在“特色模型”页显示为特色模型卡片（实验室自己的模型）。"""
        return self.kind == CARD_KIND

    @property
    def notable_diff(self) -> Optional[int]:
        """该实现建议的双图显著分差阈值（0–100 分制下），未登记时返回 None 交由能力目录决定。"""
        val = self.output.get("notable_diff") or self.applicability.get("notable_diff")
        return int(val) if val is not None else None

    # ---------- 调用 ----------

    def run(self, image_path: Path) -> Dict[str, Any]:
        """单图兼容入口：调用实现，返回原始输出（dict）。原图原样传入，不做缩放或重新压缩。"""
        return self.run_task(TaskInput(task="single", image_path=Path(image_path)))

    def run_task(self, task_input: TaskInput) -> Dict[str, Any]:
        """多任务统一调用入口（single / region / pair）。"""
        call_type = self.call.get("type")
        if call_type == "python":
            return self._run_python(task_input)
        if call_type == "http":
            return self._run_http(task_input)
        raise ValueError(f"{self.id}: 不认识的调用方式 {call_type!r}，应为 python 或 http")

    def _run_python(self, task_input: TaskInput) -> Dict[str, Any]:
        function = _load_function(self.folder, self.call.get("function", "impl.py:evaluate"), self.id)
        if task_input.image_path is None:
            raise ValueError(f"{self.id}: 缺少主图路径")

        sig = inspect.signature(function)
        params = list(sig.parameters.values())
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
        param_names = {p.name for p in params}

        if task_input.task == "pair" and task_input.second_image_path is not None:
            result = function(str(task_input.image_path), str(task_input.second_image_path))
        elif (
            task_input.task == "region"
            and task_input.region is not None
            and not task_input.pre_cropped
            and ("region" in param_names or accepts_kwargs)
        ):
            result = function(str(task_input.image_path), region=task_input.region.to_dict())
        else:
            result = function(str(task_input.image_path))

        if not isinstance(result, dict):
            raise TypeError(f"{self.id}: evaluate() 应返回 dict，实际返回了 {type(result).__name__}")
        return result

    def _run_http(self, task_input: TaskInput) -> Dict[str, Any]:
        url = _expand_env(self.call.get("url"))
        if not url:
            raise ValueError(f"{self.id}: http 方式需要填写 call.url")
        if task_input.image_path is None:
            raise ValueError(f"{self.id}: 缺少主图路径")

        headers = _expand_env(self.call.get("headers") or {})
        data = dict(_expand_env(self.call.get("params") or {}))
        if task_input.region is not None and not task_input.pre_cropped:
            data["region"] = json.dumps(task_input.region.to_dict(), ensure_ascii=False)

        timeout = float(self.call.get("timeout", 60))
        field_a = self.call.get("file_field", "image")
        mime_a = mimetypes.guess_type(task_input.image_path.name)[0] or "application/octet-stream"

        if task_input.task == "pair" and task_input.second_image_path is not None:
            field_b = self.call.get("file_field_b", "image_b")
            mime_b = mimetypes.guess_type(task_input.second_image_path.name)[0] or "application/octet-stream"
            with task_input.image_path.open("rb") as fa, task_input.second_image_path.open("rb") as fb:
                response = httpx.post(
                    url,
                    files={
                        field_a: (task_input.image_path.name, fa, mime_a),
                        field_b: (task_input.second_image_path.name, fb, mime_b),
                    },
                    data=data,
                    headers=headers,
                    timeout=timeout,
                )
        else:
            with task_input.image_path.open("rb") as fa:
                response = httpx.post(
                    url,
                    files={field_a: (task_input.image_path.name, fa, mime_a)},
                    data=data,
                    headers=headers,
                    timeout=timeout,
                )
        response.raise_for_status()
        return response.json()

    # ---------- 解析输出 ----------

    def parse(self, raw: Dict[str, Any]) -> ParsedOutput:
        out = self.output
        low, high = out.get("score_range", [0, 1])
        higher_is_better = out.get("higher_is_better", True)

        score = None
        if out.get("score"):
            value = _get_field(raw, out["score"])
            if value is None:
                raise ValueError(f"{self.id}: 原始输出里没有分数字段 {out['score']!r}")
            score = normalize_score(float(value), float(low), float(high), higher_is_better)

        score_a = None
        if out.get("score_a"):
            val_a = _get_field(raw, out["score_a"])
            if val_a is not None:
                score_a = normalize_score(float(val_a), float(low), float(high), higher_is_better)

        score_b = None
        if out.get("score_b"):
            val_b = _get_field(raw, out["score_b"])
            if val_b is not None:
                score_b = normalize_score(float(val_b), float(low), float(high), higher_is_better)

        delta = None
        if out.get("delta"):
            val_d = _get_field(raw, out["delta"])
            if val_d is not None:
                delta = int(round(float(val_d)))
        elif score_a is not None and score_b is not None:
            delta = score_b - score_a

        winner = None
        if out.get("winner"):
            val_w = _get_field(raw, out["winner"])
            if val_w is not None:
                winner = (out.get("winner_map") or {}).get(val_w, str(val_w).lower())

        direction = None
        if out.get("direction"):
            value = _get_field(raw, out["direction"])
            if value is not None:
                direction = (out.get("direction_map") or {}).get(value, value)

        explanation = None
        if out.get("explanation"):
            value = _get_field(raw, out["explanation"])
            explanation = str(value) if value else None

        return ParsedOutput(
            score=score,
            direction=direction,
            explanation=explanation,
            winner=winner,
            score_a=score_a,
            score_b=score_b,
            delta=delta,
        )

    # ---------- 适用条件（F18） ----------

    def check_applicable(
        self,
        width: int,
        height: int,
        image_format: str,
        *,
        is_region: bool = False,
    ) -> Optional[str]:
        """满足适用条件返回 None，否则返回不适用的原因。"""
        rules = self.applicability
        if is_region and rules.get("supports_region") is False:
            return "该实现依赖全局构图或全图上下文，不支持局部裁剪输入"
        short_side = min(width, height)
        if rules.get("min_side") and short_side < rules["min_side"]:
            prefix = "所选局部区域" if is_region else "图片"
            return f"{prefix}短边 {short_side} 像素，小于该项评估要求的 {rules['min_side']} 像素"
        if rules.get("max_side") and max(width, height) > rules["max_side"]:
            return f"图片长边 {max(width, height)} 像素，超过该项评估支持的 {rules['max_side']} 像素"
        formats = [f.lower() for f in rules.get("formats") or []]
        if formats and image_format.lower() not in formats:
            return f"该项评估不支持 {image_format} 格式（支持：{'、'.join(formats)}）"
        return None


def normalize_score(value: float, low: float, high: float, higher_is_better: bool = True) -> int:
    """把模型的原始分数线性换算到 0–100 的整数。超出范围的截断到 0 或 100。"""
    if high == low:
        raise ValueError("score_range 的上下限不能相等")
    ratio = (value - low) / (high - low)
    if not higher_is_better:
        ratio = 1 - ratio
    return round(min(max(ratio, 0.0), 1.0) * 100)


def _get_field(data: Dict[str, Any], dotted: str) -> Any:
    """按 a.b.c 的写法取嵌套字段，取不到返回 None。"""
    value: Any = data
    for key in dotted.split("."):
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


# 已加载过的函数，避免每次评估都重新执行一遍实现文件（例如重复加载模型权重）
_FUNCTION_CACHE: Dict[str, Callable[..., Dict[str, Any]]] = {}


def _load_function(folder: Path, spec: str, impl_id: str) -> Callable[..., Dict[str, Any]]:
    """按 "impl.py:evaluate" 的写法从实现文件夹里加载函数。"""
    file_name, _, func_name = spec.partition(":")
    path = folder / file_name
    cache_key = f"{path}:{func_name}"
    if cache_key not in _FUNCTION_CACHE:
        _FUNCTION_CACHE[cache_key] = _import_function(path, func_name, impl_id)
    return _FUNCTION_CACHE[cache_key]


def _import_function(path: Path, func_name: str, impl_id: str) -> Callable[..., Dict[str, Any]]:
    file_name = path.name
    if not path.exists():
        raise FileNotFoundError(f"{impl_id}: 找不到 {path}")
    module_spec = importlib.util.spec_from_file_location(f"iqagent_impl_{impl_id.replace('-', '_')}", path)
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    function = getattr(module, func_name or "evaluate", None)
    if function is None:
        raise AttributeError(f"{impl_id}: {file_name} 里没有函数 {func_name or 'evaluate'}")
    return function


def load_implementation(folder: Path) -> Implementation:
    data = yaml.safe_load((folder / MANIFEST_FILE).read_text(encoding="utf-8")) or {}
    for key in ("id", "capability", "kind", "version", "call", "output"):
        if not data.get(key):
            raise ValueError(f"{folder.name}/{MANIFEST_FILE}: 缺少必填字段 {key}")
    if data["kind"] not in KIND_PRIORITY:
        raise ValueError(f"{folder.name}/{MANIFEST_FILE}: kind 应为 {KIND_PRIORITY} 之一")
    return Implementation(
        id=data["id"],
        capability=data["capability"],
        kind=data["kind"],
        version=str(data["version"]),
        folder=folder,
        call=data["call"],
        output=data["output"],
        applicability=data.get("applicability") or {},
        enabled=bool(data.get("enabled", True)),
        mock=bool(data.get("mock", False)),
        author=data.get("author", ""),
        source=data.get("source", ""),
        name=data.get("name", "") or data["id"],
        description=data.get("description", ""),
    )


def load_implementations(directory: Path) -> List[Implementation]:
    """读取目录下所有实现。以 _ 开头的文件夹（如 _template）会被跳过。"""
    implementations = []
    for folder in sorted(p for p in directory.iterdir() if p.is_dir()):
        if folder.name.startswith(("_", ".")) or not (folder / MANIFEST_FILE).exists():
            continue
        implementations.append(load_implementation(folder))
    return implementations


def choose_implementation(
    candidates: List[Implementation],
    unmounted: Sequence[str] = (),
    forced: Sequence[str] = (),
) -> Optional[Implementation]:
    """一项能力有多个实现时选一个：

    0. 用户取消挂载的特色模型卡片（unmounted 里的实现 id）不用；
    1. 用户在界面上显式强制启用的卡片（forced，例如在线模式下主动试用某张示例 mock 卡片）最优先；
    2. 真实实现优先于 mock：有人接入真实模型或配置了真实底座后，未强制启用的 mock 自动让位；
    3. 再按 KIND_PRIORITY 的顺序（实验室模型 lab_model > 传统算法 algorithm > 闭源 API + skill）。
    """
    unmounted_set = set(unmounted)
    forced_set = set(forced)
    enabled = [impl for impl in candidates if impl.enabled and impl.id not in unmounted_set]
    enabled.sort(key=lambda impl: (0 if impl.id in forced_set else 1, impl.mock, KIND_PRIORITY.index(impl.kind)))
    return enabled[0] if enabled else None


def find_duplicates(candidates: List[Implementation]) -> List[List[Implementation]]:
    """找出同一能力下同类型的多个真实实现。同类实现应该直接替换（F12），并存说明忘了停用旧的。"""
    groups: Dict[str, List[Implementation]] = {}
    for impl in candidates:
        if impl.enabled and not impl.mock:
            groups.setdefault(impl.kind, []).append(impl)
    return [group for group in groups.values() if len(group) > 1]
