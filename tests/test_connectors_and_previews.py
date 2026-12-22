"""Connected apps on the first message, previews kept across conversations, no false "done"
(dev request #5).

Run:  python -m pytest tests/test_connectors_and_previews.py
"""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from jarvis import claude_code_brain, previews  # noqa: E402

UPWORK_PREVIEW = "mcp__claude_ai_Upwork__preview_profile_update"
UPWORK_CONFIRM = "mcp__claude_ai_Upwork__confirm_profile_update"

# A stand-in for `claude -p --input-format stream-json`: Upwork is "pending" for its first few status
# checks, then connected. Each user message gets the reply scripted for it in FAKE_SCRIPT.
FAKE_CLAUDE = r'''
import json, sys
script = json.loads(sys.argv[1])
checks = 0
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("type") == "control_request":
        checks += 1
        status = "pending" if checks <= script["pending_checks"] else "connected"
        servers = [{"name": "jarvis", "status": "connected"}, {"name": "claude.ai Upwork", "status": status}]
        print(json.dumps({"type": "control_response", "response": {"subtype": "success",
              "request_id": msg["request_id"], "response": {"mcpServers": servers}}}), flush=True)
        continue
    text = msg["message"]["content"]
    with open(script["log"], "a") as f:
        f.write(json.dumps(text) + "\n")
    turn = script["turns"].pop(0)
    for i, call in enumerate(turn.get("calls", [])):
        print(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"t{i}", "name": call["name"], "input": call["input"]}]}}), flush=True)
        print(json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": [{"type": "text", "text": call["result"]}],
             "is_error": call.get("error", False)}]}}), flush=True)
    print(json.dumps({"type": "result", "result": turn["reply"], "session_id": "s1",
                      "usage": {"input_tokens": 10}}), flush=True)
'''


def make_brain(tmp_path: Path, turns: list[dict], pending_checks: int = 0) -> tuple:
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE_CLAUDE)
    log = tmp_path / "sent.log"
    script = json.dumps({"turns": turns, "pending_checks": pending_checks, "log": str(log)})
    brain = object.__new__(claude_code_brain.ClaudeCodeBrain)
    brain.ctx = SimpleNamespace(config=SimpleNamespace(workdir=str(tmp_path), data_dir=tmp_path))
    brain.on_interim = lambda text: None
    brain.state_dir = tmp_path / "claude-code"
    brain.state_dir.mkdir(exist_ok=True)
    brain.session_file = brain.state_dir / "session-id"
    brain.proc, brain.lines, brain.lock = None, queue.Queue(), threading.Lock()
    brain.last_usage, brain.connectors = None, []
    brain._new_conversation, brain._first_note, brain._calls, brain._confirmed = False, "", {}, False
    brain._abort, brain._stuck = threading.Event(), False
    brain._command = lambda resume: [sys.executable, str(fake), script]
    return brain, log


def sent(log: Path) -> list[str]:
    return [json.loads(line) for line in log.read_text().splitlines()]


def preview_result(pid="pv_123", minutes=15):
    expires = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + minutes * 60))
    return json.dumps({"preview_id": pid, "type": "education", "organization": "Freelancer profile",
                       "summary": "Add BSc Computer Science, Example University, 2018-2022",
                       "expires_at": expires})


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(claude_code_brain, "CONNECTOR_WAIT", 10)
    monkeypatch.setattr(claude_code_brain.ClaudeCodeBrain, "_note_size", lambda self, fresh=False: None)
    monkeypatch.setattr(claude_code_brain.metrics, "record", lambda *a, **k: None)


def test_first_message_waits_for_connectors_to_connect(tmp_path):
    brain, log = make_brain(tmp_path, [{"reply": "Upwork's here."}], pending_checks=3)
    try:
        assert brain.ask("Update my Upwork education") == "Upwork's here."
        assert brain.connectors == ["claude.ai Upwork (connected)"]
        assert "still loading" not in sent(log)[0]          # it waited instead of saying so
        assert json.loads((brain.state_dir / "connectors.json").read_text()) == ["claude.ai Upwork"]
    finally:
        brain.close()


def test_connector_still_loading_is_said_not_no_connection(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_code_brain, "CONNECTOR_WAIT", 0.6)
    brain, log = make_brain(tmp_path, [{"reply": "Still connecting."}], pending_checks=99)
    try:
        brain.ask("Update my Upwork education")
        first = sent(log)[0]
        assert "Connected apps still loading: claude.ai Upwork" in first
        assert "never say there's no connection" in first
    finally:
        brain.close()


def test_pending_preview_carries_over_to_a_fresh_conversation(tmp_path):
    turns = [{"reply": "It's prepared: your degree goes in the Education section. Shall I save it?",
              "calls": [{"name": UPWORK_PREVIEW, "input": {"section": "education"}, "result": preview_result()}]}]
    brain, log = make_brain(tmp_path, turns)
    try:
        brain.ask("Add my degree to my Upwork education")
    finally:
        brain.close()
    assert [p["id"] for p in previews.pending(brain.state_dir)] == ["pv_123"]

    # The conversation is refreshed (new process, no resume): the preview comes along.
    turns = [{"reply": "Saved to your Upwork profile.",
              "calls": [{"name": UPWORK_CONFIRM, "input": {"preview_id": "pv_123"},
                         "result": json.dumps({"status": "applied"})}]}]
    brain2, log2 = make_brain(tmp_path, turns)
    brain2.reset = lambda: None
    brain2.session_file.unlink(missing_ok=True)
    try:
        assert brain2.ask("yes") == "Saved to your Upwork profile."
    finally:
        brain2.close()
    first = sent(log2)[-1]
    assert "preview_id pv_123" in first and "education" in first and "Freelancer profile" in first
    assert "expires in 1" in first and "NOT saved" in first and first.rstrip().endswith("yes")
    assert previews.pending(brain.state_dir) == []          # confirmed: no longer waiting


def test_never_says_done_when_only_previewed(tmp_path):
    turns = [{"reply": "I can do it for you, and it's ready to go.",
              "calls": [{"name": UPWORK_PREVIEW, "input": {}, "result": preview_result("pv_9")}]}]
    brain, _ = make_brain(tmp_path, turns)
    try:
        reply = brain.ask("Update my Upwork education")
    finally:
        brain.close()
    assert reply.endswith("nothing's saved yet: it goes through once you say yes.")


def test_preview_helpers():
    now = 1_000_000.0
    items = previews.extract(UPWORK_PREVIEW, {"org": "Acme"}, "Preview ready. preview_id: abc-123", now)
    assert items[0]["id"] == "abc-123" and items[0]["org"] == "Acme"
    assert items[0]["expires"] == now + 15 * 60 and items[0]["type"] == "Upwork: preview profile update"
    nested = json.dumps({"data": {"previewId": "x1", "expires_in": 60}})
    assert previews.extract("t", {}, nested, now)[0]["expires"] == now + 60
    assert previews.extract("t", {}, json.dumps({"ok": True}), now) == []
    assert not previews.claims_done("It's prepared; say yes and I'll save it.")
    assert previews.claims_done("Done it, your education has been updated.")


def test_expired_and_failed_previews(tmp_path):
    now = 1_000_000.0
    previews.note_call(tmp_path, UPWORK_PREVIEW, {}, json.dumps({"preview_id": "old", "expires_in": 60}), now=now)
    assert previews.pending(tmp_path, now + 61) == [] and previews.carry_note(tmp_path, now + 61) == ""
    previews.note_call(tmp_path, UPWORK_PREVIEW, {}, json.dumps({"preview_id": "p2"}), now=now)
    # a confirm that failed for another reason leaves it waiting; an expired one is dropped
    previews.note_call(tmp_path, UPWORK_CONFIRM, {"preview_id": "p2"}, "rate limited", is_error=True, now=now)
    assert [p["id"] for p in previews.pending(tmp_path, now)] == ["p2"]
    previews.note_call(tmp_path, UPWORK_CONFIRM, {"preview_id": "p2"}, "preview expired", is_error=True, now=now)
    assert previews.pending(tmp_path, now) == []
