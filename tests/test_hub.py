"""能力中心：评估、分数换算、适用条件、失败隔离、一致性、记录。"""

import json

from iqagent.hub import Hub
from iqagent.implementations import normalize_score


def test_normalize_score():
    assert normalize_score(0.5, 0, 1) == 50
    assert normalize_score(3, 1, 5) == 50
    assert normalize_score(1, 1, 5, higher_is_better=False) == 100
    assert normalize_score(9, 1, 5) == 100      # 超出范围截断


def test_general_assessment_covers_default_set(hub, images):
    result = hub.assess(str(images["dark"]))
    names = [r.name for r in result.results]
    assert names == ["整体质量", "曝光", "对比度", "白平衡", "色彩"]
    assert all(r.status == "ok" and 0 <= r.score <= 100 for r in result.results)


def test_named_capability_and_unsupported(hub, images):
    result = hub.assess(str(images["dark"]), ["曝光", "噪声"])
    assert [r.capability for r in result.results] == ["exposure.single"]
    assert result.results[0].direction == "偏暗"
    assert result.not_supported == ["噪声"]


def test_not_applicable_for_tiny_image(hub, images):
    result = hub.assess(str(images["tiny"]), ["曝光"])
    assert result.results[0].status == "not_applicable"
    assert "32" in result.results[0].reason


def test_one_failure_does_not_affect_others(settings, images):
    broken = settings.implementations_dir / "broken_contrast"
    broken.mkdir()
    (broken / "manifest.yaml").write_text(
        "id: broken-contrast\ncapability: contrast.single\nkind: lab_model\nversion: 9.0.0\n"
        "call: {type: python, function: impl.py:evaluate}\noutput: {score: score, score_range: [0, 1]}\n",
        encoding="utf-8",
    )
    (broken / "impl.py").write_text("def evaluate(path):\n    raise RuntimeError('模型服务不可用')\n", encoding="utf-8")

    result = Hub(settings).assess(str(images["warm"]))
    by_name = {r.name: r for r in result.results}
    assert by_name["对比度"].status == "failed"          # 真实实现优先于 mock，所以用的是 broken 这个
    assert "模型服务不可用" in by_name["对比度"].reason
    assert by_name["曝光"].status == "ok"


def test_consistency_and_record(hub, images, settings):
    first = hub.assess(str(images["warm"]))
    second = hub.assess(str(images["warm"]))
    assert [r.score for r in first.results] == [r.score for r in second.results]

    record = json.loads((settings.runs_dir / f"{first.id}.json").read_text(encoding="utf-8"))
    exposure = next(r for r in record["results"] if r["capability"] == "exposure.single")
    assert exposure["implementation_version"] and exposure["procedure_version"] and exposure["raw_output"]

    public = json.dumps(first.public_view(), ensure_ascii=False)
    assert "raw_output" not in public                   # 不给大脑看原始分数（F4）


def test_batch(hub, images):
    summary = hub.assess_batch([str(images["folder"])], ["曝光"])
    assert summary["image_count"] == 3
    assert summary["summary"][0]["name"] == "曝光"


def test_mounting(hub, images):
    # 默认挂载：曝光由实验室模型（示例特色模型卡片）来评
    assert hub.choose("exposure.single").id == "lab-exposure-demo"
    assert {c["id"] for c in hub.capability_page()["cards"]} == {"lab-exposure-demo", "lab-white-balance-demo", "p2r-icanet", "highres-iqa"}

    # 取消挂载：改由基础实现来评，属性本身照常可用
    hub.set_mounted("lab-exposure-demo", False)
    result = hub.assess(str(images["dark"]), ["曝光"])
    assert result.results[0].status == "ok"
    assert result.results[0].implementation == "mock-exposure"

    hub.set_mounted("lab-exposure-demo", True)
    assert hub.unmounted_ids() == []


def test_clarity_http_routing(hub, images, monkeypatch):
    import httpx

    monkeypatch.setenv("P2R_ICANET_URL", "https://example.invalid/clarity")
    monkeypatch.setenv("P2R_ICANET_TOKEN", "test-token")

    def predict(url, *, files, headers, **kwargs):
        assert url == "https://example.invalid/clarity"
        assert headers["Authorization"] == "Bearer test-token"
        assert files["image"][1].read() == images["dark"].read_bytes()
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"clarity": {"overall": 56.8}, "explanation": ""})

    monkeypatch.setattr(httpx, "post", predict)
    result = hub.assess(str(images["dark"]), ["清晰度"]).results[0]
    assert result.implementation == "p2r-icanet"
    assert result.status == "ok" and result.score == 57


def test_highres_selection(hub, images, monkeypatch, tmp_path):
    import httpx
    from PIL import Image

    cap = "overall.single"
    assert hub.choose(cap).id == "mock-overall"
    hub.settings.vlm_api_key = "dummy"
    assert hub.choose(cap).id == "vlm-overall"
    monkeypatch.setenv("HIGHRES_IQA_URL", "http://example.invalid/predict")
    assert hub.choose(cap).id == "vlm-overall"
    monkeypatch.setenv("HIGHRES_IQA_TOKEN", "test")
    assert hub.choose(cap).id == "highres-iqa"
    assert hub._choose_for_images(cap, True, [(640, 480, "PNG")], is_region=True).id == "vlm-overall"
    hub.settings.vlm_api_key = ""
    big = tmp_path / "large.png"
    Image.new("RGB", (640, 480)).save(big)
    calls = []

    def predict(url, **kwargs):
        calls.append(url)
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"result": {"overall_quality": 7.1}, "explanation": "7.1"})

    monkeypatch.setattr(httpx, "post", predict)
    small = str(images["dark"])
    pair = hub.compare(str(big), small, [cap]).results[0]
    assert pair.status == "ok" and pair.implementation == "mock-overall" and not calls
    assert hub.assess(small, [cap]).results[0].implementation == "mock-overall"
    result = hub.assess(str(big), [cap]).results[0]
    assert result.score == 71 and result.implementation == "highres-iqa" and len(calls) == 1
