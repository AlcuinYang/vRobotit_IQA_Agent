"""测试用的公共准备：临时数据目录、几张生成的测试图。"""

import shutil

import pytest
from PIL import Image

from iqagent.config import REPO_ROOT, Settings
from iqagent.hub import Hub


def _image(path, color, size=(320, 240)):
    Image.new("RGB", size, color).save(path)
    return path


@pytest.fixture
def images(tmp_path):
    folder = tmp_path / "images"
    folder.mkdir()
    return {
        "dark": _image(folder / "dark.png", (30, 30, 40)),
        "warm": _image(folder / "warm.png", (220, 160, 80)),
        "tiny": _image(folder / "tiny.png", (120, 120, 120), size=(16, 16)),
        "folder": folder,
    }


@pytest.fixture
def settings(tmp_path):
    """使用仓库里的能力目录，实现目录复制一份（测试可以往里加实现），数据写到临时目录。"""
    implementations = tmp_path / "implementations"
    shutil.copytree(REPO_ROOT / "implementations", implementations)
    data = tmp_path / "data"
    return Settings(
        capabilities_dir=REPO_ROOT / "capabilities",
        implementations_dir=implementations,
        data_dir=data,
        workspace=tmp_path,
        llm_api_key="",
        llm_base_url="",
        llm_model="",
    )


@pytest.fixture
def hub(settings):
    return Hub(settings)
