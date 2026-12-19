"""Run a private Flare API with repeatable per-image sampling for Qwen review."""

import argparse
import hashlib
import threading
from pathlib import Path

import torch
import uvicorn

from flare_agent.api.server import create_app


def create_reproducible_app(config):
    app = create_app(config)
    agent = app.state.agent
    qwen = app.state.config.qwen
    if qwen.backend != "transformers" or not qwen.local_dir or not Path(qwen.local_dir).is_dir():
        raise ValueError("A local Transformers Qwen checkpoint is required")
    qwen_device = torch.device(qwen.device_map)
    devices = [qwen_device.index or 0] if qwen_device.type == "cuda" else []
    run_original = agent.run
    lock = threading.Lock()

    def run_reproducibly(request):
        digest = hashlib.sha256()
        with Path(request.image_path).open("rb") as image:
            for chunk in iter(lambda: image.read(1024 * 1024), b""):
                digest.update(chunk)
        seed = int.from_bytes(digest.digest()[:8], "big")
        with lock:
            if request.run_qwen:
                # Lazy checkpoint loading may consume RNG state on the first request.
                agent.brain._ensure_transformers_loaded()
            with torch.random.fork_rng(devices=devices):
                torch.random.default_generator.manual_seed(seed)
                if devices:
                    with torch.cuda.device(devices[0]):
                        torch.cuda.manual_seed(seed)
                return run_original(request)

    agent.run = run_reproducibly
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    uvicorn.run(create_reproducible_app(args.config), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
