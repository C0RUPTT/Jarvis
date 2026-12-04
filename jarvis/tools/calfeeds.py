"""Calendar feeds: keep an iCal link (e.g. work shifts from HotSchedules via Google Calendar) copied
into the user's Apple Calendar, hourly (see calfeeds.py)."""

from __future__ import annotations

from . import tool


@tool(
    "add_calendar_feed",
    "Start copying a calendar link into the user's Apple Calendar, checked every hour: new events "
    "added, changed ones updated, cancelled ones removed. Use when the user gives an iCal / webcal / "
    "Google 'secret address in iCal format' link (e.g. their HotSchedules work shifts). name is what "
    "it's called and the Apple calendar it goes into (default 'Work', created if missing).",
    {"url": {"type": "string"}, "name": {"type": "string", "description": "Default 'Work'"}},
    ["url"],
)
def add_calendar_feed(ctx, url: str, name: str = "Work"):
    from .. import calfeeds

    try:
        feed = calfeeds.add_feed(ctx.config.data_dir, url, name or "Work")
    except calfeeds.FeedError as e:
        return str(e)
    lines = calfeeds.sync_all(ctx.config.data_dir, only=feed["name"])
    return ("Saved. " + " ".join(lines) + " It checks again every hour and tells the user when the "
            "schedule changes. (Never repeat the link back: it's private.)")


@tool("list_calendar_feeds", "List the calendar links being copied into Apple Calendar, with when each last synced.")
def list_calendar_feeds(ctx):
    import time

    from .. import calfeeds

    feeds = calfeeds.load(ctx.config.data_dir)
    if not feeds:
        return "No calendar feeds yet."
    out = []
    for f in feeds:
        ago = f"{int((time.time() - f['last_sync']) / 60)} min ago" if f.get("last_sync") else "not yet"
        out.append(f"- {f['name']} → '{f.get('calendar') or 'Work'}' calendar, {len(f.get('events', {}))} "
                   f"upcoming, synced {ago}" + (f", last problem: {f['last_error']}" if f.get("last_error") else ""))
    return "\n".join(out)


@tool("sync_calendar_feeds", "Check the calendar feeds right now (e.g. 'did my new schedule come through?').",
      {"name": {"type": "string", "description": "One feed; default all"}})
def sync_calendar_feeds(ctx, name: str = ""):
    from .. import calfeeds

    lines = calfeeds.sync_all(ctx.config.data_dir, only=name or "")
    return "\n".join(lines) if lines else "No calendar feeds yet."


@tool("remove_calendar_feed", "Stop copying a calendar feed; its upcoming events are removed from Apple Calendar "
      "unless keep_events is true.",
      {"name": {"type": "string"}, "keep_events": {"type": "boolean"}}, ["name"])
def remove_calendar_feed(ctx, name: str, keep_events: bool = False):
    from .. import calfeeds

    return calfeeds.remove_feed(ctx.config.data_dir, name, delete_events=not keep_events)
