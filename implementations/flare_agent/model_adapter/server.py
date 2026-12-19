"""Accept IQAgent image uploads and call the original local Flare Agent API."""

import argparse
import base64
import io
import json
import logging
import os
import secrets
import tempfile
import time
from email import policy
from email.parser import BytesParser
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, UnidentifiedImageError


MAX_UPLOAD = 24 * 1024**2
MAX_PIXELS = 36_000_000
MAX_NATIVE_JSON = 16 * 1024**2
MAX_MASK = 8 * 1024**2
IMAGE_FORMATS = {"JPEG": ".jpg", "PNG": ".png"}
PREDICT_PATH = "/v1/skills/flare.segment"


def local_port(url):
    address = urlsplit(url)
    if (
        address.scheme != "http"
        or address.hostname != "127.0.0.1"
        or not address.port
        or address.username is not None
        or address.path not in ("", "/")
        or address.query
        or address.fragment
    ):
        raise ValueError("Expected a loopback base URL, http://127.0.0.1:PORT")
    return address.port


def native_json(port, path, *, timeout, payload=None):
    connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        if payload is None:
            connection.request("GET", path)
        else:
            connection.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Native service returned HTTP {response.status}")
        body = response.read(MAX_NATIVE_JSON + 1)
        if len(body) > MAX_NATIVE_JSON:
            raise RuntimeError("Native JSON response exceeds its size limit")
        result = json.loads(body)
        if not isinstance(result, dict):
            raise RuntimeError("Native service returned a non-object response")
        return result
    finally:
        connection.close()


class BadUpload(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class FlareHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def reply(self, status, data):
        body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/health":
            self.reply(404, {"error": "unknown route"})
            return
        try:
            api = native_json(self.server.native_port, "/health", timeout=3)
            worker = native_json(local_port(api["ufo_worker_url"]), "/health", timeout=3)
            if api.get("status") != "ok" or worker.get("status") != "ok":
                raise RuntimeError("Native health check failed")
        except (KeyError, ValueError, OSError, HTTPException, RuntimeError):
            self.reply(503, {"status": "unavailable"})
            return
        self.reply(200, {"status": "ok", "profile": self.server.profile})

    def do_POST(self):
        if self.path != "/predict":
            self.reply(404, {"error": "unknown route"})
            return
        authorization = self.headers.get("Authorization", "").encode("latin-1")
        if not secrets.compare_digest(authorization, self.server.authorization):
            self.reply(401, {"error": "invalid bearer token"})
            return
        try:
            image, suffix = self.read_image()
        except BadUpload as error:
            self.reply(error.status, {"error": str(error)})
            return
        except TimeoutError:
            self.reply(408, {"error": "upload timed out"})
            return

        try:
            data = self.predict(image, suffix)
        except TimeoutError:
            logging.warning("Native Flare request timed out")
            self.reply(504, {"error": "native inference timed out"})
        except (KeyError, ValueError, OSError, HTTPException, RuntimeError) as error:
            logging.error("Native Flare inference failed (%s)", type(error).__name__)
            self.reply(502, {"error": "native inference did not return a complete result"})
        else:
            self.reply(200, data)

    def read_image(self):
        if self.headers.get_content_type() != "multipart/form-data":
            raise BadUpload(415, "expected multipart/form-data")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError as error:
            raise BadUpload(411, "expected Content-Length") from error
        if length <= 0:
            raise BadUpload(400, "empty upload")
        if length > MAX_UPLOAD:
            raise BadUpload(413, "upload exceeds 24 MiB including multipart headers")
        body = self.rfile.read(length)
        if len(body) != length:
            raise BadUpload(400, "incomplete upload")
        content_type = str(self.headers["Content-Type"]).encode("ascii", errors="replace")
        message = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type + b"\r\n\r\n" + body
        )
        if not message.is_multipart() or message.defects:
            raise BadUpload(400, "invalid multipart upload")
        parts = list(message.iter_parts())
        if len(parts) != 1:
            raise BadUpload(400, "expected one image file field")
        part = parts[0]
        if part.get_content_disposition() != "form-data" or part.get_param(
            "name", header="content-disposition"
        ) != "image" or not part.get_filename():
            raise BadUpload(400, "expected file field image")
        image = part.get_payload(decode=True)
        if not image or part.defects:
            raise BadUpload(400, "invalid image file field")
        try:
            with Image.open(io.BytesIO(image)) as opened:
                suffix = IMAGE_FORMATS.get(opened.format)
                if suffix is None:
                    raise BadUpload(415, "expected a JPEG or PNG image")
                if opened.width * opened.height > MAX_PIXELS:
                    raise BadUpload(413, "image exceeds 36 megapixels")
                opened.verify()
            with Image.open(io.BytesIO(image)) as opened:
                opened.load()
        except Image.DecompressionBombError as error:
            raise BadUpload(413, "image exceeds the pixel limit") from error
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as error:
            raise BadUpload(422, "image did not decode") from error
        return image, suffix

    def predict(self, image, suffix):
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="flare-") as scratch:
            root = Path(scratch).resolve(strict=True)
            path = root / ("input" + suffix)
            path.write_bytes(image)
            result = native_json(
                self.server.native_port,
                PREDICT_PATH,
                timeout=900,
                payload={
                    "image_path": str(path),
                    "output_dir": str(root / "output"),
                    "ufo_profile": self.server.profile,
                },
            )
            if result.get("status") != "ok" or not result.get("final_mask_path"):
                raise RuntimeError("Flare Agent did not generate a final mask")
            mask = Path(result["final_mask_path"]).resolve(strict=True)
            if not mask.is_relative_to(root / "output"):
                raise RuntimeError("Native mask is outside the request directory")
            with mask.open("rb") as source:
                mask_png = source.read(MAX_MASK + 1)
            if len(mask_png) > MAX_MASK or not mask_png.startswith(b"\x89PNG\r\n\x1a\n"):
                raise RuntimeError("Native mask is not a PNG within the size limit")

        comparisons = result.get("comparisons") or []
        reviews = result.get("reviews") or []
        last_review = (comparisons or reviews or [{}])[-1]
        logging.info("Flare native run %s took %.3f seconds", result["run_id"], time.monotonic() - started)
        return {
            "run_id": result["run_id"],
            "status": result["status"],
            "target_profile": self.server.profile,
            "coarse_bbox": (result.get("coarse") or {}).get("bbox"),
            "final_mask_png_base64": base64.b64encode(mask_png).decode("ascii"),
            "final_decision": result.get("final_decision"),
            "review_reason": last_review.get("reason"),
            "review_count": len(reviews),
            "comparison_count": len(comparisons),
            "refinement_count": len(result.get("refinements") or []),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native-url", required=True)
    parser.add_argument("--profile", default="petal_flare")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    try:
        native_port = local_port(args.native_url)
    except ValueError as error:
        parser.error(str(error))
    token = os.environ.get("FLARE_AGENT_TOKEN", "")
    if len(token) < 32 or not token.isascii() or not token.isalnum():
        parser.error("set FLARE_AGENT_TOKEN to at least 32 random alphanumeric characters")

    logging.basicConfig(level=logging.INFO)
    with HTTPServer(("127.0.0.1", args.port), FlareHandler) as server:
        server.native_port = native_port
        server.profile = args.profile
        server.authorization = ("Bearer " + token).encode("ascii")
        print(f"http://127.0.0.1:{server.server_port}/predict", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
