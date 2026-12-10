"""全局配置：目录位置、并发参数和大模型（大脑 / 基础视觉能力）的连接信息。

会自动读取配置文件 .env（若存在）；显式设置的环境变量优先级更高。
从源码运行时，配置文件在仓库根目录，数据在仓库下的 data/；
打包成桌面客户端后，配置文件和数据都放在用户目录（macOS：~/Library/Application Support/IQAgent），
能力目录、能力实现和示例图片从安装包内读取。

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

    IQAGENT_SEGMENT_URL         远程语义分割服务地址（如 http://10.112.242.164:9100/segment）
    IQAGENT_SEGMENT_TOKEN       远程语义分割服务可选 Bearer Token
"""

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict

# 仓库根目录 = 本文件的上两级
REPO_ROOT = Path(__file__).resolve().parent.parent

# 是否是打包后的桌面客户端（PyInstaller 打包时会设置 sys.frozen）
FROZEN = bool(getattr(sys, "frozen", False))

# 能力目录、能力实现、示例图片所在的位置：打包后在安装包内，源码运行时就是仓库
RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", REPO_ROOT)) if FROZEN else REPO_ROOT


def user_dir() -> Path:
    """配置文件和数据放在哪里：打包后在用户目录，源码运行时在仓库。"""
    if not FROZEN:
        return REPO_ROOT
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "IQAgent"
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA", str(Path.home()))) / "IQAgent"
    return Path.home() / ".iqagent"


def config_file() -> Path:
    """保存 API key 等连接信息的 .env 文件。"""
    return user_dir() / ".env"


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


def save_config(values: Dict[str, str]) -> Path:
    """把设置页填的值写进 .env：已有的行原地更新，其他行（包括注释）保持不动。
    同时写进当前进程的环境变量，之后的 load_settings() 立即生效。"""
    path = config_file()
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    remaining = dict(values)
    updated = []
    for line in lines:
        key = line.split("=", 1)[0].strip() if "=" in line and not line.strip().startswith("#") else ""
        if key in remaining:
            updated.append(f"{key}={remaining.pop(key)}")
        else:
            updated.append(line)
    updated.extend(f"{key}={value}" for key, value in remaining.items())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(updated) + "\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(path, 0o600)  # 里面有 API key，只让本人可读
    for key, value in values.items():
        os.environ[key] = value
    return path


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
    segment_url: str = ""
    segment_token: str = ""
    max_workers: int = 5

    @property
    def runs_dir(self) -> Path:
        """每次评估的记录（F16 评估记录、F17 版本记录）。"""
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
    _load_dotenv(config_file())
    llm_api_key = os.environ.get("IQAGENT_LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY", "")
    llm_base_url = os.environ.get("IQAGENT_LLM_BASE_URL", "https://api.deepseek.com/v1")
    llm_model = os.environ.get("IQAGENT_LLM_MODEL", "deepseek-chat")
    return Settings(
        capabilities_dir=_path_from_env("IQAGENT_CAPABILITIES_DIR", RESOURCE_ROOT / "capabilities"),
        implementations_dir=_path_from_env("IQAGENT_IMPLEMENTATIONS_DIR", RESOURCE_ROOT / "implementations"),
        data_dir=_path_from_env("IQAGENT_DATA_DIR", user_dir() / "data"),
        # 客户端从“应用程序”里打开时当前目录是 /，改用用户主目录作为相对路径的起点
        workspace=_path_from_env("IQAGENT_WORKSPACE", Path.home() if FROZEN else Path.cwd()),
        llm_api_key=llm_api_key,
        llm_base_url=llm_base_url,
        llm_model=llm_model,
        vlm_api_key=os.environ.get("IQAGENT_VLM_API_KEY") or llm_api_key,
        vlm_base_url=os.environ.get("IQAGENT_VLM_BASE_URL") or llm_base_url,
        vlm_model=os.environ.get("IQAGENT_VLM_MODEL") or llm_model,
        segment_url=os.environ.get("IQAGENT_SEGMENT_URL", "").strip(),
        segment_token=os.environ.get("IQAGENT_SEGMENT_TOKEN", "").strip(),
        max_workers=_int_from_env("IQAGENT_MAX_WORKERS", 5),
    )
