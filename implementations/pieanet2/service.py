"""Loopback HTTP adapter for the original P-IEANet2 IID-v1 inference path."""

from __future__ import annotations

import base64
import gzip
import io
import logging
import os
import secrets
import sys
import tempfile
import time
import warnings
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock

import numpy as np
import torch
from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from PIL import Image, UnidentifiedImageError

MAX_UPLOAD = 20 * 1024 * 1024
MAX_PIXELS = 25_000_000
FORMATS = {"JPEG", "PNG", "WEBP", "BMP", "TIFF"}
LOG = logging.getLogger("uvicorn.error")
PREDICTION_LOCK = Lock()


def encode_array(array):
    data = io.BytesIO()
    np.save(data, array, allow_pickle=False)
    return base64.b64encode(gzip.compress(data.getvalue(), mtime=0)).decode("ascii")


class Pipeline:
    def __init__(self, root, gpu):
        sys.path.insert(0, str(root / "deps"))
        sys.path.insert(0, str(root / "AAAI2027_AM_IEA50K_Inference_Supplement"))
        os.environ.update(
            YOLO_CONFIG_DIR=str(root / "config"),
            YOLO_OFFLINE="true",
            YOLO_AUTOINSTALL="false",
            TORCH_HOME=str(root / "torch"),
        )
        from infer import DEFAULT_WEIGHT, canonical_rgb, infer_one, load_model
        from iid_zep_source.zone_partition import FastSAMZonePartitioner
        import iid_zep_source.iid_v1_local  # Adds the bundled IID modules to sys.path.
        from intrinsic.pipeline import load_models, run_gray_pipeline
        from chrislib.general import uninvert

        self.canonical_rgb = canonical_rgb
        self.infer_one = infer_one
        self.run_gray_pipeline = run_gray_pipeline
        self.uninvert = uninvert
        self.device = torch.device("cuda", gpu)
        torch.cuda.set_device(self.device)
        self.iid_models = load_models([str(root / "final_weights.pt")], stage=1, device=str(self.device))
        self.zep = FastSAMZonePartitioner(root / "FastSAM-s.pt", device=str(gpu))
        self.model = load_model(DEFAULT_WEIGHT, self.device)

    def predict(self, image_path, directory):
        # Match run.py and iid_v1_local.py, while reusing the loaded networks.
        np.random.seed(42)
        torch.manual_seed(42)
        rgb = self.canonical_rgb(image_path)
        intrinsic = self.run_gray_pipeline(
            self.iid_models, rgb, resize_conf=None, base_size=384,
            maintain_size=True, linear=False, device=str(self.device),
        )
        albedo = intrinsic["gry_alb"].astype(np.float32)
        shading = self.uninvert(intrinsic["gry_shd"]).astype(np.float32)[..., None]
        zep = self.zep(np.rint(rgb * 255).astype(np.uint8))
        masks = zep["optimized_masks"]
        if not np.allclose(masks.sum(axis=0), 1) or not (
            np.isfinite(albedo).all() and np.isfinite(shading).all()
        ):
            raise RuntimeError("Invalid IID or ZEP output")
        iid_path, zep_path = directory / "iid.npz", directory / "zep.npz"
        np.savez_compressed(iid_path, A=albedo, S=shading)
        np.savez_compressed(zep_path, optimized_masks=masks)
        self.infer_one(self.model, self.device, image_path, iid_path, zep_path, directory)
        residual = np.load(directory / "residual.npy", allow_pickle=False)
        if not np.isfinite(residual).all():
            raise RuntimeError("Non-finite exposure residual")
        return {
            "encoding": "base64+gzip+npy",
            "residual_rgb": encode_array(residual),
            "residual_shape": list(residual.shape),
            "residual_rgb_mean": float(residual.mean(dtype=np.float64)),
            "zep_optimized_masks": encode_array(masks),
            "zep_zone_order": ["shadow", "mid_tone", "highlight"],
            "zep_zone_pixel_counts": masks.sum(axis=(1, 2)).tolist(),
        }


@asynccontextmanager
async def lifespan(app):
    token = os.environ["PIEANET2_TOKEN"]
    if not token or not token.isascii():
        raise ValueError("PIEANET2_TOKEN must be a nonempty ASCII token")
    started = time.monotonic()
    app.state.token = token
    app.state.pipeline = Pipeline(
        Path(os.environ["PIEANET2_ROOT"]).resolve(),
        int(os.environ["PIEANET2_GPU"]),
    )
    LOG.info("P-IEANet2 loaded in %.3f s", time.monotonic() - started)
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def check_request(request: Request, call_next):
    if request.method == "POST" and request.url.path == "/predict":
        authorization = request.headers.get("authorization", "")
        if not secrets.compare_digest(
            authorization.encode("utf-8"), ("Bearer " + request.app.state.token).encode("ascii")
        ):
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
        length = request.headers.get("content-length", "")
        if not length.isascii() or not length.isdecimal() or len(length) > 12:
            return JSONResponse({"detail": "Content-Length required"}, status_code=411)
        if int(length) > MAX_UPLOAD + 64 * 1024:
            return JSONResponse({"detail": "Upload too large"}, status_code=413)
    return await call_next(request)


@app.get("/health")
def health():
    return {"status": "ok", "model": "pieanet2", "version": "k8-j2-iid-v1"}


def verify_image(path):
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(path) as image:
            if image.format not in FORMATS or image.width * image.height > MAX_PIXELS:
                raise ValueError("Unsupported format or image size")
            image.verify()
        with Image.open(path) as image:
            image.load()


@app.post("/predict")
def predict(request: Request, image: UploadFile = File(...)):
    if not PREDICTION_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=503, detail="Model busy")
    try:
        payload = image.file.read(MAX_UPLOAD + 1)
        if len(payload) > MAX_UPLOAD:
            raise HTTPException(status_code=413, detail="Image too large")
        with tempfile.TemporaryDirectory(prefix="pieanet2-request-") as tmp:
            directory = Path(tmp)
            image_path = directory / "input"
            image_path.write_bytes(payload)
            try:
                verify_image(image_path)
            except (ValueError, UnidentifiedImageError, OSError, SyntaxError,
                    Image.DecompressionBombError, Image.DecompressionBombWarning):
                raise HTTPException(status_code=422, detail="Invalid or unsupported image")
            started = time.monotonic()
            try:
                result = request.app.state.pipeline.predict(image_path, directory)
            except Exception:
                LOG.exception("P-IEANet2 inference failed")
                raise HTTPException(status_code=500, detail="P-IEANet2 inference failed")
            device = request.app.state.pipeline.device
            LOG.info(
                "P-IEANet2 inference completed in %.3f s, PyTorch peak allocated=%d MiB reserved=%d MiB",
                time.monotonic() - started,
                torch.cuda.max_memory_allocated(device) // (1024 * 1024),
                torch.cuda.max_memory_reserved(device) // (1024 * 1024),
            )
            return result
    finally:
        PREDICTION_LOCK.release()
