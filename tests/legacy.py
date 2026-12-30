"""旧版配置接口。正式代码里已经删掉，只在测试里挂上，用来造出老用户手里的旧格式数据，确认升级后仍然可用。

这里的写入方式和当时的版本一致，不要跟着新功能改。
"""
import logging
import os
import re
import uuid

from fastapi import Depends, Request

import channels
import personal
import providers
import video_protocols as video
from basics import Fail, write_json
from httpkit import read_body
from shared_models import Shared
from usage import price

log = logging.getLogger("h3")
KINDS = ("gateway", "simple", *video.NATIVE)
AUTHS = {"bearer": "Authorization: Bearer", "x-api-key": "X-API-Key"}


def clean_kind(kind, url):
    kind = str(kind or "") or channels.kind_of({"base_url": url})
    if kind not in KINDS:
        raise Fail(400, "没有这种接口类型。")
    return kind


def clean_model(model):
    model = str(model or "").strip()
    if len(model) > 80:
        raise Fail(400, "模型名太长了。")
    return model


def clean_auth(auth):
    auth = str(auth or "bearer")
    if auth not in AUTHS:
        raise Fail(400, "密钥方式只能是 Bearer 或 X-API-Key。")
    return auth


def add(self, body):
    url = channels.clean_url(body.get("base_url"))
    row = {"id": os.urandom(8).hex(), "name": channels.clean_name(body.get("name")), "base_url": url,
           "kind": clean_kind(body.get("kind"), url), "api_key": channels.clean_key(body.get("api_key"), True),
           "model": clean_model(body.get("model")), "auth": clean_auth(body.get("auth")),
           "enabled": bool(body.get("enabled", True)), "typical_s": 180}
    row["currency"], row["price"] = price(body.get("currency","CNY"), body.get("price",""))
    row["revision"] = os.urandom(12).hex()
    self._complete(row)
    with self._lock:
        if len(self.rows) >= self.LIMIT:
            raise Fail(400, f"最多添加 {self.LIMIT} 个接口。")
        self.rows.append(row)
        self._save()
    return self._copy(row, True)


def update(self, channel_id, body):
    with self._lock:
        for i, old in enumerate(self.rows):
            if old["id"] != channel_id:
                continue
            row = dict(old)         # 全部检查过再换上，不留改到一半的
            if "currency" in body or "price" in body:
                row["currency"], row["price"] = price(body.get("currency", old.get("currency","CNY")),
                                                     body.get("price", old.get("price","")))
            if "name" in body:
                row["name"] = channels.clean_name(body.get("name"))
            if "base_url" in body:
                row["base_url"] = channels.clean_url(body.get("base_url"))
            if "kind" in body:
                row["kind"] = clean_kind(body.get("kind"), row["base_url"])
            if "model" in body:
                row["model"] = clean_model(body.get("model"))
            if "auth" in body:
                row["auth"] = clean_auth(body.get("auth"))
            if "enabled" in body:
                row["enabled"] = bool(body.get("enabled"))
            key = channels.clean_key(body.get("api_key"), False) if "api_key" in body else ""
            if key:
                row["api_key"] = key
            elif channels.origin(channels.root(row)) != channels.origin(channels.root(old)):
                raise Fail(400, "换了网站，要把密钥重新填一遍。")
            if set(body) - {"enabled", "name"}:
                self._complete(row)
            if not channels.same_connection(row, old):
                row["typical_s"] = 180
                for field in ("learned", "last_success", "balance"):
                    row.pop(field, None)
                row.pop("checked", None)    # 改过了，以前测的不算数
                for key in ("resolutions", "ratios", "min_s", "max_s", "max_refs"):
                    row.pop(key, None)
                video.configure(row)
            if (row["base_url"], row["api_key"]) != (old["base_url"], old["api_key"]):
                row.pop("credential", None)
            if row != old:
                row["revision"] = os.urandom(12).hex()
            self.rows[i] = row
            self._save()
            return self._copy(row, True)
    raise Fail(404, "没有这个接口。")


def delete(self, channel_id):
    with self._lock:
        kept = [r for r in self.rows if r["id"] != channel_id]
        if len(kept) == len(self.rows):
            raise Fail(404, "没有这个接口。")
        self.rows = kept
        self._save()


def choices(url, http):
    """给后台下拉用：只列能从一张图开始做的。"""
    out = []
    for m in channels.models(url, http, True):
        modes = m.get("modes") or []
        if modes:
            out.append({"id": m["id"], "label": m.get("display_name") or m["id"], "min_s": m.get("min_duration"),
                        "max_s": m.get("max_duration"), "resolutions": m.get("resolutions") or [], "refs": "omni" in modes})
    return out


def minimax(model):
    return isinstance(model, str) and len(model) <= 80 and bool(re.fullmatch(
        r"(?i)(?:minimax[/_.-](?:minimax[-_.])?(?:h3|hailuo|video|i2v)|h3|hailuo)(?:[-_.][\w.-]+)?", model))


def minimax_choices(url, http):
    try:
        return [{"id": m["id"], "label": str(m["label"])[:100]} for m in choices(url, http)
                if minimax(m["id"])]
    except (TypeError, ValueError):
        raise Fail(400, "网关返回的模型列表格式有误。") from None


def candidate(body, old):
    old = old or {}
    if any(not isinstance(v, str) for v in body.values()):
        raise Fail(400, "请检查接口配置格式。")
    url = personal.clean_url(body.get("base_url", old.get("base_url")))
    key = channels.clean_key(body.get("api_key"), False)
    if not key:
        if not old:
            raise Fail(400, "请填写 API 密钥。")
        if url != old["base_url"]:
            raise Fail(400, "更换地址后请重新填写密钥。")
        key = old["api_key"]
    if not key.isascii() or not key.isprintable():
        raise Fail(400, "密钥格式不正确。")
    model = clean_model(body.get("model", old.get("model")))
    if not minimax(model):
        raise Fail(400, "请选择 MiniMax 图生视频模型。")
    return {"base_url": url, "api_key": key, "kind": "gateway", "enabled": True, "model": model,
            "auth": clean_auth(body.get("auth", old.get("auth"))), "revision": uuid.uuid4().hex}


def verify(row, http):
    try:
        result = channels.probe(row, http)
        if result["ok"] is False or result.get("catalog") == "unlisted":
            return {"ok": False, "detail": "密钥未通过验证，请检查密钥和鉴权方式。" if result.get("status") in (401, 403)
                    else "验证未通过，请检查网关地址、密钥和模型。"}
        known = channels.models(row["base_url"], http)
        match = next((m for m in known if m["id"] == row["model"]), None)
        if not known and row["model"] not in channels.OFFICIAL:
            return {"ok": False, "detail": "网关未返回模型列表，请选择预设模型。"}
        if known and (not match or not {"image_to_video", "first_last_frame"}.intersection(match.get("modes") or [])):
            return {"ok": False, "detail": "这个网关没有提供所选的图生视频模型。"}
        for field in ("resolutions", "ratios"):
            values = video.limits(row)[field]
            pattern = r"[1-9]\d{0,3}:[1-9]\d{0,3}" if field == "ratios" else r"(?i)[1-9]\d{0,4}[pk]?"
            row[field] = [v for v in values if isinstance(v, str) and re.fullmatch(pattern, v)][:20]
        lo, hi = channels.span(row)
        if lo > hi:
            raise ValueError
        row.update(min_s=lo, max_s=hi)
    except (ValueError, TypeError, OverflowError, channels.ApiFail):
        return {"ok": False, "detail": "无法读取模型信息，请检查视频网关地址。"}
    return {"ok": True, "detail": "密钥与模型验证通过。" if match else "密钥验证通过，网关未返回模型列表，模型尚未确认。"}


def editor(row):
    if not row:
        return {"configured": False}
    return {"configured": True, "base_url": row["base_url"], "auth": row["auth"], "model": row["model"],
            "api_key": channels.masked(row["api_key"]), "checked": row.get("checked")}


def admin(self):
    result = providers.view(self.settings, True)
    for row in result["models"]:
        row["enabled"] = self.settings["bindings"][row["id"]]["enabled"]
    return result


def prepare(self, body, discovery=False):
    if body.get("category") not in ("text", "image"):
        raise Fail(400, "请选择文字或图片，视频请在视频接口中配置。")
    row = providers.prepare(self.settings, body, discovery)
    if not body.get("id"):
        row["id"] = "shared-" + uuid.uuid4().hex
    else:
        row["enabled"] = self.settings["bindings"][row["id"]]["enabled"]
    return row


def change(self, body, action):
    if self.pending.exists():
        raise Fail(503, "共享配置写入未完成，请检查数据卷并重启服务。")
    if action == "save":
        row = self.prepare(body)
    else:
        ident = body.get("id")
        row = providers.resolve(self.settings, ident) if isinstance(ident, str) else None
        if not row or body.get("revision") != row["revision"]:
            raise Fail(409, "配置已变更，请刷新页面。")
        if action == "toggle":
            row.update(enabled=not row["enabled"], revision=uuid.uuid4().hex)
            action = "save"
        elif action not in ("delete", "default") or (action == "default" and not row["enabled"]):
            raise Fail(400, "不支持此操作。")
    settings = providers.change(self.settings, row, action)
    if not row["enabled"] and settings["defaults"].get(row["category"]) == row["id"]:
        settings["defaults"].pop(row["category"])
    settings["suppliers"] = self.settings.get("suppliers", {})
    write_json(self.path, self._encrypted(settings))
    self.settings = settings
    return self.admin()


channels.Channels.add, channels.Channels.update, channels.Channels.delete = add, update, delete
Shared.admin, Shared.prepare, Shared.change = admin, prepare, change


def mount(app):
    ctx = app.state.ctx
    studio = ctx.studio

    def ensure_idle(user):
        if any(j.owner == user.name and j.channel == "personal" and j.status == "running"
               for j in studio.jobs.values()):
            raise Fail(409, "个人接口还有任务在制作，完成后再修改或删除。")

    @app.get("/api/admin/channels")
    def channel_list(user=Depends(ctx.staff)):
        return {"channels": studio.channels.admin()}

    @app.post("/api/admin/channels")
    async def channel_add(request: Request, user=Depends(ctx.host)):
        row = studio.channels.add(await read_body(request, 8192))
        log.info("添加视频接口 %s", row["name"])
        return row

    @app.post("/api/admin/models")
    async def channel_models(request: Request, user=Depends(ctx.host)):
        """填地址时先看看是哪种接口、有哪些模型。"""
        url = channels.clean_url((await read_body(request)).get("base_url"))
        kind = channels.kind_of({"base_url": url})
        found = await ctx.slots.run(user, choices, url, studio.http)
        return {"kind": "gateway" if found else kind, "models": found}

    @app.post("/api/admin/channels/{channel_id}")
    async def channel_edit(channel_id: str, request: Request, user=Depends(ctx.host)):
        return studio.channels.update(channel_id, await read_body(request, 8192))

    @app.post("/api/admin/channels/{channel_id}/delete")
    def channel_delete(channel_id: str, user=Depends(ctx.host)):
        studio.channels.delete(channel_id)
        log.info("删除视频接口 %s", channel_id)
        return {"ok": True}

    @app.post("/api/admin/channels/{channel_id}/test")
    async def channel_test(channel_id: str, user=Depends(ctx.host)):
        row = studio.channels.get(channel_id)
        if not row:
            raise Fail(404, "没有这个接口。")
        result = await ctx.slots.run(user, channels.probe, row, studio.http)
        studio.channels.note_check(row, result)
        return result

    @app.get("/api/admin/shared-models")
    def shared_models(user=Depends(ctx.staff)):
        with studio.cond:
            return studio.shared_models.admin()

    @app.post("/api/admin/shared-models/{action}")
    async def shared_change(action: str, request: Request, user=Depends(ctx.host)):
        body = await read_body(request, 8192)
        with studio.cond:
            if action != "catalog":
                return studio.shared_models.change(body, action)
            row = studio.shared_models.prepare(body, True)
        return {"models": list(await ctx.slots.run(user, providers.catalog, row, studio.personal_http))}

    @app.get("/api/my-config/connections")
    def connections(user=Depends(ctx.current)):
        with studio.cond:
            user = studio.latest_user(user)
            result = studio.model_view(user, editor=True)
            if result is None:
                studio.require_personal(user)
            return result

    @app.get("/api/my-config")
    def personal_config(user=Depends(ctx.current)):
        with studio.cond:
            studio.require_personal(user)
            return editor(studio.personal.read(user).get("channel"))

    @app.post("/api/my-config/models")
    async def personal_models(request: Request, user=Depends(ctx.writer)):
        body = await read_body(request)
        studio.require_personal(user)
        url = personal.clean_url(body.get("base_url"))
        return {"models": await ctx.slots.run(user, minimax_choices, url, studio.personal_http)}

    async def verify_personal(request, user, save):
        body = await read_body(request, 8192)
        with studio.cond:
            user = studio.latest_user(user)
            studio.require_personal(user)
            if save:
                ensure_idle(user)
            old = studio.personal.read(user).get("channel")
            row = candidate(body, old)
        result = await ctx.slots.run(user, verify, row, studio.personal_http)
        if not save:
            return result
        if not result["ok"]:
            raise Fail(400, result["detail"])
        with studio.cond:
            user = studio.latest_user(user)
            studio.require_personal(user)
            ensure_idle(user)
            if studio.personal.read(user).get("channel") != old:
                raise Fail(409, "配置已在其他页面更新，请刷新。")
            row["checked"] = result
            studio.personal.update(user, channel=row, default="personal")
        return editor(row)

    @app.post("/api/my-config/test")
    async def personal_test(request: Request, user=Depends(ctx.writer)):
        return await verify_personal(request, user, False)

    @app.post("/api/my-config")
    async def personal_save(request: Request, user=Depends(ctx.writer)):
        return await verify_personal(request, user, True)

    @app.post("/api/my-config/delete")
    def personal_delete(user=Depends(ctx.writer)):
        with studio.cond:
            user = studio.latest_user(user)
            studio.require_personal(user)
            ensure_idle(user)
            default = studio.personal.read(user).get("default")
            studio.personal.update(user, channel=None, default=None if default == "personal" else default)
        return {"ok": True}
