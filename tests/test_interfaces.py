"""对外接口：HTTP 方式的实现、MCP 服务、离线大脑的对话流程、自查命令。"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from iqagent.agent import Agent
from iqagent.brains import OfflineBrain
from iqagent.hub import Hub
from iqagent.mcp_server import McpServer


def test_http_implementation(settings, images):
    received = {}

    class FakeModel(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            received["size"] = int(self.headers["Content-Length"])
            self.rfile.read(received["size"])
            body = json.dumps({"data": {"quality": 80}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), FakeModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    folder = settings.implementations_dir / "http_color"
    folder.mkdir()
    (folder / "manifest.yaml").write_text(
        f"id: http-color\ncapability: color.single\nkind: lab_model\nversion: 1.0.0\n"
        f"call: {{type: http, url: 'http://127.0.0.1:{server.server_port}/predict'}}\n"
        f"output: {{score: data.quality, score_range: [0, 100]}}\n",
        encoding="utf-8",
    )
    result = Hub(settings).assess(str(images["warm"]), ["色彩"])
    server.shutdown()

    assert result.results[0].score == 80
    assert received["size"] > images["warm"].stat().st_size   # 原文件整个传过去了


def test_mcp_server(hub, images):
    server = McpServer(hub)
    init = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2025-06-18"}})
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert "白平衡" in init["result"]["instructions"]          # 说明文字里带着能力目录
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    tools = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert "assess_image" in [t["name"] for t in tools]

    call = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
        "name": "assess_image", "arguments": {"image_path": str(images["dark"]), "capabilities": ["曝光"]}}})
    assert call["result"]["isError"] is False
    assert call["result"]["structuredContent"]["results"][0]["direction"] == "偏暗"

    bad = server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
        "name": "assess_image", "arguments": {"image_path": "不存在.jpg"}}})
    assert bad["result"]["isError"] is True


def test_offline_conversation(hub, images):
    agent = Agent(hub, OfflineBrain(hub.catalog))

    assert "上传" in agent.ask("我要进行图像的画质评估")                  # U3：没有图，先要图
    reply = agent.ask(f"评估一下 {images['dark']}")                      # U2：有图直接评
    assert "整体质量" in reply and "偏暗" in reply
    assert "不支持" in agent.ask("噪点多吗")                             # U6：超出能力
    assert "哪种格式" in agent.ask("导出报告")                           # 格式由用户选
    assert "导出" in agent.ask("PDF")
    assert list(hub.settings.reports_dir.glob("report-*.pdf"))


def test_export_formats(hub, images):
    from docx import Document
    from iqagent.report import export_report

    assessment = hub.assess(str(images["warm"]))
    text = "这张图整体偏暖，曝光正常。"
    paths = {fmt: export_report(assessment, text, hub.settings.reports_dir, fmt) for fmt in ["pdf", "docx", "html", "md"]}
    assert paths["pdf"].read_bytes().startswith(b"%PDF")
    assert "偏暖" in "".join(p.text for p in Document(str(paths["docx"])).paragraphs)
    assert "白平衡" in paths["html"].read_text(encoding="utf-8")
    assert "白平衡" in paths["md"].read_text(encoding="utf-8")


def test_check_command(monkeypatch, settings):
    from iqagent import cli

    monkeypatch.setenv("IQAGENT_IMPLEMENTATIONS_DIR", str(settings.implementations_dir))
    monkeypatch.setenv("IQAGENT_DATA_DIR", str(settings.data_dir))
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["check", "mock-exposure"])
    assert exit_info.value.code == 0


def test_llm_brain_with_fake_endpoint(hub, images):
    """用一个假的 OpenAI 兼容接口，验证真实大脑的调用路径：先调工具，再给回复。"""
    from iqagent.brains import LLMBrain

    requests = []

    class FakeLLM(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            if body["messages"][-1]["role"] == "user":
                message = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_1", "type": "function",
                    "function": {"name": "assess_image",
                                 "arguments": json.dumps({"image_path": str(images["dark"])})}}]}
            else:
                message = {"role": "assistant", "content": "这张图偏暗。"}
            data = {"id": "x", "object": "chat.completion", "created": 0, "model": "fake",
                    "choices": [{"index": 0, "message": message, "finish_reason": "stop"}]}
            out = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    server = HTTPServer(("127.0.0.1", 0), FakeLLM)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    brain = LLMBrain("fake-key", f"http://127.0.0.1:{server.server_port}", "fake")
    reply = Agent(hub, brain).ask("评估一下这张图")
    server.shutdown()

    assert reply == "这张图偏暗。"
    assert requests[0]["messages"][0]["role"] == "system"           # 带着工作说明
    assert {t["function"]["name"] for t in requests[0]["tools"]} >= {"assess_image", "export_report"}
    assert requests[1]["messages"][-1]["role"] == "tool"            # 工具结果交回给大脑


@pytest.fixture
def fake_vlm(settings, monkeypatch, serve_http):
    """通过真实 HTTP 请求访问本地 OpenAI 兼容测试端点。"""
    from iqagent import vlm_skill

    received = []

    class FakeVLM(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append(body)
            payload = {
                "overall": {"score": 44, "explanation": "画面整体偏暗，暗部层次偏平。"},
                "exposure": {"score": 38, "direction": "dark"},
                "contrast": {"score": 46},
                "white_balance": {"score": 82, "direction": "neutral"},
                "color": {"score": 55},
            }
            data = {
                "id": "v1", "object": "chat.completion", "created": 0, "model": "fake-vlm",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 80, "total_tokens": 380},
            }
            out = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    settings.vlm_api_key = "fake-key"
    settings.vlm_base_url = serve_http(FakeVLM)
    settings.vlm_model = "fake-vlm"
    monkeypatch.setattr(vlm_skill, "load_settings", lambda: settings)
    monkeypatch.setattr(vlm_skill, "_VLM_CACHE", {})
    monkeypatch.setattr(vlm_skill, "_INFLIGHT_LOCKS", {})
    return received


def test_vlm_api_skill_single_call_and_priority(settings, images, monkeypatch, fake_vlm):
    """5 项同时到达 Singleflight，且同图只发起 1 次多模态 HTTP 请求。"""
    from iqagent import vlm_skill

    gate = threading.Barrier(5, timeout=5)
    get_lock = vlm_skill._get_inflight_lock

    def synchronize(cache_key):
        gate.wait()
        return get_lock(cache_key)

    monkeypatch.setattr(vlm_skill, "_get_inflight_lock", synchronize)
    result = Hub(settings).assess(str(images["dark"]))

    received = fake_vlm
    assert len(received) == 1                                       # 5 项属性合并为 1 次 VLM 调用
    user_parts = received[0]["messages"][1]["content"]
    assert any(p.get("type") == "image_url" for p in user_parts)    # 传了原图预览
    assert "shadow_clip_pct" in user_parts[0]["text"]               # 附带原图像素统计
    by_cap = {r.capability: r for r in result.results}
    assert len(by_cap) == 5
    assert all(r.status == "ok" and r.implementation.startswith("vlm-") and not r.mock for r in result.results)
    assert by_cap["exposure.single"].score == 38 and by_cap["exposure.single"].direction == "偏暗"
    assert by_cap["white_balance.single"].score == 82 and by_cap["white_balance.single"].direction == "无明显偏色"
    assert "偏暗" in by_cap["overall.single"].explanation


def test_online_model_mount_and_fallback(settings, images, fake_vlm, register_implementation):
    register_implementation(
        "lab-color", "color.single", 'def evaluate(path):\n    return {"score": 91}\n',
    )
    hub = Hub(settings)
    mock_id = "lab-exposure-demo"
    image_path = str(images["dark"])

    def card(model_id):
        return next(item for item in hub.capability_page()["cards"] if item["id"] == model_id)

    def assess(capability):
        result = hub.assess(image_path, [capability]).results[0]
        assert result.status == "ok", result.reason
        return result

    assert not any(c["mock"] for c in hub.capability_page()["cards"])
    hub.mounts_file.parent.mkdir(parents=True, exist_ok=True)
    hub.mounts_file.write_text(json.dumps({"forced": [mock_id, "lab-white-balance-demo"]}))
    for mid in (mock_id, "lab-white-balance-demo"):
        with pytest.raises(ValueError, match="在线模式"):
            hub.set_mounted(mid, True)
    assert assess("曝光").implementation == "vlm-exposure"
    assert assess("白平衡").implementation == "vlm-white-balance"
    hub.set_mounted(mock_id, False)
    assert mock_id not in json.loads(hub.mounts_file.read_text()).get("forced", [])

    assert card("lab-color")["mounted"] is True and card("lab-color")["mock"] is False
    result = assess("色彩")
    assert result.implementation == "lab-color" and result.score == 91
    hub.set_mounted("lab-color", False)
    assert card("lab-color")["mounted"] is False
    assert assess("色彩").implementation == "vlm-color"
    assert len(fake_vlm) == 1

def test_online_missing_or_failed_real_model_never_uses_mock(settings, images, monkeypatch):
    settings.vlm_api_key = "test"
    from iqagent.hub import Implementation

    def fail_locally(*args, **kwargs):
        raise RuntimeError("local test failure")

    monkeypatch.setattr(Implementation, "run", fail_locally)
    monkeypatch.setattr(Implementation, "run_task", fail_locally)
    hub = Hub(settings)
    result = hub.assess(str(images["warm"]), ["曝光"]).results[0]
    assert "local test failure" in result.reason
    assert result.status == "failed" and result.score is None and not result.mock
    hub.implementations = [i for i in hub.implementations if i.mock]
    assert hub.choose("exposure.single", respect_mounts=False) is None
    assert hub.choose("white_balance.single") is None
    hub.go_offline()
    assert hub.choose("exposure.single").mock
