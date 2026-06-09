from dotenv import load_dotenv
load_dotenv()

from fastapi import FastAPI, HTTPException, Query, Request, File, UploadFile, Form
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, HTMLResponse
from starlette.middleware.base import BaseHTTPMiddleware
from pydantic import BaseModel
from typing import Optional, List
import uvicorn
import statistics
import traceback
import hashlib
import os
import secrets
import smtplib
import re
import base64 as _b64
from urllib.parse import quote_plus
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from vinted_client import make_session, get_user_by_login, get_user_profile, get_all_user_items, search_items, get_item_detail
from database import (
    init_db, add_monitored_seller, get_monitored_sellers, remove_monitored_seller,
    save_price_snapshot, get_price_history, get_latest_items_for_user,
    save_profile_snapshot, get_profile_history,
    get_price_changes, get_item_trends, get_total_estimated_revenue,
    get_sold_items_history, get_scheduler_config, set_scheduler_config,
    get_avg_sell_time, get_weekly_summary, get_period_summary, get_email_config, set_email_config,
    get_watchlist, add_watchlist, delete_watchlist, update_watchlist_check,
    save_watchlist_hit, get_watchlist_hits, mark_hits_read, count_unread_hits,
    item_matches_sizes,
    add_tracked_keyword, get_tracked_keywords, get_tracked_keyword, remove_tracked_keyword,
    save_keyword_snapshot, get_keyword_history, get_keyword_latest, get_keyword_trend
)
from seasonal import get_seasonal_keywords
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
import logging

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


import asyncio
import json

# ── Scheduler ─────────────────────────────────────────────────────────────────
_scheduler = BackgroundScheduler(timezone="Europe/Rome")
logging.getLogger("apscheduler").setLevel(logging.WARNING)
_sse_clients: list[asyncio.Queue] = []


# Termini di categoria generici che i venditori spesso omettono dal titolo
# (es. "Nike Shox R4" invece di "scarpe Nike Shox R4") — non vanno richiesti
# come match esatto, altrimenti si perdono inserzioni valide.
_GENERIC_QUERY_WORDS = {
    "scarpe", "scarpa", "scarponi", "scarponcini", "sneaker", "sneakers",
    "borsa", "borsetta", "borse", "zaino", "zaini", "marsupio",
    "felpa", "felpe", "maglietta", "magliette", "maglia", "maglie", "maglione", "maglioni",
    "pantaloni", "pantalone", "jeans", "shorts", "bermuda",
    "vestito", "vestiti", "abito", "abiti", "gonna", "gonne",
    "giacca", "giacche", "cappotto", "cappotti", "piumino", "piumini",
    "camicia", "camicie", "gilet", "tuta", "tute",
    "stivali", "stivaletti", "sandali", "ciabatte", "infradito",
    "cappello", "cappelli", "sciarpa", "sciarpe", "guanti", "cintura", "cinture", "occhiali",
    "costume", "costumi", "top", "canotta", "canottiera",
    "uomo", "donna", "bambino", "bambina", "ragazzo", "ragazza",
    "taglia", "size", "nuovo", "nuova", "usato", "usata",
}


def _query_keywords(query: str) -> list[str]:
    words = re.findall(r"[a-zà-ÿ0-9]+", (query or "").lower())
    significant = [w for w in words if w not in _GENERIC_QUERY_WORDS and len(w) > 1]
    return significant or words


def _item_matches_query(item: dict, query: str) -> bool:
    """Verifica che l'annuncio contenga davvero le parole chiave specifiche
    della ricerca (marca/modello), per evitare falsi positivi che Vinted
    a volte restituisce con order=newest_first (es. categorie troppo larghe)."""
    keywords = _query_keywords(query)
    if not keywords:
        return True
    haystack = f"{item.get('title','')} {item.get('brand_title','')}".lower()
    return all(kw in haystack for kw in keywords)


def _broadcast_new_items(hits: list[dict]):
    """Manda i nuovi articoli a tutti i client SSE connessi."""
    for q in list(_sse_clients):
        try:
            q.put_nowait(hits)
        except Exception:
            pass


def _check_watchlist():
    """Controlla ogni alert della watchlist e salva i nuovi articoli trovati."""
    items_list = get_watchlist()
    if not items_list:
        return
    s = make_session(_cookie_store.get("value"))
    all_new = []
    for w in items_list:
        try:
            data = search_items(s, w["query"], min_price=w.get("min_price"),
                                max_price=w.get("max_price"), per_page=96, order="newest_first")
            for item in data.get("items", []):
                # Scarta risultati irrilevanti che Vinted a volte include (es. categorie troppo larghe)
                if not _item_matches_query(item, w["query"]):
                    continue
                # Filtra per taglia e brand se specificati
                if not item_matches_sizes(item, w.get("sizes")):
                    continue
                if w.get("brand"):
                    item_brand = (item.get("brand_title") or item.get("brand") or "").lower()
                    if w["brand"].lower() not in item_brand:
                        continue
                if save_watchlist_hit(w["id"], item):
                    photos = item.get("photos", [])
                    photo = photos[0].get("url", "") if photos else ""
                    raw_price = item.get("price")
                    if isinstance(raw_price, dict):
                        raw_price = raw_price.get("amount", 0)
                    all_new.append({
                        "query": w["query"],
                        "title": item.get("title", ""),
                        "price": float(raw_price or 0),
                        "photo_url": photo,
                        "item_url": item.get("url", ""),
                        "seller": item.get("user", {}).get("login", ""),
                        "size": item.get("size_title", ""),
                        "brand": item.get("brand_title", ""),
                        "watchlist_id": w["id"],
                    })
            update_watchlist_check(w["id"])
        except Exception:
            pass
    if all_new:
        _broadcast_new_items(all_new)


def _auto_snapshot():
    sellers = get_monitored_sellers()
    if not sellers:
        return
    s = make_session(_cookie_store.get("value"))
    for seller in sellers:
        try:
            items = get_all_user_items(s, seller["user_id"])
            save_price_snapshot(items, seller["user_id"])
            profile_data = get_user_profile(s, seller["user_id"])
            save_profile_snapshot(seller["user_id"], profile_data)
        except Exception:
            pass


def _auto_keyword_snapshot():
    """Campiona periodicamente le keyword tracciate per costruire uno storico dei trend."""
    keywords = get_tracked_keywords()
    if not keywords:
        return
    s = make_session(_cookie_store.get("value"))
    for kw in keywords:
        try:
            stats = _sample_keyword_stats(s, kw["keyword"], pages=2)
            if stats:
                save_keyword_snapshot(kw["keyword"], **stats)
        except Exception:
            pass


def _reschedule(interval_hours: int):
    if _scheduler.get_job("auto_snapshot"):
        _scheduler.remove_job("auto_snapshot")
    _scheduler.add_job(_auto_snapshot, IntervalTrigger(hours=interval_hours), id="auto_snapshot", replace_existing=True)


@app.on_event("startup")
def startup():
    init_db()
    cfg = get_scheduler_config()
    _reschedule(cfg["interval_hours"])
    # Weekly report every Monday at 08:00
    _scheduler.add_job(
        lambda: _send_report_email(get_email_config().get("report_username", "")),
        "cron", day_of_week="mon", hour=8, minute=0,
        id="weekly_report", replace_existing=True
    )
    _scheduler.add_job(_check_watchlist, IntervalTrigger(minutes=1), id="watchlist_check", replace_existing=True)
    _scheduler.add_job(_auto_keyword_snapshot, IntervalTrigger(hours=12), id="keyword_snapshot", replace_existing=True)
    _scheduler.start()


@app.on_event("shutdown")
def shutdown():
    _scheduler.shutdown(wait=False)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    return JSONResponse(status_code=500, content={"detail": f"Errore interno: {exc}", "trace": traceback.format_exc()})


# ── Session cookie (opzionale, per dati privati) ──────────────────────────────
_COOKIE_FILE = os.environ.get("COOKIE_FILE", "session_cookie.txt")
_cookie_store: dict[str, str] = {}

def _load_cookie():
    try:
        with open(_COOKIE_FILE, "r", encoding="utf-8") as f:
            val = f.read().strip()
            if val:
                _cookie_store["value"] = val
    except FileNotFoundError:
        pass

def _save_cookie(value: str):
    with open(_COOKIE_FILE, "w", encoding="utf-8") as f:
        f.write(value)

_load_cookie()


class CookiePayload(BaseModel):
    cookie: str


@app.post("/api/cookie")
def set_cookie(payload: CookiePayload):
    val = payload.cookie.strip()
    _cookie_store["value"] = val
    _save_cookie(val)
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


def _sample_keyword_stats(session, keyword: str, pages: int = 2) -> Optional[dict]:
    """Campiona i risultati di ricerca per una keyword e calcola statistiche
    aggregate (numero annunci attivi, prezzo medio/mediano) — usate come proxy
    di quanto una categoria sia 'calda' (offerta e posizionamento prezzi) in un dato momento.

    Nota: Vinted restituisce sempre view_count/favourite_count = 0 per gli annunci
    altrui nei risultati di ricerca, quindi non possiamo usarli come proxy di domanda."""
    all_prices = []
    total_entries = None
    for page in range(1, pages + 1):
        try:
            data = search_items(session, keyword, per_page=96, page=page, order="newest_first")
        except Exception:
            break
        if total_entries is None:
            total_entries = data.get("pagination", {}).get("total_entries")
        items = data.get("items", [])
        if not items:
            break
        for i in items:
            p = _parse_price(i.get("price"))
            if p and p > 0:
                all_prices.append(p)

    if not all_prices:
        return None

    all_prices.sort()
    n = len(all_prices)
    return {
        "result_count": int(total_entries) if total_entries is not None else n,
        "sampled": n,
        "avg_price": round(sum(all_prices) / n, 2),
        "median_price": round(all_prices[n // 2], 2),
    }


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


# ── Scheduler API ─────────────────────────────────────────────────────────────
@app.get("/api/scheduler/status")
def scheduler_status():
    job = _scheduler.get_job("auto_snapshot")
    cfg = get_scheduler_config()
    return {
        "enabled": job is not None,
        "interval_hours": cfg["interval_hours"],
        "next_run": str(job.next_run_time) if job else None,
        "sellers_count": len(get_monitored_sellers()),
    }


class SchedulerConfig(BaseModel):
    interval_hours: int


@app.post("/api/scheduler/config")
def update_scheduler(cfg: SchedulerConfig):
    if cfg.interval_hours < 1:
        raise HTTPException(400, "Intervallo minimo: 1 ora")
    set_scheduler_config(cfg.interval_hours)
    _reschedule(cfg.interval_hours)
    return {"ok": True, "interval_hours": cfg.interval_hours}


@app.post("/api/scheduler/run-now")
def run_snapshot_now():
    _auto_snapshot()
    return {"ok": True, "message": "Snapshot completato"}


# ── Vendite stimate ───────────────────────────────────────────────────────────
@app.get("/api/sold/{username}")
def sold_items(username: str):
    s = _session()
    try:
        user = get_user_by_login(s, username)
    except Exception as e:
        raise HTTPException(404, str(e))
    items = get_sold_items_history(user["id"])
    total = round(sum(i.get("price", 0) or 0 for i in items), 2)
    return {"user_id": user["id"], "sold_items": items, "estimated_total": total}


# ── Watchlist ──────────────────────────────────────────────────────────────────
class WatchlistPayload(BaseModel):
    query: str
    max_price: Optional[float] = None
    min_price: Optional[float] = None
    sizes: Optional[str] = None
    brand: Optional[str] = None
    interval_minutes: int = 15


@app.get("/api/watchlist")
def list_watchlist():
    return get_watchlist()


@app.post("/api/watchlist")
def create_watchlist(payload: WatchlistPayload):
    wid = add_watchlist(payload.query, payload.max_price, payload.min_price,
                        payload.interval_minutes, payload.sizes, payload.brand)
    # Nessuna scansione iniziale: l'alert parte da zero e raccoglie solo i nuovi
    # annunci pubblicati DOPO la sua creazione, tramite il job periodico.
    # Fare una scansione immediata salverebbe tutti gli annunci già presenti
    # (anche quelli di 10-15 mesi fa che i venditori hanno risfrescato),
    # inquinando i risultati con vecchi listing.
    return {"ok": True, "id": wid}


@app.delete("/api/watchlist/{wid}")
def remove_watchlist(wid: int):
    delete_watchlist(wid)
    return {"ok": True}


@app.get("/api/watchlist/hits")
def watchlist_hits(wid: Optional[int] = None, unread_only: bool = False,
                   days_back: Optional[int] = None):
    hits = get_watchlist_hits(wid, unread_only, days_back)
    return hits


@app.post("/api/watchlist/hits/read")
def mark_all_read(wid: Optional[int] = None):
    mark_hits_read(wid)
    return {"ok": True}


@app.get("/api/watchlist/unread-count")
def unread_count():
    return {"count": count_unread_hits()}


@app.get("/api/watchlist/stream")
async def watchlist_stream(request: Request):
    """SSE endpoint — manda nuovi articoli al browser in tempo reale."""
    from fastapi.responses import StreamingResponse as SR

    client_queue: asyncio.Queue = asyncio.Queue()
    _sse_clients.append(client_queue)

    async def generator():
        try:
            yield f"data: {json.dumps({'type': 'connected'})}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    items = await asyncio.wait_for(client_queue.get(), timeout=30)
                    yield f"data: {json.dumps({'type': 'new_items', 'items': items})}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"  # mantieni connessione aperta
        finally:
            _sse_clients.remove(client_queue)

    return SR(generator(), media_type="text/event-stream",
              headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/watchlist/{wid}/check-now")
def watchlist_check_now(wid: int):
    items_list = get_watchlist()
    w = next((x for x in items_list if x["id"] == wid), None)
    if not w:
        raise HTTPException(404, "Alert non trovato")
    s = make_session(_cookie_store.get("value"))
    new_count = 0
    try:
        data = search_items(s, w["query"], min_price=w.get("min_price"),
                            max_price=w.get("max_price"), per_page=96, order="newest_first")
        for item in data.get("items", []):
            if not _item_matches_query(item, w["query"]):
                continue
            if not item_matches_sizes(item, w.get("sizes")):
                continue
            if w.get("brand"):
                item_brand = (item.get("brand_title") or item.get("brand") or "").lower()
                if w["brand"].lower() not in item_brand:
                    continue
            if save_watchlist_hit(wid, item):
                new_count += 1
        update_watchlist_check(wid)
    except Exception as e:
        raise HTTPException(502, str(e))
    return {"ok": True, "new_items": new_count}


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


# ── Analisi immagine AI ────────────────────────────────────────────────────────
def _build_analysis_prompt(context_lines: Optional[list] = None) -> str:
    """Costruisce il prompt di analisi, includendo (se disponibili) i dati certi
    dell'annuncio Vinted (titolo, marca dichiarata, descrizione, taglia).
    Questi dati vengono trattati come ground-truth per evitare che l'AI
    "indovini" una marca diversa basandosi solo sull'aspetto visivo —
    errore osservato in pratica (es. una giacca Lafuma scambiata per una Mammut)."""
    context_block = ""
    if context_lines:
        context_block = (
            "\n\nDATI CERTI DELL'ANNUNCIO (forniti dalla piattaforma Vinted, non dedotti dall'immagine — trattali come fatti accertati):\n"
            + "\n".join(f"- {line}" for line in context_lines)
            + "\n\nREGOLA FONDAMENTALE: se questi dati indicano una marca, il campo \"marca\" della tua risposta DEVE corrispondere "
              "esattamente a quella marca — non proporre una marca diversa basandoti solo sull'aspetto visivo, anche se ti sembra "
              "di riconoscere uno stile diverso (loghi e tag possono essere coperti, sfocati o non visibili nelle foto). Usa "
              "l'analisi visiva per affinare il MODELLO/LINEA SPECIFICO all'interno di quella marca, la colorway, le condizioni, "
              "l'autenticità e il valore. Se il titolo o la descrizione menzionano già un nome di modello/linea, riprendilo nel "
              "campo \"modello\" invece di inventarne uno differente."
        )

    return f"""Sei un esperto di moda, abbigliamento, calzature e accessori — sia sneakers/streetwear sia capi tecnici, outdoor e vintage — con conoscenza enciclopedica dei cataloghi storici e attuali di marchi come Nike, Adidas, Asics, New Balance, Puma, Reebok, Converse, Vans, Salomon, Saucony, The North Face, Patagonia, Mammut, Lafuma, Arc'teryx, Carhartt, Levi's e simili.
{context_block}

Il compito più importante è identificare il MODELLO ESATTO (o la linea/collezione, se per quel tipo di capo non esistono nomi modello formali), non solo il brand o la categoria generica. Per farlo osserva con attenzione gli indizi visivi pertinenti al TIPO di articolo che hai davanti:
- Calzature: forma e disegno del battistrada/suola, sagoma e materiale della mediasuola (es. finestra GEL visibile, schiuma Boost, unità Air, midsole a strati), forma/posizione/stile di loghi e finestrelle laterali, pannelli della tomaia, forma di linguetta/collo/tallone.
- Abbigliamento e capi outdoor/tecnici: taglio e vestibilità, tipo di tessuto (es. Gore-Tex, softshell, piumino, pile, denim), chiusure (zip, bottoni, automatici, coulisse), stile di colletto/cappuccio/cuffie, posizione e stile di loghi/etichette/ricami/tag interni, design delle tasche e delle cuciture.
- Borse e accessori: forma, tipo di chiusura, hardware (fibbie, zip, anelli), pattern del materiale, posizione del logo.

Dai sempre la tua MIGLIOR IPOTESI specifica sul nome del modello/linea (es. "Gel-Kayano 14", "Air Max 97", "Convey Tour HS", "Retro-X") invece di fermarti al solo brand — usa "null" per il modello solo se l'immagine è davvero troppo generica per qualunque ipotesi E non ci sono dati testuali utili. Se esiti tra 2-3 modelli molto simili DELLA STESSA MARCA, scegli il più probabile come "modello" e segnala le alternative in "modelli_alternativi" (sempre della stessa marca). Una "confidenza" più bassa è normale e accettabile quando fai un'ipotesi specifica ma non sei certissimo — è comunque più utile di una risposta generica.

Analizza questa/e immagine/i e rispondi SOLO con un oggetto JSON valido esattamente in questo formato:

{{
  "marca": "nome brand oppure null",
  "modello": "nome modello/linea più specifico possibile — evita risposte generiche tipo solo 'Asics' o 'Giacca', usa null solo se davvero impossibile",
  "modelli_alternativi": "1-2 altri modelli simili plausibili DELLA STESSA MARCA separati da virgola, oppure null se sei sicuro del modello indicato",
  "anno_era": "es. 1993 oppure Y2K 2000-2005 oppure null",
  "categoria": "es. Sneaker Running oppure Basketball oppure Giacca Outdoor oppure Lifestyle oppure null",
  "colorway": "descrizione colori principali oppure null",
  "condizione": "Ottime oppure Buone oppure Discrete oppure Usurate",
  "difetti_visibili": "descrizione difetti oppure Nessun difetto visibile",
  "usura": "descrizione usura oppure null",
  "autenticita": "Probabile originale con motivazione oppure Sospetta replica con motivazione oppure null",
  "valore_min": numero intero in euro oppure null,
  "valore_max": numero intero in euro oppure null,
  "rivendibilita": "Alta oppure Media oppure Bassa",
  "motivo_rivendita": "breve motivazione oppure null",
  "valore_vintage": "descrizione valore collezionistico oppure Nessun valore vintage particolare",
  "sommario": "una sola frase con MARCA + MODELLO/LINEA SPECIFICI, coerenti con i dati certi forniti se presenti, tipo: Probabile [Marca] [Modello specifico], colorway [...], valore usato XX-YY euro, [breve nota su rivendibilita] — la marca non deve mai contraddire i dati certi dell'annuncio.",
  "confidenza": "Alta oppure Media oppure Bassa"
}}

Regole: valore_min e valore_max sono numeri interi (non stringhe). Rispondi SOLO con il JSON, nessun testo prima o dopo. Tutto in italiano."""


@app.post("/api/analyze-image")
async def analyze_image_endpoint(
    images: List[UploadFile] = File(default=[]),
    item_id: Optional[str] = Form(None),
    photo_url: Optional[str] = Form(None),
    known_title: Optional[str] = Form(None),
):
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(400, "OPENAI_API_KEY non configurata. Aggiungila nel file .env come: OPENAI_API_KEY=sk-...")

    image_blocks = []
    fetched_item = None

    for image in (images or []):
        if not image.filename:
            continue
        content = await image.read()
        if len(content) > 5 * 1024 * 1024:
            continue  # salta immagini troppo grandi
        b64 = _b64.standard_b64encode(content).decode("utf-8")
        media_type = (image.content_type or "image/jpeg").split(";")[0]
        image_blocks.append({
            "type": "image",
            "source": {"type": "base64", "media_type": media_type, "data": b64}
        })
        if len(image_blocks) >= 5:
            break

    if not image_blocks and item_id:
        s = _session()
        fetch_error = None
        try:
            m = re.search(r'(\d{5,})', item_id.strip())
            iid = int(m.group(1)) if m else int(item_id.strip())
            item = get_item_detail(s, iid)
            fetched_item = item
            photos = item.get("photos", [])[:3]
            if not photos:
                raise ValueError("Nessuna foto trovata nell'annuncio")
            import requests as _req
            for ph in photos:
                url = ph.get("url") or ph.get("full_size_url", "")
                if not url:
                    continue
                r = _req.get(url, timeout=15)
                ct = r.headers.get("Content-Type", "image/jpeg").split(";")[0]
                b64 = _b64.standard_b64encode(r.content).decode("utf-8")
                image_blocks.append({
                    "type": "image",
                    "source": {"type": "base64", "media_type": ct, "data": b64}
                })
        except Exception as e:
            fetch_error = e

        # L'annuncio potrebbe essere stato rimosso o venduto nel frattempo (404):
        # ripiega sulla foto già salvata al momento del rilevamento dell'alert
        if not image_blocks and photo_url:
            try:
                import requests as _req
                r = _req.get(photo_url, timeout=15)
                r.raise_for_status()
                ct = r.headers.get("Content-Type", "image/jpeg").split(";")[0]
                b64 = _b64.standard_b64encode(r.content).decode("utf-8")
                image_blocks.append({
                    "type": "image",
                    "source": {"type": "base64", "media_type": ct, "data": b64}
                })
            except Exception:
                pass

        if not image_blocks and fetch_error:
            raise HTTPException(400, f"Impossibile ottenere le foto: {fetch_error}")

    if not image_blocks:
        raise HTTPException(400, "Nessuna immagine fornita")

    # Dati certi dell'annuncio: passati all'AI come ground-truth per evitare che
    # "indovini" una marca/modello sbagliati basandosi solo sulle immagini
    context_lines = []
    if fetched_item:
        if fetched_item.get("title"):
            context_lines.append(f'Titolo annuncio: "{fetched_item["title"]}"')
        if fetched_item.get("brand_title"):
            context_lines.append(f'Marca dichiarata dal venditore: "{fetched_item["brand_title"]}"')
        if fetched_item.get("description"):
            context_lines.append(f'Descrizione venditore: "{fetched_item["description"][:400]}"')
        if fetched_item.get("size_title"):
            context_lines.append(f'Taglia/misura indicata: "{fetched_item["size_title"]}"')
    elif known_title:
        context_lines.append(f'Titolo annuncio (salvato al momento del rilevamento): "{known_title}"')

    try:
        import openai as _openai
        client = _openai.OpenAI(api_key=api_key)

        # Converti i blocchi immagine nel formato OpenAI
        oai_content = []
        for blk in image_blocks:
            src = blk["source"]
            oai_content.append({
                "type": "image_url",
                "image_url": {"url": f"data:{src['media_type']};base64,{src['data']}", "detail": "high"}
            })
        oai_content.append({"type": "text", "text": _build_analysis_prompt(context_lines)})

        resp = client.chat.completions.create(
            model="gpt-4o",
            max_tokens=1024,
            messages=[{"role": "user", "content": oai_content}]
        )
        raw = resp.choices[0].message.content.strip()
        # Strip markdown code fences if present
        raw = re.sub(r'^```[a-z]*\n?', '', raw)
        raw = re.sub(r'\n?```$', '', raw).strip()
        result = json.loads(raw)
        # Il modello a volte restituisce la stringa "null" invece del valore JSON
        # null per i campi opzionali — la normalizziamo per evitare che finisca
        # nei badge mostrati ("· null") o nelle query di confronto generate.
        for _k, _v in list(result.items()):
            if isinstance(_v, str) and _v.strip().lower() in ("null", "none", "n/a"):
                result[_k] = None
        result["_images_analyzed"] = len(image_blocks)

        # Affianca alla stima dell'AI un prezzo di mercato reale, cercando su
        # Vinted gli annunci attivi per marca+modello individuati. Se la query
        # marca+modello non produce risultati (es. modello indovinato male),
        # ripiega sulla sola marca — più affidabile per una stima di massima.
        brand = (result.get("marca") or "").strip()
        model = (result.get("modello") or "").strip()
        if brand or model:
            try:
                mkt = None
                if brand and model:
                    mkt = _market_price_stats(f"{brand} {model}", pages=2)
                if not mkt and brand:
                    mkt = _market_price_stats(brand, pages=2)
                if mkt:
                    result["mercato_reale"] = mkt
            except Exception:
                pass

            # Link di riferimento "in stile Google Lens": ricerche precompilate
            # su altri marketplace/motori per confrontare il valore altrove —
            # non prezzi scaricati automaticamente (richiederebbe API a pagamento
            # e scraping fragile), ma un click che apre la ricerca già pronta.
            ref_query = f"{brand} {model}".strip() or brand or model
            if ref_query:
                qe = quote_plus(ref_query)
                result["link_riferimento"] = {
                    "ebay":            {"label": "eBay",                 "url": f"https://www.ebay.it/sch/i.html?_nkw={qe}"},
                    "google_shopping": {"label": "Google Shopping",      "url": f"https://www.google.com/search?tbm=shop&q={qe}"},
                    "google_immagini": {"label": "Google Immagini",      "url": f"https://www.google.com/search?tbm=isch&q={qe}"},
                    "vestiaire":       {"label": "Vestiaire Collective", "url": f"https://www.vestiairecollective.com/search/?q={qe}"},
                    "depop":           {"label": "Depop",                "url": f"https://www.depop.com/search/?q={qe}"},
                }

        return result
    except json.JSONDecodeError:
        return {"_raw": raw, "_error": "Formato risposta non valido — risposta grezza inclusa"}
    except Exception as e:
        raise HTTPException(502, f"Errore analisi AI: {e}")


# ── Assistente trattative ─────────────────────────────────────────────────────
_SCENARIO_LABELS = {
    "offerta_bassa":      "Il buyer ha fatto un'offerta troppo bassa rispetto al prezzo richiesto",
    "richiesta_sconto":   "Il buyer chiede uno sconto sul prezzo",
    "domande_condizioni": "Il buyer chiede informazioni dettagliate sulle condizioni dell'articolo",
    "richiesta_misure":   "Il buyer chiede le misure specifiche dell'articolo",
    "spedizione_veloce":  "Il buyer chiede se è possibile spedire rapidamente",
    "cliente_indeciso":   "Il buyer sembra indeciso e ha bisogno di una spinta per acquistare",
}

class NegotiationPayload(BaseModel):
    scenario: str
    titolo: Optional[str] = None
    prezzo: Optional[float] = None
    brand: Optional[str] = None
    condizione: Optional[str] = None
    taglia: Optional[str] = None
    note: Optional[str] = None


@app.post("/api/negotiation")
def negotiation_endpoint(payload: NegotiationPayload):
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(400, "OPENAI_API_KEY non configurata nel file .env")

    scenario_desc = _SCENARIO_LABELS.get(payload.scenario, payload.scenario)
    parts = []
    if payload.titolo:     parts.append(f"Titolo: {payload.titolo}")
    if payload.prezzo:     parts.append(f"Prezzo richiesto: €{payload.prezzo}")
    if payload.brand:      parts.append(f"Brand: {payload.brand}")
    if payload.condizione: parts.append(f"Condizione: {payload.condizione}")
    if payload.taglia:     parts.append(f"Taglia/Misura: {payload.taglia}")
    if payload.note:       parts.append(f"Note venditore: {payload.note}")
    item_str = "\n".join(parts) if parts else "Articolo generico su Vinted"

    prompt = f"""Sei un assistente per venditori su Vinted Italia. Genera risposte pronte, cordiali ma convincenti.

Articolo in vendita:
{item_str}

Scenario: {scenario_desc}

Genera esattamente 3 varianti di risposta da inviare al buyer:
1. Breve e diretta (max 1 frase)
2. Media con una motivazione (2-3 frasi)
3. Elaborata e persuasiva (3-4 frasi, usa un argomento di vendita)

Rispondi SOLO con questo JSON senza testo aggiuntivo:
{{"risposte": ["risposta breve", "risposta media", "risposta elaborata"]}}"""

    try:
        import openai as _openai
        client = _openai.OpenAI(api_key=api_key)
        resp = client.chat.completions.create(
            model="gpt-4o-mini",
            max_tokens=600,
            messages=[{"role": "user", "content": prompt}]
        )
        raw = resp.choices[0].message.content.strip()
        raw = re.sub(r'^```[a-z]*\n?', '', raw)
        raw = re.sub(r'\n?```$', '', raw).strip()
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"risposte": [raw], "_error": "parsing_failed"}
    except Exception as e:
        raise HTTPException(502, f"Errore AI: {e}")


# ── Dettaglio singolo articolo ────────────────────────────────────────────────
@app.get("/api/item/{item_id}")
def item_detail_endpoint(item_id: int):
    s = _session()
    try:
        return get_item_detail(s, item_id)
    except Exception as e:
        raise HTTPException(502, f"Errore Vinted: {e}")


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


def _market_price_stats(q: str, pages: int = 3, min_price: Optional[float] = None,
                        max_price: Optional[float] = None) -> Optional[dict]:
    """Cerca annunci reali su Vinted per la query data e calcola statistiche di
    prezzo (rimuovendo outlier). Ritorna None se non trova risultati utilizzabili.
    Usata sia dall'endpoint pubblico /api/market-price sia per affiancare una
    stima di mercato reale al riconoscimento AI delle immagini."""
    s = _session()
    all_prices = []
    for page in range(1, pages + 1):
        try:
            data = search_items(s, q, per_page=96, page=page, order="newest_first",
                                min_price=min_price, max_price=max_price)
            items = data.get("items", [])
            if not items:
                break
            for i in items:
                p = _parse_price(i.get("price"))
                if p and p > 0:
                    all_prices.append(p)
        except Exception:
            break

    if not all_prices:
        return None

    all_prices.sort()
    n = len(all_prices)

    # Rimuovi il 10% inferiore e superiore (outlier)
    trim = max(1, n // 10)
    trimmed = all_prices[trim:-trim] if n > 20 else all_prices

    return {
        "query": q,
        "sampled": n,
        "mean": round(sum(trimmed) / len(trimmed), 2),
        "median": round(trimmed[len(trimmed) // 2], 2),
        "q1": round(trimmed[len(trimmed) // 4], 2),
        "q3": round(trimmed[3 * len(trimmed) // 4], 2),
        "min": round(all_prices[0], 2),
        "max": round(all_prices[-1], 2),
        "trimmed_min": round(trimmed[0], 2),
        "trimmed_max": round(trimmed[-1], 2),
    }


@app.get("/api/market-price")
def market_price(q: str = Query(..., min_length=1), pages: int = 3,
                 min_price: Optional[float] = None, max_price: Optional[float] = None):
    """Calcola il prezzo di mercato reale campionando più pagine e rimuovendo outlier."""
    stats = _market_price_stats(q, pages=pages, min_price=min_price, max_price=max_price)
    if not stats:
        raise HTTPException(404, "Nessun risultato trovato")
    stats["pages"] = pages
    return stats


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


# ── Trend & stagionalità ───────────────────────────────────────────────────────
class TrackedKeywordPayload(BaseModel):
    keyword: str
    label: Optional[str] = None


@app.get("/api/trends/seasonal")
def trends_seasonal(month: Optional[int] = Query(None, ge=1, le=12)):
    """Suggerimenti stagionali per il mese corrente (o scelto), con statistiche live da Vinted."""
    from datetime import datetime as _dt
    m = month or _dt.utcnow().month
    info = get_seasonal_keywords(m)
    s = _session()
    results = []
    for kw in info["keywords"]:
        try:
            stats = _sample_keyword_stats(s, kw["keyword"], pages=2)
        except Exception:
            stats = None
        results.append({**kw, "stats": stats})
    return {"month": m, "month_name": info["name"], "keywords": results}


@app.get("/api/trends/keywords")
def trends_keywords():
    """Elenco delle keyword tracciate con ultimo snapshot e direzione del trend."""
    result = []
    for kw in get_tracked_keywords():
        result.append({
            **kw,
            "latest": get_keyword_latest(kw["keyword"]),
            "trend": get_keyword_trend(kw["keyword"]),
        })
    return result


@app.post("/api/trends/keywords")
def add_trend_keyword(payload: TrackedKeywordPayload):
    """Aggiunge una keyword da monitorare nel tempo e ne cattura subito un primo snapshot."""
    keyword = payload.keyword.strip()
    if not keyword:
        raise HTTPException(400, "La keyword non può essere vuota")
    kw_id = add_tracked_keyword(keyword, payload.label)
    try:
        s = _session()
        stats = _sample_keyword_stats(s, keyword, pages=2)
        if stats:
            save_keyword_snapshot(keyword, **stats)
    except Exception:
        pass
    return {"ok": True, "id": kw_id, "keyword": keyword}


@app.delete("/api/trends/keywords/{kw_id}")
def remove_trend_keyword(kw_id: int):
    remove_tracked_keyword(kw_id)
    return {"ok": True}


@app.get("/api/trends/keywords/{kw_id}/history")
def trend_keyword_history(kw_id: int, period: str = "30d"):
    """Storico nel tempo per una keyword tracciata, filtrabile per periodo (7d/30d/90d/all)."""
    kw = get_tracked_keyword(kw_id)
    if not kw:
        raise HTTPException(404, "Keyword non trovata")
    history = get_keyword_history(kw["keyword"], period=period)
    return {"id": kw_id, "keyword": kw["keyword"], "label": kw["label"], "period": period, "history": history}


# ── Dashboard ──────────────────────────────────────────────────────────────────
@app.get("/api/dashboard/{username}")
def dashboard(username: str):
    s = _session()
    try:
        user = get_user_by_login(s, username)
    except Exception as e:
        raise HTTPException(404, str(e))
    uid = user["id"]

    profile_hist = get_profile_history(uid)
    sold_hist = get_sold_items_history(uid)
    trends = get_item_trends(uid)
    sell_time = get_avg_sell_time(uid)
    weekly = get_weekly_summary(uid)
    latest_items = get_latest_items_for_user(uid)

    # Market position: compare user item prices vs search for their top items
    above_avg = 0
    below_avg = 0
    try:
        if latest_items:
            sample = latest_items[:5]
            for item in sample:
                title = item.get("title", "")
                if title:
                    mkt = search_items(s, title, per_page=10)
                    mkt_prices = [p for i in mkt.get("items", []) for p in [_parse_price(i.get("price"))] if p is not None]
                    if mkt_prices:
                        mkt_avg = statistics.mean(mkt_prices)
                        item_price = item.get("price", 0) or 0
                        if item_price > mkt_avg * 1.1:
                            above_avg += 1
                        elif item_price < mkt_avg * 0.9:
                            below_avg += 1
    except Exception:
        pass

    return {
        "user": user,
        "active_items": user.get("item_count", 0),
        "total_items_sold": len(sold_hist),
        "total_revenue_est": round(sum(i.get("price", 0) or 0 for i in sold_hist), 2),
        "weekly": weekly,
        "avg_sell_time": sell_time,
        "market_position": {"above_avg": above_avg, "below_avg": below_avg, "checked": min(5, len(latest_items))},
        "profile_history": profile_hist[-10:],
        "trends": trends[-8:],
    }


_REPORT_PERIOD_DAYS = {"week": 7, "month": 30, "quarter": 90}


@app.get("/api/dashboard/{username}/report")
def dashboard_report(username: str, period: str = "week"):
    """Riepilogo vendite per il periodo scelto (settimanale/mensile/trimestrale),
    usato dal filtro del Report nella dashboard."""
    s = _session()
    try:
        user = get_user_by_login(s, username)
    except ValueError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(502, f"Errore Vinted: {e}")

    uid = user["id"]
    days = _REPORT_PERIOD_DAYS.get(period, 7)
    summary = get_period_summary(uid, days)
    return {
        "period": period if period in _REPORT_PERIOD_DAYS else "week",
        "days": days,
        "summary": summary,
        "avg_sell_time": get_avg_sell_time(uid),
        "total_items_sold": len(get_sold_items_history(uid)),
        "total_revenue_est": get_total_estimated_revenue(uid),
        "active_items": user.get("item_count", 0),
    }


# ── Email report ───────────────────────────────────────────────────────────────
def _build_report_html(username: str, data: dict) -> str:
    w = data.get("weekly", {})
    st = data.get("avg_sell_time", {})
    u = data.get("user", {})
    sold_w = w.get("sold_this_week", 0)
    rev_w = w.get("revenue_this_week", 0)
    sold_pw = w.get("sold_prev_week", 0)
    rev_pw = w.get("revenue_prev_week", 0)
    trend_sold = "🔺" if sold_w > sold_pw else ("🔻" if sold_w < sold_pw else "➡")
    trend_rev = "🔺" if rev_w > rev_pw else ("🔻" if rev_w < rev_pw else "➡")
    avg_days = st.get("avg_days")
    avg_str = f"{avg_days} giorni" if avg_days is not None else "dati insufficienti"
    items_html = "".join(
        f"<tr><td style='padding:6px 10px;border-bottom:1px solid #eee'>{i.get('title','—')}</td>"
        f"<td style='padding:6px 10px;border-bottom:1px solid #eee;text-align:right'>€{i.get('price',0):.2f}</td></tr>"
        for i in w.get("items", [])[:10]
    )
    return f"""
    <div style="font-family:system-ui,sans-serif;max-width:600px;margin:0 auto;background:#f5f5f5;padding:20px">
      <div style="background:#09b1ba;color:white;padding:20px 24px;border-radius:10px 10px 0 0">
        <h1 style="margin:0;font-size:1.3rem">👗 Vinted Analyzer — Report Settimanale</h1>
        <p style="margin:4px 0 0;opacity:.85">Profilo: @{username}</p>
      </div>
      <div style="background:white;padding:24px;border-radius:0 0 10px 10px;box-shadow:0 2px 8px rgba(0,0,0,.08)">
        <h2 style="font-size:1rem;color:#666;margin-top:0">Questa settimana</h2>
        <table style="width:100%;border-collapse:collapse;margin-bottom:20px">
          <tr>
            <td style="padding:12px;background:#e0f7fa;border-radius:8px;text-align:center;width:48%">
              <div style="font-size:2rem;font-weight:700;color:#078a92">{sold_w}</div>
              <div style="font-size:.8rem;color:#555">Articoli venduti {trend_sold}</div>
            </td>
            <td style="width:4%"></td>
            <td style="padding:12px;background:#e8f5e9;border-radius:8px;text-align:center;width:48%">
              <div style="font-size:2rem;font-weight:700;color:#2e7d32">€{rev_w:.2f}</div>
              <div style="font-size:.8rem;color:#555">Guadagno stimato {trend_rev}</div>
            </td>
          </tr>
        </table>
        <p style="font-size:.85rem;color:#888">Settimana scorsa: {sold_pw} venduti · €{rev_pw:.2f}</p>
        <hr style="border:none;border-top:1px solid #eee;margin:16px 0">
        <h2 style="font-size:1rem;color:#666">Statistiche generali</h2>
        <table style="width:100%;border-collapse:collapse;margin-bottom:16px">
          <tr>
            <td style="padding:8px 0;color:#555">Articoli attivi:</td>
            <td style="padding:8px 0;font-weight:600;text-align:right">{u.get('item_count',0)}</td>
          </tr>
          <tr>
            <td style="padding:8px 0;color:#555">Totale venduti (stima):</td>
            <td style="padding:8px 0;font-weight:600;text-align:right">{data.get('total_items_sold',0)}</td>
          </tr>
          <tr>
            <td style="padding:8px 0;color:#555">Guadagno totale stimato:</td>
            <td style="padding:8px 0;font-weight:600;text-align:right">€{data.get('total_revenue_est',0):.2f}</td>
          </tr>
          <tr>
            <td style="padding:8px 0;color:#555">Tempo medio per vendere:</td>
            <td style="padding:8px 0;font-weight:600;text-align:right">{avg_str}</td>
          </tr>
        </table>
        {"<hr style='border:none;border-top:1px solid #eee;margin:16px 0'><h2 style='font-size:1rem;color:#666'>Articoli venduti questa settimana</h2><table style='width:100%;border-collapse:collapse'>" + items_html + "</table>" if items_html else ""}
        <p style="font-size:.75rem;color:#aaa;margin-top:20px;text-align:center">Generato da Vinted Analyzer · I dati sulle vendite sono stime basate sugli snapshot</p>
      </div>
    </div>"""


def _send_report_email(username: str):
    cfg = get_email_config()
    if not cfg["enabled"] or not cfg["smtp_user"] or not cfg["recipient"]:
        return False, "Email non configurata"
    try:
        # Build report data
        s = make_session(_cookie_store.get("value"))
        user = get_user_by_login(s, username)
        uid = user["id"]
        data = {
            "user": user,
            "weekly": get_weekly_summary(uid),
            "avg_sell_time": get_avg_sell_time(uid),
            "total_items_sold": len(get_sold_items_history(uid)),
            "total_revenue_est": get_total_estimated_revenue(uid),
        }
        html = _build_report_html(username, data)
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"📊 Report Settimanale Vinted — @{username}"
        msg["From"] = cfg["smtp_user"]
        msg["To"] = cfg["recipient"]
        msg.attach(MIMEText(html, "html"))
        with smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"]) as server:
            server.starttls()
            server.login(cfg["smtp_user"], cfg["smtp_pass"])
            server.sendmail(cfg["smtp_user"], cfg["recipient"], msg.as_string())
        return True, "Email inviata"
    except Exception as e:
        return False, str(e)


class EmailConfig(BaseModel):
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str
    smtp_pass: str
    recipient: str
    report_username: str
    enabled: bool = True


@app.get("/api/email/config")
def get_email_cfg():
    cfg = get_email_config()
    cfg["smtp_pass"] = "●●●●●●" if cfg["smtp_pass"] else ""
    return cfg


@app.post("/api/email/config")
def save_email_cfg(cfg: EmailConfig):
    existing = get_email_config()
    data = cfg.dict()
    if data["smtp_pass"] == "●●●●●●":
        data["smtp_pass"] = existing["smtp_pass"]
    set_email_config(data)
    return {"ok": True}


@app.post("/api/email/test")
def test_email():
    cfg = get_email_config()
    ok, msg = _send_report_email(cfg.get("report_username", ""))
    return {"ok": ok, "message": msg}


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
