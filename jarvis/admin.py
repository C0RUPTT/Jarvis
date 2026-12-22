"""Server admin from Telegram, so you never need the terminal:

    /status   health: memory, disk, uptime, Claude login, jobs, version
    /groq     fast speech recognition for voice (free key from console.groq.com)
    /stats    how fast Jarvis answers (Siri, web app, Telegram) and Claude usage
    /update   pull the latest Jarvis code, install packages, restart
    /restart  restart Jarvis (systemd brings it straight back)
    /logs     the last lines of Jarvis's log
    /emailhelp  spoken alerts through the Mail app (steps); /emailsetup to connect
    /place    save a named place: /place Sam = 12 Oak St  (/places lists them)
    /announcetest  test Siri reading Jarvis messages in your AirPods (lock the phone)
    /obsidian  Obsidian notes by voice: status, or the one-time setup
    /voice    hear Jarvis voice samples and pick one (/voice 4)
    /callsetup  how to let Jarvis call your contacts by name
    /locationsetup  how to let Jarvis use your location for route questions
    /siri     timeline of recent Siri conversations (where one went wrong)
    /shortcut the exact links to paste into the iPhone Shortcuts
    /timezone set your time zone, e.g. /timezone America/New_York
    /city     your city for the morning weather, e.g. /city Dallas
    /voicechime  a clip of Jarvis's voice to use as this chat's notification sound
    /backup   back up memory, reminders and projects to your private GitHub now (also nightly)
    /restore  bring a backup back onto a new server
    /notifysetup  how Claude Code tells Jarvis it's done; /notifycheck shows if that's working
    /github <key> connect your GitHub so Jarvis can work on your projects
    /textsetup    spoken alerts by text message (see docs/SPOKEN_TEXTS.md); /texttest, /textalt, /textoff
    /help     list of commands
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _run(cmd: list[str], timeout: int = 300) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def _restart_soon(delay: float = 2.0) -> None:
    """Exit so systemd (Restart=always) starts a fresh Jarvis. Delay lets the reply go out first."""
    threading.Timer(delay, lambda: os._exit(0)).start()


def delivery_state(brain) -> str:
    """How Jarvis is sending notifications right now (silent ones aren't read aloud in AirPods)."""
    rt = getattr(brain, "_runtime", None)
    a = getattr(rt, "announcer", None)
    if a is None:
        return "Notifications: unknown"
    if a.night:
        how = "NIGHT MODE: held until you talk to Jarvis in the morning (only urgent ones get through)"
    elif a.mode == "hold":
        how = "HOLD mode: kept for later (say 'back to normal')"
    elif a.mode == "quiet":
        how = "QUIET mode: sent silently, so Siri won't read them (say 'back to normal')"
    else:
        how = "normal (with sound)"
    if time.time() < getattr(a, "web_talking_until", 0):
        how += "; the web app is open, so it speaks them and Telegram gets a silent copy"
    return f"Notifications: {how}"


def status(config, jobs, brain=None) -> str:
    lines = [delivery_state(brain)]
    try:
        import psutil

        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        du = psutil.disk_usage(str(Path.home()))
        up = (time.time() - psutil.boot_time()) / 3600
        lines += [
            f"Memory: {vm.used / 1e9:.2f} of {vm.total / 1e9:.1f} GB used, swap {sw.used / 1e9:.2f} GB",
            f"Disk: {du.free / 1e9:.0f} GB free",
            f"Server up {up:.0f} h",
        ]
    except ImportError:
        pass
    claude = shutil.which("claude")
    if claude:
        _, out = _run([claude, "auth", "status"], timeout=30)
        lines.append("Claude login: " + ("OK" if '"loggedIn": true' in out else "NOT logged in. Ask me how to fix it"))
    connectors = getattr(brain, "connectors", None)
    if connectors is not None:
        lines.append("Connected apps: " + (", ".join(connectors) if connectors else
                                           "none yet (ask me anything once, then check again)"))
    if jobs is not None:
        active = [j for j in jobs.jobs.values() if j.status in {"running", "queued"}]
        lines.append(f"Jobs: {len(active)} active, {len(jobs.jobs)} total")
    _, rev = _run(["git", "log", "-1", "--format=%h %cr"], timeout=10)
    lines.append(f"Version: {rev}")
    return "Jarvis status\n" + "\n".join(lines)


def _head() -> str:
    return _run(["git", "rev-parse", "HEAD"], timeout=10)[1].strip()


FAILED_FILE = Path.home() / ".jarvis" / "failed-update"
UPDATE_NOTE = Path.home() / ".jarvis" / "just-updated"   # written before restarting; read after


PENDING_FILE = Path.home() / ".jarvis" / "update-verify.json"   # an update waiting to prove it starts
ROLLBACK_NOTE = Path.home() / ".jarvis" / "rolled-back"
HEALTHY_AFTER = 90     # seconds a new version must stay up before the update counts as done
MAX_BOOTS = 3          # starts of a new version that never got healthy before rolling back


def boot_check() -> None:
    """Very early at every start. If the last update keeps failing to come up (systemd restarting it
    again and again before it was confirmed healthy), go back to the previous version."""
    import json

    try:
        pending = json.loads(PENDING_FILE.read_text())
    except (OSError, ValueError):
        return
    pending["boots"] = int(pending.get("boots", 0)) + 1
    head = _head()
    if head != pending.get("after"):          # someone moved the code by hand: nothing to verify
        PENDING_FILE.unlink(missing_ok=True)
        return
    if pending["boots"] <= MAX_BOOTS:
        try:
            PENDING_FILE.write_text(json.dumps(pending))
        except OSError:
            pass
        return
    # The new version can't stay up: roll back and restart into the old one.
    _run(["git", "reset", "--hard", pending["before"]], timeout=30)
    try:
        FAILED_FILE.parent.mkdir(parents=True, exist_ok=True)
        FAILED_FILE.write_text(pending["after"])
        ROLLBACK_NOTE.write_text("The latest update didn't start up properly, so I went back to the previous "
                                 "version. Nothing for you to do; the fix will need another look.")
    except OSError:
        pass
    PENDING_FILE.unlink(missing_ok=True)
    UPDATE_NOTE.unlink(missing_ok=True)
    print("[update] the new version failed to start; rolled back")
    os._exit(0)


def report_update(announce, after_healthy=None) -> None:
    """After restarting from an update: once this version has stayed up for a bit (verified), tell
    the user it's done and what's new, then run any follow-up steps the update asked for."""
    if ROLLBACK_NOTE.exists():
        note = ROLLBACK_NOTE.read_text().strip()
        ROLLBACK_NOTE.unlink(missing_ok=True)
        announce(note)
    if not UPDATE_NOTE.exists() and not PENDING_FILE.exists():
        # Not started by an update, but the code may still be new (the fix script, or a pull by hand):
        # run any follow-up steps it hasn't run yet (each runs once), after a quiet minute or so.
        if after_healthy:
            def later():
                try:
                    after_healthy()
                except Exception as e:  # noqa: BLE001
                    print(f"[update] follow-up steps failed: {e}")
            t = threading.Timer(HEALTHY_AFTER, later)
            t.daemon = True
            t.start()
        return

    def confirm():
        if PENDING_FILE.exists():
            PENDING_FILE.unlink(missing_ok=True)   # stayed up: the update is verified
        changes = UPDATE_NOTE.read_text().strip() if UPDATE_NOTE.exists() else ""
        UPDATE_NOTE.unlink(missing_ok=True)
        announce("I've installed the latest changes and I'm back up and running, sir."
                 + (f" What's new:\n{changes[:1500]}" if changes else ""))
        if after_healthy:
            try:
                after_healthy()
            except Exception as e:  # noqa: BLE001
                print(f"[update] follow-up steps failed: {e}")

    threading.Timer(HEALTHY_AFTER if PENDING_FILE.exists() else 0, confirm).start()


AFTER_UPDATE_FILE = ROOT / "after_update.json"


def run_followups(data_dir: Path, commands: dict, send) -> list[str]:
    """Follow-up steps an update asks for, run once each, automatically: after_update.json in the
    repo holds [{"id": "widgets-1", "command": "widgets", "arg": "", "note": "..."}]. A command's
    output goes to Telegram (it was meant for there). Returns the ids it ran."""
    import json

    try:
        steps = json.loads(AFTER_UPDATE_FILE.read_text())
    except (OSError, ValueError):
        return []
    done_file = Path(data_dir) / "after-update-done.json"
    try:
        done = set(json.loads(done_file.read_text()))
    except (OSError, ValueError):
        done = set()
    ran = []
    for step in steps if isinstance(steps, list) else []:
        sid, name = str(step.get("id") or ""), str(step.get("command") or "").lstrip("/").lower()
        if not sid or sid in done or name not in commands:
            continue
        done.add(sid)
        try:
            done_file.write_text(json.dumps(sorted(done)))
        except OSError:
            pass
        out = call_command(commands, name, str(step.get("arg") or ""))
        note = str(step.get("note") or "").strip()
        if out or note:
            send((note + "\n\n" if note else "") + (out or ""))
        ran.append(sid)
    return ran


def call_command(commands: dict, name: str, arg: str = "") -> str:
    """Run one Telegram /command's code and return its text (as Telegram would show it)."""
    import inspect

    func = commands[name]
    try:   # never retried on TypeError: that ran a command twice when it hit one of its own
        takes_arg = bool(inspect.signature(func).parameters)
    except (TypeError, ValueError):
        takes_arg = True
    out = func(arg) if (arg and takes_arg) else func()
    return "" if out is None else str(out)


def is_busy(rt) -> str:
    """Why a restart now would cut something off ('' = safe to restart)."""
    lock = getattr(getattr(rt, "brain", None), "lock", None)
    if lock is not None and lock.locked():
        return "answering you right now"
    now = time.time()
    if now - getattr(rt, "last_siri", 0) < 60:
        return "in a Siri conversation"
    # Not "the web app is open": it listens by itself and polls every few seconds, so while it sat
    # open on the phone every update was put off, and the phone kept showing the old app (Dec 2026).
    # A real exchange is the last answer within 90 s (or one being written: the lock above).
    recent = getattr(rt, "recent", None) or []
    if recent and now - recent[-1].get("time", 0) < 90:
        return "mid-conversation"
    queue = getattr(getattr(rt, "telegram", None), "_chat_queue", None)
    if queue is not None and queue.qsize():
        return "a Telegram message is waiting for an answer"
    # A job running on this server would be restarted from scratch by an update, so wait for it,
    # but not forever (a long research job kept every fix from installing for 8 hours). Cloud
    # jobs don't count: they keep running elsewhere and are watched again after the restart.
    jobs = rt.jobs.jobs.values() if getattr(rt, "jobs", None) is not None else []
    local = [j for j in jobs if j.status == "running" and not j.cloud_url]
    if any(now - (j.started or now) < 2 * 3600 for j in local):
        return "a background job is running on this server"
    return ""


_applying = threading.Lock()


def apply_when_ready(rt, why: str = "", wait_for_push_minutes: int = 20, restart_only: bool = False) -> bool:
    """Install new code (or just restart) by itself as soon as it's safe: waits for the push to
    arrive (up to wait_for_push_minutes), then for a moment when no conversation or job would be
    cut off, then updates with the usual checks and rollback. Returns False if one is already
    under way. The restarted Jarvis confirms it came back up and tells the user (report_update)."""
    if not _applying.acquire(blocking=False):
        return False

    def run():
        try:
            deadline = time.time() + wait_for_push_minutes * 60
            while not restart_only and not update_available():
                if time.time() > deadline:
                    print(f"[update] nothing new arrived after {why or 'the request'}; the regular check will pick it up")
                    return
                time.sleep(45)
            give_up = time.time() + 3 * 3600
            while is_busy(rt) and time.time() < give_up:
                time.sleep(15)
            time.sleep(3)   # let a just-sent reply leave first
            if restart_only:
                _restart_soon(1)
                return
            result = update()
            if result.startswith("Updated"):
                UPDATE_NOTE.parent.mkdir(parents=True, exist_ok=True)
                UPDATE_NOTE.write_text(result.split("What's new:", 1)[-1].strip())
            elif "rolled back" in result or result.startswith("Update failed"):
                rt.announcer.announce(result, reply=True)
                _diagnose(rt, f"update problem: {result[:300]}")
        except Exception as e:  # noqa: BLE001 - never let the updater take Jarvis down
            print(f"[update] {e}")
        finally:
            _applying.release()

    threading.Thread(target=run, daemon=True, name="jarvis-apply-update").start()
    return True


def _diagnose(rt, why: str) -> None:
    try:
        from . import diagnostics

        diagnostics.send_soon(getattr(rt, "config", None), why)
    except Exception as e:  # noqa: BLE001
        print(f"[diagnostics] {e}")


def _upstream() -> str:
    branch = _branch()
    ref = f"origin/{branch}" if branch and branch != "HEAD" else "@{u}"
    return _run(["git", "rev-parse", ref], timeout=10)[1].strip()


def update_available() -> bool:
    branch = _branch()
    code, _ = _run(["git", "fetch", "-q", "origin", branch] if branch and branch != "HEAD" else
                   ["git", "fetch", "-q", "origin"], timeout=60)
    if code != 0:
        return False
    target = f"origin/{branch}" if branch and branch != "HEAD" else "@{u}"
    code, out = _run(["git", "rev-list", "--count", f"HEAD..{target}"], timeout=10)
    if not (code == 0 and out.strip().isdigit() and int(out.strip()) > 0):
        return False
    # Don't retry a version that already failed its checks; wait for a newer one.
    return not (FAILED_FILE.exists() and FAILED_FILE.read_text().strip() == _upstream())


def _branch() -> str:
    _, out = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], timeout=10)
    return out.strip()


def _pull() -> tuple[int, str]:
    """Fetch this branch and fast-forward to it, by name. (A plain `git pull` depends on the branch's
    tracking settings, and failed with 'Cannot fast-forward to multiple branches' when those got
    doubled.) Also repairs the tracking setting."""
    branch = _branch()
    if not branch or branch == "HEAD":
        return _run(["git", "pull", "--ff-only"], timeout=120)
    _run(["git", "config", "--unset-all", f"branch.{branch}.merge"], timeout=10)
    _run(["git", "config", f"branch.{branch}.remote", "origin"], timeout=10)
    _run(["git", "config", f"branch.{branch}.merge", f"refs/heads/{branch}"], timeout=10)
    code, out = _run(["git", "fetch", "origin", branch], timeout=120)
    if code != 0:
        return code, out
    return _run(["git", "merge", "--ff-only", f"origin/{branch}"], timeout=60)


def update() -> str:
    """Pull the latest code, install packages, check it imports cleanly, then restart.
    If the new code is broken, roll back to the previous version and say so."""
    before = _head()
    code, out = _pull()
    if code != 0:
        return f"Update failed at git pull:\n{out[-800:]}"
    if "Already up to date" in out:
        return "Already up to date."
    _, changes = _run(["git", "log", "--format=- %s", f"{before}..HEAD"], timeout=10)
    reqs = ROOT / ("requirements-server.txt" if (ROOT / "requirements-server.txt").exists() else "requirements.txt")
    code, pip_out = _run([sys.executable, "-m", "pip", "install", "-q", "-r", str(reqs)], timeout=900)
    if code == 0:   # smoke test: the new code must at least import
        # (normally 2-3 s; generous, because a busy 1 GB server can be very slow)
        code, pip_out = _run([sys.executable, "-m", "jarvis.selftest"], timeout=480)
    if code != 0:
        try:
            FAILED_FILE.parent.mkdir(parents=True, exist_ok=True)
            FAILED_FILE.write_text(_head())
        except OSError:
            pass
        _run(["git", "reset", "--hard", before], timeout=30)
        return f"The update failed its checks, so I rolled back to the previous version.\n{pip_out[-600:]}"
    try:   # the restarted version must prove it stays up, or it's rolled back (boot_check)
        import json

        PENDING_FILE.parent.mkdir(parents=True, exist_ok=True)
        PENDING_FILE.write_text(json.dumps({"before": before, "after": _head(), "boots": 0, "at": time.time()}))
    except OSError:
        pass
    _restart_soon()
    return f"Updated. Restarting now; back in about 10 seconds.\nWhat's new:\n{changes[:1500]}"


def auto_update_loop(rt, every_minutes: int = 15) -> None:
    """Check for new code regularly and install it when Jarvis is idle."""
    def busy() -> bool:
        # Only avoid restarting mid-request (about 20 seconds offline). Otherwise updates install
        # right away. (apply_when_ready does the same immediately after Jarvis work finishes.)
        return bool(is_busy(rt)) or _applying.locked()

    busy_since = [0.0]

    def loop():
        time.sleep(120)   # let startup finish
        while True:
            try:
                waiting = update_available()
                is_busy_now = busy()
                busy_since[0] = (busy_since[0] or time.time()) if waiting and is_busy_now else 0.0
                # Busy for 3 hours straight with an update waiting: something is stuck, install anyway.
                stuck = busy_since[0] and time.time() - busy_since[0] > 3 * 3600 and not _applying.locked()
                if waiting and (not is_busy_now or stuck):
                    busy_since[0] = 0.0
                    result = update()
                    if result.startswith("Updated"):
                        UPDATE_NOTE.parent.mkdir(parents=True, exist_ok=True)
                        UPDATE_NOTE.write_text(result.split("What's new:", 1)[-1].strip())
                    elif "rolled back" in result or result.startswith("Update failed"):
                        rt.announcer.announce(result, reply=True)
                        _diagnose(rt, f"update problem: {result[:300]}")
            except Exception as e:  # noqa: BLE001 - never let the updater take Jarvis down
                print(f"[auto-update] {e}")
            # Mid-request: try again in a minute, so the update lands as soon as you pause.
            time.sleep(60 if busy() and update_available() else every_minutes * 60)

    threading.Thread(target=loop, daemon=True, name="jarvis-autoupdate").start()


def logs() -> str:
    for cmd in (["journalctl", "-u", "jarvis", "-n", "40", "--no-pager", "-o", "cat"],
                ["sudo", "-n", "journalctl", "-u", "jarvis", "-n", "40", "--no-pager", "-o", "cat"]):
        code, out = _run(cmd, timeout=20)
        if code == 0 and out:
            return out[-3500:]
    return "Couldn't read the log (no permission)."


_host_cache: list = []


def public_host() -> str:
    """This server's private Tailscale name (e.g. jarvis.tail1234.ts.net), cached."""
    if _host_cache:
        return _host_cache[0]
    import json

    tailscale = shutil.which("tailscale")
    if tailscale:
        _, out = _run([tailscale, "status", "--json"], timeout=15)
        try:
            _host_cache.append(json.loads(out)["Self"]["DNSName"].rstrip("."))
            return _host_cache[0]
        except (ValueError, KeyError):
            pass
    return ""


def shortcut(config, telegram=None) -> str:
    """The Siri Shortcut's links, token included. Each link is sent as its own message, so a long
    press, Copy gives exactly the link."""
    host = public_host() or "<your-server>.ts.net"
    base = f"https://{host}"
    links = [
        ("Main request (Get Contents of URL, Method POST, Request Body JSON, field text = Provided Input):",
         f"{base}/api/ask?format=siri&token={config.token}"),
        ("Waiting step (Get Contents of URL inside the waiting loop, Method POST):",
         f"{base}/api/wait?token={config.token}"),
        ("Wake-up automation (optional):", f"{base}/api/wake?token={config.token}"),
    ]
    if telegram is None:
        return "\n\n".join(f"{label}\n{url}" for label, url in links)
    for label, url in links:
        telegram.send(label)
        telegram.send(url)
    return ("Those are your Shortcut links: long-press a link message, then Copy. Full step-by-step "
            "Shortcut (one loop that waits for slow answers): docs/SIRI_SHORTCUT.md in the Jarvis repo.")


US_ZONES = {"eastern": "America/New_York", "central": "America/Chicago", "mountain": "America/Denver",
            "arizona": "America/Phoenix", "pacific": "America/Los_Angeles", "alaska": "America/Anchorage",
            "hawaii": "Pacific/Honolulu", "et": "America/New_York", "ct": "America/Chicago",
            "mt": "America/Denver", "pt": "America/Los_Angeles", "est": "America/New_York",
            "cst": "America/Chicago", "mst": "America/Denver", "pst": "America/Los_Angeles"}


def set_timezone(arg: str = "") -> str:
    from datetime import datetime

    from .config import apply_timezone

    if not arg:
        return (f"Current time zone: {os.environ.get('TZ') or 'server default (UTC)'}, "
                f"local time {datetime.now():%I:%M %p}.\nSet it with e.g. /timezone eastern, "
                "/timezone pacific, or /timezone Europe/London")
    name = US_ZONES.get(arg.lower().strip(), arg.strip())
    if not apply_timezone(name):
        return f"I don't know the time zone '{arg}'. Try eastern, central, mountain, pacific, or e.g. America/New_York."
    env = ROOT / ".env"
    lines = [l for l in (env.read_text().splitlines() if env.exists() else []) if not l.startswith("JARVIS_TIMEZONE=")]
    env.write_text("\n".join(lines + [f"JARVIS_TIMEZONE={name}"]) + "\n")
    _restart_soon()
    return f"Time zone set to {name} (it's {datetime.now():%I:%M %p} there). Restarting to apply it everywhere."


FUNNEL_PORT = 8443   # Funnel only on this port and only for /notify; the main Jarvis stays private


def notify_setup(config) -> str:
    """How Claude Code sessions tell Jarvis they're done: a secret ntfy.sh topic (nothing public on
    this server). The environment setup is done for you by Claude; this just shows the topic."""
    return (
        "Claude Code 'done' pings come through a private ntfy topic (no open ports on your server).\n\n"
        f"Topic: {config.notify_topic}\n"
        f"Claude Code sessions need: JARVIS_NOTIFY_URL=https://ntfy.sh/{config.notify_topic}\n\n"
        "Then say 'let me know when Claude Code is done'."
    )


def notify_check(config, rt=None) -> str:
    import time as _t

    from . import claude_sessions, notify_listener

    st = notify_listener.STATUS
    ago = lambda ts: f"{int(_t.time() - ts)}s ago" if ts else "never"  # noqa: E731
    lines = [
        f"Listening on: {st['topic'] or '(listener not started!)'}",
        f"Connected: {'yes, since ' + ago(st['connected_since']) if st['connected_since'] else 'NO'}",
        f"Pings received since start: {st['messages']} (last {ago(st['last_message'])})",
    ]
    if st["last_error"]:
        lines.append(f"Last error: {st['last_error']}")
    if rt is not None:
        lines.append(f"Announcements: {rt.claude_watch}")
    sessions = claude_sessions.load(config.data_dir)
    lines.append("Known sessions: " + (", ".join(f"{s['project']} ({s['id'][:16]}...)" for s in sessions[:6]) or "none"))
    return "\n".join(lines)


CHIME_TEXT = "Sir, I have an update for you."


def voice_chime(config, bot) -> str:
    """Send a short clip of Jarvis's voice, to be saved as the Jarvis chat's notification sound."""
    from .voice.tts import synthesize_mp3

    if bot is None:
        return "Telegram isn't connected."
    audio = synthesize_mp3(CHIME_TEXT, config.online_voice or "en-GB-RyanNeural")
    if not audio:
        return "I couldn't make the voice clip right now (the voice service didn't answer). Try again shortly."
    if len(audio) > 300_000:
        return "The clip came out too large for a Telegram notification sound."
    bot.send_audio_file(audio, "Jarvis update.mp3",
                        caption="Long-press this, tap 'Save for Notifications'. Then: chat name at the top "
                                "> Notifications > Sound > Jarvis update.")
    return ("Sent. To make it the Jarvis chat's sound: long-press the audio above > Save for Notifications, "
            "then tap my name at the top > Notifications (or the bell) > Sound > choose 'Jarvis update'.")


def set_env_value(key: str, value: str) -> None:
    env = ROOT / ".env"
    lines = [l for l in (env.read_text().splitlines() if env.exists() else []) if not l.startswith(key + "=")]
    env.write_text("\n".join(lines + [f"{key}={value}"]) + "\n")
    os.environ[key] = value


def set_city(arg: str = "") -> str:
    if not arg:
        return f"Current city: {os.getenv('JARVIS_CITY') or 'not set'}. Set it with /city Dallas"
    set_env_value("JARVIS_CITY", arg.strip())
    return f"Got it. Your morning briefing will include the weather for {arg.strip()}."


LOCATION_SETUP = """Live-traffic ETAs through Siri ("how long to Homewood?"), worked out by Apple Maps on your phone. Your location is only used when you ask.

In your Jarvis Siri Shortcut, find the "Otherwise" under "If Mode is ask" (the waiting part: Speak Text, then Get Contents of URL with the wait link). Add these BETWEEN Speak Text and that Get Contents of URL:

1. "Get Dictionary Value": key  eta  in  Response
2. "If":  Dictionary Value  has any value
     inside: "Get Travel Time":  Driving  from  Current Location  to  Dictionary Value
   End If   (delete any Otherwise)
3. "Get Dictionary Value": key  location  in  Response
4. "If":  Dictionary Value (from step 3)  has any value
     inside: "Get Current Location"
   End If

Then tap that "Get Contents of URL" (wait link) > Show More > Request Body: JSON, and add Text fields:
   eta  =  Travel Time   (from step 2)
   lat  =  Current Location > Latitude    (from step 4)
   lon  =  Current Location > Longitude
(Method stays POST.)

The first time, iPhone asks to let Jarvis use your location: tap Always Allow.
If it never asks: Settings > Privacy & Security > Location Services > Shortcuts > While Using the App.

Test: "Hey Siri, Jarvis" > "How long will it take me to get to Homewood?" You should hear "One moment", then "About 23 minutes with current traffic". Waze stays the default if you ask for directions.

Web app: nothing to set up (allow location when asked). Its ETAs don't include traffic unless you add a free TomTom key: send /tomtom for how."""


CALL_SETUP = """Calling by name ("Jarvis, call Khloee"). Your contacts stay on your phone: Jarvis only sends the name to a Shortcut on the phone, which looks it up and dials.

Make a new Shortcut named exactly:  Jarvis Call
(Jarvis passes it the name; inside the Shortcut that's the blue "Shortcut Input" variable.)
1. Add "Find Contacts": Find All Contacts where  Name  contains  Shortcut Input.
2. Add "Count": Count  Items  in  Contacts.
3. Add "If":  Count  is  0
     inside: "Speak Text":  I couldn't find Shortcut Input in your contacts, sir.
             then "Stop This Shortcut"
   End If   (delete the Otherwise if one appears)
4. Add "If":  Count  is  1
     inside: "Call":  Contacts
   Otherwise:
     "Choose from List":  Contacts   (asks you which one)
     "Call":  Chosen Item
   End If
   (If that person has several numbers, iPhone asks which one.)

The first time, iPhone asks to let Jarvis Call use your Contacts: tap Allow.
iPhone may also show "Call ...?": tap Call. That confirmation is Apple's rule and can't be skipped.
Test it: run Jarvis Call by itself, type a name. Then say "Jarvis, call <name>"."""


EMAIL_HELP = """Spoken alerts through the Mail app: Jarvis emails you each alert, and an iPhone automation reads it out loud the moment it arrives (locked or unlocked, speaker or AirPods). Telegram keeps working as usual.

1. A Gmail app password (to send from), 3 min:
   Safari > myaccount.google.com/apppasswords > sign in > App name: Jarvis > Create. Copy the 16 letters.
   (Needs 2-step verification on that Google account. It can only send email; revoke it there any time.)

2. Connect it. Send this to me here (the message is deleted right after):
   /emailsetup you@icloud.com you@gmail.com abcd efgh ijkl mnop
   - 1st address: where your iPhone Mail app receives. Use your iCloud address if you have one: iCloud mail arrives instantly. (Gmail in the Mail app can be minutes late.)
   - Then the Gmail address and the app password.
   A test email arrives in Mail.

3. The speaking automation (Shortcuts app > Automation > + > New Automation):
   - Choose Email.
   - Subject Contains:  Jarvis:
   - Choose Run Immediately, and turn Notify When Run off. Next.
   - New Blank Automation > add "Speak Text". Tap its text > Select Variable > Shortcut Input > tap it again and choose Subject.
   - Done.

4. Test: send /texttest here. Your phone should say "Jarvis: ..." out loud within a few seconds.
Off any time: /textoff. Tip: in Mail, you can mute or file these emails with a rule; the automation still reads them."""


def _announce_test(telegram) -> str:
    """A normal (not silent) Telegram message in 20 seconds: time to lock the phone with AirPods in."""
    if telegram is None:
        return "Telegram isn't connected."
    threading.Timer(20, lambda: telegram.send(
        "Jarvis here, sir. If you heard this in your AirPods, announcements are working.")).start()
    return ("Lock your phone now, with your AirPods in. In 20 seconds I'll send a test message; Siri should "
            "read it aloud. Nothing? Check: Settings > Notifications > Announce Notifications (on, with "
            "Telegram on and Headphones on), Telegram's notifications allowed, and no Focus (moon icon) "
            "blocking Telegram.")


def _obsidian_status() -> str:
    from . import notes

    root = notes.vault()
    if root is None:
        return ("Obsidian isn't connected yet. One-time setup, about 5 minutes, in the Google Cloud SSH window:\n\n"
                "bash ~/Jarvis/scripts/setup-obsidian.sh\n\n"
                "It asks for your Obsidian email, password and 2FA code, and your vault's encryption "
                "password if it has one. Type them there, never here. It downloads your vault into an empty "
                "folder (so nothing in your vault can be changed by the setup) and keeps it synced. Then "
                "say: \"Jarvis, add test idea to App Ideas.\"")
    count = len(list(root.rglob("*.md")))
    return (f"Obsidian: {count} notes in {root}. Sync service: "
            + ("running." if notes.sync_running() else "NOT running (fix: sudo systemctl restart obsidian-sync)."))


VOICES = [
    ("en-GB-RyanNeural", "Ryan (British): the current voice"),
    ("en-GB-ThomasNeural", "Thomas (British)"),
    ("en-GB-OllieMultilingualNeural", "Ollie (British, newer natural style)"),
    ("en-US-AndrewMultilingualNeural", "Andrew (American, newest and most natural)"),
    ("en-US-BrianMultilingualNeural", "Brian (American, warm and natural)"),
]
VOICE_SAMPLE = ("Good evening, sir. Your four forty-five has moved to six, and it looks like rain later, "
                "so I'd take a jacket. Shall I let them know you'll be there?")


def _voice_cmd(config, arg: str, telegram) -> str:
    """/voice: hear samples; /voice 3: switch to voice 3 (the current one stays as the fallback)."""
    from .voice.tts import _edge

    arg = arg.strip()
    if arg:
        pick = VOICES[int(arg) - 1][0] if arg.isdigit() and 1 <= int(arg) <= len(VOICES) else arg
        try:   # never switch to a voice that doesn't work right now
            if not _edge("Very good, sir. This is my new voice.", pick):
                raise RuntimeError("no audio")
        except Exception as e:  # noqa: BLE001
            return f"That voice isn't working ({e}), so I've kept the current one."
        set_env_value("JARVIS_ONLINE_VOICE", pick)
        os.environ["JARVIS_ONLINE_VOICE"] = pick
        config.online_voice = pick
        name = next((label for v, label in VOICES if v == pick), pick)
        return f"Switched to {name}, for the web app and Jarvis's voice notes. /voice 1 goes back."
    if telegram is None:
        return "Telegram isn't connected."

    def send_samples():
        for i, (voice, label) in enumerate(VOICES, 1):
            try:
                audio = _edge(VOICE_SAMPLE, voice)
                telegram.send_voice(audio)
                telegram.send(f"{i}. {label}" + ("  <- current" if voice == config.online_voice else ""), silent=True)
            except Exception:  # noqa: BLE001
                telegram.send(f"{i}. {label}: not available right now", silent=True)
        telegram.send("Pick one with /voice and its number, e.g. /voice 4. Your current voice stays as the "
                      "automatic fallback if the new one ever fails.")
    threading.Thread(target=send_samples, daemon=True).start()
    return "Sending a short sample of each voice. Listen, then pick one with /voice <number>."


def _places_list(config) -> str:
    from . import places

    items = places.load(config.data_dir)
    lines = [f"- {p['name']}: {p['address']}" for p in items.values()]
    return ("Saved places (Home and Work come from Waze):\n" + "\n".join(lines)) if lines else (
        "No saved places yet. Add one: /place Sam = 12 Oak St, Birmingham AL")


def _place_cmd(config, arg: str) -> str:
    from . import places

    if "=" not in arg:
        return ("Save a place for 'take me to ...': /place Sam = 12 Oak St, Birmingham AL\n"
                "Forget one: /place Sam =\nList them: /places\n(Home and Work use Waze's own favorites.)")
    name, address = (x.strip() for x in arg.split("=", 1))
    if not address:
        return "Forgotten." if places.forget(config.data_dir, name) else f"I had no place called {name}."
    places.save(config.data_dir, name, address)
    return f"Saved. Say 'take me to {name}' and Waze opens straight there."


def _save_tomtom(key: str) -> str:
    key = key.strip()
    if not key:
        return ("Optional: live traffic for ETAs outside Siri (the web app). Free, no card: sign up at "
                "developer.tomtom.com, open your Dashboard > Keys, copy the key, then send /tomtom <key> here "
                "(I delete the message right away). Siri doesn't need this: its ETAs come from Apple Maps.")
    set_env_value("TOMTOM_API_KEY", key)
    os.environ["TOMTOM_API_KEY"] = key
    return "Saved. Travel times outside Siri now include live traffic (TomTom)."


def commands(config, jobs, brain=None) -> dict:
    return {
        "status": lambda: status(config, jobs, brain),
        "update": update,
        "restart": lambda: (_restart_soon(), "Restarting; back in about 10 seconds.")[1],
        "logs": logs,
        # The full picture (version, updates, memory, timings, service log) committed to the private
        # jarvis-workspace repo, where a Claude Code session fixing Jarvis can read it.
        "diagnostics": lambda: __import__("jarvis.diagnostics", fromlist=["send"]).send(
            config, "asked for diagnostics", getattr(brain, "_runtime", None)),
        "locationsetup": lambda: LOCATION_SETUP,
        "callsetup": lambda: CALL_SETUP,
        "voice": lambda arg="": _voice_cmd(config, arg, getattr(brain, "_telegram", None)),
        "obsidian": lambda: _obsidian_status(),
        "announcetest": lambda: delivery_state(brain) + "\n\n" + _announce_test(getattr(brain, "_telegram", None)),
        "place": lambda arg="": _place_cmd(config, arg),
        "places": lambda: _places_list(config),
        "tomtom": lambda arg="": _save_tomtom(arg),
        "emailhelp": lambda: EMAIL_HELP,
        "emailsetup": lambda arg="": __import__("jarvis.sms", fromlist=["x"]).setup_email(arg, ROOT / ".env"),
        "siri": lambda: __import__("jarvis.siritrace", fromlist=["x"]).report(),
        "stats": lambda arg="": __import__("jarvis.metrics", fromlist=["x"]).report(
            config.data_dir, (float(arg) / 24) if arg.replace(".", "", 1).isdigit() else 3),
        "shortcut": lambda: shortcut(config, getattr(brain, "_telegram", None)),
        "timezone": set_timezone,
        "city": set_city,
        "voicechime": lambda: voice_chime(config, getattr(brain, "_telegram", None)),
        "notifycheck": lambda: notify_check(config, getattr(brain, "_runtime", None)),
        "backup": lambda: __import__("jarvis.backup", fromlist=["x"]).backup_now(config),
        "restore": lambda: __import__("jarvis.backup", fromlist=["x"]).restore(config),
        "notifysetup": lambda: notify_setup(config),
        "groq": lambda arg="": __import__("jarvis.stt_cloud", fromlist=["x"]).save_key(arg) if arg else (
            "Fast speech recognition (free): sign up at console.groq.com, then API Keys > Create, and "
            "send it here like this: /groq gsk_..."),
        "github": lambda arg="": __import__("jarvis.github", fromlist=["x"]).save_token(arg, ROOT / ".env")
                  if arg else "Send it like this: /github github_pat_... (see docs/GITHUB.md for how to make one).",
        "textsetup": lambda arg="": __import__("jarvis.sms", fromlist=["x"]).setup(arg, ROOT / ".env"),
        "texttest": lambda: (lambda sms: (sms.send("This is a test. Say hi back, sir.") or "Test text sent.")
                             if sms.configured() else "Spoken texts aren't set up; use /textsetup.")(
                                 __import__("jarvis.sms", fromlist=["x"])),
        "textalt": lambda: __import__("jarvis.sms", fromlist=["x"]).switch_gateway(ROOT / ".env"),
        "textoff": lambda: __import__("jarvis.sms", fromlist=["x"]).disable(ROOT / ".env"),
        "help": lambda: __doc__.strip(),
    }
