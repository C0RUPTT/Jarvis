"""Startup self-test used before accepting an update: everything Jarvis does at startup that could
crash (imports, every tool, Telegram commands, persona, the web app), without touching the network
or the running Jarvis. Exit code 0 = safe to restart into this version.

    python -m jarvis.selftest
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace


def main() -> int:
    import jarvis.runtime  # noqa: F401
    import jarvis.server   # noqa: F401
    import jarvis.telegram  # noqa: F401
    from jarvis import admin, fastpath, persona, tools

    tools.load_all()
    assert len(tools.definitions()) > 10, "tools failed to load"
    tmp = Path(tempfile.mkdtemp())
    cfg = SimpleNamespace(token="t", port=8765, notify_token="n", notify_topic="x", data_dir=tmp,
                          projects_dir=tmp / "p", user_name="sir")
    cmds = admin.commands(cfg, None, None)
    assert "status" in cmds and "update" in cmds, "telegram commands missing"
    persona.build_persona(SimpleNamespace(user_name="sir", data_dir=tmp), talker=True)
    assert fastpath.handle("what's the capital of France?", None) is None
    html = (Path(jarvis.server.__file__).parent / "web" / "index.html").read_text()
    assert "<script>" in html
    # the HUD: its script is there, and its data snapshot builds (with and without jobs)
    from jarvis import hud
    from jarvis.jobs import Job, update_steps

    assert "export async function start" in (Path(jarvis.server.__file__).parent / "web" / "hud.js").read_text()
    steps = update_steps([], "TodoWrite", {"todos": [{"content": "a", "status": "completed"},
                                                     {"content": "b", "activeForm": "Doing b", "status": "in_progress"}]})
    assert steps == [{"text": "a", "status": "completed"}, {"text": "Doing b", "status": "in_progress"}], steps
    job = Job(id=1, task="Build a thing\n\n---\nInstructions", status="running", started=1.0, steps=steps)
    announcer = SimpleNamespace(mode="normal", night=False, _held=[])
    snap = hud.snapshot(SimpleNamespace(user_name="sir", data_dir=tmp), SimpleNamespace(jobs={1: job}), announcer)
    assert snap["jobs"][0]["title"] == "Build a thing" and snap["jobs"][0]["done"] == 1, snap["jobs"]
    assert hud.snapshot(SimpleNamespace(user_name="sir", data_dir=tmp), None, announcer)["jobs"] == []
    assert hud.demo()["jobs"]
    # jobs: never run locally on a 1 GB server (it starves the conversation); a failure names the
    # real cloud error. A stuck conversation turn has a hard time limit.
    from jarvis.jobs import JobRunner, failure_message
    from jarvis import claude_code_brain

    assert not JobRunner.local_jobs_allowed(960) and JobRunner.local_jobs_allowed(4000)
    assert 0 < claude_code_brain.TURN_LIMIT <= 300 and claude_code_brain.TURN_TIMEOUT <= 90
    assert "403" in failure_message("Claude Code said: 403", 100, 320)
    # pictures and video both ways: the tools are registered and the HUD has the screen and camera
    from jarvis import media

    assert "show_on_screen" in tools._TOOLS and "look_at_attachment" in tools._TOOLS, "media tools missing"
    assert media.youtube_id("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    hud_js = (Path(jarvis.server.__file__).parent / "web" / "hud.js").read_text()
    assert "hudScreen" in hud_js and "/api/attach" in hud_js, "HUD screen/camera missing"
    # shopping: tools registered, Walmart links built, setup page present
    from jarvis import shopping

    assert {"fredmeyer_search", "fredmeyer_add_to_cart", "walmart_cart_link", "shopping_setup"} <= set(tools._TOOLS)
    link, bad = shopping.walmart_cart_link([{"item": "https://www.walmart.com/ip/Paper-Towels/123456789", "quantity": 2}])
    assert link.endswith("123456789|2") and not bad, link
    assert (Path(jarvis.server.__file__).parent / "web" / "kroger.html").exists(), "shopping setup page missing"
    # shopping compares stores first: marketplace sellers and late shipping are dropped, fewest stores
    # win when prices are close, and no cart is filled before a store choice (dev request #7)
    assert {"shopping_compare", "shopping_choose_store", "shopping_check_link"} <= set(tools._TOOLS)
    plan = shopping.plan_stores([
        {"name": "a", "offers": [{"store": "walmart", "price": 5.0, "pickup": True},
                                 {"store": "fredmeyer", "price": 4.8, "pickup": True}]},
        {"name": "b", "offers": [{"store": "walmart", "price": 3.0, "sold_by_store": False},
                                 {"store": "walmart", "price": 3.5, "pickup": True},
                                 {"store": "target", "price": 2.0, "arrives": "2031-01-09"}]}], "2031-01-02")
    assert plan["stores"] == ["walmart"] and abs(plan["total"] - 8.5) < 0.01, plan
    assert "compare prices first" in shopping.store_allowed(tmp, "walmart")
    assert shopping.store_allowed(tmp, "walmart", user_named_store=True) == ""
    assert shopping.parse_product_page("walmart", "Sold and shipped by GadgetHub LLC.")["sold_by_store"] is False
    # calendar feeds: tools registered; a tiny feed parses with its recurring event expanded
    from jarvis import calfeeds

    assert {"add_calendar_feed", "sync_calendar_feeds", "remove_calendar_feed"} <= set(tools._TOOLS)
    from datetime import datetime as _dt, timezone as _tz

    sample = (b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:x\r\nDTSTART:20300107T170000Z\r\n"
              b"DTEND:20300107T230000Z\r\nRRULE:FREQ=WEEKLY;COUNT=2\r\nSUMMARY:Shift\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    assert len(calfeeds.occurrences(sample, _dt(2030, 1, 1, tzinfo=_tz.utc))) == 2
    assert calfeeds.normalize_url("webcal://x.test/a.ics") == "https://x.test/a.ics"
    # every Telegram command is also a tool; Telegram messages can be sent from any channel
    assert {"run_jarvis_command", "list_jarvis_commands", "send_telegram_message", "jarvis_dev_status"} <= set(tools._TOOLS)
    assert admin.call_command({"x": lambda arg="": "got " + arg}, "x", "y") == "got y"
    assert admin.is_busy(SimpleNamespace(brain=None, last_siri=0, announcer=None, recent=[], telegram=None, jobs=None)) == ""
    # Jarvis development requests: tracked, shown in the HUD, finished by the session's reply
    from jarvis import claude_sessions, devwork

    claude_sessions.register(tmp, "Jarvis", "session_dev1")
    claude_sessions.seen(tmp, "jarvis-workspace", "session_ws1", "job reply")
    assert claude_sessions.dev_session(tmp)["id"] == "session_dev1"
    assert claude_sessions.find(tmp, "Jarvis")["id"] == "session_dev1", "Jarvis matched a workspace session"
    req = devwork.add(tmp, "Show Jarvis work in the web app. More detail.", session="session_dev1")
    assert req["title"] == "Show Jarvis work in the web app" and req["url"].endswith("session_dev1")
    assert devwork.progress(tmp, req["id"], {"line": "Bash: python -m jarvis.selftest"})
    assert devwork.view(tmp)[0]["note"] == "Running Jarvis's self-test"
    done = devwork.session_finished(tmp, "session_dev1", f"Pushed it. dev request #{req['id']} is done.")
    assert done and devwork.view(tmp)[0]["status"] == "done", devwork.view(tmp)
    assert devwork.question_in("Built it. Do you want it on the HUD too?").endswith("too?")
    assert "function flow(" in hud_js, "HUD orbits are not the Light stream style"
    assert "function orbitsFor" in hud_js and "DEV #" in hud_js, "dev requests missing from the HUD globe"
    assert "dev" in hud.snapshot(SimpleNamespace(user_name="sir", data_dir=tmp), None, announcer)
    # web app speech: a sentence said before a tool call is never said again in the final answer
    from jarvis import spoken

    assert spoken.unspoken(["Let me check."], "Right. Let me check. It's nine.") == ["Right.", "It's nine."]
    # a dev request whose Claude Code session was archived in the Claude app is done, not "working"
    from jarvis import session_sweep

    gone = devwork.add(tmp, "Closed in the app.", session="session_closed1")
    session_sweep.sweep(tmp, None, state=lambda sid: "archived" if sid == "session_closed1" else "active")
    assert next(i for i in devwork.load(tmp) if i["id"] == gone["id"])["status"] == "done"
    # diagnostics: the report builds here, and keys are blanked out before it leaves the server
    from jarvis import diagnostics

    assert "[hidden]" in diagnostics.scrub("JARVIS_TOKEN=abcdef123456") and "abcdef123456" not in diagnostics.scrub(
        "Bearer abcdef123456789")
    assert "## Memory" in diagnostics.report(SimpleNamespace(data_dir=tmp), "selftest")
    assert "diagnostics" in admin.commands(cfg, None, None)
    # updates aren't put off just because the web app is open and listening
    assert admin.is_busy(SimpleNamespace(brain=None, last_siri=0, recent=[], telegram=None, jobs=None,
                                         announcer=SimpleNamespace(web_talking_until=time.time() + 60))) == ""
    print("selftest ok")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        print(f"selftest FAILED: {e}")
        sys.exit(1)
