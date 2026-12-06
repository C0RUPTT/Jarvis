"""Work sent to Jarvis development (improve_jarvis requests and messages to the Jarvis development
session), tracked so the user and the conversational Jarvis can both see where each one is: a short
title, when it was sent, its status, the latest progress in plain words, any question it's waiting
on, and a link to watch the session.

Statuses: queued | working | waiting (a question for the user) | done | failed.

Updates come from:
- the session's "done" ping (Stop hook): the reply finishes the request, or asks a question;
- live progress from the PostToolUse hook (scripts/claude-progress-hook.py), for messages carrying
  the "jarvis-dev: [request N]" marker;
- the background job, when the request runs as a job instead of in the session.

Stored in <data_dir>/dev-requests.json, shown in the HUD and the dashboard, and read by the
jarvis_dev_status tool (and job_status)."""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

ACTIVE = ("queued", "working", "waiting")
_lock = threading.Lock()


def _file(data_dir: Path) -> Path:
    return Path(data_dir) / "dev-requests.json"


def load(data_dir: Path) -> list[dict]:
    try:
        items = json.loads(_file(data_dir).read_text())
        return items if isinstance(items, list) else []
    except (OSError, ValueError):
        return []


def _save(data_dir: Path, items: list[dict]) -> None:
    try:
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        _file(data_dir).write_text(json.dumps(items[-60:], indent=1))
    except OSError:
        pass


def title_of(text: str, limit: int = 70) -> str:
    """A short title from a request: its first sentence, trimmed at a word."""
    text = " ".join((text or "").split())
    text = re.sub(r"^(please |can you |could you |jarvis,? )", "", text, flags=re.I)
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0].rstrip(".!")
    if len(first) > limit:
        first = first[:limit].rsplit(" ", 1)[0] + "…"
    return first[:1].upper() + first[1:] if first else "Jarvis change"


def session_url(session: str) -> str:
    from . import claude_sessions

    sid = claude_sessions.normalize(session) if session else ""
    return f"https://claude.ai/code/{sid}" if sid.startswith("session_") else ""


def marker(n: int) -> str:
    """Put in the message sent to the session: the progress hook uses it to report this request."""
    return f"jarvis-dev: [request {n}]"


def add(data_dir: Path, title: str, via: str = "session", session: str = "", job: int = 0,
        sent: float | None = None, status: str = "working", note: str = "") -> dict:
    from . import claude_sessions

    with _lock:
        items = load(data_dir)
        entry = {
            "id": max((i.get("id", 0) for i in items), default=0) + 1,
            "title": title_of(title), "sent": sent or time.time(), "via": via,
            "session": claude_sessions.normalize(session) if session else "", "job": int(job or 0),
            "status": status, "note": note or ("Sent to the Jarvis development session." if via == "session"
                                               else "Queued as a background job."),
            "question": "", "url": session_url(session), "updated": time.time(), "steps": [],
        }
        items.append(entry)
        _save(data_dir, items)
    return entry


def attach_job(data_dir: Path, entry_id: int, job_id: int) -> None:
    _update(data_dir, entry_id, via="job", job=int(job_id), status="queued", note="Queued as a background job.")


def _update(data_dir: Path, entry_id: int, **fields) -> dict | None:
    with _lock:
        items = load(data_dir)
        for it in items:
            if it.get("id") == entry_id:
                it.update(fields, updated=time.time())
                _save(data_dir, items)
                return it
    return None


_QUESTION_HINTS = re.compile(r"\b(need you to|needs you to|can you|could you|would you|do you want|should i|"
                             r"please (confirm|tap|send|reply|let me know|choose|pick)|let me know|"
                             r"waiting (for|on) you|your call|which (one|do you))\b", re.I)


def question_in(summary: str) -> str:
    """The question a finished turn ends on, if it's waiting for the user; '' if it's simply done."""
    text = " ".join((summary or "").split())
    if not text:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", text)
    tail = sentences[-3:]
    for s in reversed(tail):
        if s.endswith("?"):
            return s[:300]
    last = sentences[-1]
    if _QUESTION_HINTS.search(last) and not re.search(r"\b(done|pushed|installed|finished)\b", last, re.I):
        return last[:300]
    return ""


def session_finished(data_dir: Path, session: str, summary: str) -> list[dict]:
    """A dev session finished a turn. Which requests does that finish? Those the summary names
    ('dev request #3'); otherwise the oldest one still open for that session. Returns them."""
    from . import claude_sessions

    sid = claude_sessions.normalize(session) if session else ""
    if not sid:
        return []
    named = {int(n) for n in re.findall(r"(?:dev )?request #?(\d+)", summary or "", re.I)}
    with _lock:
        items = load(data_dir)
        open_ = [i for i in items if i.get("session") == sid and i.get("via") == "session"
                 and i.get("status") in ACTIVE]
        hit = [i for i in open_ if i["id"] in named] or open_[:1]
        if not hit:
            return []
        ask = question_in(summary)
        from . import claude_sessions as cs

        for it in hit:
            it["status"] = "waiting" if ask else "done"
            it["question"] = ask
            it["note"] = cs.trim(summary, 300) or "Finished."
            it["finished"] = time.time()
            it["updated"] = time.time()
        _save(data_dir, items)
        return hit


ENDED_NOTE = {"archived": "You archived its Claude Code session, so it's marked done.",
              "deleted": "You deleted its Claude Code session, so it's marked done."}


def close_ended(data_dir: Path, state) -> list[dict]:
    """Open requests whose session the user archived or deleted in the Claude app: done.
    state(session_id) -> 'archived' | 'deleted' | anything else (left alone). Returns those closed."""
    sids = {i["session"] for i in load(data_dir)
            if i.get("via") == "session" and i.get("status") in ACTIVE and i.get("session")}
    ended = {}
    for sid in sids:   # outside the lock: these are network calls
        s = state(sid)
        if s in ENDED_NOTE:
            ended[sid] = s
    if not ended:
        return []
    with _lock:
        items = load(data_dir)
        hit = [i for i in items if i.get("via") == "session" and i.get("status") in ACTIVE and i.get("session") in ended]
        for it in hit:
            it.update(status="done", question="", note=ENDED_NOTE[ended[it["session"]]],
                      finished=time.time(), updated=time.time())
        if hit:
            _save(data_dir, items)
        return hit


def answered(data_dir: Path, session: str) -> None:
    """The user replied to a session that was waiting on them: it's working again."""
    from . import claude_sessions

    sid = claude_sessions.normalize(session) if session else ""
    with _lock:
        items = load(data_dir)
        changed = False
        for it in items:
            if it.get("session") == sid and it.get("status") == "waiting":
                it.update(status="working", question="", note="You answered; it's working on it again.",
                          updated=time.time())
                changed = True
        if changed:
            _save(data_dir, items)


def plain(line: str) -> str:
    """A tool-activity line ("Bash: python -m jarvis.selftest") in plain words."""
    line = re.sub(r"^\d\d:\d\d:\d\d\s+", "", (line or "").strip())
    if line.startswith("💬"):
        return line.lstrip("💬 ").strip()
    if line.startswith("📌 Pushed:"):
        return "Pushed a change: " + line.split(":", 1)[1].strip()
    tool, _, detail = line.partition(": ")
    detail = detail.strip()
    short = detail.rsplit("/", 1)[-1] if "/" in detail and " " not in detail else detail
    verbs = {"Read": "Reading", "Edit": "Editing", "Write": "Writing", "MultiEdit": "Editing",
             "Grep": "Searching the code for", "Glob": "Looking for files", "WebSearch": "Searching the web for",
             "WebFetch": "Reading a web page", "Bash": "Running"}
    if tool == "Bash" and "selftest" in detail:
        return "Running Jarvis's self-test"
    if tool == "Bash" and detail.startswith("git push"):
        return "Pushing the change"
    if tool == "Bash" and detail.startswith("git commit"):
        return "Committing the change"
    if tool in verbs:
        return f"{verbs[tool]} {short}".strip()
    return line[:160]


def progress(data_dir: Path, n: int, data: dict) -> bool:
    """Live progress from the PostToolUse hook for request n."""
    from .jobs import clean_steps

    with _lock:
        items = load(data_dir)
        it = next((i for i in items if i.get("id") == n), None)
        if it is None or it.get("status") not in ACTIVE:
            return False
        steps = clean_steps(data.get("steps"))
        if steps is not None:
            it["steps"] = steps
        line = str(data.get("line") or "").strip()
        current = next((s["text"] for s in it.get("steps") or [] if s.get("status") == "in_progress"), "")
        if current:
            done = sum(1 for s in it["steps"] if s.get("status") == "completed")
            it["note"] = f"Step {done + 1} of {len(it['steps'])}: {current}"
        elif line:
            it["note"] = plain(line)
        if it.get("status") == "queued":
            it["status"] = "working"
        it["updated"] = time.time()
        _save(data_dir, items)
    return True


def _from_job(it: dict, jobs) -> dict:
    """A request running as a background job: its live state comes from the job."""
    job = getattr(jobs, "jobs", {}).get(it.get("job")) if jobs is not None else None
    if job is None:
        return it
    it = dict(it)
    it["status"] = {"queued": "queued", "running": "working", "done": "done", "failed": "failed",
                    "cancelled": "failed"}.get(job.status, it["status"])
    it["url"] = job.cloud_url or it.get("url", "")
    it["steps"] = list(job.steps or [])
    current = next((s["text"] for s in job.steps or [] if s.get("status") == "in_progress"), "")
    if job.status in ("done", "failed") and job.result:
        from . import claude_sessions

        it["note"] = claude_sessions.trim(job.result, 300)
        ask = question_in(job.result) if job.status == "done" else ""
        if ask:
            it["status"], it["question"] = "waiting", ask
    elif current:
        done = sum(1 for s in job.steps if s.get("status") == "completed")
        it["note"] = f"Step {done + 1} of {len(job.steps)}: {current}"
    elif job.activity:
        it["note"] = plain(job.activity[-1])
    elif job.status == "queued":
        it["note"] = "Waiting for the current job to finish."
    return it


def view(data_dir: Path, jobs=None, limit: int = 8) -> list[dict]:
    """What the HUD, dashboard and tools show: open requests first, then ones finished in the last
    day, newest first."""
    now = time.time()
    items = [_from_job(i, jobs) if i.get("via") == "job" else i for i in load(data_dir)]
    open_ = [i for i in items if i.get("status") in ACTIVE]
    recent = [i for i in items if i.get("status") not in ACTIVE and now - (i.get("finished") or i.get("updated") or 0) < 86400]
    out = sorted(open_, key=lambda i: -i["sent"]) + sorted(recent, key=lambda i: -i["sent"])
    return [{"id": i["id"], "title": i.get("title", ""), "sent": i.get("sent", 0), "status": i.get("status", ""),
             "note": i.get("note", ""), "question": i.get("question", ""), "url": i.get("url", ""),
             "updated": i.get("updated", 0), "via": i.get("via", ""), "job": i.get("job", 0),
             "steps": [{"text": s.get("text", ""), "status": s.get("status", "")} for s in (i.get("steps") or [])][:20]}
            for i in out[:limit]]


LABELS = {"queued": "queued", "working": "working on it", "waiting": "waiting for you", "done": "done",
          "failed": "failed"}


def describe(data_dir: Path, jobs=None) -> str:
    """For the conversational Jarvis ('where's that at?')."""
    from datetime import datetime

    items = view(data_dir, jobs, limit=10)
    if not items:
        return "No Jarvis development requests in the last day."
    lines = ["Jarvis development requests (newest first):"]
    for i in items:
        sent = datetime.fromtimestamp(i["sent"]).strftime("%I:%M %p").lstrip("0")
        mins = int((time.time() - (i["updated"] or i["sent"])) // 60)
        line = f"- #{i['id']} \"{i['title']}\", sent {sent}: {LABELS.get(i['status'], i['status'])}."
        if i["note"]:
            line += f" Latest ({mins} min ago): {i['note']}"
        if i["question"]:
            line += f" Waiting on the user: {i['question']}"
        if i["url"]:
            line += f" Watch: {i['url']}"
        lines.append(line)
    return "\n".join(lines)


def backfill(data_dir: Path, awaiting: dict, jobs=None, dev_session: str = "") -> int:
    """First run of this version: add requests already in flight (sent before tracking existed),
    so they show up too. 'awaiting' maps session id -> when a message was sent to it."""
    if _file(data_dir).exists():
        return 0
    from . import claude_sessions, history

    added = 0
    for sid, t in sorted(awaiting.items(), key=lambda kv: kv[1]):
        name = claude_sessions.name_of(data_dir, sid).lower()
        if sid != dev_session and "jarvis" not in name.replace(" ", ""):
            continue
        said = [h for h in history.since(data_dir, t - 600) if h["t"] <= t + 120]
        title = said[-1]["you"] if said else "Request to the Jarvis session"
        add(data_dir, title, via="session", session=sid, sent=t, note="Sent before tracking started; waiting for its reply.")
        added += 1
    repo_jobs = getattr(jobs, "jobs", {}).values() if jobs is not None else []
    for job in sorted(repo_jobs, key=lambda j: j.id):
        if job.status in ("queued", "running") and not job.workspace and "jarvis" in (job.repo or "").lower() \
                and "workspace" not in (job.repo or "").lower():
            add(data_dir, job.task.split("What should happen instead:")[0].replace(
                "Jarvis improvement request from the user, sent by voice through Jarvis.", "").replace(
                "What went wrong:", "").strip() or job.task, via="job", job=job.id, sent=job.created,
                status="queued")
            added += 1
    if not added:
        _save(data_dir, [])   # remember that backfill ran
    return added
