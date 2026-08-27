import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from app.auth_utils import current_user, seed_account_from_env
from app.config import BASE_DIR, settings
from app.database import init_db
from app.scheduler import scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

_PUBLIC_PREFIXES = ("/login", "/register", "/logout", "/verify", "/static", "/docs", "/openapi.json", "/redoc", "/maintenance")
_ADMIN_ONLY_PREFIXES = ("/upload", "/api/candidates/upload", "/api/ingestion", "/api/import/", "/api/admin/", "/api/candidates/")  # data-source control


def _is_public(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in _PUBLIC_PREFIXES)


def _is_admin_only(path: str) -> bool:
    return any(path == p or path.startswith(p) for p in _ADMIN_ONLY_PREFIXES)


def create_app() -> FastAPI:
    app = FastAPI(title=settings.APP_NAME, version="1.0.0")
    static_dir = BASE_DIR / "static"
    static_dir.mkdir(parents=True, exist_ok=True)  # fresh deploys may not have it tracked
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    # NOTE: middleware is stacked last-in-first-out; SessionMiddleware must be
    # added AFTER auth_middleware so it wraps it and populates request.session.
    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        request.state.user = None
        if request.session.get("uid"):
            request.state.user = current_user(request)
        user = request.state.user
        path = request.url.path
        is_api = path.startswith("/api/")

        # maintenance gate: only signed-in admins pass through
        if settings.maintenance_on and (user is None or user.role != "admin") and not _is_public(path):
            from fastapi.templating import Jinja2Templates

            if is_api:
                return JSONResponse({"detail": "Service temporarily under maintenance"}, status_code=503)
            return Jinja2Templates(directory=str(BASE_DIR / "templates")).TemplateResponse(
                request, "maintenance.html",
                {"app_name": settings.APP_NAME},
                status_code=503,
            )

        if not _is_public(path):
            if user is None:
                if is_api:
                    return JSONResponse({"detail": "Sign in required"}, status_code=401)
                return RedirectResponse(f"/login?next={path}", status_code=303)
            if _is_admin_only(path) and user.role != "admin":
                if is_api:
                    return JSONResponse({"detail": "Admin access required"}, status_code=403)
                return RedirectResponse("/", status_code=303)
        return await call_next(request)

    app.add_middleware(SessionMiddleware, secret_key=settings.APP_SECRET_KEY, max_age=60 * 60 * 24 * 14)

    from app.routers import admin, api, auth, pages

    app.include_router(auth.router)
    app.include_router(pages.router)
    app.include_router(api.router)
    app.include_router(admin.router)

    @app.on_event("startup")
    def _startup():
        init_db()
        seed_account_from_env()
        scheduler.start()
        logging.getLogger("uvicorn.error").info(
            "HeadHunter AI boot: model=%s embeddings=%s llm_key=%s airtable=%s auto_import=%s maintenance=%s",
            settings.OPENROUTER_MODEL,
            settings.EMBEDDING_MODEL,
            "set" if settings.openrouter_api_key_value else "MISSING (offline JD fallback active)",
            "set" if settings.AIRTABLE_API_KEY else "missing",
            "on" if scheduler.status["enabled"] else "off",
            "ON" if settings.maintenance_on else "off",
        )
    @app.exception_handler(404)
    async def not_found(request: Request, _exc):
        from fastapi.responses import HTMLResponse
        from fastapi.templating import Jinja2Templates

        if settings.maintenance_on and (request.state.user is None or request.state.user.role != "admin"):
            return Jinja2Templates(directory=str(BASE_DIR / "templates")).TemplateResponse(
                request, "maintenance.html", {"app_name": settings.APP_NAME}, status_code=503,
            )
        return Jinja2Templates(directory=str(BASE_DIR / "templates")).TemplateResponse(
            request, "error.html",
            {"code": 404, "message": "Page not found.", "app_name": settings.APP_NAME},
            status_code=404,
        )

    return app


app = create_app()

# Temporary debug endpoint to inspect session and authenticated user state.
# REMOVE ME in production — exposes user identifiers and session contents.
@app.get("/_debug/session")
async def _debug_session(request: Request):
    # request.session is populated by SessionMiddleware; request.state.user is set by auth_middleware
    user = request.state.user
    cached = getattr(request.state, "_user_cache", None)
    return JSONResponse({
        "session": dict(request.session),
        "state_user": {
            "id": getattr(user, "id", None),
            "email": getattr(user, "email", None),
            "role": getattr(user, "role", None),
        },
        "_user_cache_present": cached is not None,
        "_user_cache_id": getattr(cached, "id", None),
    })
