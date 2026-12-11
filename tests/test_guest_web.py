import httpx

from iqagent.web.guests import GuestWorkspaces
from iqagent.web.server import WebApp, make_handler


def test_separate_guest_workspaces(hub, images, serve_http):
    app = WebApp(offline=True, hub=hub)
    base = serve_http(make_handler(app, guests=GuestWorkspaces(app, "test-invitation")))
    with httpx.Client(base_url=base) as first, httpx.Client(base_url=base) as second:
        for visitor in (first, second):
            assert "邀请码" in visitor.get("/").text
            assert "邀请码无效" in visitor.get("/?invite=incorrect").text
            assert visitor.get("/api/info").status_code == 403
            assert visitor.get("/?invite=test-invitation", follow_redirects=True).status_code == 200
            assert visitor.get("/api/settings").status_code == 403
            assert visitor.post("/api/mount", json={}).status_code == 403
        path = first.post("/api/upload", content=images["dark"].read_bytes()).json()["path"]
        assert first.get("/api/image", params={"path": path}).status_code == 200
        assert second.get("/api/image", params={"path": path}).status_code == 403
        first.post("/api/chat", json={"message": f"评估画质\n[已上传图片: {path}]"}).raise_for_status()
        assert first.get("/api/runs").json()["runs"]
        assert second.get("/api/runs").json()["runs"] == []
