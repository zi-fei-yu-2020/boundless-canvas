"""原生视频适配器和实际网站启动路径。所有网络均由内存服务模拟。"""
import base64
import json
import threading

import pytest

from test_gateway import world, PIC, finished, post, submit, until  # noqa
import gateway
import legacy
from test_providers import Provider, Reply, SITE, KEY, SETTINGS, save
from test_boards import image_card, new_board, upload
from test_board_graph import project
from test_board_shots import shot
from test_screenplay import act, preview, wait, ok


def application(w):
    w.settings.backend = "colab"  # 升级时可能残留旧环境变量
    w.settings.manual_gpu = True
    w.app = gateway.create_app(w.settings)
    legacy.mount(w.app)
    w.studio = w.app.state.studio
    return w


class Native(Provider):
    def __init__(self, kind, failure=False):
        super().__init__()
        self.kind = kind
        self.failure = failure
        self.polls = []

    def __call__(self, req, timeout=60):
        url = req.full_url
        if req.get_method() == "POST":
            self.orders.append((url, json.loads(req.data)))
            return Reply(200, {"request_id": "grok-42"} if self.kind == "grok" else {"id":"ark-42"})
        if url.endswith("-42"):
            self.polls.append(url)
            if self.failure:
                return Reply(200, {"status":"failed", "error":{"message":"请求被拒绝"}})
            if len(self.polls) == 1:
                return Reply(200, {"status":"pending"})
            video = SITE + "/files/ok.mp4"
            return Reply(200, {"status":"done", "video":{"url":video, "respect_moderation":True}}
                         if self.kind == "grok" else {"status":"succeeded", "content":{"video_url":video}})
        return super().__call__(req, timeout)


@pytest.mark.parametrize("kind,model,base,create,poll", [
    ("grok","grok-imagine-video", "/proxy/v1","/proxy/v1/videos/generations","/proxy/v1/videos/grok-42"),
    ("seedance","doubao-seedance-2-0-260128", "/api/v3","/api/v3/contents/generations/tasks",
     "/api/v3/contents/generations/tasks/ark-42"),
    ("seedance","ep-123","/proxy/api/v3/contents/generations/tasks","/proxy/api/v3/contents/generations/tasks",
     "/proxy/api/v3/contents/generations/tasks/ark-42")])
@pytest.mark.parametrize("personal",[True, False])
def test_native_video(world, kind, model, base, create, poll, personal):
    w = application(world(stock=False, start=False))
    gate = Native(kind)
    w.studio.http = w.studio.personal_http = gate.http()
    w.studio.start()
    a, c = w.client("管理员"), w.client("小明")
    if personal:
        ok(a.post(SETTINGS,json={"allow_personal":True}))
        row = save(c, "video", model=model, protocol=kind, base_url=SITE+base)
    else:
        row = ok(a.post("/api/admin/channels",json=dict(kind=kind, base_url=SITE+base, model=model,
                                                       api_key=KEY, name="测试接口")))
    cid = row["id"]
    state = ok(c.get("/api/state"))
    assert KEY not in str(state) and SITE not in str(state)
    assert state["channels"][0]["max_refs"] == 0
    assert post(c,channel=cid,seconds="31").status_code == 400
    assert c.post("/api/jobs",data={"prompt":"春天","channel":cid},
                  files=[("image",("a.jpg",PIC)),("ref",("b.jpg",PIC))]).status_code == 400
    assert not gate.orders
    jid = submit(c,channel=cid,revision=row["revision"],seconds="6",resolution="720p")
    assert finished(c,jid)["channel"] == cid
    (address, body), = gate.orders
    assert not gate.uploads and address == SITE + create
    assert gate.polls == [SITE + poll] * 2
    assert body["model"] == model and body["duration"] == 6 and body["resolution"] == "720p"
    if kind == "seedance":
        assert body["content"][0]["text"] == "猫转头"
        assert body["content"][1]["role"] == "first_frame"
        image = body["content"][1]["image_url"]["url"]
    else:
        assert body["prompt"] == "猫转头"
        image = body["image"]["url"]
    assert image.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(image.split(",")[1]) == w.studio.image_path(w.studio.jobs[jid]).read_bytes()
    assert w.studio.video_path(w.studio.jobs[jid]).read_bytes() == gate.video
    if kind == "seedance":
        assert body["ratio"] == "adaptive"


def test_legacy_gpu_default_needs_new_choice_and_old_routes_are_gone(world):
    w = application(world(stock=False, start=False))
    w.studio.personal.update(w.studio.config.users["小明"], default="")      # 旧版本里选的是显卡
    w.studio.start()
    a, c = w.client("管理员"), w.client("小明")
    assert a.post(SETTINGS,json={"use_gpu":True}).status_code == 400
    assert a.post("/api/gpu/start",json={}).status_code == 404
    for page in ("/admin","/admin/users","/my-config","/board","/"):
        assert "显卡" not in a.get(page).text
    assert not c.get("/api/state").json()["online"]
    gate = Native("grok")
    w.studio.http = gate.http()
    row = ok(a.post("/api/admin/channels",json=dict(kind="grok",base_url=SITE,model="grok-imagine-video",
                                                    api_key=KEY,name="测试接口")))
    assert c.get("/api/state").json()["needs_choice"]
    assert post(c).status_code == 409 and post(c,channel="gpu").status_code == 409
    assert not gate.orders
    ok(c.post("/api/my-config/default",json={"channel":row["id"]}))
    finished(c,submit(c))
    assert len(gate.orders) == 1


def test_native_batch_failure_and_legacy_config(world):
    w = application(world(stock=False, start=False))
    gate = Native("seedance", failure=True)
    w.studio.http = gate.http()
    a,c = w.client("管理员"),w.client("小明")
    model = ok(a.post("/api/admin/channels",json=dict(name="方舟",kind="seedance",base_url=SITE,
                                                      api_key=KEY,model="ep-example")))
    path = "/api/boards/" + new_board(c)
    ok(c.post(path,json=project([image_card(upload(c)["id"])],shots=[
        shot("shot01",action="雾散",image="aaaaaa01",images=["aaaaaa01"])])))
    assert c.post(path+"/batches/preview",json=dict(rev=2,shots=["shot01"],operation="video",fallback="gpu")).status_code == 409
    p = preview(c,path,"video",model,["shot01"])
    act(c,path,"confirm",p)
    wait(c,path,p,["failed"])
    assert len(gate.orders)==1


def test_grok_resume_does_not_resubmit(world):
    w = application(world(stock=False, start=False))
    a = w.client("管理员")
    row = save(a,"video",protocol="grok",model="grok-imagine-video")
    gate = Native("grok")
    release = threading.Event()
    w.studio.personal_http = gate.http()
    w.studio.personal_http.sleep = lambda _: release.wait(2)
    jid = submit(a,channel=row["id"])
    until(lambda: w.studio.jobs[jid].remote)
    w.studio.stop()
    release.set()
    until(lambda: jid not in w.studio.lives)
    application(w)
    fresh = Native("grok")
    w.studio.personal_http = fresh.http()
    w.studio.start()
    finished(w.client("管理员"),jid)
    assert len(gate.orders)==1 and not fresh.orders and fresh.polls
