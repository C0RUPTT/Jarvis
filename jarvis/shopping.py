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


# ---------- live product pages: is the link real, who sells it, can it be picked up? ----------
#
# Web search results are cached snippets, so their prices, stock and pickup are often stale, and a
# search can surface marketplace listings (sold by someone else, shipped in a week) or dead pages.
# Before a link goes to the user, Jarvis opens the live page itself and reads what it can. Stores
# sometimes block automated visits; then the result says "unconfirmed" instead of guessing.

STORES = ("walmart", "fredmeyer", "target")
STORE_NAMES = {"walmart": "Walmart", "fredmeyer": "Fred Meyer", "target": "Target"}
STORE_SELLERS = {"walmart": ("walmart.com", "walmart"), "target": ("target",),
                 "fredmeyer": ("fred meyer", "kroger")}
TARGET_ITEM = re.compile(r"target\.com/p/(?:[^?#]*?/)?-/A-(\d{6,10})", re.I)
FREDMEYER_ITEM = re.compile(r"fredmeyer\.com/p/[^/?#]+/(\d{8,14})", re.I)
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1")
_BLOCKED = ("robot or human", "px-captcha", "are you a human", "access denied", "verify you are human",
            "pardon our interruption")
_GONE = ("page not found", "this page could not be found", "we couldn't find", "item is no longer available",
         "this item is no longer available", "page you're looking for")


def store_of(url: str) -> str:
    host = urllib.parse.urlparse(url if "//" in url else "https://" + url).netloc.lower()
    for key, domain in (("walmart", "walmart.com"), ("target", "target.com"), ("fredmeyer", "fredmeyer.com")):
        if host == domain or host.endswith("." + domain):
            return key
    return ""


def product_id(url: str) -> str:
    """Walmart item number, Target TCIN or Fred Meyer UPC from a product page address."""
    for rx in (WALMART_ITEM, TARGET_ITEM, FREDMEYER_ITEM):
        m = rx.search(url or "")
        if m:
            return m.group(1)
    return ""


def _fetch_page(url: str, timeout: float = 8) -> tuple[int, str, str]:
    """(status, final url, html). Status 0 means the store couldn't be reached. Overridden in tests."""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml",
                                               "Accept-Language": "en-US,en;q=0.9"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.geturl(), r.read(3_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            body = (e.read() or b"")[:200_000].decode("utf-8", "replace")
        except OSError:
            body = ""
        return e.code, url, body
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return 0, url, ""


def _walk(obj):
    """Every dict inside a JSON value."""
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            yield o
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)


def _json_blobs(html: str) -> list:
    out = []
    for m in re.finditer(r'<script[^>]*(?:id="__NEXT_DATA__"|type="application/ld\+json")[^>]*>(.*?)</script>',
                         html, re.S | re.I):
        try:
            out.append(json.loads(m.group(1)))
        except ValueError:
            pass
    return out


def _num(v):
    try:
        return round(float(str(v).replace("$", "").replace(",", "")), 2)
    except (TypeError, ValueError):
        return None


def _is_store_seller(store: str, seller: str) -> bool:
    s = seller.lower().strip()
    return any(s == name or s.startswith(name + " ") or s == name + ".com" for name in STORE_SELLERS.get(store, ()))


def parse_product_page(store: str, html: str) -> dict:
    """What a live product page says. Any field it can't find stays None (= unconfirmed)."""
    info = {"name": None, "price": None, "seller": None, "sold_by_store": None, "in_stock": None,
            "pickup": None, "delivery": None, "arrives": None}
    for blob in _json_blobs(html):
        for d in _walk(blob):
            # schema.org Product (Walmart and Target both publish it)
            if d.get("@type") in ("Product", ["Product"]) and info["name"] is None:
                info["name"] = d.get("name")
                offers = d.get("offers")
                offers = offers[0] if isinstance(offers, list) and offers else offers
                if isinstance(offers, dict):
                    info["price"] = info["price"] or _num(offers.get("price") or offers.get("lowPrice"))
                    avail = str(offers.get("availability") or "").lower()
                    if avail:
                        info["in_stock"] = "instock" in avail or "limitedavailability" in avail
                    seller = offers.get("seller")
                    if isinstance(seller, dict) and seller.get("name"):
                        info["seller"] = info["seller"] or seller["name"]
            # Walmart's page data
            if "sellerName" in d and isinstance(d.get("sellerName"), str) and not info["seller"]:
                info["seller"] = d.get("sellerDisplayName") or d["sellerName"]
            cur = d.get("currentPrice")
            if isinstance(cur, dict) and info["price"] is None:
                info["price"] = _num(cur.get("price"))
            if isinstance(d.get("availabilityStatus"), str) and "fulfillmentOptions" in d:
                info["in_stock"] = d["availabilityStatus"].upper() == "IN_STOCK"
            opts = d.get("fulfillmentOptions")
            for opt in opts if isinstance(opts, list) else []:
                if not isinstance(opt, dict):
                    continue
                kind = str(opt.get("type") or "").upper()
                ok = str(opt.get("availabilityStatus") or "AVAILABLE").upper() in ("AVAILABLE", "IN_STOCK")
                if kind == "PICKUP":
                    info["pickup"] = ok
                elif kind == "DELIVERY":
                    info["delivery"] = ok
                elif kind == "SHIPPING" and ok and not info["arrives"]:
                    when = opt.get("deliveryDate") or (opt.get("speedDetails") or {}).get("deliveryDate")
                    if isinstance(when, str):
                        info["arrives"] = when[:10]
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text)
    if not info["seller"]:
        m = re.search(r"Sold and shipped by\s+([A-Za-z0-9 .&'\-]{2,40}?)(?:\s*(?:[|<.,]|Pro Seller|$))", text)
        m = m or re.search(r"Sold by\s+([A-Za-z0-9 .&'\-]{2,40}?)\s*(?:Fulfilled|Shipped|[|<.,])", text)
        if m:
            info["seller"] = m.group(1).strip()
    if info["seller"]:
        info["sold_by_store"] = _is_store_seller(store, info["seller"])
    if store == "target" and re.search(r"Target Plus|sold and shipped by a Target Plus", text, re.I):
        info["sold_by_store"] = False
    if info["pickup"] is None:
        if re.search(r"(?:Pickup|Order Pickup|Free pickup)\s*(?:today|tomorrow|ready)", text, re.I):
            info["pickup"] = True
        elif re.search(r"(?:Pickup|pickup)\s*(?:not available|unavailable)", text):
            info["pickup"] = False
    if info["in_stock"] is None and re.search(r"\bOut of stock\b", text, re.I):
        info["in_stock"] = False
    return info


def check_product_page(url: str) -> dict:
    """Open a product page live. link_ok: True (a real product page), False (dead / not a product),
    None (the store blocked the check or didn't answer, so nothing is confirmed)."""
    url = (url or "").strip()
    if url and "//" not in url:
        url = "https://" + url
    store = store_of(url)
    result = {"url": url, "store": store, "link_ok": None, "why": "", **parse_product_page(store, "")}
    if not store:
        result.update(link_ok=None, why="not a Walmart, Target or Fred Meyer address")
        return result
    if not product_id(url):
        result.update(link_ok=False, why="not a product page (no item number in the address)")
        return result
    status, final, html = _fetch_page(url)
    low = html.lower()
    if status == 0:
        result["why"] = "the store didn't answer, so the page is unconfirmed"
    elif status in (404, 410):
        result.update(link_ok=False, why=f"page not found ({status})")
    elif status in (403, 429, 503) or any(b in low[:50_000] for b in _BLOCKED):
        result["why"] = "the store blocked the automatic check, so price, stock and pickup are unconfirmed"
    elif status >= 400:
        result["why"] = f"the store answered {status}, so the page is unconfirmed"
    elif not product_id(final):
        result.update(link_ok=False, why="the link redirects away from the product (it no longer exists)",
                      url=final)
    else:
        info = parse_product_page(store, html)
        if not info["name"] and any(g in low for g in _GONE):
            result.update(link_ok=False, why="the page says the product isn't available")
        else:
            result.update(info, link_ok=True, url=final)
            if info["price"] is None:
                result["why"] = "the page opened but its price couldn't be read"
    return result


_checked: dict[str, tuple[float, dict]] = {}   # url -> (when, result), so a link isn't fetched twice in a row


def checks(urls: list[str], max_age: float = 1800) -> dict[str, dict]:
    """check_product_page for several links at once (recent answers reused)."""
    from concurrent.futures import ThreadPoolExecutor

    urls = [u for u in dict.fromkeys(u for u in urls if u)][:30]
    now = time.time()
    out = {u: _checked[u][1] for u in urls if u in _checked and now - _checked[u][0] < max_age}
    todo = [u for u in urls if u not in out]
    if todo:
        with ThreadPoolExecutor(max_workers=min(8, len(todo))) as pool:
            for u, r in zip(todo, pool.map(check_product_page, todo)):
                out[u] = r
                if r["link_ok"] is not None:
                    _checked[u] = (now, r)
    return out


# ---------- comparing stores before any cart is filled ----------

PLAN_TTL = 12 * 3600


def _plan_file(data_dir: Path) -> Path:
    return Path(data_dir) / "shopping_plan.json"


def load_plan(data_dir: Path) -> dict:
    try:
        plan = json.loads(_plan_file(data_dir).read_text())
    except (OSError, ValueError):
        return {}
    return plan if time.time() - plan.get("made", 0) < PLAN_TTL else {}


def save_plan(data_dir: Path, plan: dict) -> None:
    path = _plan_file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(plan, indent=1))


def choose_store(data_dir: Path, stores: list[str]) -> dict:
    """Record the user's store choice on the latest comparison."""
    with _lock:
        plan = load_plan(data_dir)
        if not plan:
            raise ShoppingError("There's no recent price comparison to choose from: compare first.")
        plan["chosen"] = [s for s in stores if s in STORES]
        save_plan(data_dir, plan)
    return plan


def store_allowed(data_dir: Path, store: str, user_named_store: bool = False) -> str:
    """'' if a cart may be filled at this store now, otherwise what to do first."""
    if user_named_store:
        return ""
    plan = load_plan(data_dir)
    if store in (plan.get("chosen") or []):
        return ""
    name = STORE_NAMES[store]
    if plan:
        return (f"Not filling the {name} cart yet: the user hasn't chosen the stores from the comparison. "
                "Tell them the recommended plan and the alternatives, and once they agree call "
                "shopping_choose_store (or set user_named_store if they asked for this store themselves).")
    return (f"Not filling the {name} cart yet: compare prices first. For every item, find the price at "
            "Walmart, Fred Meyer and Target, then call shopping_compare, tell the user the plan, and fill "
            "the cart once they choose. (If the user named this store themselves, set user_named_store.)")


def _date(s) -> str:
    """'YYYY-MM-DD' from a date-ish string, or ''."""
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", str(s or ""))
    return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else ""


def offer_problem(offer: dict, deadline: str = "") -> str:
    """Why an offer can't be used ('' if it can)."""
    if offer.get("price") is None:
        return "no price"
    if offer.get("link_ok") is False:
        return "dead link"
    if offer.get("sold_by_store") is False:
        return f"marketplace seller ({offer.get('seller') or 'not the store'})"
    if offer.get("in_stock") is False:
        return "out of stock"
    if offer.get("pickup") or offer.get("delivery"):
        return ""
    arrives = _date(offer.get("arrives"))
    if arrives and deadline and arrives > deadline:
        return f"ships, arrives {arrives}, after the {deadline} deadline"
    if not arrives and offer.get("pickup") is False and offer.get("delivery") is False:
        return "no pickup or delivery"
    return ""


def plan_stores(items: list[dict], deadline: str = "", close: float = 0.05, close_min: float = 3.0) -> dict:
    """Cheapest way to buy every item using as few stores as possible.

    items: [{name, quantity, offers: [{store, price, ...}]}]. An offer counts only if it's sold by the
    store itself, in stock (or unconfirmed), and can be picked up / delivered / arrive by the deadline.
    Among the store groups that cover the most items, the fewest stores win when their total is
    within 5% (at least $3) of the cheapest group."""
    from itertools import combinations

    deadline = _date(deadline)
    usable: list[dict[str, dict]] = []
    rejected: list[list[str]] = []
    for it in items:
        best, why = {}, []
        for o in it.get("offers") or []:
            store = o.get("store")
            if store not in STORES:
                continue
            problem = offer_problem(o, deadline)
            if problem:
                why.append(f"{STORE_NAMES[store]}: {problem}")
            elif store not in best or o["price"] < best[store]["price"]:
                best[store] = o
        usable.append(best)
        rejected.append(why)
    options = []
    for n in range(1, len(STORES) + 1):
        for group in combinations(STORES, n):
            covered, total, picks = 0, 0.0, []
            for it, best in zip(items, usable):
                here = [best[s] for s in group if s in best]
                if not here:
                    picks.append(None)
                    continue
                o = min(here, key=lambda x: x["price"])
                covered += 1
                total += o["price"] * max(1, int(it.get("quantity") or 1))
                picks.append(o)
            if any(p and p["store"] for p in picks):
                used = sorted({p["store"] for p in picks if p}, key=STORES.index)
                if list(used) == list(group):   # skip groups with a store that isn't actually used
                    options.append({"stores": used, "covered": covered, "total": round(total, 2), "picks": picks})
    if not options:
        return {"stores": [], "covered": 0, "total": 0.0, "picks": [None] * len(items), "cheapest": None,
                "missing": [it.get("name", "?") for it in items], "rejected": rejected, "deadline": deadline}
    most = max(o["covered"] for o in options)
    options = [o for o in options if o["covered"] == most]
    cheapest = min(options, key=lambda o: (o["total"], len(o["stores"])))
    limit = cheapest["total"] + max(close_min, cheapest["total"] * close)
    best = min((o for o in options if o["total"] <= limit), key=lambda o: (len(o["stores"]), o["total"]))
    return {**best, "cheapest": cheapest if cheapest is not best else None, "deadline": deadline,
            "missing": [it.get("name", "?") for it, p in zip(items, best["picks"]) if p is None],
            "rejected": rejected}
