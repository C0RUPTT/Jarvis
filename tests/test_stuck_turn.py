"""A simple question must never "think forever" (Dec 2026).

A conversation turn that never finishes (a connected app's tool that never answers, API retries)
kept Claude Code printing status lines, so the old silence timer never fired: the turn ran forever and
every later question waited behind it. Now a turn has a hard time limit, the stuck `claude` is
stopped, and the next question starts fresh and gets answered.

Run:  python -m pytest tests/test_stuck_turn.py
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

from jarvis import claude_code_brain  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_connectors_and_previews import make_brain, sent  # noqa: E402

# Like the real thing when stuck: answers status checks, then for a "hang" message keeps printing
# status lines every 0.2 s and never sends a result. Other messages are answered at once.
HANGING_CLAUDE = r'''
import json, sys, time
script = json.loads(sys.argv[1])
for line in sys.stdin:
    msg = json.loads(line)
    if msg.get("type") == "control_request":
        print(json.dumps({"type": "control_response", "response": {"subtype": "success",
              "request_id": msg["request_id"], "response": {"mcpServers": []}}}), flush=True)
        continue
    text = msg["message"]["content"]
    with open(script["log"], "a") as f:
        f.write(json.dumps(text) + "\n")
    if "hang" in text:
        while True:
            print(json.dumps({"type": "system", "subtype": "status", "status": "requesting"}), flush=True)
            time.sleep(0.2)
    print(json.dumps({"type": "result", "result": "Four, sir.", "session_id": "s2",
                      "usage": {"input_tokens": 10}}), flush=True)
'''


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(claude_code_brain, "CONNECTOR_WAIT", 0)
    monkeypatch.setattr(claude_code_brain, "TURN_LIMIT", 2.0)
    monkeypatch.setattr(claude_code_brain, "TURN_TIMEOUT", 60)   # status lines keep the silence timer happy
    monkeypatch.setattr(claude_code_brain.ClaudeCodeBrain, "_note_size", lambda self, fresh=False: None)
    monkeypatch.setattr(claude_code_brain.metrics, "record", lambda *a, **k: None)


def hanging_brain(tmp_path):
    brain, log = make_brain(tmp_path, [])
    fake = tmp_path / "hanging_claude.py"
    fake.write_text(HANGING_CLAUDE)
    script = json.dumps({"log": str(log)})
    brain._command = lambda resume: [sys.executable, str(fake), script]
    return brain, log


def test_stuck_turn_stops_and_next_question_is_answered(tmp_path):
    brain, log = hanging_brain(tmp_path)
    try:
        started = time.monotonic()
        assert brain.ask("hang please") == claude_code_brain.TOO_LONG
        assert time.monotonic() - started < 6, "the turn limit didn't stop a stuck turn"
        started = time.monotonic()
        assert brain.ask("What's 2 plus 2?") == "Four, sir."
        assert time.monotonic() - started < 6
        # the next question went to a fresh `claude`, not the stuck one
        assert len(sent(log)) == 2 and "2 plus 2" in sent(log)[1]
    finally:
        brain.close()


def test_question_waiting_behind_a_stuck_turn_is_answered(tmp_path, monkeypatch):
    brain, log = hanging_brain(tmp_path)
    monkeypatch.setattr(claude_code_brain, "TURN_LIMIT", 30.0)   # the stuck turn would run 30 s...
    monkeypatch.setattr(claude_code_brain.ClaudeCodeBrain, "_lock_wait", lambda self: 1.0)   # ...but a new question won't wait that long
    try:
        first = {}
        t = threading.Thread(target=lambda: first.update(reply=brain.ask("hang please")))
        t.start()
        time.sleep(0.5)
        started = time.monotonic()
        assert brain.ask("What's 2 plus 2?") == "Four, sir."
        assert time.monotonic() - started < 8
        t.join(5)
        assert first["reply"] == claude_code_brain.TOO_LONG   # the old question isn't asked again
        assert sum("hang" in m for m in sent(log)) == 1
    finally:
        brain.close()
