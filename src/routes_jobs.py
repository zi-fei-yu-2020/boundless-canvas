"""视频任务：状态、提交、取消、重新取片、删除和媒体文件。"""
import re
import time

from fastapi import Depends, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

import media
import usage
from basics import Fail
from studio import HISTORY, SECONDS


def register(app, ctx):
    studio, boards = ctx.studio, ctx.boards

    @app.get("/api/state")
    def state(request: Request, everyone: str = "", board: str = "", page: int = 0, focus: str = "",
              watch: str = "", summary: str = "", q: str = "", user=Depends(ctx.current)):
        out = ctx.live_state(request, user, user.admin and everyone == "1", page=page, focus=focus,
                             watch=watch.split(",")[:HISTORY], summary=summary == "1", query=q)
        if board:
            out["board"] = boards.live(board, user)
        return out

    @app.get("/api/works")
    def works(page: int = 1, q: str = "", user=Depends(ctx.current)):
        return studio.works(user, page, q)

    @app.get("/api/admin/jobs")
    def admin_jobs(page: int = 1, show: str = "all", owner: str = "", user=Depends(ctx.staff)):
        return studio.listing(user, page, show, owner)

    @app.post("/api/jobs")
    async def submit(request: Request, user=Depends(ctx.writer)):
        await run_in_threadpool(studio.check_limits, user)    # 没额度就不必收图
        text, data, refs, videos, audios = await ctx.read_form(
            request, {"prompt", "tier", "seconds", "from_job", "from_asset", "channel", "resolution", "revision", "mode", "ratio", "reuse"},
            media.VIDEO_IMAGES_MAX - 1, audiovisual=True)
        source, reuse = None, ctx.find(text["reuse"], user) if text.get("reuse") else None
        if text.get("from_job"):
            previous = ctx.find(text["from_job"], user)
            if previous.has_image:
                source = studio.image_path(previous)
        elif text.get("from_asset"):
            source = boards.asset_path(boards.asset(text["from_asset"], user)["id"])
        seconds = text.get("seconds", str(SECONDS))
        job = await run_in_threadpool(studio.submit, user, text.get("prompt", ""), text.get("tier", "standard"),
                                      data, source, int(seconds) if re.fullmatch(r"[0-9]{1,3}", seconds) else 0, refs,
                                      text.get("channel", ""), text.get("resolution", ""), text.get("revision", ""),
                                      mode=text.get("mode", ""), ratio=text.get("ratio", ""), videos=videos, audios=audios, reuse=reuse,
                                      meter_key=usage.request_key(request), public_origin=ctx.public_origin(request))
        return JSONResponse({"id": job.id}, 202)

    @app.get("/api/drawings")
    def drawings(user=Depends(ctx.current)):
        return {"drawings": studio.drawings.listing(user)}

    @app.post("/api/drawings/{ident}/seen")
    def drawing_seen(ident: str, user=Depends(ctx.writer)):
        studio.drawings.seen(user, ident)
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str, user=Depends(ctx.writer)):
        studio.cancel(ctx.find(job_id, user))
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/refetch")
    def refetch(job_id: str, user=Depends(ctx.writer)):
        studio.refetch(ctx.find(job_id, user), user)
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/delete")
    def delete(job_id: str, user=Depends(ctx.writer)):
        job = ctx.find(job_id, user)
        if boards.exporting(job.id):
            raise Fail(409, "这条正在拼进故事里，等导出完再删。")
        studio.delete(job, user)
        boards.forget(job.id)
        return {"ok": True}

    types = {".jpg": "image/jpeg", ".mp4": "video/mp4", ".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav"}

    @app.api_route("/api/media-frame/{filename}", methods=["GET", "HEAD"])
    def media_frame(filename: str):
        # 每个文件独立授权，只存在于当前任务内存中，取消或结束即失效。
        if re.fullmatch(r"[A-Za-z0-9_-]{43}\.(jpg|mp4|mp3|m4a|wav)", filename):
            with studio.cond:
                for live in studio.lives.values():
                    if live.stop or time.monotonic() - live.start >= 1800:
                        continue
                    for url, path in live.links.items():
                        if url.endswith("/" + filename) and path.is_file():
                            return FileResponse(path, media_type=types[path.suffix], headers={"Cache-Control": "no-store"})
        raise Fail(404, "素材链接已失效。")

    @app.get("/api/jobs/{job_id}/input/{kind}/{n}")
    def input_file(job_id: str, kind: str, n: int, user=Depends(ctx.current)):
        job = ctx.find(job_id, user)
        paths = studio.input_paths(job).get(kind, [])
        if kind not in ("video", "audio") or not 1 <= n <= len(paths):
            raise Fail(404, "未找到原始素材。")
        path = paths[n - 1]
        return ctx.send_file(path, media_type=types[path.suffix])

    @app.get("/api/jobs/{job_id}/image")
    def image(job_id: str, user=Depends(ctx.current)):
        return ctx.send_file(studio.image_path(ctx.find(job_id, user)), media_type="image/jpeg")

    @app.get("/api/jobs/{job_id}/ref/{n}")
    def ref(job_id: str, n: int, user=Depends(ctx.current)):
        paths = studio.ref_paths(ctx.find(job_id, user))
        if not 1 <= n <= len(paths):
            raise Fail(404, "没有这张参考图。")
        return ctx.send_file(paths[n - 1], media_type="image/jpeg")

    @app.get("/api/jobs/{job_id}/frame")
    def frame(job_id: str, user=Depends(ctx.current)):
        job = ctx.find(job_id, user)
        poster = studio.poster_path(job)
        if job.status == "done" and poster.is_file():
            return ctx.send_file(poster, media_type="image/jpeg")
        return FileResponse(studio.frame_path(job), media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/api/jobs/{job_id}/video")
    def video(job_id: str, download: str = "", user=Depends(ctx.current)):
        job = ctx.find(job_id, user)
        if job.status != "done":
            raise Fail(409, "这条还没有生成完。")
        return ctx.send_file(studio.video_path(job), media_type="video/mp4", filename=job.filename,
                             content_disposition_type="attachment" if download == "1" else "inline")
