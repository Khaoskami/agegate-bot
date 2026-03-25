"""FastAPI web dashboard — HTML pages + JSON API with security hardening."""

from __future__ import annotations

import os
from typing import Optional

from fastapi import FastAPI, Request, Response, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import URLSafeTimedSerializer, BadSignature
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.middleware.cors import CORSMiddleware

WEB_DIR = os.path.dirname(__file__)


def create_app(db, config) -> FastAPI:
    app = FastAPI(title="AgeGate Dashboard", docs_url=None, redoc_url=None)

    # ── Rate Limiting ─────────────────────────────────────────────
    limiter = Limiter(key_func=get_remote_address)
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

    # ── CORS ──────────────────────────────────────────────────────
    allowed_origins = [config.web_base_url]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

    # ── Static Files + Templates ──────────────────────────────────
    app.mount("/static", StaticFiles(directory=os.path.join(WEB_DIR, "static")), name="static")
    templates = Jinja2Templates(directory=os.path.join(WEB_DIR, "templates"))

    # ── Session Helpers ───────────────────────────────────────────
    serializer = URLSafeTimedSerializer(config.web_secret)
    COOKIE_NAME = "agegate_session"
    COOKIE_MAX_AGE = 86400  # 24h

    is_https = config.web_base_url.startswith("https")

    def set_session(response: Response, data: dict) -> None:
        token = serializer.dumps(data)
        response.set_cookie(
            COOKIE_NAME,
            token,
            max_age=COOKIE_MAX_AGE,
            httponly=True,
            secure=is_https,
            samesite="lax",
        )

    def get_session(request: Request) -> Optional[dict]:
        token = request.cookies.get(COOKIE_NAME)
        if not token:
            return None
        try:
            return serializer.loads(token, max_age=COOKIE_MAX_AGE)
        except BadSignature:
            return None

    def get_session_guild(request: Request) -> dict:
        session = get_session(request)
        if not session:
            raise HTTPException(status_code=401)
        return session

    # ── CSP Middleware ─────────────────────────────────────────────

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response

    # ── HTML Routes ───────────────────────────────────────────────

    @app.get("/", response_class=HTMLResponse)
    async def login_page(request: Request):
        session = get_session(request)
        if session:
            return RedirectResponse("/dashboard")
        return templates.TemplateResponse("login.html", {"request": request})

    @app.post("/login")
    @limiter.limit("5/minute")
    async def login(request: Request):
        form = await request.form()
        api_key = form.get("api_key", "").strip()

        if not api_key:
            return templates.TemplateResponse(
                "login.html", {"request": request, "error": "API key is required."}
            )

        # Check master key
        if config.api_master_key and api_key == config.api_master_key:
            response = RedirectResponse("/dashboard", status_code=303)
            set_session(response, {"guild_id": 0, "guild_name": "Master Access", "is_master": True})
            return response

        guild = await db.get_guild_by_api_key(api_key)
        if not guild:
            return templates.TemplateResponse(
                "login.html", {"request": request, "error": "Invalid API key."}
            )

        response = RedirectResponse("/dashboard", status_code=303)
        set_session(
            response,
            {"guild_id": guild["guild_id"], "guild_name": guild["guild_name"], "is_master": False},
        )
        return response

    @app.get("/logout")
    async def logout(request: Request):
        response = RedirectResponse("/")
        response.delete_cookie(COOKIE_NAME)
        return response

    @app.get("/dashboard", response_class=HTMLResponse)
    async def dashboard(request: Request):
        session = get_session_guild(request)
        guild_id = session["guild_id"]
        is_master = session.get("is_master", False)

        if is_master:
            stats = await db.get_global_stats()
            members = []
            audit_entries = await db.get_audit_log(limit=15)
        else:
            stats = await db.get_guild_stats(guild_id)
            members = await db.get_guild_members(guild_id)
            audit_entries = await db.get_audit_log(guild_id=guild_id, limit=15)

        return templates.TemplateResponse(
            "dashboard.html",
            {
                "request": request,
                "session": session,
                "stats": stats,
                "members": members,
                "audit": audit_entries,
                "base_url": config.web_base_url,
            },
        )

    @app.get("/dashboard/search", response_class=HTMLResponse)
    async def search_page(request: Request):
        session = get_session_guild(request)
        q = request.query_params.get("q", "").strip()
        results = []
        if q:
            results = await db.search_users(q)
        return templates.TemplateResponse(
            "search.html",
            {"request": request, "session": session, "query": q, "results": results},
        )

    @app.get("/dashboard/user/{user_id}", response_class=HTMLResponse)
    async def user_detail(request: Request, user_id: int):
        session = get_session_guild(request)
        verification = await db.get_verification(user_id)
        agreement = await db.get_agreement_by_user(user_id)
        guilds = await db.get_user_guilds(user_id)
        audit_entries = await db.get_audit_log(user_id=user_id, limit=20)

        return templates.TemplateResponse(
            "user_detail.html",
            {
                "request": request,
                "session": session,
                "user_id": user_id,
                "verification": verification,
                "agreement": agreement,
                "guilds": guilds,
                "audit": audit_entries,
            },
        )

    @app.get("/dashboard/agreement/{agreement_id}", response_class=HTMLResponse)
    async def agreement_page(request: Request, agreement_id: str):
        session = get_session_guild(request)
        agreement = await db.get_agreement_by_id(agreement_id)
        if not agreement:
            raise HTTPException(status_code=404, detail="Agreement not found")

        return templates.TemplateResponse(
            "agreement.html",
            {"request": request, "session": session, "agreement": agreement},
        )

    # ── Settings ────────────────────────────────────────────────────

    @app.get("/dashboard/settings", response_class=HTMLResponse)
    async def settings_page(request: Request):
        session = get_session_guild(request)
        if session.get("is_master"):
            return RedirectResponse("/dashboard")
        guild_id = session["guild_id"]
        roles = await db.get_guild_roles(guild_id)
        current_role_id = await db.get_verified_role_id(guild_id)
        return templates.TemplateResponse(
            "settings.html",
            {
                "request": request,
                "session": session,
                "roles": roles,
                "current_role_id": current_role_id,
                "success": request.query_params.get("saved"),
            },
        )

    @app.post("/dashboard/settings")
    @limiter.limit("10/minute")
    async def save_settings(request: Request):
        session = get_session_guild(request)
        if session.get("is_master"):
            raise HTTPException(status_code=403)
        guild_id = session["guild_id"]
        form = await request.form()
        role_id_str = form.get("verified_role_id", "").strip()
        if role_id_str:
            await db.set_verified_role_id(guild_id, int(role_id_str))
            await db.audit("SETTINGS_UPDATED", guild_id=guild_id, details=f"verified_role_id={role_id_str}")
        else:
            await db.set_verified_role_id(guild_id, None)
            await db.audit("SETTINGS_UPDATED", guild_id=guild_id, details="verified_role_id=None")
        return RedirectResponse("/dashboard/settings?saved=1", status_code=303)

    # ── JSON API ──────────────────────────────────────────────────

    async def api_auth(request: Request) -> dict:
        api_key = request.headers.get("X-API-Key", "")
        if config.api_master_key and api_key == config.api_master_key:
            return {"guild_id": 0, "is_master": True}
        guild = await db.get_guild_by_api_key(api_key)
        if not guild:
            raise HTTPException(status_code=401, detail="Invalid API key")
        return {"guild_id": guild["guild_id"], "is_master": False}

    @app.get("/api/v1/status")
    @limiter.limit("30/minute")
    async def api_status(request: Request):
        return {"status": "operational", "service": "AgeGate", "version": "1.0.0"}

    @app.get("/api/v1/user/{user_id}")
    @limiter.limit("30/minute")
    async def api_user(request: Request, user_id: int, auth: dict = Depends(api_auth)):
        verification = await db.get_verification(user_id)
        agreement = await db.get_agreement_by_user(user_id)
        guilds = await db.get_user_guilds(user_id)
        return {
            "user_id": user_id,
            "verification": verification,
            "agreement": {k: v for k, v in agreement.items() if k != "document_text"} if agreement else None,
            "guilds": guilds,
        }

    @app.get("/api/v1/agreement/{agreement_id}")
    @limiter.limit("15/minute")
    async def api_agreement(request: Request, agreement_id: str, auth: dict = Depends(api_auth)):
        agreement = await db.get_agreement_by_id(agreement_id)
        if not agreement:
            raise HTTPException(status_code=404, detail="Agreement not found")
        return agreement

    @app.get("/api/v1/guild/members")
    @limiter.limit("10/minute")
    async def api_guild_members(request: Request, auth: dict = Depends(api_auth)):
        if auth.get("is_master"):
            raise HTTPException(status_code=400, detail="Specify a guild — master key has no default guild")
        return await db.get_guild_members(auth["guild_id"])

    @app.get("/api/v1/guild/stats")
    @limiter.limit("30/minute")
    async def api_guild_stats(request: Request, auth: dict = Depends(api_auth)):
        if auth.get("is_master"):
            return await db.get_global_stats()
        return await db.get_guild_stats(auth["guild_id"])

    return app
