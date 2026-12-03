"""FastAPI composition root: assembly services, routing and front-end static products.

Here we only do "connecting things": tasks are executed in `jobs`, algorithms are in `pdf_engine` / `pipeline`,
Each HTTP endpoint is located in the router of `app.api` according to its domain. Start:

    uvicorn app.main:app --reload --port 8000

Corresponding to plan.md amendments #10 and #11: all task status and product paths are in SQLite; use real SSE for progress
(`text/event-stream`) push, leaving `GET /api/jobs/{id}` as polling degradation.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .api.annotations import annotations_router
from .api.artifacts import artifacts_router
from .api.deps import Services
from .api.documents import documents_router
from .api.paper import paper_router
from .api.reading import reading_router
from .api.research import research_router
from .api.selection import selection_router
from .api.system import system_router
from .api.translations import translations_router
from .config import APP_VERSION, FRONTEND_DIST_DIR, Settings, apply_workspace_settings
from .jobs import JobCancelled, JobRunner, JobStore


def create_app(settings: Settings | None = None) -> FastAPI:
    # The base is the incoming settings or environment variables, and then the workspace settings.json is superimposed: the API Key filled in the interface takes the latter.
    base = settings or Settings.from_env()
    resolved = apply_workspace_settings(base)
    resolved.ensure_dirs()
    store = JobStore(resolved.workspace_dir / "jobs.db")
    runner = JobRunner(resolved, store)
    services = Services(base=base, settings=resolved, store=store, runner=runner)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # If the last round of processes is forcibly killed, running tasks will remain in the library; converge first to failure to avoid the front-end progress bar from getting stuck.
        store.mark_interrupted()
        yield
        await runner.shutdown()
        store.close()

    app = FastAPI(title="SciTrans 论文翻译网关", version=APP_VERSION, lifespan=lifespan)
    app.state.services = services
    app.state.settings = resolved
    app.state.store = store
    app.state.runner = runner

    def _sync_settings(new_settings: Settings) -> None:
        app.state.settings = new_settings

    services.on_settings_changed = _sync_settings

    @app.middleware("http")
    async def check_write_origin(request: Request, call_next):
        # CORS alone prevents reading a response, not sending a simple POST.
        origin = request.headers.get("origin")
        if request.method not in {"GET", "HEAD", "OPTIONS"} and origin:
            own_origin = f"{request.url.scheme}://{request.headers.get('host', '')}"
            local_host = request.url.hostname in {"127.0.0.1", "localhost", "::1"}
            if not local_host or (
                origin != own_origin and origin not in services.settings.cors_origins
            ):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "不允许来自其他网站的操作请求"},
                )
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(resolved.cors_origins),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    for build_router in (
        system_router,
        documents_router,
        selection_router,
        research_router,
        reading_router,
        annotations_router,
        artifacts_router,
        translations_router,
        paper_router,
    ):
        app.include_router(build_router(services))

    # Front-end product mounting: `/assets` must be registered first, and SPA catch-all must be registered last.
    # FastAPI matches according to the registration order. In reverse order, JS/CSS will be returned to index.html, and the front-end screen will be blank.
    dist = FRONTEND_DIST_DIR
    index = dist / "index.html"
    if index.exists():
        dist_root = dist.resolve()
        assets = dist / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa(full_path: str) -> FileResponse:
            # /api/* above have been registered first; here is another step to avoid requests with misspelled prefixes being swallowed into 200 + HTML.
            if full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="接口不存在")
            # Block path traversal: Starlette will decode %2e%2e into `..`, which must still fall into dist after resolve.
            candidate = (dist_root / full_path).resolve()
            if full_path and candidate.is_relative_to(dist_root) and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(index)

    return app


app = create_app()

__all__ = ["app", "create_app", "JobCancelled"]
