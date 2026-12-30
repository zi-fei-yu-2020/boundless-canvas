"""「我的配置」：个人供应商、模型和默认选择。"""
from fastapi import Depends, Request

import providers
import suppliers
from basics import Fail
from httpkit import read_body


def register(app, ctx):
    studio = ctx.studio

    def model_settings(user):
        user = studio.latest_user(user)
        studio.require_personal(user)
        return studio.personal.read(user)

    @app.get("/api/my-config/state")
    def config_state(request: Request, user=Depends(ctx.current)):
        return ctx.config_state(request, user)

    @app.post("/api/my-config/suppliers/discover")
    async def discover(request: Request, user=Depends(ctx.writer)):
        body = await read_body(request, 8192)
        with studio.cond:
            account = providers.discovery_account(suppliers.workspace(model_settings(user)), body)
        return await ctx.slots.run(user, providers.discover, account, studio.personal_http)

    @app.post("/api/my-config/suppliers/{action}")
    async def change_supplier(action: str, request: Request, user=Depends(ctx.writer)):
        if action not in ("save", "delete"):
            raise Fail(400, "不支持的供应商操作。")
        body = await read_body(request, 8192)
        with studio.cond:
            settings = suppliers.workspace(model_settings(user))
            ident, changes = suppliers.update(settings, body, action == "delete")
            if any(j.owner == user.name and j.status == "running"
                   and j.channel in settings["bindings"]
                   and changes["bindings"].get(j.channel) != settings["bindings"][j.channel]
                   for j in studio.jobs.values()):
                raise Fail(409, "此供应商有视频正在生成，请稍后修改连接。")
            suppliers.persist(studio.personal, user, settings, changes)
        return {"id": ident}

    @app.post("/api/my-config/catalog")
    async def catalog(request: Request, user=Depends(ctx.writer)):
        body = await read_body(request, 8192)
        with studio.cond:
            row = providers.prepare(suppliers.workspace(model_settings(user)), body, discovery=True)
        found = await ctx.slots.run(user, providers.catalog, row, studio.personal_http)
        return {"models": list(found)[:2000]}

    @app.post("/api/my-config/connections/{action}")
    async def change_connection(action: str, request: Request, user=Depends(ctx.writer)):
        body = await read_body(request, 8192)
        if action not in ("save", "delete", "default") or not isinstance(body.get("id", ""), str):
            raise Fail(400, "请检查配置操作。")
        with studio.cond:
            if action == "default" and body.get("id", "").startswith("shared-"):
                row = studio.content_model(user, body["id"])
                if row["revision"] != body.get("revision"):
                    raise Fail(409, "共享模型已变更，请刷新。")
                defaults = dict(studio.personal.read(user).get("defaults", {}))
                defaults[row["category"]] = row["id"]
                studio.personal.update(user, defaults=defaults)
                return {"ok": True}
            original = model_settings(user)
            managed = "supplier_id" in body or body.get("id") == "personal"
            settings = suppliers.workspace(original) if managed else original
            if action == "save":
                row = providers.prepare(settings, body)
            else:
                row = providers.resolve(settings, body.get("id"))
                if not row or row["revision"] != body.get("revision"):
                    raise Fail(409, "配置已变更，请刷新页面。")
        if action == "save" and row["category"] == "video":
            await ctx.slots.run(user, providers.video_capabilities, row, studio.personal_http)
        with studio.cond:
            if model_settings(user) != original:
                raise Fail(409, "配置已变更，请刷新页面。")
            touched = action == "delete" or action == "save" and row["revision"] != body.get("revision")
            if touched and any(j.owner == user.name and j.channel == row["id"]
                    and j.status == "running" for j in studio.jobs.values()):
                raise Fail(409, "该模型有视频正在做，等做完再更换连接或删除。改名称和单价不受影响。")
            changes = providers.change(settings, row, action, body.get("default") != "0")
            if managed:
                suppliers.persist(studio.personal, user, settings, changes)
            else:
                studio.personal.update(user, **changes)
        return {"ok": True}

    @app.post("/api/my-config/default")
    async def personal_default(request: Request, user=Depends(ctx.writer)):
        channel = (await read_body(request)).get("channel")
        with studio.cond:
            user = studio.latest_user(user)
            if not isinstance(channel, str) or not channel or not studio._channel(user, channel):
                raise Fail(400, "请选择已开放的出片方式。")
            studio.personal.update(user, default=channel)
        return {"default_channel": channel}
