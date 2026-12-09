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
