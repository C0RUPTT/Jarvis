# Shopping: Jarvis fills your cart, you check out

Jarvis can put groceries in your **Fred Meyer** cart for curbside pickup, and make a link that fills
your **Walmart** cart. It never checks out or pays: you pick the pickup time and pay in the store's
app, at normal store prices (no Instacart markup).

Say things like:
- "Add eggs, oat milk and bananas to my Fred Meyer cart."
- "Put two packs of AA batteries and paper towels in my Walmart cart."

## Compare first, then fill

For a shopping list, Jarvis compares before it touches any cart:

1. It notes your deadline (and asks "When do you need it by?" for non-grocery items if you didn't
   say).
2. For every item it finds the price at **Walmart, Fred Meyer and Target**, choosing products
   sold and shipped by the store itself, never marketplace or third-party sellers.
3. `shopping_compare` opens every Walmart and Target link live. Dead links, marketplace sellers,
   out-of-stock items and shipping that arrives after your deadline are dropped, and the live
   price replaces the search-snippet price. It then plans the **fewest stores** when totals are
   close (within 5%, at least $3) and tells you the cheapest mix as the alternative.
4. Jarvis tells you the plan and waits for your choice. Only then does it fill the Fred Meyer
   cart and/or send the Walmart cart link (Target has no cart link, so you get its product pages).

If a store blocks the live check, Jarvis says that item's price, stock and pickup are
**unconfirmed** instead of guessing. If you name a store yourself ("add eggs to my Fred Meyer
cart"), it skips the comparison. Every Walmart cart link is also checked live first, and items
from marketplace sellers or dead pages are left out and named.

## Fred Meyer (one-time setup, about 5 minutes)

Fred Meyer is part of Kroger, which has a free official developer API that can search your store's
products (with prices and stock) and add to your own cart.

1. Say "set up Fred Meyer" (or open `/kroger` in the Jarvis app's address). The setup page opens.
2. On [developer.kroger.com](https://developer.kroger.com), create a free account and register an
   application ("Jarvis", Production). Use the redirect URI the setup page shows (it's
   `https://<your-server>.ts.net/kroger/callback`). Paste the app's client ID and secret into the
   page and tap **Save keys**. Jarvis checks them with Kroger straight away.
3. Tap **Connect Fred Meyer** and log in with your Fred Meyer account. Jarvis only gets permission to
   add to your cart (and read your basic profile); it can't see or place orders.
4. Enter your ZIP code and pick your store.

How it shops: Jarvis searches the store for each item, picks a sensible product (your usual brand
if it knows it, otherwise well priced, in stock, normal size), adds everything for pickup, tells you
what went in with a rough total, and puts a "Fred Meyer cart" link on your phone (and the HUD).

Limits: Kroger's API can add to the cart but not read it or remove items, so remove anything wrong
in the app. The login renews itself; if Kroger ever expires it, Jarvis asks you to tap Connect again.
Keys and login are kept on the server only, in `kroger.json` in Jarvis's data folder.

## Walmart (no setup)

Walmart has no cart API. Jarvis finds each product on walmart.com with web search, then sends one
link that adds them all (with quantities) to your Walmart cart when you tap it; choose pickup and pay
there. Walmart doesn't document this link, so if one ever opens an empty cart, tell Jarvis and it
will send the product links instead.

Other stores (Target, Costco, Safeway...) have no way for outside apps to fill a cart.
