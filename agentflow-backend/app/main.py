"""AgentFlow Studio API 入口。"""
import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import auth, agents, artifacts, chat, eval as eval_api, flows, knowledge, library, mcp, nodes, resources, runs, settings as settings_api, tools, versions
from app.api.deps import current_user
from app.config import settings
from app.database import db, init_db
from app.services.code_meta import git_meta, init_code_meta
from app.services.run_manager import run_manager
from app.services.run_repo import fail_stale_runs


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动时固定当前 HEAD，运行期间不再重读；发布与运行清单共用这一份元信息
    init_code_meta()
    await init_db()
    # 单进程部署：上次进程遗留的 pending/running run 已无执行器，先落 failed；
    # 再恢复被中断的会话队列，否则同会话会永久被判忙。
    await fail_stale_runs("服务重启，执行中断")
    app.state.queue_recovery_task = asyncio.create_task(chat.resume_pending_queues())
    yield
    # 先给执行器留下终态再关库，避免出现永远 running 的僵尸记录
    await run_manager.shutdown()
    await db.close()


app = FastAPI(title="AgentFlow Studio API", version="1.1", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_origin_regex=settings.CORS_ORIGIN_REGEX,
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=True,
)

# 注册/登录本身公开；其它业务路由统一挂鉴权依赖，不能只靠前端守卫。
app.include_router(auth.router, prefix="/api")
_PROTECTED = [Depends(current_user)]
app.include_router(flows.router, prefix="/api", dependencies=_PROTECTED)
app.include_router(agents.router, prefix="/api", dependencies=_PROTECTED)
app.include_router(library.files_router, prefix="/api", dependencies=_PROTECTED)
app.include_router(library.skills_router, prefix="/api", dependencies=_PROTECTED)
app.include_router(runs.router, prefix="/api", dependencies=_PROTECTED)
app.include_router(nodes.router, prefix="/api", dependencies=_PROTECTED)
app.include_router(settings_api.router, prefix="/api", dependencies=_PROTECTED)
app.include_router(tools.router, prefix="/api", dependencies=_PROTECTED)
app.include_router(mcp.router, prefix="/api", dependencies=_PROTECTED)
app.include_router(knowledge.router, prefix="/api", dependencies=_PROTECTED)
app.include_router(chat.router, prefix="/api", dependencies=_PROTECTED)
app.include_router(artifacts.router, prefix="/api", dependencies=_PROTECTED)
app.include_router(resources.router, prefix="/api", dependencies=_PROTECTED)
app.include_router(versions.router, prefix="/api", dependencies=_PROTECTED)
app.include_router(eval_api.router, prefix="/api", dependencies=_PROTECTED)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": "HTTP_ERROR", "message": str(exc.detail), "detail": None},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    # Pydantic v2 的 errors() 会在 ctx 里塞 ValueError 对象，直接 JSONResponse 会 500
    detail = []
    for error in exc.errors():
        item = dict(error)
        item.pop("url", None)
        if isinstance(item.get("ctx"), dict):
            item["ctx"] = {key: str(value) for key, value in item["ctx"].items()}
        detail.append(item)
    return JSONResponse(
        status_code=422,
        content={"code": "VALIDATION_ERROR", "message": "请求参数校验失败", "detail": detail},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    return JSONResponse(
        status_code=500,
        content={"code": "INTERNAL_ERROR", "message": f"{type(exc).__name__}: {exc}", "detail": None},
    )


@app.get("/api/health")
async def health():
    meta = git_meta()
    return {
        "status": "ok",
        "version": settings.APP_VERSION,
        "commit": meta["commit"],
        "branch": meta["branch"],
        "buildTime": os.environ.get("BUILD_TIME") or None,
    }


# 生产构建产物可选托管；开发时用 Vite dev server + proxy。
_dist = Path(__file__).resolve().parent.parent / "web" / "dist"
if _dist.is_dir():
    app.mount("/", StaticFiles(directory=str(_dist), html=True), name="web")
