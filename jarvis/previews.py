"""Pending previews from connected apps, kept across conversations (dev request #5).

Some connected apps (Upwork, for example) change things in two steps: a tool prepares a preview
and returns a preview_id that expires (Upwork: 15 minutes), and a second call with that id, after
the user says yes, makes the change. When Jarvis started a fresh conversation in between, the ids
were lost, so Jarvis kept preparing new previews and asking again, and nothing was ever saved.

The Claude Code brain feeds every connector tool call and its result through note_call(). Previews
waiting for approval are kept in <state_dir>/pending-previews.json until a later call uses their id
(or they expire), and carry_note() puts them in front of the first message of a new conversation,
so one "yes" confirms them.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path

FILE = "pending-previews.json"
DEFAULT_TTL = 15 * 60          # seconds, when the app doesn't say when its preview expires

_ID_KEYS = ("preview_id", "previewId", "previewID")
_TYPE_KEYS = ("type", "preview_type", "previewType", "kind", "action", "operation", "section")
_ORG_KEYS = ("org", "organization", "org_name", "orgName", "organization_name", "org_id", "orgId",
             "organization_id", "organizationId", "tenant", "account")
_EXPIRES_AT_KEYS = ("expires_at", "expiresAt", "expiry", "expires", "expiration", "valid_until")
_EXPIRES_IN_KEYS = ("expires_in", "expiresIn", "expires_in_seconds", "ttl", "ttl_seconds")
_SUMMARY_KEYS = ("summary", "description", "message", "preview", "changes", "diff", "title")
_ID_TEXT = re.compile(r"""preview[_ ]?id["'`]?\s*[:=]?\s*["'`]?([A-Za-z0-9][A-Za-z0-9_\-.:]{3,})""", re.I)


def _path(state_dir: Path) -> Path:
    return Path(state_dir) / FILE


def load(state_dir: Path) -> list[dict]:
    try:
        items = json.loads(_path(state_dir).read_text())
        return items if isinstance(items, list) else []
    except (OSError, ValueError):
        return []


def save(state_dir: Path, items: list[dict]) -> None:
    try:
        _path(state_dir).write_text(json.dumps(items, indent=1))
    except OSError as e:
        print(f"[previews] couldn't save: {e}")


def pending(state_dir: Path, now: float | None = None) -> list[dict]:
    """Previews still waiting for the user's approval (expired ones are dropped)."""
    now = time.time() if now is None else now
    items = load(state_dir)
    live = [p for p in items if p.get("expires", 0) > now]
    if len(live) != len(items):
        save(state_dir, live)
    return live


def result_text(content) -> str:
    """A tool_result's content (a string or a list of blocks) as plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return "" if content is None else str(content)


def _first(d: dict, keys) -> object:
    for k in keys:
        if d.get(k) not in (None, ""):
            return d[k]
    return None


def _short(value, limit: int = 300) -> str:
    if value is None:
        return ""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _expiry(d: dict, now: float) -> float:
    at = _first(d, _EXPIRES_AT_KEYS)
    if isinstance(at, (int, float)):
        return float(at) / (1000 if at > 1e12 else 1)
    if isinstance(at, str):
        try:
            when = datetime.fromisoformat(at.strip().replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.astimezone()
            return when.timestamp()
        except ValueError:
            pass
    within = _first(d, _EXPIRES_IN_KEYS)
    try:
        if within is not None:
            return now + float(within)
    except (TypeError, ValueError):
        pass
    return now + DEFAULT_TTL


def _dicts(value):
    if isinstance(value, dict):
        yield value
        for v in value.values():
            yield from _dicts(v)
    elif isinstance(value, list):
        for v in value:
            yield from _dicts(v)


def extract(tool: str, tool_input: dict | None, text: str, now: float | None = None) -> list[dict]:
    """The previews a tool result announces: [{id, tool, type, org, summary, expires, created}]."""
    now = time.time() if now is None else now
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    found: dict[str, dict] = {}
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        data = None
    for d in _dicts(data):
        pid = _first(d, _ID_KEYS)
        if pid is None or isinstance(pid, (dict, list)):
            continue
        found[str(pid)] = {
            "id": str(pid),
            "tool": tool,
            "type": _short(_first(d, _TYPE_KEYS) or _first(tool_input, _TYPE_KEYS) or _tool_action(tool), 80),
            "org": _short(_first(d, _ORG_KEYS) or _first(tool_input, _ORG_KEYS), 80),
            "summary": _short(_first(d, _SUMMARY_KEYS) or tool_input),
            "expires": _expiry(d, now),
            "created": now,
        }
    if not found:   # plain-text result: "Preview ready. preview_id: abc123 (expires in 15 minutes)"
        for pid in dict.fromkeys(_ID_TEXT.findall(text or "")):
            found[pid] = {"id": pid, "tool": tool, "type": _tool_action(tool),
                          "org": _short(_first(tool_input, _ORG_KEYS), 80),
                          "summary": _short(tool_input), "expires": now + DEFAULT_TTL, "created": now}
    return list(found.values())


def _tool_action(tool: str) -> str:
    """'mcp__claude_ai_Upwork__preview_education_update' -> 'Upwork: preview education update'."""
    parts = [p for p in (tool or "").split("__") if p]
    if len(parts) >= 3 and parts[0] == "mcp":
        app = parts[1].removeprefix("claude_ai_").replace("_", " ")
        return f"{app}: {parts[-1].replace('_', ' ')}"
    return (tool or "").replace("_", " ")


def note_call(state_dir: Path, tool: str, tool_input, content, is_error: bool = False,
              now: float | None = None) -> dict:
    """Record one finished tool call. Returns {"added": [...], "used": [...]} (preview ids)."""
    now = time.time() if now is None else now
    text = result_text(content)
    items = pending(state_dir, now)
    known = {p["id"] for p in items}
    used: list[str] = []
    input_text = json.dumps(tool_input, ensure_ascii=False) if tool_input else ""
    for pid in known:
        if pid in input_text:
            dead = re.search(r"expired|not found|no longer|invalid", text, re.I)
            if not is_error or dead:   # confirmed (or discarded / gone): no longer waiting
                used.append(pid)
    added = [] if is_error else [p for p in extract(tool, tool_input, text, now) if p["id"] not in known
                                 and p["id"] not in input_text]
    if used or added:
        items = [p for p in items if p["id"] not in used] + added
        save(state_dir, items)
    return {"added": [p["id"] for p in added], "used": used}


def _minutes_left(p: dict, now: float) -> str:
    left = max(0, int((p["expires"] - now) // 60))
    return "under a minute" if left < 1 else f"{left} minute{'s' if left != 1 else ''}"


def carry_note(state_dir: Path, now: float | None = None) -> str:
    """Text for the first message of a fresh conversation, or '' when nothing is waiting."""
    now = time.time() if now is None else now
    items = pending(state_dir, now)
    if not items:
        return ""
    lines = []
    for p in items:
        bits = [f"preview_id {p['id']}", f"from {p.get('tool') or 'a connected app'}"]
        if p.get("type"):
            bits.append(f"type: {p['type']}")
        if p.get("org"):
            bits.append(f"org: {p['org']}")
        bits.append(f"expires in {_minutes_left(p, now)}")
        line = "- " + "; ".join(bits)
        if p.get("summary"):
            line += f"\n  what it changes: {p['summary']}"
        lines.append(line)
    return ("[Prepared in the previous conversation and still waiting for the user's approval (NOT saved "
            "yet):\n" + "\n".join(lines) + "\nIf the user approves (\"yes\", \"do it\", \"go ahead\"), "
            "confirm these with their preview_id using the app's confirm or apply tool; don't prepare "
            "new ones unless one has expired or the user changed what they want. Say it's saved only "
            "once the confirm tool's result shows it.]\n\n")


_CLAIMS_DONE = re.compile(
    r"\b(all done|it'?s done|done it|all set|ready to go|it'?s (been )?(updated|saved|submitted|live)|"
    r"(has|have) been (updated|saved|submitted|changed|added)|i'?ve (now )?(updated|saved|submitted|"
    r"changed|added|made the change)|i (updated|saved|submitted|changed) )", re.I)


def claims_done(reply: str) -> bool:
    return bool(_CLAIMS_DONE.search(reply or ""))


def honesty_note(reply: str, waiting: list[dict], confirmed_this_turn: bool) -> str:
    """When the reply sounds finished but a change is only previewed, a short true sentence to add."""
    if waiting and not confirmed_this_turn and claims_done(reply) and "not saved" not in reply.lower():
        return "To be clear, nothing's saved yet: it goes through once you say yes."
    return ""
