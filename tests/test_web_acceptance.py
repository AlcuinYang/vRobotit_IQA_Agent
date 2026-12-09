"""通过本机 HTTP 验证 Web 协议、持久化及文件访问边界。"""

import json
import time
from pathlib import Path
from threading import Event

import httpx
import pytest
from PIL import Image

from iqagent.hub import Hub
from iqagent.web import server


@pytest.fixture
def web(hub, serve_http):
    app = server.WebApp(offline=True, hub=hub)
    with httpx.Client(base_url=serve_http(server.make_handler(app)), timeout=5) as client:
        yield app, client


def test_web_sse_order_and_content(web, images):
    _, client = web
    with client.stream("POST", "/api/chat/stream", json={
        "session_id": "stream", "message": f"评估曝光 {images['dark']}",
    }) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].split(";")[0] == "text/event-stream"
        frames = []
        event, data = None, None
        for line in response.iter_lines():
            if line.startswith("event: "):
                event = line.removeprefix("event: ")
            elif line.startswith("data: "):
                data = json.loads(line.removeprefix("data: "))
            elif not line and event:
                frames.append((event, data))
                event, data = None, None

    assert [event for event, _ in frames[:2]] == ["tool_call", "tool_result"]
    assert frames[0][1]["name"] == "assess_image"
    assert frames[1][1]["ok"] is True
    assert frames[1][1]["output"]["results"][0]["direction"] == "偏暗"
    assert frames[-1][0] == "done" and len(frames) > 3
    assert all(event == "text_delta" for event, _ in frames[2:-1])
    assert "".join(data["delta"] for _, data in frames[2:-1]) == frames[-1][1]["reply"]


def test_async_batch_http(web, images, monkeypatch):
    app, client = web
    started, release = Event(), Event()
    assess_batch = app.hub.assess_batch

    def pause_batch(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return assess_batch(*args, **kwargs)

    monkeypatch.setattr(app.hub, "assess_batch", pause_batch)
    try:
        response = client.post("/api/batch", json={
            "paths": [str(images["dark"]), str(images["warm"])], "capabilities": ["曝光"],
        })
        assert response.status_code == 200 and started.wait(2)
        initial = response.json()
        assert initial["status"] == "running"
        params = {"id": initial["batch_id"]}
        assert client.get("/api/batch", params=params).json()["status"] == "running"
    finally:
        release.set()

    deadline = time.monotonic() + 5
    while True:
        response = client.get("/api/batch", params=params)
        response.raise_for_status()
        state = response.json()
        if state["status"] == "completed":
            break
        assert state["status"] == "running", state
        assert time.monotonic() < deadline, state
        time.sleep(0.02)
    assert state["completed"] == state["image_count"] == 2 and not state["errors"]
    assert len(state["completed_map"]) == 2 and Path(state["csv"]).is_file()


def test_session_restart_lru_and_delete(settings, images, serve_http, monkeypatch):
    monkeypatch.setattr(server, "MAX_ACTIVE_SESSIONS", 2)
    first = server.WebApp(offline=True, hub=Hub(settings))
    initial = first.chat("photo", f"评估曝光 {images['dark']}")
    assessment_id = initial["events"][1]["output"]["assessment_id"]
    session_file = settings.sessions_dir / "photo.json"
    previous = json.loads(session_file.read_text(encoding="utf-8"))["messages"]
    assert [msg["role"] for msg in previous] == ["user", "assistant", "tool", "assistant"]

    restarted = server.WebApp(offline=True, hub=Hub(settings))
    assert not restarted._sessions
    with httpx.Client(base_url=serve_http(server.make_handler(restarted)), timeout=5) as client:
        def chat(session_id, message):
            response = client.post("/api/chat", json={"session_id": session_id, "message": message})
            response.raise_for_status()
            return response.json()

        followup = chat("photo", "为什么曝光偏暗")
        assert followup["events"][0]["name"] == "get_assessment"
        assert followup["events"][0]["arguments"]["assessment_id"] == assessment_id
        assert "偏暗" in followup["reply"]
        messages = json.loads(session_file.read_text(encoding="utf-8"))["messages"]
        assert messages[:len(previous)] == previous

        chat("older", "你好")
        chat("photo", "详细解读一下")
        chat("newer", "你好")
        assert list(restarted._sessions) == ["photo", "newer"]
        assert "older" not in restarted._session_locks
        assert (settings.sessions_dir / "older.json").is_file()
        chat("older", "继续")
        assert list(restarted._sessions) == ["newer", "older"] and session_file.is_file()
        recovered = chat("photo", "详细解读一下")
        assert recovered["events"][0]["arguments"]["assessment_id"] == assessment_id

        deleted = client.post("/api/session/delete", json={"session_id": "photo"})
        assert deleted.status_code == 200 and deleted.json() == {"ok": True}
        assert "photo" not in restarted._sessions and "photo" not in restarted._session_locks
        assert not session_file.exists()
        assert not chat("photo", "为什么")["events"]


def test_pixel_stats_and_histogram(web, images):
    _, client = web
    path = images["folder"] / "black-and-white.png"
    image = Image.new("RGB", (40, 32), "black")
    image.paste("white", (20, 0, 40, 32))
    image.save(path)

    response = client.get("/api/image-stats", params={"path": str(path)})
    response.raise_for_status()
    stats = response.json()
    assert (stats["width"], stats["height"], stats["format"]) == (40, 32, "PNG")
    assert stats["mean_luma"] == stats["rms_contrast"] == 0.5
    assert stats["p05_luma"] == stats["median_luma"] == 0
    assert stats["p95_luma"] == stats["dynamic_range_p95_p05"] == 1
    assert stats["shadow_clip_pct"] == stats["highlight_clip_pct"] == 50
    assert set(stats["histogram"]) == {"luma", "r", "g", "b"}
    for bins in stats["histogram"].values():
        assert bins == [1] + [0] * 62 + [1]

    warm = client.get("/api/image-stats", params={"path": str(images["warm"])}).json()
    for channel, value in {"r": 220, "g": 160, "b": 80}.items():
        bins = warm["histogram"][channel]
        assert len(bins) == 64 and sum(bins) == bins[value // 4] == 1


def test_image_allowlist(settings, images, serve_http, tmp_path, monkeypatch):
    settings.workspace = images["folder"]
    examples = tmp_path / "repo" / "examples" / "images"
    examples.mkdir(parents=True)
    monkeypatch.setattr(server, "RESOURCE_ROOT", examples.parent.parent)
    unrelated = tmp_path / "unrelated.png"
    example = examples / "example.png"
    image_bytes = images["warm"].read_bytes()
    unrelated.write_bytes(image_bytes)
    example.write_bytes(image_bytes)

    app = server.WebApp(offline=True, hub=Hub(settings))
    upload = app.save_upload("upload.png", image_bytes)
    with httpx.Client(base_url=serve_http(server.make_handler(app)), timeout=5) as client:
        for endpoint in ["/api/image", "/api/image-stats"]:
            for path in [unrelated, example]:
                assert client.get(endpoint, params={"path": str(path)}).status_code == 403
            for path in [images["warm"], upload]:
                response = client.get(endpoint, params={"path": str(path)})
                assert response.status_code == 200
                if endpoint == "/api/image":
                    assert response.headers["content-type"] == "image/png"
                    assert response.content == image_bytes
        app.hub.assess(str(unrelated), ["曝光"])
        for endpoint in ["/api/image", "/api/image-stats"]:
            assert client.get(endpoint, params={"path": str(unrelated)}).status_code == 200


def test_frontend_static_content_types(web):
    _, client = web
    expected = {
        "/": "text/html",
        "/static/vendor/vue.esm-browser.prod.js": "application/javascript",
        "/static/js/main.js": "application/javascript",
        "/static/styles/tokens.css": "text/css",
    }
    for path, content_type in expected.items():
        response = client.get(path)
        assert response.status_code == 200 and response.content
        assert response.headers["content-type"].split(";")[0] == content_type


def test_static_directory_boundary(hub, serve_http, tmp_path, monkeypatch):
    from http.client import HTTPConnection
    from urllib.parse import urlsplit

    # 仅使用临时无敏感样本。目录边界之外的文件存在，从而排除文件缺失导致的 404。
    static_root = tmp_path / "web" / "static"
    static_root.mkdir(parents=True)
    (tmp_path / "fixture.js").write_text("fixture", encoding="utf-8")
    monkeypatch.setattr(server, "STATIC_DIR", static_root.resolve())
    app = server.WebApp(offline=True, hub=hub)
    endpoint = urlsplit(serve_http(server.make_handler(app)))
    connection = HTTPConnection(endpoint.hostname, endpoint.port, timeout=5)
    try:
        connection.request("GET", "/static/../../fixture.js")
        response = connection.getresponse()
        assert response.status == 404
        assert json.loads(response.read())["error"] == "静态资源不存在"
    finally:
        connection.close()
