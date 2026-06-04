import sqlite3
from datetime import datetime
from contextlib import contextmanager

DB_PATH = "vinted_data.db"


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
        """)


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

            conn.execute(
                """INSERT INTO price_snapshots
                   (item_id, user_id, title, price, currency, status, photo_url, item_url, captured_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    item.get("id"),
                    user_id,
                    item.get("title", ""),
                    price_val,
                    currency,
                    item.get("status", ""),
                    photo,
                    item.get("url", ""),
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
                feedback_reputation, captured_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
