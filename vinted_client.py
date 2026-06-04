import re
import requests
import time
from typing import Optional

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
    "Referer": "https://www.vinted.it/",
    "Origin": "https://www.vinted.it",
}

BASE_URL = "https://www.vinted.it/api/v2"


def make_session(cookie: Optional[str] = None) -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS)
    if cookie:
        s.headers["Cookie"] = cookie
    else:
        # Visit homepage to obtain session cookies automatically
        try:
            s.get("https://www.vinted.it/", timeout=15)
        except Exception:
            pass
    return s


def get_user_by_login(session: requests.Session, login: str) -> dict:
    """Resolve a username or numeric ID to a user profile."""
    # Accept direct numeric ID
    if login.strip().isdigit():
        user_id = int(login.strip())
        profile = get_user_profile(session, user_id)
        if not profile:
            raise ValueError(f"Utente con ID '{login}' non trovato")
        return profile

    # Try member page redirect for text usernames
    resp = session.get(
        f"https://www.vinted.it/member/{login}",
        timeout=15,
        allow_redirects=True,
    )
    match = re.search(r"/member/(\d+)", resp.url)
    if not match:
        raise ValueError(f"Utente '{login}' non trovato")
    user_id = int(match.group(1))
    profile = get_user_profile(session, user_id)
    if not profile:
        raise ValueError(f"Utente '{login}' non trovato")
    return profile


def get_user_profile(session: requests.Session, user_id: int) -> dict:
    resp = session.get(f"{BASE_URL}/users/{user_id}", timeout=15)
    resp.raise_for_status()
    return resp.json().get("user", {})


def get_user_items(session: requests.Session, user_id: int, page: int = 1, per_page: int = 96) -> dict:
    # Vinted catalog uses user_ids[] array parameter to filter by seller
    params = [
        ("user_ids[]", user_id),
        ("page", page),
        ("per_page", per_page),
        ("order", "newest_first"),
    ]
    resp = session.get(f"{BASE_URL}/catalog/items", params=params, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    # Filter client-side in case server ignores the parameter
    items = data.get("items", [])
    filtered = [i for i in items if i.get("user", {}).get("id") == user_id]
    if filtered or not items:
        data["items"] = filtered
    # else: server filtered correctly, keep all items
    return data


def get_all_user_items(session: requests.Session, user_id: int) -> list[dict]:
    items = []
    page = 1
    while True:
        data = get_user_items(session, user_id, page=page)
        batch = data.get("items", [])
        items.extend(batch)
        pagination = data.get("pagination", {})
        if page >= pagination.get("total_pages", 1):
            break
        page += 1
        time.sleep(0.5)
    return items


def search_items(session: requests.Session, query: str, min_price: Optional[float] = None,
                 max_price: Optional[float] = None, page: int = 1, per_page: int = 96,
                 order: str = "relevance") -> dict:
    params = {
        "search_text": query,
        "page": page,
        "per_page": per_page,
        "order": order,
    }
    if min_price is not None:
        params["price_from"] = min_price
    if max_price is not None:
        params["price_to"] = max_price
    resp = session.get(f"{BASE_URL}/catalog/items", params=params, timeout=15)
    resp.raise_for_status()
    return resp.json()


def get_item_detail(session: requests.Session, item_id: int) -> dict:
    resp = session.get(f"{BASE_URL}/items/{item_id}", timeout=15)
    resp.raise_for_status()
    return resp.json().get("item", {})
