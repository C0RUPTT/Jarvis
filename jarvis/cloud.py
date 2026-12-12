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
# Terminal control codes, including the private-parameter ones Claude Code's screen uses (ESC[>4m,
# ESC[<u, ESC[?2026h): left in, they turned the real error into junk like "78" (jobs #45-#47).
ANSI = re.compile(rb"\x1b\[[0-9;?<>=!]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b[=>78]")

DONE_INSTRUCTIONS = """

---
Instructions from Jarvis (the user's voice assistant, which started this session):
- Work autonomously; the user is not watching. Commit as you go and push your work.
- When you are completely finished, make one final commit whose message starts exactly with
  "jarvis-done: [job {job_id}]" followed by two or three plain sentences saying what you did and
  how to try it, and push it. Jarvis watches for that commit to tell the user you're done."""


def enabled() -> bool:
    return not why_disabled()


def why_disabled() -> str:
    """Why jobs can't run as cloud sessions ("" when they can)."""
    if os.getenv("JARVIS_CLOUD_JOBS", "1") == "0":
        return "cloud jobs are turned off (JARVIS_CLOUD_JOBS=0)"
    if not shutil.which("claude"):
        return "Claude Code isn't installed on the server"
    if not github.token():
        return "no GitHub key is set (JARVIS_GITHUB_TOKEN)"
    return ""


def _gh(method: str, path: str, body: dict | None = None):
    """GitHub REST call with Jarvis's key. Returns (status, json-or-None); never raises."""
    req = urllib.request.Request(
        f"https://api.github.com{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {github.token()}", "User-Agent": "jarvis-assistant",
                 "Accept": "application/vnd.github+json", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except ValueError:
            return e.code, None
    except Exception as e:  # noqa: BLE001 - network trouble
        return 0, {"message": str(e)}


def normalize_repo(repo: str) -> tuple[str, str]:
    """'owner/name' as GitHub spells it, from whatever the brain passed: a URL, 'name' alone, wrong
    letter case, a trailing .git. Returns (repo, error); on a lookup problem the cleaned-up name is
    still returned so the job can try."""
    name = (repo or "").strip().strip("/")
    name = re.sub(r"^(?:https?://)?(?:www\.)?github\.com/", "", name, flags=re.I)
    name = re.sub(r"\.git$", "", name).strip("/")
    name = "/".join(name.split("/")[:2])
    if not name:
        return "", "no repository given"
    if not github.token():
        return name, ""
    if "/" not in name:
        try:
            name = f"{github.whoami(github.token())}/{name}"
        except Exception as e:  # noqa: BLE001
            return name, f"couldn't look up the GitHub account ({e})"
    status, data = _gh("GET", f"/repos/{name}")
    if status == 200 and isinstance(data, dict) and data.get("full_name"):
        return data["full_name"], ""
    if status == 404:
        return name, f"GitHub says {name} doesn't exist or my GitHub key can't see it"
    return name, ""


def is_empty(repo: str) -> bool:
    """True for a repository with no commits at all (just created on GitHub, no README). A cloud
    session can't start from one: it has no branch to work on."""
    status, data = _gh("GET", f"/repos/{repo}/commits?per_page=1")
    return status == 409 or (status == 200 and data == [])


def seed_empty_repo(repo: str) -> str:
    """Give an empty repository a first commit (a README) so a cloud session can start from it.
    Returns an error or ""."""
    import base64

    title = repo.split("/")[-1].replace("-", " ").replace("_", " ")
    content = base64.b64encode(f"# {title}\n".encode()).decode()
    status, data = _gh("PUT", f"/repos/{repo}/contents/README.md",
                       {"message": "Initial commit (by Jarvis, so a cloud session can start here)", "content": content})
    if status in (200, 201):
        return ""
    why = (data or {}).get("message") if isinstance(data, dict) else ""
    return (f"{repo} is empty (no commits) and my GitHub key couldn't add a first commit "
            f"({status}{': ' + why if why else ''}); add a README to it on GitHub")


def prepare_repo(repo: str, projects_dir) -> tuple[str, str]:
    """Clone or update a GitHub repo locally (a shallow clone: small and quick on a 1 GB server).
    An empty repository gets a first commit first, since a cloud session needs a branch.
    Returns (path, error)."""
    if github.token() and is_empty(repo):
        error = seed_empty_repo(repo)
        if error:
            return "", error
    path = projects_dir / repo.split("/")[-1]
    if (path / ".git").exists():
        has_head = subprocess.run(["git", "rev-parse", "-q", "--verify", "HEAD"], cwd=path,
                                  capture_output=True).returncode == 0
        if has_head:
            p = subprocess.run(["git", "pull", "-q", "--ff-only"], cwd=path, capture_output=True, text=True, timeout=300)
            if p.returncode != 0:   # diverged or detached: a cloud session only needs the remote branch
                subprocess.run(["git", "fetch", "-q", "origin"], cwd=path, capture_output=True, timeout=300)
            return str(path), ""
    if path.exists():
        # A clone of the repo while it was still empty, or a half-finished one: set it aside.
        path.rename(path.with_name(f"{path.name}.old-{int(time.time())}"))
    projects_dir.mkdir(parents=True, exist_ok=True)
    p = subprocess.run(["git", "clone", "-q", "--depth", "50", f"https://github.com/{repo}.git", str(path)],
                       capture_output=True, text=True, timeout=600)
    return (str(path), "") if p.returncode == 0 else ("", p.stderr.strip()[-300:] or f"git clone exited {p.returncode}")


def _screen_error(raw: bytes) -> str:
    """The real error from Claude Code's screen: the last line that reads like one, not whatever
    happened to be printed last."""
    lines = [ln.strip() for ln in ANSI.sub(b"", raw).decode(errors="ignore").splitlines()]
    lines = [ln for ln in lines if len(ln) > 3 and re.search(r"[A-Za-z]{3}", ln)]
    for ln in reversed(lines):
        if re.search(r"error|failed|denied|forbidden|not found|unauthori[sz]ed|\b4\d\d\b|log ?in|"
                     r"empty|no commits|permission|install|requires|not (?:a )?git|rate limit", ln, re.I):
            return ln[:300]
    return (lines[-1] if lines else "no output from Claude Code")[:300]


def launch(task: str, job_id: int, cwd: str, timeout: float = 240, log_file=None) -> tuple[str, str]:
    """Start a cloud session. Returns (session_url, error). Everything Claude Code showed goes to
    log_file (if given), so a failure can be read afterwards."""
    claude = shutil.which("claude")
    prompt = task + DONE_INSTRUCTIONS.format(job_id=job_id)
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.environ.update(COLUMNS="120", LINES="40")
        os.execvp(claude, [claude, "--cloud", prompt])
    out, started, last_key, result = b"", time.time(), 0.0, ("", "")
    try:
        while time.time() - started < timeout:
            ready, _, _ = select.select([fd], [], [], 1)
            if ready:
                try:
                    chunk = os.read(fd, 8192)
                except OSError:
                    chunk = b""
                if not chunk:   # Claude Code exited without giving a session link
                    result = ("", "Claude Code stopped: " + _screen_error(out))
                    break
                out += chunk
            match = SESSION_URL.search(out)
            if match:
                result = (match.group(0).decode(), "")
                break
            text = ANSI.sub(b"", out[-4000:]).decode(errors="ignore")
            flat = text.replace(" ", "")
            if re.search(r"failed|error|403|notlogged|requires", flat, re.I) and \
                    re.search(r"cloud ?session|error:", text, re.I):
                time.sleep(1)   # let the rest of the message arrive
                try:
                    while select.select([fd], [], [], 0.2)[0]:
                        more = os.read(fd, 8192)
                        if not more:
                            break
                        out += more
                except OSError:
                    pass
                result = ("", _screen_error(out))
                break
            # One-time first-run screens: theme, security notes, trust this folder.
            if not ready and time.time() - last_key > 3 and any(
                    k in flat for k in ("Entertoconfirm", "PressEnter", "Choosethetext", "Syntaxtheme")):
                if "trustthisfolder" in flat:
                    os.write(fd, b"\x1b[B")       # move to "Yes, I trust this folder"
                    time.sleep(0.4)
                os.write(fd, b"\r")
                last_key = time.time()
        else:
            result = ("", f"no session link after {int(timeout)} s; last on screen: {_screen_error(out)}")
        return result
    finally:
        try:
            os.kill(pid, 9)
        except OSError:
            pass
        try:
            os.waitpid(pid, 0)
        except OSError:
            pass
        if log_file:
            try:
                from pathlib import Path

                Path(log_file).parent.mkdir(parents=True, exist_ok=True)
                Path(log_file).write_text(f"cwd: {cwd}\nresult: {result}\n\n"
                                          + ANSI.sub(b"", out).decode(errors="ignore")[-20000:])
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
    created if needed. Returns (repo, error); the error says what GitHub actually answered."""
    tok = github.token()
    if not tok:
        return "", "no GitHub key"
    try:
        name = os.getenv("JARVIS_WORKSPACE_REPO") or f"{github.whoami(tok)}/jarvis-workspace"
    except Exception as e:  # noqa: BLE001
        return "", f"couldn't look up the GitHub account with my key ({e})"
    status, data = _gh("GET", f"/repos/{name}")
    if status == 200:
        name = (data or {}).get("full_name") or name
        if is_empty(name):
            error = seed_empty_repo(name)
            if error:
                return "", error
        return name, ""
    if status != 404:
        return "", f"couldn't check {name} (GitHub answered {status}: {(data or {}).get('message', '')})"
    status, data = _gh("POST", "/user/repos", {"name": name.split("/")[1], "private": True, "auto_init": True,
                                               "description": "Jarvis's private workspace for background jobs"})
    if status in (200, 201):
        time.sleep(3)
        return name, ""
    errors = json.dumps((data or {}).get("errors") or "") if isinstance(data, dict) else ""
    if status == 422 and "already exists" in errors:
        # It exists, but the key can't see it: a fine-grained key limited to some repositories.
        return "", (f"{name} exists but my GitHub key can't see it; give the key access to it "
                    "(GitHub, Settings, Developer settings, the key's repository access)")
    return "", (f"my GitHub key can't create {name} ({status}: {(data or {}).get('message', '')}); "
                "create it at github.com/new (Private, with a README)")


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
