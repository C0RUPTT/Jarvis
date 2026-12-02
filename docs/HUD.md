# The HUD: see what Jarvis is working on

A holographic view in the Jarvis web app. It is the app's home screen: opening the app shows the HUD.
The old talk, dashboard and new-chat views are still there at `#dash` (add it to the end of the app's
link); from there **HUD** at the top comes back.

- **The core.** It glows, turns and reacts to the conversation: it swells with your voice while
  listening, spins faster while thinking, pulses while Jarvis speaks and dims in standby or night
  mode. Tap it to talk, just like the normal orb.
- **One ring per background job.** The bright arc is how far through its to-do list the job is
  ("#30 · 2/5"). A job that hasn't shared its steps yet shows a sweeping arc. Queued jobs are dim
  dashed rings. When a job finishes, its ring flashes gold and "JOB 30 COMPLETE" appears.
- **Operations.** Each job with its step bar, "Step 3 of 5 · Running the tests" and the time it has
  been running. Tap a job to see its whole to-do list.
- **Timers.** Gold arcs counting down (timers Jarvis set on the server; timers set through Siri live
  in the iPhone's Clock app and show in the Dynamic Island instead).
- **Live feed.** What Claude is doing right now: files it reads, commands it runs, what it says.
- **Agenda.** Your next reminders and active watchers. Server memory, swap and disk along the top.
- **Captions.** The last thing you said and Jarvis's answer, under the core, plus any link chip
  ("Open Maps ↗") Jarvis offers.

## Show Jarvis a photo or video, and let it show you one

- **Camera button** (bottom right of the core): pick a photo or video, or take one. A chip says
  "Photo attached". Then tap the core and ask about it ("what's this plant?"), or tap **Send** to just
  say "Take a look at this." The attachment goes with your next question (within 15 minutes);
  **✕** removes it. Photos are shrunk to 2000 px on the phone before upload.
- **Videos** (up to 200 MB): the server takes 6 still frames and transcribes the first 3 minutes of
  sound, and Jarvis looks at those (Claude can't watch video directly). Fine for "what happens in
  this clip?", not for frame-by-frame detail.
- **Jarvis shows you things** on a holographic screen in the HUD: "show me the Eiffel Tower" (a
  picture from Wikipedia, or Wikimedia Commons), a direct image or video link, a YouTube video
  (embedded), or a file on the server such as a chart a job made. Tap the picture for full screen,
  **OPEN ↗** for the source page, **✕** to close it. If the app isn't open, the link goes to your
  phone as a quiet Telegram message instead.
- Files are kept on the server for 48 hours, then deleted.

Shortcuts: open the app with `#hud` at the end of its link to go straight to the HUD (for example a
second home-screen icon), or `#hud-demo` to see it with made-up data. It works on a laptop or big
screen too (a two-column layout).

It costs nothing: the drawing happens on your phone (three.js, loaded from the jsDelivr CDN the
first time), and the server only sends a few kilobytes every 2 seconds while the HUD is on screen.
Nothing runs while it's closed. Without the 3D library (offline, very old phone) it shows a flat
glowing core and everything else still works.

## Live progress from cloud jobs (one-time setup)

Background jobs run as Claude Code cloud sessions. Jarvis always sees two things:
- when the job **finishes** (the `jarvis-done` commit);
- each **commit the session pushes** while it works ("Last push: …" in the HUD), checked every minute.

For the **step-by-step progress and the live feed**, the cloud environment also needs a small
"PostToolUse" hook, `scripts/claude-progress-hook.py`. It reports through the same private ntfy
topic as the "Claude Code is done" hook. It sends only from sessions Jarvis started, at most one
activity line every 45 seconds plus to-do list changes, so it stays well within ntfy's free limits
and never slows Claude down.

Add these lines to the end of the environment's **setup script**
(claude.ai › Code › environment menu › Edit › Setup script):

```bash
# Jarvis HUD: live progress of Jarvis's background jobs (PostToolUse hook)
curl -fsSL https://raw.githubusercontent.com/C0RUPTT/Jarvis/HEAD/scripts/claude-progress-hook.py -o /usr/local/bin/jarvis-progress \
  || curl -fsSL https://raw.githubusercontent.com/C0RUPTT/Jarvis/jarvis/hud-mode/scripts/claude-progress-hook.py -o /usr/local/bin/jarvis-progress || true
chmod +x /usr/local/bin/jarvis-progress 2>/dev/null || true
python3 - <<'PY'
import json, os
p = os.path.expanduser("~/.claude/settings.json")
s = json.load(open(p)) if os.path.exists(p) else {}
post = s.setdefault("hooks", {}).setdefault("PostToolUse", [])
if os.path.exists("/usr/local/bin/jarvis-progress") and not any("jarvis-progress" in h.get("command", "") for e in post for h in e.get("hooks", [])):
    post.append({"hooks": [{"type": "command", "command": "/usr/local/bin/jarvis-progress", "timeout": 5}]})
json.dump(s, open(p, "w"), indent=2)
PY
```

It needs the same `JARVIS_NOTIFY_URL` variable and `ntfy.sh` network access as the "done" hook
(see [CLAUDE_CODE_NOTIFY.md](CLAUDE_CODE_NOTIFY.md)). New cloud sessions pick it up; a job that is
already running keeps working without it. Until it's set up, a running cloud job shows a sweeping
arc, its last pushed commit and a short note in the HUD.

Jobs that run on the server itself (rare) report their steps without any setup.

## How it fits together

```
cloud session ── PostToolUse hook ──► ntfy topic ──► notify_listener ──► JobRunner.progress()
               └─ commits ──────────► GitHub ◄── _watch_cloud (every minute): milestones + "done"
local job ───── stream-json ─────────────────────────────────────────► JobRunner._note_activity()
                                                                              │
phone (HUD tab, web/hud.js) ◄── GET /api/hud every 2 s ◄── hud.snapshot() ◄───┘ (+ timers, reminders, health)
```

Progress is honest: it's the job's own to-do list, so if Claude adds steps halfway, the arc can
step back. There is no made-up percentage.
