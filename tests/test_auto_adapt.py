"""用户只填地址、密钥和模型：接口类型、能力、参数都自动适配。全部用本地替身，不联网。"""
import json
import re
import threading
import urllib.error

import pytest

from test_admin_directory import directory, supplier
from test_board_graph import project
from test_board_shots import shot
from test_boards import color_clip, image_card, new_board, upload
from test_channels import Gate, Reply, KEY, SITE, setup
from test_gateway import PIC, finished, submit, until, world as world
from test_providers import SETTINGS, ready, save
from test_screenplay import ok, preview
import abilities
import channels
import job_api
import model_routes
import video_protocols as video
from abilities import BOOK

FULL = {"id": "h3", "modes": ["text_to_video", "image_to_video", "first_last_frame", "omni"], "ratios": ["16:9", "9:16"],
        "resolutions": ["768p", "1080p"], "default_resolution": "768p", "min_duration": 1, "max_duration": 15, "max_images": 9,
        "max_videos": 3, "video_modes": ["text_to_video", "omni"], "max_audios": 3, "audio_modes": ["omni"]}


def test_published_abilities_are_used_as_they_are():
    BOOK.learn(SITE, {"h3": abilities.normalize(FULL)})
    caps = video.capabilities(dict(kind="gateway", base_url=SITE + "/v1", model="H3"))
    assert caps["text"] and caps["pair"] and caps["reference"] and (caps["images"], caps["videos"], caps["audios"]) == (9, 3, 3)
    kling = abilities.normalize({"modes": ["text_to_video", "image_to_video", "first_last_frame"], "max_images": 2, "fixed_duration": 5})
    assert kling["times"] == [5]
    BOOK.learn(SITE, {"kling": kling, "words": abilities.normalize({"modes": ["text_to_video"], "max_images": 0}),
                      "mix": abilities.normalize({"modes": ["text_to_video", "omni"], "max_images": 10})})
    row = dict(kind="gateway", base_url=SITE)
    assert video.input_mode({**row, "model": "kling"}, 2, choice="") == "pair"
    assert video.input_mode({**row, "model": "mix"}, 1) == "reference"       # 不能当首帧，就当参考图
    with pytest.raises(channels.Fail):
        video.input_mode({**row, "model": "words"}, 1)


def test_gateway_mode_aliases_and_unrelated_metadata():
    row = dict(kind="gateway", base_url=SITE, model="alias")
    BOOK.learn(SITE, {"alias": abilities.normalize({"modes": ["t2v", "i2v", "flf2v", "r2v"]})})
    for use, mode in (("text", "t2v"), ("first", "i2v"), ("pair", "flf2v"), ("reference", "r2v")):
        assert channels.gateway_plan(row, dict(mode=use, seconds=5, width=640, height=360))["mode"] == mode
    assert model_routes.category_of("gpt-4o", {"modes": ["chat", "reasoning"]}) == "text"
    assert model_routes.category_of("gpt-image-1", {"modes": ["text", "image"]}) == "image"
    assert model_routes.route(SITE, "custom", meta={"endpoint": "/v1/video/generations"})["protocol"] == "video-generations"


def test_gateway_sends_text_pair_and_media(world, tmp_path):
    gate = Gate()
    w, _, cid = setup(world, gate)
    BOOK.learn(SITE, {"h3": abilities.normalize(FULL)})
    clip = tmp_path / "a.mp4"
    color_clip(clip, "red")
    c = w.client("小明")
    finished(c, submit(c, image=None, channel=cid, ratio="9:16"))
    files = [("image", ("a.jpg", PIC)), ("ref", ("b.jpg", PIC))]
    for extra in (files, files + [("video", ("c.mp4", clip.read_bytes()))]):
        finished(c, c.post("/api/jobs", data=dict(prompt="海浪", channel=cid), files=extra).json()["id"])
    text, pair, omni = (body for body, _ in gate.orders)
    assert text["mode"] == "text_to_video" and "images" not in text and (text["ratio"], text["resolution"]) == ("9:16", "768p")
    assert pair["mode"] == "first_last_frame" and len(pair["images"]) == 2 and "参考图" not in pair["prompt"]
    assert omni["mode"] == "omni" and len(omni["videos"]) == 1


@pytest.mark.parametrize("sizes,preferred,want", [(["480p", "720p", "1080p"], "", "720p"), (["768p", "2k"], "", "768p"),
                                                  (["720p", "1080p"], "1080p", "1080p"), (["480p · 快速", "768p · 标准"], "", "768p · 标准"), ([], "", "")])
def test_one_default_size_everywhere(sizes, preferred, want):
    assert abilities.best_size(sizes, preferred) == want


@pytest.mark.parametrize("model,base", [("grok-imagine-video-1.5", "https://api.x.ai"), ("doubao-seedance-2-5-260628", "https://ark.cn-beijing.volces.com")])
def test_label_matches_what_is_ordered(model, base):
    row = dict(kind="grok" if "grok" in model else "seedance", model=model, base_url=base)
    video.configure(row)
    body = video.generate(base, row, dict(mode="text", prompt="海", seconds=5, width=1344, height=768))[1]
    assert channels.look(row, 1344, 768) == body["resolution"] == "720p"


@pytest.mark.parametrize("meta,kind", [({"type": "text_to_video"}, "video"), ({"type": "image_to_video"}, "video"), ({"capability": ["image-to-video"]}, "video"),
                                       ({"task": "text-to-image"}, "image"), ({"modalities": ["text", "image"]}, "text"), ({"modes": ["omni"]}, "video")])
def test_category_from_metadata(meta, kind):
    assert model_routes.route(SITE, "gpt-6-luna", meta=meta)["category"] == kind


class Relay(Gate):
    """只认其中一个路径的中转站，其余回 404。"""

    def __init__(self, path):
        super().__init__()
        self.path, self.tried = path, []

    def __call__(self, req, timeout=60):
        url = req.full_url
        if req.get_method() == "POST":
            self.tried.append(url.removeprefix(SITE))
            if url != SITE + self.path:
                return Reply(404, {"error": {"message": f"Invalid URL (POST {url})"}})
            self.orders.append((req.data, dict(req.header_items())))
            return Reply(200, {"code": "success", "data": {"task_id": "t-7", "status": "SUBMITTED"}} if "video/gen" in url else {"id": "t-7", "status": "queued"})
        if url == SITE + self.path + "/t-7":
            return Reply(200, {"code": "success", "data": {"task_id": "t-7", "status": "SUCCESS", "progress": "100%", "fail_reason": SITE + "/files/a.mp4"}})
        if url.endswith("/t-7") or "/v1/videos/" in url:
            return Reply(200, {"status": "completed", "video_url": SITE + "/files/a.mp4"})
        return super().__call__(req, timeout)


def test_unknown_relay_finds_the_working_path_once(world):
    w = world(stock=False)
    _, c = ready(w)
    model = save(c, "video", model="veo3.1-fast", protocol="auto", automatic="1")
    gate = Relay("/v1/video/generations")
    w.studio.personal_http = gate.http()
    done = finished(c, submit(c, channel=model["id"]))
    assert done["video"] and gate.tried == ["/v1/videos", "/v1/video/generations"] and len(gate.orders) == 1
    finished(c, submit(c, channel=model["id"]))
    assert gate.tried[2:] == ["/v1/video/generations"]          # 记住了，下次直接用
    manual = save(c, "video", model="veo3.2", protocol="videos-json")
    gate.tried.clear()
    assert "路径" in finished(c, submit(c, channel=manual["id"]), "failed")["error"] and len(gate.tried) == 1


def test_legacy_shared_grok_adapts_only_after_route_rejection(world):
    gate = Relay("/v1/videos")
    w, c, cid = setup(world, gate, kind="grok", model="grok-imagine-video-1.5")
    row = w.studio.channels.get(cid)
    assert "automatic" not in row
    first = finished(c, submit(c, channel=cid, resolution="1080p"))
    assert gate.tried == ["/v1/videos/generations", "/v1/videos"]
    assert first["video"] and w.studio.jobs[first["id"]].route == "videos-json"
    body = json.loads(gate.orders[0][0])
    assert body["model"] == row["model"] and body["resolution"] == "1080P"
    assert body["input_reference"].startswith("data:image/jpeg;base64,")
    finished(c, submit(c, channel=cid, resolution="720p"))
    assert gate.tried[2:] == ["/v1/videos"] and len(gate.orders) == 2
    assert channels._paths({**row, "automatic": False}, {}) == ["grok"]
    assert channels._paths({**row, "base_url": "https://api.x.ai"}, {}) == ["grok"]
    assert channels._paths(row, {"route": "grok"}) == ["grok"]


@pytest.mark.parametrize("reply", [Reply(404, {"error": "model not found"}), Reply(401, {}), TimeoutError()])
def test_legacy_grok_does_not_resubmit_for_other_failures(world, reply):
    gate = Gate(order=reply)
    w, c, cid = setup(world, gate, kind="grok", model="grok-imagine-video-1.5")
    finished(c, submit(c, channel=cid), "failed")
    assert len(gate.orders) == 1
    assert not BOOK.path_of(w.studio.channels.get(cid))


def test_text_model_tries_other_protocols(world):
    w = world(stock=False)
    _, c = ready(w)
    model = save(c, "text", model="o9", protocol="auto", automatic="1")
    calls = []

    def reply(req, timeout=60):
        calls.append(req.full_url)
        if req.full_url.endswith("/responses"):
            return Reply(200, {"output_text": "远景"})
        return Reply(404, {"error": {"message": "Invalid URL"}})

    w.studio.personal_http = channels.Http(reply, sleep=lambda s: None)
    for _ in range(2):
        assert c.post("/api/create/content", json={**model, "prompt": "山谷"}).json()["text"] == "远景"
    assert [u.rsplit("/", 1)[1] for u in calls] == ["completions", "responses", "responses"]
    assert c.get("/api/usage").json()["count"] == 2             # 换协议不算新的一单


def test_busy_provider_is_waited_for(tmp_path):
    class Full(Gate):
        def _give(self, answer):
            if len(self.orders) <= 3 and answer is self.order:
                return Reply(429, {"error": "队列已满"})
            return super()._give(answer)

    gate, phases, unsent = Full(), [], []
    gate._give = Full._give.__get__(gate)
    image = tmp_path / "a.jpg"
    image.write_bytes(PIC)
    row = dict(kind="videos-json", api_key=KEY, base_url=SITE, auth="bearer", model="custom", resolutions=["720p"])
    spec = dict(stop=lambda: False, prompt="桥", width=768, height=768, seconds=5, image=image, timeout=20, refs=[], on_unsent=lambda: unsent.append(1))
    channels.run(row, spec, tmp_path / "o.mp4", lambda *a: None, phases.append, gate.http())
    assert len(gate.orders) == 4 and len(unsent) == 3 and "waiting" in phases
    gate.order = Reply(429, {"error": "今天的额度已用完"})
    gate.orders.clear()
    with pytest.raises(channels.Rejected, match="用完"):
        channels.run(row, spec, tmp_path / "o.mp4", lambda *a: None, phases.append, Gate(order=gate.order).http())


def test_connection_trouble_before_sending_is_retried():
    import ssl
    tries = []

    def flaky(req, timeout=60):
        tries.append(req.get_method())
        if len(tries) < 3:
            raise urllib.error.URLError(ssl.SSLCertVerificationError("hostname mismatch"))
        return Reply(200, {"ok": True})

    assert channels.Http(flaky, sleep=lambda s: None).request("POST", SITE, {}, {})[0] == 200
    lost = []

    def cut(req, timeout=60):
        lost.append(1)
        raise ConnectionResetError()

    with pytest.raises(channels.Unreachable) as e:
        channels.Http(cut, sleep=lambda s: None).request("POST", SITE, {}, {})
    assert e.value.sent and len(lost) == 1          # 可能已经收到的，绝不自动重发


ABOUT = {"online": True, "quota": {"used": 1, "limit": 50, "remaining": 49},
         "tiers": [{"id": "standard", "label": "标准", "shapes": [{"width": 1344, "height": 768}]}, {"id": "fast", "label": "快速", "shapes": [{"width": 864, "height": 480}]}],
         "limits": {"lengths": [5, 10], "refs": 8, "refs_with_tail": 7}, "queue": {}, "draw": {"enabled": True, "refs": 4}}


class Station(Gate):
    """任务式视频站的替身。"""

    def __init__(self, movie):
        super().__init__()
        self.movie, self.jobs, self.assets, self.drawn, self.lose = movie, [], 0, [], False

    def __call__(self, req, timeout=60):
        path, method = req.full_url.removeprefix(SITE), req.get_method()
        assert not path.startswith("/api/v1/") or path.endswith("/models") or req.get_header("Authorization") == "Bearer " + KEY
        if path == "/api/v1/capabilities":
            return Reply(200, ABOUT)
        if path.endswith("/models"):
            return Reply(404, {"error": "没有找到。"})
        if path == "/api/v1/assets" and method == "POST":
            self.assets += 1
            return Reply(201, {"id": f"a{self.assets}", "width": 1, "height": 1})
        if path.startswith("/api/v1/assets/"):
            return Reply(200, PIC, "image/jpeg")
        if path == "/api/v1/pictures":
            self.drawn.append(json.loads(req.data))
            return Reply(202, {"id": "p1", "status": "queued", "poll_after_s": 1})
        if path == "/api/v1/pictures/p1":
            return Reply(200, {"id": "p1", "status": "done", "asset": "drawn1"})
        if path == "/api/v1/jobs" and method == "POST":
            fields = dict(re.findall(rb'name="(\w+)"\r\n\r\n(.*?)\r\n--', req.data, re.S))
            self.jobs.append({k.decode(): v.decode() for k, v in fields.items()})
            if self.lose:
                raise TimeoutError()
            return Reply(202, self.view(len(self.jobs), "queued"))
        if path.startswith("/api/v1/jobs?"):
            return Reply(200, {"jobs": [self.view(i + 1, "queued") for i in range(len(self.jobs))]})
        if path.endswith("/media/video"):
            return Reply(200, self.movie, "video/mp4")
        if path.startswith("/api/v1/jobs/"):
            return Reply(200, self.view(int(path.rsplit("j", 1)[1]), "done"))
        return Reply(403, {"error": "外部凭据仅可用于 /api/v1/。", "code": "forbidden"})

    def view(self, n, status):
        job = self.jobs[n - 1]
        return {"id": f"j{n}", "status": status, "tier": job["tier"], "seconds": int(job["seconds"]), "progress_pct": 100 if status == "done" else 0,
                "remaining_s": 60, "created": n, "error": None, "media": {"video": f"/api/v1/jobs/j{n}/media/video" if status == "done" else None}}


def test_job_station_needs_only_address_and_key(world, tmp_path):
    clip = tmp_path / "clip.mp4"
    color_clip(clip, "green")
    station = Station(clip.read_bytes())
    w = world(stock=False)
    admin, c = w.client("管理员"), w.client("小明")
    w.studio.http = w.studio.personal_http = station.http()
    ok(admin.post(SETTINGS, json={"allow_personal": True}))
    base = "/api/my-config/suppliers/"
    ok(c.post(base + "save", json=dict(base_url="gate.example/api/v1/openapi.json", api_key="Bearer " + KEY)))
    vendor, = ok(c.get("/api/my-config/connections"))["suppliers"]
    body = dict(supplier_id=vendor["id"], supplier_revision=vendor["revision"])
    models = {m["id"]: m for m in ok(c.post(base + "discover", json=body))["models"]}
    assert {m["category"] for m in models.values()} == {"video", "image"}
    for m in models.values():
        ok(c.post("/api/my-config/connections/save", json={**body, "model": m["id"], "category": m["category"], "protocol": m["protocol"], "automatic": "1"}))
    state = ok(c.get("/api/state?page=1"))
    channel, = state["channels"]
    assert channel["resolutions"] == ["768p · 标准", "480p · 快速"] and channel["lengths"] == [5, 10] and channel["inputs"]["text"]

    finished(c, submit(c, channel=channel["id"], resolution="480p · 快速", seconds="10"))
    assert station.jobs[0]["tier"] == "fast" and station.jobs[0]["from_asset"] == "a1" and station.jobs[0]["private"] == "1"
    files = [("image", ("a.jpg", PIC)), ("ref", ("b.jpg", PIC))]
    pair = finished(c, c.post("/api/jobs", data=dict(prompt="海浪", channel=channel["id"]), files=files).json()["id"])
    assert station.jobs[1]["tail_asset"] == "a3" and pair["mode"] == "pair" and pair["video"]
    finished(c, c.post("/api/jobs", data=dict(prompt="海浪", channel=channel["id"], mode="reference"), files=files).json()["id"])
    assert station.jobs[2]["ref_assets"] == "a5"
    text = finished(c, submit(c, image=None, channel=channel["id"], ratio="9:16"))
    assert station.drawn[0]["shape"] == "tall" and station.jobs[3]["from_asset"] == "drawn1" and text["mode"] == "text"

    station.lose = True             # 回音丢了：去对方列表里认领，不重复下单
    assert finished(c, submit(c, channel=channel["id"]))["video"] and len(station.jobs) == 5
    image = next(m for m in state["models"]["models"] if m["category"] == "image")
    assert ok(c.post("/api/create/content", json={**image, "prompt": "灯塔", "ratio": "9:16"}))["asset"]["id"]
    path = "/api/boards/" + new_board(c)
    ok(c.post(path, json=project([], settings={"ratio": "9:16"}, shots=[shot("shot01", action="湖面")])))
    assert preview(c, path, "image", image, ["shot01"])["items"][0]["ratio"] == "9:16"
    result = ok(c.post(path + "/render", json={**image, "operation": "image", "shot": "shot01", "rev": 2}))
    assert result["asset"]["id"] and station.drawn[-1]["shape"] == "tall"


def test_busy_video_queue_reuses_paid_first_frame(tmp_path):
    class Queue(Station):
        refused = False

        def __call__(self, req, timeout=60):
            if req.get_method() == "POST" and req.full_url.endswith("/jobs") and not self.refused:
                self.refused = True
                return Reply(429, {"error": "队列已满"})
            return super().__call__(req, timeout)

    gate = Queue(b"a" * 64)
    row = dict(kind="job-api", base_url=SITE, model="h3-video", auth="bearer", api_key=KEY)
    spec = dict(prompt="山谷", seconds=5, refs=[], stop=lambda: False, on_send=lambda: None, timeout=20)
    channels.run(row, spec, tmp_path / "clip.mp4", lambda *args: None, lambda phase: None, gate.http())
    assert gate.refused and len(gate.drawn) == len(gate.jobs) == 1
    assert gate.jobs[0]["from_asset"] == "drawn1"


def test_cancel_does_not_wait_for_stuck_upload(tmp_path):
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()

    class Stuck(Station):
        def __call__(self, req, timeout=60):
            if req.full_url.endswith("/assets"):
                entered.set()
                release.wait(5)
            return super().__call__(req, timeout)

    gate = Stuck(b"")
    image = tmp_path / "input.jpg"
    image.write_bytes(PIC)
    row = dict(kind="job-api", base_url=SITE, model="h3-video", auth="bearer", api_key=KEY)
    spec = dict(image=image, width=640, height=360, prompt="山谷", seconds=5, refs=[], stop=entered.is_set,
                on_send=lambda: pytest.fail("取消后不能下单"))

    def run():
        try:
            job_api.order(row, spec, gate.http(), lambda n: None)
        except channels.ApiFail as exc:
            if "取消" in str(exc):
                stopped.set()

    worker = threading.Thread(target=run)
    worker.start()
    try:
        assert entered.wait(2) and stopped.wait(2) and not gate.jobs
    finally:
        release.set()
        worker.join(3)


def test_batch_reference_price_tracks_supported_resolution(world):
    w = world(stock=False)
    _, c = ready(w)
    model = save(c, "video", base_url="https://api.x.ai", model="grok-imagine-video-1.5", protocol="grok",
                 price="0.12", size_prices="720p=0.07")
    path = "/api/boards/" + new_board(c)
    cards = [image_card(upload(c)["id"], key) for key in ("aaaaaa01", "aaaaaa02")]
    s = shot("shot01", action="雾散", image="aaaaaa01", images=["aaaaaa01"], inputs=["aaaaaa02"])
    ok(c.post(path, json=project(cards, settings={"videoSize": "1080p"}, shots=[s])))
    item, = preview(c, path, "video", model, ["shot01"])["items"]
    assert item["mode"] == "pair" and item["model"]["size"] == "720p"
    assert item["model"]["cost"] == 350000


def test_price_changes_preserve_video_connection(world):
    w = world(stock=False)
    _, c = ready(w)
    model = save(c, "video")
    edit = dict(id=model["id"], revision=model["revision"], api_key="")
    changed = save(c, "video", **edit, name="改名", price="0.09", size_prices="720p=0.07")
    assert changed["revision"] == model["revision"] and changed["size_prices"] == {"720p": "0.07"}
    assert save(c, "video", **edit, model="different")["revision"] != model["revision"]


def test_pictures_survive_refresh_and_never_double(world):
    w = world(stock=False)
    gate, c = ready(w)
    image = save(c, "image")
    body, head = {**image, "prompt": "山谷", "background": True}, {"Idempotency-Key": "same-key-1"}
    first = ok(c.post("/api/create/content", json=body, headers=head))["drawing"]
    assert ok(c.post("/api/create/content", json=body, headers=head))["drawing"]["id"] == first["id"]
    row = until(lambda: next((d for d in c.get("/api/state").json()["drawings"] if d["status"] == "done"), None))
    assert row["asset"]["id"] == c.get("/api/pictures").json()["items"][0]["id"] and c.get("/api/pictures").json()["total"] == 1
    assert not w.client("小红").get("/api/drawings").json()["drawings"]
    ok(c.post(f"/api/drawings/{row['id']}/seen", json={}))
    assert not c.get("/api/drawings").json()["drawings"]
    assert c.post("/api/create/content", json={**body, "revision": "old"}).status_code == 409       # 参数问题当场就说


def test_again_reuses_files_on_server(world, tmp_path):
    gate = Gate()
    w, _, cid = setup(world, gate)
    BOOK.learn(SITE, {"h3": abilities.normalize(FULL)})
    c = w.client("小明")
    old = c.post("/api/jobs", data=dict(prompt="海浪", channel=cid), files=[("image", ("a.jpg", PIC)), ("ref", ("b.jpg", PIC))]).json()["id"]
    finished(c, old)
    new = finished(c, c.post("/api/jobs", data=dict(prompt="海浪", channel=cid, reuse=old)).json()["id"])
    assert new["mode"] == "pair" and new["refs"] == 1 and len(gate.orders[1][0]["images"]) == 2
    assert w.client("小红").post("/api/jobs", data=dict(prompt="海浪", channel=cid, reuse=old)).status_code == 404


def test_text_card_uses_project_settings(world):
    w = world(stock=False)
    _, c = ready(w)
    path = "/api/boards/" + new_board(c)
    ok(c.post(path, json=project([dict(id="textaa", type="text", text="一只猫", x=0, y=0)], settings=dict(style="水彩", negative="文字", videoSize="1080p"))))
    plan = ok(c.post(path + "/plan", json=dict(rev=2, node="textaa", operation="video", draft="一只猫走过屋顶")))
    assert plan["prompt"].split("\n") == ["一只猫走过屋顶", "风格 水彩", "避免 文字"] and plan["size"] == "1080p"


def test_price_per_size_and_one_step_supplier_delete(world):
    w = world(stock=False)
    _, c = ready(w)
    model = save(c, "video", price="0.07", size_prices="1080p=0.08")
    BOOK.learn(SITE, {model["model"]: abilities.normalize(FULL)})
    for size, cost in (("768p", 70000), ("1080p", 80000)):
        finished(c, submit(c, channel=model["id"], seconds="1", resolution=size))
        assert c.get("/api/usage").json()["items"][0]["estimate"] == cost
    text = save(c, "text")
    vendors = ok(c.get("/api/my-config/connections"))["suppliers"]
    for v in vendors:
        body = dict(id=v["id"], revision=v["revision"])
        assert c.post("/api/my-config/suppliers/delete", json=body).status_code == 409
        ok(c.post("/api/my-config/suppliers/delete", json={**body, "cascade": "1"}))
    left = ok(c.get("/api/my-config/connections"))
    assert not left["models"] and not left["suppliers"] and not left["defaults"].get("text"), text


def test_adding_more_models_keeps_the_default(world):
    w = world(stock=False)
    admin = w.client("管理员")
    s = supplier(admin, url=SITE)
    body = dict(supplier_id=s["id"], supplier_revision=s["revision"], default="0")
    for mid in ("gpt-6-luna", "gpt-6-astra"):
        ok(admin.post("/api/admin/directory/save", json={**body, "model": mid}))
    data = directory(admin)
    first = next(m for m in data["models"] if m["model"] == "gpt-6-luna")
    assert data["defaults"]["text"] == first["id"] and first["tools"] == "vision"


def test_old_config_routes_are_gone(world):
    """旧版配置接口只在测试里挂着，正式站点上没有。"""
    import gateway

    w = world(stock=False)
    paths = {(route.path, method) for route in gateway.create_app(w.settings).routes for method in getattr(route, "methods", None) or ()}
    for path in ("/api/admin/channels", "/api/admin/models", "/api/admin/shared-models", "/api/my-config", "/api/my-config/test"):
        assert not {(path, "GET"), (path, "POST")} & paths
    assert ("/api/my-config/suppliers/{action}", "POST") in paths
