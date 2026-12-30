"""视频输入识别和权限。使用本地模拟供应商，不访问收费服务。"""
import io
import wave
from urllib.parse import urlsplit

import pytest

from test_board_graph import project
from test_board_shots import shot
from test_boards import new_board, color_clip
from test_gateway import PIC, finished, submit, until, world as world
from test_model_discovery import Media, configured, MX
from test_screenplay import act, preview, wait, ok
from basics import Fail
import video_protocols as video


def test_text_and_retry_without_fake_image(world, tmp_path):
    w = world(stock=False)
    gate = Media()
    path = tmp_path / "clip.mp4"
    color_clip(path, (0, 100, 80))
    gate.video = path.read_bytes()
    model = configured(w, gate, "minimax-h3-turbo")
    c = w.client("小明")
    jid = submit(c, image=None, channel=model["id"], ratio="9:16", seconds="3")
    result = finished(c, jid)
    assert result["mode"] == "text" and not result["has_image"]
    assert not w.studio.image_path(w.studio.jobs[jid]).exists()
    assert c.get("/api/jobs/" + jid + "/frame").content.startswith(b"\xff\xd8")
    assert gate.orders[0][1]["content"] == [{"type": "text", "text": "猫转头"}]
    assert gate.orders[0][1]["ratio"] == "9:16"
    finished(c, submit(c, image=None, channel=model["id"], from_job=jid))
    assert gate.orders[1][1]["content"] == gate.orders[0][1]["content"]


@pytest.mark.parametrize("count,selected,roles", [
    (1, "last", ["last_frame"]),
    (2, "", ["first_frame", "last_frame"]),
    (2, "reference", ["reference_image"] * 2),
    (9, "", ["reference_image"] * 9),
])
def test_auto_image_roles(world, count, selected, roles):
    w = world(stock=False)
    w.settings.public_url = "https://canvas.example"
    gate = Media(blocked=True)
    mid = configured(w, gate, "minimax-h3-turbo")["id"]
    c = w.client("小明")
    files = [("image", ("a.jpg", PIC))] + [("ref", ("b.jpg", PIC))] * (count - 1)
    res = c.post("/api/jobs", data=dict(prompt="日出", mode=selected, channel=mid), files=files)
    assert res.status_code == 202, res.text
    jid = res.json()["id"]
    try:
        until(lambda: gate.polls)
        items = gate.orders[0][1]["content"][:-1]
        assert [x["role"] for x in items] == roles
        urls = {urlsplit(x["image_url"]["url"]).path for x in items}
        assert len(urls) == count
        assert all(w.client().get(url).status_code == 200 for url in urls)
    finally:
        gate.ready.set()
    finished(c, jid)
    assert all(w.client().get(url).status_code == 404 for url in urls)


def test_mixed_inputs_are_temporary_and_owned(world, tmp_path):
    w = world(stock=False)
    w.settings.public_url = "https://canvas.example"
    gate = Media(blocked=True)
    mid = configured(w, gate, "minimax-h3-turbo")["id"]
    c = w.client("小明")
    movie = tmp_path / "clip.mp4"
    color_clip(movie, (25, 30, 45))
    sound = io.BytesIO()
    with wave.open(sound, "wb") as stream:
        stream.setparams((1, 2, 8000, 0, "NONE", ""))
        stream.writeframes(bytes(16000))
    files = [("image", ("a.jpg", PIC)), ("ref", ("b.jpg", PIC)),
             ("video", ("c.mp4", movie.read_bytes())), ("audio", ("d.wav", sound.getvalue()))]
    fields = dict(prompt="海浪", channel=mid)
    for extra in (dict(mode="pair"), dict(ratio="99:1"), dict(mode="text")):
        assert c.post("/api/jobs", data={**fields, **extra}, files=files).status_code == 400
    assert c.post("/api/jobs", data=fields, files={"video": ("fake.mp4", PIC)}).status_code == 400
    assert not gate.orders
    res = c.post("/api/jobs", data=fields, files=files)
    assert res.status_code == 202, res.text
    jid = res.json()["id"]
    try:
        until(lambda: gate.polls)
        items = gate.orders[0][1]["content"][:-1]
        assert [x["role"] for x in items] == ["reference_image"] * 2 + ["reference_video", "reference_audio"]
        paths = [urlsplit(x[x["type"]]["url"]).path for x in items]
        assert w.client().get(paths[-1]).content == sound.getvalue()
        assert w.client().get(paths[-2]).content == movie.read_bytes()
        assert "/api/media-frame/" not in c.get("/api/state").text
    finally:
        gate.ready.set()
    job = finished(c, jid)
    assert job["audios"] == job["videos"] == 1
    assert w.client().get(paths[-1]).status_code == 404
    root = "/api/jobs/" + jid
    assert c.get(root + "/input/audio/1").content == sound.getvalue()
    assert w.client("小红").get(root + "/input/video/1").status_code == 404
    paths = w.studio.input_paths(w.studio.jobs[jid])
    ok(c.post(root + "/delete"))
    assert not any(p.exists() for group in paths.values() for p in group)


def test_input_limits_follow_provider_and_protocol(tmp_path):
    m = dict(kind="media-task", model="minimax-h3-turbo", base_url=MX)
    assert video.capabilities(m)["videos"] == 3
    with pytest.raises(Fail):
        video.input_mode(dict(m, kind="videos-json"), 2)
    assert video.capabilities(dict(m, base_url="https://other.example"))["provisional"]
    xai = dict(kind="grok", model="grok-imagine-video-1.5", base_url="https://api.x.ai")
    assert video.input_mode(xai, 2) == "pair"
    assert video.input_mode(xai, 14) == "reference"
    with pytest.raises(Fail):
        video.input_mode(m, 10)
    with pytest.raises(Fail):
        video.input_mode(xai, 15)
    with pytest.raises(Fail):
        video.input_mode(xai, 2, resolution="1080p")
    with pytest.raises(Fail):
        video.input_mode(dict(xai, base_url="https://other.example"), 2)
    path = tmp_path / "a.jpg"
    path.write_bytes(PIC)
    spec = dict(prompt="山谷", seconds=5, resolution="720p", image=path, refs=[path], mode="pair")
    _, body = video.generate(xai["base_url"], xai, spec)
    assert body["image"]["url"].startswith("data:image/jpeg;base64,")
    assert body["last_frame"]["url"] == body["image"]["url"] and "reference_images" not in body
    ark = dict(kind="seedance", model="doubao-seedance-2-0-260128", base_url="https://ark.cn-beijing.volces.com")
    assert video.input_mode(ark, 0, videos=1, audios=1) == "reference"
    with pytest.raises(Fail):
        video.input_mode(ark, 0, audios=1)
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"clip")
    _, body = video.generate(ark["base_url"], ark, dict(prompt="火车", mode="reference", video_paths=[clip], seconds=5))
    assert body["content"][1]["video_url"]["url"] == "data:video/mp4;base64,Y2xpcA=="
    relay = dict(kind="videos-json", model="grok-imagine-video-1.5", base_url="https://other.example")
    assert video.input_mode(relay, 0) == "text"
    _, body = video.generate(relay["base_url"], relay, dict(prompt="海浪", mode="text", width=1280, height=720, seconds=5))
    assert "input_reference" not in body and len(body["content"]) == 1
    for row in (xai, dict(kind="seedance", model="doubao-seedance-2-0-260128",
                          base_url="https://ark.cn-beijing.volces.com")):
        assert video.input_mode(row, 0) == "text"
        _, body = video.generate(row["base_url"], row, dict(prompt="山谷", seconds=5, ratio="9:16", mode="text"))
        assert "image" not in body and "image_url" not in str(body)


def test_storyboard_text_without_first_frame(world):
    w = world(stock=False)
    gate = Media()
    model = configured(w, gate, "minimax-h3-turbo")
    c = w.client("小明")
    path = "/api/boards/" + new_board(c)
    ok(c.post(path, json=project([], shots=[shot("shot01", action="汽笛响起"), shot("shot02", action="驶出站台")])))
    args = dict(shot="shot01", operation="video", id=model["id"], rev=2)
    assert not ok(c.post(path + "/plan", json=args))["first"]
    jid = ok(c.post(path + "/shot-video", json=args))["id"]
    assert finished(c, jid)["mode"] == "text"
    plan = preview(c, path, "video", model, ["shot02"])
    act(c, path, "confirm", plan)
    wait(c, path, plan, ["done"])
    assert len(gate.orders) == 2
