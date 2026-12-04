"""Lanes: how AtKit reaches a model. A lane is a function that takes a question and returns the answer as text, so an
application can pass its own and AtKit's core needs no model library. Two lanes come built in, through the command lines
of two coding agents and the sign-in the person already has there, so no key is set up: Claude Code and Codex. Both run
with no tools and none of the person's settings or rules, in an empty folder of their own, and save no session, so a
lane's own runs never show up in the logs AtKit reads. A lane only answers: nothing it says is run."""

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
from typing import Callable, NamedTuple

LIMIT = 300  # the seconds a lane has for one answer
MODEL = "claude-opus-5-5"  # the Claude Code lane's model, unless one is named


class Lane(NamedTuple):
    """A way to ask a model: its name, the maker of the model behind it, and `ask(question) -> answer`."""

    name: str
    maker: str
    ask: Callable[[str], str]


class LaneError(RuntimeError):
    """A lane gave no answer: its program failed, ran out of time, or said nothing."""


def run(argv, question, limit=LIMIT):
    """Run a lane's program in an empty folder of its own, with the question on its input, and return what it printed.
    Everything the program starts is stopped once it has answered, or at the time limit. Where the program fails, the
    error says why, from what it printed when it wrote no error of its own."""
    with tempfile.TemporaryDirectory(prefix="atkit-lane-") as folder:
        one = subprocess.Popen(argv, cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            printed, said = one.communicate(question, timeout=limit)
        except subprocess.TimeoutExpired:
            stop(one.pid)
            one.communicate()
            raise LaneError(f"{Path(argv[0]).name} gave no answer within {limit} seconds") from None
        finally:
            stop(one.pid)  # what it left running in the background
    if one.returncode:
        raise LaneError(f"{Path(argv[0]).name} ended with exit code {one.returncode}: {(said.strip() or why(printed))[-300:]}")
    return printed


def why(printed):
    """The reason an agent's JSON answer gives for failing, as Claude Code's does in `result`, or what was printed."""
    try:
        answer = json.loads(printed)
    except ValueError:
        return printed.strip()
    return str(answer.get("result") or answer) if isinstance(answer, dict) else printed.strip()


def stop(group):
    """Stop a lane's program and all it started. Its own process leads the group, as it was started in a session of its own."""
    try:
        os.killpg(group, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):  # macOS says no where all that is left has already ended
        pass


def claude_code(model=MODEL, limit=LIMIT):
    """The Claude Code lane, or None where Claude Code is not installed. It runs in safe mode, which leaves out the
    person's CLAUDE.md files, skills, plugins, hooks and servers, and with no tools at all."""
    program = shutil.which("claude")
    if not program:
        return None

    def ask(question):
        printed = run([program, "-p", "--safe-mode", "--tools", "", "--no-session-persistence", "--output-format", "json", "--model", model], question, limit)
        try:
            answer = json.loads(printed)
        except ValueError:
            raise LaneError("Claude Code's answer is not the JSON it promised") from None
        if not isinstance(answer, dict) or answer.get("is_error") or not isinstance(answer.get("result"), str) or not answer["result"].strip():
            raise LaneError(f"Claude Code gave no answer: {str(answer.get('result') if isinstance(answer, dict) else answer)[:300]}")
        return answer["result"]

    return Lane("Claude Code", "Anthropic", ask)


def codex(model=None, limit=LIMIT):
    """The Codex lane, or None where Codex is not installed. It runs in a read-only sandbox, without the person's
    config.toml or rules files; with no model named, Codex's own default answers."""
    program = shutil.which("codex")
    if not program:
        return None

    def ask(question):
        with tempfile.TemporaryDirectory(prefix="atkit-answer-") as kept:  # apart from the folder the agent works in
            answer = Path(kept) / "answer.txt"
            run([program, "exec", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules", "--sandbox", "read-only", "--color", "never",
                 "--output-last-message", str(answer), *(["--model", model] if model else []), "-"], question, limit)
            words = answer.read_text(encoding="utf-8", errors="replace") if answer.is_file() else ""
        if not words.strip():
            raise LaneError("Codex gave no answer")
        return words

    return Lane("Codex", "OpenAI", ask)


def available():
    """The built-in lanes that can run on this machine."""
    return [lane for lane in (claude_code(), codex()) if lane]
