"""A reader for Codex's own session logs: it turns each session into AtKit's events, one session at a time.

Codex keeps a record of each thing that is done: a command with its exit code, a change to files with its diff, a call
of a tool, and the start and end of each turn. Its agents can start other agents, each with a file of its own that names
the session it works for, so a session's work is read from all of its files, and the words in an agent's own file are
between agents, not a person's. Codex logs no "ready" claim either: the work a person asked for counts as one result,
marked `implied`, where the agent last stopped by itself after changing files. Only names, times and outcomes are
taken, with the fingerprints and sketches of the lines a change wrote and a commit's name read from what `git commit`
prints. `said` alone reads what was said, to show it back to the person who said it and keep it nowhere."""

from collections import defaultdict
from datetime import datetime, timezone
import heapq
import json
import os
from pathlib import Path
import shlex
import time

from atkit.claude_code import COMMITTED, changes_nothing, checks, followed, heard, program
from atkit.events import checked
from atkit.kept import diff, fingerprint, prints, sketch

SHELLS = frozenset({"sh", "bash", "zsh"})
PERSON = (None, "composer")  # what starts a person's turn: a message typed in, or a log that does not say


def home():
    """Codex's own folder: where CODEX_HOME says, else ~/.codex."""
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def files(*folders):
    """The session files in Codex folders, Codex's own by default: in their sessions and archived sessions. A file in
    two folders, such as a backup, is read once, from its largest copy."""
    largest = {}
    for folder in folders or (home(),):
        for root in (Path(folder) / "sessions", Path(folder) / "archived_sessions"):
            for path in root.rglob("*.jsonl") if root.is_dir() else ():
                if path.name not in largest or path.stat().st_size > largest[path.name].stat().st_size:
                    largest[path.name] = path
    return sorted(largest.values())


def meta(path):
    """What the first line of a Codex session file says of it, or None for a file that is none."""
    try:
        with path.open(encoding="utf-8", errors="replace") as lines:
            entry = json.loads(lines.readline())
    except (OSError, ValueError):
        return None
    payload = entry.get("payload") if isinstance(entry, dict) else None
    if entry.get("type") != "session_meta" or not isinstance(payload, dict) or not payload.get("cli_version"):
        return None
    return payload


def known(members):
    """Whether a session is in the shape this reader knows, where each thing done has a record of its own. A session
    whose turns have no such record in any of its files is in another shape, and is not read wrongly as one where
    nothing was done. Its agents' files count: a session can leave all of its work to them.
    ponytail: the shape is told by its records; a check of the version's number when a second shape comes."""
    started = False
    for path, _ in members:
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if '"item_completed"' in line:
                    return True
                started = started or '"task_started"' in line
    return not started


def sessions(*folders, days=None):
    """The sessions, as {session: [(path, what its first line says), ...]}: a session's own file and those of the agents
    it started, which name it. With `days`, only sessions with a file changed in the last that many days."""
    found = defaultdict(list)
    for path in files(*folders):
        first = meta(path)
        if first:
            found[str(first.get("session_id") or first.get("id"))].append((path, first))
    since = time.time() - days * 86400 if days else 0
    return {task: members for task, members in found.items() if max(path.stat().st_mtime for path, _ in members) >= since}


def read(*folders, days=None):
    """AtKit's events for every Codex session in Codex folders, Codex's own by default, one session at a time. With
    `days`, only the sessions changed in the last that many days. A session in a shape this reader does not know is
    left out; `unknown` counts them."""
    for task, members in sessions(*folders, days=days).items():
        if known(members):
            yield from session(task, members)


def unknown(*folders, days=None):
    """How many sessions are in a shape this reader does not know."""
    return sum(not known(members) for members in sessions(*folders, days=days).values())


def entries(path, agent):
    """The lines of a session file, parsed, each with whether the file is that of an agent another agent started."""
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue  # a line cut off by a crash
            if isinstance(entry, dict) and isinstance(entry.get("payload"), dict) and entry.get("timestamp"):
                yield entry, agent


def moment(milliseconds, otherwise):
    """A time Codex gives in milliseconds since 1970, in UTC, or `otherwise` where it gives none."""
    if isinstance(milliseconds, (int, float)) and not isinstance(milliseconds, bool):
        return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).isoformat()
    return otherwise


def command(value):
    """The command line a record names. Codex gives it as a list of words, a shell's own words first where a shell runs
    it, and the line the shell runs is the last of them."""
    try:
        words = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return str(value)
    if not isinstance(words, list) or not all(isinstance(word, str) for word in words):
        return str(value)
    if len(words) >= 3 and Path(words[0]).name in SHELLS and words[1].startswith("-") and "c" in words[1]:
        return words[-1]
    return shlex.join(words)


def edits(changes):
    """The fields of a `call_end` that changed files, from Codex's record of the change: the paths, and the lines that
    came and went as fingerprints, with the sketches of those that came. None of the text."""
    fields = {"files": [], "added": {}, "removed": {}, "sketches": {}}
    for path, change in changes.items():
        if not isinstance(change, dict):
            continue
        target = str(change.get("move_path") or path)
        fields["files"].append(target)
        came, went = [], set()
        if change.get("type") == "add":
            came = str(change.get("content") or "").split("\n")
        elif change.get("type") == "delete":
            went = prints(str(change.get("content") or ""))
        else:
            for _, sign, text in diff(str(change.get("unified_diff") or "")):
                if sign == "+":
                    came.append(text)
                elif fingerprint(text):
                    went.add(fingerprint(text))
        marks = {fingerprint(line): sketch(line) for line in came if fingerprint(line)}
        if marks:
            fields["added"][target] = sorted(marks)
            fields["sketches"].update(marks)
        if went:
            fields["removed"][target] = sorted(went)
    return {name: value for name, value in fields.items() if value or name == "files"}


def patched(change):
    """The text of one file's change, as the lines of a patch, as `claude_code.patched` gives them."""
    if change.get("type") in ("add", "delete"):
        sign = "+" if change["type"] == "add" else "-"
        return [sign + line for line in str(change.get("content") or "").split("\n")]
    lines = []
    for line in str(change.get("unified_diff") or "").split("\n"):
        if line.startswith("@@"):
            lines += ["@@"] * bool(lines)
        elif line[:1] in ("+", "-", " ") and line[:3] not in ("+++", "---"):
            lines.append(line)
    return lines


def text(content):
    """The words of a message's content, or None where it holds none."""
    parts = content if isinstance(content, list) else [content]
    words = [str(part.get("text") or "") for part in parts if isinstance(part, dict)]
    return "\n".join(word for word in words if word) or None


def session(task, members):
    """The events of one session, from its own file and those of the agents it started."""
    turn, repo, model, effort, version = 0, None, None, None, None
    wrote, commit, ended = False, None, None
    seen, spent = set(), set()  # each record counts once, wherever it is kept

    def event(kind, at, **fields):
        return checked({"kind": kind, "task": task, "turn": turn, "at": at, **fields})

    def result():
        """What the agent did since the person's last message, as one result: it changed files and stopped by itself."""
        if wrote and ended:
            at, last, where = ended
            yield event("result", at, turn=last, ready=True, implied=True, **({"repo": where} if where else {}), **({"commit": commit} if commit else {}))

    streams = (entries(path, bool(first.get("parent_thread_id"))) for path, first in members)
    for entry, agent in heapq.merge(*streams, key=lambda pair: str(pair[0]["timestamp"])):
        at, payload, kind = entry["timestamp"], entry["payload"], entry.get("type")
        if kind == "session_meta" and not agent:
            repo, version = payload.get("cwd") or repo, payload.get("cli_version") or version
        elif kind == "turn_context" and not agent:
            repo, model, effort = payload.get("cwd") or repo, payload.get("model") or model, payload.get("effort") or effort
        elif kind == "token_usage_record" and payload.get("response_id") not in spent:
            spent.add(payload.get("response_id"))
            usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
            cached = usage.get("cached_input_tokens") or 0
            # ponytail: Codex counts the cached tokens inside input_tokens, as OpenAI's usage does.
            whole = usage.get("input_tokens")
            # Codex names a turn's model and effort just after the turn starts, so they go with the tokens they spent.
            yield event("usage", at, model=model, effort=effort, input=whole - cached if isinstance(whole, int) else whole, cached_input=cached, output=usage.get("output_tokens"))
        elif kind == "event_msg" and not agent and payload.get("type") == "task_started":
            person = (payload.get("turn_attribution") or {}).get("turn_trigger") in PERSON
            if person:
                # The person is back. A turn that something else starts, such as a review, goes on with the same work.
                yield from result()
                wrote, commit = False, None
            ended = None
            turn += 1
            yield event("turn_start", at, provider="openai", started_by="person" if person else "automation", harness_version=version)
            if person:
                yield event("message", at, mode="start")
        elif kind == "event_msg" and not agent and payload.get("type") in ("task_complete", "turn_aborted"):
            stopped = payload.get("type") == "task_complete"
            ended = (at, turn, repo) if stopped else None
            yield event("turn_end", at, outcome="completed" if stopped else "interrupted")
        elif kind == "event_msg" and payload.get("type") == "item_completed" and isinstance(payload.get("item"), dict):
            item = payload["item"]
            ident = str(item.get("id"))
            if ident in seen or item.get("type") not in ("CommandExecution", "FileChange", "McpToolCall"):
                continue
            seen.add(ident)
            start, end = moment(payload.get("started_at_ms"), at), moment(payload.get("completed_at_ms"), at)
            if item.get("type") == "CommandExecution":
                line = command(item.get("command"))
                name, harmless = program(line), changes_nothing(line)
                yield event("call_start", start, id=ident, type="command", name=name, line=line, check=checks(line) and not harmless)
                code = item.get("exit_code")
                committed = COMMITTED.search(str(item.get("aggregated_output") or ""))
                if name == "git" and " commit" in line and committed:
                    commit = committed.group(1)
                yield event("call_end", end, id=ident, failed=item.get("status") == "failed" or (isinstance(code, int) and code != 0),
                            wrote=False if harmless else None)
            elif item.get("type") == "FileChange":
                changes = item.get("changes") if isinstance(item.get("changes"), dict) else {}
                # A change only to Codex's own folder, its memories or its settings, is the agent's own notes: no work.
                work = {path: change for path, change in changes.items() if not (Path(path).is_absolute() and Path(path).is_relative_to(home()))}
                applied = item.get("status") == "completed" and not (changes and not work)
                yield event("call_start", start, id=ident, type="tool", name="apply_patch")
                wrote = wrote or (applied and bool(work))
                yield event("call_end", end, id=ident, failed=item.get("status") != "completed", wrote=applied, **(edits(work) if applied else {}))
            else:
                outcome = item.get("result") if isinstance(item.get("result"), dict) else {}
                yield event("call_start", start, id=ident, type="tool", name=str(item.get("tool") or "unnamed"))
                yield event("call_end", end, id=ident, failed=item.get("status") != "completed" or bool(outcome.get("isError")),
                            wrote=False if item.get("readOnlyHint") else None)
    yield from result()


def spoken(task, folder=None):
    """What was said in a session, in order, as `claude_code.spoken` gives it. Only the session's own file is read: the
    words in its agents' files are between agents."""
    turns, person = 0, False
    own = [path for path, first in sessions(*filter(None, [folder])).get(task, []) if not first.get("parent_thread_id")]
    for path in own:
        for entry, _ in entries(path, False):
            payload = entry["payload"]
            if payload.get("type") == "task_started":
                turns += 1
                person = (payload.get("turn_attribution") or {}).get("turn_trigger") in PERSON
            item = payload.get("item") if payload.get("type") == "item_completed" and isinstance(payload.get("item"), dict) else {}
            if item.get("type") == "AgentMessage" and text(item.get("content")):
                yield turns, "agent", text(item.get("content"))
            elif item.get("type") == "UserMessage":
                yield turns, "person" if person else "start", text(item.get("content"))


def wrote(task, folder=None):
    """What each change of a session wrote, in order, as `claude_code.wrote` gives it."""
    members = sessions(*filter(None, [folder])).get(task, [])
    streams, seen = (entries(path, False) for path, _ in members), set()
    for entry, _ in heapq.merge(*streams, key=lambda pair: str(pair[0]["timestamp"])):
        payload = entry["payload"]
        item = payload.get("item") if payload.get("type") == "item_completed" and isinstance(payload.get("item"), dict) else {}
        if item.get("type") != "FileChange" or item.get("status") != "completed" or not isinstance(item.get("changes"), dict) or str(item.get("id")) in seen:
            continue
        seen.add(str(item.get("id")))
        at = datetime.fromisoformat(str(moment(payload.get("completed_at_ms"), entry["timestamp"])))
        for path, change in item["changes"].items():
            lines = patched(change) if isinstance(change, dict) else []
            if lines:
                yield at, str(change.get("move_path") or path), lines


def said(task, turn, folder=None):
    """What was said around a turn, as `claude_code.heard` gives it: to show a person their own words."""
    return heard(spoken(task, folder), turn)


def later(task, turn, until=None, folder=None):
    """What the person asked for, and their messages after a turn, whole: for the judge."""
    return followed(spoken(task, folder), turn, until)
