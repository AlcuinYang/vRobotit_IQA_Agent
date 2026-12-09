"""对外提供的工具。这是外壳和能力中心之间唯一的接口。

同一组工具有两种用法：
- mcp_server.py 把它们按 MCP 协议提供给 dsh、Claude Code、Codex 等外壳；
- agent.py（内置命令行和网页）直接调用它们。

所以不管用哪个外壳，大脑能做的事情完全一样。新增工具只需要在 TOOLS 列表里加一项。
"""

from dataclasses import dataclass
from typing import Any, Callable, Dict, List

from .hub import Hub
from .report import export_report


@dataclass
class Tool:
    name: str
    description: str
    input_schema: Dict[str, Any]
    handler: Callable[[Hub, Dict[str, Any]], Any]

    def openai_schema(self) -> Dict[str, Any]:
        """OpenAI 兼容接口（DeepSeek 等）使用的函数定义格式。"""
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.input_schema},
        }

    def mcp_schema(self) -> Dict[str, Any]:
        """MCP 协议使用的工具定义格式。"""
        return {"name": self.name, "description": self.description, "inputSchema": self.input_schema}


_CAPABILITIES_PARAM = {
    "type": "array",
    "items": {"type": "string"},
    "description": "要评估的项目，填能力 id 或中文名（如 exposure.single 或 曝光）。"
                   "用户笼统地要求评估画质时不填，评估全部默认项。",
}


def _list_capabilities(hub: Hub, args: Dict[str, Any]) -> Any:
    return hub.overview()


def _assess_image(hub: Hub, args: Dict[str, Any]) -> Any:
    return hub.assess(args["image_path"], args.get("capabilities")).public_view()


def _assess_batch(hub: Hub, args: Dict[str, Any]) -> Any:
    return hub.assess_batch(args["paths"], args.get("capabilities"))


def _get_assessment(hub: Hub, args: Dict[str, Any]) -> Any:
    return hub.get(args["assessment_id"]).public_view()


def _export_report(hub: Hub, args: Dict[str, Any]) -> Any:
    assessment = hub.get(args["assessment_id"])
    path = export_report(assessment, args["report_text"], hub.settings.reports_dir, args.get("format") or "pdf")
    return {"path": str(path)}


TOOLS: List[Tool] = [
    Tool(
        name="list_capabilities",
        description="列出目前能评估的项目（能力目录）和口语词表。判断能不能评、追问给什么选项时使用。",
        input_schema={"type": "object", "properties": {}},
        handler=_list_capabilities,
    ),
    Tool(
        name="assess_image",
        description="评估一张图片的质量。返回各项 0–100 的分数、偏向、文字解释，以及评估编号 assessment_id。"
                    "图片按原始文件读取，不会缩放或压缩。",
        input_schema={
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "description": "图片路径，可以是绝对路径、相对路径或 ~ 开头的路径"},
                "capabilities": _CAPABILITIES_PARAM,
            },
            "required": ["image_path"],
        },
        handler=_assess_image,
    ),
    Tool(
        name="assess_batch",
        description="批量评估多张图片或一个文件夹里的全部图片，结果写成 CSV 表格，返回汇总（各项平均分、分数最低的图）。"
                    "耗时较长，调用前必须先和用户确认范围。",
        input_schema={
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}, "description": "图片或文件夹路径列表"},
                "capabilities": _CAPABILITIES_PARAM,
            },
            "required": ["paths"],
        },
        handler=_assess_batch,
    ),
    Tool(
        name="get_assessment",
        description="按评估编号取回之前的评估结果。用户对同一张图追问时使用，不要重新评估。",
        input_schema={
            "type": "object",
            "properties": {"assessment_id": {"type": "string"}},
            "required": ["assessment_id"],
        },
        handler=_get_assessment,
    ),
    Tool(
        name="export_report",
        description="把一次评估导出为报告文件（分数表 + 你写的报告正文），返回文件路径。"
                    "格式由用户选：pdf、docx（Word）、html、md（Markdown）；用户没说格式时先问一次。",
        input_schema={
            "type": "object",
            "properties": {
                "assessment_id": {"type": "string"},
                "report_text": {"type": "string", "description": "你写给用户的报告正文"},
                "format": {"type": "string", "enum": ["pdf", "docx", "html", "md"], "description": "默认 pdf"},
            },
            "required": ["assessment_id", "report_text"],
        },
        handler=_export_report,
    ),
]

TOOLS_BY_NAME = {tool.name: tool for tool in TOOLS}


def call_tool(hub: Hub, name: str, args: Dict[str, Any]) -> Any:
    """按名字调用工具。出错时抛出异常，由调用方转成错误信息交给大脑。"""
    tool = TOOLS_BY_NAME.get(name)
    if tool is None:
        raise KeyError(f"没有名为 {name} 的工具")
    return tool.handler(hub, args or {})
