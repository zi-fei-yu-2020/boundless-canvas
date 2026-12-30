"""全过程只使用内存服务商。"""
import io
import json
import threading

import pytest

from test_gateway import world, until  # noqa
from test_providers import Provider, Reply, ready, save, KEY, SETTINGS
from test_boards import new_board, color_clip, near
from test_board_shots import shot
from test_board_graph import project


class Scripted(Provider):
    def __init__(self):
        super().__init__()
        self.answer = None

    def __call__(self, req, timeout=60):
        if req.full_url.endswith("/chat/completions") and self.answer:
            return Reply(200, {"choices": [{"message": {"content": self.answer}}]})
        return super().__call__(req, timeout)


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def drafts(c, path, gate):
    model = save(c, "text")
    data = {"seconds": 15, "count": 3, "idea": "山间列车", "id": model["id"], "revision": model["revision"],
            "style": "水墨", "ratio": "16:9", "token": "script01", "rev": 1}
    for stage, value in [("story", "一辆列车经过河畔。"), ("assets", [{"kind": "scene", "name": "河畔"}]),
                         ("shots", [dict(name=x, action=x, refs=["河畔"], seconds=5) for x in ("进站", "停靠", "离开")])]:
        gate.answer = json.dumps({stage: value})
        data.update(ok(c.post(path + "/script", json={**data, "stage": stage})))
    gate.answer = None
    assert not ok(c.get(path))["shots"]
    return {**data, "stage": "apply"}


def test_script_validation_and_receipt(world):
    w = world(stock=False)
    _, c = ready(w)
    path = "/api/boards/" + new_board(c)
    gate = Scripted()
    w.studio.personal_http = gate.http()
    data = drafts(c, path, gate)
    gate.answer = "bad"
    assert c.post(path+"/script", json={**data, "stage": "shots"}).status_code == 502
    for patch in ({"seconds": 3}, {"name": "停靠"}, {"refs": ["其他"]}, {"action": ""}, {"bad": True}):
        bad = [{**data["shots"][0], **patch}, *data["shots"][1:]]
        assert c.post(path+"/script", json={**data, "shots": bad}).status_code == 400
    assert c.get(path).json()["rev"] == 1
    first = ok(c.post(path+"/script", json=data))
    assert ok(c.post(path+"/script", json=data)) == first
    assert c.post(path+"/script", json={**data, "style": ""}).status_code == 409
    assert len(c.get(path).json()["shots"]) == 3
    assert not gate.orders


def preview(c, path, op, model, ids, **opts):
    return ok(c.post(path+"/batches/preview", json=dict(operation=op, shots=ids, rev=c.get(path).json()["rev"],
                                                       fallback=model["id"], **opts)))


def act(c, path, action, plan):
    return ok(c.post(path+"/batches/"+action, json={"id": plan["id"], "rev": c.get(path).json()["rev"]}))


def wait(c, path, plan, expected):
    def batch():
        return next(b for b in ok(c.get(path+"/batches"))["batches"] if b["id"] == plan["id"])
    until(lambda: [i["status"] for i in batch()["items"]] == expected)
    return batch()


def adopt(c, path, field):
    b = ok(c.get(path))
    for item in b["shots"]:
        if item[field+"s"]:
            item[field] = item[field+"s"][-1]
    ok(c.post(path, json=b))
    return b


def test_three_shots_retry_and_tail(world, tmp_path):
    av = pytest.importorskip("av")
    w = world(stock=False)
    _, c = ready(w)
    path = "/api/boards/" + new_board(c)
    barrier = threading.Barrier(2, timeout=5)

    class Film(Scripted):
        failed = False

        def __call__(self, req, timeout=60):
            if req.full_url.endswith("/videos/generations"):
                prompt = json.loads(req.data)["prompt"]
                if "进站" in prompt and not self.failed:
                    self.failed = True
                    barrier.wait()
                    return Reply(400, {"error": "内容不合规"})
                if "离开" in prompt:
                    barrier.wait()
            return super().__call__(req, timeout)

    gate = Film()
    w.studio.personal_http = gate.http()
    data = drafts(c, path, gate)
    ok(c.post(path+"/script", json=data))
    ids = [s["id"] for s in c.get(path).json()["shots"]]
    for op, model in [("text", data), ("image", save(c, "image"))]:
        p = preview(c, path, op, model, ids[::2])
        assert p["count"] == p["unknown"] == 2 and p["seconds"] == 10
        act(c, path, "confirm", p)
        wait(c, path, p, ["done", "done"])
        act(c, path, "collect", p)
        act(c, path, "collect", p)
    b = adopt(c, path, "image")
    assert b["shots"][0]["imagePrompt"] == "远景"
    video = save(c, "video")
    clip = tmp_path / "clip.mp4"
    color_clip(clip, "blue")
    gate.video = clip.read_bytes()
    p = preview(c, path, "video", video, ids, tails=[ids[1]])
    assert not gate.orders and "waiting" == p["items"][1]["status"]
    act(c, path, "confirm", p)
    act(c, path, "confirm", p)
    result = wait(c, path, p, ["failed", "waiting", "done"])
    assert "失败" in result["items"][1]["reason"] and len(gate.orders) == 1
    assert KEY not in c.get(path+"/batches").text
    assert w.client("小红").get(path+"/batches").status_code == 404
    act(c, path, "collect", p)
    color_clip(clip, "red")
    gate.video = clip.read_bytes()
    retry = preview(c, path, "video", video, ids[:1], retry=p["id"])
    act(c, path, "confirm", retry)
    wait(c, path, retry, ["done"])
    act(c, path, "collect", retry)
    assert c.post(path+"/batches/resume", json={"id": p["id"], "rev": c.get(path).json()["rev"]}).status_code == 400
    adopt(c, path, "video")
    color_clip(clip, "green")
    gate.video = clip.read_bytes()
    act(c, path, "resume", p)
    wait(c, path, p, ["failed", "done", "done"])
    act(c, path, "collect", p)
    b = adopt(c, path, "video")
    assert len(gate.orders) == 3 and len(b["shots"][1]["bridges"]) == 1
    b = ok(c.get(path))
    b["shots"].reverse()
    ok(c.post(path, json=b))
    stale = ok(c.get(path))
    assert "02" in c.post(path+"/film?timeline=shots&rev="+str(stale["rev"])).json()["error"]
    stale["shots"].reverse()
    ok(c.post(path, json=stale))
    film = ok(c.post(path+"/film?timeline=shots&rev="+str(c.get(path).json()["rev"])))
    until(lambda: c.get(path).json()["shotFilm"]["status"] == "done")
    with av.open(io.BytesIO(c.get("/api/films/"+film["id"]+"/video").content)) as stream:
        frames = [f.to_image() for f in stream.decode(video=0)]
        assert len(stream.streams.audio) and len(frames) == 72
        assert all(near(frames[i*24+10], rgb) for i, rgb in enumerate([(255,0,0),(0,128,0),(0,0,255)]))


def test_collect_can_adopt_but_never_replaces_a_choice(world):
    w = world(stock=False)
    _, c = ready(w)
    path = "/api/boards/" + new_board(c)
    ids = ["shot01", "shot02"]
    ok(c.post(path, json=project([], shots=[shot(i, action=i) for i in ids])))
    image = save(c, "image")
    p = preview(c, path, "image", image, ids)
    act(c, path, "confirm", p)
    wait(c, path, p, ["done", "done"])
    ok(c.post(path+"/batches/collect", json={"id": p["id"], "rev": c.get(path).json()["rev"], "adopt": True}))
    shots = c.get(path).json()["shots"]
    assert all(s["image"] and s["image"] == s["images"][0] for s in shots)


def test_expiry_changes_cancel_and_unknown(world):
    w = world(stock=False)
    gate, c = ready(w)
    path = "/api/boards/" + new_board(c)
    ids, last = ["shot01", "shot02"], ["shot03"]
    ok(c.post(path, json=project([], shots=[shot(i, action=i) for i in ids + last])))
    video = save(c, "video")
    p = preview(c, path, "video", video, ids, tails=ids[1:])
    act(c, path, "confirm", p)
    act(c, path, "cancel", p)
    wait(c, path, p, ["done", "cancelled"])      # 没有首帧时直接文生视频
    act(c, path, "collect", p)
    image = save(c, "image")
    for change in ("expires", "rev", "permission"):
        p = preview(c, path, "image", image, last)
        if change == "expires":
            w.app.state.batches.plans[p["id"]]["expires"] = 0
        elif change == "rev":
            ok(c.post(path, json=c.get(path).json()))
        else:
            ok(w.client("管理员").post(SETTINGS, json={"allow_personal": False}))
        assert c.post(path+"/batches/confirm", json={"id": p["id"]}).status_code in (403, 409)
    ok(w.client("管理员").post(SETTINGS, json={"allow_personal": True}))
    p = preview(c, path, "image", image, last)
    act(c, path, "confirm", p)
    wait(c, path, p, ["done"])
    act(c, path, "collect", p)
    adopt(c, path, "image")
    gate.order = TimeoutError()
    v = preview(c, path, "video", video, last)
    act(c, path, "confirm", v)
    wait(c, path, v, ["unknown"])
    assert len(gate.orders) == 2
    w.studio.stop()
    restored = world(stock=False, users=w.users)
    g = Provider()
    restored.studio.personal_http = g.http()
    a = restored.client("小明")
    assert act(a, path, "confirm", v)["items"][0]["status"] == "unknown"
    assert preview(a, path, "video", video, last)["count"] == 0 and not g.orders


def test_remote_batch_restart_tracks_original_job(world):
    from test_boards import image_card, upload
    w = world(stock=False)
    gate, c = ready(w)
    path = "/api/boards/" + new_board(c)
    video = save(c, "video")
    gate.answers = [{"status": "processing", "progress": 35}]
    release = threading.Event()
    w.studio.personal_http.sleep = lambda _: release.wait(.05)
    ok(c.post(path, json=project([image_card(upload(c)["id"])],
              shots=[shot("shot01", action="落日", image="aaaaaa01", images=["aaaaaa01"])])))
    plan = preview(c, path, "video", video, ["shot01"])
    act(c, path, "confirm", plan)
    result = wait(c, path, plan, ["running"])
    jid = result["items"][0]["job"]
    until(lambda: w.studio.jobs[jid].remote)
    w.studio.stop()
    release.set()
    until(lambda: jid not in w.studio.lives)
    assert len(gate.orders) == 1
    up = world(stock=False, users=w.users, start=False)
    again = Provider()
    up.studio.personal_http = again.http()
    up.studio.start()
    a = up.client("小明")
    done = wait(a, path, plan, ["done"])
    assert done["items"][0]["job"] == jid and not again.orders
    assert any("/v1/videos/t-1" in url for method, url in again.calls if method == "GET")
    act(a, path, "collect", plan)
    assert len(ok(a.get(path))["shots"][0]["videos"]) == 1


def test_plan_rejects_rotated_binding(world):
    from test_providers import PATH
    w = world(stock=False)
    gate, c = ready(w)
    path = "/api/boards/" + new_board(c)
    image = save(c, "image")
    ok(c.post(path, json=project([], shots=[shot("shot01", action="夜色")])))
    plan = preview(c, path, "image", image, ["shot01"])
    ok(c.post(PATH + "/save", json={**image, "api_key": "test-new-key"}))
    assert c.post(path+"/batches/confirm", json={"id":plan["id"]}).status_code == 409
    assert not gate.requests
