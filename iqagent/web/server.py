"""本地网页版服务端：承载对外展示与交互的主界面（Vue 3 模块化前端 + SSE 流式对话 + 过程回看 + 图像检视）。

只用 Python 标准库 HTTP 服务实现，默认监听本机（127.0.0.1）。主要接口：

    GET  /                       对话主页面（index.html）
    GET  /static/...             前端模块化静态资源（Vue 3、组件、样式）
    GET  /api/info               当前模式、大脑模型、能评什么
    GET  /api/capabilities       “特色模型”页卡片、挂载状态及当前评估路由
    POST /api/mount              挂载或取消挂载实验室模型：{"id": "...", "mounted": false}
    POST /api/chat               同步对话接口（兼容旧调用）
    POST /api/chat/stream        SSE 流式对话接口（实时推送工具状态与逐字回复）
    POST /api/session/delete     删除会话并清理持久化上下文：{"session_id": "..."}
    GET  /api/runs?limit=50      最近评估记录列表（F16 过程回看）
    GET  /api/run?id=...         单次评估的完整原始输出、版本与大脑合成核查（F16）
    POST /api/batch              异步启动或断点续跑批量评估作业
    GET  /api/batch?id=...       查询批量评估作业实时进度
    POST /api/export             导出四格式报告（pdf / docx / html / md）
    POST /api/upload             上传图片（原样保存）
    GET  /api/image?path=        安全预览图片（仅允许工作区、上传目录、示例图及已评估记录中的图片）
    GET  /api/image-stats?path=  提取原图 100% 分辨率像素客观统计与 RGB/亮度直方图
    GET  /api/download?path=     下载导出的报告或批量 CSV（仅限 data/reports/）
"""

import collections
import json
import mimetypes
import re
import threading
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, unquote, urlparse

from ..agent import Agent
from ..brains import make_brain
from ..config import REPO_ROOT
from ..hub import IMAGE_EXTENSIONS, Hub
from ..report import export_report
from ..vlm_skill import extract_image_stats

WEB_DIR = Path(__file__).resolve().parent
INDEX_HTML = WEB_DIR / "index.html"
STATIC_DIR = (WEB_DIR / "static").resolve()

mimetypes.add_type("text/markdown", ".md")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("text/css", ".css")

# 内存中最多保留多少个活跃会话对象（超出时自动 LRU 淘汰出内存，下次访问从磁盘无缝恢复）
MAX_ACTIVE_SESSIONS = 64


def _safe_session_id(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", raw or "default")
    return (cleaned or "default")[:80]


class WebApp:
    """保存网页版运行状态：能力中心、大脑、LRU 会话缓存（带磁盘持久化）及后台批量任务跟踪。"""

    def __init__(self, offline: bool, hub: Optional[Hub] = None):
        self.hub = hub or Hub.from_env()
        self.offline = offline
        if offline:
            # 离线演示模式不触发任何外部多模态 API 调用
            self.hub.settings.llm_api_key = ""
            self.hub.settings.vlm_api_key = ""
        self.brain = make_brain(self.hub.settings, self.hub.catalog, offline)
        self._sessions: "collections.OrderedDict[str, Agent]" = collections.OrderedDict()
        self._session_locks: Dict[str, threading.Lock] = {}
        self._store_lock = threading.Lock()

    # ---------- 会话持久化与 LRU 管理 ----------

    def _session_file(self, session_id: str) -> Path:
        return self.hub.settings.sessions_dir / f"{_safe_session_id(session_id)}.json"

    def _get_session(self, session_id: str) -> tuple:
        sid = _safe_session_id(session_id)
        with self._store_lock:
            if sid in self._sessions:
                self._sessions.move_to_end(sid)
                return self._sessions[sid], self._session_locks[sid]

            saved_messages = None
            sfile = self._session_file(sid)
            if sfile.is_file():
                try:
                    payload = json.loads(sfile.read_text(encoding="utf-8"))
                    saved_messages = payload.get("messages")
                except Exception:
                    saved_messages = None

            agent = Agent(self.hub, self.brain, messages=saved_messages)
            lock = self._session_locks.get(sid) or threading.Lock()
            self._sessions[sid] = agent
            self._session_locks[sid] = lock

            while len(self._sessions) > MAX_ACTIVE_SESSIONS:
                evicted_id, _ = self._sessions.popitem(last=False)
                evicted_lock = self._session_locks.get(evicted_id)
                if evicted_lock is not None and not evicted_lock.locked():
                    self._session_locks.pop(evicted_id, None)

            return agent, lock

    def _persist_session(self, session_id: str, agent: Agent) -> None:
        sid = _safe_session_id(session_id)
        sdir = self.hub.settings.sessions_dir
        sdir.mkdir(parents=True, exist_ok=True)
        path = self._session_file(sid)
        # 不落盘首条动态生成的 system 消息，恢复时会自动按最新能力目录重建
        stored_msgs = [m for m in agent.messages if m.get("role") != "system"]
        payload = {
            "session_id": sid,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "messages": stored_msgs,
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def delete_session(self, session_id: str) -> None:
        sid = _safe_session_id(session_id)
        with self._store_lock:
            self._sessions.pop(sid, None)
            self._session_locks.pop(sid, None)
        sfile = self._session_file(sid)
        if sfile.exists():
            try:
                sfile.unlink()
            except Exception:
                pass

    # ---------- 对话（同步 & SSE 流式） ----------

    def chat(self, session_id: str, message: str) -> Dict[str, Any]:
        return self.chat_stream(session_id, message, on_sse=None, stream_tokens=False)

    def chat_stream(
        self,
        session_id: str,
        message: str,
        on_sse: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        *,
        stream_tokens: bool = True,
    ) -> Dict[str, Any]:
        agent, lock = self._get_session(session_id)
        events: List[Dict[str, Any]] = []

        def handle_event(kind: str, data: Dict[str, Any]) -> None:
            if kind in ("tool_call", "tool_result"):
                ev = {"kind": kind, **data}
                events.append(ev)
                if on_sse is not None:
                    on_sse(kind, ev)
            elif kind == "text_delta" and on_sse is not None:
                on_sse("text_delta", {"kind": "text_delta", **data})

        with lock:
            agent.on_event = handle_event
            try:
                reply = agent.ask_stream(message, stream_tokens=stream_tokens)
                self._persist_session(session_id, agent)
            finally:
                agent.on_event = lambda k, d: None

            suggestions = self._build_suggestions(agent, message, reply, events)

        final_payload = {"reply": reply, "events": events, "suggestions": suggestions}
        if on_sse is not None:
            on_sse("done", {"kind": "done", **final_payload})
        return final_payload

    def _build_suggestions(
        self,
        agent: Agent,
        message: str,
        reply: str,
        events: List[Dict[str, Any]],
    ) -> List[Dict[str, str]]:
        """根据本轮工具调用与能力目录动态生成 2–3 个下一步可选项（严格遵循 F24，只基于已有能力）。"""
        if "哪种格式" in reply:
            return [
                {"label": "导出 PDF", "action": "send", "value": "PDF"},
                {"label": "导出 HTML", "action": "send", "value": "HTML"},
                {"label": "导出 Word", "action": "send", "value": "Word"},
                {"label": "导出 Markdown", "action": "send", "value": "Markdown"},
            ]
        if "回复“确认”开始" in reply or ("确认" in reply and "耗时" in reply):
            return [
                {"label": "确认开始批量评估", "action": "send", "value": "确认"},
                {"label": "重新选择图片", "action": "upload", "value": ""},
            ]

        latest: Optional[Dict[str, Any]] = None
        for ev in reversed(events):
            out = ev.get("output") if ev.get("kind") == "tool_result" and ev.get("ok") else None
            if isinstance(out, dict) and "assessment_id" in out and "results" in out:
                latest = out
                break
        if latest is None:
            for msg in reversed(agent.messages):
                if msg.get("role") == "tool":
                    try:
                        data = json.loads(msg.get("content") or "{}")
                    except Exception:
                        continue
                    if "assessment_id" in data and "results" in data:
                        latest = data
                        break

        if latest is None:
            items: List[Dict[str, str]] = [{"label": "选择本地图片", "action": "upload", "value": ""}]
            examples = self.hub.settings.workspace / "examples" / "images"
            if not examples.is_dir():
                examples = REPO_ROOT / "examples" / "images"
            for fname, tag in [("dark.jpg", "暗光样张"), ("warm.jpg", "暖色样张")]:
                if (examples / fname).is_file():
                    items.append({
                        "label": f"试用示例：{tag}",
                        "action": "send",
                        "value": f"评估一下 {examples / fname}",
                    })
            return items[:3]

        results = latest.get("results") or []
        items = []
        if any(r.get("status") == "not_mounted" for r in results):
            items.append({"label": "前往启用特色模型", "action": "models", "value": ""})

        if latest.get("task") == "pair":
            items.append({"label": "解读两图主要差异", "action": "send", "value": "详细解读一下这两张图的主要优劣差异"})
            items.append({"label": "换一组图评估", "action": "upload", "value": ""})
            return items[:3]

        evaluated_objects = {r.get("capability", "").split(".")[0] for r in results}
        missing = [c for c in self.hub.catalog.general_set() if c.object not in evaluated_objects]
        if missing:
            label = (f"补评：{'、'.join(c.name for c in missing)}"
                     if len(missing) <= 2 else "补齐完整画质评估")
            items.append({"label": label, "action": "send", "value": "全面评估这张图的画质"})

        is_followup = any(
            ev.get("kind") == "tool_result" and ev.get("name") == "get_assessment"
            for ev in events
        )
        candidates = [
            r for r in results
            if r.get("status") == "ok" and not r.get("capability", "").startswith("overall.") and r.get("score") is not None
            and (not is_followup or r.get("name", "") not in message)
        ]
        candidates.sort(key=lambda r: r["score"])

        for cand in candidates:
            if len(items) >= 2:
                break
            direction = cand.get("direction") or ""
            leaning = direction and "正常" not in direction and "无明显" not in direction
            hint = f"（{direction}）" if leaning else ""
            if cand["score"] < 60:
                items.append({
                    "label": f"为什么{cand['name']}{hint}分低？",
                    "action": "send",
                    "value": f"详细说说为什么这张图的{cand['name']}得分偏低？",
                })
            else:
                items.append({
                    "label": f"解读「{cand['name']}」表现",
                    "action": "send",
                    "value": f"详细解读一下这张图的{cand['name']}表现",
                })

        if len(items) < 2 and "电商" not in message and "主图" not in message:
            items.append({
                "label": "按电商主图标准评估",
                "action": "send",
                "value": "以电商展示主图的标准看，这张图表现如何？",
            })

        items.append({"label": "换一张图评估", "action": "upload", "value": ""})
        return items[:3]

    # ---------- 异步批量任务 ----------

    def start_batch_async(
        self,
        paths: Optional[List[str]],
        capabilities: Optional[List[str]] = None,
        batch_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        bid = batch_id or f"batch-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
        safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", bid)
        # 先预检路径是否存在，避免后台才报路径错误
        if paths:
            imgs = self.hub.collect_images(paths)
            if not imgs:
                raise ValueError("没有找到可评估的图片")
        else:
            existing = self.hub.get_batch_status(safe_id)
            imgs = self.hub.collect_images(existing["paths"])

        # 初始化 running 状态文件以便前端立即轮询
        self.hub.settings.batches_dir.mkdir(parents=True, exist_ok=True)
        init_file = self.hub.settings.batches_dir / f"{safe_id}.json"
        if not init_file.exists():
            init_file.write_text(
                json.dumps({
                    "batch_id": safe_id,
                    "status": "running",
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                    "paths": paths or [],
                    "capabilities": capabilities,
                    "image_count": len(imgs),
                    "completed": 0,
                    "errors": [],
                    "completed_map": {},
                    "csv": None,
                    "summary": [],
                }, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        def runner():
            try:
                self.hub.assess_batch(paths, capabilities, batch_id=safe_id)
            except Exception as err:
                try:
                    state = json.loads(init_file.read_text(encoding="utf-8")) if init_file.exists() else {}
                    state["status"] = "failed"
                    state["fatal_error"] = str(err)
                    init_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass

        threading.Thread(target=runner, daemon=True).start()
        return self.hub.get_batch_status(safe_id)

    # ---------- 文件上传与图片路径安全白名单 ----------

    def save_upload(self, filename: str, data: bytes) -> Path:
        uploads = self.hub.settings.uploads_dir
        uploads.mkdir(parents=True, exist_ok=True)
        safe_name = Path(filename).name or "image"
        path = uploads / f"{uuid.uuid4().hex[:8]}-{safe_name}"
        path.write_bytes(data)  # 原样保存，不压缩
        return path

    def is_allowed_image(self, resolved_path: Path) -> bool:
        """限制网页接口只能读取：上传目录、当前工作区、仓库示例目录，以及已被显式评估记录在案的图片。"""
        if resolved_path.suffix.lower() not in IMAGE_EXTENSIONS or not resolved_path.is_file():
            return False
        allowed_roots = [
            self.hub.settings.uploads_dir.resolve(),
            self.hub.settings.workspace.resolve(),
            (REPO_ROOT / "examples").resolve(),
        ]
        for root in allowed_roots:
            if resolved_path == root or root in resolved_path.parents:
                return True
        return str(resolved_path) in self.hub.known_assessed_images()


def make_handler(app: WebApp):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # 不在终端里刷每个请求
            pass

        # ---------- GET ----------

        def do_GET(self):
            url = urlparse(self.path)
            query = parse_qs(url.query)
            try:
                if url.path == "/":
                    self._send_file(INDEX_HTML, "text/html; charset=utf-8")
                elif url.path.startswith("/static/"):
                    rel = unquote(url.path[len("/static/"):])
                    target = (STATIC_DIR / rel).resolve()
                    if STATIC_DIR not in target.parents or not target.is_file():
                        return self._send_json({"error": "静态资源不存在"}, 404)
                    ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                    if ctype.startswith(("text/", "application/javascript", "application/json")):
                        ctype += "; charset=utf-8"
                    self._send_file(target, ctype)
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
                elif url.path == "/api/runs":
                    limit = int(query.get("limit", ["50"])[0] or 50)
                    self._send_json({"runs": app.hub.list_runs(limit=min(200, max(1, limit)))})
                elif url.path == "/api/run":
                    aid = query.get("id", [""])[0]
                    if not aid:
                        return self._send_json({"error": "缺少评估编号 id"}, 400)
                    self._send_json(app.hub.inspect_run(aid))
                elif url.path == "/api/batch":
                    bid = query.get("id", [""])[0]
                    if not bid:
                        return self._send_json({"error": "缺少批次编号 id"}, 400)
                    self._send_json(app.hub.get_batch_status(bid))
                elif url.path == "/api/image":
                    raw_path = query.get("path", [""])[0]
                    if not raw_path:
                        return self._send_json({"error": "缺少图片路径"}, 400)
                    path = app.hub.resolve_path(raw_path)
                    if not app.is_allowed_image(path):
                        return self._send_json({"error": "不允许访问该路径或文件不存在"}, 403)
                    self._send_file(path, mimetypes.guess_type(path.name)[0] or "application/octet-stream")
                elif url.path == "/api/image-stats":
                    raw_path = query.get("path", [""])[0]
                    if not raw_path:
                        return self._send_json({"error": "缺少图片路径"}, 400)
                    path = app.hub.resolve_path(raw_path)
                    if not app.is_allowed_image(path):
                        return self._send_json({"error": "不允许访问该路径或文件不存在"}, 403)
                    self._send_json(extract_image_stats(path, include_histogram=True))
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
            except KeyError as error:
                self._send_json({"error": str(error)}, 404)
            except Exception as error:
                self._send_json({"error": f"{type(error).__name__}: {error}"}, 500)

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
                elif url.path == "/api/chat/stream":
                    data = json.loads(body or b"{}")
                    self._handle_chat_sse(data.get("session_id") or "default", data.get("message", ""))
                elif url.path == "/api/session/delete":
                    data = json.loads(body or b"{}")
                    app.delete_session(data.get("session_id") or "")
                    self._send_json({"ok": True})
                elif url.path == "/api/mount":
                    data = json.loads(body or b"{}")
                    app.hub.set_mounted(data["id"], bool(data.get("mounted")))
                    self._send_json(app.hub.capability_page())
                elif url.path == "/api/batch":
                    data = json.loads(body or b"{}")
                    status = app.start_batch_async(
                        data.get("paths"),
                        data.get("capabilities"),
                        batch_id=data.get("batch_id"),
                    )
                    self._send_json(status)
                elif url.path == "/api/export":
                    data = json.loads(body or b"{}")
                    aid = data["assessment_id"]
                    report_text = data.get("report_text", "")
                    assessment = app.hub.record_synthesis(aid, report_text=report_text, source="web_export")
                    path = export_report(assessment, report_text, app.hub.settings.reports_dir, data.get("format"))
                    self._send_json({"path": str(path)})
                elif url.path == "/api/upload":
                    filename = unquote(self.headers.get("X-Filename", "image"))
                    path = app.save_upload(filename, body)
                    self._send_json({"path": str(path)})
                else:
                    self._send_json({"error": "not found"}, 404)
            except Exception as error:
                self._send_json({"error": f"{type(error).__name__}: {error}"}, 500)

        # ---------- SSE 流式响应 ----------

        def _handle_chat_sse(self, session_id: str, message: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            def emit(event_name: str, payload: Dict[str, Any]) -> None:
                packet = f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                self.wfile.write(packet.encode("utf-8"))
                self.wfile.flush()

            try:
                app.chat_stream(session_id, message, on_sse=emit, stream_tokens=True)
            except BrokenPipeError:
                return
            except Exception as error:
                try:
                    emit("error", {"kind": "error", "error": f"{type(error).__name__}: {error}"})
                except BrokenPipeError:
                    return
            finally:
                self.close_connection = True

        # ---------- 响应工具 ----------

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
                self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def run_server(host: str, port: int, offline: bool) -> int:
    try:
        app = WebApp(offline)
    except ValueError as error:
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
