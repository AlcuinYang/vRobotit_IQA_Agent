"""Start/stop only this integration's own service; keep secrets in environment."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

SERVER = Path(__file__).resolve().with_name("server.py")


def owned_process(ready: dict, state_dir: Path) -> bool:
    try:
        proc = Path("/proc") / str(int(ready["pid"]))
        if proc.stat().st_uid != os.getuid():
            return False
        fields = (proc / "stat").read_text().split()
        if fields[2] == "Z" or fields[21] != str(ready["start_ticks"]):
            return False
        args = (proc / "cmdline").read_bytes().split(b"\0")
        return str(SERVER).encode() in args and str(state_dir).encode() in args
    except (OSError, KeyError, ValueError):
        return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["start", "stop", "status"])
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--weights", type=Path)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    os.umask(0o077)
    state = args.state_dir.expanduser().resolve()
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    ready_file = state / "ready.json"
    ready = json.loads(ready_file.read_text()) if ready_file.exists() else {}
    running = owned_process(ready, state)
    if args.action == "status":
        print(json.dumps({"running": running, "pid": ready.get("pid") if running else None}))
        return 0 if running else 1
    if args.action == "stop":
        if running:
            os.kill(ready["pid"], signal.SIGTERM)
            deadline = time.monotonic() + 30
            while owned_process(ready, state) and time.monotonic() < deadline:
                time.sleep(0.2)
            if owned_process(ready, state):
                raise RuntimeError("own service did not stop; no other process was signalled")
        print(json.dumps({"status": "stopped", "was_running": running}))
        return 0
    if running:
        raise RuntimeError("service already running in this state directory")
    if not args.weights or not args.weights.is_file():
        parser.error("start requires --weights pointing to the complete checkpoint")
    if args.device.startswith("cuda") and not os.environ.get("CUDA_VISIBLE_DEVICES"):
        parser.error("set CUDA_VISIBLE_DEVICES to the explicitly allocated physical GPU")
    if len(os.environ.get("HIGHRES_IQA_TOKEN", "")) < 32:
        parser.error("set a random HIGHRES_IQA_TOKEN (at least 32 characters) in your environment")
    if ready_file.exists():
        ready_file.unlink()
    command = [sys.executable, str(SERVER), "--state-dir", str(state),
               "--weights", str(args.weights.resolve()), "--device", args.device, "--port", str(args.port)]
    env = os.environ.copy()
    env["OMP_NUM_THREADS"] = "4"
    env["MKL_NUM_THREADS"] = "4"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if args.device == "cpu":
        env["CUDA_VISIBLE_DEVICES"] = ""
    with (state / "server.log").open("ab") as log:
        process = subprocess.Popen(command, stdout=log, stderr=log, env=env, start_new_session=True)
    deadline = time.monotonic() + 120
    try:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError("service failed to start; inspect the private server.log")
            if ready_file.exists():
                record = json.loads(ready_file.read_text())
                if record["pid"] == process.pid and owned_process(record, state):
                    print(json.dumps({"status": "ready", "pid": process.pid, "url": record["url"]}))
                    return 0
            time.sleep(0.2)
        raise RuntimeError("service startup timed out")
    except BaseException:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=30)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
