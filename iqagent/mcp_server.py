"""MCP 服务：把 tools.py 里的工具提供给 dsh、Claude Code、Codex 等外壳。

MCP（Model Context Protocol）在 stdio 上传输：外壳启动本进程，每行发一条 JSON-RPC 消息，
本进程每行回一条。这里只实现工具相关的最小子集：

    initialize        握手，返回服务信息和给大脑的工作说明（instructions）
    tools/list        列出工具
    tools/call        调用工具
    ping              心跳

官方 Python SDK 需要 Python 3.10 以上，为了在 3.9 上也能用，这里手写了协议部分。
注意：stdout 只能输出协议消息，日志一律写到 stderr。
"""

import json
import sys
import traceback
from typing import Any, Dict, Optional

from . import __version__
from .hub import Hub
from .instructions import build_instructions
from .tools import TOOLS, call_tool

# 本服务支持的协议版本，新的在前。客户端请求的版本在列表里就用它，否则用第一个。
SUPPORTED_PROTOCOL_VERSIONS = ["2025-06-18", "2025-03-26", "2024-11-05"]


def log(message: str) -> None:
    print(f"[iqagent-mcp] {message}", file=sys.stderr, flush=True)


class McpServer:
    def __init__(self, hub: Hub):
        self.hub = hub

    def handle(self, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """处理一条消息，返回要回复的消息；通知类消息（没有 id）不需要回复，返回 None。"""
        method = message.get("method")
        msg_id = message.get("id")
        params = message.get("params") or {}

        if msg_id is None:          # 通知，例如 notifications/initialized
            return None

        try:
            if method == "initialize":
                result = self._initialize(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [tool.mcp_schema() for tool in TOOLS]}
            elif method == "tools/call":
                result = self._call_tool(params)
            else:
                return _error(msg_id, -32601, f"不支持的方法：{method}")
        except Exception as error:
            log(traceback.format_exc())
            return _error(msg_id, -32603, str(error))
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def _initialize(self, params: Dict[str, Any]) -> Dict[str, Any]:
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "iqagent", "version": __version__},
            "instructions": build_instructions(self.hub.catalog),
        }

    def _call_tool(self, params: Dict[str, Any]) -> Dict[str, Any]:
        name = params.get("name", "")
        try:
            output = call_tool(self.hub, name, params.get("arguments") or {})
        except Exception as error:
            # 工具执行出错按 MCP 约定放在结果里（isError），让大脑看到原因，而不是协议错误
            return {"content": [{"type": "text", "text": f"{type(error).__name__}: {error}"}], "isError": True}
        text = json.dumps(output, ensure_ascii=False, indent=2)
        return {"content": [{"type": "text", "text": text}], "structuredContent": output, "isError": False}


def _error(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def serve_stdio(hub: Hub) -> None:
    server = McpServer(hub)
    log(f"已启动，{len(hub.catalog.capabilities)} 项能力，{len(hub.implementations)} 个实现")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            _write(_error(None, -32700, "无法解析的 JSON"))
            continue
        reply = server.handle(message)
        if reply is not None:
            _write(reply)


def _write(message: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()
