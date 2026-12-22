"""A diagnostics report from the running server, put where a Claude Code session can read it.

The server's logs only exist on the server, so a Claude Code session fixing Jarvis couldn't see why
it hung or didn't update, and could only guess (Dec 2026). Now, when something goes wrong (a
conversation turn stuck past its time limit, an update that failed or rolled back) or when you ask
("send diagnostics"), Jarvis writes a report and commits it to your private jarvis-workspace
repository as diagnostics/latest.md (plus a dated copy). Keys and tokens are blanked out; the repo is
private. Never to the Jarvis repo itself, which is public.

    python -m jarvis.diagnostics        # print the report here, without sending it
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIN_GAP = 600          # seconds between automatic reports
_last = [0.0]
_lock = threading.Lock()

# (pattern, keep): keep=True keeps the first group (e.g. "token=") and hides what follows it.
_SECRETS = [
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-ant-[A-Za-z0-9_-]{10,}"), False),
    (re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"), False),                     # Telegram bot tokens
    (re.compile(r"(?i)((?:token|key|secret|password|passwd|authorization)[\"']?\s*[=:]\s*[\"']?(?:Bearer\s+)?)"
                r"[^\s\"'&,]{6,}"), True),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._-]{10,}"), True),
    (re.compile(r"(?i)([?&]token=)[^\s&\"']+"), True),
    (re.compile(r"(ntfy\.sh/)[A-Za-z0-9_-]{8,}"), True),
]


def scrub(text: str) -> str:
    for pattern, keep in _SECRETS:
        text = pattern.sub((lambda m: m.group(1) + "[hidden]") if keep else "[hidden]", text)
    return text


def _run(cmd: list[str], timeout: int = 20) -> str:
    try:
        p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        return (p.stdout + p.stderr).strip()
    except Exception as e:  # noqa: BLE001
        return f"({' '.join(cmd[:2])} failed: {e})"


def _journal(lines: int = 400) -> str:
    for cmd in (["journalctl", "-u", "jarvis", "-n", str(lines), "--no-pager", "-o", "short-iso"],
                ["sudo", "-n", "journalctl", "-u", "jarvis", "-n", str(lines), "--no-pager", "-o", "short-iso"]):
        out = _run(cmd, timeout=30)
        if out and "No journal files" not in out and "failed:" not in out and "password" not in out.lower():
            return out
    return "(couldn't read the service log: no journal access)"


def _memory() -> str:
    try:
        import psutil
    except ImportError:
        return _run(["free", "-m"])
    vm, sw = psutil.virtual_memory(), psutil.swap_memory()
    lines = [f"RAM: {vm.total / 1e6:.0f} MB total, {vm.available / 1e6:.0f} MB available ({vm.percent}% used); "
             f"swap: {sw.used / 1e6:.0f} of {sw.total / 1e6:.0f} MB used"]
    procs = []
    for p in psutil.process_iter(["pid", "name", "memory_info", "cmdline", "create_time"]):
        try:
            rss = p.info["memory_info"].rss / 1e6
            cmd = " ".join(p.info["cmdline"] or [p.info["name"] or ""])[:110]
            procs.append((rss, p.info["pid"], cmd, time.time() - (p.info["create_time"] or time.time())))
        except Exception:  # noqa: BLE001
            continue
    for rss, pid, cmd, age in sorted(procs, reverse=True)[:10]:
        lines.append(f"  {rss:6.0f} MB  pid {pid}  up {age / 60:.0f} min  {cmd}")
    return "\n".join(lines)


def _version() -> str:
    branch = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"])
    lines = [f"Branch: {branch}",
             f"Running: {_run(['git', 'log', '-1', '--format=%h %ci %s'])[:160]}",
             f"On GitHub: {_run(['git', 'log', '-1', '--format=%h %ci %s', f'origin/{branch}'])[:160]}",
             f"Commits not installed: {_run(['git', 'rev-list', '--count', f'HEAD..origin/{branch}'])}"]
    home = Path.home() / ".jarvis"
    for name in ("failed-update", "update-verify.json", "rolled-back", "just-updated"):
        f = home / name
        if f.exists():
            lines.append(f"{name}: {f.read_text()[:300].strip()}")
    status = _run(["git", "status", "--short"])
    if status:
        lines.append("Uncommitted changes on the server:\n" + status[:800])
    return "\n".join(lines)


def _metrics(data_dir: Path | None, n: int = 40) -> str:
    if not data_dir:
        return "(no data folder)"
    f = Path(data_dir) / "metrics.jsonl"
    try:
        rows = f.read_text().splitlines()[-n:]
    except OSError:
        return "(no metrics yet)"
    out = []
    for row in rows:
        try:
            d = json.loads(row)
        except ValueError:
            continue
        when = datetime.fromtimestamp(d.get("t", d.get("time", 0)) or 0).strftime("%m-%d %H:%M:%S")
        rest = {k: v for k, v in d.items() if k not in ("t", "time", "usage")}
        out.append(f"{when} {json.dumps(rest)[:200]}")
    return "\n".join(out) or "(no metrics yet)"


def _brain(rt) -> str:
    brain = getattr(rt, "brain", None)
    if brain is None:
        return "(not available here)"
    lock = getattr(brain, "lock", None)
    proc = getattr(brain, "proc", None)
    return (f"answering right now: {bool(lock and lock.locked())}; claude process: "
            f"{'running pid %s' % proc.pid if proc and proc.poll() is None else 'not running'}; "
            f"connected apps: {getattr(brain, 'connectors', [])}")


def _login(data_dir: Path | None = None) -> str:
    try:
        from .claude_code_brain import ClaudeCodeBrain

        signed_in, until = ClaudeCodeBrain.login_status()
    except Exception as e:  # noqa: BLE001
        return f"(couldn't check: {e})"
    if signed_in is None:
        return "(couldn't check: `claude auth status` didn't answer)"
    line = "signed in" if signed_in else "NOT signed in (fix: curl -sL raw.githubusercontent.com/C0RUPTT/Jarvis/HEAD/login|bash)"
    if until:
        line += f"; the sign-in ends by {until}"
    f = Path(data_dir or Path.home() / ".jarvis") / "claude-code" / "login-warned"
    if f.exists():
        line += f"; last warning sent: {f.read_text().strip()}"
    return line


def report(config=None, why: str = "asked", rt=None) -> str:
    data_dir = getattr(config, "data_dir", None)
    parts = [
        f"# Jarvis diagnostics {datetime.now().astimezone():%Y-%m-%d %H:%M:%S %Z}",
        f"Why: {why}",
        "## Version and updates\n" + _version(),
        "## Memory\n" + _memory(),
        "## Conversation brain\n" + _brain(rt),
        "## Claude sign-in\n" + _login(data_dir),
        "## Recent timings (metrics.jsonl)\n```\n" + _metrics(data_dir) + "\n```",
        "## Service log (last 400 lines)\n```\n" + _journal()[-60000:] + "\n```",
    ]
    return scrub("\n\n".join(parts))


def _put(repo: str, path: str, text: str, message: str) -> str:
    from . import cloud

    status, data = cloud._gh("GET", f"/repos/{repo}/contents/{path}")
    body = {"message": message, "content": base64.b64encode(text.encode()).decode()}
    if status == 200 and isinstance(data, dict) and data.get("sha"):
        body["sha"] = data["sha"]
    status, data = cloud._gh("PUT", f"/repos/{repo}/contents/{path}", body)
    if status in (200, 201):
        return ""
    return f"GitHub answered {status}: {(data or {}).get('message', '') if isinstance(data, dict) else ''}"


def send(config=None, why: str = "asked", rt=None) -> str:
    """Write the report and commit it to the private jarvis-workspace repo. Returns what happened."""
    from . import cloud, github

    if not github.token():
        return "No GitHub key on the server (JARVIS_GITHUB_TOKEN), so I can't send diagnostics."
    repo, error = cloud.ensure_workspace()
    if not repo:
        return f"Couldn't send diagnostics: {error}"
    text = report(config, why, rt)
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    error = _put(repo, "diagnostics/latest.md", text, f"Jarvis diagnostics: {why[:60]}")
    if error:
        return f"Couldn't send diagnostics: {error}"
    for _ in range(2):   # the dated copy, kept as history (GitHub can refuse a second commit that fast)
        time.sleep(2)
        if not _put(repo, f"diagnostics/{stamp}.md", text, f"Jarvis diagnostics {stamp}"):
            break
    print(f"[diagnostics] sent to {repo}/diagnostics/latest.md ({why})")
    return f"Diagnostics sent to the private repo {repo}, file diagnostics/latest.md."


def send_soon(config=None, why: str = "", rt=None) -> bool:
    """Send a report in the background, at most once every 10 minutes. Never raises."""
    with _lock:
        if time.time() - _last[0] < MIN_GAP:
            return False
        _last[0] = time.time()

    def run():
        try:
            time.sleep(5)   # let the log catch up with what just happened
            send(config, why, rt)
        except Exception as e:  # noqa: BLE001
            print(f"[diagnostics] {e}")
    threading.Thread(target=run, daemon=True, name="jarvis-diagnostics").start()
    return True


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    try:
        from .config import Config

        cfg = Config.load()
    except Exception:  # noqa: BLE001
        cfg = None
    print(report(cfg, "run by hand"))
