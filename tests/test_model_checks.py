"""供应商目录隔离、真实 ID、能力和试用确认。只使用内存网关。"""
import json
import pytest

from test_gateway import world as world, finished, submit
from test_providers import Provider, Reply, SITE, KEY, ready, save
from test_admin_directory import supplier, add_model, directory
from test_suppliers import editor, vendor, add, model
from test_usage import setup, ok, usage
from abilities import BOOK, Book
from basics import Fail
import providers
import channels

CHECK = "/api/model-check/"


class Split(Provider):
    def __call__(self, req, timeout=60):
        url = req.full_url.removeprefix(SITE)
        if url in ("/api/v1/models", "/api/v1/capabilities"):
            return Reply(404, {})
        if url == "/v1/models":
            return Reply(200, dict(data=[dict(id="gpt-4.1", input_modalities=["text"], structured_output=True)],
                                   first_id="gpt", last_id="one", has_more=True))
        if url == "/v1/models?after=one":
            return Reply(200, dict(data=[dict(id="second", type="text")], has_more=False))
        if url == "/v1/models?kind=video":
            return Reply(200, dict(data=[dict(id="grok/grok-imagine-video-1.5", kind="video",
                 modes=["image_to_video"], resolutions=["720p"], durations=[5, 7])]))
        if url == "/v1/models?kind=image":
            return Reply(200, dict(data=[dict(id="gpt-image-2", kind="image", max_input_images=1,
                 inpainting=False, text_to_image=False, aspect_ratios=["1:1"])]))
        return super().__call__(req,timeout)


def test_split_pages_limits_and_success(world):
    w = world(stock=False)
    _, user = ready(w)
    gate = Split()
    w.studio.personal_http = gate.http()
    s = vendor(user)
    result = ok(user.post("/api/my-config/suppliers/discover",
                          json=dict(supplier_id=s["id"], supplier_revision=s["revision"])))
    assert result["counts"] == {"text": 2, "image": 1, "video": 1}
    assert not result["partial"]
    text = add(user, model(s, "text", "auto", "gpt-4.1"))
    assert "结构化输出" in text["inspection"]["features"]
    image = add(user, model(s, "image", "auto", "gpt-image-2"))
    clip = add(user, model(s, "video", "auto", "grok-imagine-video-1.5"))
    assert clip["model"] == "grok/grok-imagine-video-1.5"
    state = user.get("/api/state").json()
    im = next(m for m in state["models"]["models"] if m["id"] == image["id"])
    assert im["max_refs"] == 1 and im["requires_image"] and "inpaint" not in im["tools"]
    assert im["image_ratios"] == ["1:1"]
    assert user.post("/api/create/content", json={**im, "prompt":"测试"}).status_code == 400
    channel = next(c for c in state["channels"] if c["id"] == clip["id"])
    assert channel["lengths"] == [5,7] and not channel["inputs"]["text"]
    assert not gate.orders
    finished(user, submit(user, channel=clip["id"]))
    assert gate.orders[-1][0]["model"] == clip["model"]
    assert next(m for m in editor(user)["models"] if m["id"] == clip["id"])["inspection"]["state"] == "verified"


def test_scope_and_ambiguous_short_names(tmp_path):
    book = Book()
    book.open(tmp_path / "cache.json")
    row = dict(base_url=SITE, credential="private", api_key=KEY, model="m", category="video", automatic=True)
    choices = {name: dict(id=name, category="video") for name in ("a/m","b/m")}
    book.directory(row, choices)
    with pytest.raises(Fail):
        book.effective(row)
    choices.pop("b/m")
    book.directory(row, choices, partial=True)
    assert book.effective(row) == row
    book.directory(row, choices)
    assert book.effective(row)["model"] == "a/m"
    assert book.effective({**row, "automatic":False})["model"] == "m"
    book.learn_path(row, "grok")
    book.record(row, "verified")
    book.learn(SITE, {"a/m":{"sizes":["720p"]}}, row)
    book.open(tmp_path / "cache.json")
    assert book.path_of(row) == "grok" and book.find(row)["sizes"] == ["720p"]
    assert KEY not in (tmp_path / "cache.json").read_text()
    for change in (dict(api_key="rotated"),dict(credential="second"),dict(base_url=SITE+"/proxy"),dict(category="text")):
        other = {**row, **change}
        assert not book.path_of(other) and not book.info(other).get("success") and not book.find(other)


def test_pagination_never_uses_links_or_repeats():
    urls = []
    def answer(req,timeout):
        urls.append(req.full_url)
        return Reply(200, dict(has_more=True, last_id="same", data=[dict(id="b")]))
    rows, partial = channels.catalog_pages(dict(has_more=True, last_id="same", next="https://unused.example",
                                               data=["a"]), channels.Http(answer), SITE+"/v1/models", {})
    assert partial and urls == [SITE+"/v1/models?after=same"] and len(rows) == 2


@pytest.mark.parametrize("kind,mid", [("text","gpt-4.1"), ("image","gpt-image-2"), ("video","grok-imagine-video-1.5")])
def test_paid_test_requires_fresh_quote_and_runs_only_once(world,kind,mid):
    w = world(stock=False)
    admin, user, gate, _ = setup(w)
    w.studio.http = gate.http()
    row = add_model(admin, supplier(admin), kind, "auto", mid)
    req = dict(id=row["id"], revision=row["revision"], shared=True)
    assert user.post(CHECK+"quote", json=req).status_code == 403
    assert admin.post(CHECK+"confirm", json=req).status_code == 409
    quote = ok(admin.post(CHECK+"quote", json=req))
    assert quote["cost"] is None and quote["category"] == kind
    assert not usage(admin)["items"] and not gate.orders
    body = {**req, "ticket":quote["ticket"]}
    result = ok(admin.post(CHECK+"confirm", json=body))
    if kind == "video":
        finished(admin, result["job"])
    assert admin.post(CHECK+"confirm", json=body).status_code == 409
    assert len(usage(admin)["items"]) == 1
    assert directory(admin)["models"][0]["inspection"]["state"] == "verified"


def test_personal_trial_changed_price_and_read_only_check(world):
    w = world(stock=False)
    gate,c = ready(w)
    row = save(c,"text",price="0.05")
    req = dict(id=row["id"],revision=row["revision"])
    assert ok(c.post(CHECK+"inspect",json=req))["ok"]
    quote = ok(c.post(CHECK+"quote",json=req))
    assert quote["cost"] == 50000
    w.studio.personal.rows["小明"]["bindings"][row["id"]]["price"] = "0.10"
    assert c.post(CHECK+"confirm",json={**req,"ticket":quote["ticket"]}).status_code == 409
    assert not usage(c)["items"]


def test_reidentify_video_once_after_explicit_model_rejection(world):
    class Renamed(Split):
        def __call__(self,req,timeout=60):
            if req.get_method()=="POST" and json.loads(req.data)["model"]=="grok-imagine-video-1.5":
                self.rejected += 1
                return Reply(404, {"error":"model not found"})
            return super().__call__(req,timeout)
    w=world(stock=False)
    _,c=ready(w)
    gate=Renamed()
    gate.rejected=0
    w.studio.personal_http=gate.http()
    row=save(c,"video",model="grok-imagine-video-1.5",protocol="auto")
    finished(c,submit(c,channel=row["id"]))
    assert gate.rejected==1 and len(gate.orders)==1 and len(usage(c)["items"])==1
    assert gate.orders[0][0]["model"]=="grok/grok-imagine-video-1.5"


def test_uncertain_reply_never_falls_back(world):
    w = world(stock=False)
    _, c = ready(w)
    gate = Provider()
    gate.order = Reply(404, {"error": "not found", "task_id": "already-accepted"})
    w.studio.personal_http = gate.http()
    row = save(c, "video", model="grok-imagine-video-1.5", protocol="auto")
    job = finished(c, submit(c, channel=row["id"]), "failed")
    assert job["uncertain"] and len(gate.orders) == 1


def test_busy_text_retries_only_explicit_concurrency(world):
    w = world(stock=False)
    _, c = ready(w)
    row = save(c, "text", protocol="auto", model="gpt-4.1")
    calls = []

    def busy(req, timeout):
        calls.append(req.full_url)
        if len(calls) == 1:
            return Reply(429, {"error": "concurrency exceeded"})
        if len(calls) == 2:
            return Reply(200, {"choices":[{"message":{"content":"ok"}}]})
        return Reply(429, {"error": "quota exhausted"})

    w.studio.personal_http = channels.Http(busy, sleep=lambda _: None)
    req = dict(id=row["id"], revision=row["revision"], category="text", prompt="海")
    assert c.post("/api/create/content", json=req).status_code == 200
    assert c.post("/api/create/content", json=req).status_code == 429
    assert len(calls) == 3 and len(usage(c)["items"]) == 2


def test_refresh_is_read_only_and_respects_access(world):
    w = world(stock=False, start=False)
    _, c = ready(w)
    gate = Split()
    w.studio.personal_http = gate.http()
    row = add(c, model(vendor(c), "image", "auto", "gpt-image-2"))
    assert row["inspection"]["state"] == "pending"
    w.studio.refresh_abilities()
    assert editor(c)["models"][0]["inspection"]["state"] == "identified"
    assert not usage(c)["items"] and not gate.orders
    w.studio.prefs.update(dict(allow_personal=False))
    w.studio.personal_http = channels.Http(lambda *args: pytest.fail("关闭个人配置后不应访问"))
    w.studio.refresh_abilities()


def test_wrong_path_then_timeout_keeps_unknown_charge(world):
    w = world(stock=False)
    _, c = ready(w)
    m = save(c, "text", model="gpt-4.1", protocol="auto")
    attempts = []

    def reply(req, timeout):
        attempts.append(req.full_url)
        if len(attempts) == 1:
            return Reply(404, {"error": "no route"})
        raise TimeoutError()

    w.studio.personal_http = channels.Http(reply, sleep=lambda _: None)
    assert c.post("/api/create/content", json={**m,"prompt":"海"}).status_code == 502
    assert len(attempts) == 2 and usage(c)["items"][0]["status"] == "unknown"
