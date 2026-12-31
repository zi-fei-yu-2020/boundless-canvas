"""自动配置、墨行媒体任务与首帧授权。所有供应商请求使用内存响应。"""
import base64
import json
import threading
from urllib.parse import urlsplit

import pytest

from test_gateway import finished, post, submit, until, world as world
from test_admin_directory import directory, supplier
from test_board_graph import project
from test_boards import image_card, new_board, upload
from test_board_shots import shot
from test_providers import Provider, Reply, KEY, SITE, SETTINGS, generate
from test_screenplay import act, preview, wait, ok
from test_suppliers import editor
import channels
import model_routes
import providers

MX = "https://www.moxing.pro"


class Media(Provider):
    def __init__(self, blocked=False, refused=False):
        super().__init__()
        self.polls = []
        self.ready = threading.Event()
        self.refused = refused
        if not blocked:
            self.ready.set()

    def __call__(self, req, timeout=60):
        url = req.full_url
        if url.endswith("/capabilities") or url.endswith("/api/v1/models"):
            return Reply(404, {"error": "not found"})
        if url.endswith("/models"):
            assert req.get_method() == "GET" and url == MX + "/v1/models"
            return Reply(200, {"data": [{"id": mid} for mid in (
                "MiniMax-H3", "minimax-h3-std", "minimax-h3-turbo", "MiniMax-M3", "wan2.7-image")]})
        if url.endswith("/media/generations"):
            assert req.get_header("Authorization") == "Bearer " + KEY
            self.orders.append((url, json.loads(req.data)))
            if self.refused:
                return Reply(404, {"error": "unknown model"})
            return Reply(202, {"task_id": "media-1", "status": "queued"})
        if url.endswith("/media/tasks/media-1"):
            assert req.get_method() == "GET"
            self.polls.append(url)
            assert self.ready.wait(8)
            if len(self.polls) == 1:
                return Reply(200, {"status": "running", "progress": 50})
            if self.orders[0][1]["model"] == "MiniMax-H3":
                return Reply(200, {"task": {"status": "succeeded", "content": {"url": SITE + "/clip.mp4"}}})
            return Reply(200, {"status": "succeeded", "result": {"urls": [SITE + "/clip.mp4"]}})
        return super().__call__(req, timeout)


@pytest.mark.parametrize("address", [MX, MX + "/", MX + "/v1", MX + "/v1/", MX + "/v1/v1/"])
def test_normalized_endpoint(address):
    assert channels.clean_url(address) == MX
    assert channels.clean_url(SITE + "/proxy/v1/v1") == SITE + "/proxy"


@pytest.mark.parametrize("url, model, category, protocol, auth", [
    (MX, "MiniMax-H3", "video", "media-task", "bearer"),
    (MX, "minimax-h3-std", "video", "media-task", "bearer"),
    (MX, "MiniMax-M3", "text", "chat", "bearer"),
    (SITE, "minimax-h3-time", "video", "videos-json", "bearer"),
    (SITE, "gpt-image-2.6", "image", "images-multi", "bearer"),
    (SITE, "grok-imagine-video-1.5", "video", "videos-json", "bearer"),
    (SITE, "deepseek-chat", "text", "chat", "bearer"),
    ("https://api.x.ai", "grok-imagine-video", "video", "grok", "bearer"),
    ("https://api.anthropic.com", "claude-sonnet-4", "text", "messages", "x-api-key"),
    ("https://generativelanguage.googleapis.com", "gemini-3-pro-image-preview", "image", "gemini", "x-goog-api-key"),
    ("https://ark.cn-beijing.volces.com/api/v3", "doubao-seedance-2", "video", "seedance", "bearer"),
    (channels.FAST_SITE, "minimax-h3-time", "video", "fastai-video", "bearer"),
])
def test_automatic_protocol(url, model, category, protocol, auth):
    row = providers.prepare({}, dict(base_url=url, model=model, api_key=KEY))
    assert (row["category"], row["protocol"], row["auth"]) == (category, protocol, auth)


def test_metadata_and_fallback():
    for endpoint in ("/v1/images/generations", "/v1/images/edits"):
        assert model_routes.route(SITE, "gpt-image-2", meta={"endpoint": endpoint})["protocol"] == "images-multi"
    assert model_routes.route(SITE, "custom", meta={"endpoint": "/v1/media/generations"})["protocol"] == "media-task"
    assert model_routes.route(SITE, "custom", meta={"output_modalities": ["image"]})["category"] == "image"
    assert model_routes.route(SITE, "unknown")["category"] == ""
    row = providers.prepare({}, dict(category="video", base_url=MX, model="MiniMax-H3", name="手动",
                                     api_key=KEY, protocol="videos-json", auth="x-api-key"))
    assert not row["automatic"] and row["protocol"] == "videos-json" and row["auth"] == "x-api-key"


@pytest.mark.parametrize("available", [True, False])
def test_split_video_directory_preserves_full_model_id(available):
    mid = "grok/grok-imagine-video-1.5"

    def reply(req, timeout):
        assert req.get_method() == "GET"
        if req.full_url == SITE + "/v1/models":
            return Reply(200, dict(first_id="a", last_id="b", has_more=False, data=[{"id": "gpt-4.1"}]))
        if available and req.full_url == SITE + "/v1/models?kind=video":
            return Reply(200, {"data": [{"id": mid, "kind": "video", "supported_endpoint_types": ["openai-video"]}]})
        return Reply(404, {})

    http = channels.Http(reply)
    models = {m["id"]: m for m in providers.discover((SITE, KEY), http)["models"]}
    assert "gpt-4.1" in models and (mid in models) == available
    if available:
        assert models[mid]["protocol"] == "videos-json" and "1080p" in models[mid]["sizes"]
    row = providers.prepare({}, dict(base_url=SITE, model=mid, api_key=KEY))
    assert channels.probe(row, http)["catalog"] == ("matched" if available else "unlisted")


def test_auto_supplier_access_and_directory(world):
    w = world(stock=False)
    admin, user = w.client("管理员"), w.client("小明")
    gate = Media()
    w.studio.http = w.studio.personal_http = gate.http()
    base = "/api/admin/suppliers/"
    ok(admin.post(base + "save", json=dict(base_url=MX + "/v1/", api_key=KEY)))
    s, = directory(admin)["suppliers"]
    assert s["name"] == "moxing.pro" and s["base_url"] == MX
    body = dict(supplier_id=s["id"], supplier_revision=s["revision"])
    assert user.post(base + "discover", json=body).status_code == 403
    assert user.post("/api/my-config/suppliers/discover", json=body).status_code == 403
    ok(admin.post(SETTINGS, json={"allow_personal": True}))
    assert user.post("/api/my-config/suppliers/discover", json=body).status_code == 409
    models = ok(admin.post(base + "discover", json={**body, "base_url": SITE}))["models"]
    assert KEY not in str(models) and not gate.orders
    assert [m["category"] for m in models] == ["video", "video", "video", "text", "image"]
    assert models[0]["protocol"] == "media-task"
    assert admin.post(base + "discover", json={**body, "supplier_revision": "old"}).status_code == 409
    for mid in ("MiniMax-M3", "wan2.7-image"):
        ok(admin.post("/api/admin/directory/save", json={**body, "model": mid}))
    for model in directory(admin)["models"]:
        assert generate(admin, model).status_code == 200


def test_personal_automatic_and_restart(world):
    w = world(stock=False)
    admin, user = w.client("管理员"), w.client("小明")
    ok(admin.post(SETTINGS, json={"allow_personal": True}))
    w.studio.personal_http = Media().http()
    base = "/api/my-config/suppliers/"
    ok(user.post(base + "save", json=dict(base_url=MX, api_key=KEY)))
    s, = editor(user)["suppliers"]
    body = dict(supplier_id=s["id"], supplier_revision=s["revision"])
    result = ok(user.post(base + "discover", json=body))
    assert result["models"][0]["protocol"] == "media-task"
    ok(user.post("/api/my-config/connections/save", json={**body, "model": "MiniMax-H3"}))
    m, = editor(user)["models"]
    assert m["automatic"] and m["protocol"] == "media-task"
    jid = submit(user, channel=m["id"])
    finished(user, jid)
    assert m["inspection"]["state"] == "identified"
    after, = editor(user)["models"]
    assert after["inspection"]["state"] == "verified"
    assert {**after, "inspection": m["inspection"]} == m
    w.studio.stop()
    again = world(stock=False, users=w.users)
    assert editor(again.client("小明"))["models"] == [after]


def configured(w, gate, mid):
    w.studio.http = gate.http()
    admin = w.client("管理员")
    s = supplier(admin, url=MX + "/v1")
    return ok(admin.post("/api/admin/directory/save", json=dict(
        supplier_id=s["id"], supplier_revision=s["revision"], model=mid, protocol="auto")))


def test_media_inline_and_resume(world, tmp_path):
    w = world(stock=False)
    gate = Media()
    row = configured(w, gate, "MiniMax-H3")
    c = w.client("小明")
    assert post(c, channel=row["id"], seconds=2).status_code == 400
    jid = submit(c, channel=row["id"], seconds=5, resolution="768p")
    finished(c, jid)
    (url, body), = gate.orders
    assert url == MX + "/v1/media/generations" and body["resolution"] == "768P"
    assert body["duration"] == 5 and body["content"][0]["role"] == "first_frame"
    first = body["content"][0]["image_url"]["url"]
    assert base64.b64decode(first.split(",")[1]) == w.studio.image_path(w.studio.jobs[jid]).read_bytes()
    out = tmp_path / "again.mp4"
    channels.run(w.studio.channels.get(row["id"]), dict(task="media-1", timeout=5, stop=lambda: False),
                 out, lambda *args: None, lambda _: None, gate.http())
    assert len(gate.orders) == 1 and gate.polls == [MX + "/v1/media/tasks/media-1"] * 3
    assert out.read_bytes() == gate.video
    assert gate.keys[SITE + "/clip.mp4"] is None


def test_media_temporary_frame(world):
    w = world(stock=False)
    gate = Media(blocked=True)
    row = configured(w, gate, "minimax-h3-turbo")
    c = w.client("小明")
    assert post(c, channel=row["id"]).status_code == 400
    c.headers["Origin"] = "https://wrong.example"
    assert post(c, channel=row["id"]).status_code == 400
    assert not gate.orders
    c.headers["Origin"] = "https://canvas.example"
    c.headers["Host"] = "canvas.example"
    jid = submit(c, channel=row["id"], seconds="2")
    try:
        until(lambda: gate.polls)
        body = gate.orders[0][1]
        assert body["ratio"] == "adaptive" and body["resolution"] == "720p"
        url = body["content"][0]["image_url"]["url"]
        assert url.startswith("https://canvas.example/api/media-frame/")
        path = urlsplit(url).path
        public = w.client()
        resp = public.get(path)
        assert resp.status_code == 200 and resp.headers["cache-control"] == "no-store"
        assert resp.content == w.studio.image_path(w.studio.jobs[jid]).read_bytes()
        assert public.head(path).status_code == 200
        assert public.get(path[:-5] + "zz.jpg").status_code == 404
        assert path not in c.get("/api/state").text
        assert path not in (w.settings.data / "jobs" / (jid + ".json")).read_text(encoding="utf8")
    finally:
        gate.ready.set()
    finished(c, jid)
    assert public.get(path).status_code == 404


def test_media_batch(world):
    w = world(stock=False)
    w.settings.public_url = "https://canvas.example"
    gate = Media()
    model = configured(w, gate, "minimax-h3-std")
    c = w.client("小明")
    path = "/api/boards/" + new_board(c)
    ok(c.post(path, json=project([image_card(upload(c)["id"])], shots=[
        shot("shot01", action="雾散", image="aaaaaa01", images=["aaaaaa01"])])))
    p = preview(c, path, "video", model, ["shot01"])
    act(c, path, "confirm", p)
    wait(c, path, p, ["done"])
    assert len(gate.orders) == 1


def test_media_reject_no_paid_retry(world):
    w = world(stock=False)
    gate = Media(refused=True)
    row = configured(w, gate, "MiniMax-H3")
    c = w.client("小明")
    result = finished(c, submit(c, channel=row["id"]), "failed")
    assert "未找到媒体模型" in result["error"] and len(gate.orders) == 1 and not gate.polls



def test_discovery_reuses_detected_auth_and_ignores_provider_urls(world):
    w = world(stock=False)
    admin = w.client("管理员")
    s = supplier(admin, url=SITE + "/proxy/v1/")
    headers = []

    def respond(req, timeout):
        assert req.get_method() == "GET"
        if "/api/v1/" in req.full_url:      # 顺带问一下是不是视频网关或任务式站点
            return Reply(404, {"error": "not found"})
        assert req.full_url == SITE + "/proxy/v1/models"
        headers.append(req.header_items())
        if req.get_header("Authorization"):
            return Reply(401, {"error": "API key required"})
        assert req.get_header("X-api-key") == KEY
        return Reply(200, {"data": [{"id": "custom", "endpoint": "https://unused.example/v1/responses"},
                                    {"id": KEY, "type": "text"}]})

    w.studio.http = channels.Http(respond)
    result = ok(admin.post("/api/admin/suppliers/discover", json=dict(
        supplier_id=s["id"], supplier_revision=s["revision"])))
    assert len(headers) == 2
    assert result["models"] == [dict(id="custom", category="text", protocol="responses", auth="x-api-key", tools="")]


def test_fastai_merges_catalogs_and_google_short_names():
    calls = []

    def respond(req, timeout):
        assert req.get_method() == "GET"
        if req.full_url.endswith("/capabilities"):
            return Reply(404, {"error": "not found"})
        calls.append(req.full_url)
        if req.full_url == channels.FAST_VIDEO + "/api/v1/models":
            return Reply(200, {"data": [{"id": "minimax-h3-time", "modes": ["image_to_video"]}]})
        if req.full_url == channels.FAST_SITE + "/v1/models":
            return Reply(200, {"data": [{"id": "gpt-4.1"}]})
        assert req.full_url == "https://generativelanguage.googleapis.com/v1beta/models"
        assert req.get_header("X-goog-api-key") == KEY
        return Reply(200, {"models": [{"name": "models/gemini-3-pro-image-preview"}]})

    http = channels.Http(respond)
    models = providers.discover((channels.FAST_SITE, KEY), http)["models"]
    assert [m["protocol"] for m in models] == ["chat", "fastai-video"]
    google, = providers.discover(("https://generativelanguage.googleapis.com", KEY), http)["models"]
    assert google == dict(category="image", protocol="gemini", id="gemini-3-pro-image-preview", auth="x-goog-api-key", tools="")
    assert len(calls) == 3


def test_media_primary_url_and_failure():
    import video_protocols as video

    data = {"status": "succeeded", "result": {"primary_url": SITE + "/ok.mp4", "urls": [SITE + "/backup.mp4"]}}
    assert video.normalize("media-task", data)["video_url"] == SITE + "/ok.mp4"
    assert video.normalize("media-task", {"task": {"status": "failed"}})["status"] == "failed"


def test_manual_model_when_directory_offline(world):
    w = world(stock=False)
    admin = w.client("管理员")
    s = supplier(admin, url=SITE)
    body = dict(supplier_id=s["id"], supplier_revision=s["revision"])
    w.studio.http = channels.Http(lambda req, timeout: Reply(404, {"error": "unlisted"}))
    assert admin.post("/api/admin/suppliers/discover", json=body).status_code == 400
    assert admin.post("/api/admin/directory/save", json={**body, "model": "custom"}).status_code == 400
    ok(admin.post("/api/admin/directory/save", json={**body, "category": "text", "model": "custom"}))
    row, = directory(admin)["models"]
    assert row["model"] == "custom" and row["protocol"] == "chat"


@pytest.mark.parametrize("param", ["", "content[0].image_url.url"])
def test_turbo_rejection_reports_safe_request_number(world, param):
    w = world(stock=False)
    w.settings.public_url = "https://canvas.example"
    gate = Provider()
    gate.order = Reply(400, {"error": {"message": "请求参数不合法，请检查后重试。",
        "param": param, "request_id": "request-445566", "source": "user", "retryable": False}})
    model = configured(w, gate, "minimax-h3-turbo")
    user = w.client("小明")
    job = finished(user, submit(user, channel=model["id"], resolution="480p", seconds="2"), "failed")
    assert not job["refetch"] and not job.get("uncertain") and not job["channel_changed"]
    assert "request-445566" in job["error"] and "HTTP 400" in job["error"]
    assert (param or "未说明具体原因") in job["error"]
    assert len(gate.orders) == 1
    assert gate.orders[0][0]["model"] == "minimax-h3-turbo"
    assert gate.orders[0][0]["resolution"] == "480p" and gate.orders[0][0]["duration"] == 2
    assert KEY not in job["error"] and "/api/media-frame/" not in job["error"]


def test_failed_job_can_be_retried_after_disabling_turbo(world):
    w = world(stock=False)
    w.settings.public_url = "https://canvas.example"
    gate = Media(refused=True)
    old = configured(w, gate, "minimax-h3-turbo")
    user = w.client("小明")
    jid = submit(user, channel=old["id"], resolution="480p", seconds="2")
    finished(user, jid, "failed")
    w.studio.channels.update(old["id"], {"enabled": False})
    admin = w.client("管理员")
    vendor, = directory(admin)["suppliers"]
    new = ok(admin.post("/api/admin/directory/save", json=dict(
        supplier_id=vendor["id"], supplier_revision=vendor["revision"], model="MiniMax-H3")))
    gate.refused = False
    assert post(user, image=None, from_job=jid, channel=old["id"]).status_code == 400
    assert post(user, image=None, from_job=jid, channel=new["id"], resolution="480p").status_code == 400
    assert len(gate.orders) == 1
    again = submit(user, image=None, from_job=jid, channel=new["id"], revision=new["revision"],
                   resolution="768p", seconds="4")
    assert finished(user, again)["channel"] == new["id"]
    assert len(gate.orders) == 2 and gate.orders[-1][1]["duration"] == 4
    assert gate.orders[-1][1]["resolution"] == "768P"
    assert w.studio.jobs[jid].status == "failed" and w.studio.jobs[again].id != jid
