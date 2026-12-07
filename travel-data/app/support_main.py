"""Public entry point for traveler, agent and operations web clients."""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

if __name__ == "__main__" and not __package__:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "app"

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pymysql import OperationalError, InterfaceError

from . import support_auth, support_chat, support_ops, support_tickets
from .database import fetch_one
from .support_refunds import process_due


async def process_refunds(stop):
    while not stop.is_set():
        try:
            await asyncio.to_thread(process_due)
        except Exception:
            logging.getLogger(__name__).exception("退款任务本轮失败")
        try:
            await asyncio.wait_for(stop.wait(), timeout=1)
        except TimeoutError:
            pass


@asynccontextmanager
async def lifespan(app):
    stop = asyncio.Event()
    worker = asyncio.create_task(process_refunds(stop))
    try:
        yield
    finally:
        stop.set()
        await worker


app = FastAPI(title="旅途 · 旅游客服", lifespan=lifespan)
for module in (support_auth,support_tickets,support_ops,support_chat):
    app.include_router(module.router)


@app.middleware("http")
async def check_origin(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method not in ("GET","HEAD","OPTIONS") and origin and urlsplit(origin).netloc != request.headers.get("host"):
        return JSONResponse({"detail":"请求来源不匹配"},status_code=403)
    response = await call_next(request)
    # Do not cache the HTML shell across deployments: its hashed JS/CSS names
    # change when the frontend is rebuilt, while assets can remain cacheable.
    if request.method in ("GET", "HEAD") and request.url.path in ("/", "/index.html"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.exception_handler(OperationalError)
@app.exception_handler(InterfaceError)
async def db_unavailable(request, exc):
    logging.getLogger(__name__).warning("业务数据库连接异常 %s",type(exc).__name__)
    return JSONResponse({"detail":"暂时无法读取或保存业务状态，请稍后重试原操作"},status_code=503)


@app.get("/health")
def health():
    return {"status":"ok"}


@app.get("/ready")
def ready():
    # Liveness and readiness are distinct: the process may run without MySQL.
    fetch_one("SELECT 1 AS ok")
    return {"status": "ok", "database": "ok"}


web = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if web.is_dir():
    app.mount("/",StaticFiles(directory=web,html=True),name="web")


if __name__ == "__main__":
    import argparse
    import uvicorn

    parser = argparse.ArgumentParser(description="启动旅游客服服务")
    parser.add_argument("--port", type=int, choices=(8010, 8020, 8030), default=8020)
    args = parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=args.port)
