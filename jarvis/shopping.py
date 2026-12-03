"""Shopping: fill your Fred Meyer cart (Kroger's official API) and build Walmart cart links.

Jarvis only ever fills carts. Checkout, pickup time and payment stay with you, in the store's app.

Fred Meyer belongs to Kroger, whose free public API (developer.kroger.com) can search a store's
products with prices and add items to *your* cart once you've logged in to Kroger once. Setup is a
page in the app (/kroger): your Kroger developer app's keys, "Connect", then pick your store.
Everything is kept in <data_dir>/kroger.json on the server.

Walmart has no cart API. It does accept a link that adds several items (by item number, the
number at the end of a walmart.com/ip/... address) to the cart of whoever opens it.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

KROGER = os.getenv("JARVIS_KROGER_API", "https://api.kroger.com")   # overridable for tests
USER_SCOPE = "cart.basic:write profile.compact"
APP_SCOPE = "product.compact"
CART_URL = "https://www.fredmeyer.com/cart"
WALMART_ADD = "https://affil.walmart.com/cart/addToCart?items="
WALMART_ITEM = re.compile(r"walmart\.com/(?:[a-z]{2}/)?ip/(?:[^/?#]+/)?(\d{5,12})", re.I)

_lock = threading.Lock()
_states: dict[str, float] = {}       # OAuth "state" values waiting for Kroger's redirect
_app_token: dict = {}                # client-credentials token for product/store search


class ShoppingError(Exception):
    """Something the user (or Jarvis) can act on; the message says what."""


# ---------- settings ----------

def _file(data_dir: Path) -> Path:
    return Path(data_dir) / "kroger.json"


def load(data_dir: Path) -> dict:
    try:
        return json.loads(_file(data_dir).read_text())
    except (OSError, ValueError):
        return {}


def save(data_dir: Path, settings: dict) -> None:
    path = _file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(settings, indent=1))
    tmp.chmod(0o600)
    tmp.replace(path)


def status(data_dir: Path) -> dict:
    s = load(data_dir)
    return {"keys": bool(s.get("client_id") and s.get("client_secret")),
            "connected": bool((s.get("user") or {}).get("refresh_token")),
            "store": s.get("store") or None,
            "client_id": s.get("client_id", "")}


def set_keys(data_dir: Path, client_id: str, client_secret: str) -> None:
    client_id, client_secret = client_id.strip(), client_secret.strip()
    if not client_id or not client_secret:
        raise ShoppingError("Both the client ID and the client secret are needed.")
    with _lock:
        s = load(data_dir)
        if (s.get("client_id"), s.get("client_secret")) != (client_id, client_secret):
            s.pop("user", None)   # a login belongs to the app it was made with
        s.update(client_id=client_id, client_secret=client_secret)
        save(data_dir, s)
    _app_token.clear()


def set_store(data_dir: Path, store: dict) -> None:
    with _lock:
        s = load(data_dir)
        s["store"] = {k: store.get(k, "") for k in ("locationId", "name", "address")}
        save(data_dir, s)


# ---------- HTTP ----------

def _request(method: str, path: str, *, token: str = "", basic: tuple[str, str] | None = None,
             form: dict | None = None, body: dict | None = None, params: dict | None = None):
    url = KROGER + path + ("?" + urllib.parse.urlencode(params) if params else "")
    headers = {"Accept": "application/json"}
    data = None
    if basic:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{basic[0]}:{basic[1]}".encode()).decode()
    elif token:
        headers["Authorization"] = "Bearer " + token
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        raw = e.read() or b""
        try:
            detail = json.loads(raw)
        except ValueError:
            detail = {"error": raw[:200].decode("utf-8", "replace")}
        return e.code, detail
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ShoppingError(f"Couldn't reach Kroger ({e}). Try again in a minute.") from e


def _why(detail) -> str:
    if isinstance(detail, dict):
        for key in ("error_description", "reason", "message", "error"):
            v = detail.get(key)
            if isinstance(v, str) and v:
                return v
            if isinstance(v, dict) and v.get("reason"):
                return v["reason"]
        errs = detail.get("errors")
        if isinstance(errs, dict) and errs.get("reason"):
            return errs["reason"]
    return str(detail)[:200]


def _keys(data_dir: Path) -> tuple[str, str]:
    s = load(data_dir)
    if not s.get("client_id") or not s.get("client_secret"):
        raise ShoppingError("Fred Meyer isn't set up yet: open the shopping setup page in the Jarvis app "
                            "(say 'set up Fred Meyer').")
    return s["client_id"], s["client_secret"]


def _token_from(code: int, data, what: str) -> dict:
    if code != 200 or not data.get("access_token"):
        raise ShoppingError(f"Kroger refused the {what} ({code}: {_why(data)}).")
    data["expires_at"] = time.time() + float(data.get("expires_in") or 1800) - 60
    return data


def app_token(data_dir: Path) -> str:
    """Token for searching products and stores (no login needed)."""
    keys = _keys(data_dir)
    with _lock:
        if _app_token.get("keys") == keys and _app_token.get("expires_at", 0) > time.time():
            return _app_token["access_token"]
    code, data = _request("POST", "/v1/connect/oauth2/token", basic=keys,
                          form={"grant_type": "client_credentials", "scope": APP_SCOPE})
    tok = _token_from(code, data, "app keys (check the client ID and secret)")
    with _lock:
        _app_token.clear()
        _app_token.update(tok, keys=keys)
    return tok["access_token"]


# ---------- logging in to your Kroger / Fred Meyer account ----------

def login_url(data_dir: Path, redirect_uri: str) -> str:
    client_id, _ = _keys(data_dir)
    state = secrets.token_urlsafe(16)
    now = time.time()
    with _lock:
        for k in [k for k, t in _states.items() if now - t > 900]:
            _states.pop(k, None)
        _states[state] = now
    q = urllib.parse.urlencode({"scope": USER_SCOPE, "response_type": "code", "client_id": client_id,
                                "redirect_uri": redirect_uri, "state": state},
                               quote_via=urllib.parse.quote)
    return f"{KROGER}/v1/connect/oauth2/authorize?{q}"


def finish_login(data_dir: Path, code: str, state: str, redirect_uri: str) -> None:
    with _lock:
        started = _states.pop(state or "", None)
    if not started or time.time() - started > 900:
        raise ShoppingError("That login link expired. Open the setup page and tap Connect again.")
    status_code, data = _request("POST", "/v1/connect/oauth2/token", basic=_keys(data_dir),
                                 form={"grant_type": "authorization_code", "code": code,
                                       "redirect_uri": redirect_uri})
    tok = _token_from(status_code, data, "login")
    with _lock:
        s = load(data_dir)
        s["user"] = {k: tok.get(k) for k in ("access_token", "refresh_token", "expires_at")}
        s["user"]["connected_at"] = time.time()
        save(data_dir, s)


def user_token(data_dir: Path, force_refresh: bool = False) -> str:
    s = load(data_dir)
    user = s.get("user") or {}
    if not user.get("refresh_token"):
        raise ShoppingError("Your Fred Meyer account isn't connected yet: open the shopping setup page "
                            "and tap Connect.")
    if not force_refresh and user.get("expires_at", 0) > time.time():
        return user["access_token"]
    code, data = _request("POST", "/v1/connect/oauth2/token", basic=_keys(data_dir),
                          form={"grant_type": "refresh_token", "refresh_token": user["refresh_token"]})
    if code in (400, 401):
        with _lock:
            s = load(data_dir)
            s.pop("user", None)
            save(data_dir, s)
        raise ShoppingError("The Fred Meyer login has expired. Open the shopping setup page and tap "
                            "Connect again (it takes a few seconds).")
    tok = _token_from(code, data, "login refresh")
    with _lock:
        s = load(data_dir)
        s["user"] = {**(s.get("user") or {}), "access_token": tok["access_token"],
                     "refresh_token": tok.get("refresh_token") or user["refresh_token"],
                     "expires_at": tok["expires_at"]}
        save(data_dir, s)
    return tok["access_token"]


# ---------- stores and products ----------

def _address(a: dict) -> str:
    return ", ".join(x for x in (a.get("addressLine1"), a.get("city"), a.get("state")) if x)


def find_stores(data_dir: Path, zip_code: str, limit: int = 8) -> list[dict]:
    zip_code = re.sub(r"\D", "", zip_code or "")[:5]
    if len(zip_code) != 5:
        raise ShoppingError("Give a 5-digit ZIP code.")
    code, data = _request("GET", "/v1/locations", token=app_token(data_dir),
                          params={"filter.zipCode.near": zip_code, "filter.limit": 20})
    if code != 200:
        raise ShoppingError(f"Store search failed ({code}: {_why(data)}).")
    stores = [{"locationId": d.get("locationId", ""), "name": d.get("name", ""),
               "chain": d.get("chain", ""), "address": _address(d.get("address") or {})}
              for d in data.get("data") or []]
    # Fred Meyer first, then the other Kroger-family stores nearby.
    stores.sort(key=lambda st: 0 if "FRED" in (st["chain"] + st["name"]).upper() else 1)
    return stores[:limit]


def _product(p: dict) -> dict:
    item = (p.get("items") or [{}])[0]
    price = item.get("price") or {}
    regular, promo = price.get("regular"), price.get("promo")
    aisle = (p.get("aisleLocations") or [{}])[0].get("description", "")
    stock = (item.get("inventory") or {}).get("stockLevel", "")
    return {
        "upc": p.get("upc") or item.get("itemId", ""),
        "name": p.get("description", ""),
        "brand": p.get("brand", ""),
        "size": item.get("size", ""),
        "price": promo if promo and (not regular or promo < regular) else regular,
        "regular_price": regular,
        "on_sale": bool(promo and regular and promo < regular),
        "pickup": (item.get("fulfillment") or {}).get("curbside", None),
        "stock": stock,   # HIGH / LOW / TEMPORARILY_OUT_OF_STOCK when Kroger shares it
        "aisle": aisle,
    }


def search(data_dir: Path, term: str, limit: int = 6) -> list[dict]:
    _keys(data_dir)   # "not set up" comes before "no store"
    store = load(data_dir).get("store") or {}
    if not store.get("locationId"):
        raise ShoppingError("No Fred Meyer store chosen yet: open the shopping setup page and pick one.")
    term = re.sub(r"[^\w\s'.-]", " ", term or "").strip()[:80]
    if len(term) < 3:
        raise ShoppingError("Search for at least 3 letters.")
    code, data = _request("GET", "/v1/products", token=app_token(data_dir),
                          params={"filter.term": term, "filter.locationId": store["locationId"],
                                  "filter.limit": max(1, min(int(limit), 20))})
    if code != 200:
        raise ShoppingError(f"Product search failed ({code}: {_why(data)}).")
    return [_product(p) for p in data.get("data") or []]


def add_to_cart(data_dir: Path, items: list[dict], modality: str = "PICKUP") -> int:
    """Add [{upc, quantity}] to the user's cart. Returns how many lines were added."""
    clean = []
    for it in items or []:
        upc = re.sub(r"\D", "", str(it.get("upc", "")))
        if not upc:
            continue
        qty = max(1, min(int(it.get("quantity") or 1), 50))
        clean.append({"upc": upc.zfill(13), "quantity": qty, "modality": modality})
    if not clean:
        raise ShoppingError("No products to add (each needs the upc from a search).")
    body = {"items": clean}
    code, data = _request("PUT", "/v1/cart/add", token=user_token(data_dir), body=body)
    if code == 401:   # token revoked early: refresh once
        code, data = _request("PUT", "/v1/cart/add", token=user_token(data_dir, force_refresh=True), body=body)
    if code not in (200, 201, 204):
        raise ShoppingError(f"Kroger didn't add them ({code}: {_why(data)}).")
    return len(clean)


# ---------- Walmart ----------

def walmart_item_id(text: str) -> str:
    """The item number from a walmart.com/ip/... link, or the number itself."""
    text = str(text or "").strip()
    m = WALMART_ITEM.search(text)
    if m:
        return m.group(1)
    return text if re.fullmatch(r"\d{5,12}", text) else ""


def walmart_cart_link(items: list[dict]) -> tuple[str, list[str]]:
    """A link that adds every item to the Walmart cart of whoever opens it, plus the items that
    had no usable item number."""
    parts, bad = [], []
    for it in items or []:
        item_id = walmart_item_id(it.get("item", ""))
        if not item_id:
            bad.append(str(it.get("name") or it.get("item") or "?"))
            continue
        qty = max(1, min(int(it.get("quantity") or 1), 50))
        parts.append(f"{item_id}|{qty}")
    return (WALMART_ADD + ",".join(parts) if parts else ""), bad
