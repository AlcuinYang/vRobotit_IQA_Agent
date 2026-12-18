"""测试用的公共准备：临时数据目录、几张生成的测试图。"""

import shutil

import pytest
import yaml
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
    # Framework unit tests exercise the built-in registry without depending on
    # each author's external model service. P2R has dedicated mocked HTTP tests
    # below; other real lab adapters run their own integration acceptance tests.
    for manifest in implementations.glob("*/manifest.yaml"):
        registration = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        if (registration.get("kind") == "lab_model"
                and not registration.get("mock", False)
                and registration.get("id") != "p2r-icanet"):
            shutil.rmtree(manifest.parent)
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


@pytest.fixture
def serve_http():
    """在回环地址启动测试服务，结束时关闭监听与服务线程。"""
    from http.server import ThreadingHTTPServer
    from threading import Thread

    servers = []

    def start(handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        servers.append((server, thread))
        return f"http://127.0.0.1:{server.server_port}"

    yield start
    for server, thread in servers:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def register_implementation(settings):
    """在隔离目录注册一个最小测试模型。"""
    import yaml

    def register(model_id, capability, source=None, *, call=None, output=None, applicability=None):
        folder = settings.implementations_dir / model_id
        folder.mkdir()
        manifest = {
            "id": model_id, "capability": capability, "kind": "lab_model",
            "version": "1.0.0", "mock": False,
            "call": call or {"type": "python", "function": "impl.py:evaluate"},
            "output": output or {"score": "score", "score_range": [0, 100]},
            "applicability": applicability or {},
        }
        (folder / "manifest.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
        if source is not None:
            (folder / "impl.py").write_text(source, encoding="utf-8")

    return register
