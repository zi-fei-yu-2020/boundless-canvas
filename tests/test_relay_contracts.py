"""中转返回的常见格式。全部走内存服务，不使用外部凭据。"""
import base64
import json

import pytest
from PIL import Image

from test_gateway import world, PIC, finished, picture, submit  # noqa: F401
from test_channels import Gate, KEY, Reply, SITE
from test_providers import CREATE, Provider, SETTINGS, generate, ready, save
from test_video_protocols import application
import channels
import picture_editor


class Gemini(Provider):
    def __init__(self, field):
        super().__init__()
        self.field = field

    def __call__(self, req, timeout=60):
        if not req.full_url.endswith("/custom-1:generateContent"):
            return super().__call__(req, timeout)
        body = json.loads(req.data)
        if "generationConfig" not in body:
            return super().__call__(req, timeout)
        self.orders.append((req.full_url, dict(req.header_items()), body))
        mime = "mimeType" if self.field == "inlineData" else "mime_type"
        parts = [{"text": "完成"}, {"thought": True, self.field: {mime: "image/png", "data": "AA=="}},
                 {self.field: {mime: "image/jpeg", "data": base64.b64encode(PIC).decode()}}]
        return Reply(200, {"candidates": [{"content": {"parts": parts}}]})


@pytest.mark.parametrize("field", ["inlineData", "inline_data"])
def test_gemini_picture_and_text(world, field):
    w = world(stock=False)
    _, c = ready(w)
    gate = Gemini(field)
    w.studio.personal_http = gate.http()
    row = save(c, "image", protocol="gemini", auth="x-goog-api-key")
    asset = generate(c, row).json()["asset"]["id"]
    url, headers, body = gate.orders[0]
    assert url == SITE + "/v1beta/models/custom-1:generateContent"
    assert headers["X-goog-api-key"] == KEY and "Authorization" not in headers
    assert body["generationConfig"]["responseModalities"] == ["TEXT", "IMAGE"]
    assert body["contents"][0]["parts"] == [{"text": "山谷"}]
    data = {**row, "prompt": "下雨", "sources": [asset]}
    assert c.post(CREATE, json=data).status_code == 200
    ref = gate.orders[1][2]["contents"][0]["parts"][1]["inlineData"]
    assert ref["mimeType"] == "image/png"
    assert base64.b64decode(ref["data"]) == c.get("/api/assets/" + asset + "?full=1").content
    assert c.post(CREATE, json={**data, "sources": list("abcde")}).status_code == 400
    text = save(c, "text", protocol="gemini")
    assert generate(c, text).json()["text"] == "远景"
    assert c.post(CREATE, json={**data, **text}).status_code == 400
    assert len(gate.orders) == 2


@pytest.mark.parametrize("code,detail,expected,hint", [
    (403, "verification required", 403, "验证"), (429, "quota exceeded", 429, "额度"),
    (429, "The usage limit has been reached", 429, "额度"),
    (429, "busy", 429, "限流"), (404, "model missing", 400, "路径"),
    (403, "insufficient balance", 402, "余额")])
def test_provider_errors(world, code, detail, expected, hint):
    w = world(stock=False)
    _, c = ready(w)
    row = save(c, "image", protocol="gemini")
    gate = Gate(order=Reply(code, {"error": {"message": detail + " " + KEY}}))
    w.studio.personal_http = gate.http()
    r = generate(c, row)
    assert r.status_code == expected and hint in r.json()["error"] and KEY not in r.text
    assert len(gate.orders) == 1


@pytest.mark.parametrize("personal", [True, False])
def test_json_order_and_resume(world, personal, tmp_path):
    w = application(world(start=False))
    gate = Gate({"status": "completed", "result_url": SITE + "/files/a.mp4"})
    w.studio.http = w.studio.personal_http = gate.http()
    w.studio.start()
    a, c = w.client("管理员"), w.client("小明")
    model = "minimax-h3-time"
    if personal:
        assert a.post(SETTINGS, json={"allow_personal": True}).status_code == 200
        row = save(c, "video", model=model, protocol="videos-json")
    else:
        row = a.post("/api/admin/channels", json=dict(name="中转", kind="videos-json", model=model,
                                                     base_url=SITE+"/v1", api_key=KEY)).json()
    jid = submit(c, image=picture(1600, 900), channel=row["id"], seconds="6", resolution="768p")
    assert finished(c, jid)["channel"] == row["id"]
    job = w.studio.jobs[jid]
    image = "data:image/jpeg;base64," + base64.b64encode(w.studio.image_path(job).read_bytes()).decode()
    assert [url for method, url in gate.calls if method == "POST"] == [SITE + "/v1/videos"]
    assert gate.orders[0][0] == dict(model=model, prompt="猫转头", duration=6, seconds="6",
                                    resolution="768P", ratio="16:9", input_reference=image,
                                    content=[{"type": "text", "text": "猫转头"},
                                             {"type": "image_url", "role": "first_frame", "image_url": {"url": image}}])
    assert job.remote == "t-1"
    channels.run(dict(kind="videos-json", api_key=KEY, base_url=SITE, auth="bearer"),
                 dict(task=job.remote, timeout=20, stop=lambda: False), tmp_path/"again.mp4",
                 lambda *args: None, lambda phase: None, gate.http())
    assert gate.calls.count(("GET", SITE + "/v1/videos/t-1")) == 2 and len(gate.orders) == 1
    assert (tmp_path/"again.mp4").read_bytes() == w.studio.video_path(job).read_bytes() == gate.video


@pytest.mark.parametrize("code,detail,hint", [
    (403, "insufficient balance", "余额"), (400, "not served by this plugin", "路由"),
    (429, "Too many video generations in progress for this team", "并发额度"),
    (404, "not found", "路径"), (402, "payment required", "余额")])
def test_video_rejection_no_reorder(tmp_path, code, detail, hint):
    gate = Gate(order=Reply(code, {"error": {"message": detail + " " + KEY}}))
    image = tmp_path / "frame.jpg"
    image.write_bytes(PIC)
    row = dict(kind="videos-json", api_key=KEY, base_url=SITE, auth="bearer", model="custom", resolutions=["720p"])
    spec = dict(stop=lambda: False, prompt="桥", width=768, height=1344, seconds=6, image=image)
    with pytest.raises(channels.Rejected) as exc:
        channels.run(row, spec, tmp_path/"a.mp4", lambda *args: None, lambda phase: None, gate.http())
    assert hint in exc.value.user_message and KEY not in exc.value.user_message
    # 只有明确“忙、没受理”的才会替用户排队再交，其余一次就停
    assert (len(gate.orders) > 1) == (code == 429) and gate.orders[0][0]["ratio"] == "9:16"


def test_expand_feather_only_in_added_area():
    source = Image.linear_gradient("L").convert("RGBA")
    out = Image.new("RGBA", (320, 320), "red")
    out.paste(source, (32, 32))
    picture_editor.extend_boundary(out, source, (32, 32))
    assert out.crop((32, 32, 288, 288)).tobytes() == source.tobytes()
    assert out.getpixel((31, 100)) == source.getpixel((0, 68))
    assert out.getpixel((288, 100)) == source.getpixel((255, 68))
    assert out.getpixel((2, 100)) == (255, 0, 0, 255)


@pytest.mark.parametrize("resume", [False, True])
def test_json_content_download_after_completion(tmp_path, resume):
    class ContentGate(Gate):
        def __call__(self, req, timeout=60):
            if req.full_url.endswith("/content"):
                self.calls.append((req.get_method(), req.full_url))
                assert req.get_header("Authorization") == "Bearer " + KEY
                return Reply(200, self.video, "video/mp4")
            return super().__call__(req, timeout)

    gate = ContentGate({"status": "processing", "progress": 40},
                       {"status": "completed", "id": "t-1", "progress": 100})
    row = dict(kind="videos-json", api_key=KEY, base_url=SITE + "/proxy/v1", auth="bearer",
               model="grok-imagine-video", resolutions=["720p"])
    image = tmp_path / "first.jpg"
    image.write_bytes(PIC)
    spec = dict(task="t-1" if resume else "", timeout=20, stop=lambda: False, image=image,
                prompt="纸船过桥", width=1280, height=720, seconds=6)
    channels.run(row, spec, tmp_path/"clip.mp4", lambda *args: None, lambda phase: None, gate.http())
    assert len(gate.orders) == (0 if resume else 1)
    url = SITE + "/proxy/v1/videos/t-1"
    assert gate.calls[-3:] == [("GET", url), ("GET", url), ("GET", url + "/content")]
    assert (tmp_path/"clip.mp4").read_bytes() == gate.video


def test_json_failed_order_never_fetches_content(tmp_path):
    gate = Gate({"status": "failed", "fail_reason": "模型暂不可用"})
    row = dict(kind="videos-json", api_key=KEY, base_url=SITE, auth="bearer")
    with pytest.raises(channels.Rejected, match="模型暂不可用"):
        channels.run(row, dict(task="t-1", timeout=20, stop=lambda: False), tmp_path/"clip.mp4",
                     lambda *args: None, lambda phase: None, gate.http())
    assert gate.calls == [("GET", SITE + "/v1/videos/t-1")]


def test_large_video_reference_has_bounded_payload(tmp_path):
    from io import BytesIO
    import video_protocols

    path = tmp_path / "detailed.jpg"
    Image.effect_noise((1672, 941), 110).convert("RGB").save(path, "JPEG", quality=95)
    original = path.read_bytes()
    assert len(original) > video_protocols.JSON_FRAME_LIMIT
    row = dict(kind="videos-json", model="grok-imagine-video-1.5", resolutions=["720p"])
    _, body = video_protocols.generate(SITE, row, dict(prompt="海岸电车", seconds=6, width=1344,
                                                     height=768, image=path))
    data = base64.b64decode(body["input_reference"].split(",")[1])
    assert len(json.dumps(body).encode()) < 2 * 1024 * 1024
    assert Image.open(BytesIO(data)).format == "JPEG"
    assert body["content"][1]["image_url"]["url"] == body["input_reference"]
    assert path.read_bytes() == video_protocols.frame_bytes("grok", path) == original
