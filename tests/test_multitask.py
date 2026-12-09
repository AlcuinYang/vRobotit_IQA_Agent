"""多任务路由、局部裁剪、双图差值与四格式报告。"""

import base64
import io
import re
import shutil
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from zipfile import ZipFile

import pytest
from docx import Document
from PIL import Image

from iqagent.hub import Hub
from iqagent.implementations import RegionBox
from iqagent.report import export_report
from iqagent.tools import call_tool


@pytest.mark.parametrize(("spec", "expected"), [
    ({"x": -20, "y": -40, "width": 100, "height": 140}, RegionBox(0, 0, 80, 100)),
    ({"x": .25, "y": .25, "width": 1, "height": 1}, RegionBox(80, 60, 240, 180)),
    ({"x": 1, "y": 1, "width": 1, "height": 1, "normalized": False}, RegionBox(1, 1, 1, 1)),
])
def test_region_coordinate_bounds(spec, expected):
    assert RegionBox.from_spec(spec, 320, 240) == expected


def test_region_wholly_outside_image():
    with pytest.raises(ValueError, match="没有重叠"):
        RegionBox.from_spec({"x": 320, "y": 40, "width": 50, "height": 50}, 320, 240)


@pytest.mark.parametrize("region", [
    {"x": 240, "y": 120, "width": 160, "height": 180},
    {"x": .75, "y": .5, "width": .5, "height": .75},
])
def test_region_crop_pixels_and_cleanup(settings, images, register_implementation, region):
    source = images["folder"] / "gradient.jpg"
    gradient = Image.linear_gradient("L").resize((320, 240)).convert("RGB")
    gradient.paste((215, 30, 80), (235, 115, 260, 155))
    gradient.save(source)
    register_implementation(
        "crop-check", "exposure.single",
        """from PIL import Image

def evaluate(path):
    with Image.open(path) as image:
        return {"score": 71, "path": path, "format": image.format,
                "size": list(image.size), "pixels": image.tobytes().hex()}
""",
        applicability={"min_side": 32, "formats": ["png"]},
    )
    hub = Hub(settings)
    args = {"image_path": str(source), "capabilities": ["曝光"], "region": region}
    view = call_tool(hub, "assess_image", args)
    assessment = hub.get(view["assessment_id"])
    expected = {"x": 240, "y": 120, "width": 80, "height": 120}
    assert view["task"] == "region" and view["region"] == assessment.region == expected
    assert view["results"][0]["composed"] is True
    assert view["results"][0]["composition"] == "crop+single"
    result = assessment.results[0]
    assert result.status == "ok", result.reason
    assert (result.composed, result.composition, result.score) == (True, "crop+single", 71)
    raw = result.raw_output
    assert raw["format"] == "PNG" and raw["size"] == [80, 120]
    assert not Path(raw["path"]).exists()
    with Image.open(source) as original:
        assert bytes.fromhex(raw["pixels"]) == original.crop((240, 120, 320, 240)).tobytes()


@pytest.mark.parametrize(("applicability", "reason"), [
    ({"min_side": 65}, "短边 64 像素，小于该项评估要求的 65 像素"),
    ({"supports_region": False}, "不支持局部裁剪输入"),
])
def test_region_inapplicable(settings, images, register_implementation, applicability, reason):
    register_implementation("reject-roi", "exposure.single", applicability=applicability)
    assessment = Hub(settings).assess_region(
        str(images["dark"]), {"x": 10, "y": 10, "width": 80, "height": 64}, ["曝光"],
    )
    result = assessment.results[0]
    assert result.status == "not_applicable" and reason in result.reason


def test_pair_composition_threshold(settings, images, register_implementation):
    register_implementation(
        "red-as-score", "exposure.single",
        """from PIL import Image

def evaluate(path):
    with Image.open(path) as image:
        return {"score": image.getpixel((0, 0))[0]}
""",
        output={"score": "score", "score_range": [0, 100], "notable_diff": 7},
    )
    hub = Hub(settings)
    a = images["dark"]
    for value, winner in [(23, "a"), (30, "tie"), (36, "tie"), (37, "b")]:
        b = images["folder"] / f"red-{value}.png"
        Image.new("RGB", (320, 240), (value, 0, 0)).save(b)
        view = call_tool(hub, "compare_images", {
            "image_a": str(a), "image_b": str(b), "capabilities": ["曝光"],
        })
        assert view["task"] == "pair" and view["image_b"] == str(b)
        result = view["results"][0]
        assert result["status"] == "ok" and result["composed"] is True
        assert (result["score_a"], result["score_b"], result["delta"], result["winner"]) == (
            30, value, value - 30, winner,
        )
        raw = hub.get(view["assessment_id"]).results[0].raw_output
        assert raw["notable_diff_threshold"] == 7


@pytest.mark.parametrize("transport", ["python", "http"])
def test_pair_prefer_native(settings, images, register_implementation, serve_http, tmp_path, transport):
    catalog = tmp_path / "capabilities"
    shutil.copytree(settings.capabilities_dir, catalog)
    (catalog / "exposure.pair.yaml").write_text(
        "id: exposure.pair\nobject: exposure\ntask: pair\nname: 曝光对比\nversion: 1.0.0\n", encoding="utf-8",
    )
    settings.capabilities_dir = catalog
    register_implementation("must-not-compose", "exposure.single")
    output = {"score_a": "a", "score_b": "b", "winner": "winner", "score_range": [0, 100]}
    received = {}

    if transport == "python":
        register_implementation("native-pair", "exposure.pair", """from pathlib import Path

def evaluate(image_a, image_b):
    return {"a": 95, "b": 20, "winner": "a", "paths": [Path(image_a).name, Path(image_b).name]}
""", output=output)
    else:
        class PairModel(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                header = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode()
                parts = BytesParser(policy=policy.default).parsebytes(header + data)
                for part in parts.iter_parts():
                    field = part.get_param("name", header="content-disposition")
                    received[field] = (part.get_filename(), part.get_payload(decode=True))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"a": 95, "b": 20, "winner": "a"}')

        register_implementation("native-pair", "exposure.pair",
                                call={"type": "http", "url": serve_http(PairModel)}, output=output)

    result = Hub(settings).compare(str(images["dark"]), str(images["warm"]), ["曝光"]).results[0]
    assert result.status == "ok", result.reason
    assert result.implementation == "native-pair" and not result.composed
    assert (result.score_a, result.score_b, result.delta, result.winner) == (95, 20, -75, "a")
    if transport == "python":
        assert result.raw_output["paths"] == ["dark.png", "warm.png"]
    else:
        assert received == {
            "image": ("dark.png", images["dark"].read_bytes()),
            "image_b": ("warm.png", images["warm"].read_bytes()),
        }


@pytest.mark.parametrize("task", ["region", "pair"])
@pytest.mark.parametrize("fmt", ["pdf", "docx", "html", "md"])
def test_multitask_report(hub, images, task, fmt, monkeypatch):
    if task == "region":
        assessment = hub.assess_region(
            str(images["dark"]), {"x": 80, "y": 60, "width": 100, "height": 80}, ["曝光"],
        )
    else:
        assessment = hub.compare(str(images["dark"]), str(images["warm"]), ["曝光"])

    pdf_images = []
    pdf_tables = []
    if fmt == "pdf":
        from reportlab import platypus

        load_image, load_table = platypus.Image, platypus.Table

        def capture_image(source, *args, **kwargs):
            pdf_images.append(source.getvalue())
            return load_image(source, *args, **kwargs)

        def capture_table(rows, **kwargs):
            pdf_tables.append(rows)
            return load_table(rows, **kwargs)

        monkeypatch.setattr(platypus, "Image", capture_image)
        monkeypatch.setattr(platypus, "Table", capture_table)

    path = export_report(assessment, "验收报告正文", hub.settings.reports_dir, fmt)
    if fmt == "docx":
        document = Document(path)
        assert any(p.text == "验收报告正文" for p in document.paragraphs)
        if task == "pair":
            assert [cell.text for cell in document.tables[0].rows[0].cells] == ["项目", "图 A", "图 B", "对比结论"]
        with ZipFile(path) as archive:
            preview, = [archive.read(name) for name in archive.namelist() if name.startswith("word/media/")]
    elif fmt == "pdf":
        payload = path.read_bytes()
        assert payload.startswith(b"%PDF") and b"/Subtype /Image" in payload
        if task == "pair":
            assert [cell.getPlainText() for cell in pdf_tables[0][0]] == ["项目", "图 A", "图 B", "对比结论"]
        preview, = pdf_images
    else:
        content = path.read_text(encoding="utf-8")
        assert "验收报告正文" in content
        if task == "pair":
            if fmt == "html":
                assert "图 A</th>" in content and "图 B</th>" in content and "对比结论</th>" in content
                assert [len(re.findall(r"<t[dh](?:\s|>)", row)) for row in re.findall(r"<tr>(.*?)</tr>", content)] == [4, 4]
            else:
                assert "| 项目 | 图 A | 图 B | 对比结论 |" in content
        if fmt == "html":
            encoded, = re.findall(r"data:image/jpeg;base64,([A-Za-z0-9+/=]+)", content)
            preview = base64.b64decode(encoded)
        else:
            linked, = re.findall(r"!\[[^\]]+\]\(([^)]+\.jpg)\)", content)
            preview = (path.parent / linked).read_bytes()

    with Image.open(io.BytesIO(preview)) as thumbnail:
        if task == "region":
            assert thumbnail.size == (320, 240)
            red, green, blue = thumbnail.getpixel((81, 100))
            assert blue > 125 and blue > max(red, green) + 50
            assert max(thumbnail.getpixel((70, 100))) < 60
        else:
            assert thumbnail.size == (656, 240)
            assert thumbnail.getpixel((100, 100)) == pytest.approx((30, 30, 40), abs=5)
            assert thumbnail.getpixel((500, 100)) == pytest.approx((220, 160, 80), abs=5)
