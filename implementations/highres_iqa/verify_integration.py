"""Real local acceptance test. Run with the IQAgent virtualenv.

Creates a fresh private run directory, keeps secrets in process environments,
runs original inference and real HTTP calls, verifies records, stops own service.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import statistics
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

import httpx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-root", type=Path, required=True)
    parser.add_argument("--model-python", type=Path, required=True)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, help="Existing original-CLI reference JSON")
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda:0"])
    parser.add_argument("--cuda-visible-devices", help="Explicitly allocated physical GPU, e.g. 3")
    parser.add_argument("images", type=Path, nargs="+")
    args = parser.parse_args()
    if args.device.startswith("cuda") and not args.cuda_visible_devices:
        parser.error("GPU testing requires --cuda-visible-devices with the assigned GPU")
    os.umask(0o077)
    root = Path(__file__).resolve().parents[2]
    args.work_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    work = Path(tempfile.mkdtemp(prefix="acceptance-", dir=args.work_dir))
    model_root = args.model_root.resolve(strict=True)
    images = [p.resolve(strict=True) for p in args.images]
    env = dict(os.environ)
    env.update({
        "HIGHRES_IQA_TOKEN": secrets.token_urlsafe(48),
        "IQAGENT_LLM_API_KEY": "", "DEEPSEEK_API_KEY": "", "IQAGENT_VLM_API_KEY": "",
        "IQAGENT_SEGMENT_URL": "", "IQAGENT_SEGMENT_TOKEN": "",
        "IQAGENT_CAPABILITIES_DIR": str(root / "capabilities"),
        "IQAGENT_IMPLEMENTATIONS_DIR": str(root / "implementations"),
        "IQAGENT_DATA_DIR": str(work / "default-data"), "IQAGENT_MAX_WORKERS": "1",
        "CUDA_VISIBLE_DEVICES": args.cuda_visible_devices or "", "OMP_NUM_THREADS": "4", "MKL_NUM_THREADS": "4",
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    service = work / "service"
    manager = model_root / "iqagent_integration/manage.py"
    model_python = str(args.model_python.absolute())  # Preserve venv symlinks.
    agent_python = str(root / ".venv/bin/python")

    def run(command, name, use_env=None):
        started = time.perf_counter()
        result = subprocess.run(command, cwd=root, env=use_env or env, capture_output=True, text=True, timeout=240)
        (work / (name + ".log")).write_text(result.stdout + result.stderr)
        if result.returncode:
            raise RuntimeError(f"{name} failed; inspect private log {work / (name + '.log')}")
        return (time.perf_counter() - started) * 1000

    report = {"model": "highres-iqa", "version": "1.0.0", "device": args.device,
              "allocated_physical_gpu": args.cuda_visible_devices, "samples": [], "routes": {}}
    try:
        baseline_path = args.baseline
        if baseline_path is None:
            baseline_path = work / "baseline.json"
            run([model_python, str(model_root / "iqagent_integration/baseline.py"),
                 "--weights", str(args.weights.resolve(strict=True)), "--output", str(baseline_path), "--device", args.device,
                 *map(str, images)], "original-baseline")
        baseline = {r["image_sha256"]: r for r in json.loads(baseline_path.read_text())}
        report["startup_process_ms"] = run([
            model_python, str(manager), "start", "--state-dir", str(service),
            "--weights", str(args.weights.resolve(strict=True)), "--device", args.device], "start")
        ready = json.loads((service / "ready.json").read_text())
        env["HIGHRES_IQA_URL"] = ready["url"]
        headers = {"Authorization": "Bearer " + env["HIGHRES_IQA_TOKEN"]}
        report["model_load_ms"] = ready["load_ms"]
        report["weights_sha256"] = ready["weights_sha256"]
        with httpx.Client(timeout=120, trust_env=False) as client:
            health = client.get(ready["health_url"])
            health.raise_for_status()
            assert health.json()["model"] == "highres-iqa" and health.json()["model_load_count"] == 1
            assert health.json()["inference_count"] == 0
            for auth in [{}, {"Authorization": "Bearer invalid"}]:
                assert client.post(ready["url"], content=b"", headers=auth).status_code == 401
            invalid = client.post(ready["url"], files={"image": ("invalid.jpg", b"not an image")}, headers=headers)
            assert invalid.status_code == 400
            wrong = client.post(ready["url"], files={"other": ("invalid.jpg", b"not an image")}, headers=headers)
            assert wrong.status_code == 400
            tiny = client.post(ready["url"], files={"image": ("tiny.png", (root / "examples/images/tiny.png").read_bytes())}, headers=headers)
            assert tiny.status_code == 422
            address = urlsplit(ready["url"])
            conn = http.client.HTTPConnection(address.hostname, address.port, timeout=20)
            conn.request("POST", "/predict", body=None, headers={**headers, "Content-Length": str(20 * 1024 * 1024 + 1)})
            assert conn.getresponse().status == 413
            conn.close()
            assert client.get(ready["health_url"]).json()["inference_count"] == 0
            report["http_validation"] = {"health": 200, "no_auth": 401, "wrong_token": 401,
                                         "invalid_image": 400, "wrong_field": 400, "too_small": 422, "oversized": 413}
            for image in images:
                digest = hashlib.sha256(image.read_bytes()).hexdigest()
                reference = baseline[digest]
                assert reference["device"] == args.device
                assert reference["weights_sha256"] == ready["weights_sha256"]
                started = time.perf_counter()
                with image.open("rb") as stream:
                    response = client.post(ready["url"], files={"image": (image.name, stream)}, headers=headers)
                rtt_ms = (time.perf_counter() - started) * 1000
                response.raise_for_status()
                raw = response.json()
                (work / (image.stem + "-http.json")).write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n")
                delta = abs(raw["result"]["overall_quality"] - reference["overall_quality"])
                assert delta <= 1e-5, (image.name, delta)
                assert raw["image_sha256"] == digest and raw["locations"] == []
                assert raw["external_requests"] == 0 and raw["cache_hit"] is False
                report["samples"].append({
                    "sample": image.name, "image_sha256": digest, "dimensions": [raw["width"], raw["height"]],
                    "reference_raw_score": reference["raw_score"], "reference_score": reference["overall_quality"],
                    "http_score": raw["result"]["overall_quality"], "absolute_error": delta,
                    "normalized_score": round(min(max(raw["result"]["overall_quality"] / 10, 0), 1) * 100),
                    "request_id": raw["request_id"], "inference_ms": raw["inference_ms"],
                    "rtt_ms": rtt_ms, "server_total_ms": raw["server_total_ms"],
                    "cuda_peak_allocated_bytes": raw["cuda_peak_allocated_bytes"],
                })
            run([agent_python, "-m", "iqagent", "list"], "list")
            before = client.get(ready["health_url"]).json()["inference_count"]
            run([agent_python, "-m", "iqagent", "check", "highres-iqa", "--image", str(images[0])], "check")
            assert client.get(ready["health_url"]).json()["inference_count"] - before == 2
            report["check"] = {"status": "passed", "real_inferences": 2}
            isolated = work / "isolated-implementations"
            shutil.copytree(Path(__file__).parent, isolated / "highres_iqa")
            for route in ["default", "isolated"]:
                route_env = dict(env, IQAGENT_DATA_DIR=str(work / (route + "-data")))
                if route == "isolated":
                    route_env["IQAGENT_IMPLEMENTATIONS_DIR"] = str(isolated)
                before = client.get(ready["health_url"]).json()["inference_count"]
                run([agent_python, "-m", "iqagent", "assess", *map(str, images), "--cap", "overall.single"], route + "-assess", route_env)
                records = []
                for record_path in sorted((work / (route + "-data/runs")).glob("*.json")):
                    record = json.loads(record_path.read_text())
                    assert len(record["results"]) == 1
                    result = record["results"][0]
                    assert result["status"] == "ok" and result["mock"] is False
                    assert result["capability"] == "overall.single" and result["implementation"] == "highres-iqa"
                    assert result["implementation_version"] == "1.0.0"
                    raw = result["raw_output"]
                    ref = baseline[record["image_sha256"]]
                    assert abs(raw["result"]["overall_quality"] - ref["overall_quality"]) <= 1e-5
                    assert result["score"] == round(min(max(ref["overall_quality"] / 10, 0), 1) * 100)
                    assert raw["weights_sha256"] == ready["weights_sha256"]
                    records.append({"assessment_id": record["id"], "sample": Path(record["image_path"]).name,
                                    "implementation": result["implementation"], "status": result["status"],
                                    "mock": result["mock"], "score": result["score"], "request_id": raw["request_id"]})
                assert len(records) == len(images)
                after = client.get(ready["health_url"]).json()["inference_count"]
                assert after - before == len(images), "fresh assess must run actual inference"
                run([agent_python, "-m", "iqagent", "inspect", records[0]["assessment_id"]], route + "-inspect", route_env)
                report["routes"][route] = {"status": "passed", "real_inferences": after - before, "assessments": records}
            audits = [json.loads(line) for line in (service / "service.jsonl").read_text().splitlines()]
            audit_ids = {entry["request_id"] for entry in audits if entry["status"] == "ok"}
            for route in report["routes"].values():
                assert all(entry["request_id"] in audit_ids for entry in route["assessments"])
            assert not list((service / "uploads").iterdir())
            report.update({"real_service_inferences": client.get(ready["health_url"]).json()["inference_count"],
                           "audit_correlated": True, "cache_hits": 0, "external_requests": 0, "tokens": 0,
                           "gpu_peak_allocated_bytes": max((r["cuda_peak_allocated_bytes"] or 0) for r in report["samples"]) if args.device.startswith("cuda") else None})
            report["cpu_model_process_peak_rss_kib"] = next(
                int(line.split()[1]) for line in Path(f"/proc/{ready['pid']}/status").read_text().splitlines()
                if line.startswith("VmHWM:")
            )
            report["first_request_rtt_ms"] = report["samples"][0]["rtt_ms"]
            report["subsequent_rtt_median_ms"] = statistics.median(r["rtt_ms"] for r in report["samples"][1:])
            report["subsequent_inference_median_ms"] = statistics.median(r["inference_ms"] for r in report["samples"][1:])
            report["status"] = "passed"
    finally:
        run([model_python, str(manager), "stop", "--state-dir", str(service)], "stop")
        report["temporary_service_stopped"] = True
        (work / "verification.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps({"status": report["status"], "samples": len(report["samples"]),
                      "real_inferences": report["real_service_inferences"], "private_results": str(work)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
