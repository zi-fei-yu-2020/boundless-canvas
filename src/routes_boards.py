"""画布、分镜、批量生成和成片导出。"""
import io

from fastapi import Depends, Request
from PIL import Image
from starlette.concurrency import run_in_threadpool

import media
import providers
import screenplay
import usage
from basics import Fail
from httpkit import read_body
from shot_batches import Batches


def register(app, ctx):
    studio, boards = ctx.studio, ctx.boards

    def run_shot_video(board_id, user, body, meter_key, public_origin):
        if not body.get("shot") or body.get("operation") != "video":
            raise Fail(400, "请选择要生成视频的分镜。")
        plan = boards.plan(board_id, user, body)
        channel = body.get("id")
        if not isinstance(channel, str) or not channel or channel.strip() != channel or (plan["model"] and plan["model"] != channel):
            raise Fail(409, "所选视频接口已变化，请重新确认。")
        if providers.is_personal(channel) and not body.get("revision"):
            raise Fail(409, "请重新选择个人视频接口。")
        if len(plan["sources"]) >= media.VIDEO_IMAGES_MAX:
            raise Fail(400, f"视频一次最多使用 {media.VIDEO_IMAGES_MAX} 张图片。")
        return submit_video(user, body, plan, meter_key=meter_key, public_origin=public_origin)

    def submit_video(user, body, plan, attempt=None, stamp=None, meter_key=None, public_origin=""):
        channel = body["id"]
        first = boards.asset_path(boards.asset(plan["first"], user)["id"]) if plan["first"] else None
        refs = []
        with studio.decoding:
            for aid in plan["sources"]:
                try:
                    with Image.open(boards.asset_path(boards.asset(aid, user)["id"])) as source:
                        source.thumbnail((media.REF_MAX_SIDE, media.REF_MAX_SIDE))
                        buf = io.BytesIO()
                        media.fit_image(source, source.size).save(buf, "JPEG", quality=92)
                        refs.append(buf.getvalue())
                except OSError:
                    raise Fail(410, "参考图已不可用，请重新选择。") from None
        if not attempt and boards.plan(plan["board"], user, body) != plan:
            raise Fail(409, "分镜已变更，请重新预览。")
        job = studio.submit(user, plan["prompt"], "standard", source=first, seconds=plan["seconds"],
                            refs=refs, channel=channel, revision=body.get("revision", ""), attempt=attempt, stamp=stamp,
                            mode=body.get("mode", ""), ratio=body.get("ratio", ""), resolution=body.get("size", ""),
                            meter_key=meter_key, public_origin=public_origin)
        return {"id": job.id}

    batches = Batches(boards, ctx.generate_content, submit_video)
    app.state.batches = batches

    @app.get("/api/boards")
    def list_boards(user=Depends(ctx.current)):
        return {"boards": boards.listing(user)}

    @app.post("/api/boards")
    async def create_board(request: Request, user=Depends(ctx.writer)):
        return {"id": boards.create(user, (await read_body(request)).get("name"))}

    @app.get("/api/boards/{board_id}")
    def read_board(board_id: str, user=Depends(ctx.current)):
        return boards.full(board_id, user)

    @app.post("/api/boards/{board_id}/plan")
    async def board_plan(board_id: str, request: Request, user=Depends(ctx.writer)):
        return boards.plan(board_id, user, await read_body(request, 32768))

    @app.post("/api/boards/{board_id}/render")
    async def board_render(board_id: str, request: Request, user=Depends(ctx.writer)):
        body = await read_body(request, 32768)
        if body.get("operation") != "image":
            raise Fail(400, "请选择生图操作。")
        plan = boards.plan(board_id, user, body)
        if plan["model"] and plan["model"] != body.get("id"):
            raise Fail(409, "模型选择已变化，请重新确认。")
        params = {"category": "image", "prompt": plan["prompt"], "sources": plan["sources"], "ratio": plan["ratio"],
                  "id": body.get("id"), "revision": body.get("revision")}
        if body.get("background") is True:
            return await run_in_threadpool(ctx.draw_later, user, params, plan, usage.request_key(request))
        return await ctx.slots.run(user, ctx.generate_content, user, params, plan, usage.request_key(request))

    @app.post("/api/boards/{board_id}/script")
    async def draft_script(board_id: str, request: Request, user=Depends(ctx.writer)):
        body = await read_body(request, 1048576)
        boards.board(board_id, user)
        if body.get("stage") == "apply":
            return await run_in_threadpool(screenplay.apply, boards, user, board_id, body)
        with studio.cond:
            ident = body.get("id")
            row = studio.content_model(user, ident)
            if not row or row["category"] != "text" or row["revision"] != body.get("revision"):
                raise Fail(409, "请重新选择文字模型。")
        return await ctx.slots.run(user, studio.invoke, user, row, "script-" + str(body.get("stage")),
                                   lambda m: screenplay.suggest(body, m, studio.personal_http),
                                   key=usage.request_key(request))

    @app.get("/api/boards/{board_id}/batches")
    def batch_history(board_id: str, user=Depends(ctx.current)):
        return {"batches": batches.history(board_id, user)}

    @app.post("/api/boards/{board_id}/batches/{action}")
    async def batch_action(board_id: str, action: str, request: Request, user=Depends(ctx.writer)):
        body = await read_body(request, 8192)
        key, rev = body.get("id"), body.get("rev")
        if action == "preview":
            return await run_in_threadpool(batches.preview, board_id, user, body)
        if not isinstance(key, str):
            raise Fail(400, "请指定计划。")
        if action == "confirm":
            return await run_in_threadpool(batches.confirm, board_id, user, key, ctx.public_origin(request))
        if action == "collect":
            return await run_in_threadpool(batches.collect, board_id, user, key, rev, body.get("adopt") is True)
        return await run_in_threadpool(batches.control, board_id, user, key, action, rev)

    @app.post("/api/boards/{board_id}/shot-video")
    async def shot_video(board_id: str, request: Request, user=Depends(ctx.writer)):
        return await run_in_threadpool(run_shot_video, board_id, user, await read_body(request),
                                       usage.request_key(request), ctx.public_origin(request))

    @app.post("/api/boards/{board_id}")
    async def save_board(board_id: str, request: Request, user=Depends(ctx.writer)):
        body = await read_body(request, 6 * 1024 * 1024 if request.query_params.get("format") == "2" else 131072)
        return {"rev": await run_in_threadpool(boards.save, board_id, user, body)}

    @app.post("/api/boards/{board_id}/delete")
    def delete_board(board_id: str, user=Depends(ctx.writer)):
        with boards.lock:
            linked = batches.owned(board_id, user)
            boards.delete(board_id, user)
            for batch in linked:
                batches.sync(batch)
        return {"ok": True}

    @app.post("/api/boards/{board_id}/film")
    def export_film(board_id: str, timeline: str = "story", rev: int = None, reviewed: bool = False,
                    user=Depends(ctx.writer)):
        return {"id": boards.export(board_id, user, timeline, rev, reviewed)}

    @app.get("/api/films/{film_id}/video")
    def film_video(film_id: str, download: str = "", user=Depends(ctx.current)):
        film = boards.film(film_id, user)
        if film["status"] != "done":
            raise Fail(409, "这条还没有导出完。")
        return ctx.send_file(boards.film_path(film_id), media_type="video/mp4", filename=film["name"],
                             content_disposition_type="attachment" if download == "1" else "inline")

    return batches
