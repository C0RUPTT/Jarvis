"""Self-improvement: "let's fix that gap" sends a precise change request to the Jarvis development
session (the Claude Code session that builds Jarvis), or starts a coding job on the Jarvis repo.
The finished change is pushed to the branch this server runs, and Jarvis's auto-updater installs it
(after its startup self-test, with automatic rollback if anything breaks)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from . import tool

ROOT = Path(__file__).resolve().parent.parent.parent


def _branch() -> str:
    explicit = os.getenv("JARVIS_SELF_BRANCH")
    if explicit:
        return explicit
    p = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    return p.stdout.strip() or "main"


def _repo() -> str:
    explicit = os.getenv("JARVIS_REPO")
    if explicit:
        return explicit
    p = subprocess.run(["git", "remote", "get-url", "origin"], cwd=ROOT, capture_output=True, text=True)
    url = p.stdout.strip().removesuffix(".git")
    return "/".join(url.split("/")[-2:]) if "github.com" in url else "C0RUPTT/Jarvis"


@tool(
    "improve_jarvis",
    "Improve Jarvis itself: use when the user says 'let's fix that', 'fix that gap', 'improve yourself "
    "so...', or agrees when you offer to fix something you handled badly. Describe concretely what "
    "went wrong (quote what happened in this conversation) and exactly what should happen instead. "
    "Before calling it, read the plan back in one sentence and get a yes.",
    {
        "problem": {"type": "string", "description": "What went wrong or is missing, with specifics"},
        "desired": {"type": "string", "description": "What Jarvis should do instead"},
    },
    ["problem", "desired"],
)
def improve_jarvis(ctx, problem: str, desired: str):
    from .. import claude_sessions, devwork

    branch, repo = _branch(), _repo()
    data_dir = ctx.config.data_dir
    dev = claude_sessions.dev_session(data_dir)
    entry = devwork.add(data_dir, desired, via="session" if dev else "job", session=dev["id"] if dev else "")
    request = (
        "Jarvis improvement request from the user, sent by voice through Jarvis.\n\n"
        f"What went wrong: {problem}\n\nWhat should happen instead: {desired}\n\n"
        f"Please implement this in the Jarvis repo ({repo}), run `python -m jarvis.selftest` plus a "
        f"focused test of the change, then commit and push to the branch the server runs: {branch}. "
        "Once it's pushed, Jarvis installs it by itself as soon as nobody is mid-conversation (it rolls "
        "back if the self-test fails), so don't tell the user to send /update. If the user needs to do "
        "anything on their phone, say so. Finish with a two-sentence summary written to be read aloud, "
        f"and mention 'dev request #{entry['id']}' in it.\n\n"
        f"(Progress tracking for Jarvis's dashboard: {devwork.marker(entry['id'])})"
    )
    if dev:
        error = claude_sessions.send(dev["id"], request)
        if not error:
            rt = ctx.extras.get("runtime")
            if rt is not None:
                rt.await_reply(dev["id"])
            return (f"Sent to the Jarvis development session (dev request #{entry['id']}); you can follow it "
                    "in the web app, and its reply will be read out when it's done.")
    jobs = ctx.extras.get("jobs")
    if jobs is None:
        devwork._update(data_dir, entry["id"], status="failed", note="Couldn't reach the Jarvis session.")
        return "I couldn't reach the Jarvis session, and background jobs aren't available here."
    job = jobs.submit(request, repo=repo)
    devwork.attach_job(data_dir, entry["id"], job.id)
    return f"Started job {job.id} on {repo} to make the change; you can follow it in the web app, and you'll hear when it's done."
