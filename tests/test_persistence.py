"""并发执行、跨 Hub 缓存与批次断点续跑。"""

import csv
import json
import sqlite3
from pathlib import Path
from threading import Barrier, Event

from iqagent.hub import Hub
from iqagent.implementations import Implementation


def test_parallel_independent_implementations_keep_request_order(
    hub, images, monkeypatch,
):
    order = ["contrast.single", "exposure.single", "color.single"]
    started = Barrier(len(order), timeout=5)
    second_finished = Event()
    third_finished = Event()
    completed = []
    run_task = Implementation.run_task

    def track(self, task_input):
        started.wait()
        result = run_task(self, task_input)
        if self.capability == order[0]:
            assert second_finished.wait(5)
            completed.append(self.capability)
        elif self.capability == order[1]:
            assert third_finished.wait(5)
            completed.append(self.capability)
            second_finished.set()
        else:
            completed.append(self.capability)
            third_finished.set()
        return result

    monkeypatch.setattr(Implementation, "run_task", track)
    assessment = hub.assess(str(images["dark"]), order)
    assert all(result.status == "ok" for result in assessment.results)
    assert completed == order[::-1]
    assert [result.capability for result in assessment.results] == order


def test_persistent_cache_hit_and_failure_retry(settings, images, register_implementation):
    register_implementation(
        "recoverable-model", "exposure.single",
        """from pathlib import Path

def evaluate(image_path):
    path = Path(image_path)
    with path.with_suffix(".calls").open("a") as log:
        log.write("call\\n")
    if not path.with_suffix(".ready").exists():
        raise RuntimeError("model warming up")
    return {"score": 69}
""",
    )

    image = images["dark"]

    def assess(hub):
        return hub.assess(str(image), ["曝光"]).results[0]

    first_hub = Hub(settings)
    failed = assess(first_hub)
    assert failed.status == "failed" and "model warming up" in failed.reason
    if settings.cache_db.exists():
        with sqlite3.connect(settings.cache_db) as database:
            assert database.execute("SELECT COUNT(*) FROM kv_cache").fetchone() == (0,)

    image.with_suffix(".ready").touch()
    recovered = assess(first_hub)
    assert recovered.status == "ok" and recovered.score == 69
    with sqlite3.connect(settings.cache_db) as database:
        rows = database.execute("SELECT payload FROM kv_cache WHERE namespace = 'capability'").fetchall()
    assert len(rows) == 1 and json.loads(rows[0][0])["status"] == "ok"

    image.with_suffix(".ready").unlink()
    restarted = assess(Hub(settings))
    assert restarted == recovered
    assert image.with_suffix(".calls").read_text().splitlines() == ["call", "call"]


def test_resume_batch_merges_completed_rows(settings, images, monkeypatch):
    done, pending = (str(images[name]) for name in ["warm", "dark"])
    old = Hub(settings).assess(done, ["曝光"])
    batch_id = "batch-resume-test"
    state_file = settings.batches_dir / f"{batch_id}.json"
    state_file.parent.mkdir()
    state_file.write_text(json.dumps({
        "batch_id": batch_id, "status": "running",
        "paths": [done, pending], "capabilities": ["曝光"], "image_count": 2,
        "completed": 1, "completed_map": {done: old.id},
    }), encoding="utf-8")

    hub = Hub(settings)
    assess = hub.assess
    seen = []

    def track(path, capabilities):
        seen.append((path, capabilities))
        return assess(path, capabilities)

    monkeypatch.setattr(hub, "assess", track)
    result = hub.assess_batch(batch_id=batch_id)
    assert seen == [(pending, ["曝光"])]
    assert result["assessed"] == 2 and result["errors"] == []
    previous, new = result["assessment_ids"]
    assert previous == old.id and previous != new
    with Path(result["csv"]).open(encoding="utf-8-sig", newline="") as stream:
        header, first, second = list(csv.reader(stream))
    assert header == ["图片", "评估编号", "曝光"]
    assert first[:2] == [done, old.id] and second[:2] == [pending, new]
    assert first[2] and second[2]
    state = hub.get_batch_status(batch_id)
    assert state["status"] == "completed" and state["completed"] == 2
    assert state["completed_map"] == {done: old.id, pending: new}
