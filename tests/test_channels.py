"""后台配的视频接口：网关协议、密钥安全、断线和重启。不联网、不花钱。

用法：python -m pytest tests/test_channels.py -q
"""
import threading
import io
import json
import urllib.error

import pytest
from PIL import Image

from test_gateway import FakeBackend, finished, job, picture, post, submit, until, world  # noqa: F401  它先加好导入路径
import channels
from abilities import BOOK, normalize
import gateway as g

KEY = "sk-test-only-1234"
SITE = "https://gate.example"
MODELS = [{"id": "h3", "display_name": "H3", "modes": ["text_to_video", "image_to_video", "first_last_frame", "omni"],
           "ratios": ["16:9", "9:16", "1:1"], "resolutions": ["768p", "1080p"], "min_duration": 1, "max_duration": 15, "max_images": 9},
          {"id": "short", "modes": ["image_to_video"], "ratios": ["16:9"], "resolutions": ["480p"], "min_duration": 5, "max_duration": 5,
           "max_images": 1},
          {"id": "words", "modes": ["text_to_video"], "max_images": 0}]


class Reply:
    def __init__(self, status, body, kind="application/json", **headers):
        self.status, self.headers = status, {"Content-Type": kind, **headers}
        self._body = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Gate:
    """假的视频网关。answers 是每次查询依次给的答复，最后一个一直重复。"""

    def __init__(self, *answers, order=None, video=b"\x01" * 64):
        self.answers = list(answers) or [{"status": "completed", "progress": 100, "video_url": f"{SITE}/files/a.mp4"}]
        self.order, self.video = order or Reply(202, {"id": "t-1", "task_id": "t-1", "status": "processing", "progress": 3}), video
        self.calls, self.orders, self.uploads, self.keys = [], [], [], {}

    def __call__(self, req, timeout=60):
        url, method = req.full_url, req.get_method()
        self.calls.append((method, url))
        self.keys[url] = req.get_header("Authorization")
        if url.endswith("/api/v1/models"):
            return Reply(200, {"data": MODELS})
        if url.endswith("/api/v1/uploads"):
            self.uploads.append(req.data)
            return Reply(201, {"url": f"{SITE}/uploads/{len(self.uploads)}.jpg"})
        if method == "POST":
            self.orders.append((json.loads(req.data), dict(req.header_items())))
            return self._give(self.order)
        if "/v1/videos/" in url:
            return self._give(self.answers.pop(0) if len(self.answers) > 1 else self.answers[0])
        return self._give(self.video if isinstance(self.video, (Reply, Exception)) else Reply(200, self.video, "video/mp4"))

    @staticmethod
    def _give(answer):
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, Reply) else Reply(200, answer)

    def http(self):
        return channels.Http(self, sleep=lambda _s: None)


@pytest.fixture(autouse=True)
def forget_models():
    channels._known.clear()


def setup(world, gate, users=None, **row):
    w = world(stock=False, users=users)
    w.studio.http = gate.http()
    admin = w.client("管理员")
    body = {"name": "网关", "base_url": SITE, "kind": "gateway", "model": "h3", "api_key": KEY, **row}
    r = admin.post("/api/admin/channels", json=body)
    assert r.status_code == 200, r.text
    return w, admin, r.json()["id"]


def http_error(url, code, body=b"", **headers):
    return urllib.error.HTTPError(url, code, "x", headers, io.BytesIO(body))


def test_gateway_uploads_then_orders(world):
    gate = Gate({"status": "processing", "progress": 40}, {"status": "completed", "download_url": "/files/a.mp4"})
    w, _, cid = setup(world, gate, base_url=SITE + "/v1/")
    c = w.client("小明")
    done = finished(c, submit(c, image=picture(1600, 900), channel=cid, seconds="10"))
    body, headers = gate.orders[0]
    assert ("POST", f"{SITE}/v1/videos/generations") in gate.calls
    assert body == {"model": "h3", "prompt": "猫转头", "images": [f"{SITE}/uploads/1.jpg"], "mode": "first_last_frame",
                    "duration": 10, "ratio": "16:9", "resolution": "768p"}
    assert headers["Idempotency-key"] == f"h3-{done['id']}"
    start = gate.uploads[0].index(b"\r\n\r\n") + 4      # 传上去的是裁好的首帧
    assert Image.open(io.BytesIO(gate.uploads[0][start:])).size == (1344, 768)
    assert w.studio.jobs[done["id"]].remote == "t-1"


def test_references_go_as_omni(world):
    gate = Gate()
    w, _, cid = setup(world, gate)
    c = w.client("小明")
    r = c.post("/api/jobs", data={"prompt": "穿上参考图2的衣服", "tier": "standard", "channel": cid},
               files=[("image", ("a.jpg", picture())), ("ref", ("b.jpg", picture())), ("ref", ("c.jpg", picture()))])
    finished(c, r.json()["id"])
    body = gate.orders[0][0]
    assert body["mode"] == "omni" and len(body["images"]) == 3
    assert "穿上图片3的衣服" in body["prompt"] and "图片1" in body["prompt"]


@pytest.mark.parametrize("model,form,says", [("short", {"seconds": "10"}, "只能做 5 秒"), ("words", {}, "不支持当前的素材组合")])
def test_impossible_orders_cost_nothing(world, model, form, says):
    gate = Gate()
    w, _, cid = setup(world, gate, model=model)
    c = w.client("小明")
    assert says in finished(c, submit(c, channel=cid, **form), "failed")["error"]
    assert not gate.orders and not gate.uploads


def test_order_refused_with_reason(world):
    gate = Gate(order=Reply(202, {"id": "t-9", "status": "failed", "error_code": "invalid_ratio", "error_message": "比例不对",
                                  "error_hint": f"密钥 {KEY} 换一个比例"}))
    w, _, cid = setup(world, gate)
    c = w.client("小明")
    error = finished(c, submit(c, channel=cid), "failed")["error"]
    assert "比例不对" in error and "换一个比例" in error and KEY not in error
    gate.order = http_error(SITE, 402, json.dumps({"error": {"code": "insufficient_balance", "message": "余额不足"}}).encode())
    assert finished(c, submit(c, channel=cid), "failed")["error"] == "余额不足"


class FlakyStorage(Gate):
    """存图偶尔报错的网关，前 bad 次上传返回 500。"""

    def __init__(self, bad):
        super().__init__()
        self.bad = bad

    def __call__(self, req, timeout=60):
        if req.full_url.endswith("/api/v1/uploads") and self.bad:
            self.bad -= 1
            return Reply(500, {"error": {"code": "upload_storage_failed", "message": "素材存储不可用"}})
        return super().__call__(req, timeout)


def test_flaky_uploads_are_retried_before_ordering(world):
    gate = FlakyStorage(3)
    w, _, cid = setup(world, gate)
    c = w.client("小明")
    finished(c, submit(c, channel=cid))
    assert len(gate.orders) == 1
    gate.bad = 99
    error = finished(c, submit(c, channel=cid), "failed")["error"]
    assert "不会扣费" in error and "素材存储不可用" in error and len(gate.orders) == 1
    entry = c.get("/api/usage").json()["items"][0]
    assert entry["status"] == "failed" and "没有费用" in entry["reason"]        # 没提交过的不算待核实


def test_order_is_never_sent_twice(world):
    gate = Gate(order=TimeoutError())
    w, _, cid = setup(world, gate)
    c = w.client("小明")
    assert "可能已经开始做" in finished(c, submit(c, channel=cid), "failed")["error"]
    assert len(gate.orders) == 1


def test_polling_survives_trouble_and_progress_never_drops(tmp_path):
    seen = []
    gate = Gate({"status": "processing", "progress": 75}, OSError(), http_error(SITE, 503), http_error(SITE, 429), http_error(SITE, 404),
                {"status": "in_progress", "progress": 13}, {"status": "in_progress", "progress": 80},
                {"status": "completed", "video_url": f"{SITE}/files/a.mp4"})
    row = {"base_url": SITE, "kind": "gateway", "model": "h3", "api_key": KEY}
    (tmp_path / "a.jpg").write_bytes(picture())
    spec = {"id": "x", "image": tmp_path / "a.jpg", "refs": [], "prompt": "x", "width": 768, "height": 768, "seed": 1,
            "steps": 8, "seconds": 5, "timeout": 60, "stop": lambda: False}
    channels.run(row, spec, tmp_path / "o.mp4", lambda i, n, _: seen.append((i, n)), lambda _p: None, gate.http())
    assert (tmp_path / "o.mp4").stat().st_size == 64
    assert seen == [(75, 100), (80, 100)]


@pytest.mark.parametrize("value,percent,want", [(0.4, False, 40), (40, False, 40), (1, True, 1), (100, True, 99), (None, True, 0), (True, True, 0)])
def test_progress_scales(value, percent, want):
    assert channels._progress(value, percent) == want


def test_key_stays_home(world):
    """成片在别的网站，或先跳到别的网站，都不带密钥；长得像的域名也不算自己人。"""
    evil = "https://gate.example.evil.com/a.mp4"
    row = {"base_url": SITE, "kind": "gateway", "model": "h3", "api_key": KEY}
    gate = Gate()
    assert channels._video(row, {"video_url": evil}, gate.http()) and gate.keys[evil] is None
    assert channels._video(row, {"video_url": f"{SITE}/files/b.mp4"}, gate.http()) and gate.keys[f"{SITE}/files/b.mp4"] == f"Bearer {KEY}"

    class Hop(Gate):
        def __call__(self, req, timeout=60):
            if req.full_url.startswith(SITE):
                self.keys[req.full_url] = req.get_header("Authorization")
                raise http_error(req.full_url, 302, Location="https://cdn.example/c.mp4")
            return super().__call__(req, timeout)

    hop = Hop()
    assert len(channels._video(row, {"video_url": f"{SITE}/files/c.mp4"}, hop.http())) == 64
    assert hop.keys["https://cdn.example/c.mp4"] is None
    with pytest.raises(channels.ApiFail, match="跳转"):     # 提交和查询不跟着跳
        hop.http().request("GET", f"{SITE}/v1/videos/1", channels.headers_for(row))


def test_web_page_is_not_a_video():
    row = {"base_url": SITE, "kind": "gateway", "model": "h3", "api_key": KEY}
    with pytest.raises(channels.ApiFail, match="不是视频"):
        channels._video(row, {"video_url": f"{SITE}/a"}, Gate(video=Reply(200, b"<html>" + b" " * 64, "text/html")).http())


def test_restart_picks_up_where_it_left(world, tmp_path):
    gate = Gate({"status": "processing", "progress": 30})
    w, _, cid = setup(world, gate)
    c = w.client("小明")
    jid = submit(c, channel=cid)
    until(lambda: w.studio.jobs[jid].remote and (job(c, jid) or {}).get("step") == 30)
    w.studio.stop()
    until(lambda: jid not in w.studio.lives)
    assert json.loads((w.settings.data / "jobs" / f"{jid}.json").read_text(encoding="utf-8"))["status"] == "running"

    again = Gate()
    up = g.create_app(w.settings).state.studio
    up.http = again.http()
    up.start()
    try:
        until(lambda: up.jobs[jid].status == "done")
        assert not again.orders and up.video_path(up.jobs[jid]).is_file()
    finally:
        up.stop()


def test_shared_jobs_all_reach_gateway(world):
    gate = Gate()
    w, _, cid = setup(world, gate)
    w.write(limits={"daily": 6})
    w.reload()
    c = w.client("小明")
    release = threading.Event()
    w.studio.http.sleep = lambda _: release.wait(5)
    try:
        ids = [submit(c, channel=cid) for _ in range(6)]
        until(lambda: all(w.studio.jobs[i].remote for i in ids))
        assert len(gate.orders) == 6
        assert post(c, channel=cid).status_code == 429  # 每日额度仍生效
        shown = job(c, ids[0])
        assert shown["sent"] and shown["steps"] == 100 and shown["phase"] == "remote"
        for i in ids:
            assert c.post(f"/api/jobs/{i}/cancel").status_code == 409
    finally:
        release.set()
    for i in ids:
        assert finished(c, i)["video"]


def test_channel_rules(world):
    gate = Gate()
    w, admin, cid = setup(world, gate)
    path = f"/api/admin/channels/{cid}"
    assert admin.post(path, json={"model": ""}).status_code == 400
    r = admin.post(path, json={"base_url": "https://other.example"})     # 换网站不能把旧密钥带过去
    assert r.status_code == 400 and "密钥" in r.json()["error"]
    assert w.studio.channels.get(cid)["base_url"] == SITE
    w.studio.channels.learn(cid, 1000)
    assert admin.post(path, json={"name": "新名字"}).json()["typical_s"] > 180
    assert admin.post(path, json={"model": "short"}).json()["typical_s"] == 180
    assert admin.post("/api/admin/models", json={"base_url": SITE}).json()["models"][0]["id"] == "h3"
    assert w.client("小明").post("/api/admin/models", json={"base_url": SITE}).status_code == 403
    shown = w.client("小明").get("/api/state").json()["channels"][0]
    assert not {"api_key", "base_url", "auth"} & set(shown)


def test_fastaitoken_address_is_understood():
    for url in ("https://www.fastaitoken.com", "https://fastaitoken.com/v1", "https://video.fastaitoken.com/v1/videos/generations"):
        row = {"base_url": channels.clean_url(url)}
        assert channels.kind_of(row) == "gateway" and channels.root(row) == "https://video.fastaitoken.com"
    assert channels.kind_of({"base_url": "https://fastaitoken.com.evil.com"}) == "simple"


def test_probe_tells_the_truth():
    row = {"base_url": SITE, "kind": "gateway", "model": "h3", "api_key": KEY}

    def ask(answer, **more):
        channels._known.clear()

        def opener(req, timeout=60):
            if req.full_url.endswith("/api/v1/models"):
                return Reply(200, {"data": MODELS})
            return Gate._give(answer)
        return channels.probe({**row, **more}, channels.Http(opener, sleep=lambda _s: None))

    good = ask({"balance": 8.4973, "data": []})
    assert good["ok"] and good["balance"] == 8.5
    assert not ask({"data": []}, model="nope")["ok"]
    assert not ask(http_error(SITE, 401, b'{"code":"INVALID_API_KEY"}'))["ok"]
    assert not ask(Reply(200, b"<html></html>", "text/html"))["ok"]
    assert not ask(OSError())["ok"]
    assert ask(http_error(SITE, 404, b'{"error":"none"}'), kind="simple")["ok"]
    assert not ask(http_error(SITE, 404, b"nope"), kind="simple")["ok"]
    assert not ask(Reply(200, b"<html></html>", "text/html"), kind="simple")["ok"]

@pytest.mark.parametrize("code, data, ok, catalog, detail", [
    (200, {"data": [{"id": "grok-imagine-video-1.5"}]}, True, "matched", "目录已匹配"),
    (200, ["grok-imagine-video-1.5"], True, "matched", "目录已匹配"),
    (200, {"models": ["other"]}, None, "unlisted", "未列出"),
    (200, {"data": []}, None, "unlisted", "未列出"),
    (200, {}, None, "unavailable", "未识别"),
    (404, {}, None, "unavailable", "404"),
    (405, {}, None, "unavailable", "405"),
    (401, {}, False, None, "密钥"),
    (403, {}, False, None, "权限"),
    (429, {}, False, None, "限制"),
    (503, {}, False, None, "503"),
])
def test_video_catalog_status(code, data, ok, catalog, detail):
    def respond(req, timeout):
        assert req.get_method() == "GET" and req.full_url == SITE + "/v1/models"
        return Reply(code, data)

    for kind in ("grok", "videos-json"):
        row = dict(base_url=SITE, kind=kind, model="grok-imagine-video-1.5", api_key=KEY)
        result = channels.probe(row, channels.Http(respond))
        assert result["ok"] is ok and result.get("catalog") == catalog
        assert result["status"] == code and detail in result["detail"]


def test_generation_evidence_is_bound_to_connection(world):
    w, admin, cid = setup(world, Gate())
    store = w.studio.channels
    used = store.get(cid)
    store.learn(cid, None, used=used)
    assert store.get(cid)["last_success"] > 0 and not store.get(cid).get("learned")
    store.learn(cid, 22, used=used)
    store.note_check(used, channels.catalog_check(False))
    saved = store.get(cid)
    assert saved["checked"]["catalog"] == "unlisted" and saved["last_success"]
    assert saved["learned"] and saved["typical_s"] == 22
    store.update(cid, {"name": "改名"})
    assert store.get(cid)["last_success"] == saved["last_success"]
    store.update(cid, {"api_key": "different-key"})
    store.learn(cid, 40, used=used)
    assert not {"checked", "learned", "last_success"}.intersection(store.get(cid))


def test_last_check_is_remembered(world):
    w, admin, cid = setup(world, Gate())
    path = f"/api/admin/channels/{cid}"
    look = lambda: admin.get("/api/admin/channels").json()["channels"][0]["checked"]
    assert look() is None
    got = admin.post(f"{path}/test").json()
    assert look()["ok"] == got["ok"] and look()["detail"] == got["detail"]
    admin.post(path, json={"name": "新名字"})
    assert look()
    tested = w.studio.channels.get(cid)
    admin.post(path, json={"model": "short"})        # 换了模型，以前测的不算数
    assert look() is None
    w.studio.channels.note_check(tested, got)        # 改之前开始测的，回来晚了也不算数
    assert look() is None
    assert "checked" not in w.client("小明").get("/api/state").json()["channels"][0]


def test_only_real_tiers_are_offered(world):
    w, admin, cid = setup(world, Gate())
    look = lambda: next(c for c in admin.get("/api/state").json()["channels"] if c["id"] == cid)["tiers"]
    assert look() == ["standard"]        # 还不知道对方有什么

    def sizes(*names):
        BOOK.learn(SITE, {"h3": normalize({"modes": MODELS[0]["modes"], "resolutions": list(names)})})

    sizes("768p", "1080p")
    assert look() == ["standard"]
    c = w.client("小明")
    done = finished(c, submit(c, tier="fast", channel=cid))
    assert w.studio.jobs[done["id"]].tier == "standard" and done["width"] >= 768
    sizes("480p", "720p")
    assert look() == ["standard", "fast"]
