"""无界画布网关：装配各模块并启动网站。视频、图片和文字都通过接口调用生成。"""
import logging
import logging.handlers
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent))
import httpkit
import model_checks
import routes_accounts
import routes_admin
import routes_boards
import routes_config
import routes_create
import routes_jobs
import routes_pages
from auth import Auth
from basics import Fail
from boards import Boards
from context import Context
from friends import Friends
from library import Library
from settings import Config, Settings
from studio import Studio

log = logging.getLogger("h3")


def create_app(settings, runner=None):
    """runner 只在测试时传入，用来代替真实的出片接口。"""
    settings.data.mkdir(parents=True, exist_ok=True)
    friends = Friends(settings.data / "friends.json")
    config = Config(settings.config, friends)
    auth = Auth(config, httpkit.load_secret(settings.data / "secret.key"))
    studio = Studio(settings, config, runner)
    boards = Boards(settings.data, settings.backup, studio)
    ctx = Context(settings, config, friends, auth, studio, boards, Library(boards))

    @asynccontextmanager
    async def lifespan(app):
        studio.start()
        yield
        studio.stop()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.studio = studio
    app.state.ctx = ctx
    app.add_middleware(httpkit.Compress)
    app.add_middleware(httpkit.Headers)

    @app.exception_handler(Fail)
    async def on_fail(request, e):
        headers = {"Retry-After": str(e.retry_after)} if e.retry_after else None
        return JSONResponse({"error": e.message}, e.status, headers)

    @app.exception_handler(HTTPException)
    async def on_http(request, e):
        text = {404: "没有找到。", 405: "不支持这个操作。"}.get(e.status_code, "请求不正确。")
        return JSONResponse({"error": text}, e.status_code)

    @app.exception_handler(Exception)
    async def on_crash(request, e):     # 细节由 uvicorn 写进日志
        return JSONResponse({"error": "服务出了点问题，请稍后重试。"}, 500, dict(httpkit.SECURITY_HEADERS))

    routes_pages.register(app, ctx)
    routes_accounts.register(app, ctx)
    routes_jobs.register(app, ctx)
    routes_config.register(app, ctx)
    model_checks.register(app, ctx)
    routes_create.register(app, ctx)
    batches = routes_boards.register(app, ctx)
    routes_admin.register(app, ctx, batches)
    studio.usage.recover(studio.jobs, batches.rows)

    app.mount("/static", StaticFiles(directory=httpkit.WEB / "static"))
    return app


def setup_log(data):
    data.mkdir(parents=True, exist_ok=True)
    form = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    handlers = [logging.StreamHandler(),
                logging.handlers.RotatingFileHandler(data / "gateway.log", maxBytes=5_000_000, backupCount=2,
                                                     encoding="utf-8")]
    for h in handlers:
        h.setFormatter(form)
    logging.basicConfig(level=logging.INFO, handlers=handlers)


def serve(settings):
    import uvicorn

    setup_log(settings.data)
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_config=None,
                access_log=False, proxy_headers=False, server_header=False, timeout_graceful_shutdown=3)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    serve(Settings.from_env())
