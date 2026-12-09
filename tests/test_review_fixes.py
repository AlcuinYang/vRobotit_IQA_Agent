"""代码审查中发现的几个问题，各用一个测试固定住。"""

import httpx

from iqagent import vlm_skill
from iqagent.agent import Agent
from iqagent.brains import OfflineBrain
from iqagent.hub import Hub
from iqagent.web import server


def test_disconnect_midway_keeps_session_usable(hub, images):
    """用户评估中途刷新页面（推送失败）时，这一轮照常跑完，会话历史保持完整。"""
    agent = Agent(hub, OfflineBrain(hub.catalog))

    def page_gone(kind, data):
        raise BrokenPipeError("client went away")

    agent.on_event = page_gone
    reply = agent.ask_stream(f"评估一下 {images['dark']}")

    assert "整体质量" in reply
    roles = [m["role"] for m in agent.messages]
    assert "tool" in roles and roles[-1] == "assistant"
    assert not agent.messages[-1].get("tool_calls")


def test_offline_skips_external_api(settings):
    """离线模式下即使配了 key，也不选多模态接口（api_skill）。"""
    settings.llm_api_key = "sk-test"
    hub = Hub(settings)
    assert hub.choose("exposure.single").kind == "api_skill"
    hub.go_offline()
    assert hub.choose("exposure.single").kind != "api_skill"


def test_vlm_cache_key_changes_with_prompt(monkeypatch):
    """改了多模态评分标准（提示词），缓存的键随之变化，不会拿到旧结果。"""
    before = vlm_skill.cache_identity("sha", "model", "url")
    monkeypatch.setattr(vlm_skill, "TASK_SPEC", vlm_skill.TASK_SPEC + "\n新增一条规则")
    after = vlm_skill.cache_identity("sha", "model", "url")
    assert before != after


def test_web_rejects_other_sites(hub, serve_http):
    """其他网站借浏览器发来的请求（Origin 不是本机）和改了 Host 的请求都被拒绝。"""
    app = server.WebApp(offline=True, hub=hub)
    base = serve_http(server.make_handler(app))
    with httpx.Client(base_url=base, timeout=5) as client:
        assert client.get("/api/info").status_code == 200
        assert client.post("/api/chat", json={"message": "你好"},
                           headers={"Origin": "http://127.0.0.1"}).status_code == 200
        assert client.post("/api/chat", json={"message": "你好"},
                           headers={"Origin": "https://evil.example"}).status_code == 403
        assert client.get("/api/runs", headers={"Host": "evil.example"}).status_code == 403
