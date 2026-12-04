#!/usr/bin/env python3
"""Claude Code "PostToolUse" hook: live progress of a Jarvis background job for the HUD.

Only in sessions Jarvis started (their brief contains "jarvis-done: [job N]"), or for requests
Jarvis sent to the Jarvis development session ("jarvis-dev: [request N]"). Posts
{kind: "progress", job (or dev), line, steps} to JARVIS_NOTIFY_URL, the same private ntfy topic as the
"done" hook. Frugal, because ntfy.sh limits free use: the to-do list when it changes (at most every
10 s) and otherwise one "what it's doing" line every 45 s. Never blocks or slows Claude down: it
sends from a background process and does nothing at all if anything goes wrong."""
import json, os, re, sys, time, urllib.request

url = os.environ.get("JARVIS_NOTIFY_URL")
if not url:
    sys.exit(0)
try:
    ev = json.load(sys.stdin)
    sid = re.sub(r"\W", "", ev.get("session_id") or "x")[:80]
    state_file = f"/tmp/jarvis-progress-{sid}.json"
    try:
        st = json.load(open(state_file))
    except Exception:
        st = {"job": None, "pos": 0, "steps": [], "sent_steps": None, "steps_at": 0, "line_at": 0}
    st.setdefault("dev", None)
    # Which Jarvis job is this? The newest brief (a prompt, not tool output) with Jarvis's marker.
    # The transcript is read incrementally, whole lines only.
    try:
        with open(ev.get("transcript_path") or "", "rb") as f:
            f.seek(st["pos"])
            chunk = f.read()
        chunk = chunk[:chunk.rfind(b"\n") + 1]
        st["pos"] += len(chunk)
        for raw in chunk.splitlines():
            if b"jarvis-done: [job" not in raw and b"jarvis-dev: [request" not in raw:
                continue
            entry = json.loads(raw)
            content = (entry.get("message") or {}).get("content") if entry.get("type") == "user" else None
            if isinstance(content, list):
                if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
                    continue
                content = " ".join(str(c.get("text") or "") for c in content if isinstance(c, dict))
            for m in re.finditer(r"jarvis-(done|dev): \[(?:job|request) (\d+)\]", content or ""):
                # the newest marker wins: a new request in the same session restarts its steps
                kind, n = ("job", "dev")[m.group(1) == "dev"], int(m.group(2))
                if st.get(kind) != n:
                    st["steps"], st["sent_steps"] = [], None
                st["job"], st["dev"] = (n, None) if kind == "job" else (None, n)
    except Exception:
        pass
    if not st["job"] and not st["dev"]:
        json.dump(st, open(state_file, "w"))
        sys.exit(0)

    tool, args = ev.get("tool_name") or "", ev.get("tool_input") or {}
    steps = st["steps"]
    if tool == "TodoWrite":
        steps = [{"text": (t.get("activeForm") if t.get("status") == "in_progress" and t.get("activeForm")
                           else t.get("content") or "")[:120], "status": t.get("status") or "pending"}
                 for t in args.get("todos") or [] if isinstance(t, dict)]
    elif tool == "TaskCreate" and (args.get("subject") or args.get("description")):
        steps = steps + [{"text": str(args.get("subject") or args.get("description"))[:120], "status": "pending",
                          "id": str(len(steps) + 1)}]
    elif tool == "TaskUpdate":
        tid, new = str(args.get("taskId") or args.get("id") or ""), []
        for i, s in enumerate(steps):
            if str(s.get("id") or i + 1) == tid:
                if args.get("status") == "deleted":
                    continue
                s = dict(s, status=args.get("status") or s["status"], text=str(args.get("subject") or s["text"])[:120])
            new.append(s)
        steps = new
    st["steps"] = steps[:30]

    detail = (args.get("description") or args.get("command") or args.get("file_path") or args.get("path")
              or args.get("query") or args.get("url") or args.get("pattern") or args.get("subject") or "")
    line = f"{tool}: {str(detail).strip().splitlines()[0][:120]}" if str(detail).strip() else tool
    now = time.time()
    msg = {"kind": "progress", "time": int(now)}
    msg.update({"job": st["job"]} if st["job"] else {"dev": st["dev"]})
    if st["steps"] != st["sent_steps"] and now - st["steps_at"] >= 10:
        msg["steps"], st["sent_steps"], st["steps_at"] = st["steps"], st["steps"], now
    if now - st["line_at"] >= 45:
        msg["line"], st["line_at"] = line, now
    json.dump(st, open(state_file, "w"))
    if "steps" not in msg and "line" not in msg:
        sys.exit(0)
    body = json.dumps(msg).encode()
    if len(body) > 3900 and "steps" in msg:   # ntfy turns anything over 4 KB into an attachment
        msg["steps"] = [dict(s, text=s["text"][:40]) for s in msg["steps"]]
        body = json.dumps(msg).encode()
    if len(body) > 3900:
        sys.exit(0)
    if os.fork() == 0:   # send in the background: Claude carries on at once
        try:
            urllib.request.urlopen(urllib.request.Request(url, data=body, method="POST"), timeout=8).close()
        except Exception:
            pass
        os._exit(0)
except Exception:
    pass
sys.exit(0)
