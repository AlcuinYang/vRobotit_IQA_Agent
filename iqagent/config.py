"""全局配置：目录位置、并发参数和大模型（大脑 / 基础视觉能力）的连接信息。

会自动读取仓库根目录下的 .env（若存在）；显式设置的环境变量优先级更高：

    IQAGENT_CAPABILITIES_DIR    能力目录所在文件夹（默认：仓库下的 capabilities/）
    IQAGENT_IMPLEMENTATIONS_DIR 能力实现所在文件夹（默认：仓库下的 implementations/）
    IQAGENT_DATA_DIR            评估记录、报告、缓存、会话与上传图片的存放位置（默认：仓库下的 data/）
    IQAGENT_WORKSPACE           相对图片路径以哪个目录为起点（默认：当前目录）
    IQAGENT_MAX_WORKERS         单图多属性并发 / 批量并发评估的工作线程数（默认：5）

    IQAGENT_LLM_API_KEY         大脑的 API key（也会读取 DEEPSEEK_API_KEY）
    IQAGENT_LLM_BASE_URL        OpenAI 兼容接口地址（默认 https://api.deepseek.com/v1）
    IQAGENT_LLM_MODEL           大脑模型名（默认 deepseek-chat）

    IQAGENT_VLM_API_KEY         基础视觉评估(api_skill)的 API key（默认沿用 IQAGENT_LLM_API_KEY）
    IQAGENT_VLM_BASE_URL        基础视觉评估接口地址（默认沿用 IQAGENT_LLM_BASE_URL）
    IQAGENT_VLM_MODEL           基础视觉评估模型名（默认沿用 IQAGENT_LLM_MODEL）
"""

import os
from dataclasses import dataclass
from pathlib import Path

# 仓库根目录 = 本文件的上两级
REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """轻量读取 .env，不覆盖已显式设置的环境变量。"""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def _path_from_env(name: str, default: Path) -> Path:
    value = os.environ.get(name)
    return Path(value).expanduser().resolve() if value else default


def _int_from_env(name: str, default: int) -> int:
    value = os.environ.get(name)
    if not value:
        return default
    try:
        return max(1, int(value))
    except ValueError:
        return default


@dataclass
class Settings:
    capabilities_dir: Path
    implementations_dir: Path
    data_dir: Path
    workspace: Path
    llm_api_key: str
    llm_base_url: str
    llm_model: str
    vlm_api_key: str = ""
    vlm_base_url: str = ""
    vlm_model: str = ""
    max_workers: int = 5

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

    @property
    def sessions_dir(self) -> Path:
        """网页对话历史持久化目录，服务重启后可无缝恢复上下文。"""
        return self.data_dir / "sessions"

    @property
    def batches_dir(self) -> Path:
        """批量评估任务的状态与断点续跑记录目录。"""
        return self.data_dir / "batches"

    @property
    def cache_db(self) -> Path:
        """持久化评估与多模态推理缓存数据库（SQLite）。"""
        return self.data_dir / "cache.sqlite3"


def load_settings() -> Settings:
    _load_dotenv(REPO_ROOT / ".env")
    llm_api_key = os.environ.get("IQAGENT_LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY", "")
    llm_base_url = os.environ.get("IQAGENT_LLM_BASE_URL", "https://api.deepseek.com/v1")
    llm_model = os.environ.get("IQAGENT_LLM_MODEL", "deepseek-chat")
    return Settings(
        capabilities_dir=_path_from_env("IQAGENT_CAPABILITIES_DIR", REPO_ROOT / "capabilities"),
        implementations_dir=_path_from_env("IQAGENT_IMPLEMENTATIONS_DIR", REPO_ROOT / "implementations"),
        data_dir=_path_from_env("IQAGENT_DATA_DIR", REPO_ROOT / "data"),
        workspace=_path_from_env("IQAGENT_WORKSPACE", Path.cwd()),
        llm_api_key=llm_api_key,
        llm_base_url=llm_base_url,
        llm_model=llm_model,
        vlm_api_key=os.environ.get("IQAGENT_VLM_API_KEY") or llm_api_key,
        vlm_base_url=os.environ.get("IQAGENT_VLM_BASE_URL") or llm_base_url,
        vlm_model=os.environ.get("IQAGENT_VLM_MODEL") or llm_model,
        max_workers=_int_from_env("IQAGENT_MAX_WORKERS", 5),
    )
