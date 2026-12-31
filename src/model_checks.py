"""模型检测与一次性试用。只读目录和会产生费用的试用分开授权。"""
import io
import secrets
import time

from fastapi import Depends, Request
from PIL import Image, ImageDraw

import channels
import media
import providers
import usage
import video_protocols as video
from abilities import BOOK, lines
from basics import Fail
from httpkit import read_body


def check(row, http):
    try:
        if row.get("category", "video") == "video":
            result = channels.probe(row, http)
        else:
            found = providers.catalog(row, http)
            result = channels.catalog_check(row["model"] in found)
    except Fail as e:
        code = getattr(e, "upstream_status", None)
        result = dict(ok=False if code in (401, 403) else None, status=code,
                      detail="请检查密钥和权限。" if code else "暂时无法读取目录，仍可手动配置。")
    status = "denied" if result.get("status") in (401, 403) else (
        "matched" if result.get("ok") else "unlisted" if result.get("catalog") == "unlisted" else "unknown")
    BOOK.record(row, status, code=result.get("status"))
    return result


def plan(row):
    kind = row.get("category", "video")
    options = dict(category=kind, model=BOOK.effective(row)["model"], size="", seconds=0)
    if kind == "video":
        caps, limits = video.capabilities(row), video.limits(row)
        if caps.get("need_video") or not (caps["text"] or caps["first"]):
            raise Fail(400, "此模型需要额外素材，请在创作页选择素材后生成。")
        options.update(mode="text" if caps["text"] else "first", seconds=min(limits["lengths"]),
                       size=min(limits["resolutions"], key=lambda s: lines(s) or 100000, default=""))
    if kind == "image" and providers.image_options(row)["requires_image"]:
        raise Fail(400, "此模型需要参考图，请在创作页选择素材后生成。")
    currency, cost = usage.quote(row, options["seconds"] or 1, options["size"])
    return dict(options, currency=currency, cost=cost, scale=usage.SCALE)


def sample():
    frame = Image.new("RGB", (960, 540), "#173eaf")
    ImageDraw.Draw(frame).ellipse((380, 170, 580, 370), fill="#fffefa")
    out = io.BytesIO()
    frame.save(out, "JPEG")
    return out.getvalue()


def trial(studio, user, row, options, ticket, origin):
    if options["category"] == "video":
        job = studio.submit(user, "测试短片：蓝色背景，一颗白球缓缓向右滚动。", "standard",
                            data=sample() if options["mode"] == "first" else None, mode=options["mode"],
                            seconds=options["seconds"], resolution=options["size"], channel=row["id"],
                            revision=row["revision"], meter_key=ticket, public_origin=origin)
        return {"job": job.id}

    def execute(model):
        if model["category"] == "text":
            text = providers.complete({**model, "_trial": True}, studio.personal_http, "请只回复一个字：好", max_tokens=16)
            if not text.strip():
                raise Fail(502, "没有收到文字结果，请先核对服务商记录。")
        else:
            data = providers.generate(model, studio.personal_http, "蓝色背景上一颗白球，简洁平面插画")
            with studio.decoding:
                media.read_image(data, original=True)
        return {"ok": True}

    return studio.invoke(user, row, "trial", execute, key=ticket)


def register(app, ctx):
    studio, tickets = ctx.studio, {}

    def get_model(user, body, site):
        user = studio.latest_user(user)
        ident = body.get("id")
        if not isinstance(ident, str):
            raise Fail(400, "请选择模型。")
        if site:
            if not user.admin:
                raise Fail(403, "只有管理员能测试共享接口。")
            row = studio.shared_models.configure("test", body, studio.jobs.values())
            if row.get("category") in ("text", "image"):
                row["tools"] = providers.tool_list(row)
            return row
        studio.require_personal(user)
        if not providers.is_personal(ident):
            raise Fail(403, "仅可测试本人的个人接口。")
        prefs = studio.personal.read(user)
        row = prefs.get("channel") if ident == "personal" else providers.resolve(prefs, ident)
        if not row or row.get("revision") != body.get("revision"):
            raise Fail(409, "模型已变更，请刷新配置。")
        if row.get("category") in ("text", "image"):
            row["tools"] = providers.tool_list(row)
        return {**row, "id": ident}

    @app.post("/api/model-check/{action}")
    async def run(action: str, request: Request, user=Depends(ctx.writer)):
        body = await read_body(request, 4096)
        site = body.get("shared") is True
        with studio.cond:
            row = get_model(user, body, site)
            if action in ("quote", "confirm"):
                if not row.get("enabled", True):
                    raise Fail(409, "请先启用此模型。")
                now = time.monotonic()
                for key in [k for k,v in tickets.items() if v[0] < now]:
                    del tickets[key]
                options = plan(row)
                signature = (user.id, user.name, site, row["id"], row.get("revision"), BOOK.scope(row), options)
                if action == "quote":
                    if len(tickets) >= 1024:
                        raise Fail(429, "待确认的测试过多，请稍后重试。")
                    token = secrets.token_hex(16)
                    tickets[token] = (now + 180, signature)
                    return {**options, "ticket": token}
                token = body.get("ticket")
                if not isinstance(token, str) or tickets.get(token, (0, None))[1] != signature:
                    raise Fail(409, "报价已过期、已使用或配置已变化，请重新核对。")
                del tickets[token]
            elif action != "inspect":
                raise Fail(400, "不支持此操作。")
        if action == "inspect":
            http = studio.http if site and row.get("category", "video") == "video" else studio.personal_http
            return await ctx.slots.run(user, check, row, http)
        return await ctx.slots.run(user, trial, studio, user, row, options, token, ctx.public_origin(request))
