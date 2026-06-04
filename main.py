from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, HTMLResponse
from starlette.middleware.base import BaseHTTPMiddleware
from pydantic import BaseModel
from typing import Optional
import uvicorn
import statistics
import traceback
import hashlib
import os
import secrets

from vinted_client import make_session, get_user_by_login, get_user_profile, get_all_user_items, search_items
from database import (
    init_db, add_monitored_seller, get_monitored_sellers, remove_monitored_seller,
    save_price_snapshot, get_price_history, get_latest_items_for_user,
    save_profile_snapshot, get_profile_history,
    get_price_changes, get_item_trends, get_total_estimated_revenue
)

app = FastAPI(title="Vinted Analyzer")
app.mount("/static", StaticFiles(directory="static"), name="static")

# ── Auth ───────────────────────────────────────────────────────────────────────
APP_PASSWORD = os.environ.get("APP_PASSWORD", "vinted2024")
_SESSION_SECRET = os.environ.get("SESSION_SECRET", secrets.token_hex(32))
_PUBLIC_PATHS = {"/login", "/favicon.ico"}

def _make_token(password: str) -> str:
    return hashlib.sha256(f"{password}:{_SESSION_SECRET}".encode()).hexdigest()

VALID_TOKEN = _make_token(APP_PASSWORD)


class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path in _PUBLIC_PATHS or request.url.path.startswith("/static"):
            return await call_next(request)
        token = request.cookies.get("auth_token")
        if token != VALID_TOKEN:
            if request.url.path.startswith("/api"):
                return JSONResponse({"detail": "Non autenticato"}, status_code=401)
            return RedirectResponse("/login")
        return await call_next(request)

app.add_middleware(AuthMiddleware)


@app.on_event("startup")
def startup():
    init_db()


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    return JSONResponse(status_code=500, content={"detail": f"Errore interno: {exc}", "trace": traceback.format_exc()})


# ── Session cookie (opzionale, per dati privati) ──────────────────────────────
_cookie_store: dict[str, str] = {}


class CookiePayload(BaseModel):
    cookie: str


@app.post("/api/cookie")
def set_cookie(payload: CookiePayload):
    _cookie_store["value"] = payload.cookie.strip()
    return {"ok": True}


def _session():
    return make_session(_cookie_store.get("value"))


def _parse_price(value) -> Optional[float]:
    """Accetta stringa, intero, float o dict {amount: ...}."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    if isinstance(value, dict):
        for key in ("amount", "value", "price"):
            if key in value:
                return _parse_price(value[key])
    return None


# ── Profilo utente ─────────────────────────────────────────────────────────────
@app.get("/api/profile/{username}")
def profile(username: str, save: bool = False):
    s = _session()
    try:
        user = get_user_by_login(s, username)
    except ValueError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(502, f"Errore Vinted: {e}")

    user_id = user["id"]
    try:
        full = get_user_profile(s, user_id)
    except Exception as e:
        raise HTTPException(502, f"Errore Vinted: {e}")

    if save:
        save_profile_snapshot(user_id, full)

    history = get_profile_history(user_id)
    return {"profile": full, "history": history}


@app.get("/api/profile/{username}/snapshot")
def snapshot_profile(username: str):
    return profile(username, save=True)


# ── Articoli di un venditore ───────────────────────────────────────────────────
@app.get("/api/items/{username}")
def user_items(username: str, snapshot: bool = False):
    s = _session()
    try:
        user = get_user_by_login(s, username)
    except ValueError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(502, f"Errore Vinted: {e}")

    user_id = user["id"]
    try:
        items = get_all_user_items(s, user_id)
    except Exception as e:
        raise HTTPException(502, f"Errore Vinted: {e}")

    if snapshot:
        save_price_snapshot(items, user_id)

    prices = [p for i in items for p in [_parse_price(i.get("price"))] if p is not None]
    stats = {}
    if prices:
        stats = {
            "count": len(items),
            "min_price": min(prices),
            "max_price": max(prices),
            "avg_price": round(statistics.mean(prices), 2),
            "median_price": round(statistics.median(prices), 2),
            "total_value": round(sum(prices), 2),
        }
    else:
        stats = {"count": len(items), "min_price": 0, "max_price": 0,
                 "avg_price": 0, "median_price": 0, "total_value": 0}

    return {"user_id": user_id, "items": items, "stats": stats}


@app.get("/api/items/{username}/history")
def items_history(username: str):
    s = _session()
    try:
        user = get_user_by_login(s, username)
    except ValueError as e:
        raise HTTPException(404, str(e))
    user_id = user["id"]
    return {"user_id": user_id, "items": get_latest_items_for_user(user_id)}


@app.get("/api/items/{username}/history/{item_id}")
def item_price_history(username: str, item_id: int):
    s = _session()
    try:
        user = get_user_by_login(s, username)
    except ValueError as e:
        raise HTTPException(404, str(e))
    return get_price_history(user["id"], item_id)


# ── Monitoraggio venditori ─────────────────────────────────────────────────────
class MonitorPayload(BaseModel):
    username: str


@app.post("/api/monitor")
def add_monitor(payload: MonitorPayload):
    s = _session()
    try:
        user = get_user_by_login(s, payload.username)
    except ValueError as e:
        raise HTTPException(404, str(e))
    add_monitored_seller(user["id"], user["login"])
    return {"ok": True, "user_id": user["id"], "login": user["login"]}


@app.get("/api/monitor")
def list_monitors():
    return get_monitored_sellers()


@app.delete("/api/monitor/{user_id}")
def del_monitor(user_id: int):
    remove_monitored_seller(user_id)
    return {"ok": True}


@app.post("/api/monitor/refresh")
def refresh_all():
    """Scatta uno snapshot prezzi + profilo per tutti i venditori monitorati."""
    sellers = get_monitored_sellers()
    s = _session()
    results = []
    for seller in sellers:
        uid = seller["user_id"]
        try:
            items = get_all_user_items(s, uid)
            save_price_snapshot(items, uid)
            profile_data = get_user_profile(s, uid)
            save_profile_snapshot(uid, profile_data)
            results.append({"user_id": uid, "login": seller["login"], "ok": True, "items": len(items)})
        except Exception as e:
            results.append({"user_id": uid, "login": seller["login"], "ok": False, "error": str(e)})
    return results


# ── Debug ─────────────────────────────────────────────────────────────────────
@app.get("/api/debug/{username}")
def debug_user(username: str):
    """Ritorna la risposta raw di Vinted per diagnostica."""
    s = _session()
    # Mostra la catena di redirect della pagina membro
    import re
    resp = s.get(f"https://www.vinted.it/member/{username}", timeout=15, allow_redirects=True)
    redirect_info = {
        "final_url": resp.url,
        "status_code": resp.status_code,
        "history": [str(r.url) for r in resp.history],
    }
    match = re.search(r"/member/(\d+)", resp.url)
    if not match:
        return {"redirect": redirect_info, "error": "ID utente non trovato nell'URL finale"}
    user_id = int(match.group(1))
    try:
        from vinted_client import get_user_items, get_user_profile
        profile = get_user_profile(s, user_id)
        raw = get_user_items(s, user_id, page=1, per_page=3)
        sample = raw.get("items", [])[:1]
        return {
            "redirect": redirect_info,
            "user_id": user_id,
            "login": profile.get("login"),
            "sample_item_user": sample[0]["user"]["login"] if sample else None,
            "price_format": sample[0].get("price") if sample else None,
        }
    except Exception as e:
        return {"redirect": redirect_info, "user_id": user_id, "error": str(e), "trace": traceback.format_exc()}


# ── Ricerca ────────────────────────────────────────────────────────────────────
@app.get("/api/search")
def search(
    q: str = Query(..., min_length=1),
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
    page: int = 1,
    order: str = "relevance",
):
    s = _session()
    try:
        data = search_items(s, q, min_price=min_price, max_price=max_price, page=page, order=order)
    except Exception as e:
        raise HTTPException(502, f"Errore Vinted: {e}")
    items = data.get("items", [])
    prices = [p for i in items for p in [_parse_price(i.get("price"))] if p is not None]
    stats = {}
    if prices:
        stats = {
            "count": len(items),
            "min_price": min(prices),
            "max_price": max(prices),
            "avg_price": round(statistics.mean(prices), 2),
        }
    return {"items": items, "stats": stats, "pagination": data.get("pagination", {})}


# ── Analisi prezzi ─────────────────────────────────────────────────────────────
@app.get("/api/analysis/price-changes/{username}")
def price_changes(username: str):
    s = _session()
    try:
        user = get_user_by_login(s, username)
    except Exception as e:
        raise HTTPException(404, str(e))
    changes = get_price_changes(user["id"])
    return {"user_id": user["id"], "changes": changes}


@app.get("/api/analysis/trends/{username}")
def item_trends(username: str):
    s = _session()
    try:
        user = get_user_by_login(s, username)
    except Exception as e:
        raise HTTPException(404, str(e))
    uid = user["id"]
    periods = get_item_trends(uid)
    revenue = get_total_estimated_revenue(uid)
    profile_hist = get_profile_history(uid)
    return {"user_id": uid, "periods": periods, "revenue_est_total": revenue, "profile_history": profile_hist}


@app.get("/api/analysis/competition")
def competition(
    q: str = Query(..., min_length=1),
    user_id: Optional[int] = None,
    username: Optional[str] = None,
):
    s = _session()
    try:
        data = search_items(s, q, per_page=96, order="newest_first")
    except Exception as e:
        raise HTTPException(502, f"Errore Vinted: {e}")
    market_items = data.get("items", [])
    market_prices = [p for i in market_items for p in [_parse_price(i.get("price"))] if p is not None]
    market_avg = round(statistics.mean(market_prices), 2) if market_prices else 0
    market_min = min(market_prices) if market_prices else 0
    market_max = max(market_prices) if market_prices else 0

    # If user provided, compare their items vs market
    user_comparison = []
    if username or user_id:
        try:
            uid = user_id
            if username and not uid:
                u = get_user_by_login(s, username)
                uid = u["id"]
            # Get latest snapshot items
            user_items_snap = get_latest_items_for_user(uid)
            for item in user_items_snap:
                up = item.get("price", 0) or 0
                if market_avg > 0:
                    diff_pct = round((up - market_avg) / market_avg * 100, 1)
                else:
                    diff_pct = 0
                user_comparison.append({
                    "item_id": item["item_id"],
                    "title": item["title"],
                    "your_price": up,
                    "market_avg": market_avg,
                    "diff_pct": diff_pct,
                    "position": "sopra" if diff_pct > 5 else ("sotto" if diff_pct < -5 else "nella media"),
                })
        except Exception:
            pass

    return {
        "query": q,
        "market_count": len(market_items),
        "market_avg": market_avg,
        "market_min": market_min,
        "market_max": market_max,
        "market_items": market_items[:12],  # sample for display
        "user_comparison": user_comparison,
    }


# ── Auth routes ───────────────────────────────────────────────────────────────
@app.get("/login", response_class=HTMLResponse)
def login_page(error: str = ""):
    err_html = f'<p class="error">{error}</p>' if error else ""
    return HTMLResponse(f"""<!DOCTYPE html>
<html lang="it">
<head>
  <meta charset="UTF-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>Vinted Analyzer — Accesso</title>
  <style>
    *{{box-sizing:border-box;margin:0;padding:0}}
    body{{font-family:system-ui,sans-serif;background:#f5f5f5;display:flex;align-items:center;justify-content:center;min-height:100vh}}
    .card{{background:white;border-radius:14px;padding:40px 36px;box-shadow:0 4px 24px rgba(0,0,0,.10);width:100%;max-width:380px;text-align:center}}
    .logo{{font-size:2.8rem;margin-bottom:8px}}
    h1{{font-size:1.4rem;color:#1a1a1a;margin-bottom:4px}}
    .sub{{color:#888;font-size:0.9rem;margin-bottom:28px}}
    input{{width:100%;padding:12px 14px;border:1px solid #e0e0e0;border-radius:8px;font-size:1rem;margin-bottom:14px;outline:none}}
    input:focus{{border-color:#09b1ba;box-shadow:0 0 0 2px #09b1ba33}}
    button{{width:100%;padding:12px;background:#09b1ba;color:white;border:none;border-radius:8px;font-size:1rem;font-weight:600;cursor:pointer}}
    button:hover{{background:#078a92}}
    .error{{color:#c62828;background:#ffebee;padding:10px 14px;border-radius:8px;font-size:0.88rem;margin-bottom:16px}}
  </style>
</head>
<body>
  <div class="card">
    <div class="logo">👗</div>
    <h1>Vinted Analyzer</h1>
    <p class="sub">Inserisci la password per accedere</p>
    {err_html}
    <form method="post" action="/login">
      <input type="password" name="password" placeholder="Password" autofocus required/>
      <button type="submit">Accedi</button>
    </form>
  </div>
</body>
</html>""")


@app.post("/login")
async def login_submit(request: Request):
    form = await request.form()
    password = form.get("password", "")
    if _make_token(password) == VALID_TOKEN:
        response = RedirectResponse("/", status_code=303)
        response.set_cookie("auth_token", VALID_TOKEN, httponly=True, samesite="lax", max_age=60*60*24*30)
        return response
    return RedirectResponse("/login?error=Password+errata", status_code=303)


@app.get("/logout")
def logout():
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie("auth_token")
    return response


# ── Frontend ───────────────────────────────────────────────────────────────────
@app.get("/")
def root():
    return FileResponse("static/index.html")


if __name__ == "__main__":
    import os
    port = int(os.environ.get("PORT", 8000))
    reload = os.environ.get("RAILWAY_ENVIRONMENT") is None
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=reload)
