"""Seeing and showing: look at a photo or video the user attached in the app, and put pictures and
videos on the HUD's holographic screen (see media.py)."""

from __future__ import annotations

import time

from . import tool


@tool(
    "look_at_attachment",
    "See the photo or video the user attached in the Jarvis app (the camera button). Use it whenever "
    "they show you something or ask about 'this', 'that photo', 'my video'. Videos come as still frames "
    "plus a transcript of their sound.",
)
def look_at_attachment(ctx):
    from .. import media

    item = media.latest_attachment()
    if not item or time.time() - item["created"] > media.KEEP_HOURS * 3600:
        return "The user hasn't attached anything recently. Ask them to tap the camera button in the app."
    return media.look(item)


@tool(
    "show_on_screen",
    "Show the user a picture or video on the holographic screen of the Jarvis app (the HUD), like a "
    "chat assistant showing an image. Use it when they ask to see something ('show me the Eiffel Tower', "
    "'what does a pangolin look like', 'show me a video of...') or when a picture helps. Give ONE of: "
    "query (a thing to find a picture of, e.g. 'Eiffel Tower'; found on Wikipedia), url (a direct image "
    "or video link, or a YouTube link found with web search), or path (a picture or video on this "
    "server, e.g. a chart a job made). Then say a few words about it; don't describe the whole picture.",
    {
        "query": {"type": "string", "description": "What to find a picture of"},
        "url": {"type": "string", "description": "Direct image/video URL or a YouTube link"},
        "path": {"type": "string", "description": "A picture or video file on this server"},
        "caption": {"type": "string", "description": "Short title shown with it"},
    },
)
def show_on_screen(ctx, query: str = "", url: str = "", path: str = "", caption: str = ""):
    from .. import media

    link = ""
    if path:
        try:
            item = media.share_file(path)
        except ValueError as e:
            return str(e)
        kind, src = item["kind"], f"/api/media/{item['id']}"
    else:
        if not url and query:
            url, link = media.find_image(query)
            if not url:
                return (f"I couldn't find a picture of {query!r} on Wikipedia. Search the web for a direct "
                        "image link (ending in .jpg/.png/.webp) and call show_on_screen with url.")
        if not url:
            return "Give a query, url or path."
        kind = media.kind_of_url(url) or "image"
        src = url
    shown = media.show(kind, src, caption or query or "", link=link)
    # Nobody looking at the HUD right now: send the link to the phone too, so it isn't missed.
    seen_recently = time.time() - media.hud_seen < 20
    announcer = ctx.extras.get("announcer")
    if not seen_recently and announcer and shown["link"]:
        announcer.push(f"📺 {shown['caption'] or 'Jarvis wants to show you this'}\n{shown['link']}", silent=True)
    where = "on the HUD" if seen_recently else "on the HUD (the app isn't open, so the link went to the phone too)"
    return f"Showing {kind} {where}: {caption or query or src}."
