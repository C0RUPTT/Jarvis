"""Calendar feeds: copy events from an iCal link (e.g. work shifts that HotSchedules syncs to Google
Calendar, via that calendar's "secret address in iCal format") into the user's Apple Calendar.

Every hour (and right after a feed is added) each feed is fetched and the next FUTURE_DAYS of events
are mirrored into one iCloud calendar (default "Work", created if missing): new events are added,
changed ones replaced, and ones that disappear from the feed (cancelled shifts) removed. Only events
Jarvis created are ever touched: each gets a UID derived from the feed, recorded in calfeeds.json.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PAST_DAYS = 1
FUTURE_DAYS = 60
EVERY_SECONDS = 3600
MAX_FEED_BYTES = 5_000_000

_lock = threading.Lock()


class FeedError(Exception):
    pass


# ---------- stored feeds ----------

def _file(data_dir: Path) -> Path:
    return Path(data_dir) / "calfeeds.json"


def load(data_dir: Path) -> list[dict]:
    try:
        return json.loads(_file(data_dir).read_text()).get("feeds", [])
    except (OSError, ValueError, AttributeError):
        return []


def save(data_dir: Path, feeds: list[dict]) -> None:
    path = _file(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"feeds": feeds}, indent=1))
    tmp.chmod(0o600)   # the feed links are secret
    tmp.replace(path)


def normalize_url(url: str) -> str:
    url = (url or "").strip().strip("<>\"'")
    if url.lower().startswith("webcal://"):
        url = "https://" + url[9:]
    if not url.lower().startswith(("https://", "http://")):
        raise FeedError("That doesn't look like a calendar link (it should start with https:// or webcal://).")
    return url


# ---------- reading a feed ----------

def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Jarvis calendar sync", "Accept": "text/calendar"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read(MAX_FEED_BYTES + 1)
    except urllib.error.HTTPError as e:
        raise FeedError(f"The calendar link answered {e.code}" + (
            " (Google says the link is wrong or was reset: copy the secret address again)"
            if e.code in (401, 403, 404) else "") + ".") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise FeedError(f"Couldn't reach the calendar link ({e}).") from e
    if len(data) > MAX_FEED_BYTES:
        raise FeedError("That calendar is too big to copy.")
    if b"BEGIN:VCALENDAR" not in data[:2000]:
        raise FeedError("That link isn't an iCal calendar. In Google Calendar use 'Secret address in iCal "
                        "format' (it ends in basic.ics), not the public or embed link.")
    return data


def _as_dt(v):
    if isinstance(v, datetime):
        return v if v.tzinfo else v.astimezone()
    return v   # a date: all-day


def occurrences(data: bytes, now: datetime | None = None) -> dict[str, dict]:
    """{key: event} for events from PAST_DAYS ago to FUTURE_DAYS ahead, recurring ones expanded."""
    import icalendar
    import recurring_ical_events

    now = now or datetime.now(timezone.utc)
    cal = icalendar.Calendar.from_ical(data)
    start, end = now - timedelta(days=PAST_DAYS), now + timedelta(days=FUTURE_DAYS)
    found = []
    for ev in recurring_ical_events.of(cal).between(start, end):
        if str(ev.get("status", "")).upper() == "CANCELLED":
            continue
        dtstart = _as_dt(ev.decoded("dtstart"))
        dtend = _as_dt(ev.decoded("dtend")) if ev.get("dtend") else None
        if dtend is None:
            dtend = dtstart + (timedelta(days=1) if not isinstance(dtstart, datetime) else timedelta(hours=1))
        fields = {"summary": clean_title(str(ev.get("summary", "") or "")), "dtstart": dtstart, "dtend": dtend,
                  "location": str(ev.get("location", "") or ""), "description": str(ev.get("description", "") or "")}
        found.append((str(ev.get("uid", "")), fields))
    # A one-off event is known by its UID, so a moved shift is "changed", not removed + added. Repeats
    # of a recurring event share a UID, so those are told apart by their start time.
    counts: dict[str, int] = {}
    for uid, _ in found:
        counts[uid] = counts.get(uid, 0) + 1
    return {(uid if uid and counts[uid] == 1 else f"{uid}|{f['dtstart'].isoformat()}"): f for uid, f in found}


TITLE_VERSION = 2   # bump when clean_title changes: the next sync quietly re-titles everything
_APP_PREFIX = re.compile(r"^\s*(?:hot\s*schedules|hs)\b\s*[:\-–—|/·•]*\s*", re.I)
_SEP = re.compile(r"\s*[\-–—:|/·•]\s*")


def clean_title(title: str) -> str:
    """Tidy shift titles from scheduling apps: drop a leading "HotSchedules" and repeated parts,
    e.g. "HotSchedules: Server - Server" -> "Server", "HotSchedules Server Server" -> "Server"."""
    t = _APP_PREFIX.sub("", title.strip())
    parts = [p for p in _SEP.split(t) if p]
    kept: list[str] = []
    for p in parts:
        if not kept or p.lower() != kept[-1].lower():
            kept.append(p)
    if len(kept) < len(parts):   # only rewrite separators when something repeated
        t = " - ".join(kept)
    words = t.split()
    t = " ".join(w for i, w in enumerate(words) if i == 0 or w.lower() != words[i - 1].lower())
    return t or "Shift"


def _fingerprint(f: dict) -> str:
    raw = "|".join([f["summary"], f["dtstart"].isoformat(), f["dtend"].isoformat(), f["location"], f["description"]])
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _uid(feed_id: str, key: str) -> str:
    return "jarvis-feed-" + hashlib.sha1(f"{feed_id}|{key}".encode()).hexdigest()[:24] + "@jarvis"


def _ics(uid: str, f: dict) -> str:
    import icalendar

    cal = icalendar.Calendar()
    cal.add("prodid", "-//Jarvis//calendar feed//EN")
    cal.add("version", "2.0")
    ev = icalendar.Event()
    ev.add("uid", uid)
    ev.add("dtstamp", datetime.now(timezone.utc))
    ev.add("summary", f["summary"])
    ev.add("dtstart", f["dtstart"])
    ev.add("dtend", f["dtend"])
    if f["location"]:
        ev.add("location", f["location"])
    if f["description"]:
        ev.add("description", f["description"][:2000])
    cal.add_component(ev)
    return cal.to_ical().decode()


# ---------- Apple Calendar side (small, so tests can stand in for iCloud) ----------

class ICloud:
    def __init__(self):
        from .tools.calendar import _calendars

        self._calendars = _calendars

    def calendar(self, name: str):
        for c in self._calendars():
            if (c.name or "").lower() == name.lower():
                return c
        from .tools import calendar as calmod

        # Make it (a separate calendar keeps synced shifts apart and easy to hide).
        try:
            principal = self._calendars()[0].client.principal()
            cal = principal.make_calendar(name=name)
            calmod._cache.pop("calendars", None)
            return cal
        except Exception:  # noqa: BLE001 - can't make calendars: use the main one instead
            return self._calendars()[0]

    def put(self, cal, uid: str, ics: str) -> None:
        cal.save_event(ics)

    def delete(self, cal, uid: str) -> None:
        try:
            cal.event_by_uid(uid).delete()
        except Exception as e:  # noqa: BLE001 - already gone is fine
            if "NotFound" not in type(e).__name__ and "404" not in str(e):
                raise


# ---------- syncing ----------

def _when(f: dict) -> str:
    s, e = f["dtstart"], f["dtend"]
    if not isinstance(s, datetime):
        return f"{s:%a %b %d} (all day)"

    def t(d):
        return d.astimezone().strftime("%-I:%M%p").replace(":00", "").lower()

    return f"{s.astimezone():%a %b %d} {t(s)}-{t(e)}"


def sync_feed(feed: dict, apple, now: datetime | None = None) -> dict:
    """Mirror one feed. Updates feed['events'] in place; returns {added, changed, removed, notes}."""
    now = now or datetime.now(timezone.utc)
    events = occurrences(fetch(feed["url"]), now)
    cal = apple.calendar(feed.get("calendar") or "Work")
    known: dict = feed.setdefault("events", {})
    report = {"added": [], "changed": [], "removed": []}
    for key, f in events.items():
        uid, fp = _uid(feed["id"], key), _fingerprint(f)
        old = known.get(key)
        if old and old["fp"] == fp:
            continue
        apple.put(cal, uid, _ics(uid, f))   # same UID: replaces the old copy
        known[key] = {"uid": uid, "fp": fp, "start": f["dtstart"].isoformat()}
        report["changed" if old else "added"].append(f"{f['summary']} {_when(f)}")
    cutoff = now - timedelta(days=PAST_DAYS)
    for key in [k for k in known if k not in events]:
        start = known[key].get("start", "")
        try:
            s = datetime.fromisoformat(start)
            s = s if isinstance(s, datetime) and s.tzinfo else datetime.combine(date.fromisoformat(start[:10]), datetime.min.time(), timezone.utc)
        except ValueError:
            s = now
        if s >= cutoff:   # cancelled or moved: remove our copy
            apple.delete(cal, known[key]["uid"])
            report["removed"].append(start[:16].replace("T", " "))
        known.pop(key)    # past events just stop being tracked (they stay in the calendar)
    return report


def sync_all(data_dir: Path, apple=None, announce=None, now: datetime | None = None, only: str = "") -> list[str]:
    """Sync every feed (or one by name). Returns one summary line per feed."""
    with _lock:
        feeds = load(data_dir)
        lines = []
        for feed in feeds:
            if only and feed["name"].lower() != only.lower():
                continue
            # first sync, or titles tidied differently since last time: update quietly, no message
            first = not feed.get("last_sync") or feed.get("title_version") != TITLE_VERSION
            try:
                apple = apple or ICloud()
                r = sync_feed(feed, apple, now)
                feed.update(last_sync=time.time(), last_error="", title_version=TITLE_VERSION)
                n = len(feed.get("events", {}))
                bits = [f"{len(r[k])} {k}" for k in ("added", "changed", "removed") if r[k]]
                lines.append(f"{feed['name']}: " + (", ".join(bits) if bits else "no changes")
                             + f" ({n} upcoming in the '{feed.get('calendar') or 'Work'}' calendar).")
                if announce and not first and (r["added"] or r["changed"] or r["removed"]):
                    msg = [f"{feed['name']} schedule changed:"]
                    msg += [f"+ {x}" for x in r["added"][:6]] + [f"~ {x}" for x in r["changed"][:6]]
                    msg += [f"− removed {x}" for x in r["removed"][:6]]
                    announce("\n".join(msg))
            except Exception as e:  # noqa: BLE001 - one bad feed shouldn't stop the rest
                feed["last_error"] = str(e)[:300]
                lines.append(f"{feed['name']}: couldn't sync ({e}).")
        save(data_dir, feeds)
        return lines


def add_feed(data_dir: Path, url: str, name: str = "Work", calendar: str = "") -> dict:
    url = normalize_url(url)
    fetch(url)   # check it's a real iCal link before saving
    with _lock:
        feeds = [f for f in load(data_dir) if f["name"].lower() != name.lower()]
        feed = {"id": hashlib.sha1(url.encode()).hexdigest()[:12], "name": name, "url": url,
                "calendar": calendar or name, "events": {}, "added": time.time()}
        feeds.append(feed)
        save(data_dir, feeds)
    return feed


def remove_feed(data_dir: Path, name: str, apple=None, delete_events: bool = True) -> str:
    with _lock:
        feeds = load(data_dir)
        feed = next((f for f in feeds if f["name"].lower() == name.lower()), None)
        if not feed:
            return f"No calendar feed called {name!r}."
        removed = 0
        if delete_events and feed.get("events"):
            apple = apple or ICloud()
            cal = apple.calendar(feed.get("calendar") or "Work")
            now = datetime.now(timezone.utc)
            for ev in feed["events"].values():
                try:
                    if datetime.fromisoformat(ev["start"]).astimezone() >= now:
                        apple.delete(cal, ev["uid"])
                        removed += 1
                except ValueError:
                    continue
        save(data_dir, [f for f in feeds if f is not feed])
    return f"Stopped syncing {feed['name']}" + (f" and removed its {removed} upcoming events." if removed else ".")


def start(config, announce) -> None:
    """Sync all feeds every hour in the background."""
    def loop():
        time.sleep(90)   # let the server settle first
        while True:
            if load(config.data_dir):
                sync_all(config.data_dir, announce=announce)
            time.sleep(EVERY_SECONDS)

    threading.Thread(target=loop, daemon=True, name="jarvis-calfeeds").start()
