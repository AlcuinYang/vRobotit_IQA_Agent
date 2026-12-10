"""主动式区域级画质分析引擎：统一支持路线 A（物理信号连通域检测）与路线 B（语义目标定位）。

设计原则：
- 将「区域提议（Proposal）」与「区域评估（Scoring）」彻底解耦；
- 路线 A（signal）：纯 Pillow + 标准库在亮度通道做网格连通域聚合，零额外重依赖，毫秒级定位过曝/欠曝区；
  若配置了在线 VLM Key，可对画好编号框的预览图做一次轻量语义命名（如“左上角天空云层”）。
- 路线 B（semantic）：复用现有多模态 API（vlm_skill）做目标框 Grounding，定位用户点名的语义区域（如“天空”“人脸”）。
- 统一生成带半透明热力着色与编号框的叠加预览图（overlay），便于前端卡片与报告直观展示。
"""

import collections
import io
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw

from .config import Settings
from .vlm_skill import _extract_json, encode_preview_jpeg


@dataclass
class ProposedRegion:
    id: str                         # R1, R2, ...
    label: str                      # 语义或方位标签，如“左上角天空高光区”
    issue: str                      # "overexposed" | "underexposed" | "semantic"
    bbox: Dict[str, int]            # 原图 100% 像素坐标 {x, y, width, height}
    area_pct: float                 # 占全图面积百分比
    source: str                     # "signal" | "semantic"
    stats: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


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
        # 降采样到固定网格做快速连通域检测，再精确映射回 100% 原图坐标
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
            # 映射回原图 100% 像素坐标，并适当外扩 4% 上下文边距以便 IQA 模型观察边界过渡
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
            # 计算该 bbox 内网格像素的平均亮度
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

    # 均衡挑选：优先各取最明显的过曝与欠曝区，直到达到 max_regions
    half = max(1, max_regions // 2)
    chosen: List[ProposedRegion] = over_list[:half] + under_list[:half]
    rem = max_regions - len(chosen)
    if rem > 0:
        leftovers = sorted(over_list[half:] + under_list[half:], key=lambda r: r.area_pct, reverse=True)
        chosen.extend(leftovers[:rem])

    for idx, reg in enumerate(chosen, 1):
        reg.id = f"R{idx}"
    return chosen


def propose_semantic_regions(
    image_path: Path,
    targets: List[str],
    settings: Settings,
    *,
    min_side: int = 32,
    timeout: float = 60.0,
) -> List[ProposedRegion]:
    """路线 B：利用多模态 VLM Grounding 定位用户点名的语义区域（如“天空”“人脸”“前景主体”）。"""
    key = settings.vlm_api_key or settings.llm_api_key
    url = settings.vlm_base_url or settings.llm_base_url
    model = settings.vlm_model or settings.llm_model
    if not key:
        raise ValueError("语义区域定位需要配置在线多模态 API Key（IQAGENT_LLM_API_KEY 或 IQAGENT_VLM_API_KEY）")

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
        # 兼容模型返回 0~1000 或 0~1 坐标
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
            source="semantic",
        ))
    return proposed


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
        # 语义命名失败不影响核心打分，保留纯方位标签即可
        return


def render_region_overlay(
    image_path: Path,
    regions: List[ProposedRegion],
    output_dir: Path,
    assessment_id: str,
    *,
    max_side: int = 1280,
) -> Path:
    """在预览图上绘制半透明热力填充、彩色边框与 R1/R2 编号徽章，保存至 output_dir。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / f"overlay-{assessment_id}.jpg"

    palette = {
        "overexposed": ((239, 68, 68, 56), (220, 38, 38, 255)),      # 红：过曝
        "underexposed": ((59, 130, 246, 62), (37, 99, 235, 255)),    # 蓝：欠曝
        "semantic": ((99, 102, 241, 52), (79, 70, 229, 255)),        # 紫：语义目标
    }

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

        for reg in regions:
            fill_rgba, border_rgba = palette.get(reg.issue, palette["semantic"])
            bx = reg.bbox
            x0 = int(round(bx["x"] * sx))
            y0 = int(round(bx["y"] * sy))
            x1 = int(round((bx["x"] + bx["width"]) * sx))
            y1 = int(round((bx["y"] + bx["height"]) * sy))

            draw.rectangle([x0, y0, x1, y1], fill=fill_rgba, outline=border_rgba, width=stroke)

            # 左上角编号徽章（R1, R2...）
            tag = reg.id
            tag_w = max(26, len(tag) * 9 + 12)
            tag_h = 20
            tx0 = min(x0, max(0, rw - tag_w))
            ty0 = y0 - tag_h if y0 >= tag_h else y0
            draw.rectangle([tx0, ty0, tx0 + tag_w, ty0 + tag_h], fill=border_rgba)
            draw.text((tx0 + 6, ty0 + 4), tag, fill=(255, 255, 255, 255))

        merged = Image.alpha_composite(base, overlay).convert("RGB")
        merged.save(out_path, format="JPEG", quality=88)

    return out_path
