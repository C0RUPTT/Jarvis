"""Delivers things Jarvis says on its own (job results, timers, reminders, phone actions) to
wherever you are: Telegram (main), the phone web app if it's open, ntfy (fallback), and/or the
laptop speakers. Quiet mode sends silently; hold mode keeps everything for later."""

from __future__ import annotations

import itertools
import json
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable

MODES = ("normal", "quiet", "hold")


class Announcer:
    def __init__(self, ntfy_topic: str = "", speak: Callable[[str], None] | None = None,
                 state_file: Path | None = None, quiet_start: str = ""):
        self.ntfy_topic = ntfy_topic
        self.speak = speak
        self.telegram = None             # set by the runtime when Telegram is configured
        self.mode = "normal"
        self.night = False               # in night mode: hold everything until the user wakes up
        self.quiet_start = quiet_start   # "HH:MM" when night mode starts, "" = never
        self._ids = itertools.count(1)
        self._events: list[dict] = []
        self._held: list[str] = []
        self._lock = threading.Lock()
        self._web_pending: dict = {}   # said-by-the-web-app checks (see _check_spoken)
        self._state_file = state_file
        self._load()
        if quiet_start:
            threading.Thread(target=self._night_watch, daemon=True, name="jarvis-night").start()

    # -- what tools and jobs call ------------------------------------------------

    def announce(self, text: str, urgent: bool = False, quiet: bool = False, reply: bool = False,
                 full: str | None = None, talk: str = "") -> None:
        """Say something unprompted, e.g. a timer going off or a job finishing.
        reply=True: the answer to something the user just asked, so it's never held (only made
        silent at night or in quiet/hold mode).
        full: the complete text when `text` is a short spoken version: it follows as a second,
        silent message, so nothing is ever cut off.
        talk: the web-app request this answers, so the app never says it twice (see server.py)."""
        if full:
            self._announce(text, urgent, quiet, reply, talk)
            self.push_full(full)
            return
        self._announce(text, urgent, quiet, reply, talk)

    def push_full(self, full: str) -> None:
        """The complete text, silently (it's for reading, not for interrupting)."""
        self.push("Full version:\n\n" + full, silent=True)

    def _announce(self, text: str, urgent: bool = False, quiet: bool = False, reply: bool = False,
                  talk: str = "") -> None:
        if reply and not urgent:
            silent = quiet or self.night or self.mode != "normal"
            self._add({"type": "say", "text": text, "silent": silent, **({"talk": talk} if talk else {})})
            self.push(text, silent=silent)
            return
        if (self.mode == "hold" or self.night) and not urgent:
            with self._lock:
                self._held.append(f"[{datetime.now():%H:%M}] {text}")
            self._save()
            return
        silent = (quiet or self.mode == "quiet") and not urgent
        self._add({"type": "say", "text": text, "silent": silent})
        web_says_it = time.time() < self.web_talking_until   # the web app will speak it right now
        self.push(text, silent=silent or web_says_it)
        if web_says_it and not silent:
            self._check_spoken(text)
        if not silent and not web_says_it:   # spoken alert by text message, if set up (see sms.py)
            from . import sms

            sms.send_async(text)
        if self.speak and not silent:
            self.speak(text)

    # -- phone actions ------------------------------------------------------------
    # While a Siri request is being answered, actions are captured and returned to the Shortcut,
    # which performs them on the phone itself. Otherwise they go out as Telegram links/messages.
    _capture: list | None = None

    def begin_capture(self) -> None:
        self._capture = []

    def end_capture(self) -> list[dict]:
        captured, self._capture = self._capture or [], None
        return captured

    def open_on_phone(self, url: str, label: str) -> None:
        """Ask the phone to open a link or app (maps, music, phone call, a Shortcut...)."""
        if self._capture is not None:
            self._capture.append({"type": "open", "url": url, "text": label})
            return
        self._add({"type": "open", "url": url, "text": label})
        self._last_open = {"url": url, "text": label, "time": time.time()}
        self.push(f"{label}\n{url}")

    _last_open: dict | None = None

    def take_recent_open(self, max_age: float = 120) -> str:
        """A link that came from a late answer (so it only went to Telegram); open it on the next
        Siri turn if it's recent."""
        item, self._last_open = self._last_open, None
        if item and time.time() - item["time"] <= max_age:
            return item["url"]
        return ""

    def phone_action(self, kind: str, fallback: str, **data) -> bool:
        """A native phone action (timer, alarm). Returns False if no Siri request can take it,
        in which case the caller should use its fallback."""
        if self._capture is not None:
            self._capture.append({"type": kind, **data})
            return True
        return False

    _recent_pushes: dict = {}
    web_talking_until: float = 0.0
    _web_pending: dict = {}   # the web app is in a voice conversation until then
    _unread: list = []   # notifications sent to the phone but not yet read out (for "read my notifications")

    def take_unread(self, max_age_hours: float = 24) -> list[str]:
        """Notifications Jarvis sent that you haven't had read to you yet; marks them read."""
        cutoff = time.time() - max_age_hours * 3600
        with self._lock:
            items, self._unread = [i for i in self._unread if i[0] >= cutoff], []
        items = _drop_repeats(items)
        return [f"At {datetime.fromtimestamp(t):%I:%M %p}".replace("At 0", "At ") + f": {text}" for t, text in items]

    def _check_spoken(self, text: str) -> None:
        """The web app should say this out loud now (its Telegram copy went out silently). If it
        doesn't confirm within 25 s (it went to standby or the background, or the phone locked),
        send it again with sound, so a finished job is never missed."""
        import threading

        key = " ".join(text.lower().split())
        with self._lock:
            self._web_pending[key] = time.time()

        def check():
            with self._lock:
                missed = self._web_pending.pop(key, None) is not None
            if missed:
                print(f"[notify] the web app didn't say it; sending with sound: {text[:60]!r}")
                self.push(f"In case you missed it: {text}", silent=False)
        threading.Timer(25, check).start()

    def mark_read(self, text: str) -> None:
        """The web app has just said this out loud."""
        from .clock import exact_times

        with self._lock:
            for t in (text, exact_times(text)):
                self._web_pending.pop(" ".join(t.lower().split()), None)
            fixed = exact_times(text)
            self._unread = [i for i in self._unread if i[1] not in (text, fixed)]

    def push(self, text: str, silent: bool = False, title: str = "Jarvis") -> bool:
        """Send a notification to the phone. Returns False if no channel is set up."""
        from .clock import exact_times

        text = exact_times(text)
        # Guard: the same notification again within two minutes is a repeat, not news.
        key = " ".join(text.lower().split())
        now = time.time()
        with self._lock:
            self._recent_pushes = {k: t for k, t in self._recent_pushes.items() if now - t < 120}
            if key in self._recent_pushes:
                print(f"[notify] skipped a repeat: {text[:60]!r}")
                return True
            self._recent_pushes[key] = now
        with self._lock:
            self._unread = (self._unread + [(time.time(), text)])[-20:]
        if self.telegram is not None:
            return self.telegram.send(text, silent=silent)
        if self.ntfy_topic:
            headers = {"Title": title, **({"Priority": "low"} if silent else {})}
            req = urllib.request.Request(f"https://ntfy.sh/{self.ntfy_topic}", data=text.encode(),
                                         method="POST", headers=headers)
            try:
                urllib.request.urlopen(req, timeout=10).close()
                return True
            except OSError as e:
                print(f"[ntfy] push failed: {e}")
        return False

    # -- delivery modes -------------------------------------------------------------

    def set_mode(self, mode: str) -> str:
        if mode not in MODES:
            return f"Unknown mode {mode}; use one of {', '.join(MODES)}."
        self.mode = mode
        self._save()
        return f"Delivery mode is now {mode}."

    def take_held(self) -> list[str]:
        """Everything kept while in hold mode (or that the user hasn't heard yet), then cleared."""
        with self._lock:
            held, self._held = self._held, []
        self._save()
        return held

    def peek_held(self) -> int:
        return len(self._held)

    # -- night mode (quiet hours) -------------------------------------------------

    def start_night(self) -> None:
        self.night = True
        self._save()

    def wake(self) -> bool:
        """The user is up (alarm stopped, Sleep Focus off, or they talked to Jarvis).
        Returns True if night mode was on."""
        was_night, self.night = self.night, False
        if was_night:
            self._save()
        return was_night

    def _night_watch(self) -> None:
        last_day = None
        while True:
            now = datetime.now()
            if now.strftime("%H:%M") == self.quiet_start and last_day != now.date():
                last_day = now.date()
                self.start_night()
            time.sleep(20)

    # -- persistence (so held items survive a restart) -------------------------------

    def _save(self) -> None:
        if self._state_file is None:
            return
        with self._lock:
            state = {"mode": self.mode, "night": self.night, "held": self._held}
        self._state_file.write_text(json.dumps(state, indent=1))

    def _load(self) -> None:
        if self._state_file is None or not self._state_file.exists():
            return
        try:
            state = json.loads(self._state_file.read_text())
            self.mode = state.get("mode", "normal")
            self.night = bool(state.get("night", False))
            self._held = list(state.get("held", []))
        except (json.JSONDecodeError, TypeError):
            pass

    # -- for the web app -------------------------------------------------------------

    def events_since(self, last_id: int) -> list[dict]:
        with self._lock:
            return [e for e in self._events if e["id"] > last_id]

    def _add(self, event: dict) -> None:
        with self._lock:
            event = {"id": next(self._ids), "time": time.time(), **event}
            self._events = (self._events + [event])[-50:]


def _drop_repeats(items: list) -> list:
    """Keep only the latest of near-identical notifications (e.g. two answers to the same question
    asked twice), so reading them out doesn't repeat itself."""
    import difflib

    kept: list = []
    for t, text in reversed(items):
        if not any(difflib.SequenceMatcher(None, text[:300], k[1][:300]).ratio() > 0.55 for k in kept):
            kept.append((t, text))
    return list(reversed(kept))
