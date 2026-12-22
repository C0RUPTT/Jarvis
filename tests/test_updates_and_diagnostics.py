"""Updates install while the web app sits open, and the server can send its logs (Dec 2026).

The web app polls the server every few seconds while it's open and listening, which counted as
"in a conversation", so the updater kept putting updates off and the phone kept the old app. And the
server's logs couldn't be read from a Claude Code session; now a diagnostics report goes to the
private jarvis-workspace repo.

Run:  python -m pytest tests/test_updates_and_diagnostics.py
"""

from __future__ import annotations

import base64
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jarvis import admin, cloud, diagnostics, github  # noqa: E402


def rt(**kw):
    base = dict(brain=None, last_siri=0, recent=[], telegram=None, jobs=None,
                announcer=SimpleNamespace(web_talking_until=time.time() + 60))
    base.update(kw)
    return SimpleNamespace(**base)


def test_open_web_app_doesnt_block_updates():
    assert admin.is_busy(rt()) == ""


def test_real_exchange_still_blocks_a_restart():
    assert admin.is_busy(rt(recent=[{"time": time.time() - 20}])) == "mid-conversation"
    lock = mock.Mock(locked=lambda: True)
    assert admin.is_busy(rt(brain=SimpleNamespace(lock=lock))) == "answering you right now"


def test_secrets_never_leave_the_server():
    text = ("JARVIS_TELEGRAM_TOKEN=123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsawq\n"
            "Authorization: Bearer ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456\n"
            "GET /?token=s3cr3tvalue HTTP/1.1\nposted to ntfy.sh/jarvis-secret-topic-1234\n"
            "You (phone): 'What is 2 plus 2?'")
    out = diagnostics.scrub(text)
    for secret in ("AAHdqTcv", "ghp_ABC", "s3cr3tvalue", "jarvis-secret-topic"):
        assert secret not in out, out
    assert "What is 2 plus 2?" in out


def test_send_commits_report_to_private_workspace(tmp_path):
    calls = []

    def gh(method, path, body=None):
        calls.append((method, path, body))
        return (404, None) if method == "GET" else (201, {})
    with mock.patch.object(github, "token", return_value="x"), \
            mock.patch.object(cloud, "ensure_workspace", return_value=("C0RUPTT/jarvis-workspace", "")), \
            mock.patch.object(cloud, "_gh", gh), \
            mock.patch.object(diagnostics, "_journal", return_value="JARVIS: Four, sir. token=abcdef123456"):
        result = diagnostics.send(SimpleNamespace(data_dir=tmp_path), "test")
    assert "diagnostics/latest.md" in result, result
    puts = [c for c in calls if c[0] == "PUT"]
    assert puts[0][1] == "/repos/C0RUPTT/jarvis-workspace/contents/diagnostics/latest.md"
    report = base64.b64decode(puts[0][2]["content"]).decode()
    assert "Four, sir." in report and "abcdef123456" not in report and "## Version and updates" in report
    assert all("C0RUPTT/Jarvis/" not in c[1] for c in calls), "never the public Jarvis repo"


def test_automatic_reports_are_rate_limited(monkeypatch):
    monkeypatch.setattr(diagnostics, "_last", [0.0])
    with mock.patch.object(diagnostics, "send"):
        assert diagnostics.send_soon(None, "first") is True
        assert diagnostics.send_soon(None, "second") is False


# --- from the live server's log, Dec 22 ------------------------------------------------------------
from jarvis import claude_code_brain  # noqa: E402


def _brain(tmp_path, said):
    b = object.__new__(claude_code_brain.ClaudeCodeBrain)
    b.state_dir = tmp_path
    b.ctx = SimpleNamespace(announce=lambda text, **k: said.append(text))
    return b


def test_login_ending_is_announced_once_a_day_with_the_fix(tmp_path):
    said = []
    b = _brain(tmp_path, said)
    line = ("Warning: this sign-in can end at any time from now until 2026-12-24. Renewing it does not move "
            "that date. Run claude auth login now, or use claude setup-token for unattended jobs.")
    far = line.replace("2026-12-24", "2099-01-01")
    b._check_login(far)
    b._check_login(far)
    assert len(said) == 1 and "2099-01-01" in said[0] and "HEAD/login|bash" in said[0]
    b._check_login("ordinary output")
    assert len(said) == 1
    b._check_login(line.replace("2026-12-24", "2000-01-01"))   # in its last days: told (daily)
    assert len(said) == 2
    b._check_login("Invalid API key · Please run /login")
    assert len(said) == 3 and "has ended" in said[2] and b._login_ended


def test_connected_apps_dont_restart_the_conversation_every_message(tmp_path):
    b = _brain(tmp_path, [])
    b._too_long, b._base_context = False, 0
    # A fresh conversation: ~100k tokens of connected-app tools; the turn total (3 tool steps) is 300k.
    b._last_context, b.last_usage = 100_000, {"input_tokens": 300_000}
    b._note_size(fresh=True)
    assert not b._too_long
    b._last_context = 140_000          # a few exchanges later: grown 40k
    b._note_size()
    assert not b._too_long
    b.ctx.config = SimpleNamespace(data_dir=tmp_path)
    with mock.patch("jarvis.history.since", return_value=[]), mock.patch("jarvis.history.summarize", return_value=""):
        b._last_context = 195_000      # grown 95k: now it's time for a fresh one
        b._note_size()
    assert b._too_long


def test_a_command_is_never_run_twice():
    from jarvis import admin, telegram

    calls = []

    def update():
        calls.append(1)
        raise TypeError("a bug inside the command")

    try:
        admin.call_command({"update": update}, "update")
    except TypeError:
        pass
    assert calls == [1]
    bot = object.__new__(telegram.TelegramBot) if hasattr(telegram, "TelegramBot") else None
    if bot is not None:
        sent = []
        bot.user_id, bot.commands, bot.secret_commands = 5, {"update": update, "city": lambda arg="": f"city {arg}"}, set()
        bot.send = lambda text, silent=False: sent.append(text)
        try:
            bot._handle({"message": {"from": {"id": 5}, "text": "/update"}})
        except TypeError:
            pass
        assert calls == [1, 1]
        bot._handle({"message": {"from": {"id": 5}, "text": "/city@C0RUPTT_Jarvis_Bot Dallas"}})
        assert sent[-1] == "city Dallas"
