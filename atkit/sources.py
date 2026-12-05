"""Where AtKit finds logs by itself, so that nobody picks a folder. Each reader knows where its agent keeps its logs,
and a tool that writes AtKit's events may put them in AtKit's inbox, in a folder of its own. Where a tool's events
name the agent session behind them, with `agent_session` on a `turn_start`, the agent's own log of that session is not
read again."""

import os
from pathlib import Path
import time

from atkit import claude_code, codex, events


def home():
    """AtKit's own folder: where ATKIT_HOME says, else ~/.atkit. It holds the person's labels, AtKit's inbox and the
    reports saved there. A part of it is made only when something is first written there."""
    return Path(os.environ.get("ATKIT_HOME") or Path.home() / ".atkit")


def inbox():
    """Where any tool may put AtKit's events, in a folder of its own. No tool has to."""
    return home() / "events"


def apps():
    """The folders in AtKit's inbox, by name."""
    folder = inbox()
    return {one.name: one for one in sorted(folder.iterdir()) if one.is_dir()} if folder.is_dir() else {}


def claude_sessions(days=None):
    """How many Claude Code sessions changed in the last `days` days, or at all."""
    if not claude_code.HOME.is_dir():
        return 0
    since = time.time() - days * 86400 if days else 0
    stems = {}
    for path in claude_code.HOME.rglob("*.jsonl"):
        stems[path.stem] = max(stems.get(path.stem, 0), path.stat().st_mtime)
    return sum(changed >= since for changed in stems.values())


def found(days=None):
    """What there is to read, as (source, folder, sessions, sessions AtKit cannot read). A source with nothing is left out."""
    rows = []
    if claude_sessions(days):
        rows.append(("Claude Code", claude_code.HOME, claude_sessions(days), 0))
    sessions = codex.sessions(days=days)
    if sessions:
        rows.append(("Codex", codex.home() / "sessions", len(sessions), codex.unknown(days=days)))
    for name, folder in apps().items():
        rows.append((name, folder, sum(1 for _ in folder.rglob("*.jsonl")), 0))
    return rows


def read(days=None):
    """The events of every source found, one task at a time: the applications' first, then the agents' own logs, less
    the sessions an application's events already hold."""
    held = set()
    for folder in apps().values():
        for event in events.read(folder):
            if event["kind"] == "turn_start" and event.get("agent_session"):
                held.add(str(event["agent_session"]))
            yield event
    agents = (claude_code.read(days=days) if claude_code.HOME.is_dir() else (), codex.read(days=days))
    for stream in agents:
        yield from (event for event in stream if event["task"] not in held)


def said(task, turn):
    """What was said around a turn, from the agent log that holds its session."""
    words = claude_code.said(task, turn)
    return words if any(words) else codex.said(task, turn)


def later(task, turn, until=None):
    """What the person asked for and wrote after a turn, up to the turn `until`, whole, from the agent log that holds
    its session."""
    asked, after = claude_code.later(task, turn, until)
    return (asked, after) if asked or after else codex.later(task, turn, until)
