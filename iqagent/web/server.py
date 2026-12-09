"""本地网页版：一个类似 Claude / Codex 的对话页面。

只用 Python 标准库实现，默认只监听本机（127.0.0.1）。接口：

    GET  /                  对话页面（index.html）
    GET  /api/info          当前模式、能评什么
    GET  /api/capabilities  “特色模型”页的卡片（实验室模型、是否挂载），以及各项能力目前由谁来评
    POST /api/mount         挂载或取消挂载一个实验室模型：{"id": "lab-exposure-demo", "mounted": false}
    POST /api/export        导出报告：{"assessment_id": "...", "format": "pdf|docx|html|md", "report_text": "..."}
    POST /api/chat          发一句话，返回回复和本轮调用过的工具
    POST /api/upload        上传图片（请求体就是文件内容），返回保存后的路径
    GET  /api/image?path=   显示本地图片（只允许图片文件）
    GET  /api/download?path= 下载导出的报告（只允许 data/reports/ 下的文件）

图片很大或很多时，不必上传：直接在输入框里写图片或文件夹的本地路径即可。
"""

import json
import mimetypes
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict
from urllib.parse import parse_qs, unquote, urlparse

from ..agent import Agent
from ..brains import make_brain
from ..hub import IMAGE_EXTENSIONS, Hub
from ..report import export_report

INDEX_HTML = Path(__file__).with_name("index.html")
mimetypes.add_type("text/markdown", ".md")


class WebApp:
    """保存网页版的状态：能力中心、大脑，以及每个会话的对话历史（只在内存里，重启后清空）。"""

    def __init__(self, offline: bool):
        self.hub = Hub.from_env()
        self.offline = offline
        self.brain = make_brain(self.hub.settings, self.hub.catalog, offline)
        self.sessions: Dict[str, Agent] = {}
        self.locks: Dict[str, threading.Lock] = {}

    def chat(self, session_id: str, message: str) -> Dict[str, Any]:
        if session_id not in self.sessions:
            self.sessions[session_id] = Agent(self.hub, self.brain)
            self.locks[session_id] = threading.Lock()
        agent = self.sessions[session_id]

        events = []
        agent.on_event = lambda kind, data: events.append({"kind": kind, **data})
        with self.locks[session_id]:  # 同一个会话一次只处理一句话
            reply = agent.ask(message)
        return {"reply": reply, "events": events}

    def save_upload(self, filename: str, data: bytes) -> Path:
        uploads = self.hub.settings.uploads_dir
        uploads.mkdir(parents=True, exist_ok=True)
        safe_name = Path(filename).name or "image"
        path = uploads / f"{uuid.uuid4().hex[:8]}-{safe_name}"
        path.write_bytes(data)  # 原样保存，不压缩
        return path


def make_handler(app: WebApp):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # 不在终端里刷每个请求
            pass

        # ---------- GET ----------

        def do_GET(self):
            url = urlparse(self.path)
            query = parse_qs(url.query)
            if url.path == "/":
                self._send_file(INDEX_HTML, "text/html; charset=utf-8")
            elif url.path == "/api/info":
                settings = app.hub.settings
                self._send_json({
                    "mode": "offline" if app.offline else "llm",
                    "model": None if app.offline else settings.llm_model,
                    "workspace": str(settings.workspace),
                    **app.hub.overview(),
                })
            elif url.path == "/api/capabilities":
                self._send_json(app.hub.capability_page())
            elif url.path == "/api/image":
                path = app.hub.resolve_path(query.get("path", [""])[0])
                if path.suffix.lower() not in IMAGE_EXTENSIONS or not path.is_file():
                    return self._send_json({"error": "不是图片文件"}, 404)
                self._send_file(path, mimetypes.guess_type(path.name)[0] or "application/octet-stream")
            elif url.path == "/api/download":
                path = Path(query.get("path", [""])[0]).resolve()
                reports = app.hub.settings.reports_dir.resolve()
                if reports not in path.parents or not path.is_file():
                    return self._send_json({"error": "只能下载导出的报告"}, 404)
                content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                if content_type.startswith("text/"):
                    content_type += "; charset=utf-8"
                self._send_file(path, content_type, download_name=path.name)
            else:
                self._send_json({"error": "not found"}, 404)

        # ---------- POST ----------

        def do_POST(self):
            url = urlparse(self.path)
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            try:
                if url.path == "/api/chat":
                    data = json.loads(body or b"{}")
                    result = app.chat(data.get("session_id") or "default", data.get("message", ""))
                    self._send_json(result)
                elif url.path == "/api/mount":
                    data = json.loads(body or b"{}")
                    app.hub.set_mounted(data["id"], bool(data.get("mounted")))
                    self._send_json(app.hub.capability_page())
                elif url.path == "/api/export":
                    data = json.loads(body or b"{}")
                    assessment = app.hub.get(data["assessment_id"])
                    path = export_report(assessment, data.get("report_text", ""),
                                         app.hub.settings.reports_dir, data.get("format"))
                    self._send_json({"path": str(path)})
                elif url.path == "/api/upload":
                    filename = unquote(self.headers.get("X-Filename", "image"))
                    path = app.save_upload(filename, body)
                    self._send_json({"path": str(path)})
                else:
                    self._send_json({"error": "not found"}, 404)
            except Exception as error:
                self._send_json({"error": f"{type(error).__name__}: {error}"}, 500)

        # ---------- 工具 ----------

        def _send_json(self, data: Any, status: int = 200):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_file(self, path: Path, content_type: str, download_name: str = ""):
            body = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            if download_name and not content_type.startswith(("text/html", "application/pdf")):
                # Word、Markdown 等直接下载；HTML、PDF 在浏览器里打开
                self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def run_server(host: str, port: int, offline: bool) -> int:
    try:
        app = WebApp(offline)
    except ValueError as error:  # 例如没有 API key
        print(error)
        return 1
    server = ThreadingHTTPServer((host, port), make_handler(app))
    mode = "离线演示模式" if offline else f"大脑：{app.hub.settings.llm_model}"
    print(f"IQAgent 网页版已启动（{mode}）：http://{host}:{port}")
    print("按 Ctrl+C 停止。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
