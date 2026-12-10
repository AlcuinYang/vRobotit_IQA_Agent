"""主动式区域级画质分析引擎：统一支持路线 A（物理信号连通域检测）与路线 B（像素级语义分割 / VLM 定位）。

设计原则：
- 将「区域提议（Proposal）」与「区域评估（Scoring）」彻底解耦；
- 路线 A（signal）：纯 Pillow + 标准库在亮度通道做网格连通域聚合，零额外重依赖，毫秒级定位过曝/欠曝区；
  若配置了在线 VLM Key，可对画好编号框的预览图做一次轻量语义命名。
- 路线 B（semantic）：
  - 优先调用远程像素级语义分割服务（IQAGENT_SEGMENT_URL，如 GroundingDINO + SAM 2.1 Large），
    获取精确像素级二值 Mask，按真实物体轮廓渲染半透明高亮，并仅在前景 Mask 像素内计算客观亮度/截断/色偏统计；
  - 未配置分割服务（或服务不可达）时平滑回退到 VLM 矩形框 Grounding；
  - 内置重叠框 IoU 去重，避免近义词（如“河”和“河水”）产生重复区域。
"""

import base64
import collections
import io
import json
import math
import mimetypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from PIL import Image, ImageChops, ImageDraw, ImageFilter

from .config import Settings
from .vlm_skill import _extract_json, encode_preview_jpeg

# 常见摄影与自然场景中文目标 -> GroundingDINO 英文提示词映射表
_ZH_TO_EN_TARGETS: Dict[str, str] = {
    "河": "river, water",
    "河流": "river, water",
    "河水": "river, water",
    "河道": "river, water",
    "湖": "lake, water",
    "湖泊": "lake, water",
    "湖面": "lake, water",
    "水面": "water",
    "海": "sea, ocean, water",
    "海面": "sea, ocean, water",
    "天空": "sky",
    "天": "sky",
    "云": "cloud",
    "云层": "cloud",
    "山": "mountain",
    "远山": "mountain",
    "山峰": "mountain",
    "树": "tree",
    "树木": "tree",
    "森林": "forest, trees",
    "树林": "forest, trees",
    "草": "grass",
    "草地": "grass",
    "草坡": "grass",
    "人": "person",
    "人物": "person",
    "人像": "person, face",
    "人脸": "face",
    "脸": "face",
    "脸部": "face",
    "皮肤": "skin, face",
    "建筑": "building",
    "建筑物": "building",
    "房子": "house, building",
    "楼房": "building",
    "道路": "road",
    "路面": "road",
    "桥": "bridge",
    "花": "flower",
    "植物": "plant",
    "阴影": "shadow",
    "暗部": "dark shadow area",
    "高光": "bright highlight area",
    "前景": "foreground",
    "背景": "background",
    "主体": "main subject",
    "车辆": "car, vehicle",
    "汽车": "car",
    "灯光": "light, lamp",
    "灯": "light, lamp",
    "食物": "food",
    "商品": "product, object",
}


@dataclass
class ProposedRegion:
    id: str                                   # R1, R2, ...
    label: str                                # 语义或方位标签，如“河”“左上角天空高光区”
    issue: str                                # "overexposed" | "underexposed" | "semantic"
    bbox: Dict[str, int]                      # 原图 100% 像素坐标 {x, y, width, height}
    area_pct: float                           # 占全图面积百分比（有 Mask 时为真实前景像素占比）
    source: str                               # "signal" | "sam2_segment" | "vlm_bbox"
    stats: Dict[str, Any] = field(default_factory=dict)
    score: Optional[float] = None             # 检测/分割置信度（可选）
    mask_png_bytes: Optional[bytes] = None    # 仅在内存中使用，不序列化到 JSON
    aliases: List[str] = field(default_factory=list)   # 去重时并入本区域的其他目标名（如“河水”并入“河”）
    score_bbox: Optional[Dict[str, int]] = None        # 实际送去打分的矩形；None 表示就是 bbox
    score_scope: str = "bbox"                 # "bbox" 按外接矩形打分 | "object_interior" 按物体内部矩形打分
    scope_note: str = ""                      # 给用户看的打分范围说明

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "id": self.id,
            "label": self.label,
            "issue": self.issue,
            "bbox": self.bbox,
            "area_pct": self.area_pct,
            "source": self.source,
            "stats": self.stats,
            "has_mask": self.mask_png_bytes is not None,
        }
        if self.score is not None:
            d["confidence"] = round(float(self.score), 3)
        return d


def translate_target(label: str, query: Optional[str] = None) -> Tuple[str, bool]:
    """把目标名换成 GroundingDINO 能懂的英文检测词，返回 (检测词, 是否可靠)。
    优先用大脑给的英文词，其次查对照表；都没有时原样返回，并标记为不可靠（中文词检测效果差）。"""
    if query and query.strip():
        return query.strip(), True
    clean = label.strip()
    translated = _translate_target_to_query(clean)
    if translated != clean:
        return translated, True
    return clean, clean.isascii()


def _translate_target_to_query(label: str) -> str:
    clean = label.strip()
    if clean in _ZH_TO_EN_TARGETS:
        return _ZH_TO_EN_TARGETS[clean]
    for zh, en in _ZH_TO_EN_TARGETS.items():
        if zh in clean:
            return en
    return clean


def _bbox_iou(a: Dict[str, int], b: Dict[str, int]) -> float:
    ax0, ay0, ax1, ay1 = a["x"], a["y"], a["x"] + a["width"], a["y"] + a["height"]
    bx0, by0, bx1, by1 = b["x"], b["y"], b["x"] + b["width"], b["y"] + b["height"]
    ix0, iy0 = max(ax0, bx0), max(ay0, by0)
    ix1, iy1 = min(ax1, bx1), min(ay1, by1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    inter = (ix1 - ix0) * (iy1 - iy0)
    union = (ax1 - ax0) * (ay1 - ay0) + (bx1 - bx0) * (by1 - by0) - inter
    return inter / max(1, union)


def _dedup_regions(regions: List[ProposedRegion], iou_threshold: float = 0.72) -> List[ProposedRegion]:
    """对高度重叠的近义词区域（如“河”与“河水”）去重，保留置信度或面积更优的一项。"""
    ordered = sorted(
        regions,
        key=lambda r: (1 if r.mask_png_bytes is not None else 0, r.score or 0.0, r.area_pct),
        reverse=True,
    )
    kept: List[ProposedRegion] = []
    for cand in ordered:
        same = next((k for k in kept if _bbox_iou(cand.bbox, k.bbox) >= iou_threshold), None)
        if same is not None:
            # 近义词区域并入已保留的区域，记下名字，避免之后被当成“没找到”
            same.aliases.extend([cand.label] + cand.aliases)
            continue
        kept.append(cand)
    for idx, reg in enumerate(kept, 1):
        reg.id = f"R{idx}"
    return kept


def _extract_masked_stats(image_path: Path, mask_png_bytes: bytes) -> Dict[str, Any]:
    """严格仅在 Mask 前景像素（value >= 128）上计算亮度、截断率与色温统计，彻底剔除背景干扰。"""
    try:
        with Image.open(image_path) as img, Image.open(io.BytesIO(mask_png_bytes)) as m_img:
            rgb = img.convert("RGB")
            mask = m_img.convert("L")
            if mask.size != rgb.size:
                mask = mask.resize(rgb.size, Image.Resampling.NEAREST)
            # 适当降采样以在 4K 大图上保持毫秒级速度
            max_s = 384
            if max(rgb.size) > max_s:
                scale = max_s / max(rgb.size)
                ns = (max(1, int(round(rgb.width * scale))), max(1, int(round(rgb.height * scale))))
                rgb = rgb.resize(ns, Image.Resampling.BILINEAR)
                mask = mask.resize(ns, Image.Resampling.NEAREST)

            gray = rgb.convert("L")
            g_data = list(gray.getdata())
            r_data = list(rgb.getdata())
            m_data = list(mask.getdata())

            fg_luma = [g for g, m in zip(g_data, m_data) if m >= 128]
            if not fg_luma:
                return {}
            n = len(fg_luma)
            mean_l = sum(fg_luma) / (n * 255.0)
            shadow_pct = sum(1 for v in fg_luma if v <= 12) / n * 100.0
            highlight_pct = sum(1 for v in fg_luma if v >= 245) / n * 100.0
            var = sum((v / 255.0 - mean_l) ** 2 for v in fg_luma) / n
            rms_c = var ** 0.5

            fg_rb = [(p[0] - p[2]) / 255.0 for p, m in zip(r_data, m_data) if m >= 128]
            warmth = sum(fg_rb) / max(1, len(fg_rb))

            return {
                "masked_pixel_stats": True,
                "mean_luma": round(mean_l, 3),
                "shadow_clip_pct": round(shadow_pct, 2),
                "highlight_clip_pct": round(highlight_pct, 2),
                "rms_contrast": round(rms_c, 3),
                "mean_r_minus_b": round(warmth, 4),
            }
    except Exception:
        return {}


def _position_name(cx_norm: float, cy_norm: float) -> str:
    h = "左" if cx_norm < 0.36 else ("右" if cx_norm > 0.64 else "中")
    v = "上" if cy_norm < 0.36 else ("下" if cy_norm > 0.64 else "中")
    if h == "中" and v == "中":
        return "画面中央"
    if h == "中":
        return f"画面{v}部"
    if v == "中":
        return f"画面{h}侧"
    return f"画面{h}{v}角"


def _connected_components(mask: List[List[bool]], gw: int, gh: int) -> List[Tuple[int, int, int, int, int]]:
    """4-邻域 BFS 提取连通域，返回列表 [(min_x, min_y, max_x, max_y, pixel_count)]。"""
    visited = [[False] * gw for _ in range(gh)]
    comps: List[Tuple[int, int, int, int, int]] = []
    for y in range(gh):
        for x in range(gw):
            if not mask[y][x] or visited[y][x]:
                continue
            q = collections.deque([(x, y)])
            visited[y][x] = True
            min_x = max_x = x
            min_y = max_y = y
            count = 0
            while q:
                cx, cy = q.popleft()
                count += 1
                if cx < min_x:
                    min_x = cx
                if cx > max_x:
                    max_x = cx
                if cy < min_y:
                    min_y = cy
                if cy > max_y:
                    max_y = cy
                for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                    if 0 <= nx < gw and 0 <= ny < gh and mask[ny][nx] and not visited[ny][nx]:
                        visited[ny][nx] = True
                        q.append((nx, ny))
            comps.append((min_x, min_y, max_x, max_y, count))
    return comps


def propose_signal_regions(
    image_path: Path,
    *,
    max_regions: int = 4,
    min_side: int = 32,
    high_threshold: int = 242,
    low_threshold: int = 22,
    min_area_pct: float = 0.8,
) -> List[ProposedRegion]:
    """路线 A：基于原图亮度分布的物理信号连通域检测，自动定位过曝区与欠曝区。"""
    with Image.open(image_path) as img:
        orig_w, orig_h = img.size
        gray = img.convert("L")
        grid_max = 128
        scale = min(1.0, grid_max / max(orig_w, orig_h))
        gw = max(16, int(round(orig_w * scale)))
        gh = max(16, int(round(orig_h * scale)))
        small = gray.resize((gw, gh), Image.Resampling.BILINEAR)
        pixels = list(small.getdata())

    total_grid = gw * gh
    over_mask = [[pixels[y * gw + x] >= high_threshold for x in range(gw)] for y in range(gh)]
    under_mask = [[pixels[y * gw + x] <= low_threshold for x in range(gw)] for y in range(gh)]

    def extract_candidates(mask: List[List[bool]], issue: str, suffix: str) -> List[ProposedRegion]:
        comps = _connected_components(mask, gw, gh)
        comps.sort(key=lambda c: c[4], reverse=True)
        out: List[ProposedRegion] = []
        for min_x, min_y, max_x, max_y, count in comps:
            area_pct = round(count / total_grid * 100.0, 2)
            if area_pct < min_area_pct:
                continue
            px0 = int(round(min_x / gw * orig_w))
            py0 = int(round(min_y / gh * orig_h))
            px1 = int(round((max_x + 1) / gw * orig_w))
            py1 = int(round((max_y + 1) / gh * orig_h))
            pad_x = int(round((px1 - px0) * 0.04))
            pad_y = int(round((py1 - py0) * 0.04))
            x0 = max(0, px0 - pad_x)
            y0 = max(0, py0 - pad_y)
            x1 = min(orig_w, px1 + pad_x)
            y1 = min(orig_h, py1 + pad_y)
            bw, bh = x1 - x0, y1 - y0
            if min(bw, bh) < min_side:
                continue

            cx_norm = ((x0 + x1) / 2.0) / max(1, orig_w)
            cy_norm = ((y0 + y1) / 2.0) / max(1, orig_h)
            sub_vals = [
                pixels[yy * gw + xx]
                for yy in range(min_y, max_y + 1)
                for xx in range(min_x, max_x + 1)
            ]
            mean_luma = round((sum(sub_vals) / max(1, len(sub_vals))) / 255.0, 3)
            out.append(ProposedRegion(
                id="",
                label=f"{_position_name(cx_norm, cy_norm)}{suffix}",
                issue=issue,
                bbox={"x": x0, "y": y0, "width": bw, "height": bh},
                area_pct=area_pct,
                source="signal",
                stats={"mean_luma": mean_luma, "extreme_area_pct": area_pct},
            ))
        return out

    over_list = extract_candidates(over_mask, "overexposed", "过曝高光区")
    under_list = extract_candidates(under_mask, "underexposed", "欠曝暗部区")

    half = max(1, max_regions // 2)
    chosen: List[ProposedRegion] = over_list[:half] + under_list[:half]
    rem = max_regions - len(chosen)
    if rem > 0:
        leftovers = sorted(over_list[half:] + under_list[half:], key=lambda r: r.area_pct, reverse=True)
        chosen.extend(leftovers[:rem])

    for idx, reg in enumerate(chosen, 1):
        reg.id = f"R{idx}"
    return chosen


def propose_segment_regions(
    image_path: Path,
    targets: List[str],
    settings: Settings,
    *,
    min_side: int = 32,
    timeout: float = 60.0,
    queries: Optional[List[str]] = None,
) -> List[ProposedRegion]:
    """路线 B 优先实现：调用远程 GroundingDINO + SAM 2.1 HTTP 服务，获取像素级语义分割 Mask。
    queries 是与 targets 一一对应的英文检测词（由大脑给出），缺了的再查对照表。"""
    base = (settings.segment_url or "").strip().rstrip("/")
    if not base:
        raise ValueError("未配置 IQAGENT_SEGMENT_URL")
    url = base if base.endswith("/segment") else f"{base}/segment"

    queries = list(queries or [])
    payload_targets = []
    for i, t in enumerate(targets):
        if not t.strip():
            continue
        query, _ = translate_target(t, queries[i] if i < len(queries) else None)
        payload_targets.append({"label": t, "query": query})
    headers: Dict[str, str] = {}
    if settings.segment_token:
        headers["Authorization"] = f"Bearer {settings.segment_token}"

    mime = mimetypes.guess_type(image_path.name)[0] or "application/octet-stream"
    with image_path.open("rb") as f:
        resp = httpx.post(
            url,
            files={"image": (image_path.name, f, mime)},
            data={"targets": json.dumps(payload_targets, ensure_ascii=False)},
            headers=headers,
            timeout=timeout,
        )
    resp.raise_for_status()
    data = resp.json()

    items = data.get("regions") if isinstance(data, dict) else []
    if not isinstance(items, list):
        return []

    proposed: List[ProposedRegion] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        bbox = item.get("bbox")
        if not isinstance(bbox, dict):
            continue
        bw = int(bbox.get("width", 0))
        bh = int(bbox.get("height", 0))
        if min(bw, bh) < min_side:
            continue

        mask_b64 = item.get("mask_png_base64")
        mask_bytes = base64.b64decode(mask_b64) if isinstance(mask_b64, str) and mask_b64 else None
        stats = _extract_masked_stats(image_path, mask_bytes) if mask_bytes else {}

        proposed.append(ProposedRegion(
            id=f"R{len(proposed) + 1}",
            label=str(item.get("label") or f"目标区域 {len(proposed) + 1}").strip(),
            issue="semantic",
            bbox={
                "x": int(bbox.get("x", 0)),
                "y": int(bbox.get("y", 0)),
                "width": bw,
                "height": bh,
            },
            area_pct=round(float(item.get("area_pct", 0.0)), 2),
            source="sam2_segment",
            stats=stats,
            score=float(item["score"]) if item.get("score") is not None else None,
            mask_png_bytes=mask_bytes,
        ))
    return _dedup_regions(proposed)


def propose_semantic_regions(
    image_path: Path,
    targets: List[str],
    settings: Settings,
    *,
    min_side: int = 32,
    timeout: float = 60.0,
    queries: Optional[List[str]] = None,
) -> List[ProposedRegion]:
    """路线 B 统一入口：优先调用远程 SAM 2.1 像素级语义分割服务，未配置或不可达时回退 VLM 矩形框定位。"""
    if settings.segment_url:
        try:
            return propose_segment_regions(
                image_path, targets, settings, min_side=min_side, timeout=timeout, queries=queries,
            )
        except Exception:
            # 远程分割服务暂时不可达时，若配了 VLM Key 则平滑降级到 VLM BBox，否则继续抛出
            if not (settings.vlm_api_key or settings.llm_api_key):
                raise

    key = settings.vlm_api_key or settings.llm_api_key
    url = settings.vlm_base_url or settings.llm_base_url
    model = settings.vlm_model or settings.llm_model
    if not key:
        raise ValueError("语义区域定位需要配置 IQAGENT_SEGMENT_URL 或在线多模态 API Key")

    from openai import OpenAI

    with Image.open(image_path) as img:
        orig_w, orig_h = img.size

    data_uri = encode_preview_jpeg(image_path)
    prompt = (
        "Locate the requested semantic regions in this image and return ONLY a valid JSON object.\n"
        f"Requested targets: {json.dumps(targets, ensure_ascii=False)}\n"
        "For each target found in the image, return normalized coordinates in [0.0, 1.0]:\n"
        '{"regions": [{"label": "<target name>", "x": <0..1>, "y": <0..1>, "width": <0..1>, "height": <0..1>}]}\n'
        "Rules: x,y is top-left corner. Omit targets that do not appear in the image. No markdown fences."
    )
    client = OpenAI(api_key=key, base_url=url, timeout=timeout)
    resp = client.chat.completions.create(
        model=model,
        temperature=0,
        messages=[
            {"role": "system", "content": "You are a precise image region grounding assistant. Return strict JSON only."},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ],
            },
        ],
    )
    raw = _extract_json(resp.choices[0].message.content or "{}")
    items = raw.get("regions") if isinstance(raw, dict) else []
    if not isinstance(items, list):
        return []

    proposed: List[ProposedRegion] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            rx = float(item.get("x", 0))
            ry = float(item.get("y", 0))
            rw = float(item.get("width", item.get("w", 0)))
            rh = float(item.get("height", item.get("h", 0)))
        except (TypeError, ValueError):
            continue
        if rw <= 0 or rh <= 0:
            continue
        if max(rx, ry, rw, rh) > 1.0:
            scale_div = 1000.0 if max(rx, ry, rw, rh) <= 1000.0 else float(max(orig_w, orig_h))
            rx, ry, rw, rh = rx / scale_div, ry / scale_div, rw / scale_div, rh / scale_div

        x0 = max(0, min(int(round(rx * orig_w)), orig_w - 1))
        y0 = max(0, min(int(round(ry * orig_h)), orig_h - 1))
        bw = max(1, min(int(round(rw * orig_w)), orig_w - x0))
        bh = max(1, min(int(round(rh * orig_h)), orig_h - y0))
        if min(bw, bh) < min_side:
            continue

        area_pct = round((bw * bh) / max(1, orig_w * orig_h) * 100.0, 2)
        proposed.append(ProposedRegion(
            id=f"R{len(proposed) + 1}",
            label=str(item.get("label") or f"目标区域 {len(proposed) + 1}").strip(),
            issue="semantic",
            bbox={"x": x0, "y": y0, "width": bw, "height": bh},
            area_pct=area_pct,
            source="vlm_bbox",
        ))
    return _dedup_regions(proposed)


# 物体内部矩形至少要覆盖物体这么大比例的面积，才用它打分；否则退回外接矩形
INNER_BOX_MIN_SHARE = 0.3


def largest_inner_box(mask_png_bytes: bytes, image_size: Tuple[int, int], grid_max: int = 128) -> Optional[Dict[str, Any]]:
    """在 Mask 里找一个完全落在物体内部的最大矩形（原图像素坐标）。

    做法：把 Mask 缩成不超过 grid_max 的网格，几乎全被物体覆盖的格子记为“在内部”，
    再逐行用直方图法求全是内部格子的最大矩形。返回 {"box", "mask_area_px"}；Mask 为空时返回 None。
    """
    orig_w, orig_h = image_size
    with Image.open(io.BytesIO(mask_png_bytes)) as m_img:
        binary = m_img.convert("L").point(lambda v: 255 if v >= 128 else 0)
    mw, mh = binary.size
    fg_count = binary.histogram()[255]
    if fg_count == 0:
        return None
    mask_area_px = fg_count / (mw * mh) * (orig_w * orig_h)

    scale = min(1.0, grid_max / max(mw, mh))
    gw, gh = max(1, int(round(mw * scale))), max(1, int(round(mh * scale)))
    cells = list(binary.resize((gw, gh), Image.Resampling.BOX).getdata())

    best = (0, 0, 0, 0, 0)                     # 面积, 列, 行, 宽, 高（单位：格）
    heights = [0] * gw
    for y in range(gh):
        for x in range(gw):
            heights[x] = heights[x] + 1 if cells[y * gw + x] >= 250 else 0
        stack: List[Tuple[int, int]] = []      # (起始列, 高度)
        for x in range(gw + 1):
            h = heights[x] if x < gw else 0
            start = x
            while stack and stack[-1][1] >= h:
                sx, sh = stack.pop()
                area = sh * (x - sx)
                if area > best[0]:
                    best = (area, sx, y - sh + 1, x - sx, sh)
                start = sx
            stack.append((start, h))
    if best[0] == 0:
        return {"box": None, "mask_area_px": mask_area_px}

    _, gx, gy, gwid, ghei = best
    fx, fy = orig_w / gw, orig_h / gh
    # 向内取整，保证矩形不越出物体
    x0, y0 = math.ceil(gx * fx), math.ceil(gy * fy)
    x1, y1 = math.floor((gx + gwid) * fx), math.floor((gy + ghei) * fy)
    if x1 <= x0 or y1 <= y0:
        return {"box": None, "mask_area_px": mask_area_px}
    return {"box": {"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}, "mask_area_px": mask_area_px}


def choose_scoring_box(reg: ProposedRegion, image_size: Tuple[int, int], min_side: int = 32) -> None:
    """决定这个区域用哪个矩形去打分，结果写回 reg.score_bbox / score_scope / scope_note。

    评估模型只接受矩形图片，所以有像素级轮廓时，优先用物体内部的最大矩形（只含物体本身的原图像素，
    不改动任何像素）；物体太细长或不规则、内部取不到够大的矩形时，退回外接矩形并说明框内物体占多少。
    """
    reg.score_bbox, reg.score_scope, reg.scope_note = None, "bbox", ""
    if reg.source == "signal":
        return                                  # 过曝/欠曝区本身就是按矩形圈出来的
    if reg.mask_png_bytes is None:
        reg.scope_note = "没有像素级轮廓（分割服务未配置或不可用），分数按定位矩形评估，框内可能包含周边内容"
        return

    bbox_area = max(1, reg.bbox["width"] * reg.bbox["height"])
    try:
        info = largest_inner_box(reg.mask_png_bytes, image_size)
    except Exception:
        info = None
    if info is None:
        reg.scope_note = "像素级轮廓无法读取，分数按外接矩形评估，框内可能包含周边内容"
        return

    inner = info["box"]
    mask_area = max(1.0, info["mask_area_px"])
    if inner and min(inner["width"], inner["height"]) >= min_side:
        share = inner["width"] * inner["height"] / mask_area
        if share >= INNER_BOX_MIN_SHARE:
            reg.score_bbox = inner
            reg.score_scope = "object_interior"
            reg.scope_note = f"分数按物体内部最大矩形评估（覆盖物体面积约 {min(share, 1.0):.0%}），只含物体本身的像素"
            return

    coverage = min(1.0, mask_area / bbox_area)
    reg.scope_note = (f"物体形状细长或不规则，内部取不到足够大的矩形，分数按外接矩形评估，"
                      f"框内物体像素约占 {coverage:.0%}，其余是周边内容")


def name_regions_with_vlm(
    overlay_path: Path,
    regions: List[ProposedRegion],
    settings: Settings,
    *,
    timeout: float = 45.0,
) -> None:
    """可选增强：将已画好 R1/R2 编号框的叠加图发给 VLM，为物理信号检测出的框补充一句中文语义名。"""
    key = settings.vlm_api_key or settings.llm_api_key
    url = settings.vlm_base_url or settings.llm_base_url
    model = settings.vlm_model or settings.llm_model
    if not key or not regions or not overlay_path.is_file():
        return

    try:
        from openai import OpenAI

        data_uri = encode_preview_jpeg(overlay_path, max_side=1024)
        ids = [r.id for r in regions]
        prompt = (
            f"The image has labeled boxes {ids}. Briefly name what object/scene content is inside each box in concise Chinese (4-10 chars each).\n"
            'Return ONLY JSON mapping box id to name, e.g. {"R1": "左上角天空云层", "R2": "前景建筑阴影"}.'
        )
        client = OpenAI(api_key=key, base_url=url, timeout=timeout)
        resp = client.chat.completions.create(
            model=model,
            temperature=0,
            messages=[
                {"role": "system", "content": "Return strict JSON only."},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": data_uri}},
                    ],
                },
            ],
        )
        mapping = _extract_json(resp.choices[0].message.content or "{}")
        if isinstance(mapping, dict):
            for r in regions:
                name = str(mapping.get(r.id) or "").strip()
                if name:
                    suffix = "（过曝区）" if r.issue == "overexposed" else ("（欠曝区）" if r.issue == "underexposed" else "")
                    r.label = f"{name}{suffix}"
    except Exception:
        return


def render_region_overlay(
    image_path: Path,
    regions: List[ProposedRegion],
    output_dir: Path,
    assessment_id: str,
    *,
    max_side: int = 1280,
) -> Path:
    """绘制区域叠加可视化图：
    - 若区域带有像素级 Mask（SAM 2.1），按真实物体轮廓半透明填充并绘制 2px 清晰边缘轮廓线；
    - 否则按矩形框半透明填充与描边。
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / f"overlay-{assessment_id}.jpg"

    issue_palette = {
        "overexposed": ((239, 68, 68), (220, 38, 38)),       # 红：过曝
        "underexposed": ((59, 130, 246), (37, 99, 235)),     # 蓝：欠曝
    }
    semantic_cycle = [
        ((79, 70, 229), (67, 56, 202)),      # 靛紫
        ((14, 165, 233), (2, 132, 199)),     # 天青
        ((16, 185, 129), (5, 150, 105)),     # 翠绿
        ((245, 158, 11), (217, 119, 6)),     # 琥珀
        ((236, 72, 153), (219, 39, 119)),    # 玫红
    ]

    with Image.open(image_path) as img:
        orig_w, orig_h = img.size
        base = img.convert("RGBA")
        if max(orig_w, orig_h) > max_side:
            base.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        rw, rh = base.size
        sx = rw / max(1, orig_w)
        sy = rh / max(1, orig_h)

        overlay = Image.new("RGBA", (rw, rh), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        stroke = max(2, int(round(min(rw, rh) * 0.004)))
        sem_idx = 0

        for reg in regions:
            if reg.issue in issue_palette:
                fill_rgb, border_rgb = issue_palette[reg.issue]
            else:
                fill_rgb, border_rgb = semantic_cycle[sem_idx % len(semantic_cycle)]
                sem_idx += 1

            bx = reg.bbox
            x0 = int(round(bx["x"] * sx))
            y0 = int(round(bx["y"] * sy))
            x1 = int(round((bx["x"] + bx["width"]) * sx))
            y1 = int(round((bx["y"] + bx["height"]) * sy))

            if reg.mask_png_bytes:
                # 像素级真实轮廓渲染（半透明填充 + 清晰轮廓边线）
                with Image.open(io.BytesIO(reg.mask_png_bytes)) as m_raw:
                    m_resized = m_raw.convert("L").resize((rw, rh), Image.Resampling.NEAREST)
                    # 二值化保证干净
                    binary = m_resized.point(lambda v: 255 if v >= 128 else 0)
                    # 半透明前景着色
                    fill_alpha = binary.point(lambda v: 82 if v else 0)
                    color_layer = Image.new("RGBA", (rw, rh), (*fill_rgb, 255))
                    color_layer.putalpha(fill_alpha)
                    overlay = Image.alpha_composite(overlay, color_layer)

                    # 形态学膨胀减原图得到清晰外轮廓线
                    dilated = binary.filter(ImageFilter.MaxFilter(5))
                    edge_mask = ImageChops.difference(dilated, binary)
                    edge_alpha = edge_mask.point(lambda v: 235 if v else 0)
                    edge_layer = Image.new("RGBA", (rw, rh), (*border_rgb, 255))
                    edge_layer.putalpha(edge_alpha)
                    overlay = Image.alpha_composite(overlay, edge_layer)
                    draw = ImageDraw.Draw(overlay)

                    # 徽章放在前景轮廓外接框的左上内侧
                    tag_x = max(4, min(x0 + 8, rw - 38))
                    tag_y = max(4, min(y0 + 8, rh - 24))
            else:
                draw.rectangle([x0, y0, x1, y1], fill=(*fill_rgb, 56), outline=(*border_rgb, 255), width=stroke)
                tag_x = min(x0, max(0, rw - 38))
                tag_y = y0 - 20 if y0 >= 20 else y0

            if reg.score_bbox and reg.score_bbox != reg.bbox:
                # 实际打分的物体内部矩形：白色细框
                sb = reg.score_bbox
                draw.rectangle(
                    [int(round(sb["x"] * sx)), int(round(sb["y"] * sy)),
                     int(round((sb["x"] + sb["width"]) * sx)), int(round((sb["y"] + sb["height"]) * sy))],
                    outline=(255, 255, 255, 230), width=max(1, stroke // 2),
                )

            tag = reg.id
            tag_w = max(28, len(tag) * 9 + 12)
            tag_h = 20
            draw.rectangle([tag_x, tag_y, tag_x + tag_w, tag_y + tag_h], fill=(*border_rgb, 240))
            draw.text((tag_x + 6, tag_y + 4), tag, fill=(255, 255, 255, 255))

        merged = Image.alpha_composite(base, overlay).convert("RGB")
        merged.save(out_path, format="JPEG", quality=90)

    return out_path
