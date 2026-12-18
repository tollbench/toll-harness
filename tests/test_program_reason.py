"""Why the agent's program stopped, sorted into a few fixed reasons (staging, 17 Dec 2026).

Sam's step was stopped on three "claude exited with 1" in ten seconds, each run a second long,
while the Claude program on his computer was being replaced by its own update; for six days
before, Bree's wakes had ended "codex exited with 1" on a revoked sign-in. The program's own
words were thrown away, so nobody could tell a sign-in from an update from a crash.

What must hold: the bench is told one fixed reason (not signed in, updated just before this
run, the HTTP status its model service answered, or the plain exit), never the program's own
words; those words go to the log on this computer as one line. The programs here are
stand-ins: no model is called."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from tests.fakebench import item
from toll_harness import known, wake
from toll_harness.handoff import FAILED, hand_off

SRC = str(Path(__file__).resolve().parents[1] / "src")
SIGNED_OUT = "`claude` is not signed in: run `claude` once, with no arguments, to sign in"


def _result(words: str, status: int | None) -> str:
    return json.dumps({"type": "result", "subtype": "success", "is_error": True,
                       "result": words, "api_error_status": status})


def _done(code: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["x"], code, stdout=stdout, stderr=stderr)


FAILING = textwrap.dedent("""\
    #!{python}
    import os, sys
    sys.stdin.read()
    print(os.environ.get("OUT", ""))
    print(os.environ.get("ERR", ""), file=sys.stderr)
    sys.exit(1)
""")


@pytest.fixture
def programs(tmp_path, monkeypatch):
    """A folder for stand-in programs, first on PATH; the bridge runs from this checkout."""
    folder = tmp_path / "bin"
    folder.mkdir()
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("PYTHONPATH", SRC)  # the bridge runs as python -m toll_harness.wake
    monkeypatch.delenv("TOLL_AGENT_CONFIG", raising=False)
    monkeypatch.delenv("TOLL_HARNESS_BASE_URL", raising=False)
    return folder


def _failing(folder, name="claude"):
    path = folder / name
    path.write_text(FAILING.format(python=sys.executable))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_the_claude_error_result_is_read_with_its_status():
    stream = "\n".join([json.dumps({"type": "system", "subtype": "init"}),
                        _result("Failed to authenticate. API Error: 401 OAuth token has expired",
                                401)])
    assert wake.claude_error(stream) == (
        "Failed to authenticate. API Error: 401 OAuth token has expired", 401)
    # the status in the words when the field is missing
    assert wake.claude_error(_result("API Error: 529 Overloaded", None))[1] == 529
    # a run that ended well, or printed nothing, has no error
    ok = json.dumps({"type": "result", "is_error": False, "result": "ok"})
    assert wake.claude_error(ok) == ("", None) and wake.claude_error("") == ("", None)


def test_each_failure_gets_its_fixed_reason_and_keeps_its_own_words_apart():
    began = time.time()
    # a sign-in the model service refused
    reason, own = wake.failed_run("claude", "claude", _done(
        1, _result("Failed to authenticate. API Error: 401 token expired", 401)), began, True)
    assert reason == SIGNED_OUT and own == "Failed to authenticate. API Error: 401 token expired"
    # Codex's words for a revoked sign-in (Bree, Dec 11 to 17)
    revoked = ("Your access token could not be refreshed because your refresh token was "
               "revoked. Please log out and sign in again.")
    reason, own = wake.failed_run("codex", "codex", _done(1, "", revoked), began)
    assert reason.startswith("`codex` is not signed in") and own == revoked
    # the model service busy or limited: its status, never its words
    reason, own = wake.failed_run("claude", "claude", _done(
        1, _result("API Error: 529 Overloaded", 529)), began, True)
    assert reason == "claude exited with 1: its model service answered 529"
    assert own == "API Error: 529 Overloaded"
    # nothing to sort: the plain exit, and the last line kept for this computer
    reason, own = wake.failed_run("gemini", "gemini", _done(2, "", "boom\nTypeError: x\n"),
                                  began)
    assert reason == "gemini exited with 2" and own == "TypeError: x"
    # every reason is one the watch lets through to the bench
    for told in (SIGNED_OUT, "claude exited with 1: its model service answered 529",
                 "claude exited with 1 on account 2 of 2: its model service answered 429",
                 "claude exited with 1: it was updated on this computer just before this run",
                 "claude exited with 1 on account 1 of 2"):
        assert wake.bridge_reason(told) == told, told
    assert wake.bridge_reason("claude exited with 1: OAuth token has expired") == ""


def test_a_program_updated_while_the_harness_ran_says_so(tmp_path, monkeypatch):
    program = _failing(tmp_path)
    began = time.time()
    # no watch start known (a test, a one-off wake): never claimed
    assert not wake.updated_just_before(str(program), began)
    # the watch started before the program's file changed: an update in place
    monkeypatch.setenv(wake.SINCE_ENV, str(time.time() - 3600))
    _failing(tmp_path)          # written again now, as an update would
    assert wake.updated_just_before(str(program), began)
    reason, _ = wake.failed_run("claude", str(program), _done(1, "", "Error: ENOENT"), began)
    assert reason == "claude exited with 1: it was updated on this computer just before this run"
    # the watch started after the program last changed: nothing claimed
    monkeypatch.setenv(wake.SINCE_ENV, str(time.time() + 5))
    assert not wake.updated_just_before(str(program), began)


def test_the_bridge_tells_the_bench_the_reason_and_keeps_the_words_here(tmp_path, programs,
                                                                         monkeypatch):
    _failing(programs, "claude")
    monkeypatch.setenv("OUT", _result("Failed to authenticate. API Error: 401 private words",
                                      401))
    monkeypatch.setenv("ERR", "")
    command = known.wake_argv({"agent": "claude"})
    result = hand_off(command, item("it_1"), time_limit=30, cwd=str(tmp_path))
    assert result.status == FAILED
    assert result.reported == "the command exited with 3: " + SIGNED_OUT
    assert "private words" not in result.reported               # never sent
    assert result.own == "Failed to authenticate. API Error: 401 private words"
    assert result.own_line == wake.OWN_SAID + result.own        # this computer's log


def test_a_plain_exit_keeps_the_old_reason(tmp_path, programs, monkeypatch):
    _failing(programs, "claude")
    monkeypatch.setenv("OUT", "")
    monkeypatch.setenv("ERR", "Segmentation fault")
    result = hand_off(known.wake_argv({"agent": "claude"}), item("it_2"), time_limit=30,
                      cwd=str(tmp_path))
    assert result.reported == "the command exited with 3: claude exited with 1"
    assert result.own == "Segmentation fault"
