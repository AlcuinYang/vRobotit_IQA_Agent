"""Thin bridge to the existing single-image inference functions."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import math
from pathlib import Path
import sys
import time
from unittest.mock import patch

import torch
import torchvision.models

MODEL_ID = "highres-iqa"
VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def offline_backbone_initialization():
    """The complete checkpoint strictly replaces ALL backbone parameters.

    Avoid downloading unused initialization weights; keep the original architecture.
    This context must only be used when followed by strict checkpoint loading.
    """
    original = torchvision.models.swin_t

    def construct(*args, **kwargs):
        kwargs["weights"] = None
        return original(*args, **kwargs)

    with patch.object(torchvision.models, "swin_t", construct):
        yield


class Predictor:
    def __init__(self, weights: Path, device: str = "cpu", threads: int = 4):
        from overall_iqa.overall_iqa_eval import overall_iqa_eval_init, eval_sbj_img_quality

        torch.set_num_threads(threads)
        torch.backends.cudnn.deterministic = True
        torch.backends.cudnn.benchmark = False
        self.device = torch.device(device)
        if self.device.type not in ("cpu", "cuda"):
            raise ValueError("device must be cpu or an explicitly allocated CUDA device")
        self.weights_sha256 = sha256(weights)
        started = time.perf_counter()
        # The old initializer's default pretrained_path overrides model_path.
        # Pass None explicitly to use the requested complete checkpoint.
        devices = [self.device.index or 0] if self.device.type == "cuda" else []
        with torch.random.fork_rng(devices=devices):
            torch.manual_seed(2)
            with offline_backbone_initialization():
                self.model = overall_iqa_eval_init(
                    model_path=str(weights), pretrained_path=None, device=self.device
                )
            # The original CLI seeds BEFORE constructing the model. Construction
            # advances the CPU RNG before fragment sampling, even after weights
            # are replaced. Preserve precisely that post-construction state.
            self.sampling_rng_state = torch.get_rng_state().clone()
        if self.device.type == "cuda":
            torch.cuda.synchronize(self.device)
        self.load_ms = (time.perf_counter() - started) * 1000
        self.evaluate = eval_sbj_img_quality
        self.calls = 0

    def predict(self, image_path: Path) -> dict:
        devices = [self.device.index or 0] if self.device.type == "cuda" else []
        if self.device.type == "cuda":
            torch.cuda.synchronize(self.device)
            torch.cuda.reset_peak_memory_stats(self.device)
        started = time.perf_counter()
        # Match the original single-image CLI's post-construction RNG state.
        # Grid-fragment sampling uses torch.randint even in evaluation mode.
        with torch.random.fork_rng(devices=devices):
            torch.set_rng_state(self.sampling_rng_state)
            result, locations, advice = self.evaluate(
                image_path=str(image_path), model=self.model,
                resize=512, crop_size=480, n_fragment=15,
                salient_patch_dimension=480, device=self.device, threshold=None,
            )
        if self.device.type == "cuda":
            torch.cuda.synchronize(self.device)
        elapsed_ms = (time.perf_counter() - started) * 1000
        value = float(result["overall_quality"])
        if not math.isfinite(value):
            raise ValueError("model returned a non-finite score")
        self.calls += 1
        return {
            "model": MODEL_ID, "version": VERSION,
            "weights_sha256": self.weights_sha256,
            "result": result, "locations": locations,
            "explanation": advice,
            "explanation_kind": "original_numeric_score_statement",
            "device": str(self.device), "seed": 2,
            "inference_ms": elapsed_ms, "inference_index": self.calls,
            "cuda_peak_allocated_bytes": (
                torch.cuda.max_memory_allocated(self.device)
                if self.device.type == "cuda" else None
            ),
            "external_requests": 0, "tokens": 0, "cache_hit": False,
        }
