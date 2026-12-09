"""内置外壳的对话循环：大脑决定调用哪些工具，这里负责执行工具、把结果交回大脑，直到大脑给出回复。

dsh 等外部框架自带这套循环，用不到本文件；本文件只给内置的命令行和网页使用。
"""

import json
from typing import Any, Callable, Dict, List, Optional

from .brains import Brain
from .hub import Hub
from .instructions import build_instructions
from .tools import TOOLS, call_tool

# 一轮对话里最多调用几次大脑，防止大脑反复调用工具停不下来
MAX_STEPS = 8

# 事件回调：界面用它实时显示“正在调用哪个工具”
EventHandler = Callable[[str, Dict[str, Any]], None]


class Agent:
    def __init__(self, hub: Hub, brain: Brain, on_event: Optional[EventHandler] = None):
        self.hub = hub
        self.brain = brain
        self.on_event = on_event or (lambda kind, data: None)
        self.messages: List[Dict[str, Any]] = [
            {"role": "system", "content": build_instructions(hub.catalog)},
        ]
        self.tool_schemas = [tool.openai_schema() for tool in TOOLS]

    def ask(self, user_text: str) -> str:
        """处理用户的一句话，返回大脑的最终回复。会话历史保存在 self.messages 里。"""
        self.messages.append({"role": "user", "content": user_text})

        for _ in range(MAX_STEPS):
            reply = self.brain.complete(self.messages, self.tool_schemas)
            self.messages.append(reply)
            tool_calls = reply.get("tool_calls") or []
            if not tool_calls:
                return reply.get("content") or ""
            for call in tool_calls:
                self._run_tool_call(call)

        return "这一轮调用工具的次数过多，已停止。请换个说法再试一次。"

    def _run_tool_call(self, call: Dict[str, Any]) -> None:
        name = call["function"]["name"]
        try:
            args = json.loads(call["function"].get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        self.on_event("tool_call", {"name": name, "arguments": args})

        try:
            output = call_tool(self.hub, name, args)
            content = json.dumps(output, ensure_ascii=False)
            self.on_event("tool_result", {"name": name, "ok": True, "output": output})
        except Exception as error:
            content = json.dumps({"error": f"{type(error).__name__}: {error}"}, ensure_ascii=False)
            self.on_event("tool_result", {"name": name, "ok": False, "error": str(error)})

        self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
