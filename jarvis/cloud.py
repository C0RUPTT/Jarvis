"""Cloud coding handoff: run coding jobs for GitHub projects as Claude Code cloud sessions
(Anthropic's machines; visible in the Claude app's Code tab) instead of on this small server.

- launch(): `claude --cloud "<task>"` from a clone of the repo. It needs a terminal, so it runs in
  a pseudo-terminal and answers Claude Code's one-time first-run screens. Returns the session URL.
- follow_up(): `claude -p "<message>" --cloud <session id>` (documented, non-interactive).
- find_done(): the session marks its last commit "jarvis-done: [job N] <summary>"; we watch
  GitHub's branches for it, since there is no CLI command for a cloud session's status.
"""

from __future__ import annotations

import json
import os
import pty
import re
import select
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from . import github

SESSION_URL = re.compile(rb"https://claude\.ai/code/(session_[A-Za-z0-9]+)")
ANSI = re.compile(rb"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[()][A-Z0-9]|\x1b[=>]")

DONE_INSTRUCTIONS = """

---
Instructions from Jarvis (the user's voice assistant, which started this session):
- Work autonomously; the user is not watching. Commit as you go and push your work.
- When you are completely finished, make one final commit whose message starts exactly with
  "jarvis-done: [job {job_id}]" followed by two or three plain sentences saying what you did and
  how to try it, and push it. Jarvis watches for that commit to tell the user you're done."""


def enabled() -> bool:
    return os.getenv("JARVIS_CLOUD_JOBS", "1") != "0" and bool(shutil.which("claude")) and bool(github.token())


def prepare_repo(repo: str, projects_dir) -> tuple[str, str]:
    """Clone or update a GitHub repo locally. Returns (path, error)."""
    path = projects_dir / repo.split("/")[-1]
    if (path / ".git").exists():
        subprocess.run(["git", "pull", "-q", "--ff-only"], cwd=path, capture_output=True, timeout=300)
        return str(path), ""
    projects_dir.mkdir(parents=True, exist_ok=True)
    p = subprocess.run(["git", "clone", "-q", f"https://github.com/{repo}.git", str(path)],
                       capture_output=True, text=True, timeout=600)
    return (str(path), "") if p.returncode == 0 else ("", p.stderr.strip()[-300:])


def launch(task: str, job_id: int, cwd: str, timeout: float = 150) -> tuple[str, str]:
    """Start a cloud session. Returns (session_url, error)."""
    claude = shutil.which("claude")
    prompt = task + DONE_INSTRUCTIONS.format(job_id=job_id)
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.environ.update(COLUMNS="120", LINES="40")
        os.execvp(claude, [claude, "--cloud", prompt])
    out, started, last_key = b"", time.time(), 0.0
    try:
        while time.time() - started < timeout:
            ready, _, _ = select.select([fd], [], [], 1)
            if ready:
                try:
                    chunk = os.read(fd, 8192)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            match = SESSION_URL.search(out)
            if match:
                return match.group(0).decode(), ""
            text = ANSI.sub(b"", out[-4000:]).decode(errors="ignore")
            flat = text.replace(" ", "")
            if re.search(r"failed|error|403|notlogged|requires", flat, re.I) and "Cloud session" in text:
                return "", text.strip().splitlines()[-1][:300]
            # One-time first-run screens: theme, security notes, trust this folder.
            if not ready and time.time() - last_key > 3 and any(
                    k in flat for k in ("Entertoconfirm", "PressEnter", "Choosethetext", "Syntaxtheme")):
                if "trustthisfolder" in flat:
                    os.write(fd, b"\x1b[B")       # move to "Yes, I trust this folder"
                    time.sleep(0.4)
                os.write(fd, b"\r")
                last_key = time.time()
        tail = ANSI.sub(b"", out[-1500:]).decode(errors="ignore").strip().splitlines()
        return "", (tail[-1] if tail else "no output")[:300]
    finally:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def follow_up(session_url: str, message: str, job_id: int, cwd: str) -> str:
    """Send a follow-up into an existing cloud session. Returns an error or ""."""
    session = session_url.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
    p = subprocess.run([shutil.which("claude") or "claude", "-p", message + DONE_INSTRUCTIONS.format(job_id=job_id),
                        "--cloud", session, "--output-format", "json"],
                       cwd=cwd, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    try:
        result = json.loads(p.stdout.strip().splitlines()[-1])
        return "" if result.get("ok") else str(result.get("error") or "unknown error")
    except (ValueError, IndexError):
        return (p.stderr or p.stdout).strip()[-300:] or "no response"


def find_done(repo: str, job_id: int) -> tuple[str, str] | None:
    """Look for the 'jarvis-done: [job N]' commit on any branch. Returns (branch, summary)."""
    return scan(repo, job_id)[0]


def scan(repo: str, job_id: int, since: float = 0) -> tuple[tuple[str, str] | None, str]:
    """One look at the repo's branches: ((branch, summary) of the 'jarvis-done: [job N]' commit or
    None, and the first line of the newest other commit pushed after `since`, a progress milestone
    for the HUD ('' if none). Same GitHub calls as before, so no extra cost."""
    from datetime import datetime

    tok = github.token()
    headers = {"Authorization": f"Bearer {tok}", "User-Agent": "jarvis-assistant",
               "Accept": "application/vnd.github+json"}
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/branches?per_page=100", headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        branches = json.load(resp)
    marker = f"jarvis-done: [job {job_id}]"
    latest, latest_time = "", since
    for b in branches:
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/commits/{b['commit']['sha']}",
                                     headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            commit = json.load(resp)["commit"]
        message = commit["message"]
        if message.startswith(marker):
            return (b["name"], message[len(marker):].strip()), ""
        try:
            when = datetime.fromisoformat(commit["committer"]["date"].replace("Z", "+00:00")).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
        if since and when > latest_time and not message.startswith("jarvis-done"):
            latest, latest_time = message.strip().splitlines()[0][:120], when
    return None, latest


def checkout_branch(path: str, branch: str) -> None:
    subprocess.run(["git", "fetch", "-q", "origin", branch], cwd=path, capture_output=True, timeout=300)
    subprocess.run(["git", "checkout", "-q", "-B", branch, f"origin/{branch}"], cwd=path,
                   capture_output=True, timeout=120)


WORKSPACE_INSTRUCTIONS = """

---
This runs in Jarvis's private scratch repository (it isn't a project). Put anything you create in a
folder named job-{job_id}/, and write your complete answer or findings, in full detail, to
job-{job_id}/RESULT.md: that file is what the user reads (Jarvis speaks a short version)."""


def ensure_workspace() -> tuple[str, str]:
    """The private '<you>/jarvis-workspace' repository for jobs that aren't about a project,
    created if needed. Returns (repo, error)."""
    tok = github.token()
    if not tok:
        return "", "no GitHub key"
    name = os.getenv("JARVIS_WORKSPACE_REPO") or f"{github.whoami(tok)}/jarvis-workspace"
    headers = {"Authorization": f"Bearer {tok}", "User-Agent": "jarvis-assistant", "Content-Type": "application/json"}
    try:
        urllib.request.urlopen(urllib.request.Request(f"https://api.github.com/repos/{name}", headers=headers),
                               timeout=20).close()
        return name, ""
    except urllib.error.HTTPError as e:
        if e.code != 404:
            return "", f"couldn't check {name} ({e.code})"
    body = json.dumps({"name": name.split("/")[1], "private": True, "auto_init": True,
                       "description": "Jarvis's private workspace for background jobs"}).encode()
    try:
        urllib.request.urlopen(urllib.request.Request("https://api.github.com/user/repos", data=body,
                                                      method="POST", headers=headers), timeout=20).close()
        time.sleep(3)
        return name, ""
    except urllib.error.HTTPError as e:
        return "", (f"my GitHub key can't create {name} ({e.code}); create it at github.com/new "
                    "(Private, with a README)")


def read_file(repo: str, branch: str, path: str) -> str:
    """A file's text from a branch on GitHub ("" if missing)."""
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/contents/{path}?ref={urllib.parse.quote(branch)}",
        headers={"Authorization": f"Bearer {github.token()}", "User-Agent": "jarvis-assistant",
                 "Accept": "application/vnd.github.raw"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read().decode("utf-8", "replace")[:20000]
    except Exception:  # noqa: BLE001
        return ""


# -- is a cloud session still open? ------------------------------------------------------------
# The user archives (or deletes) a session in the Claude app when they're finished with it; a job
# or dev request still marked "working" for it is then done. Claude Code itself reads a session from
# GET https://api.anthropic.com/v1/sessions/{id} (beta "ccr-byoc-2025-07-29") with the same Claude
# login the server's `claude` uses; the session's "status" is "archived" once archived, and the
# request fails with 404 once it's deleted.

ENDED = ("archived", "deleted")
_states: dict[str, tuple[float, str]] = {}   # session id -> (checked at, state)
_api_ok = [False]   # seen a real answer from the sessions API (so a 404 can be trusted as "deleted")


def _claude_login() -> tuple[str, str]:
    """(access token, organization id) of the server's Claude login, as Claude Code stores them."""
    from pathlib import Path

    home = Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    token = os.getenv("CLAUDE_CODE_OAUTH_TOKEN", "")
    if not token:
        try:
            token = json.loads((home / ".credentials.json").read_text())["claudeAiOauth"]["accessToken"]
        except (OSError, ValueError, KeyError, TypeError):
            token = ""
    org = os.getenv("CLAUDE_CODE_ORGANIZATION_UUID", "")
    for path in (Path.home() / ".claude.json", home / ".claude.json"):
        if org:
            break
        try:
            org = json.loads(path.read_text())["oauthAccount"]["organizationUuid"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return token, org


def session_state(session: str, max_age: float = 120) -> str:
    """'archived', 'deleted', 'active', or '' when it can't be told (no Claude login, network or API
    trouble). Only 'archived' and 'deleted' ever change anything. Answers are kept for max_age s."""
    from .claude_sessions import normalize

    sid = normalize(session or "")
    if not sid.startswith("session_"):
        return ""
    cached = _states.get(sid)
    if cached and time.time() - cached[0] < max_age:
        return cached[1]
    token, org = _claude_login()
    if not token:
        return ""
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
               "anthropic-version": "2023-06-01", "anthropic-beta": "ccr-byoc-2025-07-29"}
    if org:
        headers["x-organization-uuid"] = org
    req = urllib.request.Request(f"https://api.anthropic.com/v1/sessions/{urllib.parse.quote(sid)}", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.load(resp)
        _api_ok[0] = True
        archived = str(data.get("status") or data.get("session_status") or "").lower() == "archived"
        state = "archived" if archived or data.get("archived_at") else "active"
    except urllib.error.HTTPError as e:
        # 404: deleted, but only trusted once the API has answered for some session (a wrong login
        # or a changed API must never close everything).
        state = "deleted" if e.code in (404, 410) and _api_ok[0] else ""
    except Exception:  # noqa: BLE001 - network trouble: say nothing
        state = ""
    if state:
        _states[sid] = (time.time(), state)
    return state
