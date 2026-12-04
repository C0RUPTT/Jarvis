"""Startup self-test used before accepting an update: everything Jarvis does at startup that could
crash (imports, every tool, Telegram commands, persona, the web app), without touching the network
or the running Jarvis. Exit code 0 = safe to restart into this version.

    python -m jarvis.selftest
"""

from __future__ import annotations

import sys
import tempfile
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
    # calendar feeds: tools registered; a tiny feed parses with its recurring event expanded
    from jarvis import calfeeds

    assert {"add_calendar_feed", "sync_calendar_feeds", "remove_calendar_feed"} <= set(tools._TOOLS)
    from datetime import datetime as _dt, timezone as _tz

    sample = (b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:x\r\nDTSTART:20300107T170000Z\r\n"
              b"DTEND:20300107T230000Z\r\nRRULE:FREQ=WEEKLY;COUNT=2\r\nSUMMARY:Shift\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    assert len(calfeeds.occurrences(sample, _dt(2030, 1, 1, tzinfo=_tz.utc))) == 2
    assert calfeeds.normalize_url("webcal://x.test/a.ics") == "https://x.test/a.ics"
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
