"""文字和图片创作：生成、提示词助手、图片编辑、素材库和图片素材。"""
import io

from fastapi import Depends, Request
from PIL import Image
from starlette.concurrency import run_in_threadpool

import media
import picture_editor
import providers
import usage
from basics import Fail
from httpkit import read_body
from studio import PROMPT_MAX

RATIOS = ("16:9", "9:16", "1:1", "4:3", "3:4")


def register(app, ctx):
    studio, boards, library = ctx.studio, ctx.boards, ctx.library

    def generate_content(user, body, plan=None, meter_key=None):
        return prepare_content(user, body, plan, meter_key)[0]()

    def draw_later(user, body, plan=None, meter_key=None):
        """参数当场检查，生成放到后台。刷新、关页面都不影响。"""
        work, row = prepare_content(user, body, plan, meter_key)
        boards.check_assets(user)
        place = plan or {}
        return {"drawing": studio.drawings.start(
            user, work, prompt=body["prompt"].strip(), model=row.get("name") or row["model"], ratio=body.get("ratio", ""),
            sources=body.get("sources", []), key=meter_key, board=place.get("board", ""), node=place.get("node") or "", shot=place.get("shot", ""))}

    ctx.draw_later = draw_later

    def prepare_content(user, body, plan=None, meter_key=None):
        """检查好输入，返回 (开始生成的函数, 模型)。"""
        category, prompt = body.get("category"), body.get("prompt")
        if category not in ("text", "image") or not isinstance(prompt, str) or not 0 < len(prompt.strip()) <= PROMPT_MAX:
            raise Fail(400, "请选择文字或图片，并填写有效的提示词。")
        with studio.cond:
            row = studio.content_model(user, body.get("id"))
            if not row or row["category"] != category or row["revision"] != body.get("revision"):
                raise Fail(409, "模型已变更，请重新选择。")
        sources = body.get("sources", [])
        if (not isinstance(sources, list) or not all(isinstance(i, str) for i in sources)
                or (sources and category != "image") or len(set(sources)) != len(sources)
                or len(sources) > providers.image_limit(row)):
            raise Fail(400, "请检查参考图数量和接口的编辑能力。")
        ratio = body.get("ratio", "")
        if ratio not in ("", *RATIOS):
            raise Fail(400, "请选择可用的画面比例。")
        attempt = (plan or {}).get("attempt")
        if category == "text":
            return lambda: studio.invoke(user, row, "polish", lambda m: {"text": providers.generate(
                m, studio.personal_http, prompt.strip())}, attempt, meter_key), row
        paths = [boards.asset_path(boards.asset(i, user)["id"]) for i in sources]
        if any(not p.is_file() for p in paths):
            raise Fail(410, "参考图已失效，请重新选择。")
        providers.check_image(row, paths, ratio)
        if sum(p.stat().st_size for p in paths) > media.IMAGE_MAX_BYTES * 2:
            raise Fail(413, "参考图合计不能超过 30 MB。")

        def render(model):
            data = providers.generate(model, studio.personal_http, prompt.strip(), paths, ratio)
            with studio.decoding:
                image = media.read_image(data, original=True)
                info = {"operation": "edit" if paths else "generate", "prompt": prompt.strip(),
                        "sources": sources, "model": row["model"], "favorite": False}
                if plan:
                    info["board_input"] = {**plan, "model": row["id"], "model_revision": row["revision"]}
                try:
                    saved = boards.store_asset(user, image, creation=info, png=True)
                except OSError:
                    raise Fail(500, "服务商已返回图片，但未能保存。请核对存储空间及服务商记录，避免重复扣费。") from None
            return {"asset": saved}

        def work():
            with boards.reserve_asset(user):
                return studio.invoke(user, row, "edit" if paths else "generate", render, attempt, meter_key)

        return work, row

    ctx.generate_content = generate_content

    @app.post("/api/create/content")
    async def content(request: Request, user=Depends(ctx.writer)):
        body = await read_body(request, 32768)
        if body.get("background") is True and body.get("category") == "image":
            return await run_in_threadpool(draw_later, user, body, None, usage.request_key(request))
        return await ctx.slots.run(user, generate_content, user, body, None, usage.request_key(request))

    def run_assistant(user, fields, image, meter_key):
        task = fields.get("task")
        prompt = fields.get("prompt", "").strip()
        style = fields.get("style", "").strip()
        asset, job = fields.get("asset"), fields.get("job")
        if task not in providers.TASKS or len(prompt) > PROMPT_MAX or len(style) > 120:
            raise Fail(400, "请检查助手操作、文字和风格长度。")
        count = int(image is not None) + bool(asset) + bool(job)
        if count != int(task in providers.VISUAL):
            raise Fail(400, "仅看图操作可以使用一张图片。")

        def selected():
            with studio.cond:
                row = studio.content_model(user, fields.get("id"))
                if not row or row["category"] != "text" or row["revision"] != fields.get("revision"):
                    raise Fail(409, "文字模型已变更，请重新选择。")
                if count and "vision" not in row.get("tools", "").split(","):
                    raise Fail(400, "此模型未开启图片理解。")
                return row

        row = selected()
        jpeg = None
        if count:
            with studio.decoding:
                if asset:
                    path = boards.asset_path(boards.asset(asset, user)["id"])
                elif job:
                    source = ctx.find(job, user)
                    if source.owner != user.name:
                        raise Fail(404, "没有找到该首帧。")
                    path = studio.image_path(source)
                else:
                    path = None
                if path:
                    try:
                        with Image.open(path) as original:
                            original.thumbnail((1536, 1536))
                            frame = media.fit_image(original, original.size)
                    except OSError:
                        raise Fail(410, "原图不可用，请重新选择。") from None
                else:
                    frame = media.read_image(image)
                    frame.thumbnail((1536, 1536))
                buf = io.BytesIO()
                frame.save(buf, "JPEG", quality=88)
                jpeg = buf.getvalue()
            row = selected()
        return studio.invoke(user, row, task, lambda m: {"text": providers.assist(
            m, studio.personal_http, task, prompt, style, jpeg)}, key=meter_key)

    @app.post("/api/create/assist")
    async def assistant(request: Request, user=Depends(ctx.writer)):
        fields, image = await ctx.read_form(request, {"task", "prompt", "style", "asset", "job", "id", "revision"})
        return await ctx.slots.run(user, run_assistant, user, fields, image, usage.request_key(request))

    def edit_picture(user, aid, body, mask, meter_key):
        source = boards.asset(aid, user)
        path = boards.asset_path(aid)
        edit = picture_editor.validate(source, body, mask)
        remote = edit.operation in picture_editor.REMOTE

        def resolved_model():
            with studio.cond:
                row = studio.content_model(user, body.get("id"))
                if not row or row["category"] != "image" or row["revision"] != body.get("revision"):
                    raise Fail(409, "图片模型已变更，请重新选择。")
                if edit.operation not in row.get("tools", "").split(","):
                    raise Fail(400, "所选模型尚未配置这项能力。")
                return row

        def save_version(row):
            operation, note = edit.operation, ""
            if remote:
                with studio.decoding:
                    payload = picture_editor.prepare(path, edit, mask)
                # 解码期间权限或密钥可能已变，在发送原图前再次校验。
                data = providers.edit_image(row, studio.personal_http, *payload)
                with studio.decoding:
                    image, note = picture_editor.finish(path, edit, mask, media.read_image(data, original=True))
                    if note:        # 和说好的操作不一样，如实记成普通改图
                        operation = "edit"
                model = row["model"]
            else:
                with studio.decoding:
                    image = picture_editor.local(path, edit, mask)
                model = "本地处理"
            info = {"operation": operation, "prompt": edit.prompt, "model": model,
                    "sources": [aid], "favorite": False}
            try:
                with studio.decoding:
                    return {"asset": boards.store_asset(user, image, creation=info, png=True), "note": note}
            except OSError:
                raise Fail(500, "新版本保存失败，原图已保留。请检查存储空间，使用接口时请先核对扣费。") from None

        with boards.reserve_asset(user):
            if remote:
                return studio.invoke(user, resolved_model(), edit.operation, save_version, key=meter_key)
            return save_version(None)

    @app.post("/api/pictures/{aid}/edit")
    async def picture_edit(aid: str, request: Request, user=Depends(ctx.writer)):
        body, mask = await ctx.read_form(request, {"operation", "id", "revision", "prompt", "factor", "bounds"})
        return await ctx.slots.run(user, edit_picture, user, aid, body, mask, usage.request_key(request))

    # --- 素材库 ---

    @app.get("/api/library")
    def materials(kind: str = "", page: int = 1, q: str = "", folder: str = "", project: str = "",
                  favorite: bool = False, user=Depends(ctx.current)):
        return library.list_items(user, kind, page, q, folder, project, favorite)

    @app.post("/api/library/save")
    async def save_material(request: Request, user=Depends(ctx.writer)):
        return await run_in_threadpool(library.save, user, await read_body(request, 32768))

    @app.post("/api/library/delete")
    async def delete_material(request: Request, user=Depends(ctx.writer)):
        return await run_in_threadpool(library.delete, user, await read_body(request))

    @app.post("/api/library/board")
    async def place_material(request: Request, user=Depends(ctx.writer)):
        return await run_in_threadpool(library.place, user, await read_body(request))

    # --- 图片作品与素材 ---

    @app.get("/api/pictures")
    def pictures(page: int = 1, favorites: bool = False, user=Depends(ctx.current)):
        return boards.pictures(user, page, favorites)

    @app.get("/api/pictures/{aid}")
    def picture(aid: str, user=Depends(ctx.current)):
        return boards.asset_view(boards.asset(aid, user))

    @app.post("/api/pictures/{aid}/favorite")
    async def favorite_picture(aid: str, request: Request, user=Depends(ctx.writer)):
        body = await read_body(request)
        return await run_in_threadpool(boards.favorite, user, aid, body.get("favorite"))

    @app.post("/api/pictures/{aid}/board")
    async def picture_board(aid: str, request: Request, user=Depends(ctx.writer)):
        body = await read_body(request)
        board_id = await run_in_threadpool(boards.place_picture, user, aid, body.get("board", ""), body.get("name"))
        return {"id": board_id}

    @app.post("/api/assets")
    async def add_asset(request: Request, original: bool = False, user=Depends(ctx.writer)):
        boards.check_assets(user)
        _, data = await ctx.read_form(request, set())

        def work():
            with studio.decoding:
                if original:
                    with boards.reserve_asset(user):
                        return boards.store_asset(user, media.read_image(data, original=True), png=True,
                                                  creation={"operation": "upload", "sources": [], "favorite": False})
                return boards.add_asset(user, media.read_image(data))

        return await run_in_threadpool(work)

    @app.post("/api/assets/from-job")
    async def asset_from_job(request: Request, user=Depends(ctx.writer)):
        body = await read_body(request)
        job = ctx.find(str(body.get("job")), user)

        def work():
            with studio.decoding:
                return boards.asset_from_job(user, job, body.get("at"))

        return await run_in_threadpool(work)

    @app.get("/api/assets/{asset_id}")
    def asset(asset_id: str, full: str = "", user=Depends(ctx.current)):
        row = boards.asset(asset_id, user)
        path = boards.asset_path(row["id"], full != "1")
        return ctx.send_file(path, media_type="image/png" if path.suffix == ".png" else "image/jpeg")
