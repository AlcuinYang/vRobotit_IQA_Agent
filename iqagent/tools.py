"""对外提供的工具。这是外壳和能力中心之间唯一的接口。

同一组工具有两种用法：
- mcp_server.py 把它们按 MCP 协议提供给 dsh、Claude Code、Codex 等外壳；
- agent.py（内置网页和命令行）直接调用它们。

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
    "description": "要评估的项目，填能力 id、评价对象或中文名（如 exposure.single、exposure 或 曝光）。"
                   "用户笼统地要求评估画质时不填，评估全部默认项。",
}

_REGION_PARAM = {
    "type": "object",
    "description": "可选：只评估图片上的指定矩形局部区域。可填像素坐标（如 x=100,y=80,width=300,height=200）"
                   "或 0~1 归一化比例坐标（如 x=0.25,y=0.25,width=0.5,height=0.5）。不填则评估整张图。",
    "properties": {
        "x": {"type": "number", "description": "左上角横坐标（像素或 0~1 比例）"},
        "y": {"type": "number", "description": "左上角纵坐标（像素或 0~1 比例）"},
        "width": {"type": "number", "description": "区域宽度（像素或 0~1 比例）"},
        "height": {"type": "number", "description": "区域高度（像素或 0~1 比例）"},
        "normalized": {"type": "boolean", "description": "可选：true 表示比例坐标，false 表示像素坐标"},
    },
    "required": ["x", "y", "width", "height"],
}


def _list_capabilities(hub: Hub, args: Dict[str, Any]) -> Any:
    return hub.overview()


def _assess_image(hub: Hub, args: Dict[str, Any]) -> Any:
    return hub.assess(
        args["image_path"],
        args.get("capabilities"),
        region=args.get("region"),
    ).public_view()


def _analyze_regions(hub: Hub, args: Dict[str, Any]) -> Any:
    return hub.analyze_regions(
        args["image_path"],
        args.get("capabilities"),
        targets=args.get("targets"),
        target_queries=args.get("target_queries"),
        mode=args.get("mode") or "auto",
        max_regions=int(args.get("max_regions") or 4),
    )


def _compare_images(hub: Hub, args: Dict[str, Any]) -> Any:
    return hub.compare(
        args["image_a"],
        args["image_b"],
        args.get("capabilities"),
    ).public_view()


def _assess_batch(hub: Hub, args: Dict[str, Any]) -> Any:
    return hub.assess_batch(
        args.get("paths"),
        args.get("capabilities"),
        batch_id=args.get("batch_id"),
    )


def _get_assessment(hub: Hub, args: Dict[str, Any]) -> Any:
    return hub.get(args["assessment_id"]).public_view()


def _export_report(hub: Hub, args: Dict[str, Any]) -> Any:
    assessment_id = args["assessment_id"]
    report_text = args["report_text"]
    assessment = hub.record_synthesis(
        assessment_id,
        report_text=report_text,
        source="export_report",
    )
    path = export_report(assessment, report_text, hub.settings.reports_dir, args.get("format") or "pdf")
    return {"path": str(path)}


TOOLS: List[Tool] = [
    Tool(
        name="list_capabilities",
        description="列出目前能评估的项目（能力目录）、支持的任务形式和口语词表。判断能不能评、追问给什么选项时使用。",
        input_schema={"type": "object", "properties": {}},
        handler=_list_capabilities,
    ),
    Tool(
        name="assess_image",
        description="评估单张图片（或图上指定局部区域 region）的质量。返回各项 0–100 的分数、偏向、文字解释，"
                    "以及评估编号 assessment_id。图片按原始文件读取，局部评估按原图分辨率无损裁剪，不会二次有损压缩。",
        input_schema={
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "description": "图片路径，可以是绝对路径、相对路径或 ~ 开头的路径"},
                "capabilities": _CAPABILITIES_PARAM,
                "region": _REGION_PARAM,
            },
            "required": ["image_path"],
        },
        handler=_assess_image,
    ),
    Tool(
        name="analyze_regions",
        description="主动式区域级画质分析：自动定位图片中过曝/欠曝的异常区域（物理信号检测），或定位用户点名的语义区域（如天空、人脸、前景主体），"
                    "并分别对每个区域打分、生成带编号框（R1/R2...）与热力着色的叠加预览图。"
                    "当用户问“哪里过曝哪里欠曝”“区域级曝光评估”“天空/人脸局部打分如何”且没有手动画框时调用此工具。",
        input_schema={
            "type": "object",
            "properties": {
                "image_path": {"type": "string", "description": "图片路径"},
                "capabilities": _CAPABILITIES_PARAM,
                "targets": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "可选：用户点名的语义区域列表（如 ['天空', '人脸', '前景建筑']）。不填则自动检测物理过曝/欠曝区域。",
                },
                "target_queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "填了 targets 时必填：与 targets 一一对应的英文检测词，用简短的英文名词（如 ['sky', 'face', 'building']），供分割模型定位用。",
                },
                "mode": {
                    "type": "string",
                    "enum": ["auto", "signal", "semantic", "hybrid"],
                    "description": "区域提议模式：auto（有 targets 走语义定位，否则走物理检测）、signal、semantic、hybrid。",
                },
                "max_regions": {"type": "integer", "description": "最多分析几个显著区域，默认 4"},
            },
            "required": ["image_path"],
        },
        handler=_analyze_regions,
    ),
    Tool(
        name="compare_images",
        description="对比两张图片（图 A 与图 B）在各项画质属性上的表现，返回双方 0–100 分数、差值（B - A）、优胜方与偏向变化，"
                    "以及评估编号 assessment_id。用户同时提供两张图要求对比、看哪张更好或看算法前后差异时使用。",
        input_schema={
            "type": "object",
            "properties": {
                "image_a": {"type": "string", "description": "第一张图片（图 A / 基准图）路径"},
                "image_b": {"type": "string", "description": "第二张图片（图 B / 对比图）路径"},
                "capabilities": _CAPABILITIES_PARAM,
            },
            "required": ["image_a", "image_b"],
        },
        handler=_compare_images,
    ),
    Tool(
        name="assess_batch",
        description="批量评估多张图片（3 张及以上）或一个文件夹里的全部图片，支持按 batch_id 断点续跑，结果写成 CSV 表格，"
                    "返回汇总（各项平均分、分数最低的图）。耗时较长，首次调用前必须先和用户确认范围。",
        input_schema={
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"}, "description": "图片或文件夹路径列表"},
                "capabilities": _CAPABILITIES_PARAM,
                "batch_id": {"type": "string", "description": "可选：已有批量任务编号，用于中断后断点续跑"},
            },
            "required": ["paths"],
        },
        handler=_assess_batch,
    ),
    Tool(
        name="get_assessment",
        description="按评估编号取回之前的评估结果。用户对同一张图或同一次对比追问时使用，不要重新评估。",
        input_schema={
            "type": "object",
            "properties": {"assessment_id": {"type": "string"}},
            "required": ["assessment_id"],
        },
        handler=_get_assessment,
    ),
    Tool(
        name="export_report",
        description="把一次评估（单图、局部或双图对比）导出为报告文件（分数表 + 你写的报告正文），返回文件路径。"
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
