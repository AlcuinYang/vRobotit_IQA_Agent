"""区域级分析 analyze_regions：物理检测、分割服务定位、打分范围、没找到的目标、英文检测词。

分割服务用假的 httpx.post 代替，不需要网络。
"""

import base64
import io
import json

import pytest
from PIL import Image, ImageDraw

from iqagent import regions as regions_mod
from iqagent.regions import largest_inner_box
from iqagent.tools import call_tool

W, H = 640, 480


def _png_bytes(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _mask(draw_fn):
    """生成一张与测试图同尺寸的 Mask：draw_fn 在上面画白色前景。"""
    m = Image.new("L", (W, H), 0)
    draw_fn(ImageDraw.Draw(m))
    return m


def _bbox_of(mask):
    x0, y0, x1, y1 = mask.getbbox()
    return {"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}


@pytest.fixture
def scene(tmp_path):
    """灰底图：左上角一块纯白（过曝）、右下角一块纯黑（欠曝）。"""
    img = Image.new("RGB", (W, H), (128, 128, 128))
    d = ImageDraw.Draw(img)
    d.rectangle([20, 20, 180, 140], fill=(255, 255, 255))
    d.rectangle([460, 340, 620, 460], fill=(0, 0, 0))
    path = tmp_path / "scene.png"
    img.save(path)
    return path


@pytest.fixture
def fake_segment(monkeypatch, settings):
    """假分割服务：masks 是 {目标名: Mask}，没有的目标不返回。calls 记录每次收到的 targets。"""
    settings.segment_url = "http://seg.test"
    masks = {}
    calls = []

    class Resp:
        def __init__(self, payload):
            self._payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self._payload

    def fake_post(url, files=None, data=None, headers=None, timeout=None):
        targets = json.loads(data["targets"])
        calls.append(targets)
        out = []
        for t in targets:
            m = masks.get(t["label"])
            if m is None:
                continue
            fg = m.histogram()[255]
            out.append({
                "label": t["label"],
                "bbox": _bbox_of(m),
                "area_pct": fg / (W * H) * 100,
                "score": 0.9,
                "mask_png_base64": base64.b64encode(_png_bytes(m)).decode(),
            })
        return Resp({"regions": out})

    monkeypatch.setattr(regions_mod.httpx, "post", fake_post)
    return masks, calls


def test_signal_regions_find_over_and_under(hub, scene):
    out = hub.analyze_regions(str(scene))
    issues = {r["issue"] for r in out["regions"]}
    assert issues == {"overexposed", "underexposed"}
    for reg in out["regions"]:
        assert reg["score_scope"] == "bbox"
        assert "scope_note" not in reg
        assert reg["results"] and reg["results"][0]["status"] == "ok"
    assert out["overlay_image"]


def test_object_scored_on_interior_box(hub, scene, fake_segment):
    masks, _ = fake_segment
    lake = _mask(lambda d: d.ellipse([200, 160, 520, 400], fill=255))
    masks["湖泊"] = lake

    out = hub.analyze_regions(str(scene), ["exposure.single"], targets=["湖泊"], target_queries=["lake"])
    reg = out["regions"][0]
    assert reg["score_scope"] == "object_interior"
    assert "物体内部" in reg["scope_note"]

    # 打分矩形里全是物体像素，而且比外接矩形小
    sb = reg["score_bbox"]
    inside = lake.crop((sb["x"], sb["y"], sb["x"] + sb["width"], sb["y"] + sb["height"]))
    assert inside.getextrema() == (255, 255)
    assert sb["width"] * sb["height"] < reg["bbox"]["width"] * reg["bbox"]["height"]

    # 实际评估的就是这个矩形
    assert hub.get(reg["assessment_id"]).region == sb


def test_thin_object_falls_back_to_bbox(hub, scene, fake_segment):
    masks, _ = fake_segment
    masks["河"] = _mask(lambda d: d.line([0, 0, W, H], fill=255, width=12))

    reg = hub.analyze_regions(str(scene), targets=["河"], target_queries=["river"])["regions"][0]
    assert reg["score_scope"] == "bbox"
    assert reg["score_bbox"] == reg["bbox"]
    assert "外接矩形" in reg["scope_note"] and "%" in reg["scope_note"]


def test_target_not_found_does_not_fall_back_to_exposure_check(hub, scene, fake_segment):
    out = hub.analyze_regions(str(scene), targets=["湖泊"], target_queries=["lake"])
    # 图里有过曝块，但用户问的是湖泊：不能答成“没有过曝/欠曝区域”，也不能拿过曝区顶替
    assert out["regions"] == []
    assert out["summary"] == "图中没有找到：湖泊。"
    assert out["missing_targets"] == ["湖泊"]


def test_partially_found_and_synonyms(hub, scene, fake_segment):
    masks, _ = fake_segment
    river = _mask(lambda d: d.rectangle([100, 300, 600, 420], fill=255))
    masks["河"] = river
    masks["河水"] = river.copy()          # 近义词，同一块区域

    out = hub.analyze_regions(str(scene), targets=["河", "河水", "人脸"],
                              target_queries=["river", "river water", "face"])
    assert len(out["regions"]) == 1         # 近义词去重
    assert out["missing_targets"] == ["人脸"]  # “河水”被并入，不算没找到
    assert "图中没有找到：人脸" in out["note"]


def test_detection_words_from_brain_then_glossary(hub, scene, fake_segment):
    _, calls = fake_segment
    out = call_tool(hub, "analyze_regions", {
        "image_path": str(scene),
        "targets": ["湖泊", "天空", "蒲公英"],
        "target_queries": ["pond"],         # 只给了第一个
    })
    queries = {t["label"]: t["query"] for t in calls[0]}
    assert queries == {"湖泊": "pond", "天空": "sky", "蒲公英": "蒲公英"}
    # 既没给英文词、对照表里也没有的，要提示定位可能不准
    assert "「蒲公英」没有对应的英文检测词" in out["note"]


def test_largest_inner_box_stays_inside_rectangle():
    m = Image.new("L", (400, 300), 0)
    ImageDraw.Draw(m).rectangle([100, 50, 299, 199], fill=255)   # 200×150
    info = largest_inner_box(_png_bytes(m), (400, 300))
    box = info["box"]
    assert 100 <= box["x"] and box["x"] + box["width"] <= 300
    assert 50 <= box["y"] and box["y"] + box["height"] <= 200
    assert box["width"] * box["height"] >= 0.9 * 200 * 150
    assert info["mask_area_px"] == pytest.approx(200 * 150)


def test_largest_inner_box_scales_mask_to_image_size():
    # 分割服务返回的 Mask 比原图小时，矩形按原图坐标给出
    m = Image.new("L", (200, 150), 0)
    ImageDraw.Draw(m).rectangle([50, 25, 149, 99], fill=255)
    box = largest_inner_box(_png_bytes(m), (400, 300))["box"]
    assert 100 <= box["x"] and box["x"] + box["width"] <= 300
    assert box["width"] >= 180
