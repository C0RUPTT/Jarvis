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
    "tell them briefly what you added with the rough total. Only after the store choice is made: "
    "either the user chose it from shopping_compare (shopping_choose_store), or they named Fred Meyer "
    "themselves (user_named_store).",
    {
        "items": {"type": "array", "description": "List of {upc, quantity, name, price}",
                  "items": {"type": "object", "properties": {
            "upc": {"type": "string"}, "quantity": {"type": "integer"},
            "name": {"type": "string", "description": "What it is, for the summary"},
            "price": {"type": "number", "description": "Unit price from the search"}},
            "required": ["upc"]}},
        "delivery": {"type": "boolean", "description": "True for delivery instead of pickup"},
        "user_named_store": {"type": "boolean", "description": "True only if the user asked for Fred "
                             "Meyer themselves in this request"},
    },
    ["items"],
)
def fredmeyer_add_to_cart(ctx, items: list, delivery: bool = False, user_named_store: bool = False):
    from .. import shopping

    wait = shopping.store_allowed(ctx.config.data_dir, "fredmeyer", user_named_store)
    if wait:
        return wait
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
    "delivery; they check out themselves). Give each product's walmart.com/ip/<name>/<item number> "
    "address (found with web search, ideally already checked by shopping_compare), with quantities. "
    "Each page is opened live first: dead links and marketplace sellers (not sold by Walmart itself) "
    "are left out and reported. Only after the store choice is made (shopping_choose_store, or the "
    "user named Walmart themselves: user_named_store). The link is sent to the phone.",
    {
        "items": {"type": "array", "description": "List of {item, quantity, name}",
                  "items": {"type": "object", "properties": {
            "item": {"type": "string", "description": "walmart.com/ip/... address or item number"},
            "quantity": {"type": "integer"}, "name": {"type": "string"}}, "required": ["item"]}},
        "user_named_store": {"type": "boolean", "description": "True only if the user asked for Walmart "
                             "themselves in this request"},
    },
    ["items"],
)
def walmart_cart_link(ctx, items: list, user_named_store: bool = False):
    from .. import shopping

    wait = shopping.store_allowed(ctx.config.data_dir, "walmart", user_named_store)
    if wait:
        return wait
    items = _items(items)
    def url_of(it):
        raw = str(it.get("item", "")).strip()
        if "walmart.com" in raw:
            return raw if "//" in raw else "https://" + raw
        item_id = shopping.walmart_item_id(raw)
        return f"https://www.walmart.com/ip/{item_id}" if item_id else ""
    live = shopping.checks([url_of(it) for it in items])
    keep, dropped, unconfirmed = [], [], []
    for it in items:
        name = str(it.get("name") or it.get("item") or "?")
        c = live.get(url_of(it))
        if c and c["link_ok"] is False:
            dropped.append(f"{name} ({c['why']})")
        elif c and c["sold_by_store"] is False:
            dropped.append(f"{name} (marketplace seller {c['seller'] or ''}, not Walmart itself: no store "
                           "pickup, slow shipping)".replace("  ", " "))
        else:
            keep.append(it)
            if not c or c["link_ok"] is None or c["sold_by_store"] is None or c["pickup"] is None:
                unconfirmed.append(name)
    link, bad = shopping.walmart_cart_link(keep)
    left_out = dropped + [f"{b} (no item number)" for b in bad]
    if not link:
        return ("No link sent: none of those can go in the cart. " + ("Problems: " + "; ".join(left_out) + ". "
                if left_out else "") + "Find each product's walmart.com/ip/... page, sold and shipped by "
                "Walmart.com, and try again.")
    _open(ctx, link, "Add to Walmart cart")
    n = len(keep) - len(bad)
    msg = f"Sent a link that adds {n} item{'s' if n != 1 else ''} to the Walmart cart: {link}"
    if left_out:
        msg += f" Left out: {'; '.join(left_out)}. Tell the user and offer a Walmart-sold replacement."
    if unconfirmed:
        msg += (f" Not confirmed live (the page couldn't be read): {', '.join(unconfirmed)}; tell the user "
                "their price, stock or pickup is unconfirmed.")
    return msg + " Tapping it opens Walmart with them in the cart; they choose pickup and pay there."


def _flag(o: dict) -> str:
    bits = []
    if o.get("link_ok") is None and o.get("store") != "fredmeyer":
        bits.append("unconfirmed")
    if o.get("pickup"):
        bits.append("pickup")
    elif o.get("delivery"):
        bits.append("delivery")
    elif o.get("arrives"):
        bits.append("arrives " + str(o["arrives"]))
    return f" ({', '.join(bits)})" if bits else ""


@tool(
    "shopping_compare",
    "Compare stores before filling any cart. For EVERY item, first find its price at Walmart, Fred "
    "Meyer and Target (fredmeyer_search for Fred Meyer; web search for walmart.com/ip/... and "
    "target.com/p/... product pages), then pass them all here with the user's deadline. Walmart and "
    "Target links are opened live: dead links, marketplace sellers and items that can't arrive by the "
    "deadline are dropped, and live prices replace search-snippet prices. Returns the plan using the "
    "fewest stores when prices are close, the cheapest alternative, and what's unconfirmed. Tell the "
    "user the plan and let them choose before any cart is filled.",
    {
        "deadline": {"type": "string", "description": "When the user needs everything, YYYY-MM-DD "
                     "(empty if none)"},
        "items": {"type": "array", "description": "Every item on the list", "items": {"type": "object",
                  "properties": {
            "name": {"type": "string"}, "quantity": {"type": "integer"},
            "offers": {"type": "array", "description": "One per store where it was found",
                       "items": {"type": "object", "properties": {
                "store": {"type": "string", "enum": ["walmart", "fredmeyer", "target"]},
                "price": {"type": "number"},
                "url": {"type": "string", "description": "Product page address (Walmart/Target)"},
                "upc": {"type": "string", "description": "Fred Meyer upc from fredmeyer_search"},
                "product": {"type": "string", "description": "The product's name at that store"},
                "pickup": {"type": "boolean"}, "delivery": {"type": "boolean"},
                "arrives": {"type": "string", "description": "Shipping arrival date, YYYY-MM-DD"},
                "seller": {"type": "string", "description": "Who sells it, if shown"}},
                "required": ["store"]}}},
            "required": ["name"]}},
    },
    ["items"],
)
def shopping_compare(ctx, items: list, deadline: str = ""):
    from .. import shopping

    items = _items(items)
    if not items:
        return "No items given."
    urls = [str(o.get("url") or "") for it in items for o in it.get("offers") or [] if isinstance(o, dict)]
    live = shopping.checks([u for u in urls if shopping.store_of(u) in ("walmart", "target")])
    for it in items:
        offers = []
        for o in it.get("offers") or []:
            if not isinstance(o, dict) or o.get("store") not in shopping.STORES:
                continue
            o = dict(o, price=shopping._num(o.get("price")))
            o.setdefault("link_ok", None)
            if o["store"] == "fredmeyer" and o.get("upc"):
                o["link_ok"] = True   # from the store's own API
                o.setdefault("sold_by_store", True)
            if o.get("seller") and o.get("sold_by_store") is None:
                o["sold_by_store"] = shopping._is_store_seller(o["store"], o["seller"])
            c = live.get(str(o.get("url") or ""))
            if c:
                o["link_ok"] = c["link_ok"]
                o["url"] = c["url"] or o.get("url")
                if c["link_ok"]:
                    for k in ("price", "seller", "sold_by_store", "in_stock", "pickup", "delivery", "arrives"):
                        if c.get(k) is not None:
                            o[k] = c[k]
            elif o["store"] != "fredmeyer" and not o.get("url"):
                o["link_ok"] = False   # nothing to send the user
            offers.append(o)
        it["offers"] = offers
    plan = shopping.plan_stores(items, deadline)
    lines = []
    for it, pick, why in zip(items, plan["picks"], plan["rejected"]):
        q = max(1, int(it.get("quantity") or 1))
        prices = ", ".join(f"{shopping.STORE_NAMES[o['store']]} {_money(o['price'])}"
                           + ("?" if o.get("link_ok") is None else "") for o in it["offers"]
                           if not shopping.offer_problem(o, plan["deadline"]))
        line = f"{q}× {it.get('name')}: " + (f"→ {shopping.STORE_NAMES[pick['store']]} {_money(pick['price'])}"
                                              f"{_flag(pick)}" if pick else "→ nowhere usable")
        if prices:
            line += f" [usable: {prices}]"
        if why:
            line += f" [dropped: {'; '.join(why)}]"
        if pick and pick.get("url"):
            line += f" {pick['url']}"
        lines.append(line)
    names = " + ".join(shopping.STORE_NAMES[s] for s in plan["stores"]) or "no store"
    out = [f"Plan: {names}, about {_money(plan['total'])} before tax"
           + (f", deadline {plan['deadline']}" if plan["deadline"] else " (no deadline given: ask if it matters)") + "."]
    if plan["cheapest"]:
        c = plan["cheapest"]
        out.append(f"Cheapest instead: {' + '.join(shopping.STORE_NAMES[s] for s in c['stores'])} at "
                   f"{_money(c['total'])} (saves {_money(plan['total'] - c['total'])} but needs more stores).")
    if plan["missing"]:
        out.append(f"No usable offer for: {', '.join(plan['missing'])}. Search again (sold by the store "
                   "itself, available in time) or tell the user.")
    out += lines
    if any(p and p.get("link_ok") is None and p["store"] != "fredmeyer" for p in plan["picks"]):
        out.append("Items marked unconfirmed: the store blocked the live check, so say their price, stock "
                   "and pickup are unconfirmed.")
    out.append("Tell the user this plan briefly and ask which way they want it. Fill no cart until they "
               "choose; then call shopping_choose_store.")
    shopping.save_plan(ctx.config.data_dir, {"made": __import__("time").time(), "deadline": plan["deadline"],
                                             "stores": plan["stores"], "items": items,
                                             "picks": plan["picks"], "chosen": []})
    return "\n".join(out)


@tool(
    "shopping_choose_store",
    "Record which store(s) the user chose after shopping_compare, so their carts can be filled. Call it "
    "only once the user has said which (\"go with Walmart\", \"sounds good\" to the plan).",
    {"stores": {"type": "array", "items": {"type": "string", "enum": ["walmart", "fredmeyer", "target"]}}},
    ["stores"],
)
def shopping_choose_store(ctx, stores: list):
    from .. import shopping

    if isinstance(stores, str):
        stores = [stores]
    try:
        plan = shopping.choose_store(ctx.config.data_dir, [str(s).lower().replace(" ", "") for s in stores])
    except shopping.ShoppingError as e:
        return str(e)
    if not plan["chosen"]:
        return "Give walmart, fredmeyer or target."
    deadline = plan.get("deadline", "")
    by_store: dict[str, list[str]] = {}
    missing = []
    for it in plan.get("items") or []:
        usable = [o for o in it.get("offers") or [] if o.get("store") in plan["chosen"]
                  and not shopping.offer_problem(o, deadline)]
        if not usable:
            missing.append(it.get("name", "?"))
            continue
        o = min(usable, key=lambda x: x["price"])
        q = max(1, int(it.get("quantity") or 1))
        ref = o.get("upc") if o["store"] == "fredmeyer" else o.get("url")
        by_store.setdefault(o["store"], []).append(f"{q}× {it.get('name')} {ref or '?'}")
    steps = []
    for st, picks in by_store.items():
        if st == "walmart":
            steps.append("Walmart: one walmart_cart_link with " + "; ".join(picks))
        elif st == "fredmeyer":
            steps.append("Fred Meyer: one fredmeyer_add_to_cart with " + "; ".join(picks))
        else:
            steps.append("Target (it has no cart link): send these product pages with open_on_phone: "
                         + "; ".join(picks))
    if missing:
        steps.append(f"Not available at the chosen store(s): {', '.join(missing)}; tell the user")
    return "Store choice saved. Now: " + " | ".join(steps)


@tool(
    "shopping_check_link",
    "Open Walmart, Target or Fred Meyer product pages live before sending them to the user: says "
    "whether each is a real product page, the live price, who sells it (the store itself or a "
    "marketplace seller), stock, and pickup/delivery. Use it for any single product link you're about "
    "to send (shopping_compare and walmart_cart_link already check theirs).",
    {"urls": {"type": "array", "items": {"type": "string"}}},
    ["urls"],
)
def shopping_check_link(ctx, urls: list):
    from .. import shopping

    if isinstance(urls, str):
        urls = [urls]
    out = []
    for url, c in shopping.checks([str(u) for u in urls]).items():
        if c["link_ok"] is False:
            out.append(f"{url}: DON'T SEND, {c['why']}.")
            continue
        bits = [c["name"] or "product"]
        if c["price"] is not None:
            bits.append(_money(c["price"]))
        if c["sold_by_store"] is False:
            bits.append(f"MARKETPLACE seller {c['seller']} (not the store itself: find one the store sells)")
        elif c["sold_by_store"]:
            bits.append("sold by the store")
        if c["in_stock"] is False:
            bits.append("OUT OF STOCK")
        for k in ("pickup", "delivery"):
            if c[k] is not None:
                bits.append(f"{k} {'yes' if c[k] else 'no'}")
        if c["arrives"]:
            bits.append(f"ships, arrives {c['arrives']}")
        status = "live" if c["link_ok"] else "UNCONFIRMED"
        out.append(f"{c['url'] or url}: {status}: " + " · ".join(bits) + (f" ({c['why']})" if c["why"] else ""))
    return "\n".join(out) or "No links given."
