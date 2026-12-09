"""能力目录：读取实验室统一维护的能力定义（capabilities/*.yaml）和口语词表。

一项能力 = 评价对象 × 任务形式，例如“曝光 × 单图评价”的 id 是 exposure.single。
能力定义只说明“评什么、输出什么、怎么计分”，不关心由哪个模型来评；
具体由谁来评，见 implementations.py。
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import yaml

# 任务形式的中文名。新增任务形式时在这里加一行。
TASK_NAMES = {
    "single": "单图评价",
    "pair": "双图对比",
    "region": "局部评价",
    "batch": "批量评估",
}

GLOSSARY_FILE = "glossary.yaml"


@dataclass
class Capability:
    id: str                      # 例如 exposure.single
    name: str                    # 例如 曝光
    object: str                  # 评价对象，例如 exposure
    task: str                    # 任务形式，例如 single / pair / region
    version: str                 # 定义的版本
    description: str = ""
    include_in_general: bool = True          # 用户笼统地问“画质怎么样”时是否评这一项（F1）
    aliases: List[str] = field(default_factory=list)          # 用户可能使用的其他叫法
    direction_labels: Dict[str, str] = field(default_factory=dict)  # 偏向的取值 → 中文，例如 dark → 偏暗（F7）
    has_explanation: bool = False            # 是否输出文字解释
    procedure_version: str = "1.0.0"         # 评价规程的版本（F17）
    procedure: str = ""                      # 评价规程的文字说明
    notable_diff: int = 5                    # 双图对比时换算后分差至少多少才算有明显差异（PRD §3.5 / §6）
    order: int = 100                         # 展示顺序，小的在前

    @property
    def task_name(self) -> str:
        return TASK_NAMES.get(self.task, self.task)


def _load_capability(path: Path) -> Capability:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    outputs = data.get("outputs") or {}
    direction = outputs.get("direction") or {}
    procedure = data.get("procedure") or {}

    for key in ("id", "name", "object", "task", "version"):
        if not data.get(key):
            raise ValueError(f"{path.name}: 缺少必填字段 {key}")

    return Capability(
        id=data["id"],
        name=data["name"],
        object=data["object"],
        task=data["task"],
        version=str(data["version"]),
        description=data.get("description", ""),
        include_in_general=bool(data.get("include_in_general", True)),
        aliases=list(data.get("aliases") or []),
        direction_labels=dict(direction.get("labels") or {}),
        has_explanation=bool(outputs.get("explanation", False)),
        procedure_version=str(procedure.get("version", "1.0.0")),
        procedure=procedure.get("description", ""),
        notable_diff=int(procedure.get("notable_diff", data.get("notable_diff", 5))),
        order=int(data.get("order", 100)),
    )


class Catalog:
    """能力目录。agent 根据它判断能做什么、不能做什么。"""

    def __init__(self, capabilities: List[Capability], glossary: Dict[str, List[str]]):
        self.capabilities: Dict[str, Capability] = {c.id: c for c in capabilities}
        self.glossary = glossary

    @classmethod
    def load(cls, directory: Path) -> "Catalog":
        capabilities = []
        for path in sorted(directory.glob("*.yaml")):
            if path.name == GLOSSARY_FILE:
                continue
            capabilities.append(_load_capability(path))
        capabilities.sort(key=lambda c: (c.order, c.id))

        glossary_path = directory / GLOSSARY_FILE
        glossary = {}
        if glossary_path.exists():
            glossary = yaml.safe_load(glossary_path.read_text(encoding="utf-8")) or {}
        return cls(capabilities, glossary)

    def get(self, capability_id: str) -> Optional[Capability]:
        return self.capabilities.get(capability_id)

    def get_by_object_task(self, obj: str, task: str) -> Optional[Capability]:
        """按评价对象和任务形式精确查找能力（如 object='exposure', task='pair'）。"""
        direct = self.capabilities.get(f"{obj}.{task}")
        if direct is not None:
            return direct
        for cap in self.capabilities.values():
            if cap.object == obj and cap.task == task:
                return cap
        return None

    def general_set(self, task: str = "single") -> List[Capability]:
        """笼统评估时要评的能力（F1）。"""
        matched = [c for c in self.capabilities.values() if c.task == task and c.include_in_general]
        if matched or task == "single":
            return matched
        # 当请求 pair / region 的默认集合、但目录尚未单独定义对应任务 YAML 时，以 single 的评价对象集合为基准组合
        return [c for c in self.capabilities.values() if c.task == "single" and c.include_in_general]

    def find(self, text: str, preferred_task: str = "single") -> Optional[Capability]:
        """按 id、评价对象、中文名或别名查找能力。优先匹配 preferred_task，找不到时回退到同对象的 single 能力。"""
        text = text.strip()
        if text in self.capabilities:
            return self.capabilities[text]

        # 优先匹配目标任务形式
        for cap in self.capabilities.values():
            if cap.task == preferred_task and (text == cap.object or text == cap.name or text in cap.aliases):
                return cap

        # 回退匹配任意任务形式（通常为 single，用于组合得到 pair / region）
        for cap in self.capabilities.values():
            if text == cap.object or text == cap.name or text in cap.aliases:
                return cap
        return None
