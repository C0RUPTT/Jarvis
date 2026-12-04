# Hands-off updates and Jarvis development tracking

## Commands without typing them
Every Telegram `/command` is also a tool (`run_jarvis_command`), so a plain request works from the
web app / HUD, Siri or Telegram: "update yourself", "restart", "send my Shortcut links", "status".
Output that belongs in Telegram (links, samples, setup steps, logs) is sent to the Telegram chat.
`send_telegram_message` puts anything in the chat ("send that to my Telegram"). Commands that take a
key (`/github`, `/groq`, ...) are still sent by the user in Telegram, so keys never go through speech.

## Changes to Jarvis install themselves
When the Jarvis development session finishes a turn, or a background job on the Jarvis repo
finishes, Jarvis (`admin.apply_when_ready`):
1. waits up to 20 minutes for the pushed commit to show up on its branch;
2. waits until a restart won't cut anything off (no reply being written, no Siri or web-app
   conversation, no Telegram message waiting, no local job running);
3. updates as usual: pull, install packages, `python -m jarvis.selftest`; rolls back if that fails;
4. restarts and must stay up for 90 seconds. If the new version keeps failing to start, the third
   failed start rolls back to the previous version (`admin.boot_check`) and the user is told;
5. once it's verified, tells the user it's done and what's new, then runs follow-up steps.

The regular 15-minute check still runs as a backstop.

**Follow-up steps:** if a change needs a command run after installing (e.g. send new widgets to
Telegram), add it to `after_update.json` in the repo root:

```json
[{"id": "widgets-v2", "command": "widgets", "arg": "", "note": "Your updated widgets:"}]
```

Each id runs once, automatically, and its output goes to Telegram. Only tell the user about a step
that truly needs them (a tap on the phone).

## Seeing where Jarvis work is at
Every `improve_jarvis` request and every message sent to the Jarvis development session is tracked
in `<data_dir>/dev-requests.json` (`jarvis/devwork.py`): title, when it was sent, status (queued,
working, waiting for you, done, failed), latest progress in plain words, any question it's waiting
on, and a link to watch the session. It shows in the HUD ("Jarvis development" panel) and the
Dashboard tab, refreshing on its own, and Jarvis reads it with `jarvis_dev_status` / `job_status`.

Live step-by-step progress comes from the progress hook (`scripts/claude-progress-hook.py`), which
now also reports messages carrying `jarvis-dev: [request N]`. Without the updated hook, a request
still shows as working, then done or waiting when the session replies.

The "Jarvis" session is the one named Jarvis (or whose project is exactly Jarvis); Jarvis's own job
sessions in `jarvis-workspace` never count as it.
