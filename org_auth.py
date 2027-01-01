"""Discord OAuth2 login for Mongrel Hub Central (members-only)."""
from collections import defaultdict
from html import escape as html_escape
import logging
import os
import secrets
import threading
import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlencode, urlparse

from fastapi import APIRouter, Body, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
import httpx

logger = logging.getLogger("mongrel.central.org")

router = APIRouter(prefix="/api/org", tags=["org-auth"])

DEFAULT_GUILD_ID = "1246275219866517615"
DEFAULT_REDIRECT_URI = "https://mongrel-hub-central.fly.dev/api/org/callback"
DEFAULT_DISCORD_API = "https://discord.com/api"
DEFAULT_AUTHORIZE_URL = "https://discord.com/oauth2/authorize"

PENDING_TTL = 300.0
RESULT_TTL = 300.0
MAX_PENDING = 500
AUTH_RATE_LIMIT = int(os.getenv("MONGREL_AUTH_RATE", "30"))

_lock = threading.Lock()
_pending: Dict[str, Dict[str, Any]] = {}
_state_to_login: Dict[str, str] = {}
_auth_rate: Dict[str, list] = defaultdict(list)

# Optional transport override for unit tests.
_http_client_factory: Optional[Callable[[], httpx.AsyncClient]] = None


def _cfg() -> Dict[str, str]:
    return {
        "client_id": os.getenv("DISCORD_CLIENT_ID", "").strip(),
        "client_secret": os.getenv("DISCORD_CLIENT_SECRET", "").strip(),
        "guild_id": os.getenv("DISCORD_GUILD_ID", DEFAULT_GUILD_ID).strip() or DEFAULT_GUILD_ID,
        "redirect_uri": os.getenv("DISCORD_REDIRECT_URI", DEFAULT_REDIRECT_URI).strip() or DEFAULT_REDIRECT_URI,
        "api_base": (os.getenv("DISCORD_API_BASE", DEFAULT_DISCORD_API).strip() or DEFAULT_DISCORD_API).rstrip("/"),
        "authorize_url": (os.getenv("DISCORD_AUTHORIZE_URL", DEFAULT_AUTHORIZE_URL).strip() or DEFAULT_AUTHORIZE_URL),
    }


def _is_configured(cfg: Optional[Dict[str, str]] = None) -> bool:
    c = cfg or _cfg()
    return bool(c["client_id"] and c["client_secret"])


def _client_ip(request: Request) -> str:
    fwd = request.headers.get("fly-client-ip") or request.headers.get("x-forwarded-for") or ""
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _check_auth_rate(request: Request) -> None:
    ip = _client_ip(request)
    now = time.time()
    with _lock:
        recent = [t for t in _auth_rate[ip] if now - t < 60.0]
        if len(recent) >= AUTH_RATE_LIMIT:
            _auth_rate[ip] = recent
            raise HTTPException(429, "Too many login requests. Please wait a moment and try again.")
        recent.append(now)
        _auth_rate[ip] = recent


def _prune_locked(now: Optional[float] = None) -> None:
    ts = time.time() if now is None else now
    expired_ids = [lid for lid, rec in _pending.items() if ts >= rec.get("expires_at", 0)]
    for lid in expired_ids:
        rec = _pending.pop(lid, None)
        if rec and rec.get("state"):
            _state_to_login.pop(rec["state"], None)
    # Clean dangling state pointers if any
    for st, lid in list(_state_to_login.items()):
        if lid not in _pending:
            _state_to_login.pop(st, None)


def _validate_return_url(return_url: Optional[str]) -> str:
    if not return_url:
        return ""
    raw = str(return_url).strip()
    if len(raw) > 512 or any(c in raw for c in "\r\n"):
        raise HTTPException(400, "Invalid return_url")
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(400, "Invalid return_url")
    if parsed.username or parsed.password:
        raise HTTPException(400, "Invalid return_url")
    if parsed.path != "/api/org/central-complete":
        raise HTTPException(400, "return_url must target /api/org/central-complete")
    return raw


def _html_page(title: str, heading: str, body: str, *, status_code: int = 200, ok: bool = True) -> HTMLResponse:
    accent = "#4ad7ff" if ok else "#ff6b6b"
    html = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<title>{html_escape(title)}</title>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "</head><body style='font-family:system-ui,-apple-system,sans-serif;"
        "background:#03080d;color:#eaf6fb;text-align:center;padding:4rem 1.5rem;margin:0'>"
        "<div style='max-width:460px;margin:0 auto;padding:2rem;border-radius:12px;"
        "background:#09141f;border:1px solid #163047'>"
        f"<h1 style='margin:0 0 0.75rem;font-size:1.5rem;color:{accent}'>{html_escape(heading)}</h1>"
        f"<p style='margin:0;line-height:1.5;color:#cfe4ef'>{html_escape(body)}</p>"
        "</div></body></html>"
    )
    return HTMLResponse(html, status_code=status_code)


def _make_http_client() -> httpx.AsyncClient:
    if _http_client_factory is not None:
        return _http_client_factory()
    return httpx.AsyncClient(timeout=10.0)


@router.get("/status")
async def org_status():
    cfg = _cfg()
    return {
        "configured": _is_configured(cfg),
        "guild_id": cfg["guild_id"],
        "redirect_uri": cfg["redirect_uri"],
        "members_only": True,
    }


@router.post("/start")
async def org_start(request: Request, payload: Optional[Dict[str, Any]] = Body(None)):
    _check_auth_rate(request)
    cfg = _cfg()
    if not _is_configured(cfg):
        raise HTTPException(503, "Discord login is not configured on the central hub.")
    body = payload if isinstance(payload, dict) else {}
    return_url = _validate_return_url(body.get("return_url"))

    now = time.time()
    login_id = secrets.token_urlsafe(24)
    poll_secret = secrets.token_urlsafe(32)
    state = secrets.token_urlsafe(24)

    with _lock:
        _prune_locked(now)
        if len(_pending) >= MAX_PENDING:
            # Drop the oldest entry to stay memory-bounded
            oldest = min(_pending.items(), key=lambda kv: kv[1].get("created_at", 0))[0]
            old_rec = _pending.pop(oldest, None)
            if old_rec and old_rec.get("state"):
                _state_to_login.pop(old_rec["state"], None)
        _pending[login_id] = {
            "status": "pending",
            "poll_secret": poll_secret,
            "state": state,
            "return_url": return_url,
            "created_at": now,
            "expires_at": now + PENDING_TTL,
            "user": None,
            "error": None,
        }
        _state_to_login[state] = login_id

    return {
        "login_id": login_id,
        "poll_secret": poll_secret,
        "expires_in": int(PENDING_TTL),
        "login_path": f"/api/org/login?login_id={login_id}",
    }


@router.get("/login")
async def org_login(request: Request, login_id: str = ""):
    _check_auth_rate(request)
    cfg = _cfg()
    if not _is_configured(cfg):
        return _html_page(
            "Mongrel Hub — Login unavailable",
            "Discord login is not available",
            "Discord login is not configured on the central hub right now.",
            status_code=503,
            ok=False,
        )
    if not login_id:
        return _html_page(
            "Mongrel Hub — Invalid login",
            "Invalid login link",
            "Please start Discord login from your Mongrel Hub app or dashboard.",
            status_code=400,
            ok=False,
        )
    now = time.time()
    with _lock:
        _prune_locked(now)
        rec = _pending.get(login_id)
        state = rec.get("state") if isinstance(rec, dict) and rec.get("status") == "pending" else None

    if not state:
        return _html_page(
            "Mongrel Hub — Login expired",
            "Login link expired",
            "This login attempt has expired or was already used. Please start login again from Mongrel Hub.",
            status_code=400,
            ok=False,
        )

    params = urlencode({
        "client_id": cfg["client_id"],
        "redirect_uri": cfg["redirect_uri"],
        "response_type": "code",
        "scope": "identify guilds.members.read",
        "state": state,
    })
    return RedirectResponse(f"{cfg['authorize_url']}?{params}", status_code=302)


@router.get("/callback")
async def org_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    _check_auth_rate(request)
    cfg = _cfg()
    if not _is_configured(cfg):
        return _html_page(
            "Mongrel Hub — Login unavailable",
            "Discord login is not available",
            "Discord login is not configured on the central hub.",
            status_code=503,
            ok=False,
        )

    now = time.time()
    with _lock:
        _prune_locked(now)
        login_id = _state_to_login.pop(state, None) if state else None
        rec = _pending.get(login_id) if login_id else None
        if rec is None or rec.get("status") != "pending":
            rec = None

    if error:
        if rec is not None:
            with _lock:
                rec["status"] = "cancelled"
                rec["error"] = "Discord login was cancelled."
                rec["expires_at"] = time.time() + RESULT_TTL
        return _html_page(
            "Mongrel Hub — Login cancelled",
            "Discord login cancelled",
            "You cancelled Discord authorization. You can close this tab and try again.",
            status_code=400,
            ok=False,
        )

    if not code or rec is None:
        return _html_page(
            "Mongrel Hub — Invalid callback",
            "Invalid or expired login",
            "This Discord login session is invalid or has expired. Please start login again from Mongrel Hub.",
            status_code=400,
            ok=False,
        )

    try:
        async with _make_http_client() as client:
            token_resp = await client.post(
                f"{cfg['api_base']}/oauth2/token",
                data={
                    "client_id": cfg["client_id"],
                    "client_secret": cfg["client_secret"],
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": cfg["redirect_uri"],
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if token_resp.status_code != 200:
                logger.warning("Discord token exchange failed with status %s", token_resp.status_code)
                with _lock:
                    rec["status"] = "error"
                    rec["error"] = "Discord token exchange failed."
                    rec["expires_at"] = time.time() + RESULT_TTL
                return _html_page(
                    "Mongrel Hub — Login failed",
                    "Discord login failed",
                    "Could not complete Discord sign-in. Please close this tab and try again.",
                    status_code=502,
                    ok=False,
                )
            token_data = token_resp.json()
            access_token = token_data.get("access_token")
            if not access_token:
                with _lock:
                    rec["status"] = "error"
                    rec["error"] = "Discord did not return an access token."
                    rec["expires_at"] = time.time() + RESULT_TTL
                return _html_page(
                    "Mongrel Hub — Login failed",
                    "Discord login failed",
                    "Discord did not return a valid session. Please try again.",
                    status_code=502,
                    ok=False,
                )

            auth_headers = {"Authorization": f"Bearer {access_token}"}
            user_resp = await client.get(f"{cfg['api_base']}/users/@me", headers=auth_headers)
            if user_resp.status_code != 200:
                logger.warning("Discord /users/@me failed with status %s", user_resp.status_code)
                with _lock:
                    rec["status"] = "error"
                    rec["error"] = "Could not load your Discord profile."
                    rec["expires_at"] = time.time() + RESULT_TTL
                return _html_page(
                    "Mongrel Hub — Login failed",
                    "Could not load Discord profile",
                    "Please close this tab and try again.",
                    status_code=502,
                    ok=False,
                )
            user_data = user_resp.json()

            member_resp = await client.get(
                f"{cfg['api_base']}/users/@me/guilds/{cfg['guild_id']}/member",
                headers=auth_headers,
            )
            if member_resp.status_code != 200:
                logger.info("Rejected non-member Discord login (member status=%s)", member_resp.status_code)
                with _lock:
                    rec["status"] = "not_member"
                    rec["error"] = "This app is only for members of our Discord server."
                    rec["expires_at"] = time.time() + RESULT_TTL
                return _html_page(
                    "Mongrel Hub — Members only",
                    "Access denied",
                    "This app is only for members of our Discord server.",
                    status_code=403,
                    ok=False,
                )
            member_data = member_resp.json()
    except httpx.HTTPError as exc:
        logger.warning("Discord OAuth HTTP error: %s", exc)
        with _lock:
            rec["status"] = "error"
            rec["error"] = "Could not reach Discord."
            rec["expires_at"] = time.time() + RESULT_TTL
        return _html_page(
            "Mongrel Hub — Discord unreachable",
            "Could not reach Discord",
            "Please check your connection and try again in a moment.",
            status_code=502,
            ok=False,
        )

    profile = {
        "id": str(user_data.get("id") or ""),
        "username": str(user_data.get("username") or ""),
        "global_name": str(
            user_data.get("global_name")
            or member_data.get("nick")
            or user_data.get("username")
            or ""
        ),
        "avatar": user_data.get("avatar"),
        "roles": [str(r) for r in (member_data.get("roles") or [])],
    }

    with _lock:
        rec["status"] = "ready"
        rec["user"] = profile
        rec["expires_at"] = time.time() + RESULT_TTL
        return_url = rec.get("return_url") or ""

    if return_url:
        return RedirectResponse(return_url, status_code=302)

    return _html_page(
        "Mongrel Hub — Logged in",
        "Logged in to Mongrel Hub",
        "You can close this tab and return to the app.",
        status_code=200,
        ok=True,
    )


@router.post("/claim")
async def org_claim(
    request: Request,
    payload: Dict[str, Any] = Body(...),
    x_login_secret: Optional[str] = Header(None),
):
    _check_auth_rate(request)
    login_id = str(payload.get("login_id") or "").strip()
    poll_secret = str(payload.get("poll_secret") or x_login_secret or "").strip()
    if not login_id or not poll_secret:
        raise HTTPException(400, "login_id and poll_secret are required")

    now = time.time()
    with _lock:
        _prune_locked(now)
        rec = _pending.get(login_id)
        if rec is None:
            raise HTTPException(404, "Login session expired or already claimed")
        if not secrets.compare_digest(rec["poll_secret"], poll_secret):
            raise HTTPException(403, "Invalid login secret")
        if rec["status"] == "pending":
            return {"status": "pending"}
        # Terminal status: single-use, remove immediately.
        _pending.pop(login_id, None)
        if rec.get("state"):
            _state_to_login.pop(rec["state"], None)

    if rec["status"] == "ready":
        return {"status": "ready", "user": rec["user"]}
    return {"status": rec["status"], "error": rec.get("error") or "Login failed."}

