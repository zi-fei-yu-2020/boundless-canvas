"""图片原件、来源、跨账号隔离和画布引用，全程使用本地模拟。"""
from email.parser import BytesParser
from email.policy import default
from io import BytesIO
import threading

import pytest
from PIL import Image

from test_gateway import world, finished, submit  # noqa: F401
from test_providers import ready, save, generate, CREATE, SETTINGS, KEY
import boards


def upload(c, color):
    buf = BytesIO()
    Image.new("RGBA", (180, 240), color).save(buf, "PNG")
    response = c.post("/api/assets?original=true", files={"image": ("ref.png", buf.getvalue())})
    assert response.status_code == 200, response.text
    return response.json()


def picture(c, model, *ids):
    return c.post(CREATE, json={**model, "prompt": "改成深夜", "sources": list(ids)})


def test_transparent_upload_and_ordered_edits(world):
    w = world()
    gate, a = ready(w)
    red = upload(a, (255, 0, 0, 128))
    blue = upload(a, (0, 0, 255, 255))
    path = "/api/assets/" + red["id"]
    first = a.get(path + "?full=1")
    assert first.headers["content-type"] == "image/png"
    assert Image.open(BytesIO(first.content)).getpixel((1, 1)) == (255, 0, 0, 128)
    assert a.get(path).headers["content-type"] == "image/jpeg"
    row = save(a, "image", protocol="images-multi")
    ids = [blue["id"], red["id"]]
    edited = picture(a, row, *ids).json()["asset"]
    assert edited["sources"] == ids and edited["id"] not in ids
    url, headers, raw = gate.requests[-1]
    assert url.endswith("/v1/images/edits")
    form = BytesParser(policy=default).parsebytes(
        ("Content-Type: " + headers["Content-type"] + "\r\n\r\n").encode() + raw)
    parts = list(form.iter_parts())
    assert [p.get_param("name", header="content-disposition") for p in parts] == [
        "model", "prompt", "n", "image[]", "image[]"]
    assert parts[1].get_payload(decode=True).decode() == "改成深夜"
    assert parts[-1].get_payload(decode=True) == first.content
    next_version = picture(a, row, edited["id"]).json()["asset"]
    assert b'name="image";' in gate.requests[-1][2]
    assert next_version["sources"] == [edited["id"]]
    assert a.get(path + "?full=1").content == first.content
    assert KEY not in a.get("/api/pictures").text
    w.studio.stop()
    restored = world(users=w.users).client("小明")
    assert restored.get("/api/pictures/" + edited["id"]).json()["sources"] == ids
    assert restored.get(path + "?full=1").content == first.content


@pytest.mark.parametrize("legacy", ["images", "images-edit", "images-multi"])
def test_one_image_model_routes_by_input_even_for_legacy_settings(world, legacy):
    w = world()
    gate, a = ready(w)
    model = save(a, "image", model="gpt-image-2", protocol="auto")
    # 模拟升级前保存的配置，无需重新添加模型。
    w.studio.personal.rows["小明"]["bindings"][model["id"]]["protocol"] = legacy
    state = a.get("/api/state").json()["models"]
    row = next(m for m in state["models"] if m["id"] == model["id"])
    assert row["max_refs"] == 4 and row["protocol"] == "images-multi"
    ids = [upload(a, color)["id"] for color in ("red", "blue", "white", "black")]
    for n in (0, 1, 2, 4):
        reply = picture(a, row, *ids[:n])
        assert reply.status_code == 200, reply.text
        assert reply.json()["asset"]["sources"] == ids[:n]
        path, _, data = gate.requests[-1]
        assert path.endswith("/images/edits" if n else "/images/generations")
        if n:
            assert data.count(b'name="image[]";' if n > 1 else b'name="image";') == n
    assert len(gate.requests) == 4


def test_missing_edit_endpoint_keeps_the_images_when_trying_chat(world, monkeypatch):
    w = world()
    gate, a = ready(w)
    model = save(a, "image", model="gpt-image-2", protocol="auto")
    ref = upload(a, "red")
    calls = []

    def missing(method, url, *args, **kwargs):
        calls.append((method, url, str(args)))
        return 404, {}

    monkeypatch.setattr(w.studio.personal_http, "request", missing)
    response = picture(a, model, ref["id"])
    assert response.status_code == 400 and "编辑接口" in response.json()["error"]
    assert [c[1].split("/v1")[1] for c in calls] == ["/images/edits", "/chat/completions"]
    assert "data:image/png;base64," in calls[1][2]          # 换接口时参考图照样带上


def test_gallery_pages_favorites_permissions_and_board(world):
    w = world()
    gate, a = ready(w)
    b = w.client("小红")
    row = save(a, "image")
    photos = [generate(a, row).json()["asset"] for _ in range(7)]
    aid = photos[-1]["id"]
    path = "/api/pictures/" + aid
    assert len(a.get("/api/pictures").json()["items"]) == 6
    assert a.get("/api/pictures?page=2").json()["items"] == photos[:1]
    assert b.get("/api/pictures").json()["total"] == 0
    assert b.get(path).status_code == 404
    assert b.post(path + "/favorite", json={"favorite": True}).status_code == 404
    assert b.post(path + "/board", json={"name": "别人的图"}).status_code == 404
    assert b.get("/api/assets/" + aid + "?full=1").status_code == 404
    assert a.post(path + "/favorite", json={"favorite": True}).status_code == 200
    assert a.get("/api/pictures?favorites=true").json()["total"] == 1
    target = a.post(path + "/board", json={"name": "分镜一"}).json()["id"]
    board_path = "/api/boards/" + target
    assert a.post(path + "/board", json={"board": target}).status_code == 200
    assert len(a.get(board_path).json()["cards"]) == 1
    assert a.post("/api/pictures/" + photos[0]["id"] + "/board", json={"board": target}).status_code == 200
    assert [r["asset"] for r in a.get(board_path).json()["cards"]] == [aid, photos[0]["id"]]
    admin = w.client("管理员")
    assert admin.post(SETTINGS, json={"allow_personal": False}).status_code == 200
    assert a.get(path).json()["favorite"]
    assert a.get("/api/pictures").json()["total"] == 7
    assert generate(a, row).status_code == 403
    assert finished(a, submit(a, from_asset=aid))["status"] == "done"


def test_invalid_sources_never_submit(world):
    gate, a = ready(w := world())
    other = upload(w.client("小红"), "white")
    first, second = upload(a, "black"), upload(a, "white")
    plain = save(a, "image", model="dall-e-3")
    single = save(a, "image", model="dall-e-2", protocol="images-edit")
    multi = save(a, "image", model="many", protocol="images-multi")
    assert picture(a, plain, first["id"]).status_code == 400
    assert picture(a, single, first["id"], second["id"]).status_code == 400
    assert picture(a, multi, first["id"], first["id"]).status_code == 400
    assert picture(a, multi, other["id"]).status_code == 404
    assert picture(a, multi, *list("abcde")).status_code == 400
    assert not gate.requests


def test_failed_save_and_concurrent_limit(world, monkeypatch):
    w = world()
    gate, a = ready(w)
    row = save(a, "image")
    root = w.settings.data / "assets"
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError("disk full")
        patch.setattr(boards.Boards, "_save", fail)
        assert generate(a, row).status_code == 500
    assert not list(root.iterdir())
    monkeypatch.setattr(boards, "MAX_ASSETS", 1)
    started, release = threading.Event(), threading.Event()
    call = w.studio.personal_http.request

    def slow(*args, **kwargs):
        started.set()
        release.wait(5)
        return call(*args, **kwargs)

    monkeypatch.setattr(w.studio.personal_http, "request", slow)
    worker = threading.Thread(target=generate, args=(a, row))
    worker.start()
    try:
        assert started.wait(3)
        assert generate(w.client("小明"), row).status_code == 429
    finally:
        release.set()
        worker.join(5)
    assert len(gate.requests) == 2
    assert a.get("/api/pictures").json()["total"] == 1
