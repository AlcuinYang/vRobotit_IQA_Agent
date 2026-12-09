"""全局配置：目录位置和大模型（大脑）的连接信息。

所有配置都可以用环境变量覆盖，不需要改代码：

    IQAGENT_CAPABILITIES_DIR   能力目录所在文件夹（默认：仓库下的 capabilities/）
    IQAGENT_IMPLEMENTATIONS_DIR 能力实现所在文件夹（默认：仓库下的 implementations/）
    IQAGENT_DATA_DIR           评估记录、报告、上传图片的存放位置（默认：仓库下的 data/）
    IQAGENT_WORKSPACE          相对图片路径以哪个目录为起点（默认：当前目录）

    IQAGENT_LLM_API_KEY        大脑的 API key（也会读取 DEEPSEEK_API_KEY）
    IQAGENT_LLM_BASE_URL       OpenAI 兼容接口地址（默认 DeepSeek）
    IQAGENT_LLM_MODEL          模型名
"""

import os
from dataclasses import dataclass
from pathlib import Path

# 仓库根目录 = 本文件的上两级
REPO_ROOT = Path(__file__).resolve().parent.parent


def _path_from_env(name: str, default: Path) -> Path:
    value = os.environ.get(name)
    return Path(value).expanduser().resolve() if value else default


@dataclass
class Settings:
    capabilities_dir: Path
    implementations_dir: Path
    data_dir: Path
    workspace: Path
    llm_api_key: str
    llm_base_url: str
    llm_model: str

    @property
    def runs_dir(self) -> Path:
        """每次评估的记录（F16 过程可回看、F17 版本记录）。"""
        return self.data_dir / "runs"

    @property
    def reports_dir(self) -> Path:
        """导出的报告和批量评估的表格。"""
        return self.data_dir / "reports"

    @property
    def uploads_dir(self) -> Path:
        """网页上传的图片。"""
        return self.data_dir / "uploads"


def load_settings() -> Settings:
    return Settings(
        capabilities_dir=_path_from_env("IQAGENT_CAPABILITIES_DIR", REPO_ROOT / "capabilities"),
        implementations_dir=_path_from_env("IQAGENT_IMPLEMENTATIONS_DIR", REPO_ROOT / "implementations"),
        data_dir=_path_from_env("IQAGENT_DATA_DIR", REPO_ROOT / "data"),
        workspace=_path_from_env("IQAGENT_WORKSPACE", Path.cwd()),
        llm_api_key=os.environ.get("IQAGENT_LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY", ""),
        llm_base_url=os.environ.get("IQAGENT_LLM_BASE_URL", "https://api.deepseek.com"),
        llm_model=os.environ.get("IQAGENT_LLM_MODEL", "deepseek-chat"),
    )
