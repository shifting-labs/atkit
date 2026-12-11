"""The event format: one JSON object on one line, one file for each task. The first line of a file names the format's
version. Every other line is an event with a `kind`, a `task`, a `turn` and `at`, its time in UTC."""

from datetime import datetime
import json
from pathlib import Path
import re

VERSION = 1
# The kinds AtKit reads. Agents differ, so a harness may write kinds of its own: they pass through the reader untouched,
# and the report counts them, so a misspelled kind shows up as a count and is not read as nothing having happened.
KINDS = frozenset({"turn_start", "turn_end", "message", "call_start", "call_end", "ask", "answer", "usage", "result", "stage"})
COMMON = ("kind", "task", "turn", "at")
COMMIT = re.compile(r"[0-9a-fA-F]{7,64}")
SKETCH = re.compile(r"[0-9a-f]{16}")  # a sketch is read as a number, so nothing else may stand for one


def read(folder):
    """The events of every .jsonl file under a folder, as dicts with `at` as a datetime. They come one file at a time,
    each file's in the order of their times, so memory holds one task and never the whole history. ValueError names the
    file and the line of anything that is not an event of this format; it is raised when that line is reached. A last
    line that is still being written is left out, because a harness may be adding to a file while it is read."""
    folder = Path(folder)
    if not folder.is_dir():
        raise ValueError(f"{folder} is not a folder")
    return stream(folder)


def stream(folder):
    seen = set()  # task names only: a task in two files would be judged as two half tasks
    for path in sorted(folder.rglob("*.jsonl")):
        own = []
        with path.open("rb") as lines:  # as bytes: the last line can end in the middle of a character
            first = True
            for number, line in enumerate(lines, 1):
                if not line.strip() or unfinished(line):
                    continue
                try:
                    value = parsed(line)
                    if first:
                        first = False
                        if value.get("format") != "atkit" or value.get("version") != VERSION:
                            raise ValueError(f'the first line must be {{"format": "atkit", "version": {VERSION}}}')
                        continue
                    event = checked(value)
                    if own and event["task"] != own[0]["task"]:
                        raise ValueError(f"a file holds one task, and this one holds {own[0]['task']!r} and {event['task']!r}")
                    own.append(event)
                except ValueError as wrong:
                    raise ValueError(f"{path}:{number}: {wrong}") from None
        if not own:
            continue
        if own[0]["task"] in seen:
            raise ValueError(f"{path}: task {own[0]['task']!r} is in another file too")
        seen.add(own[0]["task"])
        own.sort(key=lambda event: event["at"])  # a stable sort: events of one moment keep their file order
        yield from own


def unfinished(line):
    """Whether a line, as bytes, is still being written or was cut short: it has no line feed yet, as only a file's last
    line can, and it is not complete JSON."""
    if line.endswith(b"\n"):
        return False
    try:
        json.loads(line)
    except ValueError:
        return True
    return False


def parsed(line):
    try:
        value = json.loads(line)
    except ValueError:
        raise ValueError("not JSON") from None
    if not isinstance(value, dict):
        raise ValueError("not a JSON object")
    return value


def checked(event):
    """The event with `at` as a datetime, or ValueError saying what keeps it from being one."""
    missing = [name for name in COMMON if name not in event]
    if missing:
        raise ValueError(f"missing {', '.join(missing)}")
    if not isinstance(event["kind"], str):
        raise ValueError(f"kind is not a name: {event['kind']!r}")
    if not isinstance(event["task"], str) or not event["task"]:
        raise ValueError(f"task is not a name: {event['task']!r}")
    if not isinstance(event["turn"], int) or isinstance(event["turn"], bool):
        raise ValueError(f"turn is not a whole number: {event['turn']!r}")
    for name in ("type", "name"):
        if event["kind"] == "call_start" and not isinstance(event.get(name), (str, type(None))):
            raise ValueError(f"a call's {name} is not a name: {event[name]!r}")
    # A name is saved and shown, so it must not be a command line. The message does not repeat it, for it may hold a secret.
    if event["kind"] == "call_start" and event.get("type") == "command" and re.search(r"[\s/\\]", event.get("name") or ""):
        raise ValueError("a command's name is its program alone, with no path and no arguments")
    if event["kind"] == "call_start" and not isinstance(event.get("line"), (str, type(None))):
        raise ValueError("a call's line is not text")
    if event["kind"] in ("call_start", "call_end") and not isinstance(event.get("id"), str):
        raise ValueError("a call needs an id, to pair its start with its end")
    if event["kind"] in ("ask", "answer") and not isinstance(event.get("id"), str):
        raise ValueError(f"an {event['kind']} needs an id, to pair the ask with its answer")
    if event["kind"] == "answer" and event.get("outcome") not in ("allowed", "denied", "ran out"):
        raise ValueError(f"an answer's outcome is allowed, denied or ran out: {event.get('outcome')!r}")
    if event["kind"] == "stage" and not (isinstance(event.get("stage"), str) and event["stage"]):
        raise ValueError("a stage needs its name")
    if event["kind"] == "stage" and event.get("done") not in (None, True, False):
        raise ValueError(f"done is true or false: {event['done']!r}")
    files = event.get("files")
    if files is not None and not (isinstance(files, list) and all(isinstance(path, str) for path in files)):
        raise ValueError("files is not a list of paths")
    for name in ("added", "removed"):
        lines = event.get(name)
        if lines is not None and not (isinstance(lines, dict) and all(isinstance(found, list) and all(isinstance(one, str) for one in found) for found in lines.values())):
            raise ValueError(f"{name} is not a table of line fingerprints by file")
    sketches = event.get("sketches")
    if sketches is not None and not (isinstance(sketches, dict) and all(isinstance(mark, str) and isinstance(one, str) and SKETCH.fullmatch(one) for mark, one in sketches.items())):
        raise ValueError("sketches is not a table of line sketches by fingerprint")
    # The commit is handed to git as an argument, where anything but a commit's name could be read as an option.
    if event["kind"] == "result" and event.get("commit") is not None and not (isinstance(event["commit"], str) and COMMIT.fullmatch(event["commit"])):
        raise ValueError(f"commit is not a commit's name: {event['commit']!r}")
    try:
        at = datetime.fromisoformat(str(event["at"]))
    except ValueError:
        raise ValueError(f"at is not a time: {event['at']!r}") from None
    if at.tzinfo is None:
        # Times without a zone from two machines cannot be put in order.
        raise ValueError("at has no time zone; write it in UTC, ending in Z")
    return {**event, "at": at}
