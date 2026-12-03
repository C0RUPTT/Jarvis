"""Shopping: fill the user's Fred Meyer cart for pickup, or build a Walmart cart link. Jarvis never
checks out or pays: the user picks a pickup time and pays in the store's app (see shopping.py)."""

from __future__ import annotations

from . import tool


def _setup_url(ctx) -> str:
    from ..admin import public_host

    host = public_host() or f"localhost:{ctx.config.port}"
    return f"https://{host}/kroger"


def _open(ctx, url: str, label: str) -> None:
    announcer = ctx.extras.get("announcer")
    if announcer:
        announcer.open_on_phone(url, label)


def _items(items) -> list:
    """Items as a list of dicts (a model sometimes sends the list as JSON text)."""
    import json

    if isinstance(items, str):
        try:
            items = json.loads(items)
        except ValueError:
            return []
    if isinstance(items, dict):
        items = [items]
    return [it for it in items or [] if isinstance(it, dict)]


def _money(v) -> str:
    return f"${v:.2f}" if isinstance(v, (int, float)) else "price n/a"


@tool(
    "shopping_setup",
    "Open the shopping setup page in the Jarvis app (Fred Meyer / Kroger: keys, log in, choose the "
    "store). Use when the user asks to set up Fred Meyer shopping, or when a shopping tool says it "
    "isn't set up or the login expired.",
)
def shopping_setup(ctx):
    from .. import shopping

    s = shopping.status(ctx.config.data_dir)
    url = _setup_url(ctx)
    _open(ctx, url, "Shopping setup")
    if not s["keys"]:
        step = "It needs a free Kroger developer app first; the page walks through it (about 5 minutes)."
    elif not s["connected"]:
        step = "Next step: tap Connect and log in with the Fred Meyer account."
    elif not s["store"]:
        step = "Next step: pick the store."
    else:
        step = f"Everything is set up (store: {s['store']['name']})."
    return f"Opened the shopping setup page on the phone ({url}). {step}"


@tool(
    "fredmeyer_search",
    "Search the user's Fred Meyer store for a product: names, sizes, prices (sale prices too), "
    "stock and aisle. Returns each product's upc for fredmeyer_add_to_cart. Search one item at a "
    "time with plain words ('large eggs', 'oat milk', 'chicken thighs').",
    {"query": {"type": "string"}, "limit": {"type": "integer", "description": "Results, default 6"}},
    ["query"],
)
def fredmeyer_search(ctx, query: str, limit: int = 6):
    from .. import shopping

    try:
        found = shopping.search(ctx.config.data_dir, query, limit)
    except shopping.ShoppingError as e:
        return str(e)
    if not found:
        return f"Nothing found for {query!r} at the Fred Meyer store. Try simpler words."
    lines = []
    for p in found:
        bits = [f"upc {p['upc']}", p["name"]]
        if p["size"]:
            bits.append(p["size"])
        bits.append(_money(p["price"]) + (f" (sale, usually {_money(p['regular_price'])})" if p["on_sale"] else ""))
        if p["stock"]:
            bits.append("stock " + p["stock"].lower().replace("_", " "))
        if p["pickup"] is False:
            bits.append("NOT available for pickup")
        if p["aisle"]:
            bits.append(p["aisle"])
        lines.append(" · ".join(bits))
    return "\n".join(lines)


@tool(
    "fredmeyer_add_to_cart",
    "Put products in the user's real Fred Meyer cart, for curbside pickup (or delivery). Give the upc "
    "from fredmeyer_search and a quantity for each. Pick sensible products: the user's usual brands "
    "if you know them, otherwise a well-priced, in-stock, normal size; ask only if it really matters. "
    "This only fills the cart; the user chooses the pickup time and pays in the Fred Meyer app. Then "
    "tell them briefly what you added with the rough total.",
    {
        "items": {"type": "array", "description": "List of {upc, quantity, name, price}",
                  "items": {"type": "object", "properties": {
            "upc": {"type": "string"}, "quantity": {"type": "integer"},
            "name": {"type": "string", "description": "What it is, for the summary"},
            "price": {"type": "number", "description": "Unit price from the search"}},
            "required": ["upc"]}},
        "delivery": {"type": "boolean", "description": "True for delivery instead of pickup"},
    },
    ["items"],
)
def fredmeyer_add_to_cart(ctx, items: list, delivery: bool = False):
    from .. import shopping

    items = _items(items)
    try:
        n = shopping.add_to_cart(ctx.config.data_dir, items, "DELIVERY" if delivery else "PICKUP")
    except shopping.ShoppingError as e:
        return str(e)
    total = sum((it.get("price") or 0) * (it.get("quantity") or 1) for it in items)
    names = ", ".join(f"{it.get('quantity') or 1}× {it.get('name') or it.get('upc')}" for it in items)
    _open(ctx, shopping.CART_URL, "Fred Meyer cart")
    return (f"Added {n} item{'s' if n != 1 else ''} to the Fred Meyer cart for "
            f"{'delivery' if delivery else 'pickup'}: {names}."
            + (f" About {_money(total)} before tax." if total else "")
            + " The cart link is on the phone; they pick a time and pay there (the Kroger API can't "
              "read the cart back, so mention anything they may already have had in it stays too).")


@tool(
    "walmart_cart_link",
    "Make one link that adds several Walmart products to the user's Walmart cart (for pickup or "
    "delivery; they check out themselves). First find each product with web search on walmart.com "
    "(its address looks like walmart.com/ip/<name>/<item number>), then give that address or the "
    "item number for each, with quantities. The link is sent to the phone.",
    {
        "items": {"type": "array", "description": "List of {item, quantity, name}",
                  "items": {"type": "object", "properties": {
            "item": {"type": "string", "description": "walmart.com/ip/... address or item number"},
            "quantity": {"type": "integer"}, "name": {"type": "string"}}, "required": ["item"]}},
    },
    ["items"],
)
def walmart_cart_link(ctx, items: list):
    from .. import shopping

    items = _items(items)
    link, bad = shopping.walmart_cart_link(items)
    if not link:
        return ("None of those had a Walmart item number. Use web search to find each product's "
                "walmart.com/ip/... page and pass that address.")
    _open(ctx, link, "Add to Walmart cart")
    n = len(items) - len(bad)
    msg = f"Sent a link that adds {n} item{'s' if n != 1 else ''} to the Walmart cart: {link}"
    if bad:
        msg += f" Left out (no item number): {', '.join(bad)}."
    return msg + " Tapping it opens Walmart with them in the cart; they choose pickup and pay there."
