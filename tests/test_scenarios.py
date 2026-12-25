"""Scenario routing tests, including the actual HTTP handlers without opening ports."""
import io
import json

import pytest

from iqagent.agent import Agent
from iqagent.web.server import WebApp, make_handler


def request(app, path, **data):
    body = json.dumps(data).encode() if data else b""
    verb = "POST" if data else "GET"
    header = (f"{verb} {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"
              f"Content-Length: {len(body)}\r\n\r\n")
    response = io.BytesIO()

    class Connection:
        def makefile(self, *args):
            return io.BytesIO(header.encode() + body)

        def sendall(self, block):
            response.write(block)

    make_handler(app)(Connection(), ("127.0.0.1", 1), None)
    status, raw = response.getvalue().split(b"\r\n\r\n", 1)
    assert b"200 OK" in status, raw
    if path.endswith("/stream"):
        events = [json.loads(l[6:]) for l in raw.splitlines() if l.startswith(b"data: ")]
        assert events[-1]["kind"] == "done"
        return events[-1]
    return json.loads(raw)


def uploads(images):
    return "".join(f"\n[已上传图片: {images[k]}]" for k in ("dark", "warm"))


def test_chat_presets_and_cancel(hub, images):
    app = WebApp(offline=True, hub=hub)
    info = request(app, "/api/info")
    assert [s["id"] for s in info["scenarios"]] == ["competitive", "screening", "video", "realtime"]
    pair = uploads(images)
    stream = "/api/chat/stream"
    first = request(app, stream, scenario_id="screening", message="逐张筛查技术质量缺陷" + pair)
    assert "确认" in first["reply"] and not first["events"]
    result = request(app, stream, scenario_id="screening", message="确认")
    call, output = result["events"]
    assert call["name"] == "assess_batch"
    assert call["arguments"]["capabilities"] == ["exposure.single", "clarity.single"]
    assert output["ok"] and output["output"]["assessed"] == 2
    for preset in ({"scenario_id": "competitive"}, {}):
        result = request(app, "/api/chat", message="看看" + pair, **preset)
        assert result["events"][0]["name"] == "compare_images"
        assert result["events"][1]["ok"]


def test_explicit_scope(hub, images):
    app = WebApp(offline=True, hub=hub)
    r = app.chat("s", "只比较曝光" + uploads(images), scenario_id="screening")
    call = r["events"][0]
    assert call["name"] == "compare_images"
    assert call["arguments"]["capabilities"] == ["exposure.single"]
    r = app.chat("t", "只评曝光" + uploads(images), scenario_id="screening")
    assert "确认" in r["reply"]
    r = app.chat("t", "确认", scenario_id="screening")
    assert r["events"][0]["arguments"]["capabilities"] == ["exposure.single"]


@pytest.mark.parametrize("key", ["realtime", "video", "invalid"])
def test_no_fake_monitoring(hub, images, key):
    app = WebApp(offline=True, hub=hub)
    r = request(app, "/api/chat/stream", scenario_id=key, message="开始" + uploads(images))
    assert ("未知" if key == "invalid" else "尚未接入") in r["reply"]
    assert r["events"] == r["suggestions"] == []


def test_policy_is_per_turn(hub):
    calls = []

    class Brain:
        def complete(self, messages, tools):
            calls.append((messages[0]["content"], [t["function"]["name"] for t in tools]))
            return {"role": "assistant", "content": "ok"}

    agent = Agent(hub, Brain())
    for key in [None, "competitive", "screening", None]:
        agent.ask("看看", scenario_id=key)
    assert calls[0] == calls[-1]
    assert calls[1][1][0] == "compare_images" and "竞品分析" in calls[1][0]
    assert calls[2][1][0] == "assess_batch" and "质量缺陷筛查" in calls[2][0]
    assert all(set(t) == set(calls[0][1]) for _, t in calls)
    assert "本轮场景预设" not in str(agent.messages)


def test_screening_confirmation_after_previous_result(hub, images):
    app = WebApp(offline=True, hub=hub)
    app.chat("existing", f"评估 {images['dark']}")
    first = app.chat("existing", "只查清晰度" + uploads(images), scenario_id="screening")
    assert "确认" in first["reply"]
    result = app.chat("existing", "确认", scenario_id="screening")
    call = result["events"][0]
    assert call["name"] == "assess_batch"
    assert call["arguments"]["capabilities"] == ["clarity.single"]


def test_competitive_can_narrow_to_single(hub, images):
    app = WebApp(offline=True, hub=hub)
    result = app.chat("one", "只看第一张的曝光" + uploads(images), scenario_id="competitive")
    call = result["events"][0]
    assert call["name"] == "assess_image"
    assert call["arguments"]["image_path"] == str(images["dark"])
    assert call["arguments"]["capabilities"] == ["exposure.single"]


def test_review_data_and_followup_limits(hub, images):
    app = WebApp(offline=True, hub=hub)
    paths = uploads(images) + f"\n[已上传图片: {images['tiny']}]"
    app.chat("group", "比较样张" + paths, scenario_id="competitive")
    r = app.chat("group", "确认", scenario_id="competitive")
    assert len(r["review"]["rows"]) == 3
    assert {s["key"] for s in r["review"]["rows"][0]["scores"]} == {"color", "contrast", "exposure", "clarity"}
    r = app.chat("s", "只找出人脸模糊的照片，背景虚化的保留。", scenario_id="screening")
    assert "未接入" in r["reply"] and not r["events"]


@pytest.mark.parametrize("question", ["哪些值得保留", "哪张更好看", "这张能不能救"])
def test_technical_inspection_scope(hub, images, question):
    app = WebApp(offline=True, hub=hub)
    result = app.chat("scope", question + uploads(images), scenario_id="screening")
    assert "仅检查技术风险" in result["reply"]
    assert not result["events"]
