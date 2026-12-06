"""A job or dev request whose Claude Code session the user archived or deleted is done, not
"working" forever (dev request #4).

Run:  python -m pytest tests/test_session_closed.py
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from jarvis import cloud, devwork, session_sweep  # noqa: E402


@pytest.fixture
def api(monkeypatch):
    """A fake sessions API: {session id: 'archived' | 'idle' | 404 | 401}."""
    sessions: dict = {}
    seen: list = []

    def urlopen(req, timeout=0):
        sid = req.full_url.rsplit("/", 1)[-1]
        seen.append((sid, dict(req.header_items())))
        answer = sessions.get(sid, 404)
        if isinstance(answer, int):
            raise urllib.error.HTTPError(req.full_url, answer, "x", {}, io.BytesIO(b"{}"))
        return io.BytesIO(json.dumps({"id": sid, "status": answer}).encode())

    monkeypatch.setattr(cloud.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(cloud, "_claude_login", lambda: ("tok", "org-1"))
    monkeypatch.setattr(cloud, "_states", {})
    monkeypatch.setattr(cloud, "_api_ok", [False])
    return sessions, seen


def test_session_state(api):
    sessions, seen = api
    sessions.update(session_gone=404, session_arch="archived", session_live="idle", session_noauth=401)
    assert cloud.session_state("session_gone") == ""          # a 404 before the API ever answered: not trusted
    assert cloud.session_state("https://claude.ai/code/session_live") == "active"
    assert cloud.session_state("session_arch") == "archived"
    assert cloud.session_state("session_gone") == "deleted"   # now it is
    assert cloud.session_state("session_noauth") == ""        # login trouble changes nothing
    assert cloud.session_state("not-a-session") == ""
    headers = dict(seen[1][1])
    assert headers["Authorization"] == "Bearer tok" and headers["X-organization-uuid"] == "org-1"
    assert headers["Anthropic-beta"] == "ccr-byoc-2025-07-29"


def test_no_login_changes_nothing(monkeypatch):
    monkeypatch.setattr(cloud, "_claude_login", lambda: ("", ""))
    monkeypatch.setattr(cloud, "_states", {})
    assert cloud.session_state("session_x") == ""


def _dev(tmp):
    a = devwork.add(tmp, "Fix the thing.", session="session_arch")
    b = devwork.add(tmp, "Another thing.", session="session_arch")
    devwork._update(tmp, b["id"], status="waiting", question="Want it on the HUD too?")
    c = devwork.add(tmp, "Still going.", session="session_live")
    return a, b, c


def test_dev_requests_of_an_archived_session_are_done(api):
    sessions, _ = api
    sessions.update(session_arch="archived", session_live="idle")
    tmp = Path(tempfile.mkdtemp())
    a, b, c = _dev(tmp)
    assert sorted(session_sweep.sweep(tmp)) == sorted([f"dev request #{a['id']}", f"dev request #{b['id']}"])
    assert session_sweep.sweep(tmp) == []   # nothing more to close
    status = {i["id"]: i for i in devwork.load(tmp)}
    assert status[a["id"]]["status"] == "done" and "archived" in status[a["id"]]["note"]
    assert status[b["id"]]["status"] == "done" and status[b["id"]]["question"] == ""
    assert status[c["id"]]["status"] == "working"
    assert "done" in devwork.describe(tmp)


def test_stuck_job_from_before_is_cleared_and_not_announced(api):
    sessions, _ = api
    sessions.update(session_job="archived", session_other="idle")
    tmp = Path(tempfile.mkdtemp())
    # Jobs left "running" from before this fix (as saved on the server), one still really running.
    (tmp / "jobs.json").write_text(json.dumps([
        {"id": 7, "task": "Build it", "status": "running", "started": 1.0, "cloud_url": "https://claude.ai/code/session_job",
         "repo": "me/app", "milestone": "Add the page"},
        {"id": 8, "task": "Other", "status": "running", "started": 1.0, "cloud_url": "https://claude.ai/code/session_other",
         "repo": "me/app"},
    ]))
    from jarvis.jobs import JobRunner

    finished = []
    runner = JobRunner(tmp, tmp / "projects", "sonnet", "auto", on_finished=finished.append)
    changed = session_sweep.sweep(tmp, runner)
    assert changed == ["job #7 (archived session)"], changed
    assert runner.jobs[7].status == "done" and "archived" in runner.jobs[7].result and "Add the page" in runner.jobs[7].result
    assert runner.jobs[8].status == "running"
    assert finished == []   # the user closed it themselves: no "job done" announcement
    saved = {j["id"]: j["status"] for j in json.loads((tmp / "jobs.json").read_text())}
    assert saved == {7: "done", 8: "running"}
    # a dev request run as that job shows as done too
    req = devwork.add(tmp, "Jarvis change.", via="job", job=7)
    assert next(i for i in devwork.view(tmp, runner) if i["id"] == req["id"])["status"] == "done"


def test_deleted_session_counts_once_the_api_is_known_to_answer(api, monkeypatch):
    sessions, _ = api
    sessions.update(session_recent="idle")        # a recent session the server knows: the API answers
    tmp = Path(tempfile.mkdtemp())
    from jarvis import claude_sessions

    claude_sessions.seen(tmp, "Jarvis", "session_recent", "hi")
    req = devwork.add(tmp, "Gone now.", session="session_deleted")
    assert session_sweep.sweep(tmp) == [f"dev request #{req['id']}"]
    assert "deleted" in devwork.load(tmp)[0]["note"]


def test_api_down_changes_nothing(monkeypatch):
    def urlopen(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 404, "x", {}, io.BytesIO(b""))   # every call 404s

    monkeypatch.setattr(cloud.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(cloud, "_claude_login", lambda: ("tok", ""))
    monkeypatch.setattr(cloud, "_states", {})
    monkeypatch.setattr(cloud, "_api_ok", [False])
    tmp = Path(tempfile.mkdtemp())
    devwork.add(tmp, "Keep me.", session="session_a")
    assert session_sweep.sweep(tmp) == []
    assert devwork.load(tmp)[0]["status"] == "working"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
