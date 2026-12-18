"""Single-process, single-inference-concurrency loopback model service."""
from __future__ import annotations

import argparse
from email import policy
from email.parser import BytesParser
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import secrets
import socket
import tempfile
import time
import warnings

from PIL import Image, UnidentifiedImageError

from runtime import MODEL_ID, VERSION, Predictor, sha256

MAX_UPLOAD = 20 * 1024 * 1024
MAX_PIXELS = 40_000_000
MIN_SIDE = 480
MAX_SIDE = 8192
FORMATS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "BMP": ".bmp", "TIFF": ".tiff"}
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class RequestError(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


def parse_upload(content_type: str, body: bytes) -> tuple[bytes, str, tuple[int, int]]:
    if "\r" in content_type or "\n" in content_type:
        raise RequestError(400, "invalid Content-Type")
    message = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + content_type.encode("ascii") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body
    )
    if message.get_content_type() != "multipart/form-data" or not message.is_multipart():
        raise RequestError(415, "expected multipart/form-data")
    parts = list(message.iter_parts())
    if len(parts) != 1 or parts[0].get_param("name", header="content-disposition") != "image":
        raise RequestError(400, "provide exactly one multipart field named image")
    if message.defects or parts[0].defects:
        raise RequestError(400, "malformed multipart body")
    payload = parts[0].get_payload(decode=True)
    if not payload:
        raise RequestError(400, "empty image")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(payload)) as image:
                width, height = image.size
                suffix = FORMATS.get(image.format)
                if suffix is None:
                    raise RequestError(415, "unsupported image format")
                if getattr(image, "n_frames", 1) != 1:
                    raise RequestError(422, "multi-frame images are unsupported")
                if min(width, height) < MIN_SIDE or max(width, height) > MAX_SIDE or width * height > MAX_PIXELS:
                    raise RequestError(422, "require short side >=480, long side <=8192 and pixels <=40000000")
                image.verify()
            # Force full decoding before inference, without modifying encoded bytes.
            with Image.open(io.BytesIO(payload)) as image:
                image.load()
    except RequestError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise RequestError(400, "invalid image") from None
    return payload, suffix, (width, height)


class Handler(BaseHTTPRequestHandler):
    server_version = "HighresIQA/1.0"

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, format, *args):
        # Never log request headers, tokens, filenames or user-supplied URLs.
        return

    def respond(self, status: int, result: dict):
        body = json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.close_connection = True

    def do_GET(self):
        if self.path != "/health":
            self.respond(404, {"error": "not found"})
            return
        predictor = self.server.predictor
        self.respond(200, {
            "status": "ok", "model": MODEL_ID, "version": VERSION,
            "weights_sha256": predictor.weights_sha256,
            "load_ms": predictor.load_ms, "inference_count": predictor.calls,
            "device": str(predictor.device), "model_load_count": 1,
        })

    def do_POST(self):
        if self.path != "/predict":
            self.respond(404, {"error": "not found"})
            return
        auth = self.headers.get("Authorization", "")
        if not hmac.compare_digest(auth.encode("utf-8"), ("Bearer " + self.server.token).encode("utf-8")):
            self.respond(401, {"error": "unauthorized"})
            return
        request_id = secrets.token_hex(8)
        started = time.perf_counter()
        try:
            if self.headers.get("Transfer-Encoding"):
                raise RequestError(411, "Content-Length is required")
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1:
                raise RequestError(411, "one Content-Length is required")
            try:
                length = int(lengths[0])
            except ValueError:
                raise RequestError(400, "invalid Content-Length") from None
            if length <= 0:
                raise RequestError(400, "empty upload")
            if length > MAX_UPLOAD:
                raise RequestError(413, "upload exceeds 20 MiB including multipart overhead")
            body = self.rfile.read(length)
            if len(body) != length:
                raise RequestError(400, "incomplete upload")
            payload, suffix, dimensions = parse_upload(self.headers.get("Content-Type", ""), body)
            with tempfile.TemporaryDirectory(prefix="request-", dir=self.server.upload_dir) as folder:
                image_path = Path(folder) / ("image" + suffix)
                image_path.write_bytes(payload)
                result = self.server.predictor.predict(image_path)
                result["image_sha256"] = sha256(image_path)
            result["request_id"] = request_id
            result["width"], result["height"] = dimensions
            result["server_total_ms"] = (time.perf_counter() - started) * 1000
            self.server.audit.write(json.dumps({
                "request_id": request_id, "image_sha256": result["image_sha256"],
                "inference_index": result["inference_index"], "status": "ok",
                "score": result["result"]["overall_quality"],
                "inference_ms": result["inference_ms"],
            }) + "\n")
            self.server.audit.flush()
            self.respond(200, result)
        except RequestError as error:
            self.respond(error.status, {"error": error.message, "request_id": request_id})
        except (socket.timeout, TimeoutError):
            self.respond(408, {"error": "upload timed out", "request_id": request_id})
        except Exception as error:
            self.server.audit.write(json.dumps({"request_id": request_id, "status": "failed", "error_type": type(error).__name__}) + "\n")
            self.server.audit.flush()
            self.respond(500, {"error": "model inference failed", "request_id": request_id})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    if args.device.startswith("cuda") and not os.environ.get("CUDA_VISIBLE_DEVICES"):
        parser.error("set CUDA_VISIBLE_DEVICES to the explicitly allocated physical GPU")
    os.umask(0o077)
    token = os.environ.get("HIGHRES_IQA_TOKEN", "")
    if len(token) < 32:
        parser.error("set HIGHRES_IQA_TOKEN to a random secret of at least 32 characters")
    args.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    predictor = Predictor(args.weights.resolve(strict=True), args.device, args.threads)
    with HTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.predictor, server.token = predictor, token
        server.upload_dir = args.state_dir / "uploads"
        server.upload_dir.mkdir(exist_ok=True, mode=0o700)
        with (args.state_dir / "service.jsonl").open("a", encoding="utf-8") as audit:
            server.audit = audit
            ready = {
                "pid": os.getpid(), "start_ticks": Path("/proc/self/stat").read_text().split()[21],
                "url": f"http://127.0.0.1:{server.server_port}/predict",
                "health_url": f"http://127.0.0.1:{server.server_port}/health",
                "weights_sha256": predictor.weights_sha256,
                "model": MODEL_ID, "version": VERSION, "device": str(predictor.device),
                "load_ms": predictor.load_ms,
            }
            temporary = args.state_dir / "ready.json.tmp"
            temporary.write_text(json.dumps(ready, indent=2) + "\n")
            temporary.replace(args.state_dir / "ready.json")
            print(json.dumps({"status": "ready", "pid": os.getpid(), "port": server.server_port}), flush=True)
            server.serve_forever(poll_interval=0.25)


if __name__ == "__main__":
    main()
