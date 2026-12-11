"""多模态基础视觉评估引擎（kind: api_skill 共用底座）。

设计要点：
1. 原图客观统计 + 多模态语义感知结合：先在 100% 原始分辨率上提取亮度分布、高光/暗部截断、
   对比度、中性灰色偏与色彩丰富度，再与限幅预览图（长边 <= 1280px）一起发送给多模态 API。
2. 同图单次合并调用 + Singleflight 并发防重 + SQLite 持久化缓存：
   按 (image_sha256, model, base_url, 提示词指纹) 缓存单次结构化评估结果；即使多线程同时请求同一张图的 5 个属性，
   也严格只发起 1 次多模态请求，降低约 80% 视觉 Token 成本与延迟，且进程重启后缓存依旧生效。
3. 去人设、契约化规格：不使用“你是资深专家”类角色扮演提示，直接给出客观判据表与严格 JSON 结构。
"""

import base64
import hashlib
import io
import json
import math
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageStat

from .cache import PersistentCache, fresh_results
from .config import load_settings

# (sha256, model, base_url, 提示词指纹) -> full parsed response dict
_VLM_CACHE: Dict[Tuple[str, ...], Dict[str, Any]] = {}
_CACHE_LOCK = threading.Lock()
_INFLIGHT_LOCKS: Dict[Tuple[str, ...], threading.Lock] = {}

MAX_PREVIEW_SIDE = 1280

VALID_EXPOSURE_DIRS = {"dark", "normal", "bright"}
VALID_WB_DIRS = {"warm", "neutral", "cool"}

TASK_SPEC = """\
Task: Evaluate single-image perceptual quality across five metrics (overall, exposure, contrast, white_balance, color) using BOTH the image content and the provided full-resolution pixel statistics.

Calibration bands (0-100, higher is better):
- 80-100: good — well-controlled, natural, no noticeable technical defect
- 60-79: fair — acceptable, minor deviation or room for improvement
- 40-59: low — clear defect affecting viewing quality
- 20-39: poor — severe clipping, flat contrast, strong unwanted cast, or heavy degradation
- 0-19: extreme — unusable / critically degraded

Rules:
1. Use scene semantics to interpret pixel statistics: genuine night/low-key scenes or bright snow/high-key scenes are NOT exposure defects if the main subject remains readable; intentional warm sunset or candlelight ambiance is NOT a severe white-balance error unless unintended cast degrades naturalness.
2. Describe only observable image quality attributes. Do NOT give editing, retouching, or shooting advice.
3. Return ONLY a valid JSON object matching this exact schema (no markdown fences, no extra keys):
{
  "overall": {"score": <int 0-100>, "explanation": "<1-2 concise Chinese sentences summarizing observable quality>"},
  "exposure": {"score": <int 0-100>, "direction": "<dark|normal|bright>"},
  "contrast": {"score": <int 0-100>},
  "white_balance": {"score": <int 0-100>, "direction": "<warm|neutral|cool>"},
  "color": {"score": <int 0-100>}
}
"""


def extract_image_stats(image_path: Path, include_histogram: bool = False) -> Dict[str, Any]:
    """在 100% 原始分辨率上提取精确像素统计，弥补多模态 API 缩放后的像素级读数误差。
    include_histogram=True 时额外返回 64-bin 降采样直方图（luma/r/g/b），供网页画质检视器渲染。
    """
    with Image.open(image_path) as img:
        width, height = img.size
        fmt = (img.format or image_path.suffix.lstrip(".")).upper()
        rgb = img.convert("RGB")
        gray = rgb.convert("L")

        # 亮度直方图（精确覆盖原图全部像素，耗时极低）
        hist = gray.histogram()
        total = max(1, sum(hist))
        cdf = 0
        p05 = p50 = p95 = None
        for level, count in enumerate(hist):
            cdf += count
            frac = cdf / total
            if p05 is None and frac >= 0.05:
                p05 = level
            if p50 is None and frac >= 0.50:
                p50 = level
            if p95 is None and frac >= 0.95:
                p95 = level
                break

        shadow_clip_pct = round(sum(hist[:8]) / total * 100.0, 2)       # luma < ~3%
        highlight_clip_pct = round(sum(hist[248:]) / total * 100.0, 2)  # luma > ~97%

        g_stat = ImageStat.Stat(gray)
        mean_luma = round(g_stat.mean[0] / 255.0, 3)
        rms_contrast = round(g_stat.stddev[0] / 255.0, 3)

        rgb_hist_raw = rgb.histogram() if include_histogram else None

        # 色偏与 Hasler-Süsstrunk 色彩丰富度在合理网格采样上计算，避免 4K 原图纯 Python 循环卡顿
        sample = rgb.copy()
        sample.thumbnail((256, 256))
        pixels = list(sample.getdata())
        n = max(1, len(pixels))

        r_vals = [p[0] for p in pixels]
        g_vals = [p[1] for p in pixels]
        b_vals = [p[2] for p in pixels]

        mean_r = sum(r_vals) / n
        mean_g = sum(g_vals) / n
        mean_b = sum(b_vals) / n

        # 近中性灰区域（排除极暗/极亮与高饱和像素）的 R-B 偏移
        neutral_rb = [
            (r - b) / 255.0
            for r, g, b in pixels
            if 35 <= (r + g + b) / 3.0 <= 220 and (max(r, g, b) - min(r, g, b)) <= 45
        ]
        neutral_warmth = (
            round(sum(neutral_rb) / len(neutral_rb), 4)
            if neutral_rb
            else round((mean_r - mean_b) / 255.0, 4)
        )

        # Hasler-Süsstrunk Colorfulness M
        rg = [r - g for r, g, _ in pixels]
        yb = [0.5 * (r + g) - b for r, g, b in pixels]
        mean_rg, mean_yb = sum(rg) / n, sum(yb) / n
        std_rg = math.sqrt(sum((x - mean_rg) ** 2 for x in rg) / n)
        std_yb = math.sqrt(sum((x - mean_yb) ** 2 for x in yb) / n)
        colorfulness = round(math.hypot(std_rg, std_yb) + 0.3 * math.hypot(mean_rg, mean_yb), 1)

        # HSV 平均饱和度
        hsv_s = ImageStat.Stat(sample.convert("HSV")).mean[1] / 255.0

    result: Dict[str, Any] = {
        "resolution": f"{width}x{height}",
        "width": width,
        "height": height,
        "format": fmt,
        "mean_luma": mean_luma,
        "median_luma": round(p50 / 255.0, 3),
        "p05_luma": round(p05 / 255.0, 3),
        "p95_luma": round(p95 / 255.0, 3),
        "dynamic_range_p95_p05": round((p95 - p05) / 255.0, 3),
        "rms_contrast": rms_contrast,
        "shadow_clip_pct": shadow_clip_pct,
        "highlight_clip_pct": highlight_clip_pct,
        "neutral_warmth_rb": neutral_warmth,
        "global_r_minus_b": round((mean_r - mean_b) / 255.0, 4),
        "colorfulness_hs": colorfulness,
        "mean_saturation": round(hsv_s, 3),
    }

    if include_histogram and rgb_hist_raw is not None:
        result["histogram"] = {
            "luma": _downsample_hist(hist, total, bins=64),
            "r": _downsample_hist(rgb_hist_raw[0:256], total, bins=64),
            "g": _downsample_hist(rgb_hist_raw[256:512], total, bins=64),
            "b": _downsample_hist(rgb_hist_raw[512:768], total, bins=64),
        }
    return result


def _downsample_hist(hist256: List[int], total: int, bins: int = 64) -> List[float]:
    step = 256 // bins
    grouped = [sum(hist256[i * step:(i + 1) * step]) / max(1, total) for i in range(bins)]
    peak = max(grouped) or 1.0
    return [round(v / peak, 4) for v in grouped]


def encode_preview_jpeg(image_path: Path, max_side: int = MAX_PREVIEW_SIDE) -> str:
    """在内存中生成限幅高质量预览图的 base64 data URI，不改动原图文件。"""
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        if max(rgb.size) > max_side:
            rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _extract_json(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if not match:
            raise ValueError(f"模型未返回合法 JSON：{cleaned[:200]}")
        return json.loads(match.group(0))


def _clamp_score(value: Any, name: str) -> int:
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"字段 {name}.score 不是有效数字：{value!r}") from exc
    return max(0, min(100, round(num)))


def _normalize_payload(raw: Dict[str, Any]) -> Dict[str, Any]:
    overall = raw.get("overall") or {}
    exposure = raw.get("exposure") or {}
    contrast = raw.get("contrast") or {}
    wb = raw.get("white_balance") or {}
    color = raw.get("color") or {}

    exp_dir = str(exposure.get("direction", "normal")).strip().lower()
    if exp_dir not in VALID_EXPOSURE_DIRS:
        exp_dir = "normal"

    wb_dir = str(wb.get("direction", "neutral")).strip().lower()
    if wb_dir not in VALID_WB_DIRS:
        wb_dir = "neutral"

    explanation = str(overall.get("explanation") or "").strip() or "已完成基础画质评估。"

    return {
        "overall": {"score": _clamp_score(overall.get("score"), "overall"), "explanation": explanation},
        "exposure": {"score": _clamp_score(exposure.get("score"), "exposure"), "direction": exp_dir},
        "contrast": {"score": _clamp_score(contrast.get("score"), "contrast")},
        "white_balance": {"score": _clamp_score(wb.get("score"), "white_balance"), "direction": wb_dir},
        "color": {"score": _clamp_score(color.get("score"), "color")},
    }


def cache_identity(sha256: str, model: str, base_url: str) -> Tuple[str, ...]:
    """缓存的键。包含提示词（TASK_SPEC）的指纹：改了评分标准，旧结果自动失效，不用手动清缓存。"""
    spec_fingerprint = hashlib.sha256(TASK_SPEC.encode("utf-8")).hexdigest()[:12]
    return (sha256, model, base_url, spec_fingerprint)


def _get_inflight_lock(cache_key: Tuple[str, ...]) -> threading.Lock:
    with _CACHE_LOCK:
        lock = _INFLIGHT_LOCKS.get(cache_key)
        if lock is None:
            lock = threading.Lock()
            _INFLIGHT_LOCKS[cache_key] = lock
        return lock


def evaluate_all_attributes(
    image_path: str,
    *,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    model: Optional[str] = None,
    use_cache: bool = True,
    timeout: float = 90.0,
) -> Dict[str, Any]:
    """对单张图执行一次合并多模态评估，返回 5 项标准结果与元信息。"""
    from openai import OpenAI

    settings = load_settings()
    key = api_key if api_key is not None else (settings.vlm_api_key or settings.llm_api_key)
    url = base_url if base_url is not None else (settings.vlm_base_url or settings.llm_base_url)
    mdl = model if model is not None else (settings.vlm_model or settings.llm_model)

    if not key:
        raise ValueError("未配置多模态 API Key（请设置 IQAGENT_LLM_API_KEY 或 IQAGENT_VLM_API_KEY）")

    path = Path(image_path)
    sha = _file_sha256(path)
    cache_key = cache_identity(sha, mdl, url)
    disk_key = "|".join(cache_key)
    fresh = fresh_results.get()
    memory_cache = _VLM_CACHE if fresh is None else fresh
    disk_cache = PersistentCache(settings.cache_db) if use_cache and fresh is None else None

    key_lock = _get_inflight_lock(cache_key) if use_cache else threading.Lock()
    with key_lock:
        if use_cache:
            with _CACHE_LOCK:
                if cache_key in memory_cache:
                    return memory_cache[cache_key]
            if disk_cache is not None:
                cached = disk_cache.get("vlm", disk_key)
                if cached is not None:
                    with _CACHE_LOCK:
                        memory_cache[cache_key] = cached
                    return cached

        full_stats = extract_image_stats(path, include_histogram=False)
        # 发给模型的统计字段保持精简紧凑
        prompt_stats = {
            k: v for k, v in full_stats.items() if k not in ("width", "height", "format")
        }
        data_uri = encode_preview_jpeg(path)

        user_content = [
            {
                "type": "text",
                "text": "Full-resolution pixel statistics (computed before preview resizing):\n"
                        + json.dumps(prompt_stats, ensure_ascii=False),
            },
            {"type": "image_url", "image_url": {"url": data_uri}},
        ]
        messages = [
            {"role": "system", "content": TASK_SPEC},
            {"role": "user", "content": user_content},
        ]

        client = OpenAI(api_key=key, base_url=url, timeout=timeout)
        started = time.monotonic()
        kwargs: Dict[str, Any] = {
            "model": mdl,
            "messages": messages,
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        resp = None
        for _ in range(3):
            try:
                resp = client.chat.completions.create(**kwargs)
                break
            except Exception as err:
                msg = str(err).lower()
                changed = False
                if ("response_format" in msg or "json_object" in msg) and "response_format" in kwargs:
                    kwargs.pop("response_format", None)
                    changed = True
                if "temperature" in msg and "temperature" in kwargs:
                    kwargs.pop("temperature", None)
                    changed = True
                if not changed:
                    raise
        elapsed_ms = int((time.monotonic() - started) * 1000)

        content = resp.choices[0].message.content or ""
        parsed = _normalize_payload(_extract_json(content))
        usage = None
        if getattr(resp, "usage", None) is not None:
            usage = {
                "prompt_tokens": getattr(resp.usage, "prompt_tokens", None),
                "completion_tokens": getattr(resp.usage, "completion_tokens", None),
                "total_tokens": getattr(resp.usage, "total_tokens", None),
            }
        parsed["_meta"] = {
            "model": mdl,
            "elapsed_ms": elapsed_ms,
            "usage": usage,
            "stats": prompt_stats,
        }

        if use_cache:
            with _CACHE_LOCK:
                memory_cache[cache_key] = parsed
            if disk_cache is not None:
                disk_cache.set("vlm", disk_key, parsed)
        return parsed


def evaluate_attribute(image_path: str, attribute: str) -> Dict[str, Any]:
    """供 implementations/skill_<attr>/impl.py 调用：取回对应单属性结果并保留 _meta 供 F16 记录。"""
    full = evaluate_all_attributes(image_path)
    result = dict(full[attribute])
    result["_meta"] = full["_meta"]
    return result
