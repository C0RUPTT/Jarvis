"""Shopping compares Walmart, Fred Meyer and Target before filling any cart, drops marketplace
sellers and dead links, plans the fewest stores, and respects a deadline (dev request #7).

Run:  python -m pytest tests/test_shopping_compare.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from jarvis import shopping, tools  # noqa: E402

tools.load_all()


def walmart_page(name, price, seller="Walmart.com", pickup=True, stock="IN_STOCK", arrives=None):
    opts = [{"type": "PICKUP", "availabilityStatus": "AVAILABLE" if pickup else "UNAVAILABLE"}]
    if arrives:
        opts.append({"type": "SHIPPING", "availabilityStatus": "AVAILABLE", "deliveryDate": arrives + "T00:00:00"})
    data = {"props": {"pageProps": {"initialData": {"data": {"product": {
        "name": name, "sellerName": seller, "availabilityStatus": stock, "fulfillmentOptions": opts,
        "priceInfo": {"currentPrice": {"price": price}}}}}}}}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>'


PAGES = {
    "https://www.walmart.com/ip/Paper-Towels/111111": (200, walmart_page("Paper Towels", 9.97)),
    "https://www.walmart.com/ip/Batteries/222222": (200, walmart_page("AA Batteries", 7.48)),
    "https://www.walmart.com/ip/Ring-Light/333333": (200, walmart_page("Ring Light", 19.99, seller="GadgetHub LLC",
                                                                       pickup=False, arrives="2027-01-04")),
    "https://www.walmart.com/ip/Ring-Light-2/444444": (404, "<h1>Page not found</h1>"),
    "https://www.walmart.com/ip/Ring-Light-3/555555": (200, walmart_page("Ring Light 10in", 24.88)),
    "https://www.target.com/p/paper-towels/-/A-12345678": (403, "Access Denied"),
}


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    monkeypatch.setattr(shopping, "_fetch_page", lambda url, timeout=8: (PAGES.get(url, (404, ""))[0], url,
                                                                         PAGES.get(url, (404, ""))[1]))
    shopping._checked.clear()
    opened = []
    announcer = SimpleNamespace(open_on_phone=lambda url, label: opened.append(url))
    c = tools.Context(config=SimpleNamespace(data_dir=tmp_path, port=1, unsafe_no_confirm=True),
                      confirm=lambda q: True, announce=lambda t: None, extras={"announcer": announcer})
    c.opened = opened
    return c


def call(ctx, name, **args):
    result, err = tools.run(name, args, ctx)
    assert not err, result
    return result


def test_page_parsing():
    c = shopping.parse_product_page("walmart", walmart_page("Ring Light", 19.99, seller="GadgetHub LLC"))
    assert c["price"] == 19.99 and c["sold_by_store"] is False and c["pickup"] is True
    assert shopping.parse_product_page("walmart", walmart_page("x", 1))["sold_by_store"] is True
    html = '<script type="application/ld+json">{"@type":"Product","name":"Towels","offers":{"price":"8.99",' \
           '"availability":"https://schema.org/InStock"}}</script> Sold and shipped by Target.'
    t = shopping.parse_product_page("target", html)
    assert t["price"] == 8.99 and t["in_stock"] and t["sold_by_store"] is True


def test_live_checks(ctx):
    live = shopping.checks(list(PAGES))
    assert live["https://www.walmart.com/ip/Paper-Towels/111111"]["link_ok"] is True
    assert live["https://www.walmart.com/ip/Ring-Light-2/444444"]["link_ok"] is False
    blocked = live["https://www.target.com/p/paper-towels/-/A-12345678"]
    assert blocked["link_ok"] is None and "unconfirmed" in blocked["why"]
    assert shopping.check_product_page("https://www.walmart.com/search?q=ring+light")["link_ok"] is False


def test_carts_wait_for_a_store_choice(ctx):
    r = call(ctx, "fredmeyer_add_to_cart", items=[{"upc": "0001111000001", "quantity": 1}])
    assert "compare prices first" in r
    r = call(ctx, "walmart_cart_link", items=[{"item": "https://www.walmart.com/ip/Paper-Towels/111111"}])
    assert "compare prices first" in r and not ctx.opened


def test_compare_plans_fewest_stores_and_drops_bad_offers(ctx):
    items = [
        {"name": "paper towels", "quantity": 1, "offers": [
            {"store": "walmart", "price": 11.0, "url": "https://www.walmart.com/ip/Paper-Towels/111111"},
            {"store": "fredmeyer", "price": 9.49, "upc": "0001111000001"},
            {"store": "target", "price": 10.49, "url": "https://www.target.com/p/paper-towels/-/A-12345678"}]},
        {"name": "AA batteries", "quantity": 2, "offers": [
            {"store": "walmart", "price": 7.48, "url": "https://www.walmart.com/ip/Batteries/222222"},
            {"store": "fredmeyer", "price": 9.99, "upc": "0001111000002"}]},
        {"name": "ring light", "quantity": 1, "offers": [
            {"store": "walmart", "price": 15.0, "url": "https://www.walmart.com/ip/Ring-Light/333333"},
            {"store": "walmart", "price": 20.0, "url": "https://www.walmart.com/ip/Ring-Light-2/444444"},
            {"store": "walmart", "price": 25.0, "url": "https://www.walmart.com/ip/Ring-Light-3/555555"}]},
    ]
    r = call(ctx, "shopping_compare", items=items, deadline="2026-12-30")
    # live page price (9.97) replaced the snippet price; Walmart alone is within $3 of the 2-store mix
    assert r.startswith("Plan: Walmart,"), r
    assert "Cheapest instead: Walmart + Fred Meyer" in r
    assert "marketplace seller (GadgetHub LLC)" in r and "dead link" in r
    assert "555555" in r and "333333" not in r.split("dropped")[0]
    plan = shopping.load_plan(ctx.config.data_dir)
    assert plan["stores"] == ["walmart"] and plan["deadline"] == "2026-12-30"
    # still no cart until the user chooses
    assert "hasn't chosen" in call(ctx, "walmart_cart_link", items=[{"item": "111111"}])
    steps = call(ctx, "shopping_choose_store", stores=["walmart"])
    assert "walmart_cart_link" in steps and "2× AA batteries" in steps
    r = call(ctx, "walmart_cart_link", items=[
        {"item": "https://www.walmart.com/ip/Paper-Towels/111111", "name": "towels"},
        {"item": "https://www.walmart.com/ip/Ring-Light/333333", "name": "ring light (marketplace)"},
        {"item": "https://www.walmart.com/ip/Ring-Light-2/444444", "name": "ring light (dead)"}])
    assert "111111|1" in r and "333333" not in r.split("Left out")[0] and "444444" not in r.split("Left out")[0]
    assert "marketplace seller GadgetHub" in r and "page not found" in r
    assert ctx.opened and "111111" in ctx.opened[-1]


def test_deadline_drops_late_shipping():
    items = [{"name": "lamp", "offers": [
        {"store": "walmart", "price": 10.0, "sold_by_store": True, "pickup": False, "delivery": False,
         "arrives": "2027-01-05"},
        {"store": "target", "price": 14.0, "sold_by_store": True, "pickup": True}]}]
    plan = shopping.plan_stores(items, "2026-12-31")
    assert plan["stores"] == ["target"] and "after the 2026-12-31 deadline" in plan["rejected"][0][0]
    assert shopping.plan_stores(items)["stores"] == ["walmart"]


def test_user_named_store_skips_comparison(ctx):
    r = call(ctx, "walmart_cart_link", items=[{"item": "https://www.walmart.com/ip/Batteries/222222", "quantity": 2}],
             user_named_store=True)
    assert "222222|2" in r


def test_single_link_check(ctx):
    r = call(ctx, "shopping_check_link", urls=["https://www.walmart.com/ip/Ring-Light-2/444444",
                                                "https://www.walmart.com/ip/Ring-Light/333333",
                                                "https://www.target.com/p/paper-towels/-/A-12345678"])
    assert "DON'T SEND" in r and "MARKETPLACE seller GadgetHub" in r and "UNCONFIRMED" in r
