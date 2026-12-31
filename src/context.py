"""各组路由共用的对象和鉴权依赖。"""
import hmac
import time

from fastapi import Depends, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException

import media
import providers
import suppliers
from auth import SESSION_DAYS, LoginGuard
from basics import Fail
from httpkit import Slots, capped
from studio import LENGTHS, PROMPT_MAX, SECONDS


class Context:
    def __init__(self, settings, config, friends, auth, studio, boards, library):
        self.settings, self.config, self.friends, self.auth = settings, config, friends, auth
        self.studio, self.boards, self.library = studio, boards, library
        self.cookie = "h3_session" if settings.insecure_cookie else "__Host-h3_session"
        self.guard = LoginGuard(settings.client_ip_header, per_client=30, per_socket=100, total=300)
        self.registration_guard = LoginGuard(settings.client_ip_header)
        self.slots = Slots()

        def current(request: Request):
            user = auth.verify(request.cookies.get(self.cookie))
            if not user:
                raise Fail(401, "请先登录。")
            studio.seen[user.name] = time.time()
            return user

        def same_site(request: Request):
            """跨站表单带不了自定义请求头，跨站脚本会被预检拦下。"""
            if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
                raise Fail(403, "请求来源不对，请刷新页面再试。")
            if not request.headers.get("x-csrf-token"):
                raise Fail(403, "页面已过期，请刷新后再试。")

        def writer(request: Request, _=Depends(same_site), user=Depends(current)):
            good = auth.csrf(request.cookies[self.cookie])
            if not hmac.compare_digest(good.encode(), request.headers["x-csrf-token"].encode()):
                raise Fail(403, "页面已过期，请刷新后再试。")
            return user

        def host(user=Depends(writer)):
            if not user.admin:
                raise Fail(403, "仅管理员可操作。")
            return user

        def staff(user=Depends(current)):
            if not user.admin:
                raise Fail(403, "只有管理员能进后台。")
            return user

        self.current, self.same_site, self.writer, self.host, self.staff = current, same_site, writer, host, staff

    def viewer(self, request):
        """页面路由用：没登录返回 None，由页面决定跳到哪。"""
        return self.auth.verify(request.cookies.get(self.cookie))

    def enter(self, body, user):
        response = JSONResponse(body)
        response.set_cookie(self.cookie, self.auth.issue(user), max_age=SESSION_DAYS * 86400, path="/", httponly=True,
                            samesite="lax", secure=not self.settings.insecure_cookie)
        return response

    def public_origin(self, request):
        # 只接受同站 HTTPS 来源，反向代理重写 Host 时可由部署配置指定。
        if self.settings.public_url:
            return self.settings.public_url
        origin = request.headers.get("origin", "")
        if origin.lower() == "https://" + request.headers.get("host", "").lower():
            return origin
        return ""

    def find(self, job_id, user):
        job = self.studio.jobs.get(job_id)
        if not job or job.deleted or not (user.admin or job.owner == user.name):
            raise Fail(404, "没有找到这条任务。")    # 别人的和不存在的不区分
        return job

    def identity(self, request, user):
        self.studio.seen[user.name] = time.time()
        return {"name": user.name, "admin": user.admin, "csrf": self.auth.csrf(request.cookies[self.cookie])}

    def live_state(self, request, user, everyone=False, **options):
        out = self.studio.state(user, everyone, **options)
        out["me"] = self.identity(request, user)
        out["drawings"] = self.studio.drawings.listing(user)
        out["limits"] = {"count_personal": user.count_personal, "prompt": PROMPT_MAX,
                         "image_mb": media.IMAGE_MAX_BYTES >> 20, "seconds": SECONDS,
                         "lengths": LENGTHS, "refs": media.REFS_MAX}
        return out

    def config_state(self, request, user):
        """按已授权的模型分组，供应商只返回公开名称，不传共享凭据或地址。"""
        studio = self.studio
        with studio.cond:
            user = studio.latest_user(user)
            live = self.live_state(request, user, summary=True)
            live["models"] = studio.model_view(user, editor=True)
            settings = studio.shared_models.settings
            for item in (live["models"] or {}).get("models", []):
                if item.get("shared"):
                    item["supplier_name"] = suppliers.public_name(settings, settings["bindings"][item["id"]])
                    row = providers.resolve(settings, item["id"])
                    item["inspection"] = providers.public_inspection(row)
            for item in live["channels"]:
                if not providers.is_personal(item["id"]):
                    row = studio.channels.get(item["id"])
                    item["supplier_name"] = suppliers.public_name(settings, row)
                    item["inspection"] = providers.public_inspection(row)
            return live

    def directory(self):
        return {"users": self.studio.user_list(), "registration": self.friends.registration,
                "default_daily": self.config.default_daily, "defaults": self.friends.new_user_defaults(self.config)}

    async def read_form(self, request, allowed, refs=0, *, audiovisual=False):
        """收表单：限大小、限字段。返回 (文字字段, 图片内容)；允许参考图时再多返回一个列表。"""
        too_big = f"图片太大了，请控制在 {media.IMAGE_MAX_BYTES >> 20} MB 以内。"
        if audiovisual:
            body = capped(request, media.IMAGE_MAX_BYTES * 2 + 65536, "一次提交的素材请控制在 30 MB 以内。")
        else:
            body = capped(request, media.IMAGE_MAX_BYTES * (2 if refs else 1) + 65536, too_big)
        try:
            form = await body.form(max_files=1 + refs + (6 if audiovisual else 0), max_fields=max(8, len(allowed)), max_part_size=32768)     # 5000 字都是表情也放得下
        except HTTPException:
            raise Fail(400, "提交的内容不完整，请重试。") from None
        try:
            files = {"image"} | ({"ref"} if refs else set()) | ({"video", "audio"} if audiovisual else set())
            if set(form) - allowed - files or (audiovisual and len(form.getlist("image")) > 1):
                raise Fail(400, "提交了不支持的选项。")
            text = {k: form[k] for k in form if k not in files}
            if not all(isinstance(v, str) for v in text.values()):
                raise Fail(400, "提交的内容不正确。")
            image = form.get("image")
            image = None if image is None or isinstance(image, str) else await image.read()
            more = form.getlist("ref")
            if any(isinstance(r, str) for r in more):
                raise Fail(400, "提交的内容不正确。")
            if audiovisual:
                if isinstance(form.get("image"), str):
                    raise Fail(400, "请重新选择图片文件。")
                clips, sounds = form.getlist("video"), form.getlist("audio")
                if len(clips) > 3 or len(sounds) > 3 or any(isinstance(v, str) for v in clips + sounds):
                    raise Fail(400, "视频与音频各可添加最多 3 个文件。")
                if len(image or b"") + sum(v.size or 0 for v in more) > media.IMAGE_MAX_BYTES * 2:
                    raise Fail(413, "图片合计不能超过 30 MB。")
                return (text, image, [await v.read() for v in more], [await v.read() for v in clips],
                        [await v.read() for v in sounds])
            return (text, image, [await r.read() for r in more]) if refs else (text, image)
        finally:
            await form.close()

    @staticmethod
    def send_file(path, **kw):
        if not path.is_file():
            raise Fail(410, "文件已经不在了。")
        return FileResponse(path, headers={"Cache-Control": "private, max-age=3600"}, **kw)
