"""网关测试，不需要显卡和 ComfyUI。

用法：python -m pytest tests/test_gateway.py -q（需要 pytest、httpx，以及 requirements.txt 里的依赖）
"""
import base64
import io
import json
import re
import secrets
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import channels
import gateway as g
import httpkit
import media
import studio as studio_module
import legacy

WRITE = {"X-CSRF-Token": "login"}


def picture(w=800, h=450, kind="JPEG", **kw):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), "#89a").save(buf, kind, **kw)
    return buf.getvalue()


PIC = picture()


STOCK = "https://stock.example"


class Told(RuntimeError):
    user_message = "服务商现在很忙，请晚点再试。"


class FakeBackend:
    """假的出片接口。默认立刻完成；hold=True 时停在第 step 步，等 release。send=True 表示订单已经发给服务商。"""

    def __init__(self, hold=False, step=0, error=None, body=b"0123456789" * 1000, phases=(), **more):
        self.hold, self.step, self.error, self.body, self.phases = hold, step, error, body, phases
        self.send = False
        self.__dict__.update(more)
        self.seen, self.gate = [], threading.Semaphore(0)

    def run(self, row, spec, out, on_step, on_phase, http):
        if row["base_url"] != STOCK:        # 测试自己配的接口走真实协议代码
            return channels.run(row, spec, out, on_step, on_phase, http)
        self.generate(spec, out, on_step, on_phase)

    def generate(self, spec, out, on_step, on_phase):
        self.seen.append(spec)
        if self.send:
            spec["on_send"]()
        for phase in self.phases:
            on_phase(phase)
        for i in range(1, self.step + 1):
            on_step(i, 100, i)
        if self.hold:
            assert self.gate.acquire(timeout=20)
        if self.error:
            raise self.error
        out.write_bytes(self.body)

    def release(self, n=1):
        self.gate.release(n)


class World:
    """stock=True 时出片走 FakeBackend，并带一个默认的共享接口；False 时走真实协议代码，接口由测试自己配。"""

    def __init__(self, tmp, backend=None, users=None, start=True, stock=True, **settings):
        self.path = tmp / "config.json"
        self.users = users or [{"name": "管理员", "admin": True, "daily": None}, {"name": "小明"}, {"name": "小红"}]
        for u in self.users:
            u.setdefault("password", secrets.token_urlsafe(12))
        self.extra = {}
        self.write()
        self.settings = g.Settings(config=self.path, data=tmp / "data", **settings)
        self.backend = backend or FakeBackend()
        self.app = g.create_app(self.settings, self.backend.run if stock else None)
        legacy.mount(self.app)
        self.studio = self.app.state.studio
        if stock and not self.studio.channels.rows:
            self.studio.channels.add({"name": "测试接口", "base_url": STOCK, "kind": "simple",
                                      "api_key": "sk-stock-0000"})
        self.clients = []
        if start:
            self.studio.start()

    def write(self, **extra):
        self.extra.update(extra)
        self.path.write_text(json.dumps({"users": self.users, **self.extra}, ensure_ascii=False), encoding="utf-8")

    def reload(self):
        self.studio.config._checked = 0

    def password(self, name):
        return next(u["password"] for u in self.users if u["name"] == name)

    def client(self, name=None, **headers):
        # 不用 with：后台线程由 World 自己启动
        c = TestClient(self.app, base_url="https://testserver", headers=headers, follow_redirects=False,
                       raise_server_exceptions=False)
        if name:
            r = c.post("/api/login", json={"name": name, "password": self.password(name)}, headers=WRITE)
            assert r.status_code == 200, r.text
            c.headers["X-CSRF-Token"] = c.get("/api/state").json()["me"]["csrf"]
        return c


@pytest.fixture
def world(tmp_path):
    made = []

    def make(**kw):
        folder = kw.pop("folder", tmp_path)
        folder.mkdir(exist_ok=True)
        made.append(World(folder, **kw))
        return made[-1]

    yield make
    for w in made:
        w.studio.stop()
        if hasattr(w.backend, "gate"):
            w.backend.gate.release(50)


def until(check, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError("等待超时")


def post(c, prompt="猫转头", image=PIC, **data):
    files = {"image": ("a.jpg", image)} if image is not None else None
    return c.post("/api/jobs", data={"prompt": prompt, "tier": "standard", **data}, files=files)


def submit(c, *a, **kw):
    r = post(c, *a, **kw)
    assert r.status_code == 202, r.text
    return r.json()["id"]


def job(c, job_id, everyone=False):
    return next((j for j in c.get("/api/state" + "?everyone=1" * everyone).json()["jobs"] if j["id"] == job_id), None)


def finished(c, job_id, status="done"):
    return until(lambda: (j := job(c, job_id)) and j["status"] == status and j)


# ---------- 登录与权限 ----------

def test_everything_needs_login(world):
    w = world()
    mine = submit(w.client("小明"))
    c = w.client()
    assert c.get("/health").json() == {"ok": True}
    assert c.get("/login").status_code == 200
    for name in ("js/app.js", "css/app.css", "js/login.js", "icon.svg"):
        assert c.get(f"/static/{name}").status_code == 200
    assert c.get("/").headers["location"] == "/login"
    for path in ("/api/state", *(f"/api/jobs/{mine}/{k}" for k in ("video", "image", "frame"))):
        assert c.get(path).status_code == 401, path
    assert post(c).status_code == 403      # 没有 CSRF 头
    c.headers["X-CSRF-Token"] = "x"
    assert post(c).status_code == 401
    assert c.post(f"/api/jobs/{mine}/cancel").status_code == 401
    for path in ("/docs", "/openapi.json", "/redoc", "/static/../gateway.py", "/static/%2e%2e/index.html"):
        assert c.get(path).status_code == 404, path


def test_page_assets_follow_content_changes(world, tmp_path, monkeypatch):
    w = world()
    admin = w.client("管理员")
    for client, path in [(w.client(), "/login"), *((admin, p) for p in ("/", "/board", "/my-config", "/admin", "/admin/users"))]:
        page = client.get(path)
        assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
        assert re.search(r"<title>[^<]*无界画布</title>", page.text)
        assert 'class="brand"' in page.text and '/static/icon.svg?v=' in page.text
        urls = re.findall(r'(?:src|href)="(/static/[^"#]+)', page.text)
        assets = {u for u in urls if u.split("?")[0].endswith((".js", ".css", ".svg"))}
        assert any("/js/" in u for u in assets)
        for url in assets:
            assert "?v=" in url and client.get(url).status_code == 200, url

    # 同一个浏览器已缓存旧脚本。修改内容但保留文件名和长度，刷新必须用新地址。
    monkeypatch.setattr(httpkit, "WEB", tmp_path)
    script = tmp_path / "static" / "app.js"
    script.parent.mkdir()
    (tmp_path / "index.html").write_text('<script src="/static/app.js"></script>')
    script.write_text("old")
    old = admin.get("/").text
    assert admin.get("/").text == old
    script.write_text("new")
    assert admin.get("/").text != old


def test_gallery_pages_and_initial_data(world):
    w = world()
    c, other = w.client("小明"), w.client("小红")
    prompt = '</script><img src="/static/js/app.js">测试'
    for i in range(63):
        j = studio_module.Job(f"{i:024x}", "小明", prompt, "standard", 768, 768, 1, i, status="done")
        w.studio.jobs[j.id] = j
    latest = j.id
    j = studio_module.Job("f" * 24, "小明", "pending", "standard", 768, 768, 1, 100, status="running")
    w.studio.jobs[j.id] = j
    page = c.get("/?page=11")
    assert prompt not in page.text and page.headers["cache-control"] == "no-store"
    initial = json.loads(re.search(r'id="initial">(.*?)</script>', page.text)[1])
    assert initial["gallery"]["page"] == 11 and initial["gallery"]["total"] == 63
    assert [row["prompt"] for row in initial["jobs"]] == ["pending"] + [prompt] * 3
    first = c.get("/api/state?page=1").json()
    assert len(first["jobs"]) == 7 and len(first["gallery"]["ids"]) == 6
    second = c.get("/api/state?page=2&watch=" + latest).json()
    assert len(second["jobs"]) == 8 and second["gallery"]["ids"][0] == first["gallery"]["next"]
    assert second["gallery"]["prev"] == first["gallery"]["ids"][-1]
    assert c.get("/api/state?page=1&focus=" + initial["gallery"]["ids"][0]).json()["gallery"]["page"] == 11
    assert other.get("/api/state?page=1&watch=" + latest).json()["jobs"] == []
    assert c.get("/api/state?summary=1").json()["jobs"] == []
    for key in initial["gallery"]["ids"]:
        w.studio.jobs[key].deleted = 123
    assert c.get("/api/state?page=11").json()["gallery"]["page"] == 10


def test_login_cookie_and_wrong_password(world):
    w = world()
    c = w.client()
    r = c.post("/api/login", json={"name": "小明", "password": "wrong-password"}, headers=WRITE)
    assert r.status_code == 401 and "set-cookie" not in r.headers
    for bad in ({}, [], {"password": w.password("管理员")}, {"name": "小明", "password": 5},
                {"name": "小明", "password": None}, {"name": "", "password": w.password("小明")},
                {"code": w.password("管理员")}, {"name": "小明", "code": w.password("小明")}):
        assert c.post("/api/login", json=bad, headers=WRITE).status_code == 400, bad
    r = c.post("/api/login", json={"name": "小明", "password": w.password("小明")}, headers=WRITE)
    flags = r.headers["set-cookie"].lower()
    assert flags.startswith("__host-h3_session=") and all(f in flags for f in ("httponly", "secure", "samesite=lax"))
    assert c.get("/").status_code == 200 and c.get("/login").headers["location"] == "/"


def test_forged_and_expired_cookie(world, monkeypatch):
    w = world()
    c = w.client("小明")
    name, token = next(iter(c.cookies.items()))
    user, exp, mac = token.split(".")
    admin = base64.urlsafe_b64encode("管理员".encode()).decode()
    for bad in (f"{admin}.{exp}.{mac}", f"{user}.{int(exp) + 9}.{mac}", f"{user}.{exp}.{'0' * 64}", "a.b", "é.1.2", ""):
        assert w.client().get("/api/state", headers={"Cookie": f"{name}={bad}".encode()}).status_code == 401, bad
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 31 * 86400)
    assert c.get("/api/state").status_code == 401


def test_disable_and_change_password_take_effect_at_once(world):
    w = world()
    c, d = w.client("小明"), w.client("小红")
    w.users[1]["disabled"] = True
    w.users[2]["password"] = secrets.token_urlsafe(12)
    w.write()
    w.reload()
    assert c.get("/api/state").status_code == d.get("/api/state").status_code == 401
    assert w.client().post("/api/login", json={"name": "小明", "password": w.password("小明")}, headers=WRITE).status_code == 401
    w.client("小红")
    w.path.write_text("{坏的", encoding="utf-8")      # 写坏时沿用上一份
    w.reload()
    w.client("小红")


def wrong_passwords(w, n, name="小明", **headers):
    c = w.client()
    headers = {**WRITE, **{k.replace("_", "-"): v for k, v in headers.items()}}
    return [c.post("/api/login", json={"name": name, "password": "wrong-password"}, headers=headers).status_code
            for _ in range(n)]


def test_login_limit_ignores_headers_by_default(world):
    w = world()
    # 没指定可信请求头：谁都能伪造的头一律不看，全算在连接地址上
    got = [wrong_passwords(w, 1, CF_Connecting_IP=f"8.8.8.{i}", X_Forwarded_For=f"1.1.1.{i}", X_Real_IP=f"2.2.2.{i}")[0] for i in range(7)]
    assert got == [401] * 6 + [429]
    r = w.client().post("/api/login", json={"name": "小明", "password": w.password("小明")}, headers=WRITE)
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0     # 锁住时对的密码也不行
    w.client("管理员")                  # 代理后面大家地址相同，别的账号不能被连累
    got = [wrong_passwords(w, 1, name=f"路人{i}")[0] for i in range(95)]
    assert got == [401] * 94 + [429]    # 同一地址换着账号猜，也有总数


def test_login_limit_with_trusted_header(world):
    w = world(client_ip_header="x-real-ip")
    assert wrong_passwords(w, 7, X_Real_IP="1.1.1.1") == [401] * 6 + [429]
    assert wrong_passwords(w, 1, X_Real_IP="1.1.1.1", CF_Connecting_IP="5.5.5.5", X_Forwarded_For="6.6.6.6") == [429]
    w.client("小明", **{"X-Real-IP": "2.2.2.2"})                              # 别人不受影响
    # 代理是往后追加的话，只认最后一段；IPv6 按 /64 算同一个来源
    assert wrong_passwords(w, 1, X_Real_IP="9.9.9.9, 1.1.1.1") == [429]
    got = [wrong_passwords(w, 1, X_Real_IP=f"2001:db8:0:1::{i}")[0] for i in range(7)]
    assert got == [401] * 6 + [429]
    got = [wrong_passwords(w, 1, name=f"路人{i}", X_Real_IP="3.3.3.3")[0] for i in range(31)]
    assert got == [401] * 30 + [429]
    env = {"H3_CONFIG": "a", "H3_DATA": "b"}
    assert g.Settings.from_env(env).client_ip_header == ""
    assert g.Settings.from_env({**env, "H3_CLIENT_IP_HEADER": "X-Real-IP"}).client_ip_header == "x-real-ip"


def test_logged_in_user_not_hurt_by_lockout(world):
    w = world()
    c = w.client("小明")
    wrong_passwords(w, 45)
    assert c.get("/api/state").status_code == 200


def test_csrf(world):
    w = world()
    c = w.client("小明")
    good = c.headers.pop("X-CSRF-Token")
    assert post(c).status_code == 403
    c.headers["X-CSRF-Token"] = w.client("小红").headers["X-CSRF-Token"]
    assert post(c).status_code == 403
    c.headers["X-CSRF-Token"] = good
    r = c.post("/api/jobs", data={"prompt": "x"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert w.client().post("/api/login", json={"name": "小明", "password": w.password("小明")}).status_code == 403
    assert c.post("/api/logout", headers={"X-CSRF-Token": "bad"}).status_code == 403
    submit(c)
    assert c.post("/api/logout").status_code == 200 and c.get("/api/state").status_code == 401


def test_only_own_jobs_unless_admin(world):
    w = world(backend=FakeBackend(hold=True))
    ming, hong, admin = w.client("小明"), w.client("小红"), w.client("管理员")
    first, second = submit(ming), submit(ming)
    w.backend.release()
    finished(ming, first)
    assert job(hong, first) is None and job(hong, first, everyone=True) is None
    for kind in ("video", "image", "frame"):
        assert hong.get(f"/api/jobs/{first}/{kind}").status_code == 404
        assert admin.get(f"/api/jobs/{first}/{kind}").status_code == 200
    assert hong.post(f"/api/jobs/{second}/cancel").status_code == 404
    assert post(hong, image=None, from_job=first).status_code == 404
    assert job(admin, first) is None and job(admin, first, everyone=True)["owner"] == "小明"
    assert ming.get("/api/jobs/../../secret.key/video").status_code == 404
    assert len(first) == 24 and first != second


def test_security_headers(world):
    w = world()
    for r in (w.client().get("/login"), w.client().get("/api/state"), w.client("小明").get("/"), w.client().get("/static/js/app.js")):
        csp = r.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in csp and "script-src 'self'" in csp and "unsafe" not in csp
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    assert w.client().get("/login").headers["cache-control"] == "no-store"


# ---------- 提交 ----------

def test_bad_images(world, monkeypatch):
    w = world()
    c = w.client("小明")
    cases = [(b"", 400, "先选"), (b"not an image" * 50, 400, "读不出"), (PIC[:len(PIC) // 2], 400, "读不出"),
             (b"<svg xmlns='http://www.w3.org/2000/svg'/>", 400, "读不出"), (picture(kind="GIF"), 400, "读不出"),
             (picture(100, 600), 400, "太小"), (b"\0" * (media.IMAGE_MAX_BYTES + 1), 413, "太大"),
             (b"\0" * (media.IMAGE_MAX_BYTES + 200_000), 413, "太大")]
    for data, status, text in cases:
        r = post(c, image=data)
        assert (r.status_code, text in r.json()["error"]) == (status, True), (text, r.text)
    assert "先选" in post(c, image=None).json()["error"]
    monkeypatch.setattr(media, "IMAGE_MAX_PIXELS", 1000)
    assert "尺寸太大" in post(c).json()["error"]
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 1000)
    assert "尺寸太大" in post(c).json()["error"]
    assert not list(w.studio.dirs["images"].iterdir()) and not w.studio.jobs


def test_body_limit_without_content_length(world):
    w = world()
    c = w.client("小明")
    head = b'--b\r\nContent-Disposition: form-data; name="image"; filename="a"\r\n\r\n'

    def stream():
        yield head
        for _ in range(35):
            yield b"\0" * 2**20

    r = c.post("/api/jobs", content=stream(), headers={"Content-Type": "multipart/form-data; boundary=b"})
    assert r.status_code == 413


def test_bad_fields(world):
    w = world()
    c = w.client("小明")
    for data, text in (({"prompt": "  \n"}, "先写"), ({"prompt": "长" * 5001}, "最多 5000 字"), ({"tier": "ultra"}, "档位"),
                       ({"turbo": "1"}, "不支持"), ({"steps": "50"}, "不支持")):
        r = post(c, **data)
        assert r.status_code == 400 and text in r.json()["error"], (data, r.text)
    submit(c, "看\x00这\x1b里\r\n第二行")
    seen = until(lambda: w.backend.seen)[0]
    assert seen["prompt"] == "看 这 里\n第二行"


def test_canvas_exif_and_transparency(world):
    w = world()
    c = w.client("小明")
    exif = Image.Exif()
    exif[0x0112] = 6                    # 横着存、竖着看的手机照片
    exif[0x010E] = "secret-location"
    tall = submit(c, image=picture(800, 450, exif=exif))
    j = finished(c, tall)
    assert (j["width"], j["height"]) == (768, 1344)
    stored = c.get(f"/api/jobs/{tall}/image").content
    assert Image.open(io.BytesIO(stored)).size == (450, 800) and b"secret-location" not in stored
    buf = io.BytesIO()
    Image.new("RGBA", (400, 400), (0, 0, 0, 0)).save(buf, "PNG")
    square = submit(c, image=buf.getvalue(), tier="fast")
    j = finished(c, square)
    assert (j["width"], j["height"]) == (640, 640)
    frame = Image.open(io.BytesIO(c.get(f"/api/jobs/{square}/frame").content))
    assert frame.getpixel((10, 10)) == (255, 255, 255)
    big = submit(c, image=picture(5000, 2800))
    assert max(Image.open(io.BytesIO(c.get(f"/api/jobs/{big}/image").content)).size) == media.SOURCE_MAX_SIDE


def test_tiers_and_turning_them_off(world):
    w = world()
    c = w.client("小明")
    tiers = c.get("/api/state").json()["tiers"]
    assert [(t["id"], t["label"], t["preview"]) for t in tiers] == [("standard", "标准", False), ("fast", "快速", True)]
    w.write(tiers=["standard", "saver"])        # 旧配置里的显卡档位直接忽略
    w.reload()
    assert [t["id"] for t in c.get("/api/state").json()["tiers"]] == ["standard"]
    for off in ("fast", "saver"):
        assert post(c, tier=off).status_code == 400


def test_tier_decides_size(world):
    w = world()
    c = w.client("小明")
    for i, (tier, size) in enumerate((("standard", (1344, 768)), ("fast", (864, 480)))):
        a = submit(c, tier=tier)
        j = finished(c, a)
        spec = w.backend.seen[i]
        assert (spec["width"], spec["height"]) == size and (j["tier"], j["tier_label"]) == (tier, studio_module.TIERS[tier]["label"])


def test_old_records_still_open(world, tmp_path):
    folder = tmp_path / "data" / "jobs"
    folder.mkdir(parents=True)
    old = {"id": "a" * 24, "owner": "小明", "prompt": "以前的", "tier": "fast", "width": 864, "height": 480, "seed": 1,
           "created": time.time(), "status": "done", "turbo": False, "took_s": 80, "extra": "以后去掉的字段"}
    for tier in ("fast", "saver", "gone"):
        (folder / f"{tier}.json").write_text(json.dumps({**old, "id": tier * 6, "tier": tier}), encoding="utf-8")
    waiting = {**old, "id": "d" * 24, "status": "queued"}       # 旧版本还在排队的显卡任务
    (folder / "queued.json").write_text(json.dumps(waiting), encoding="utf-8")
    w = world()
    c = w.client("小明")
    assert [job(c, t * 6)["tier_label"] for t in ("fast", "saver", "gone")] == ["快速", "均衡", ""]
    assert w.studio.jobs["d" * 24].status == "cancelled" and not w.backend.seen


def test_again_uses_same_settings(world):
    w = world()
    c = w.client("小明")
    first = submit(c, "海浪", tier="fast")
    second = submit(c, "海浪", image=None, from_job=first, tier="fast")
    a, b = finished(c, first), finished(c, second)
    assert (a["width"], a["height"], a["prompt"]) == (b["width"], b["height"], b["prompt"])
    assert w.backend.seen[0]["seed"] != w.backend.seen[1]["seed"]
    w.studio.image_path(w.studio.jobs[first]).unlink()
    assert post(c, image=None, from_job=first).status_code == 410


def test_failed_retries_share_one_gallery_slot_and_keep_history(world):
    w = world(backend=FakeBackend(error=Told()))
    c = w.client("管理员")
    first = submit(c)
    finished(c, first, "failed")
    second = submit(c, image=None, reuse=first)
    finished(c, second, "failed")
    third = submit(c, image=None, reuse=second, seconds="10")
    finished(c, third, "failed")
    state = c.get(f"/api/state?page=1&watch={first}&q=猫").json()
    assert state["gallery"]["ids"] == [third] and state["gallery"]["total"] == 1
    assert {j["id"] for j in state["jobs"]} == {first, third}
    assert c.get("/api/admin/jobs").json()["counts"]["failed"] == 3
    assert w.studio.image_path(w.studio.jobs[first]).read_bytes() == w.studio.image_path(w.studio.jobs[third]).read_bytes()
    w.backend.error = None
    success = submit(c, image=None, reuse=third)
    finished(c, success)
    assert c.get("/api/state?page=1").json()["gallery"]["ids"] == [success]
    more = submit(c, image=None, reuse=success)
    finished(c, more)
    for _ in range(4):
        finished(c, submit(c))
    w.studio.stop()
    restored = world(users=w.users)
    c = restored.client("管理员")
    gallery = c.get("/api/state?page=1").json()["gallery"]
    assert gallery["all"] == 6 and gallery["pages"] == 1 and gallery["ids"][-2:] == [more, success]
    assert c.post(f"/api/jobs/{success}/delete").status_code == 200
    assert c.get("/api/state?page=1").json()["gallery"]["all"] == 5


def test_retry_in_progress_blocks_stale_click_and_cancel_restores_card(world):
    w = world(backend=FakeBackend(error=Told()))
    c = w.client("小明")
    first = submit(c)
    finished(c, first, "failed")
    w.backend.error, w.backend.hold = None, True
    retry = submit(c, image=None, reuse=first)
    until(lambda: len(w.backend.seen) == 2)
    assert post(c, image=None, reuse=first).status_code == 409
    assert c.get("/api/state?page=1").json()["gallery"]["ids"] == []
    assert c.post(f"/api/jobs/{retry}/cancel").status_code == 200
    w.backend.release()
    until(lambda: job(c, retry) is None)
    assert c.get("/api/state?page=1").json()["gallery"]["ids"] == [first]
    assert len(w.backend.seen) == 2


# ---------- 取消和删除 ----------

def test_cancel_before_the_order_is_sent(world):
    """订单还没发出时取消：先显示正在取消，停好后不占额度、不留成片。"""
    w = world(backend=FakeBackend(hold=True, step=3))
    ming, hong = w.client("小明"), w.client("小红")
    a = submit(ming, "1")
    until(lambda: (job(ming, a) or {}).get("step") == 3)
    assert job(ming, a)["stopping"] is False and job(ming, a)["sent"] is False and not w.backend.seen[0]["stop"]()
    assert hong.post(f"/api/jobs/{a}/cancel").status_code == 404        # 别人的动不了
    for _ in range(2):
        assert ming.post(f"/api/jobs/{a}/cancel").status_code == 200
    assert job(ming, a)["stopping"] is True and w.backend.seen[0]["stop"]()
    w.backend.release()             # 后端没来得及停、照样做完了，也不要
    until(lambda: job(ming, a) is None)
    done = w.studio.jobs[a]
    assert done.status == "cancelled" and done.error is None and done.took_s is None
    assert not w.studio.video_path(done).exists() and not w.studio.video_path(done).with_suffix(".part").exists()
    assert ming.get("/api/state").json()["today"]["used"] == 0
    assert ming.post(f"/api/jobs/{a}/cancel").status_code == 409


def test_cannot_cancel_once_the_order_is_sent(world):
    w = world(backend=FakeBackend(hold=True, send=True))
    c, boss = w.client("小明"), w.client("管理员")
    a = submit(c)
    until(lambda: (job(c, a) or {}).get("sent"))
    for client in (c, boss):
        r = client.post(f"/api/jobs/{a}/cancel")
        assert r.status_code == 409 and "不能中断" in r.json()["error"]
    assert c.get("/api/state").json()["today"]["used"] == 1     # 已经发出去的照样占额度
    w.backend.release()
    finished(c, a)


def test_cancelled_pictures_are_cleared_later(world):
    w = world(backend=FakeBackend(hold=True, step=1))
    c = w.client("小明")
    a = submit(c)
    until(lambda: (job(c, a) or {}).get("step") == 1)
    c.post(f"/api/jobs/{a}/cancel")
    w.backend.release()
    until(lambda: w.studio.jobs[a].status == "cancelled" and a not in w.studio.lives)
    row = w.studio.jobs[a]
    w.studio.clean_up()
    assert w.studio.image_path(row).is_file()           # 刚取消的还能重试
    w.studio.clean_up(now=time.time() + 8 * 86400)
    assert not w.studio.image_path(row).exists() and w.studio.frame_path(row).is_file()


def test_delete(world):
    """各删各的，管理员能删所有人的；文件真的没了，但当天的条数不退。"""
    w = world(users=[{"name": "管理员", "admin": True, "daily": None}, {"name": "小明", "daily": 3}, {"name": "小红"}])
    ming, hong, boss = w.client("小明"), w.client("小红"), w.client("管理员")
    a, b = submit(ming, "私人的话"), submit(ming, "2")
    finished(ming, a), finished(ming, b)
    row = w.studio.jobs[a]
    files = [w.studio.image_path(row), w.studio.frame_path(row), w.studio.video_path(row)]
    assert all(p.is_file() for p in files)
    assert hong.post(f"/api/jobs/{a}/delete").status_code == 404 and files[2].is_file()
    assert ming.post(f"/api/jobs/{a}/delete").status_code == 200
    assert not any(p.exists() for p in files) and "私人的话" not in (w.studio.dirs["jobs"] / f"{a}.json").read_text(encoding="utf-8")
    assert job(ming, a) is None and ming.get("/api/state").json()["today"]["used"] == 2
    assert a not in [j["id"] for j in boss.get("/api/state?everyone=1").json()["jobs"]]
    for path in ("image", "frame", "video"):
        assert ming.get(f"/api/jobs/{a}/{path}").status_code == 404
    assert ming.post(f"/api/jobs/{a}/delete").status_code == 404 and post(ming, image=None, from_job=a).status_code == 404
    assert boss.post(f"/api/jobs/{b}/delete").status_code == 200 and job(ming, b) is None
    again = g.Studio(w.settings, w.studio.config)        # 重启后也还是删掉的
    assert again.jobs[a].deleted and again.used_today("小明") == (2, 2)


def test_long_prompt_arrives_whole(world):
    """写满上限也要一字不少地交到生成端；换行在表单里会变成两个字符，不能因此算超。"""
    w = world()
    c = w.client("小明")
    for text in ("镜头慢慢推近\n" * 714 + "好", "😀" * 5000):
        a = submit(c, text)
        assert finished(c, a)["prompt"] == text and w.backend.seen[-1]["prompt"] == text


def test_delete_waits_until_done(world):
    w = world(backend=FakeBackend(hold=True))
    c = w.client("小明")
    a = submit(c, "1")
    assert c.post(f"/api/jobs/{a}/delete").status_code == 409
    w.backend.release()
    finished(c, a)


def test_delete_removes_backup(world, tmp_path):
    w = world(backup=tmp_path / "bak")
    c = w.client("小明")
    a = submit(c, "1")
    until(lambda: w.studio.jobs[a].backup == "ok")
    assert len(list((tmp_path / "bak").iterdir())) == 1
    assert c.post(f"/api/jobs/{a}/delete").status_code == 200 and not list((tmp_path / "bak").iterdir())


def test_limits_hold_under_concurrent_submits(world):
    w = world(backend=FakeBackend(hold=True), users=[{"name": "小明", "daily": 4}])
    c, codes = w.client("小明"), []
    threads = [threading.Thread(target=lambda: codes.append(post(c).status_code)) for _ in range(12)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert sorted(codes) == [202] * 4 + [429] * 8


def test_daily_limit(world, monkeypatch):
    w = world(backend=FakeBackend(), users=[{"name": "小明", "daily": 2}, {"name": "零", "daily": 0}])
    c = w.client("小明")
    w.backend.error = RuntimeError("x")
    finished(c, submit(c), "failed")            # 失败的不占名额
    w.backend.error = None
    finished(c, submit(c)), finished(c, submit(c))
    assert c.get("/api/state").json()["today"] == {"used": 2, "limit": 2}
    assert "已经用完" in post(c).json()["error"]
    assert post(w.client("零")).status_code == 429
    real = time.time
    monkeypatch.setattr(studio_module, "datetime", SimpleNamespace(
        now=lambda tz: datetime.fromtimestamp(real() + 86400, tz), fromtimestamp=datetime.fromtimestamp))
    assert c.get("/api/state").json()["today"]["used"] == 0
    submit(c)


# ---------- 按需开关的显卡 ----------

# ---------- 播放、下载、备份、重启 ----------

def test_video_range_and_chinese_name(world):
    w = world()
    c = w.client("小明")
    a = submit(c, '猫/转头:"看"镜头')
    j = finished(c, a)
    url = f"/api/jobs/{a}/video"
    r = c.get(url)
    assert r.status_code == 200 and r.content == w.backend.body and r.headers["content-type"] == "video/mp4"
    assert r.headers["accept-ranges"] == "bytes" and r.headers["cache-control"].startswith("private")
    assert r.headers["content-disposition"].startswith("inline")
    r = c.get(url, headers={"Range": "bytes=10-19"})
    assert r.status_code == 206 and r.content == b"0123456789" and r.headers["content-range"] == "bytes 10-19/10000"
    assert c.get(url, headers={"Range": "bytes=-5"}).content == b"56789"
    assert c.get(url, headers={"Range": "bytes=99999-"}).status_code == 416
    name = c.get(url + "?download=1").headers["content-disposition"]
    assert name.startswith("attachment") and re.search(r"filename\*=utf-8''.+%E7%8C%AB", name)
    assert j["filename"].endswith("猫 转头 看 镜头.mp4")
    w.studio.video_path(w.studio.jobs[a]).unlink()
    assert c.get(url).status_code == 410 and job(c, a)["video"] is False


def test_video_not_ready(world):
    w = world(backend=FakeBackend(hold=True))
    c = w.client("小明")
    assert c.get(f"/api/jobs/{submit(c)}/video").status_code == 409


def test_restart(world, tmp_path):
    w = world()
    c = w.client("小明")
    done = submit(c, "做完的")
    finished(c, done)
    w.backend.hold = True
    broken = submit(c, "还没发出")
    w.backend.send = True
    maybe = submit(c, "发出去了")
    until(lambda: (job(c, maybe) or {}).get("sent"))
    (w.studio.dirs["jobs"] / "junk.json").write_text("{", encoding="utf-8")
    # 直接用同一份数据再起一个，等同于进程被杀后重启
    n = World.__new__(World)
    n.app = g.create_app(w.settings, FakeBackend().run)
    n.studio = n.app.state.studio
    c2 = TestClient(n.app, base_url="https://testserver", cookies=dict(c.cookies))
    assert job(c2, done)["status"] == "done" and c2.get(f"/api/jobs/{done}/video").content == w.backend.body
    j = job(c2, broken)
    assert j["status"] == "failed" and "可以重试" in j["error"]
    j = job(c2, maybe)
    assert j["status"] == "failed" and "核对服务商记录" in j["error"] and not j["refetch"]


def test_backup(world, tmp_path):
    drive = tmp_path / "drive"
    drive.mkdir()
    w = world(backup=drive / "h3")
    c = w.client("小明")
    a = submit(c, "海浪")
    until(lambda: w.studio.jobs[a].backup)
    files = list((drive / "h3").iterdir())
    assert w.studio.jobs[a].backup == "ok" and len(files) == 1 and "海浪 小明" in files[0].name
    assert files[0].read_bytes() == w.backend.body
    w.settings.backup = tmp_path / "没挂载" / "h3"            # 云盘没挂上：只记录，不影响成片
    b = submit(c)
    until(lambda: w.studio.jobs[b].backup == "failed")
    assert c.get(f"/api/jobs/{b}/video").status_code == 200 and not (tmp_path / "没挂载").exists()


# ---------- 出错 ----------

@pytest.mark.parametrize("error, text", [
    (ConnectionResetError("reset"), "断开"),
    (RuntimeError("KeyError at /content/internal/x.py"), "出错了"), (Told("429"), "很忙")])
def test_backend_error_is_short_and_next_one_works(world, error, text):
    w = world(backend=FakeBackend(error=error))
    c = w.client("小明")
    j = finished(c, submit(c), "failed")
    assert text in j["error"] and "content" not in j["error"] and "video" not in j
    w.backend.error = None
    finished(c, submit(c))


def test_empty_output_is_failure(world):
    w = world(backend=FakeBackend(body=b""))
    c = w.client("小明")
    finished(c, submit(c), "failed")
    assert not list(w.settings.output.iterdir())


def test_config_rejects_weak_or_duplicate(tmp_path):
    path = tmp_path / "c.json"
    good = secrets.token_urlsafe(9)
    for users in ([], [{"name": "a", "password": "short"}], [{"name": "a", "password": "请改成随机密码请改"}],
                  [{"name": "a", "code": good}], [{"name": "a", "password": " " * 8}],
                  [{"name": "a", "password": good}, {"name": "a", "password": good + "1"}]):
        path.write_text(json.dumps({"users": users}), encoding="utf-8")
        with pytest.raises(ValueError):
            g.Config(path)
    example = Path(g.__file__).resolve().parent.parent / "deploy" / "gateway_config.example.json"
    with pytest.raises(ValueError):             # 示例配置不改密码就启动不了
        g.Config(example)


def test_no_secrets_in_log(world, caplog):
    w = world()
    caplog.set_level("DEBUG")
    c = w.client("小明")
    w.client().post("/api/login", json={"name": "小明", "password": "typed-by-mistake"}, headers=WRITE)
    finished(c, submit(c))
    text = caplog.text
    assert "小明" in text
    for secret in (w.password("小明"), "typed-by-mistake", *c.cookies.values(), c.headers["X-CSRF-Token"]):
        assert secret not in text


class _Resp:
    def __init__(self, status, body):
        self.status, self._body, self.headers = status, body, {"Content-Type": "application/json"}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_admin_page_and_api_channel(world):
    """后台配的接口能出片；密钥不出现在给普通用户的状态里，落盘也是加密的。"""
    w = world(stock=False)
    admin, ming = w.client("管理员"), w.client("小明")
    assert admin.get("/admin").status_code == 200
    assert ming.get("/admin").headers["location"] == "/"
    assert ming.get("/api/admin/channels").status_code == 403
    key = "secret-key-1234"
    made = admin.post("/api/admin/channels", json={"name": "外面", "base_url": "https://video.example/v", "api_key": key, "model": "h3"})
    assert made.status_code == 200, made.text
    assert key not in made.text and made.json()["api_key"].endswith("1234")
    cid = made.json()["id"]
    assert admin.post("/api/admin/channels", json={"name": "坏", "base_url": "ftp://nope", "api_key": key}).status_code == 400
    calls = []

    def opener(req, timeout=60):
        calls.append(req.get_method())
        if req.get_method() == "POST":
            assert req.get_header("Authorization") == f"Bearer {key}"
            assert json.loads(req.data)["model"] == "h3"
            payload = {"id": "remote-1"}
        else:
            payload = {"status": "succeeded", "video_b64": base64.b64encode(b"\x00" * 64).decode()}
        return _Resp(200, json.dumps(payload).encode())

    w.studio.http = channels.Http(opener, sleep=lambda _s: None)
    done = finished(ming, submit(ming, channel=cid))
    assert calls == ["POST", "GET"]
    assert (done["channel"], done["channel_name"], done["status"]) == (cid, "外面", "done")
    shown = ming.get("/api/state").json()["channels"][0]
    assert shown["id"] == cid and "api_key" not in shown and "base_url" not in shown
    admin.post(f"/api/admin/channels/{cid}", json={"name": "外面乙"})
    stored = (w.settings.data / "channels.json").read_text(encoding="utf-8")
    saved = json.loads(stored)
    assert key not in stored and saved[0]["api_key"].startswith("enc:") and saved[0]["name"] == "外面乙"
    assert w.app.state.studio.channels.get(cid)["api_key"] == key
    assert admin.post(f"/api/admin/channels/{cid}/delete").status_code == 200
    assert post(ming, channel=cid).status_code == 400



def test_silence_check_is_optional(world, monkeypatch):
    monkeypatch.setitem(sys.modules, "av", None)
    w = world()
    c = w.client("小明")
    assert finished(c, submit(c))["silent"] is False
