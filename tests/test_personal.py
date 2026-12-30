"""个人配置与出片，所有远端请求均由内存中的模拟网关处理。"""
import threading

import pytest

from test_gateway import finished, post, submit, until, world  # noqa: F401
from test_channels import Gate, Reply, MODELS, SITE, KEY
import channels
import legacy
import personal

MODEL = "minimax-h3"
CONFIG = {"base_url": SITE, "model": MODEL, "api_key": KEY}
PATH = "/api/my-config"
SETTINGS = "/api/admin/settings"


class PersonalGate(Gate):
    def __call__(self, req, timeout=60):
        if req.full_url.endswith("/api/v1/models"):
            return Reply(200, {"data": [{**MODELS[0], "id": MODEL}, {**MODELS[1], "id": "other"}]})
        if req.full_url.endswith("/v1/models"):
            if req.get_header("Authorization") != "Bearer " + KEY:
                return Reply(401, {"error": "refused"})
            return Reply(200, {"data": []})
        return super().__call__(req, timeout)


def connect(w):
    gate = PersonalGate()
    w.studio.personal_http = gate.http()
    w.studio.personal_http.model_cache = {}
    return gate


def enable_and_connect(w):
    admin = w.client("管理员")
    assert admin.post(SETTINGS, json={"allow_personal": True}).status_code == 200
    return connect(w)


def test_settings_and_owner_isolation(world):
    w = world(stock=False)
    gate = enable_and_connect(w)
    guest, a, b, admin = w.client(), w.client("小明"), w.client("小红"), w.client("管理员")
    assert guest.get("/my-config").headers["location"] == "/login"
    assert guest.get(PATH).status_code == 401
    assert a.get("/my-config").status_code == 200
    assert a.post(PATH, json=CONFIG, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert a.post(PATH + "/models", json=CONFIG).json()["models"][0]["id"] == MODEL
    assert len(a.post(PATH + "/models", json=CONFIG).json()["models"]) == 1
    assert a.post(PATH + "/test", json=CONFIG).json()["ok"]
    assert not a.get(PATH).json()["configured"]
    assert a.post(PATH, json={**CONFIG, "owner": "小红"}).status_code == 200
    assert not gate.orders
    assert KEY not in (w.settings.data / "personal-channels.json").read_text(encoding="utf-8")
    assert KEY not in a.get(PATH).text and a.get(PATH).json()["api_key"].endswith("1234")
    assert a.get(PATH).json()["base_url"] == SITE
    for other in (admin, b):
        assert not other.get(PATH).json()["configured"]
        assert other.get("/api/state").json()["channels"] == []
        assert post(other, channel="personal").status_code == 400
    assert a.post(PATH, json={**CONFIG, "api_key": "invalid-key"}).status_code == 400
    for endpoint in (PATH, PATH + "/test"):
        assert a.post(endpoint, json={"base_url": "https://other.example", "api_key": ""}).status_code == 400
    assert a.post(PATH, json={**CONFIG, "api_key": ""}).status_code == 200
    assert a.post(PATH, json={**CONFIG, "model": "other"}).status_code == 400
    assert a.post(PATH + "/default", json={"channel": ""}).status_code == 400
    assert a.get("/api/state").json()["default_channel"] == "personal"
    assert b.get("/api/state").json()["default_channel"] is None
    assert a.post(PATH + "/default", json={"channel": "bogus"}).status_code == 400
    assert a.post(PATH + "/delete").status_code == 200
    assert not a.get(PATH).json()["configured"]


def test_personal_only_six_simultaneous_jobs(world):
    w = world(stock=False)
    gate = enable_and_connect(w)
    a = w.client("小明")
    assert not a.get("/api/state").json()["online"]
    assert a.post(PATH, json=CONFIG).status_code == 200
    state = a.get("/api/state").json()
    assert state["online"] and state["default_channel"] == "personal"
    assert "api_key" not in str(state) and SITE not in str(state)
    assert state["channels"][0]["resolutions"] == ["768p", "1080p"]
    assert not w.client("小红").get("/api/state").json()["online"]
    assert post(a, channel="gpu").status_code == 409
    assert post(a, channel="personal", revision="outdated").status_code == 409
    assert post(a, seconds="16").status_code == 400
    assert post(a, resolution="4k").status_code == 400
    release = threading.Event()
    w.studio.personal_http.sleep = lambda _: release.wait(5)
    try:
        ids = [submit(a, seconds="6", resolution="1080p")] + [submit(a, channel="personal") for _ in range(5)]
        until(lambda: all(w.studio.jobs[i].remote for i in ids))
        assert len(gate.orders) == 6
        assert any(order["resolution"] == "1080p" and order["model"] == MODEL for order, _ in gate.orders)
        assert gate.keys[SITE + "/v1/videos/generations"] == "Bearer " + KEY
        assert a.post(PATH + "/delete").status_code == 409
        assert a.post(PATH, json=CONFIG).status_code == 409
    finally:
        release.set()
    for i in ids:
        assert finished(a, i)["video"]
        assert KEY not in (w.settings.data / "jobs" / (i + ".json")).read_text(encoding="utf-8")
    assert not w.backend.seen
    assert a.post(PATH + "/delete").status_code == 200
    assert not a.get("/api/state").json()["online"]


def test_personal_persistence(world):
    w = world(stock=False)
    enable_and_connect(w)
    a = w.client("小明")
    assert a.post(PATH, json=CONFIG).status_code == 200
    w.studio.stop()
    restored = world(stock=False, users=w.users)
    connect(restored)
    user = restored.client("小明")
    assert user.get("/api/state").json()["default_channel"] == "personal"
    assert finished(user, submit(user))["channel"] == "personal"
    assert restored.client("管理员").get("/api/state?everyone=1").json()["jobs"][0]["channel_name"] == "个人接口"


@pytest.mark.parametrize("url", ["http://gate.example", "https://127.0.0.1", "https://[::1]", "https://localhost",
                                 "https://192.168.0.1", "https://user@site.example", "https://site.example?key=x"])
def test_public_urls_only(url):
    with pytest.raises(channels.Fail):
        personal.clean_url(url)


def test_all_addresses_checked_before_connect(monkeypatch):
    monkeypatch.setattr(personal.socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", (ip, 443))
                         for ip in ("1.1.1.1", "10.0.0.1")])
    with pytest.raises(channels.ApiFail, match="公网"):
        personal.PublicHttp().download(SITE, SITE, {})

def test_personal_restore_polls_original_job_only(world):
    w = world(stock=False)
    gate = enable_and_connect(w)
    user = w.client("小明")
    assert user.post(PATH, json=CONFIG).status_code == 200
    pause = threading.Event()
    w.studio.personal_http.sleep = lambda _: pause.wait(2)
    jid = submit(user)
    until(lambda: w.studio.jobs[jid].remote)
    w.studio.stop()
    pause.set()
    until(lambda: jid not in w.studio.lives)
    assert len(gate.orders) == 1
    up = world(stock=False, users=w.users, start=False)
    resumed = connect(up)
    up.studio.start()
    assert finished(up.client("小明"), jid)["video"]
    assert not resumed.orders and resumed.keys[SITE + "/v1/videos/t-1"] == "Bearer " + KEY


def test_personal_switch_is_admin_only_off_by_default_and_persisted(world):
    w = world(stock=False)
    admin, user = w.client("管理员"), w.client("小明")
    gate = connect(w)
    assert not user.get("/api/state").json()["access"]["personal"]
    assert admin.get("/api/state").json()["access"]["personal"]
    assert user.post(SETTINGS, json={"allow_personal": True}).status_code == 403
    assert admin.post(SETTINGS, json={"allow_personal": True}, headers={"X-CSRF-Token": "bad"}).status_code == 403
    for value in ("false", 1, None):
        assert admin.post(SETTINGS, json={"allow_personal": value}).status_code == 400
    assert user.get(PATH).status_code == 403
    for suffix in ("", "/test", "/models", "/delete"):
        assert user.post(PATH + suffix, json=CONFIG).status_code == 403
    assert user.post(PATH + "/default", json={"channel": "personal"}).status_code == 403
    assert post(user, channel="personal").status_code == 403
    assert not gate.orders and not gate.keys
    assert admin.post(PATH, json=CONFIG).status_code == 200
    assert finished(admin, submit(admin))["channel"] == "personal"
    assert admin.post(SETTINGS, json={"allow_personal": True}).json() == {"allow_personal": True}
    assert admin.post(SETTINGS, json={"use_gpu": False}).status_code == 400
    w.studio.stop()
    again = world(stock=False, users=w.users)
    assert again.client("小明").get("/api/state").json()["access"]["personal"]
    assert again.client("管理员").post(SETTINGS, json={"allow_personal": False}).json() == {
        "allow_personal": False}
    assert not channels.Prefs(again.settings.data / "site.json").allow_personal


def test_switch_hides_existing_channel_preserves_credentials_and_site_choice(world):
    w = world(stock=False)
    gate = enable_and_connect(w)
    w.studio.http = Gate().http()
    admin, user = w.client("管理员"), w.client("小明")
    shared = admin.post("/api/admin/channels", json=dict(name="共享", base_url=SITE, kind="gateway",
                                                        model="h3", api_key=KEY)).json()["id"]
    assert user.post(PATH, json=CONFIG).status_code == 200
    revision = user.get("/api/state").json()["channels"][-1]["revision"]
    assert admin.post(SETTINGS, json={"allow_personal": False}).status_code == 200
    info = user.get("/api/state").json()
    assert info["needs_choice"] and info["default_channel"] is None
    assert [c["id"] for c in info["channels"]] == [shared]
    assert user.get(PATH).status_code == 403
    assert post(user).status_code == post(user, channel="personal", revision=revision).status_code == 403
    assert not gate.orders and not w.backend.seen
    assert user.post(PATH + "/default", json={"channel": shared}).status_code == 200
    assert finished(user, submit(user))["channel"] == shared
    assert admin.post(SETTINGS, json={"allow_personal": True}).status_code == 200
    restored = user.get("/api/state").json()
    assert restored["default_channel"] == shared and restored["channels"][-1]["revision"] == revision
    assert finished(user, submit(user, channel="personal"))["channel"] == "personal"


def test_personal_switch_during_verification_or_submission(world, monkeypatch):
    import media
    w = world(stock=False)
    gate = enable_and_connect(w)
    admin, user = w.client("管理员"), w.client("小明")

    def turn_off(fn):
        def call(*args):
            result = fn(*args)
            assert admin.post(SETTINGS, json={"allow_personal": False}).status_code == 200
            return result
        return call

    with monkeypatch.context() as patch:
        patch.setattr(legacy, "verify", turn_off(legacy.verify))
        assert user.post(PATH, json=CONFIG).status_code == 403
        assert "小明" not in w.studio.personal.rows
    admin.post(SETTINGS, json={"allow_personal": True})
    assert user.post(PATH, json=CONFIG).status_code == 200
    monkeypatch.setattr(media, "read_image", turn_off(media.read_image))
    assert post(user, channel="personal").status_code == 403
    assert not gate.orders and not w.studio.jobs


def test_switch_preserves_running_job_and_restores_personal_default(world):
    w = world(stock=False)
    gate = enable_and_connect(w)
    admin, user = w.client("管理员"), w.client("小明")
    assert user.post(PATH, json=CONFIG).status_code == 200
    resume = threading.Event()
    w.studio.personal_http.sleep = lambda _: resume.wait(5)
    try:
        job = submit(user)
        until(lambda: w.studio.jobs[job].remote)
        assert admin.post(SETTINGS, json={"allow_personal": False}).status_code == 200
        assert post(user).status_code == 403
    finally:
        resume.set()
    assert finished(user, job)["video"] and len(gate.orders) == 1
    assert admin.post(SETTINGS, json={"allow_personal": True}).status_code == 200
    assert user.get("/api/state").json()["default_channel"] == "personal"
