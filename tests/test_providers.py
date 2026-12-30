"""使用内存服务商验证模型切换和授权，不访问外网。"""
import base64
import json
import threading

import pytest

from test_gateway import world, PIC, finished, post, submit, until  # noqa: F401
from test_channels import Gate, Reply, SITE, KEY
from test_personal import enable_and_connect, SETTINGS
import channels
import providers

PATH = "/api/my-config/connections"
CREATE = "/api/create/content"
SECOND = "https://b.example"


class Provider(Gate):
    def __init__(self):
        super().__init__()
        self.requests = []

    def __call__(self, req, timeout=60):
        url = req.full_url
        self.requests.append((url, dict(req.header_items()), req.data))
        if url.endswith("/api/v1/models"):
            return super().__call__(req, timeout)
        if url.endswith("/models"):
            return Reply(200, {"data": [{"id": "custom-1"}, "custom-2"]})
        if url.endswith("/chat/completions"):
            return Reply(200, {"choices": [{"message": {"content": "远景"}}]})
        if url.endswith("/responses"):
            return Reply(200, {"output": [{"content": [{"type": "output_text", "text": "远景"}]}]})
        if url.endswith("/messages"):
            return Reply(200, {"content": [{"type": "text", "text": "远景"}]})
        if url.endswith(":generateContent"):
            return Reply(200, {"candidates": [{"content": {"parts": [{"text": "远景"}]}}]})
        if url.endswith(("/images/generations", "/images/edits")):
            return Reply(200, {"data": [{"b64_json": base64.b64encode(PIC).decode()}]})
        return super().__call__(req, timeout)


def ready(w):
    enable_and_connect(w)
    gate = Provider()
    w.studio.personal_http = gate.http()
    return gate, w.client("小明")


def config(category, **kw):
    return {"category": category, "name": "备用接口" if kw.get("base_url") == SECOND else "主接口", "model": "h3" if category == "video" else "custom-1",
            "protocol": {"text": "chat", "image": "images", "video": "gateway"}[category],
            "base_url": SITE + "/v1", "api_key": KEY, **kw}


def save(a, category, **kw):
    reply = a.post(PATH + "/save", json=config(category, **kw))
    assert reply.status_code == 200, reply.text
    state = a.get(PATH).json()
    return next(m for m in state["models"] if m["id"] == state["defaults"][category])


def generate(a, row):
    return a.post(CREATE, json={**row, "prompt": "山谷"})


def test_switch_every_category_and_reuse(world):
    w = world(stock=False)
    gate, a = ready(w)
    text = save(a, "text")
    image = save(a, "image", reuse=text["id"], api_key="")
    video = save(a, "video", reuse=text["id"], api_key="")
    original = a.get(PATH).json()["defaults"]
    assert len(w.studio.personal.rows["小明"]["credentials"]) == 1
    for category in ("text", "image", "video"):
        changed = save(a, category, model="custom-2")
        assert a.get(PATH).json()["defaults"] == {**original, category: changed["id"]}
        other = save(a, category, model=changed["model"], base_url=SECOND, api_key="second-key")
        assert a.get(PATH).json()["defaults"] == {**original, category: other["id"]}
        if category == "video":
            assert finished(a, submit(a))["channel"] == other["id"]
            assert gate.keys[SECOND + "/v1/videos/generations"] == "Bearer second-key"
        else:
            assert generate(a, other).status_code == 200
            assert gate.requests[-1][0].startswith(SECOND)
            assert gate.requests[-1][1]["Authorization"] == "Bearer second-key"
        first = next(m for m in (text, image, video) if m["category"] == category)
        assert a.post(PATH + "/default", json=first).status_code == 200
        assert a.get(PATH).json()["defaults"] == original
    assert generate(a, text).json()["text"] == "远景"
    asset = generate(a, image).json()["asset"]
    assert a.get("/api/assets/" + asset["id"] + "?full=1").content.startswith(b"\x89PNG")
    assert finished(a, submit(a, seconds="1"))["channel"] == video["id"]
    assert gate.orders[-1][0]["model"] == "h3"
    assert KEY not in a.get(PATH).text and KEY not in a.get("/my-config").text
    assert SITE not in a.get("/api/state").text
    assert KEY not in (w.settings.data / "personal-channels.json").read_text()
    w.studio.stop()
    restored = world(stock=False, users=w.users)
    assert restored.client("小明").get(PATH).json()["defaults"] == original


def test_assistant_returns_plain_text():
    text = "### 提示词\n\n**黄昏**的山谷，`薄雾`弥漫。\n\n- 近景：石桥\n* 远景：雪山\n> 3 * 4 不变"
    assert providers.plain(text) == "提示词\n黄昏的山谷，薄雾弥漫。\n近景：石桥\n远景：雪山\n3 * 4 不变"


def test_picture_ratio_is_written_into_the_request(world):
    w = world(stock=False)
    gate, a = ready(w)
    image = save(a, "image")
    assert a.post(CREATE, json={**image, "prompt": "山谷", "ratio": "9:16"}).status_code == 200
    assert "画面比例 9:16" in json.loads(gate.requests[-1][2])["prompt"]
    assert a.post(CREATE, json={**image, "prompt": "山谷", "ratio": "7:5"}).status_code == 400
    assert a.get("/api/pictures").json()["items"][0]["prompt"] == "山谷"       # 作品里仍是用户写的原话


def test_access_and_rotation(world):
    w = world(stock=False)
    gate, a = ready(w)
    b = w.client("小红")
    text = save(a, "text")
    image = save(a, "image", reuse=text["id"], api_key="")
    assert a.post(PATH + "/save", json={**image, "base_url": SECOND}).status_code == 400
    assert a.post(PATH + "/save", json={**image, "api_key": "image-key"}).status_code == 200
    assert generate(a, image).status_code == 409
    assert generate(a, text).status_code == 200 and gate.requests[-1][1]["Authorization"] == "Bearer " + KEY
    assert not b.get(PATH).json()["models"]
    assert generate(b, text).status_code == 409
    assert b.post(PATH + "/delete", json=text).status_code == 409
    assert post(a, channel=text["id"]).status_code == 400
    video = save(a, "video")
    assert post(b, channel=video["id"]).status_code == 400
    assert post(a, channel=video["id"], revision="old").status_code == 409
    assert a.post(PATH + "/delete", json=text).status_code == 200
    assert "text" not in a.get(PATH).json()["defaults"]
    assert w.client("管理员").post(SETTINGS, json={"allow_personal": False}).status_code == 200
    assert a.get(PATH).status_code == 403 and a.get("/api/state").json()["models"] is None
    assert generate(a, image).status_code == 403
    assert post(a, channel=video["id"]).status_code == 403


def test_video_in_flight_keeps_original_connection(world):
    w = world(stock=False)
    gate, a = ready(w)
    video = save(a, "video")
    event = threading.Event()
    w.studio.personal_http.sleep = lambda _: event.wait(6)
    try:
        jid = submit(a)
        until(lambda: w.studio.jobs[jid].remote)
        save(a, "video", base_url=SECOND)
        assert a.post(PATH + "/delete", json=video).status_code == 409
        assert a.post(PATH + "/save", json={**video, "model": "short"}).status_code == 409
    finally:
        event.set()
    assert finished(a, jid)["channel"] == video["id"]
    assert gate.keys[SITE + "/v1/videos/t-1"] == "Bearer " + KEY
    assert len(gate.orders) == 1


@pytest.mark.parametrize("protocol,auth,path", [
    ("chat", "bearer", "/v1/chat/completions"), ("responses", "bearer", "/v1/responses"),
    ("messages", "x-api-key", "/v1/messages"), ("gemini", "x-goog-api-key", "/v1beta/models/custom-1:generateContent")])
def test_text_contract(protocol, auth, path):
    gate = Provider()
    row = providers.prepare({}, config("text", protocol=protocol, auth=auth))
    assert providers.generate(row, gate.http(), "河流") == "远景"
    url, headers, raw = gate.requests[-1]
    assert url == SITE + path
    assert any(KEY in value for value in headers.values())
    assert "河流" in str(json.loads(raw))


def test_fastai_paths_and_manual_model(world):
    w = world(stock=False)
    gate, a = ready(w)
    url = "https://www.fastaitoken.com"
    response = a.post("/api/my-config/catalog", json=config("text", base_url=url))
    assert response.json()["models"] == ["custom-1", "custom-2"]
    for category, path in (("text", "/v1/chat/completions"), ("image", "/v1/images/generations")):
        row = save(a, category, base_url=url, model="my-model")
        assert generate(a, row).status_code == 200
        assert gate.requests[-1][0] == url + path
        assert json.loads(gate.requests[-1][2])["model"] == "my-model"
    video = save(a, "video", base_url=url, protocol="fastai-video")
    assert video["base_url"] == channels.FAST_VIDEO
    assert finished(a, submit(a))["channel"] == video["id"]
    assert channels.FAST_VIDEO + "/v1/videos/generations" in gate.keys
    assert channels.root(providers.prepare({}, config("video", base_url=url))) == url


def test_backup_model_edit_does_not_switch_default(world):
    gate, a = ready(world(stock=False))
    first = save(a, "text")
    second = save(a, "text", base_url=SECOND)
    assert a.post(PATH + "/save", json={**first, "name": "备用"}).status_code == 200
    assert a.get(PATH).json()["defaults"]["text"] == second["id"]
    words = save(a, "video", model="words")          # 只能文生视频的模型也能用
    assert words["model"] == "words"
    assert not gate.orders


def test_no_key_on_image_download():
    class Download:
        def download(self, url, home, headers):
            assert headers == {} and home == ""
            return 200, "image/jpeg", PIC

    assert providers.image_result({"data": [{"url": SITE + "/pic.jpg"}]}, Download()) == PIC


def test_delete_default_requires_explicit_reselection(world):
    w = world(stock=False)
    gate, a = ready(w)
    kept = save(a, "video")
    video = save(a, "video", base_url=SECOND)
    assert a.post(PATH + "/delete", json=video).status_code == 200
    state = a.get("/api/state").json()
    assert state["needs_choice"] and state["default_channel"] is None
    assert post(a).status_code == 409
    assert not gate.orders and not w.backend.seen
    assert a.post("/api/my-config/default", json={"channel": kept["id"]}).status_code == 200
    assert not a.get("/api/state").json()["needs_choice"]


def test_restart_resumes_saved_video_without_new_order(world):
    w = world(stock=False)
    gate, a = ready(w)
    first = save(a, "video")
    pause = threading.Event()
    w.studio.personal_http.sleep = lambda _: pause.wait(3)
    jid = submit(a)
    try:
        until(lambda: w.studio.jobs[jid].remote)
        save(a, "video", base_url=SECOND, api_key="other-key")
        w.studio.stop()
    finally:
        pause.set()
    until(lambda: jid not in w.studio.lives)
    assert len(gate.orders) == 1
    up = world(stock=False, users=w.users, start=False)
    resumed = Provider()
    up.studio.personal_http = resumed.http()
    up.studio.start()
    assert finished(up.client("小明"), jid)["channel"] == first["id"]
    assert not resumed.orders
    assert resumed.keys[SITE + "/v1/videos/t-1"] == "Bearer " + KEY
