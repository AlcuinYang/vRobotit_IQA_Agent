"""Browser-scoped guest workspaces for the shared web listener."""
import hashlib
import io
import re
import secrets
import threading
import weakref
from collections import OrderedDict
from dataclasses import replace
from http.cookies import SimpleCookie
from pathlib import Path

from PIL import Image

from ..hub import Hub


class GuestHub(Hub):
    def resolve_path(self, path: str) -> Path:
        resolved = super().resolve_path(path)
        uploads = self.settings.uploads_dir.resolve()
        reports = self.settings.reports_dir.resolve()
        if resolved != uploads and uploads not in resolved.parents and reports not in resolved.parents:
            raise PermissionError("访客只能访问本浏览器上传的图片和生成的报告")
        return resolved


def validate_upload(body):
    with Image.open(io.BytesIO(body)) as image:
        if image.format not in {"JPEG", "PNG", "WEBP", "TIFF", "BMP"}:
            raise ValueError("仅支持 JPEG、PNG、WebP、TIFF、BMP 图片")
        if image.width * image.height > 50_000_000:
            raise ValueError("图片超过 5000 万像素")
        image.verify()
        return {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "TIFF": ".tif", "BMP": ".bmp"}[image.format]


class GuestWorkspaces:
    def __init__(self, app, invite, extra_invites=()):
        self.base = app
        self.invite = invite
        self.invites = tuple(code.encode() for code in (invite, *extra_invites) if code)
        self.root = app.hub.settings.data_dir / "guests"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.live = weakref.WeakValueDictionary()
        self.recent = OrderedDict()
        self.lock = threading.Lock()

    def accepts_invite(self, code):
        supplied = code.encode()
        return any(secrets.compare_digest(supplied, valid) for valid in self.invites)

    def identify(self, cookies):
        jar = SimpleCookie()
        jar.load(cookies)
        field = jar.get("iqagent_guest")
        if field and re.fullmatch("[a-f0-9]{64}", field.value):
            directory = self.directory(field.value)
            if directory.is_dir():
                return directory
        return None

    def directory(self, token):
        return self.root / hashlib.sha256(token.encode()).hexdigest()

    def issue(self):
        token = secrets.token_hex(32)
        self.directory(token).mkdir(mode=0o700)
        return token

    def app_for(self, directory):
        from .server import WebApp

        with self.lock:
            app = self.live.get(directory)
            if app is None:
                settings = replace(self.base.hub.settings, data_dir=directory, workspace=directory / "uploads")
                app = WebApp(self.base.offline_forced, GuestHub(settings))
                self.live[directory] = app
            self.recent[directory] = app
            self.recent.move_to_end(directory)
            if len(self.recent) > 32:
                self.recent.popitem(last=False)
            return app
