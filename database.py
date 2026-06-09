import sqlite3
import os
from datetime import datetime
from contextlib import contextmanager
from typing import Optional

# Su cloud (Railway) il volume persistente è montato su /data.
# DB_PATH può essere sovrascritto via variabile d'ambiente per usarlo.
DB_PATH = os.environ.get("DB_PATH", "vinted_data.db")

# Assicura che la directory del DB esista (es. /data su Railway)
_db_dir = os.path.dirname(DB_PATH)
if _db_dir:
    os.makedirs(_db_dir, exist_ok=True)


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS monitored_sellers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER UNIQUE NOT NULL,
                login TEXT NOT NULL,
                added_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS price_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                title TEXT,
                price REAL,
                currency TEXT,
                status TEXT,
                photo_url TEXT,
                item_url TEXT,
                view_count INTEGER DEFAULT 0,
                captured_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS profile_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                login TEXT,
                item_count INTEGER,
                followers_count INTEGER,
                following_count INTEGER,
                positive_feedback_count INTEGER,
                neutral_feedback_count INTEGER,
                negative_feedback_count INTEGER,
                feedback_reputation REAL,
                captured_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS watchlist (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                query TEXT NOT NULL,
                max_price REAL,
                min_price REAL,
                sizes TEXT,
                brand TEXT,
                interval_minutes INTEGER DEFAULT 15,
                last_check TEXT,
                created_at TEXT NOT NULL,
                active INTEGER DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS watchlist_hits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                watchlist_id INTEGER NOT NULL,
                item_id INTEGER NOT NULL,
                title TEXT,
                price REAL,
                photo_url TEXT,
                item_url TEXT,
                seller TEXT,
                found_at TEXT NOT NULL,
                is_read INTEGER DEFAULT 0,
                condition TEXT,
                UNIQUE(watchlist_id, item_id)
            );

            CREATE TABLE IF NOT EXISTS tracked_keywords (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                keyword TEXT NOT NULL UNIQUE,
                label TEXT,
                created_at TEXT NOT NULL,
                active INTEGER DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS keyword_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                keyword TEXT NOT NULL,
                captured_at TEXT NOT NULL,
                result_count INTEGER,
                sampled INTEGER,
                avg_price REAL,
                median_price REAL
            );
        """)
        # Migrations
        for migration in [
            "ALTER TABLE price_snapshots ADD COLUMN view_count INTEGER DEFAULT 0",
            "ALTER TABLE watchlist ADD COLUMN sizes TEXT",
            "ALTER TABLE watchlist ADD COLUMN brand TEXT",
            # NULL (non 0) per le righe storiche: serve a distinguere "non rilevato"
            # da "rilevato a zero" quando calcoliamo le vendite reali per differenza.
            "ALTER TABLE profile_snapshots ADD COLUMN given_item_count INTEGER",
            "ALTER TABLE watchlist_hits ADD COLUMN condition TEXT",
        ]:
            try:
                conn.execute(migration)
            except Exception:
                pass


def add_monitored_seller(user_id: int, login: str):
    with get_conn() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO monitored_sellers (user_id, login, added_at) VALUES (?, ?, ?)",
            (user_id, login, datetime.utcnow().isoformat())
        )


def get_monitored_sellers() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM monitored_sellers ORDER BY added_at DESC").fetchall()
        return [dict(r) for r in rows]


def remove_monitored_seller(user_id: int):
    with get_conn() as conn:
        conn.execute("DELETE FROM monitored_sellers WHERE user_id = ?", (user_id,))


def save_price_snapshot(items: list[dict], user_id: int):
    now = datetime.utcnow().isoformat()
    with get_conn() as conn:
        for item in items:
            photo = ""
            photos = item.get("photos", [])
            if photos:
                photo = photos[0].get("url", "")
            raw_price = item.get("price")
            if isinstance(raw_price, dict):
                raw_price = raw_price.get("amount", raw_price.get("value", 0))
            try:
                price_val = float(raw_price or 0)
            except (TypeError, ValueError):
                price_val = 0.0

            currency = item.get("currency", "EUR")
            if isinstance(currency, dict):
                currency = currency.get("iso_code", "EUR")

            view_count = item.get("view_count", 0) or 0
            conn.execute(
                """INSERT INTO price_snapshots
                   (item_id, user_id, title, price, currency, status, photo_url, item_url, view_count, captured_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    item.get("id"),
                    user_id,
                    item.get("title", ""),
                    price_val,
                    currency,
                    item.get("status", ""),
                    photo,
                    item.get("url", ""),
                    int(view_count),
                    now,
                )
            )


def get_price_history(user_id: int, item_id: int) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT price, currency, captured_at FROM price_snapshots
               WHERE user_id = ? AND item_id = ? ORDER BY captured_at ASC""",
            (user_id, item_id)
        ).fetchall()
        return [dict(r) for r in rows]


def get_latest_items_for_user(user_id: int) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """SELECT * FROM price_snapshots
               WHERE id IN (
                   SELECT MAX(id) FROM price_snapshots
                   WHERE user_id = ?
                   GROUP BY item_id
               )
               ORDER BY captured_at DESC""",
            (user_id,)
        ).fetchall()
        return [dict(r) for r in rows]


def save_profile_snapshot(user_id: int, profile: dict):
    now = datetime.utcnow().isoformat()
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO profile_snapshots
               (user_id, login, item_count, followers_count, following_count,
                positive_feedback_count, neutral_feedback_count, negative_feedback_count,
                feedback_reputation, given_item_count, captured_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                user_id,
                profile.get("login", ""),
                profile.get("item_count", 0),
                profile.get("followers_count", 0),
                profile.get("following_count", 0),
                profile.get("positive_feedback_count", 0),
                profile.get("neutral_feedback_count", 0),
                profile.get("negative_feedback_count", 0),
                profile.get("feedback_reputation", 0.0),
                profile.get("given_item_count"),
                now,
            )
        )


def get_profile_history(user_id: int) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM profile_snapshots WHERE user_id = ? ORDER BY captured_at ASC",
            (user_id,)
        ).fetchall()
        return [dict(r) for r in rows]


def get_price_changes(user_id: int) -> list[dict]:
    """Compare the two most recent snapshots and return items where price changed."""
    with get_conn() as conn:
        timestamps = conn.execute(
            "SELECT DISTINCT captured_at FROM price_snapshots WHERE user_id = ? ORDER BY captured_at DESC LIMIT 2",
            (user_id,)
        ).fetchall()
        if len(timestamps) < 2:
            return []
        latest, previous = timestamps[0]["captured_at"], timestamps[1]["captured_at"]
        rows = conn.execute(
            """SELECT a.item_id, a.title, a.photo_url, a.item_url,
                      b.price AS old_price, a.price AS new_price, a.currency
               FROM price_snapshots a
               JOIN price_snapshots b ON a.item_id = b.item_id AND b.captured_at = ?
               WHERE a.user_id = ? AND a.captured_at = ? AND a.price != b.price""",
            (previous, user_id, latest)
        ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            if d["old_price"] and d["new_price"] and d["old_price"] > 0:
                d["change_pct"] = round((d["new_price"] - d["old_price"]) / d["old_price"] * 100, 1)
                d["direction"] = "down" if d["new_price"] < d["old_price"] else "up"
            else:
                d["change_pct"] = 0
                d["direction"] = "none"
            result.append(d)
        return sorted(result, key=lambda x: x.get("change_pct", 0))


def get_item_trends(user_id: int) -> list[dict]:
    """Return added/removed items between consecutive snapshots (proxy for sales)."""
    with get_conn() as conn:
        timestamps = [
            r["captured_at"] for r in conn.execute(
                "SELECT DISTINCT captured_at FROM price_snapshots WHERE user_id = ? ORDER BY captured_at ASC",
                (user_id,)
            ).fetchall()
        ]
        if len(timestamps) < 2:
            return []
        periods = []
        for i in range(1, len(timestamps)):
            prev_ts, curr_ts = timestamps[i - 1], timestamps[i]
            prev_ids = {r["item_id"] for r in conn.execute(
                "SELECT item_id FROM price_snapshots WHERE user_id = ? AND captured_at = ?", (user_id, prev_ts)
            ).fetchall()}
            curr_ids = {r["item_id"] for r in conn.execute(
                "SELECT item_id FROM price_snapshots WHERE user_id = ? AND captured_at = ?", (user_id, curr_ts)
            ).fetchall()}
            sold_items = prev_ids - curr_ids
            sold_revenue = 0.0
            for iid in sold_items:
                row = conn.execute(
                    "SELECT price FROM price_snapshots WHERE user_id = ? AND item_id = ? AND captured_at = ? LIMIT 1",
                    (user_id, iid, prev_ts)
                ).fetchone()
                if row:
                    sold_revenue += row["price"] or 0
            periods.append({
                "from": prev_ts,
                "to": curr_ts,
                "added": len(curr_ids - prev_ids),
                "sold_est": len(sold_items),
                "revenue_est": round(sold_revenue, 2),
                "total": len(curr_ids),
            })
        return periods


def get_total_estimated_revenue(user_id: int) -> float:
    """Sum the last known price of all items that disappeared across snapshots."""
    trends = get_item_trends(user_id)
    return round(sum(p["revenue_est"] for p in trends), 2)


def _disappeared_items(user_id: int) -> list[dict]:
    """Articoli presenti in uno snapshot e assenti nel successivo.

    Attenzione: include QUALSIASI sparizione dall'elenco annunci — quindi anche
    annunci semplicemente nascosti o cancellati dal venditore, non solo venduti.
    Usata come elenco di "candidati" da [[get_sold_items_history]], che li filtra
    incrociandoli con le vendite realmente confermate da Vinted.
    """
    with get_conn() as conn:
        timestamps = [
            r["captured_at"] for r in conn.execute(
                "SELECT DISTINCT captured_at FROM price_snapshots WHERE user_id = ? ORDER BY captured_at ASC",
                (user_id,)
            ).fetchall()
        ]
        if len(timestamps) < 2:
            return []

        sold = {}  # item_id -> first time it disappeared
        for i in range(1, len(timestamps)):
            prev_ts, curr_ts = timestamps[i - 1], timestamps[i]
            prev = {r["item_id"]: dict(r) for r in conn.execute(
                "SELECT * FROM price_snapshots WHERE user_id = ? AND captured_at = ?",
                (user_id, prev_ts)
            ).fetchall()}
            curr_ids = {r["item_id"] for r in conn.execute(
                "SELECT item_id FROM price_snapshots WHERE user_id = ? AND captured_at = ?",
                (user_id, curr_ts)
            ).fetchall()}
            for item_id, item in prev.items():
                if item_id not in curr_ids and item_id not in sold:
                    sold[item_id] = {**item, "estimated_sold_at": curr_ts}

        return sorted(sold.values(), key=lambda x: x["estimated_sold_at"], reverse=True)


def get_sold_items_history(user_id: int) -> list[dict]:
    """Vendite reali (esclude annunci semplicemente nascosti o cancellati).

    Vinted incrementa il contatore 'given_item_count' del profilo SOLO quando
    una transazione viene effettivamente completata (non quando un annuncio
    viene nascosto o cancellato). Incrociamo quindi gli annunci spariti
    dall'elenco (vedi [[_disappeared_items]]) con l'incremento di questo
    contatore tra due rilevazioni del profilo: per ogni intervallo, contiamo
    come "venduti" solo i N annunci spariti più di recente, dove N è l'aumento
    di given_item_count in quell'intervallo. Gli annunci in eccesso (spariti ma
    senza un corrispondente aumento del contatore) sono nascosti/cancellati e
    vengono scartati.
    """
    candidates = _disappeared_items(user_id)
    if not candidates:
        return []

    with get_conn() as conn:
        profiles = [dict(r) for r in conn.execute(
            "SELECT captured_at, given_item_count FROM profile_snapshots "
            "WHERE user_id = ? AND given_item_count IS NOT NULL ORDER BY captured_at ASC",
            (user_id,)
        ).fetchall()]

    if len(profiles) < 2:
        # Non c'è ancora abbastanza storico di given_item_count per verificare
        # quali sparizioni sono vendite reali: meglio non mostrare nulla
        # piuttosto che spacciare nascosti/cancellati per vendite.
        return []

    seen = set()
    confirmed = []
    for i in range(1, len(profiles)):
        p_prev, p_curr = profiles[i - 1], profiles[i]
        delta = (p_curr["given_item_count"] or 0) - (p_prev["given_item_count"] or 0)
        if delta <= 0:
            continue
        window = [c for c in candidates
                  if p_prev["captured_at"] <= c["estimated_sold_at"] <= p_curr["captured_at"]
                  and c["item_id"] not in seen]
        window.sort(key=lambda x: x["estimated_sold_at"], reverse=True)
        for item in window[:delta]:
            seen.add(item["item_id"])
            confirmed.append(item)

    return sorted(confirmed, key=lambda x: x["estimated_sold_at"], reverse=True)


def get_scheduler_config() -> dict:
    with get_conn() as conn:
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS scheduler_config (key TEXT PRIMARY KEY, value TEXT)"
            )
            row = conn.execute("SELECT value FROM scheduler_config WHERE key='interval_hours'").fetchone()
            return {"interval_hours": int(row["value"]) if row else 24}
        except Exception:
            return {"interval_hours": 24}


def set_scheduler_config(interval_hours: int):
    with get_conn() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS scheduler_config (key TEXT PRIMARY KEY, value TEXT)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO scheduler_config (key, value) VALUES ('interval_hours', ?)",
            (str(interval_hours),)
        )


# ── Watchlist ──────────────────────────────────────────────────────────────────

def get_watchlist() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT w.*, (SELECT COUNT(*) FROM watchlist_hits h WHERE h.watchlist_id=w.id AND h.is_read=0) as unread "
            "FROM watchlist w WHERE w.active=1 ORDER BY w.created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def add_watchlist(query: str, max_price: float = None, min_price: float = None,
                  interval_minutes: int = 15, sizes: str = None, brand: str = None) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO watchlist (query, max_price, min_price, sizes, brand, interval_minutes, created_at) VALUES (?,?,?,?,?,?,?)",
            (query, max_price, min_price, sizes, brand, interval_minutes, datetime.utcnow().isoformat())
        )
        return cur.lastrowid


def _parse_sizes(sizes_str: str) -> list[str]:
    """Converte '36-39' in ['36','37','38','39'], '42,44' in ['42','44']."""
    if not sizes_str:
        return []
    sizes_str = sizes_str.strip()
    result = []
    # Range come "36-39"
    import re
    range_match = re.match(r'^(\d+(?:[.,]\d+)?)\s*[-–]\s*(\d+(?:[.,]\d+)?)$', sizes_str)
    if range_match:
        try:
            start = float(range_match.group(1).replace(',', '.'))
            end = float(range_match.group(2).replace(',', '.'))
            v = start
            while v <= end:
                result.append(str(int(v)) if v == int(v) else str(v))
                v += 1
            return result
        except Exception:
            pass
    # Lista separata da virgole/spazi
    for part in re.split(r'[,;\s]+', sizes_str):
        part = part.strip()
        if part:
            result.append(part)
    return result


def item_matches_sizes(item: dict, sizes_str: str) -> bool:
    """Controlla se l'articolo ha una delle taglie richieste."""
    if not sizes_str:
        return True
    allowed = _parse_sizes(sizes_str)
    if not allowed:
        return True
    size_title = (item.get("size_title") or item.get("size") or "").lower()
    return any(s.lower() in size_title for s in allowed)


def delete_watchlist(wid: int):
    with get_conn() as conn:
        conn.execute("UPDATE watchlist SET active=0 WHERE id=?", (wid,))


def update_watchlist_check(wid: int):
    with get_conn() as conn:
        conn.execute("UPDATE watchlist SET last_check=? WHERE id=?", (datetime.utcnow().isoformat(), wid))


def save_watchlist_hit(wid: int, item: dict) -> bool:
    """Save a new hit. Returns True if it's a NEW item (not seen before)."""
    photos = item.get("photos", [])
    photo = photos[0].get("url", "") if photos else item.get("photo", {}).get("url", "") if isinstance(item.get("photo"), dict) else ""
    raw_price = item.get("price")
    if isinstance(raw_price, dict):
        raw_price = raw_price.get("amount", 0)
    try:
        price = float(raw_price or 0)
    except Exception:
        price = 0.0
    with get_conn() as conn:
        try:
            conn.execute(
                "INSERT INTO watchlist_hits (watchlist_id, item_id, title, price, photo_url, item_url, seller, found_at, condition) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (wid, item.get("id"), item.get("title", ""), price, photo,
                 item.get("url", ""), item.get("user", {}).get("login", ""), datetime.utcnow().isoformat(),
                 item.get("status", ""))
            )
            return True
        except Exception:
            return False  # UNIQUE constraint → already seen


def get_watchlist_hits(wid: int = None, unread_only: bool = False,
                       days_back: int = None) -> list[dict]:
    from datetime import datetime, timedelta
    with get_conn() as conn:
        q = "SELECT h.*, w.query FROM watchlist_hits h JOIN watchlist w ON h.watchlist_id=w.id WHERE w.active=1"
        params = []
        if wid:
            q += " AND h.watchlist_id=?"; params.append(wid)
        if unread_only:
            q += " AND h.is_read=0"
        if days_back and days_back > 0:
            cutoff = (datetime.utcnow() - timedelta(days=days_back)).isoformat()
            q += " AND h.found_at >= ?"; params.append(cutoff)
        q += " ORDER BY h.found_at DESC LIMIT 2000"
        return [dict(r) for r in conn.execute(q, params).fetchall()]


def mark_hits_read(wid: int = None):
    with get_conn() as conn:
        if wid:
            conn.execute("UPDATE watchlist_hits SET is_read=1 WHERE watchlist_id=?", (wid,))
        else:
            conn.execute("UPDATE watchlist_hits SET is_read=1")


def count_unread_hits() -> int:
    with get_conn() as conn:
        row = conn.execute("SELECT COUNT(*) as n FROM watchlist_hits WHERE is_read=0").fetchone()
        return row["n"] if row else 0


def get_avg_sell_time(user_id: int) -> dict:
    from datetime import datetime
    sold = get_sold_items_history(user_id)
    if not sold:
        return {"avg_days": None, "count": 0, "min_days": None, "max_days": None, "distribution": {"less_7": 0, "days_7_30": 0, "more_30": 0}}
    sell_times = []
    with get_conn() as conn:
        for item in sold:
            row = conn.execute(
                "SELECT MIN(captured_at) as first_seen FROM price_snapshots WHERE user_id = ? AND item_id = ?",
                (user_id, item["item_id"])
            ).fetchone()
            if row and row["first_seen"] and item.get("estimated_sold_at"):
                try:
                    d1 = datetime.fromisoformat(row["first_seen"])
                    d2 = datetime.fromisoformat(item["estimated_sold_at"])
                    days = max(0, (d2 - d1).days)
                    sell_times.append(days)
                except Exception:
                    pass
    if not sell_times:
        return {"avg_days": None, "count": 0, "min_days": None, "max_days": None, "distribution": {"less_7": 0, "days_7_30": 0, "more_30": 0}}
    return {
        "avg_days": round(sum(sell_times) / len(sell_times), 1),
        "count": len(sell_times),
        "min_days": min(sell_times),
        "max_days": max(sell_times),
        "distribution": {
            "less_7": len([d for d in sell_times if d < 7]),
            "days_7_30": len([d for d in sell_times if 7 <= d < 30]),
            "more_30": len([d for d in sell_times if d >= 30]),
        }
    }


def get_period_summary(user_id: int, days: int = 7) -> dict:
    """Riepilogo vendite per un periodo configurabile (es. 7/30/90 giorni),
    confrontato con il periodo immediatamente precedente di pari durata —
    usato dal report della dashboard (settimanale/mensile/trimestrale)."""
    from datetime import datetime, timedelta
    now = datetime.utcnow()
    period_start = (now - timedelta(days=days)).isoformat()
    prev_period_start = (now - timedelta(days=days * 2)).isoformat()
    sold = get_sold_items_history(user_id)
    current = [i for i in sold if (i.get("estimated_sold_at") or "") >= period_start]
    previous = [i for i in sold if prev_period_start <= (i.get("estimated_sold_at") or "") < period_start]
    return {
        "days": days,
        "period_start": period_start,
        "sold_current": len(current),
        "revenue_current": round(sum(i.get("price", 0) or 0 for i in current), 2),
        "sold_previous": len(previous),
        "revenue_previous": round(sum(i.get("price", 0) or 0 for i in previous), 2),
        "items": current,
    }


def get_weekly_summary(user_id: int) -> dict:
    p = get_period_summary(user_id, 7)
    return {
        "sold_this_week": p["sold_current"],
        "revenue_this_week": p["revenue_current"],
        "sold_prev_week": p["sold_previous"],
        "revenue_prev_week": p["revenue_previous"],
        "items": p["items"],
    }


# ── Trend per parola chiave ────────────────────────────────────────────────────

def add_tracked_keyword(keyword: str, label: str = None) -> int:
    keyword = keyword.strip().lower()
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO tracked_keywords (keyword, label, created_at, active) VALUES (?, ?, ?, 1)",
            (keyword, label, datetime.utcnow().isoformat())
        )
        if cur.lastrowid:
            return cur.lastrowid
        # Già esisteva (magari disattivata): riattivala e restituisci il suo id
        conn.execute("UPDATE tracked_keywords SET active=1, label=COALESCE(?, label) WHERE keyword=?", (label, keyword))
        row = conn.execute("SELECT id FROM tracked_keywords WHERE keyword=?", (keyword,)).fetchone()
        return row["id"] if row else None


def get_tracked_keywords() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM tracked_keywords WHERE active=1 ORDER BY created_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def get_tracked_keyword(kw_id: int) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM tracked_keywords WHERE id=?", (kw_id,)).fetchone()
        return dict(row) if row else None


def remove_tracked_keyword(kw_id: int):
    with get_conn() as conn:
        conn.execute("UPDATE tracked_keywords SET active=0 WHERE id=?", (kw_id,))


def save_keyword_snapshot(keyword: str, result_count: int = None, sampled: int = None,
                          avg_price: float = None, median_price: float = None):
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO keyword_snapshots
               (keyword, captured_at, result_count, sampled, avg_price, median_price)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (keyword.strip().lower(), datetime.utcnow().isoformat(),
             result_count, sampled, avg_price, median_price)
        )


def get_keyword_history(keyword: str, period: str = "30d") -> list[dict]:
    """Storico snapshot per una keyword, filtrato per periodo (7d/30d/90d/all)."""
    from datetime import timedelta
    days_map = {"7d": 7, "30d": 30, "90d": 90, "all": None}
    days = days_map.get(period, 30)
    keyword = keyword.strip().lower()
    with get_conn() as conn:
        if days:
            since = (datetime.utcnow() - timedelta(days=days)).isoformat()
            rows = conn.execute(
                "SELECT * FROM keyword_snapshots WHERE keyword=? AND captured_at >= ? ORDER BY captured_at ASC",
                (keyword, since)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM keyword_snapshots WHERE keyword=? ORDER BY captured_at ASC",
                (keyword,)
            ).fetchall()
        return [dict(r) for r in rows]


def get_keyword_latest(keyword: str) -> Optional[dict]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM keyword_snapshots WHERE keyword=? ORDER BY captured_at DESC LIMIT 1",
            (keyword.strip().lower(),)
        ).fetchone()
        return dict(row) if row else None


def get_keyword_trend(keyword: str) -> Optional[dict]:
    """Confronta l'ultimo snapshot con il primo disponibile, per stimare la direzione del trend."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM keyword_snapshots WHERE keyword=? ORDER BY captured_at ASC",
            (keyword.strip().lower(),)
        ).fetchall()
    rows = [dict(r) for r in rows]
    if len(rows) < 2:
        return None
    first, latest = rows[0], rows[-1]

    def pct(new, old):
        if old in (None, 0) or new is None:
            return None
        return round((new - old) / old * 100, 1)

    return {
        "from": first["captured_at"],
        "to": latest["captured_at"],
        "snapshots": len(rows),
        "result_count_change_pct": pct(latest["result_count"], first["result_count"]),
        "avg_price_change_pct": pct(latest["avg_price"], first["avg_price"]),
    }


def get_email_config() -> dict:
    with get_conn() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
        rows = conn.execute("SELECT key, value FROM app_settings WHERE key LIKE 'email_%'").fetchall()
        cfg = {r["key"]: r["value"] for r in rows}
        return {
            "smtp_host": cfg.get("email_smtp_host", "smtp.gmail.com"),
            "smtp_port": int(cfg.get("email_smtp_port", "587")),
            "smtp_user": cfg.get("email_smtp_user", ""),
            "smtp_pass": cfg.get("email_smtp_pass", ""),
            "recipient": cfg.get("email_recipient", ""),
            "report_username": cfg.get("email_report_username", ""),
            "enabled": cfg.get("email_enabled", "false") == "true",
        }


def set_email_config(cfg: dict):
    with get_conn() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
        mapping = {
            "email_smtp_host": cfg.get("smtp_host", "smtp.gmail.com"),
            "email_smtp_port": str(cfg.get("smtp_port", 587)),
            "email_smtp_user": cfg.get("smtp_user", ""),
            "email_smtp_pass": cfg.get("smtp_pass", ""),
            "email_recipient": cfg.get("recipient", ""),
            "email_report_username": cfg.get("report_username", ""),
            "email_enabled": "true" if cfg.get("enabled") else "false",
        }
        for k, v in mapping.items():
            conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)", (k, v))
