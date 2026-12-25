"""内置外壳的对话循环：大脑决定调用哪些工具，这里负责执行工具、把结果交回大脑，支持流式输出并自动记录 F16 整合过程。

dsh 等外部框架自带对话循环，用不到本文件；本文件给内置网页和命令行使用。
"""

import json
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

from .brains import Brain, OfflineBrain
from .scenarios import route_turn, scenario_error
from .hub import Hub
from .instructions import build_instructions
from .intent import TaskSpec, parse_intent
from .tools import TOOLS, call_tool

# 一轮对话里最多调用几次大脑，防止大脑反复调用工具停不下来
MAX_STEPS = 8

# 事件回调：界面用它实时显示“正在调用哪个工具”和逐字流式增量（text_delta）
EventHandler = Callable[[str, Dict[str, Any]], None]


class Agent:
    def __init__(
        self,
        hub: Hub,
        brain: Brain,
        on_event: Optional[EventHandler] = None,
        messages: Optional[List[Dict[str, Any]]] = None,
    ):
        self.hub = hub
        self.brain = brain
        self.on_event = on_event or (lambda kind, data: None)
        system_msg = {"role": "system", "content": build_instructions(hub.catalog)}
        if messages:
            # 从持久化会话恢复时刷新最新的 system prompt（确保新增能力自动生效）
            restored = [m for m in messages if m.get("role") != "system"]
            self.messages: List[Dict[str, Any]] = [system_msg] + restored
        else:
            self.messages = [system_msg]
        self.tool_schemas = [tool.openai_schema() for tool in TOOLS]
        self.last_task_spec: Optional[TaskSpec] = None

    def understand_intent(
        self,
        user_text: str,
        *,
        image_paths: Optional[Sequence[str]] = None,
        region: Optional[Dict[str, Any]] = None,
    ) -> TaskSpec:
        """运行三步需求理解流水线，返回结构化 TaskSpec 并记录到 last_task_spec。"""
        spec = parse_intent(
            user_text,
            self.hub.catalog,
            brain=self.brain,
            image_paths=image_paths,
            region=region,
            messages=self.messages,
        )
        self.last_task_spec = spec
        return spec

    def ask(self, user_text: str, *, scenario_id: Optional[str] = None) -> str:
        """同步处理用户的一句话，返回大脑的最终回复。"""
        return self.ask_stream(user_text, stream_tokens=False, scenario_id=scenario_id)

    def ask_stream(self, user_text: str, *, stream_tokens: bool = True, scenario_id: Optional[str] = None) -> str:
        """处理用户的一句话（支持通过 on_event('text_delta', {'delta': ...}) 流式推送 token），
        并在生成评估报告后自动把大脑合成结果写回 data/runs/<assessment_id>.json（F16）。
        """
        started = time.monotonic()
        self.messages.append({"role": "user", "content": user_text})
        error = scenario_error(scenario_id)
        if error:
            self.messages.append({"role": "assistant", "content": error})
            if stream_tokens:
                self._emit("text_delta", {"delta": error})
            return error
        brain = self.brain
        if scenario_id and type(brain) is OfflineBrain:
            brain = OfflineBrain(brain.catalog, scenario_id=scenario_id)
        touched_assessment_ids: List[str] = []

        def handle_delta(chunk: str) -> None:
            self._emit("text_delta", {"delta": chunk})

        for _ in range(MAX_STEPS):
            messages, tools = route_turn(scenario_id, self.messages, self.tool_schemas)
            if stream_tokens:
                reply = brain.complete_stream(messages, tools, on_text_delta=handle_delta)
            else:
                reply = brain.complete(messages, tools)
            self.messages.append(reply)
            tool_calls = reply.get("tool_calls") or []
            if not tool_calls:
                final_text = reply.get("content") or ""
                elapsed_ms = int((time.monotonic() - started) * 1000)
                self._record_f16_syntheses(touched_assessment_ids, user_text, final_text, elapsed_ms)
                return final_text
            for call in tool_calls:
                aid = self._run_tool_call(call)
                if aid and aid not in touched_assessment_ids:
                    touched_assessment_ids.append(aid)

        return "这一轮调用工具的次数过多，已停止。请换个说法再试一次。"

    def _run_tool_call(self, call: Dict[str, Any]) -> Optional[str]:
        name = call["function"]["name"]
        try:
            args = json.loads(call["function"].get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}
        self._emit("tool_call", {"name": name, "arguments": args})

        assessment_id: Optional[str] = None
        try:
            output = call_tool(self.hub, name, args)
            if isinstance(output, dict) and isinstance(output.get("assessment_id"), str):
                assessment_id = output["assessment_id"]
            content = json.dumps(output, ensure_ascii=False)
            ok_event = {"name": name, "ok": True, "output": output}
        except Exception as error:
            content = json.dumps({"error": f"{type(error).__name__}: {error}"}, ensure_ascii=False)
            ok_event = {"name": name, "ok": False, "error": str(error)}
        self._emit("tool_result", ok_event)

        self.messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
        return assessment_id

    def _emit(self, kind: str, data: Dict[str, Any]) -> None:
        """把事件推给界面。推送失败（例如用户中途刷新了页面）只放弃推送，这一轮照常跑完，
        否则会话历史会停在“要求调用工具、却没有工具结果”的状态，之后每句话都会被大模型接口拒绝。"""
        try:
            self.on_event(kind, data)
        except Exception:
            pass

    def _record_f16_syntheses(
        self,
        assessment_ids: List[str],
        user_prompt: str,
        report_text: str,
        elapsed_ms: int,
    ) -> None:
        if not assessment_ids or not report_text.strip():
            return
        brain_model = getattr(self.brain, "model_name", None) or getattr(self.brain, "model", "unknown")
        for aid in assessment_ids:
            try:
                self.hub.record_synthesis(
                    aid,
                    report_text=report_text,
                    user_prompt=user_prompt,
                    brain_model=str(brain_model),
                    source="agent",
                    elapsed_ms=elapsed_ms,
                )
            except Exception:
                continue
