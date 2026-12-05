"""The web app must say (and show) each answer exactly once.

Run:  python -m pytest tests/test_no_double_speech.py   (or: python tests/test_no_double_speech.py)
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jarvis import spoken  # noqa: E402


# -- which sentences are still to be said, after some were spoken while Claude was writing ---------

def test_final_answer_continues_what_was_streamed():
    streamed = ["Sure, sir."]
    assert spoken.unspoken(streamed, "Sure, sir. It's 12 degrees and cloudy.") == ["It's 12 degrees and cloudy."]


def test_text_said_before_a_tool_call_is_not_repeated():
    # Said before the search; the final answer restates it in the middle, not as its start.
    streamed = ["Yes, I can get your location.", "Let me test it now."]
    final = "Okay. Let me test it now. You're at the library on 5th Street."
    assert spoken.unspoken(streamed, final) == ["Okay.", "You're at the library on 5th Street."]


def test_repeat_hidden_inside_a_merged_chunk_is_caught():
    # Before: the final sentences were merged into ~220-character chunks and only then compared, so
    # "Let me check." inside "Let me check. The store closes at nine." was spoken again.
    streamed = ["Let me check."]
    final = "Right. Let me check. The store closes at nine."
    parts = spoken.group_for_speech(spoken.unspoken(streamed, final))
    assert " ".join(parts) == "Right. The store closes at nine."


def test_retried_stream_and_claude_repeating_itself():
    streamed = ["The meeting is at three."]
    final = "The meeting is at three. The meeting's at three. Bring the slides."
    assert spoken.unspoken(streamed, final) == ["Bring the slides."]


def test_nothing_streamed_says_everything_once():
    assert spoken.unspoken([], "One. Two.") == ["One.", "Two."]


# -- the server end to end: speech parts, and the answer not being announced again ------------------

def _app(monkeypatch, sentences: list[str], final: str):
    import jarvis.server as server
    from jarvis import runtime
    from jarvis.announcer import Announcer

    pushed: list[tuple[str, bool]] = []

    class FakeAnnouncer(Announcer):
        def push(self, text, silent=False, title="Jarvis"):
            pushed.append((text, silent))
            return True

    announcer = FakeAnnouncer()

    def ask(question, on_sentence=None):
        for s in sentences:
            if on_sentence:
                on_sentence(s)
        if sentences:
            time.sleep(0.5)   # Claude still writing the rest
        rt.recent.append({"you": question, "jarvis": final, "time": time.time()})
        return final

    rt = SimpleNamespace(brain=None, announcer=announcer, recent=[], dictation=None, ask=ask,
                         jobs=None, telegram=None, close=lambda: None, _whisper=None)
    monkeypatch.setattr(runtime, "build", lambda *a, **k: rt)
    monkeypatch.setattr(server, "synthesize_mp3", lambda text, voice: b"mp3:" + text.encode())
    monkeypatch.setenv("JARVIS_PRELOAD_WHISPER", "0")
    real_timer = threading.Timer
    monkeypatch.setattr(threading, "Timer", lambda delay, fn: real_timer(min(delay, 0.2), fn))
    import tempfile

    tmp = Path(tempfile.mkdtemp())
    config = SimpleNamespace(token="t", online_voice="en-GB-RyanNeural", user_name="sir", brain="api",
                             data_dir=tmp, projects_dir=tmp / "projects", whisper_model="tiny")
    from fastapi.testclient import TestClient

    return TestClient(server.create_app(config)), announcer, pushed


def _spoken_parts(client, speech_id: str) -> list[str]:
    from urllib.parse import unquote

    out = []
    for i in range(20):
        r = client.get(f"/api/speech/{speech_id}/{i}", headers={"X-Jarvis-Token": "t"})
        if r.status_code == 410:
            return out
        out.append(unquote(r.headers["X-Text"]))
    raise AssertionError("speech never ended")


def _wait_done(client, talk_id: str) -> dict:
    for _ in range(100):
        r = client.get(f"/api/talk/{talk_id}?wait=1", headers={"X-Jarvis-Token": "t"}).json()
        if r["status"] == "done":
            return r
    raise AssertionError("never finished")


def test_server_speaks_each_sentence_once(monkeypatch):
    client, _, _ = _app(monkeypatch, ["Let me check."], "Right. Let me check. The store closes at nine.")
    talk_id = client.post("/api/talk_text", json={"text": "when does the store close"},
                          headers={"X-Jarvis-Token": "t"}).json()["id"]
    result = _wait_done(client, talk_id)
    said = " ".join(_spoken_parts(client, result["speech_id"]))
    assert said == "Let me check. Right. The store closes at nine.", said
    assert said.count("Let me check") == 1


def test_answer_already_spoken_is_not_announced_again(monkeypatch):
    # The app spoke the answer with the screen locked, so it never collected the text. Before, the
    # server then announced it ("say" event) and the app said the whole answer again on return.
    client, announcer, pushed = _app(monkeypatch, ["It's sunny."], "It's sunny. High of 20.")
    talk_id = client.post("/api/talk_text", json={"text": "weather"}, headers={"X-Jarvis-Token": "t"}).json()["id"]
    for _ in range(100):   # the app starts speaking as soon as the first sentence exists...
        r = client.get(f"/api/talk/{talk_id}", headers={"X-Jarvis-Token": "t"}).json()
        if r.get("speech_id"):
            break
        time.sleep(0.02)
    _spoken_parts(client, r["speech_id"])   # ...and plays it all, but doesn't collect the text (hidden)
    time.sleep(1.5)   # the server's "app went away" timer
    assert not [e for e in announcer.events_since(0) if e["type"] == "say"], announcer.events_since(0)
    assert pushed and pushed[0][1] is True, pushed   # text to Telegram, silently
    result = _wait_done(client, talk_id)
    assert result["reply"] and not result["forwarded"]


def test_unheard_answer_is_announced_once_with_its_id(monkeypatch):
    # The app was closed before saying anything: the answer is announced, tagged with the request,
    # and collecting it afterwards says it's already been delivered (the app doesn't say it again).
    client, announcer, _ = _app(monkeypatch, [], "Done, sir.")
    talk_id = client.post("/api/talk_text", json={"text": "do it"}, headers={"X-Jarvis-Token": "t"}).json()["id"]
    for _ in range(50):
        time.sleep(0.1)
        says = [e for e in announcer.events_since(0) if e["type"] == "say"]
        if says:
            break
    assert len(says) == 1 and says[0]["talk"] == talk_id, says
    assert _wait_done(client, talk_id)["forwarded"] is True


def test_recent_other_leaves_out_the_apps_own_turns(monkeypatch):
    client, _, _ = _app(monkeypatch, [], "Hello.")
    talk_id = client.post("/api/talk_text", json={"text": "hi there"}, headers={"X-Jarvis-Token": "t"}).json()["id"]
    _wait_done(client, talk_id)
    h = {"X-Jarvis-Token": "t"}
    assert client.get("/api/recent", headers=h).json()["turns"]
    assert client.get("/api/recent?other=1", headers=h).json()["turns"] == []


def test_web_app_claims_each_answer_once():
    html = (Path(__file__).resolve().parents[1] / "jarvis" / "web" / "index.html").read_text()
    assert "function claimTalk" in html and "ev.talk && !claimTalk(ev.talk)" in html
    assert html.count("if (answerOnce(id, data, early))") == 2   # both the voice and the text paths
    assert html.count("/api/recent?other=1") == 2


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
