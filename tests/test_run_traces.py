"""F16 原始工具输出、标准化视图、合成报告及核查。"""

import json

import httpx
import pytest

from iqagent import cli
from iqagent.agent import Agent
from iqagent.brains import Brain
from iqagent.hub import Hub
from iqagent.web.server import WebApp, make_handler


class AuditBrain(Brain):
    model_name = "scripted-audit-brain"
    report = "曝光 99。建议调高曝光。"

    def __init__(self, image_path):
        self.image_path = image_path

    def complete(self, messages, tools):
        if messages[-1]["role"] == "tool":
            return {"role": "assistant", "content": self.report}
        return {"role": "assistant", "content": "", "tool_calls": [{
            "id": "evaluate-exposure", "type": "function", "function": {
                "name": "assess_image",
                "arguments": json.dumps({"image_path": self.image_path, "capabilities": ["曝光"]}),
            },
        }]}


@pytest.fixture(params=["ask", "ask_stream"])
def recorded_run(request, settings, images):
    hub = Hub(settings)
    events = []
    brain = AuditBrain(str(images["dark"]))
    agent = Agent(hub, brain, on_event=lambda kind, data: events.append((kind, data)))
    prompt = "请评估这张图的曝光"
    assert getattr(agent, request.param)(prompt) == brain.report
    if request.param == "ask_stream":
        assert events[-1] == ("text_delta", {"delta": brain.report})
    result = next(data for kind, data in events if kind == "tool_result")["output"]
    assessment_id = result["assessment_id"]
    record = json.loads((settings.runs_dir / f"{assessment_id}.json").read_text(encoding="utf-8"))
    synthesis, = record["syntheses"]
    assert synthesis["source"] == "agent"
    assert synthesis["brain_model"] == brain.model_name
    assert synthesis["user_prompt"] == prompt and synthesis["report_text"] == brain.report
    assert record["results"][0]["score"] != 99
    assert record["results"][0]["direction"] == "偏暗"
    checks = synthesis["checks"]
    assert len(checks) == 3 and all(check["level"] == "warn" for check in checks)
    assert any("99" in check["message"] and "不一致" in check["message"] for check in checks)
    assert any("偏暗" in check["message"] and "未直接出现" in check["message"] for check in checks)
    assert any("建议调" in check["message"] and check["item"] == "报告边界 (F6)" for check in checks)
    return assessment_id, record, result


def test_f16_cli_and_web(recorded_run, settings, monkeypatch, capsys, serve_http):
    assessment_id, record, public_view = recorded_run
    monkeypatch.setattr("iqagent.config._load_dotenv", lambda _: None)
    for name, directory in {
        "DATA_DIR": settings.data_dir,
        "CAPABILITIES_DIR": settings.capabilities_dir,
        "IMPLEMENTATIONS_DIR": settings.implementations_dir,
        "WORKSPACE": settings.workspace,
    }.items():
        monkeypatch.setenv(f"IQAGENT_{name}", str(directory))
    for name in ("IQAGENT_VLM_API_KEY", "IQAGENT_LLM_API_KEY", "DEEPSEEK_API_KEY"):
        monkeypatch.setenv(name, "")

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["runs"])
    assert exit_info.value.code == 0
    listing = capsys.readouterr().out
    assert assessment_id in listing and "已记报告" in listing and "3提示" in listing

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["inspect", assessment_id])
    assert exit_info.value.code == 0
    detail_text = capsys.readouterr().out
    assert assessment_id in detail_text
    for marker in ["原始输出与版本记录", "脱敏标准视图", "大脑合成报告与一致性核查",
                   AuditBrain.model_name, AuditBrain.report, "不一致", "未直接出现", "报告边界"]:
        assert marker in detail_text

    app = WebApp(offline=True, hub=Hub(settings))
    with httpx.Client(base_url=serve_http(make_handler(app)), timeout=5) as client:
        response = client.get("/api/runs")
        response.raise_for_status()
        entry, = response.json()["runs"]
        assert entry["id"] == assessment_id and entry["has_synthesis"] and entry["warnings_count"] == 3

        response = client.get("/api/run", params={"id": assessment_id})
        response.raise_for_status()
        detail = response.json()
        assert detail == {"record": record, "public_view": public_view}
        raw, = detail["record"]["results"]
        assert raw["raw_output"]
        for key in ("definition_version", "procedure_version", "implementation_version"):
            assert raw[key]
        normalized, = detail["public_view"]["results"]
        assert normalized["score"] == raw["score"] and "raw_output" not in normalized
        assert detail["record"]["syntheses"][0]["report_text"] == AuditBrain.report
