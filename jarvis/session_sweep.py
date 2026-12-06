"""Jobs and Jarvis development requests whose Claude Code cloud session the user has archived or
deleted (finished with it in the Claude app) are done, not "working" forever: checked every few
minutes, at startup (which also clears ones already stuck), and whenever job status is asked for."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable

from . import cloud, devwork

_last = [0.0]
_lock = threading.Lock()


def sweep(data_dir: Path, jobs=None, state: Callable[[str], str] | None = None) -> list[str]:
    """One check. Returns what changed, in plain words (for the log)."""
    state = state or cloud.session_state
    with _lock:
        _last[0] = time.time()
        if state is cloud.session_state and not cloud._api_ok[0]:
            # Make sure the API answers at all (a recent session) before a 404 can mean "deleted".
            from . import claude_sessions

            for s in claude_sessions.load(Path(data_dir))[:5]:
                if cloud.session_state(s.get("id", "")) and cloud._api_ok[0]:
                    break
        changed = []
        if jobs is not None:
            for job in list(getattr(jobs, "jobs", {}).values()):
                if job.status == "running" and job.cloud_url:
                    ended = state(job.cloud_url)
                    if ended in cloud.ENDED and jobs.end_with_session(job, ended):
                        changed.append(f"job #{job.id} ({ended} session)")
        for it in devwork.close_ended(Path(data_dir), state):
            changed.append(f"dev request #{it['id']}")
        if changed:
            print(f"[sessions] closed in the Claude app, now done: {', '.join(changed)}")
        return changed


def maybe_sweep(data_dir: Path, jobs=None, every: float = 60) -> None:
    """Before answering "where's that at?": a fresh check unless one ran in the last minute."""
    if time.time() - _last[0] > every:
        try:
            sweep(data_dir, jobs)
        except Exception as e:  # noqa: BLE001 - status still answers from what it knows
            print(f"[sessions] check failed: {e}")


def start(data_dir: Path, jobs=None, every: float = 180) -> None:
    def loop():
        time.sleep(30)   # let startup finish; the first sweep clears anything already stuck
        while True:
            try:
                sweep(data_dir, jobs)
            except Exception as e:  # noqa: BLE001 - never take Jarvis down
                print(f"[sessions] check failed: {e}")
            time.sleep(every)

    threading.Thread(target=loop, daemon=True, name="jarvis-session-sweep").start()
