"""Run the original CLI, capturing its unrounded forward output for parity."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
from pathlib import Path
import runpy
import sys
import time
from unittest.mock import patch

import torch
from PIL import Image

from runtime import ROOT, offline_backbone_initialization, sha256


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--weights", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--device", default="cpu", choices=["cpu", "cuda:0"])
    parser.add_argument("images", nargs="+", type=Path)
    args = parser.parse_args()
    import models.UIQA as original_module

    torch.set_num_threads(4)
    original_class = original_module.UIQA_Model
    original_forward = original_class.forward
    original_load = torch.load
    records = []
    for image in args.images:
        captured = {}

        def forward(module, *inputs):
            if args.device.startswith("cuda"):
                torch.cuda.synchronize()
            captured["started"] = time.perf_counter()
            output = original_forward(module, *inputs)
            if args.device.startswith("cuda"):
                torch.cuda.synchronize()
            captured["raw_score"] = float(output.item())
            captured["forward_ms"] = (time.perf_counter() - captured["started"]) * 1000
            return output

        def device_load(*a, **kw):
            kw["map_location"] = args.device
            return original_load(*a, **kw)

        sys.argv = [str(ROOT / "test_single_image.py"),
                    "--model_path", str(args.weights.parent), "--trained_model_file", args.weights.name,
                    "--image_path", str(image.resolve()), "--resize", "512", "--crop_size", "480",
                    "--n_fragment", "15", "--salient_patch_dimension", "480", "--model", "UIQA"]
        stdout = io.StringIO()
        started = time.perf_counter()
        with offline_backbone_initialization(), patch.object(original_class, "forward", forward), \
                patch.object(torch, "load", device_load), contextlib.redirect_stdout(stdout):
            runpy.run_path(str(ROOT / "test_single_image.py"), run_name="__main__")
        with Image.open(image) as decoded:
            size = list(decoded.size)
        records.append({
            "sample": image.name, "image_path": str(image.resolve()), "dimensions": size,
            "image_sha256": sha256(image), "weights_sha256": sha256(args.weights),
            "raw_score": captured["raw_score"],
            "overall_quality": captured["raw_score"] * 10.0,
            "stdout": stdout.getvalue().strip(), "forward_ms": captured["forward_ms"],
            "whole_original_cli_ms": (time.perf_counter() - started) * 1000,
            "device": args.device, "seed": 2,
        })
        print(json.dumps({k: records[-1][k] for k in ["sample", "raw_score", "overall_quality", "forward_ms"]}), flush=True)
    args.output.write_text(json.dumps(records, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
