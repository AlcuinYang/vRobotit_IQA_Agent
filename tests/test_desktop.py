"""桌面客户端相关：设置页保存 key 后从离线切到在线，保存的 key 不会从接口返回，打开本机文件只限客户端。"""

import httpx
import pytest

from iqagent import config
from iqagent.hub import Hub
from iqagent.web import server

KEYS = ["IQAGENT_LLM_API_KEY", "DEEPSEEK_API_KEY", "IQAGENT_LLM_BASE_URL", "IQAGENT_LLM_MODEL",
        "IQAGENT_VLM_API_KEY", "IQAGENT_VLM_BASE_URL", "IQAGENT_VLM_MODEL"]


@pytest.fixture
def isolated_config(settings, tmp_path, monkeypatch):
    """设置文件写到临时目录；Hub.from_env() 读到的目录和测试用的一致。"""
    env_file = tmp_path / "config" / ".env"
    monkeypatch.setattr(config, "config_file", lambda: env_file)
    monkeypatch.setattr(server, "config_file", lambda: env_file)
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("IQAGENT_CAPABILITIES_DIR", str(settings.capabilities_dir))
    monkeypatch.setenv("IQAGENT_IMPLEMENTATIONS_DIR", str(settings.implementations_dir))
    monkeypatch.setenv("IQAGENT_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("IQAGENT_WORKSPACE", str(tmp_path))
    yield env_file
    for key in KEYS:  # save_config 直接改了 os.environ，测完清掉
        monkeypatch.delenv(key, raising=False)


def test_saving_key_switches_to_online(isolated_config, serve_http):
    app = server.WebApp(offline=False, hub=Hub.from_env(), desktop=True)
    assert app.offline  # 没有 key 时自动离线，而不是启动失败

    base = serve_http(server.make_handler(app))
    with httpx.Client(base_url=base, timeout=5) as client:
        saved = client.post("/api/settings", json={
            "api_key": "sk-test-1234567890",
            "base_url": "https://example.invalid/v1",
            "model": "some-model",
        }).json()
        assert saved["key_set"] and saved["key_hint"] == "…7890"
        assert "sk-test-1234567890" not in str(saved)

        info = client.get("/api/info").json()
        assert info["mode"] == "llm" and info["model"] == "some-model" and info["desktop"] is True

        text = isolated_config.read_text(encoding="utf-8")
        assert "IQAGENT_LLM_API_KEY=sk-test-1234567890" in text

        # 地址格式不对、内容带换行，都不保存
        assert client.post("/api/settings", json={"base_url": "ftp://x"}).status_code == 400
        assert client.post("/api/settings", json={"model": "a\nIQAGENT_X=1"}).status_code == 400

        # 删除 key 后回到离线
        client.post("/api/settings", json={"clear_key": True})
        assert client.get("/api/info").json()["mode"] == "offline"


def test_forced_offline_stays_offline(isolated_config):
    app = server.WebApp(offline=True, hub=Hub.from_env())
    app.apply_settings({"api_key": "sk-test-1234567890"})
    assert app.offline


def test_open_file_only_in_desktop(isolated_config, serve_http):
    app = server.WebApp(offline=True, hub=Hub.from_env(), desktop=False)
    base = serve_http(server.make_handler(app))
    with httpx.Client(base_url=base, timeout=5) as client:
        assert client.post("/api/open-file", json={"target": "data"}).status_code == 403

    desktop = server.WebApp(offline=True, hub=Hub.from_env(), desktop=True)
    with pytest.raises(PermissionError):
        desktop.open_file("report", "/etc/hosts")  # 报告目录以外的文件不打开


def test_existing_lines_kept_when_saving(isolated_config):
    isolated_config.parent.mkdir(parents=True)
    isolated_config.write_text("# 注释\nIQAGENT_LLM_MODEL=old\nIQAGENT_VLM_MODEL=vision\n", encoding="utf-8")
    config.save_config({"IQAGENT_LLM_MODEL": "new", "IQAGENT_LLM_API_KEY": "sk-x"})
    lines = isolated_config.read_text(encoding="utf-8").splitlines()
    assert lines == ["# 注释", "IQAGENT_LLM_MODEL=new", "IQAGENT_VLM_MODEL=vision", "IQAGENT_LLM_API_KEY=sk-x"]
