"""Every Telegram /command as something Jarvis can just do when asked, from any channel (web app /
HUD, Siri, Telegram): "update yourself", "send my widgets", "what's your status", "send me the
Shortcut links". Output meant for Telegram is delivered to the user's Telegram chat. Also lets
Jarvis send any message to the user's Telegram."""

from __future__ import annotations

import time

from . import tool

# Commands whose job is to put something in the Telegram chat (links to copy, voice samples, audio,
# setup steps): their result goes to Telegram even when asked by voice.
FOR_TELEGRAM = {"shortcut", "voice", "voicechime", "announcetest", "locationsetup", "callsetup", "emailhelp",
                "notifysetup", "logs", "help", "siri", "stats", "places", "widgets"}
# Commands that carry a key or password: the user sends those in Telegram themselves.
SECRET = {"github", "textsetup", "groq", "emailsetup", "tomtom"}


def _commands(ctx) -> dict:
    cmds = ctx.extras.get("commands")
    if cmds is None:
        from .. import admin

        cmds = admin.commands(ctx.config, ctx.extras.get("jobs"), None)
    return cmds


def _telegram(ctx):
    rt = ctx.extras.get("runtime")
    return getattr(rt, "telegram", None) if rt is not None else None


@tool(
    "run_jarvis_command",
    "Do anything the user could do with a Telegram /command, directly, so they never have to type "
    "one: e.g. 'update yourself' -> update, 'restart' -> restart, 'send my widgets' -> widgets, "
    "'status' / 'how's the server' -> status, 'show me the logs' -> logs, 'send me the Shortcut links' "
    "-> shortcut, 'back up now' -> backup, 'set my city to Dallas' -> city with argument Dallas, "
    "'save a place' -> place with 'Name = address', 'voice samples' -> voice. Use list_jarvis_commands "
    "if unsure of the name. update and restart wait until nobody is mid-conversation, then happen by "
    "themselves and Jarvis reports back once it's up again; never tell the user to send /update. "
    "Output meant for Telegram (links, samples, setup steps, logs) is sent to their Telegram chat; "
    "set to_telegram to send any other command's output there too. Never pass keys or passwords: "
    "the user sends those in Telegram themselves (e.g. /github <key>).",
    {
        "command": {"type": "string", "description": "Command name without the slash, e.g. update, status, widgets"},
        "argument": {"type": "string", "description": "What would follow the command in Telegram, if anything"},
        "to_telegram": {"type": "boolean", "description": "Also send the output to the user's Telegram chat"},
    },
    ["command"],
)
def run_jarvis_command(ctx, command: str, argument: str = "", to_telegram: bool = False):
    from .. import admin

    name = command.strip().lstrip("/").split()[0].lower() if command.strip() else ""
    cmds = _commands(ctx)
    if name not in cmds:
        return (f"There's no '{name}' command in this version. Available: {', '.join(sorted(cmds))}. "
                "If it should exist, offer to add it with improve_jarvis.")
    if name in SECRET and argument.strip():
        return (f"Keys shouldn't go through me by voice. Ask the user to send /{name} <key> in Telegram "
                "(I delete that message right away).")
    rt = ctx.extras.get("runtime")
    if name in ("update", "restart") and rt is not None:
        if name == "update" and not admin.update_available():
            return "Already on the latest version; nothing to install."
        busy = admin.is_busy(rt)
        started = admin.apply_when_ready(rt, why="the user asked", wait_for_push_minutes=0,
                                         restart_only=name == "restart")
        if not started:
            return "An update is already under way; I'll report when I'm back."
        what = "install the update and restart" if name == "update" else "restart"
        return (f"Will {what} as soon as this conversation pauses (about 20 seconds offline), then confirm "
                "it came back up and say what's new. Nothing for the user to do."
                + (f" (Right now: {busy}.)" if busy and "answering" not in busy else ""))
    out = admin.call_command(cmds, name, argument.strip())
    bot = _telegram(ctx)
    if (to_telegram or name in FOR_TELEGRAM) and bot is not None and out.strip():
        bot.send(out)
        return f"Sent the /{name} output to the user's Telegram. Summary of it for you:\n{out[:1500]}"
    return out or "Done."


@tool(
    "list_jarvis_commands",
    "List every Telegram /command Jarvis has (each can be run directly with run_jarvis_command).",
)
def list_jarvis_commands(ctx):
    cmds = _commands(ctx)
    from .. import admin

    return ("Commands: " + ", ".join(sorted(cmds)) + "\n\nWhat they do:\n" + (admin.__doc__ or "").strip())


@tool(
    "send_telegram_message",
    "Send a message to the user's Telegram chat, e.g. 'send that to my Telegram', 'text me the list', "
    "or anything they'll want to keep or copy later. Works from the web app / HUD, Siri and Telegram.",
    {
        "text": {"type": "string", "description": "The message, complete (it is sent as written)"},
        "silent": {"type": "boolean", "description": "No sound or vibration"},
    },
    ["text"],
)
def send_telegram_message(ctx, text: str, silent: bool = False):
    bot = _telegram(ctx)
    if bot is None:
        return "Telegram isn't connected on this server."
    if not text.strip():
        return "Nothing to send."
    ok = bot.send(text.strip(), silent=silent)
    return "Sent to the user's Telegram." if ok else f"Telegram didn't accept it ({time.strftime('%H:%M')}); try again shortly."
