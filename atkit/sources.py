"""Where AtKit finds logs by itself, so that nobody picks a folder. Claude Code's and Codex's own folders are known
places. Beyond them AtKit looks where applications keep their data and in the hidden folders of the home folder, and
knows an agent's folder by what its files look like, wherever an application keeps it: no application has to know
AtKit. A tool may also put AtKit's events in AtKit's inbox, in a folder of its own. Where a tool's events name the
agent session behind them, with `agent_session` on a `turn_start`, the agent's own log of that session is not read
again."""

from functools import lru_cache
from itertools import islice
import json
import os
from pathlib import Path
import time
from typing import NamedTuple

from atkit import claude_code, codex, events, out

# How many folders down AtKit looks. Applications keep their data a few folders down, agents' folders and the profiles
# of their accounts among it. The hidden folders of the home folder also hold package caches, large and deep, where no
# agent keeps its logs. ponytail: fixed depths, about two seconds on one Mac; a folder that lies deeper can be named.
DEEP, SHALLOW = 6, 4
SKIMMED = 20  # the lines of a file read to tell its shape
READERS = {"Claude Code": claude_code, "Codex": codex}


class Source(NamedTuple):
    """A place AtKit reads: what reads it ("Claude Code", "Codex" or "events"), the folder that reader reads, how AtKit
    came to it ("known", "inbox", "added" or "found"), its name, and whether the person switched it off."""
    kind: str
    folder: Path
    how: str
    name: str
    off: bool = False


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


def settings():
    """What the person set in sources.json, in AtKit's folder: the folders they added and those they switched off, as
    {"added": [folders], "off": [folders]}."""
    path = home() / "sources.json"
    if not path.exists():
        return {"added": [], "off": []}
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise ValueError(f"{path} is not AtKit's sources file") from None
    if not (isinstance(saved, dict) and all(isinstance(saved.get(key), list) and all(isinstance(one, str) for one in saved[key]) for key in ("added", "off"))):
        raise ValueError(f"{path} is not AtKit's sources file")
    return {"added": saved["added"], "off": saved["off"]}


def named(folder):
    """What reads a folder the person names, as (kind, the folder its reader reads), or None where it holds nothing
    AtKit reads. A Claude Code folder or its projects folder, a Codex folder or its sessions folder, or a folder of
    AtKit's events."""
    folder = Path(folder).expanduser().resolve()
    if folder.name == "projects" and claude_shaped(folder):
        return "Claude Code", folder
    if folder.name == "sessions" and codex_shaped(folder):
        return "Codex", folder.parent
    try:
        with os.scandir(folder) as listing:
            return recognised(folder, list(listing))
    except OSError:
        return None


def add(folder):
    """Add a folder for AtKit to read, by what it holds, and switch it on. ValueError for one AtKit cannot read."""
    shaped = named(folder)
    if shaped is None:
        raise ValueError(f"{folder} holds no Claude Code or Codex sessions and no AtKit events")
    found, saved = shaped[1], settings()
    saved["added"] = [one for one in saved["added"] if Path(one) != found] + [str(found)]
    saved["off"] = [one for one in saved["off"] if Path(one) != found]
    out.replace(home() / "sources.json", saved)


def switch(folder, on):
    """Switch a source off, or back on. Off, a folder switches off every source in it, such as all the agents'
    folders of one application."""
    shaped = named(folder)
    found = shaped[1] if shaped else Path(folder).expanduser().resolve()
    saved = settings()
    saved["off"] = [one for one in saved["off"] if Path(one) != found] + ([] if on else [str(found)])
    out.replace(home() / "sources.json", saved)


def places():
    """Where AtKit looks for agents' folders that nobody named, how many folders down, and whether only the hidden
    folders at the top: where applications keep their data, and the home folder's hidden folders."""
    return [(Path.home() / "Library" / "Application Support", DEEP, False), (Path.home(), SHALLOW, True)]


def skim(path):
    """The first lines of a file, parsed, leaving out those that are not JSON."""
    try:
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in islice(lines, SKIMMED):
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
    except OSError:
        return


def claude_shaped(projects):
    """Whether a folder is Claude Code's projects folder: folders of session files, whose lines name their session."""
    return any(isinstance(line, dict) and line.get("sessionId") and line.get("type") in ("user", "assistant")
               for path in islice(projects.glob("*/*.jsonl"), 5) for line in skim(path))


def codex_shaped(sessions):
    """Whether a folder is Codex's sessions folder: files whose first line says which Codex wrote them."""
    return any(codex.meta(path) for path in islice(sessions.rglob("rollout-*.jsonl"), 3))


def events_shaped(folder):
    """Whether a folder holds AtKit's events: files whose first line is AtKit's format line."""
    return any(isinstance(line, dict) and line.get("format") == "atkit"
               for path in islice(folder.glob("*.jsonl"), 3) for line in islice(skim(path), 1))


def recognised(folder, entries):
    """What reads a folder, by what its files look like, as (kind, the folder its reader reads), or None. `entries`
    are what the folder holds."""
    inner = {entry.name for entry in entries if folder_entry(entry)}
    if "projects" in inner and claude_shaped(folder / "projects"):
        return "Claude Code", folder / "projects"
    if "sessions" in inner and codex_shaped(folder / "sessions"):
        return "Codex", folder
    if any(entry.name.endswith(".jsonl") for entry in entries) and events_shaped(folder):
        return "events", folder
    return None


def folder_entry(entry):
    try:
        return entry.is_dir(follow_symlinks=False)  # a link may lead anywhere, even back up
    except OSError:
        return False


@lru_cache(maxsize=None)
def search(root, depth, hidden):
    """The agents' folders below a folder, at most `depth` folders down, found by their shape, as (kind, folder).
    With `hidden`, only the hidden folders at the top are looked in. A folder is searched once in a run."""
    found, stack = [], [(Path(root), 0)]
    while stack:
        folder, level = stack.pop()
        try:
            with os.scandir(folder) as listing:
                entries = list(listing)
        except OSError:
            continue  # a folder the person may not read, or one that has gone
        shaped = recognised(folder, entries) if level else None  # the place itself is never an agent's folder
        if shaped:
            found.append(shaped)
        elif level < depth:
            inner = sorted((entry.name, Path(entry.path)) for entry in entries if folder_entry(entry))
            stack += [(path, level + 1) for name, path in reversed(inner) if not (hidden and not level and not name.startswith("."))]
    return tuple(found)


def sources():
    """Every place AtKit reads: the known places, AtKit's inbox, then the folders found by their shape. A folder is
    listed once, however it was come to."""
    listed, seen, saved = [], set(), settings()
    off = [Path(one) for one in saved["off"]]

    def put(kind, folder, how, name):
        place = Path(folder).resolve()
        if place not in seen:
            seen.add(place)
            listed.append(Source(kind, Path(folder), how, name, any(place == one or one in place.parents for one in off)))

    if claude_code.HOME.is_dir():
        put("Claude Code", claude_code.HOME, "known", "Claude Code")
    if any((codex.home() / one).is_dir() for one in ("sessions", "archived_sessions")):
        put("Codex", codex.home(), "known", "Codex")
    for name, folder in apps().items():
        put("events", folder, "inbox", name)
    for shaped in filter(None, map(named, saved["added"])):
        put(*shaped, "added", "added")
    for root, depth, hidden in places():
        for kind, folder in search(root, depth, hidden):
            put(kind, folder, "found", "AtKit events" if kind == "events" else kind)
    return listed


def gone():
    """The folders the person added that AtKit can no longer read."""
    return [Path(one) for one in settings()["added"] if named(one) is None]


def claude_sessions(folder, days=None):
    """How many Claude Code sessions in a projects folder changed in the last `days` days, or at all."""
    since = time.time() - days * 86400 if days else 0
    stems = {}
    for path in Path(folder).rglob("*.jsonl"):
        stems[path.stem] = max(stems.get(path.stem, 0), path.stat().st_mtime)
    return sum(changed >= since for changed in stems.values())


def found(days=None):
    """What there is to read, as (name, folder, sessions, sessions AtKit cannot read, how it was found). A source with
    nothing is left out, unless the person switched it off or added it."""
    rows = []
    for one in sources():
        if one.kind == "Claude Code":
            count, unread = claude_sessions(one.folder, days), 0
        elif one.kind == "Codex":
            count, unread = len(codex.sessions(one.folder, days=days)), codex.unknown(one.folder, days=days)
        else:
            count, unread = sum(1 for _ in one.folder.rglob("*.jsonl")), 0
        if count or one.off or one.how == "added":
            rows.append((one.name, one.folder, count, unread, one.how + (", off" if one.off else "")))
    return rows


def read(days=None):
    """The events of every source, one task at a time: those of tools' events first, then the agents' own logs, less
    the sessions the events already hold. A session in two agents' folders, such as a backup, is read once."""
    listed, held = [one for one in sources() if not one.off], set()
    for one in listed:
        if one.kind == "events":
            for event in events.read(one.folder):
                if event["kind"] == "turn_start" and event.get("agent_session"):
                    held.add(str(event["agent_session"]))
                yield event
    for kind, reader in READERS.items():
        folders = [one.folder for one in listed if one.kind == kind]
        if folders:
            yield from (event for event in reader.read(*folders, days=days) if event["task"] not in held)


def said(task, turn):
    """What was said around a turn, from the agent's folder that holds its session."""
    words = (None, None, None, None)
    for one in sources():
        if one.kind in READERS and not one.off:
            words = READERS[one.kind].said(task, turn, one.folder)
            if any(words):
                break
    return words


def wrote(task):
    """What each call of a session wrote, as the agent's own reader gives it, from the agent's folder that holds it."""
    for one in sources():
        if one.kind in READERS and not one.off:
            found = list(READERS[one.kind].wrote(task, one.folder))
            if found:
                return found
    return []


def later(task, turn, until=None):
    """What the person asked for and wrote after a turn, up to the turn `until`, whole, from the agent's folder that
    holds its session."""
    for one in sources():
        if one.kind in READERS and not one.off:
            asked, after = READERS[one.kind].later(task, turn, until, one.folder)
            if asked or after:
                return asked, after
    return None, []
