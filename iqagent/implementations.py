"""能力实现：读取模型作者提供的接入文件（implementations/<名字>/manifest.yaml）并调用。

每个实现回答一件事：拿到一张图，给出某项能力的原始输出。支持两种调用方式：

- python：在实现文件夹里写一个函数 evaluate(image_path) -> dict
- http：实验室模型已经部署成 HTTP 接口时，只写 manifest.yaml，不用写代码

原始输出里哪个字段是分数、分数的范围、哪个字段是偏向，都在 manifest.yaml 的 output 段里说明，
框架据此把分数换算到统一的 0–100 分（F4）。
"""

import importlib.util
import mimetypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx
import yaml

MANIFEST_FILE = "manifest.yaml"

# 实现的类型（PRD §3.3）。同类实现直接替换，不同类实现可以并存。
# 多个实现之间怎么选（路由）以后再设计；现在按下面的顺序选第一个可用的。
KIND_PRIORITY = ["lab_model", "algorithm", "api_skill"]

# 实验室自己的模型在网页“特色模型”页上显示为一张特色模型卡片，用户可以取消挂载（默认挂载）。
# 取消挂载后，这项属性改由其他实现（基础实现）来评。
CARD_KIND = "lab_model"


@dataclass
class ParsedOutput:
    """从原始输出里取出的结果。score 已换算到 0–100。"""
    score: Optional[int]
    direction: Optional[str]      # 已对应到能力定义里的取值，例如 dark / normal / bright
    explanation: Optional[str]


@dataclass
class Implementation:
    id: str
    capability: str               # 实现的是哪项能力，例如 exposure.single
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

    # ---------- 调用 ----------

    def run(self, image_path: Path) -> Dict[str, Any]:
        """调用实现，返回原始输出（一个 dict）。原图原样传入，不做缩放或重新压缩。"""
        call_type = self.call.get("type")
        if call_type == "python":
            return self._run_python(image_path)
        if call_type == "http":
            return self._run_http(image_path)
        raise ValueError(f"{self.id}: 不认识的调用方式 {call_type!r}，应为 python 或 http")

    def _run_python(self, image_path: Path) -> Dict[str, Any]:
        function = _load_function(self.folder, self.call.get("function", "impl.py:evaluate"), self.id)
        result = function(str(image_path))
        if not isinstance(result, dict):
            raise TypeError(f"{self.id}: evaluate() 应返回 dict，实际返回了 {type(result).__name__}")
        return result

    def _run_http(self, image_path: Path) -> Dict[str, Any]:
        url = self.call.get("url")
        if not url:
            raise ValueError(f"{self.id}: http 方式需要填写 call.url")
        mime = mimetypes.guess_type(image_path.name)[0] or "application/octet-stream"
        with image_path.open("rb") as f:
            response = httpx.post(
                url,
                files={self.call.get("file_field", "image"): (image_path.name, f, mime)},
                data=self.call.get("params") or {},
                headers=self.call.get("headers") or {},
                timeout=float(self.call.get("timeout", 60)),
            )
        response.raise_for_status()
        return response.json()

    # ---------- 解析输出 ----------

    def parse(self, raw: Dict[str, Any]) -> ParsedOutput:
        out = self.output
        score = None
        if out.get("score"):
            value = _get_field(raw, out["score"])
            if value is None:
                raise ValueError(f"{self.id}: 原始输出里没有分数字段 {out['score']!r}")
            low, high = out.get("score_range", [0, 1])
            score = normalize_score(float(value), float(low), float(high), out.get("higher_is_better", True))

        direction = None
        if out.get("direction"):
            value = _get_field(raw, out["direction"])
            if value is not None:
                direction = (out.get("direction_map") or {}).get(value, value)

        explanation = None
        if out.get("explanation"):
            value = _get_field(raw, out["explanation"])
            explanation = str(value) if value else None

        return ParsedOutput(score=score, direction=direction, explanation=explanation)

    # ---------- 适用条件（F18） ----------

    def check_applicable(self, width: int, height: int, image_format: str) -> Optional[str]:
        """满足适用条件返回 None，否则返回不适用的原因。"""
        rules = self.applicability
        short_side = min(width, height)
        if rules.get("min_side") and short_side < rules["min_side"]:
            return f"图片短边 {short_side} 像素，小于该项评估要求的 {rules['min_side']} 像素"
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
_FUNCTION_CACHE: Dict[str, Callable[[str], Dict[str, Any]]] = {}


def _load_function(folder: Path, spec: str, impl_id: str) -> Callable[[str], Dict[str, Any]]:
    """按 "impl.py:evaluate" 的写法从实现文件夹里加载函数。"""
    file_name, _, func_name = spec.partition(":")
    path = folder / file_name
    cache_key = f"{path}:{func_name}"
    if cache_key not in _FUNCTION_CACHE:
        _FUNCTION_CACHE[cache_key] = _import_function(path, func_name, impl_id)
    return _FUNCTION_CACHE[cache_key]


def _import_function(path: Path, func_name: str, impl_id: str) -> Callable[[str], Dict[str, Any]]:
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


def choose_implementation(candidates: List[Implementation], unmounted=()) -> Optional[Implementation]:
    """一项能力有多个实现时选一个。路由规则以后再设计，现在的规则是：

    0. 用户取消挂载的特色模型卡片（unmounted 里的实现 id）不用；
    1. 真实实现优先于 mock：有人接入真实模型后，mock 自动让位，不用手动删除；
    2. 再按 KIND_PRIORITY 的顺序（实验室模型 > 传统算法 > 闭源 API + skill）。
    """
    enabled = [impl for impl in candidates if impl.enabled and impl.id not in unmounted]
    enabled.sort(key=lambda impl: (impl.mock, KIND_PRIORITY.index(impl.kind)))
    return enabled[0] if enabled else None


def find_duplicates(candidates: List[Implementation]) -> List[List[Implementation]]:
    """找出同一能力下同类型的多个真实实现。同类实现应该直接替换（F12），并存说明忘了停用旧的。"""
    groups = {}
    for impl in candidates:
        if impl.enabled and not impl.mock:
            groups.setdefault(impl.kind, []).append(impl)
    return [group for group in groups.values() if len(group) > 1]
