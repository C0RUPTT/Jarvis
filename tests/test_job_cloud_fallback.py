"""Jobs #45-#47 (Apex guides into C0RUPTT/Apex-Guide) failed with a generic "not enough memory ...
create jarvis-workspace" message. Real chain: the repository was empty (no commits), so a cloud
session couldn't start; the real error from Claude Code was lost (terminal codes left junk as the
"last line"); and on a 1 GB server the local fallback refused instantly (700 MB needed + a 1 GB
total check), so the made-up workspace message was all the user heard.

    python -m pytest tests/test_job_cloud_fallback.py   (or: python tests/test_job_cloud_fallback.py)
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jarvis import cloud, jobs  # noqa: E402


def _runner(tmp: Path, finished: list):
    with mock.patch.object(jobs.threading, "Thread"):   # no background loop in tests
        return jobs.JobRunner(tmp, tmp / "projects", "m", "default", finished.append)


def test_screen_error_keeps_the_real_message():
    raw = (b"\x1b[>4m\x1b[<u  No, exit>Yes, I trust this folder\r\n"
           b"\x1b[>4m\x1b[<uError: Cloud session create failed: repository has no branches\r\n"
           b"\x1b[>4m\x1b[<u\x1b[?2026h78\x1b]0;claude\x07")
    assert cloud._screen_error(raw) == "Error: Cloud session create failed: repository has no branches"
    assert b"\x1b" not in cloud.ANSI.sub(b"", raw)


def test_small_server_never_runs_jobs_locally():
    # A local job on the 1 GB server pushed it into swap and Jarvis took minutes to answer anything.
    with mock.patch.dict("os.environ", {"JARVIS_LOCAL_JOB_MB": ""}):
        assert not jobs.JobRunner.local_jobs_allowed(960)
        assert jobs.JobRunner.local_jobs_allowed(4000)
        assert jobs.JobRunner.local_job_mb(4000) == 700
    with mock.patch.dict("os.environ", {"JARVIS_LOCAL_JOB_MB": "500"}):   # explicit override
        assert jobs.JobRunner.local_jobs_allowed(960)
        assert jobs.JobRunner.local_job_mb(960) == 500


def test_normalize_repo():
    with mock.patch.object(cloud.github, "token", return_value="k"), \
            mock.patch.object(cloud.github, "whoami", return_value="C0RUPTT"), \
            mock.patch.object(cloud, "_gh", return_value=(200, {"full_name": "C0RUPTT/Apex-Guide"})) as gh:
        assert cloud.normalize_repo("https://github.com/c0ruptt/apex-guide.git") == ("C0RUPTT/Apex-Guide", "")
        assert gh.call_args[0][1] == "/repos/c0ruptt/apex-guide"
        assert cloud.normalize_repo("Apex-Guide")[0] == "C0RUPTT/Apex-Guide"
        assert gh.call_args[0][1] == "/repos/C0RUPTT/Apex-Guide"


def test_empty_repo_gets_a_first_commit_before_cloning():
    calls = []

    def gh(method, path, body=None):
        calls.append((method, path))
        if path.endswith("/commits?per_page=1"):
            return 409, {"message": "Git Repository is empty."}
        return 201, {}

    tmp = Path(tempfile.mkdtemp())
    with mock.patch.object(cloud.github, "token", return_value="k"), mock.patch.object(cloud, "_gh", gh), \
            mock.patch.object(cloud.subprocess, "run", return_value=mock.Mock(returncode=0, stderr="")) as run:
        path, error = cloud.prepare_repo("C0RUPTT/Apex-Guide", tmp)
    assert not error and path.endswith("Apex-Guide")
    assert ("PUT", "/repos/C0RUPTT/Apex-Guide/contents/README.md") in calls
    assert "clone" in run.call_args[0][0]


def test_empty_repo_that_cant_be_seeded_says_so():
    def gh(method, path, body=None):
        return (409, {}) if method == "GET" else (403, {"message": "Resource not accessible by personal access token"})

    with mock.patch.object(cloud.github, "token", return_value="k"), mock.patch.object(cloud, "_gh", gh):
        path, error = cloud.prepare_repo("C0RUPTT/Apex-Guide", Path(tempfile.mkdtemp()))
    assert not path and "is empty" in error and "403" in error and "not accessible" in error


def test_workspace_that_exists_but_is_invisible_to_the_key():
    def gh(method, path, body=None):
        if method == "GET":
            return 404, {"message": "Not Found"}
        return 422, {"message": "Repository creation failed.",
                     "errors": [{"message": "name already exists on this account"}]}

    with mock.patch.object(cloud.github, "token", return_value="k"), \
            mock.patch.object(cloud.github, "whoami", return_value="C0RUPTT"), mock.patch.object(cloud, "_gh", gh):
        ws, error = cloud.ensure_workspace()
    assert not ws and "exists but my GitHub key can't see it" in error


def test_failed_job_reports_the_real_cloud_error_not_a_generic_one():
    tmp = Path(tempfile.mkdtemp())
    finished: list = []
    runner = _runner(tmp, finished)
    job = runner.submit("Write an Apex beginner's guide", repo="C0RUPTT/Apex-Guide")
    launches = []

    def launch(task, job_id, cwd, log_file=None):
        launches.append(job_id)
        return "", "Error: Cloud session create failed: Request failed with status code 403"

    with mock.patch.object(cloud, "enabled", return_value=True), \
            mock.patch.object(cloud, "normalize_repo", return_value=("C0RUPTT/Apex-Guide", "")), \
            mock.patch.object(cloud, "prepare_repo", return_value=(str(tmp / "projects" / "Apex-Guide"), "")), \
            mock.patch.object(cloud, "launch", launch), \
            mock.patch.object(runner, "_memory", return_value=(100.0, 960.0)), \
            mock.patch.object(jobs.time, "sleep"):
        runner._run(job)
    assert len(launches) == 2, "one retry expected"
    assert job.status == "failed" and finished == [job]
    assert "status code 403" in job.result, job.result
    assert "100 MB free" in job.result and "jarvis-workspace" not in job.result, job.result


def test_job_with_repo_runs_in_cloud_without_free_memory():
    tmp = Path(tempfile.mkdtemp())
    runner = _runner(tmp, [])
    job = runner.submit("Write guides", repo="apex-guide")
    with mock.patch.object(cloud, "enabled", return_value=True), \
            mock.patch.object(cloud, "normalize_repo", return_value=("C0RUPTT/Apex-Guide", "")), \
            mock.patch.object(cloud, "prepare_repo", return_value=(str(tmp), "")), \
            mock.patch.object(cloud, "launch", return_value=("https://claude.ai/code/session_abc", "")), \
            mock.patch.object(runner, "_memory", return_value=(10.0, 960.0)), \
            mock.patch.object(jobs.threading, "Thread"):
        runner._run(job)
    assert job.status == "running" and job.cloud_url.endswith("session_abc") and job.repo == "C0RUPTT/Apex-Guide"


if __name__ == "__main__":
    t0 = time.time()
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    print(f"all passed in {time.time() - t0:.1f}s")
