"""登录、注册、改密码和用户管理。"""
import logging

from fastapi import Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

import providers
from basics import Fail
from friends import changes, credentials
from httpkit import read_body, web_page

log = logging.getLogger("h3")


def register(app, ctx):
    studio, config, friends, auth, boards = ctx.studio, ctx.config, ctx.friends, ctx.auth, ctx.boards

    @app.get("/login")
    def login_page(request: Request):
        if ctx.viewer(request):
            return RedirectResponse("/", 303)
        return web_page("login.html")

    @app.post("/api/login")
    async def login(request: Request, _=Depends(ctx.same_site)):
        body = await read_body(request)
        name, password = body.get("name"), body.get("password")
        if (set(body) != {"name", "password"} or not isinstance(name, str) or not name.strip()
                or not isinstance(password, str) or not password or len(password) > 128):
            raise Fail(400, "请填写用户名和密码。")
        stamp = ctx.guard.begin(request, name.strip())
        try:
            user = await run_in_threadpool(auth.match_password, name.strip(), password)
        except UnicodeError:
            user = None
        if not user:
            log.warning("登录失败")
            raise Fail(401, "用户名或密码不正确，或账号已停用。")
        ctx.guard.success(request, stamp, name.strip())
        return ctx.enter({"ok": True}, studio.latest_user(user))

    @app.post("/api/logout")
    def logout(user=Depends(ctx.writer)):
        response = JSONResponse({"ok": True})
        response.delete_cookie(ctx.cookie, path="/", httponly=True, samesite="lax",
                               secure=not ctx.settings.insecure_cookie)
        return response

    @app.post("/api/account/password")
    async def change_password(request: Request, user=Depends(ctx.writer)):
        if user.admin:
            raise Fail(403, "管理员账号的密码在服务器的 config.json 里修改。")
        body = await read_body(request)
        old, new = body.get("old"), body.get("new")
        if set(body) != {"old", "new"} or not isinstance(old, str) or not isinstance(new, str) or not 0 < len(old) <= 128:
            raise Fail(400, "请填写当前密码和新密码。")
        stamp = ctx.guard.begin(request, user.name)

        def work():
            try:
                matched = auth.match_password(user.name, old)
            except UnicodeError:
                matched = None
            if not matched:
                raise Fail(400, "当前密码不正确。")
            ctx.guard.success(request, stamp, user.name)
            if new == old:
                raise Fail(400, "新密码和当前密码一样。")
            fields = credentials(new)
            with studio.cond:
                current = studio.latest_user(user)
                friends.change(current, fields)
                fresh = config.users[user.name]
                studio.personal.rekey(current.credential_hash.hex(), fresh)     # 保留自己配的接口
            return fresh

        # 旧会话随密码一起失效，给当前这台设备换一张新的
        return ctx.enter({"ok": True}, await run_in_threadpool(work))

    @app.get("/api/registration")
    def registration():
        return {"enabled": friends.registration}

    def create_user(body, public):
        config.refresh()
        taken = {*studio.owners(), *boards.owners(), *studio.personal.rows}
        return friends.add(body, config, taken, public)

    @app.post("/api/register")
    async def signup(request: Request, _=Depends(ctx.same_site)):
        if ctx.viewer(request):
            raise Fail(409, "已登录，请先退出当前账号。")
        if not friends.registration:
            raise Fail(403, "注册已关闭，请联系管理员添加账号。")
        ctx.registration_guard.begin(request)
        user = await run_in_threadpool(create_user, await read_body(request), True)
        return ctx.enter({"name": user.name}, user)

    @app.post("/api/admin/registration")
    async def set_registration(request: Request, user=Depends(ctx.host)):
        friends.set_registration((await read_body(request)).get("enabled"))
        return registration()

    @app.get("/api/admin/users")
    def list_users(user=Depends(ctx.staff)):
        return ctx.directory()

    @app.post("/api/admin/users")
    async def add_user(request: Request, user=Depends(ctx.host)):
        added = await run_in_threadpool(create_user, await read_body(request), False)
        return {"id": added.id, "name": added.name}

    @app.post("/api/admin/users/defaults")
    async def set_defaults(request: Request, user=Depends(ctx.host)):
        return await run_in_threadpool(friends.set_defaults, await read_body(request), config)

    @app.post("/api/admin/users/batch")
    async def batch_users(request: Request, user=Depends(ctx.host)):
        body = await read_body(request, limit=1024 * 1024)

        def work():
            with studio.cond:
                return friends.batch(body, config)

        return await run_in_threadpool(work)

    def change_user(uid, fields):
        with studio.cond:
            target = next((u for u in config.users.values() if u.id == uid), None)
            if not target:
                raise Fail(404, "找不到这个账号，请刷新。")
            if target.admin:
                raise Fail(403, "管理员账号由服务器配置管理。")
            clearing = fields is None or "password" in fields
            if clearing and any(j.owner == target.name and j.status in ("queued", "running") and
                                (fields is None or providers.is_personal(j.channel)) for j in studio.jobs.values()):
                raise Fail(409, "还有任务在生成，请先停用账号，等任务结束后再试。")
            friends.change(target, fields)
            if clearing and target.name in studio.personal.rows:
                try:
                    studio.personal.update(target, channel=None, default=None, bindings={}, credentials={}, suppliers={},
                                           defaults={}, video_choice_required=False)
                except OSError as exc:
                    log.error("账号 %s 旧个人配置清理失败：%s", target.id, exc)
                    raise Fail(500, "账号变更已生效，旧接口已失效，但未能清除加密记录。请检查数据卷。") from None
        return {"ok": True}

    @app.post("/api/admin/users/{uid}")
    async def edit_user(uid: str, request: Request, user=Depends(ctx.host)):
        body = await read_body(request)
        return await run_in_threadpool(lambda: change_user(uid, changes(body)))

    @app.post("/api/admin/users/{uid}/delete")
    def delete_user(uid: str, user=Depends(ctx.host)):
        return change_user(uid, None)
