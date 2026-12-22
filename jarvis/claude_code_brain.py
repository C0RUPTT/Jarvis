"""The default brain: Claude Code under your Claude Pro/Max subscription (no API bill).

This is the fast "talker": one long-lived, lean `claude` session that holds the conversation.
It replaces Claude Code's large default prompt with Jarvis's own and only has web search plus
Jarvis's tools (served by the local MCP bridge). Measured: about 1.5k tokens to start instead of
about 38k. Heavy work (coding, building apps) goes to background jobs that run full Claude Code
(see jobs.py).
"""

from __future__ import annotations

import json
import re
import os
import queue
import shutil
import subprocess
import threading
import time
from datetime import datetime
from typing import Callable

from . import mcp_bridge, metrics, previews, tools
from .persona import build_persona

TURN_TIMEOUT = 60   # seconds with no output at all from Claude before a turn counts as stuck
# Hard limit for one conversation turn, whatever Claude Code prints meanwhile. The silence timer alone
# never fired when a turn was stuck (a connector tool that never answers, API retries): Claude Code keeps
# printing status lines, so the turn ran forever and every later question queued behind it. Big work
# runs as background jobs, so a talker turn this long is stuck.
TURN_LIMIT = float(os.getenv("JARVIS_TURN_LIMIT", "120"))
TOO_LONG = "That was taking too long, so I stopped. Ask me again and I'll start fresh."
MCP_PORT_OFFSET = 1  # MCP bridge listens on JARVIS_PORT + 1
# A new `claude` process connects your claude.ai connectors (Upwork, ...) in the background, so on
# the first message of a new conversation their tools weren't there yet and Jarvis said it had no
# connection (dev request #5). Before that first message Jarvis now waits, up to this long, for
# every connector to finish connecting.
CONNECTOR_WAIT = float(os.getenv("JARVIS_CONNECTOR_WAIT", "20"))


class ClaudeCodeBrain:
    def __init__(self, ctx: tools.Context, on_interim: Callable[[str], None] | None = None):
        self.ctx = ctx
        self.on_interim = on_interim or (lambda text: None)
        self.claude = shutil.which("claude")
        if not self.claude:
            raise RuntimeError(
                "Claude Code isn't installed. Install it (https://claude.com/claude-code), "
                "run `claude` once to log in with your Claude account, then start Jarvis again."
            )
        cfg = ctx.config
        self.state_dir = cfg.data_dir / "claude-code"
        self.state_dir.mkdir(exist_ok=True)
        self.session_file = self.state_dir / "session-id"

        mcp_url = mcp_bridge.start(ctx, cfg.port + MCP_PORT_OFFSET)
        self.mcp_config = self.state_dir / "mcp.json"
        self.mcp_config.write_text(json.dumps({"mcpServers": {"jarvis": {"type": "http", "url": mcp_url}}}))

        self.proc: subprocess.Popen | None = None
        self.lines: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        self.last_usage: dict | None = None
        self.connectors: list[str] = []      # MCP servers Claude Code reported at startup
        self._new_conversation = False       # the running process started a conversation from scratch
        self._first_note = ""                # put in front of the next message (connectors loading)
        self._calls: dict = {}               # tool_use_id -> (name, input), this turn
        self._confirmed = False              # a preview was confirmed this turn
        self._abort = threading.Event()      # set by a later question when this turn is stuck
        self._stuck = False                  # the last turn was stopped: start the next one fresh
        if os.getenv("JARVIS_LOGIN_WATCH", "1") != "0":
            self.watch_login()

    # -- process management --------------------------------------------------

    def _command(self, resume: str | None) -> list[str]:
        cfg = self.ctx.config
        # Plain quotes only: on Windows the command line passes through cmd.exe.
        persona = build_persona(cfg, talker=True).replace('"', "'")
        cmd = [
            self.claude, "-p",
            "--input-format", "stream-json",
            "--output-format", "stream-json", "--verbose",
            "--include-partial-messages",        # words as they're written: speech can start early
            "--model", cfg.cc_model,
            "--effort", cfg.effort,
            "--system-prompt", persona,          # lean: replaces Claude Code's large default prompt
            "--tools", "WebSearch,WebFetch",     # built-in tools for the talker; the rest are jobs
            "--permission-mode", cfg.cc_permission_mode,   # lets connector tools run (auto mode screens them)
            "--allowedTools", "mcp__jarvis", "WebSearch", "WebFetch",
            "--mcp-config", str(self.mcp_config),
        ]
        # Your claude.ai connectors (e.g. your own habit / budget apps) load automatically with a
        # claude.ai login. JARVIS_CONNECTORS=0 limits Jarvis to its own tools.
        if os.getenv("JARVIS_CONNECTORS", "1") == "0":
            cmd.append("--strict-mcp-config")
        if resume:
            cmd += ["--resume", resume]
        return cmd

    def _start(self, fresh: bool = False) -> None:
        resume = None
        if not fresh and self.session_file.exists():
            resume = self.session_file.read_text().strip() or None
        self.lines = queue.Queue()
        self._new_conversation = resume is None
        self.proc = subprocess.Popen(
            self._command(resume), cwd=self.ctx.config.workdir,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        out, lines = self.proc.stdout, self.lines

        def pump():
            for line in out:
                lines.put(line)
            lines.put(None)  # process ended

        threading.Thread(target=pump, daemon=True).start()
        self._first_note = self._wait_for_connectors()

    # -- connected apps (claude.ai connectors) ----------------------------------------

    def _known_connectors(self) -> list[str]:
        try:
            return json.loads((self.state_dir / "connectors.json").read_text())
        except (OSError, ValueError):
            return []

    def _mcp_status(self, timeout: float = 5.0) -> list[dict] | None:
        """Ask the running `claude` for its MCP servers' status (no tokens used). None: no answer."""
        rid = f"jarvis-mcp-{time.monotonic_ns()}"
        try:
            self.proc.stdin.write(json.dumps({"type": "control_request", "request_id": rid,
                                              "request": {"subtype": "mcp_status"}}) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError, AttributeError):
            return None
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            try:
                line = self.lines.get(timeout=left)
            except queue.Empty:
                return None
            if line is None:                     # process ended: let ask() notice and restart
                self.lines.put(None)
                return None
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                print(f"[claude-code] {line.rstrip()}")
                self._check_login(line)
                continue
            response = event.get("response") or {}
            if event.get("type") == "control_response" and response.get("request_id") == rid:
                if response.get("subtype") != "success":
                    return None
                return (response.get("response") or {}).get("mcpServers") or []
        return None

    def _wait_for_connectors(self, wait: float | None = None) -> str:
        """Wait until the connectors have connected, so their tools are there from the first message.
        Returns a note for that first message if some are still loading, else ''."""
        wait = CONNECTOR_WAIT if wait is None else wait
        if wait <= 0:
            return ""
        known = set(self._known_connectors())
        started = time.monotonic()
        servers: list[dict] | None = None
        while True:
            status = self._mcp_status()
            if status is None:                   # an older Claude Code, or it died: don't hold things up
                break
            servers = [s for s in status if s.get("name") != "jarvis"]
            names = {s.get("name") for s in servers}
            loading = [s.get("name") for s in servers if s.get("status") == "pending"]
            missing = sorted(known - names)      # claude.ai connectors can show up a moment later
            if not loading and not missing:
                break
            if time.monotonic() - started >= wait:
                break
            time.sleep(0.5)
        if servers is None:
            return ""
        self.connectors = [f"{s.get('name')} ({s.get('status')})" for s in servers]
        present = {s.get("name") for s in servers}
        # Remember the connectors seen, so the next new conversation waits for them too; one that
        # never showed up within the wait (removed from claude.ai) is forgotten.
        remember = sorted(present)
        if remember != sorted(known):
            try:
                (self.state_dir / "connectors.json").write_text(json.dumps(remember))
            except OSError:
                pass
        loading = sorted({s.get("name") for s in servers if s.get("status") == "pending"}
                         | (known - {s.get("name") for s in servers}))
        print(f"[claude-code] connected apps after {time.monotonic() - started:.1f}s: "
              f"{self.connectors or 'none besides jarvis'}" + (f"; still loading: {loading}" if loading else ""))
        if not loading:
            return ""
        return (f"[Connected apps still loading: {', '.join(loading)}. If you need one of them and its "
                "tools aren't in your list yet, say it's still connecting and to give it a moment (or try "
                "again in your next step); never say there's no connection to it.]\n\n")

    LOGIN_FIX = "curl -sL raw.githubusercontent.com/C0RUPTT/Jarvis/HEAD/login|bash"

    _login_ended = False     # Claude Code says it isn't signed in: the reply says how to fix it

    def _check_login(self, line: str) -> None:
        """Claude Code says the server's sign-in will end soon ("this sign-in can end at any time from
        now until <date>"), or has ended: tell the user, with the one-line fix. Without it Jarvis just
        stops answering on that date. Told when the end date is new, and daily in its last two days."""
        low = line.lower()
        ending = "sign-in can end" in low
        ended = any(k in low for k in ("not logged in", "invalid api key", "please run /login",
                                       "oauth token has expired", "authentication_error", "token has been revoked"))
        if not (ending or ended):
            return
        self._login_ended = ended
        m = re.search(r"until (\d{4}-\d{2}-\d{2})", line)
        end = m.group(1) if m else ""
        today = datetime.now().strftime("%Y-%m-%d")
        soon = bool(end) and (datetime.strptime(end, "%Y-%m-%d") - datetime.now()).days < 2
        key = f"{today} {end}" if (ended or soon) else end
        marker = self.state_dir / "login-warned"
        try:
            if marker.read_text().strip() == key:
                return
        except OSError:
            pass
        try:
            marker.write_text(key)
        except OSError:
            return
        print(f"[claude-code] login warning: {line.strip()}")
        if ended:
            text = ("Sir, my Claude sign-in on the server has ended, so I can't answer until it's renewed. "
                    f"Open the server's SSH in Google Cloud and type: {self.LOGIN_FIX}")
        else:
            text = (f"Heads up, sir: my Claude sign-in on the server ends{' by ' + end if end else ' soon'}, and I "
                    f"stop answering when it does. To renew it, open the server's SSH in Google Cloud and type: "
                    f"{self.LOGIN_FIX}")
        try:   # reply=True: sent now (silently at night), never held back until the morning
            self.ctx.announce(text, reply=True)
        except TypeError:
            self.ctx.announce(text)
        except Exception as e:  # noqa: BLE001
            print(f"[claude-code] couldn't send the login warning: {e}")

    @staticmethod
    def login_status(claude: str | None = None) -> tuple[bool | None, str]:
        """(signed in?, the date the sign-in ends 'YYYY-MM-DD' or ''), from `claude auth status`
        (no tokens used). (None, '') if it can't be told."""
        try:
            p = subprocess.run([claude or shutil.which("claude") or "claude", "auth", "status"],
                               capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
            d = json.loads(p.stdout)
        except Exception:  # noqa: BLE001
            return None, ""
        end = d.get("loginExpiresAt")
        when = ""
        try:
            if isinstance(end, (int, float)) and end:
                when = datetime.fromtimestamp(end / 1000 if end > 1e11 else end).strftime("%Y-%m-%d")
            elif isinstance(end, str) and end:
                when = datetime.fromisoformat(end.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d")
        except (ValueError, OverflowError, OSError):
            when = ""
        return bool(d.get("loggedIn")), when

    def watch_login(self, every_hours: float = 12) -> None:
        """Check the Claude sign-in now and twice a day, the way the fix script saw the warning: a tiny
        plain `claude -p` run (a few tokens). Any warning goes through _check_login."""
        def loop():
            time.sleep(60)
            while True:
                signed_in, until = self.login_status(self.claude)
                if signed_in is False:
                    self._check_login("Not logged in (claude auth status)")
                elif until and (datetime.strptime(until, "%Y-%m-%d") - datetime.now()).days < 4:
                    self._check_login(f"Claude auth status: this sign-in can end at any time from now until {until}")
                try:
                    p = subprocess.run([self.claude, "-p", "Reply with just: ok", "--model", "haiku",
                                        "--max-turns", "1"], cwd=self.ctx.config.workdir, capture_output=True,
                                       text=True, timeout=120, stdin=subprocess.DEVNULL)
                    for line in (p.stdout + "\n" + p.stderr).splitlines():
                        self._check_login(line)
                except Exception as e:  # noqa: BLE001
                    print(f"[claude-code] login check failed: {e}")
                time.sleep(every_hours * 3600)
        threading.Thread(target=loop, daemon=True, name="jarvis-login-watch").start()

    def prewarm(self) -> None:
        """Start the next conversation's `claude` now, in the background, so its connectors are
        connected before the user's first message."""
        def run():
            with self.lock:
                if self.proc is None or self.proc.poll() is not None:
                    try:
                        self._start()
                    except Exception as e:  # noqa: BLE001 - ask() starts it again if this failed
                        print(f"[claude-code] prewarm failed: {e}")
        threading.Thread(target=run, daemon=True).start()

    def _kill(self) -> None:
        """Stop the `claude` process at once (a stuck turn); the next message starts a new one."""
        proc = self.proc
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    def _stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=10)
            except Exception:  # noqa: BLE001
                self.proc.kill()
        self.proc = None

    def reset(self) -> None:
        """Start a brand-new conversation."""
        with self.lock:
            self._stop()
            self.session_file.unlink(missing_ok=True)
        self.prewarm()

    def close(self) -> None:
        self._stop()

    # -- conversation ----------------------------------------------------------

    def ask(self, text: str, on_sentence=None) -> str:
        """on_sentence(text): called with each complete sentence as Claude writes it (so the web app
        can start speaking before the whole answer exists)."""
        # Never wait forever behind another turn: a turn can't run past TURN_LIMIT, so if the brain is
        # still busy well after that, the turn holding it is stuck. Stop it and answer this question.
        if not self.lock.acquire(timeout=self._lock_wait()):
            print("[claude-code] the previous turn is stuck: stopping it")
            self._abort.set()
            self._kill()
            if not self.lock.acquire(timeout=30):
                return "I'm stuck finishing the last request. Give me a moment and ask again."
        try:
            return self._ask_locked(text, on_sentence)
        finally:
            self._abort.clear()
            self.lock.release()

    def _lock_wait(self) -> float:
        return TURN_LIMIT + 45   # a turn (with its one retry) plus starting `claude`

    def _ask_locked(self, text: str, on_sentence=None) -> str:
        self._on_sentence = on_sentence
        self._emitted = 0
        carry = self._fresh_start_if_too_long()
        for attempt in range(2):
            if self.proc is None or self.proc.poll() is not None:
                self._start(fresh=attempt > 0)  # if resuming fails, start fresh
            message = self._first_note + carry + text
            if self._new_conversation:
                # Previews prepared in the last conversation and still waiting for a yes.
                message = previews.carry_note(self.state_dir) + message
            started = time.monotonic()
            self._calls, self._confirmed = {}, False
            self._last_context = 0
            try:
                reply = self._turn(message)
            finally:
                self._flush_sentences()
            if reply is not None:
                self._login_ended = False
                fresh = self._new_conversation
                self._first_note, self._new_conversation = "", False
                metrics.record("turn", time.monotonic() - started, self.last_usage)
                self._note_size(fresh)
                # Never "it's done" when the change is only previewed and waiting for a yes.
                extra = previews.honesty_note(reply, previews.pending(self.state_dir), self._confirmed)
                if extra:
                    self._emit(extra)
                    reply = f"{reply} {extra}"
                return reply
            self._stop()
        if self._login_ended:
            return ("I can't think right now, sir: my Claude sign-in on the server has ended. Open the server's "
                    f"SSH in Google Cloud and type: {self.LOGIN_FIX}")
        return "I couldn't reach Claude Code just now, sir. Please try again in a moment."

    # -- keeping the conversation quick ---------------------------------------------
    # Every reply makes Claude re-read the whole conversation, and Jarvis's conversation never ends,
    # so after a few days each answer took ~25 s (400,000+ tokens of history). When it gets long, or
    # each morning, Jarvis starts a fresh conversation, bringing along the last few exchanges.
    # Measured as growth beyond a fresh conversation's own size: the connected apps' tool descriptions
    # alone are ~100,000 tokens (7 apps, Dec 2026), and the old absolute limit of 90,000 (on usage
    # summed over every step of the turn) restarted the conversation after every single message, so
    # Jarvis forgot what you'd just said and started its brain again each time.
    MAX_CONTEXT = int(os.getenv("JARVIS_MAX_CONTEXT", "90000"))   # tokens of history per reply
    _too_long = False
    _base_context = 0        # size of the first request of this conversation (prompt + tools)
    _last_context = 0        # size of the latest single request to Claude
    _summary = ""            # of the conversation so far, written in the background, carried over

    def _session_started(self) -> float:
        try:
            return float((self.state_dir / "session-started").read_text())
        except (OSError, ValueError):
            return 0.0

    @staticmethod
    def _context_of(u: dict | None) -> int:
        u = u or {}
        return u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0)

    def _note_size(self, fresh: bool = False) -> None:
        # The latest single request, not the turn's total (that adds up every tool step).
        size = self._last_context or self._context_of(self.last_usage)
        base_file = self.state_dir / "context-base"
        if not fresh and not self._base_context:   # resumed after a restart: this conversation's own start
            try:
                self._base_context = int(base_file.read_text())
            except (OSError, ValueError):
                pass
        if fresh or not self._base_context:
            self._base_context = size
            try:
                base_file.write_text(str(size))
            except OSError:
                pass
        grown = size - self._base_context
        if grown > self.MAX_CONTEXT and not self._too_long:
            self._too_long = True
            print(f"[claude-code] conversation grew {grown:,} tokens (to {size:,}): the next message starts a fresh one")
            # Write the summary now, in the background, so the next message isn't kept waiting.
            from . import history

            started = self._session_started()

            def write_summary():
                self._summary = history.summarize(history.since(self.ctx.config.data_dir, started))
            threading.Thread(target=write_summary, daemon=True).start()

    def _fresh_start_if_too_long(self) -> str:
        """Start a fresh conversation if the old one got long or is from before this morning.
        Returns a short recap of the last exchanges to put in front of the next message."""
        stale = False
        if self.session_file.exists():
            started = datetime.fromtimestamp(self.session_file.stat().st_mtime)
            now = datetime.now()
            morning = now.replace(hour=4, minute=0, second=0, microsecond=0)
            stale = now >= morning > started and (now - started).total_seconds() > 4 * 3600
        if not (self._too_long or stale or self._stuck):
            return ""
        self._too_long = self._stuck = False
        self._stop()
        self.session_file.unlink(missing_ok=True)
        (self.state_dir / "session-started").write_text(str(time.time()))
        summary, self._summary = self._summary, ""
        rt = getattr(self, "_runtime", None)
        recent = (getattr(rt, "recent", None) or [])[-4:]
        if not recent and not summary:
            return ""
        lines = [f"You: {t['you'][:200]}\nJarvis: {t['jarvis'][:300]}" for t in recent]
        return ("[A fresh conversation (to keep replies quick)."
                + (f" Summary of the conversation so far:\n{summary}\n" if summary else "")
                + ("The last few exchanges:\n" + "\n".join(lines) + "\n" if lines else "")
                + "Anything older: search_past_conversations.]\n\n")

    def _turn(self, text: str) -> str | None:
        """Send one message and collect the reply. None means the process died."""
        stamp = datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M:%S %Z")
        message = {"type": "user", "message": {"role": "user", "content": f"[{stamp}] {text}"}}
        try:
            self.proc.stdin.write(json.dumps(message) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            return None

        log_tail: list[str] = []
        deadline = time.monotonic() + TURN_LIMIT
        while True:
            left = deadline - time.monotonic()
            line = False
            if left > 0 and not self._abort.is_set():
                try:
                    line = self.lines.get(timeout=min(TURN_TIMEOUT, left))
                except queue.Empty:
                    pass
            if line is False or self._abort.is_set():
                # Stuck: stop this `claude` for good, and start the next question in a fresh
                # conversation (with a recap of the last exchanges), so one stuck turn can't jam the
                # next one too.
                print(f"[claude-code] turn stopped after {TURN_LIMIT - left:.0f}s: "
                      + ("a newer question was waiting" if self._abort.is_set() else "no answer in time"))
                self._kill()
                self.proc = None
                self._stuck = True
                try:   # so the reason can be read later (diagnostics/latest.md in jarvis-workspace)
                    from . import diagnostics

                    diagnostics.send_soon(self.ctx.config, f"a conversation turn was stopped after "
                                          f"{TURN_LIMIT - left:.0f} s: {text[:120]!r}", getattr(self, "_runtime", None))
                except Exception as e:  # noqa: BLE001
                    print(f"[diagnostics] {e}")
                return TOO_LONG
            if line is None:
                print("[claude-code] process ended:\n" + "".join(log_tail[-15:]))
                return None
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                log_tail.append(line)  # plain-text output, e.g. an error message
                self._check_login(line)
                continue

            kind = event.get("type")
            if kind == "stream_event":
                self._stream_event(event.get("event") or {})
                continue
            if kind == "system" and event.get("subtype") == "init":
                self.connectors = [f"{m.get('name')} ({m.get('status')})" for m in event.get("mcp_servers", [])
                                   if m.get("name") != "jarvis"]
                print(f"[claude-code] MCP servers: {self.connectors or 'none besides jarvis'}")
            if kind == "assistant":
                self._handle_assistant(event)
            elif kind == "user":
                self._handle_tool_results(event)
            elif kind == "result":
                self.last_usage = event.get("usage")
                if event.get("session_id"):
                    self.session_file.write_text(event["session_id"])
                result = (event.get("result") or "").strip()
                if event.get("is_error"):
                    print(f"[claude-code] error result: {event}")
                    return result or "Something went wrong on my end."
                return result or "Done."

    # -- streaming sentences -----------------------------------------------------
    _on_sentence = None
    _pending = ""
    _emitted = 0   # pieces sent this turn
    _FIRST_BREAK = re.compile(r"^(.*?[,;:—])\s+(?=\S)", re.S)
    _ABBREVIATION = re.compile(r"(?:\b(?:[A-Za-z]\.){1,3}|\b(?:Mr|Mrs|Ms|Dr|St|vs|etc|approx|No))\.?$")
    _SENTENCE_END = re.compile(r"(?<=[.!?])[\"')\]]*\s+")

    def _stream_event(self, ev: dict) -> None:
        if self._on_sentence is None:
            return
        kind = ev.get("type")
        if kind == "content_block_delta" and (ev.get("delta") or {}).get("type") == "text_delta":
            self._pending += ev["delta"].get("text", "")
            parts = self._SENTENCE_END.split(self._pending)
            done, carry = [], ""
            for part in parts[:-1]:              # every finished sentence...
                carry = f"{carry} {part}".strip()
                if not self._ABBREVIATION.search(carry):   # ...but "6 P.M." or "Dr." isn't an ending
                    done.append(carry)
                    carry = ""
            for sentence in done:
                self._emit(sentence)
            self._pending = f"{carry} {parts[-1]}" if carry else parts[-1]   # keep its trailing space
            # The very first words of an answer: a long first sentence can start at its first natural
            # break (a comma after six or more words), so Jarvis starts talking sooner.
            if not self._emitted and not carry:
                m = self._FIRST_BREAK.match(self._pending)
                if m and len(m.group(1).split()) >= 6:
                    self._emit(m.group(1))
                    self._pending = self._pending[m.end():]
        elif kind in ("content_block_stop", "message_stop"):
            self._flush_sentences()

    def _flush_sentences(self) -> None:
        if self._pending.strip():
            self._emit(self._pending)
        self._pending = ""

    def _emit(self, sentence: str) -> None:
        sentence = sentence.strip()
        if sentence:
            self._emitted += 1
        if sentence and self._on_sentence is not None:
            try:
                self._on_sentence(sentence)
            except Exception as e:  # noqa: BLE001 - speaking early is a bonus; never break the turn
                print(f"[claude-code] early speech failed: {e}")

    def _handle_assistant(self, event: dict) -> None:
        size = self._context_of((event.get("message") or {}).get("usage"))
        if size:
            self._last_context = size
        content = (event.get("message") or {}).get("content") or []
        texts = [b.get("text", "") for b in content if b.get("type") == "text"]
        tool_calls = [b for b in content if b.get("type") == "tool_use"]
        for call in tool_calls:
            print(f"  [tool] {call.get('name')}")
            self._calls[call.get("id")] = (call.get("name") or "", call.get("input") or {})
        # Text said alongside a tool call is an interim line ("Right away, sir."): speak it now.
        if tool_calls and any(t.strip() for t in texts):
            self.on_interim(" ".join(t.strip() for t in texts))

    def _handle_tool_results(self, event: dict) -> None:
        """Keep track of previews from connected apps that wait for the user's approval."""
        content = (event.get("message") or {}).get("content")
        if not isinstance(content, list):
            return
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            name, tool_input = self._calls.get(block.get("tool_use_id"), ("", {}))
            if name.startswith("mcp__jarvis__"):
                continue
            try:
                noted = previews.note_call(self.state_dir, name, tool_input, block.get("content"),
                                           bool(block.get("is_error")))
            except Exception as e:  # noqa: BLE001 - bookkeeping must never break a turn
                print(f"[claude-code] preview tracking failed: {e}")
                continue
            if noted["used"]:
                self._confirmed = True
            if noted["added"] or noted["used"]:
                print(f"  [previews] waiting: +{noted['added']} done: {noted['used']}")
