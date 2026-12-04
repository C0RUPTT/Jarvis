"""The HUD's data: one small JSON snapshot of everything Jarvis is doing right now (jobs with their
to-do steps and live activity, timers, the next reminders, watchers, server health). The web app's
HUD tab (web/hud.js) polls it every couple of seconds and draws it; nothing is rendered here, so
the small server only sends a few kilobytes."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path


def _read(path: Path) -> list:
    try:
        return json.loads(path.read_text()) if path.exists() else []
    except (OSError, json.JSONDecodeError):
        return []


def _title(task: str) -> str:
    """A job's task as a short label: its first line, without Jarvis's own instructions."""
    first = (task or "").strip().split("\n\n---")[0].strip().splitlines()
    text = first[0] if first else ""
    return text if len(text) <= 90 else text[:87].rsplit(" ", 1)[0] + "…"


def job_view(j, now: float) -> dict:
    steps = [{"text": s.get("text", ""), "status": s.get("status", "pending")} for s in (j.steps or [])]
    done = sum(1 for s in steps if s["status"] == "completed")
    current = next((s["text"] for s in steps if s["status"] == "in_progress"), "")
    return {
        "id": j.id, "title": _title(j.task), "status": j.status,
        "seconds": int((j.finished or now) - (j.started or j.created)) if j.started else 0,
        "finished": j.finished or 0,
        "steps": steps, "done": done, "total": len(steps), "current": current,
        "activity": list(j.activity[-12:]),
        "cloud": bool(j.cloud_url), "milestone": j.milestone,
        "live": bool(j.progress_at) or not j.cloud_url,   # cloud job sending live progress (hook set up)?
    }


def snapshot(config, jobs, announcer) -> dict:
    now = time.time()
    out: dict = {"now": now, "user_name": config.user_name, "mode": announcer.mode, "night": announcer.night,
                 "held": len(announcer._held)}

    items = sorted(jobs.jobs.values(), key=lambda j: j.id, reverse=True) if jobs else []
    active = [j for j in items if j.status in ("running", "queued")]
    recent = [j for j in items if j.status not in ("running", "queued") and j.finished and now - j.finished < 6 * 3600][:3]
    out["jobs"] = [job_view(j, now) for j in sorted(active, key=lambda j: j.id) + recent]
    from . import devwork

    out["dev"] = devwork.view(config.data_dir, jobs)

    from .tools import timers

    out["timers"] = timers.active()

    upcoming = []
    for r in _read(config.data_dir / "reminders.json"):
        try:
            if r.get("at"):
                upcoming.append({"text": r.get("text", ""), "at": datetime.fromisoformat(r["at"]).timestamp()})
            elif r.get("event"):
                upcoming.append({"text": r.get("text", ""), "event": r["event"]})
        except (TypeError, ValueError):
            continue
    upcoming.sort(key=lambda r: r.get("at", float("inf")))
    out["reminders"] = upcoming[:5]
    out["watchers"] = [{"what": w.get("what", "")[:80], "checked": w.get("checked", 0)}
                       for w in _read(config.data_dir / "watchers.json") if w.get("active")][:6]

    try:
        import psutil

        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        out["health"] = {"mem": round(vm.percent), "swap": round(sw.percent),
                         "disk": round(psutil.disk_usage(str(Path.home())).percent)}
    except Exception:  # noqa: BLE001 - psutil missing or a platform quirk; the HUD just hides the gauges
        out["health"] = {}
    return out


def demo() -> dict:
    """Made-up data so the HUD can be previewed (and tested) without real jobs: /api/hud?demo=1."""
    now = time.time()
    steps = [{"text": "Read the job runner and web app", "status": "completed"},
             {"text": "Add live progress from cloud sessions", "status": "completed"},
             {"text": "Building the HUD view", "status": "in_progress"},
             {"text": "Test on an iPhone-sized screen", "status": "pending"},
             {"text": "Commit and push", "status": "pending"}]
    act = ["Read: jarvis/jobs.py", "Bash: python -m jarvis.selftest", "💬 The orb now pulses with your voice.",
           "Edit: jarvis/web/hud.js", "WebSearch: three.js additive blending glow", "Bash: pytest -q"]
    return {
        "now": now, "user_name": "sir", "mode": "normal", "night": False, "held": 0, "demo": True,
        "jobs": [
            {"id": 30, "title": "Build the HUD mode in the Jarvis web app", "status": "running", "seconds": 1260,
             "finished": 0, "steps": steps, "done": 2, "total": 5, "current": "Building the HUD view",
             "activity": [time.strftime("%H:%M:%S", time.localtime(now - 60 * (6 - i))) + "  " + a
                          for i, a in enumerate(act)],
             "cloud": True, "milestone": "Add /api/hud snapshot", "live": True},
            {"id": 31, "title": "Research flights to Orlando for May", "status": "queued", "seconds": 0, "finished": 0,
             "steps": [], "done": 0, "total": 0, "current": "", "activity": [], "cloud": True, "milestone": "",
             "live": False},
            {"id": 29, "title": "Hologram research", "status": "done", "seconds": 2400, "finished": now - 900,
             "steps": [{"text": "Write report", "status": "completed"}], "done": 1, "total": 1, "current": "",
             "activity": [], "cloud": True, "milestone": "", "live": True},
        ],
        "dev": [{"id": 4, "title": "Order food by voice", "sent": now - 5400, "status": "working",
                 "note": "Step 3 of 5: Adding the DoorDash cart link", "question": "", "updated": now - 120,
                 "url": "https://claude.ai/code/session_demo", "via": "session", "job": 0, "steps": []},
                {"id": 3, "title": "Run Telegram commands by voice", "sent": now - 9000, "status": "waiting",
                 "note": "Pushed; ready to install.", "question": "Should updates wait until you're home?",
                 "updated": now - 600, "url": "", "via": "session", "job": 0, "steps": []}],
        "timers": [{"id": 1, "message": "Your tea is ready, sir.", "set_at": now - 120, "ends_at": now + 180},
                   {"id": 2, "message": "Check the oven", "set_at": now - 600, "ends_at": now + 1200}],
        "reminders": [{"text": "Call Mom", "at": now + 3 * 3600}, {"text": "Take the bins out", "event": "arrive_home"}],
        "watchers": [{"what": "PS5 Pro under $400", "checked": now - 3600}],
        "health": {"mem": 64, "swap": 12, "disk": 41},
    }
