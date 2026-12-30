"""后台：共享视频接口、共享模型、接口权限和用量。"""
import logging

from fastapi import Depends, Request
from starlette.concurrency import run_in_threadpool

import channels
import providers
from basics import Fail
from friends import CAPS
from httpkit import read_body

log = logging.getLogger("h3")


def register(app, ctx, batches):
    studio = ctx.studio

    @app.get("/api/admin/directory")
    def directory(user=Depends(ctx.staff)):
        with studio.cond:
            return studio.shared_models.listing()

    @app.post("/api/admin/suppliers/discover")
    async def discover(request: Request, user=Depends(ctx.host)):
        body = await read_body(request, 8192)
        with studio.cond, studio.shared_models.directory() as settings:
            account = providers.discovery_account(settings, body)
        return await ctx.slots.run(user, providers.discover, account, studio.http)

    @app.post("/api/admin/suppliers/{action}")
    async def supplier(action: str, request: Request, user=Depends(ctx.host)):
        if action not in ("save", "delete"):
            raise Fail(400, "不支持此操作。")
        body = await read_body(request, 8192)
        with studio.cond:
            return studio.shared_models.supplier(body, action == "delete", studio.jobs.values())

    @app.post("/api/admin/directory/{action}")
    async def directory_change(action: str, request: Request, user=Depends(ctx.host)):
        body = await read_body(request, 8192)
        with studio.cond:
            row = studio.shared_models.configure(action, body, studio.jobs.values())
        if action == "catalog":
            http = studio.http if row["category"] == "video" else studio.personal_http
            found = await ctx.slots.run(user, providers.catalog, row, http)
            return {"models": list(found)[:2000]}
        if action == "save":
            saved = studio.channels.get(row["id"])
            if saved:       # 顺手读一次能力，创作页马上就有完整参数
                await run_in_threadpool(studio.refresh_abilities, [(saved, studio.http)])
        if action != "test":
            return row
        if row.get("category") in ("text", "image"):
            found = await ctx.slots.run(user, providers.catalog, row, studio.personal_http)
            return channels.catalog_check(row["model"] in found)
        result = await ctx.slots.run(user, channels.probe, row, studio.http)
        studio.channels.note_check(row, result)
        return result

    @app.post("/api/admin/settings")
    async def site_settings(request: Request, user=Depends(ctx.host)):
        body = await read_body(request)
        with studio.cond:
            return studio.prefs.update(body)

    @app.get("/api/usage")
    def usage_report(request: Request, everyone: bool = False, page: int = 1, user=Depends(ctx.current)):
        if everyone and not user.admin:
            raise Fail(403, "仅管理员可查看全站记录。")
        report = studio.usage.report(user, everyone, request.query_params, page)
        report["limits"] = {k: getattr(user, k) for k in (*CAPS, "count_personal", "daily")}
        return report

    @app.post("/api/usage/{ident}/reconcile")
    async def reconcile(ident: str, request: Request, user=Depends(ctx.writer)):
        body = await read_body(request)
        batch = await run_in_threadpool(studio.usage.reconcile, user, ident, body)
        if batch and body["result"] == "failed":
            batches.mark_rejected(batch, ident)
        return {"ok": True}
