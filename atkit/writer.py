"""Writes AtKit's events as an agent works, for a harness in Python. A harness in another language writes the same
lines itself: one JSON object on a line, one file for each task, with the format's name and version on the first."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading

from atkit.events import VERSION, checked, unfinished
from atkit.kept import fingerprint, prints, short, sketch

# ponytail: one lock for every file, so that two writers of one task in a process never mix their lines. Use one for
# each file when that slows a harness. Two processes must not write one task at the same time.
LOCK = threading.Lock()


class Writer:
    """Writes the events of one task to its own file in a folder. Another writer of the same task, as after a restart,
    goes on in the same file."""

    def __init__(self, folder, task):
        if not isinstance(task, str) or not task:
            raise ValueError("a task needs its name")
        self.task = task
        # A task's name can hold a slash, or differ from another's by case alone, which some disks do not tell apart.
        # So the file is named by a fingerprint of it, with its plain letters in front for a person to read.
        self.path = Path(folder) / f"{re.sub(r'[^A-Za-z0-9_-]+', '-', task)[:40]}-{short(task)}.jsonl"

    def write(self, kind, turn, at=None, **fields):
        """Add one event, at this moment when no time is given. ValueError or TypeError, and nothing written, when it
        is not an event AtKit can read."""
        if "task" in fields:
            raise ValueError("a writer writes the one task it was made for")
        event = checked({"kind": kind, "task": self.task, "turn": turn, "at": datetime.now(timezone.utc) if at is None else at, **fields})
        event["at"] = event["at"].astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        line = json.dumps(event, allow_nan=False) + "\n"  # whole before the file is touched
        with LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("ab+") as file:
                ready(file)
                file.write(line.encode())


def ready(file):
    """Make a file ready for one more line: give a new one its first line, and mend the end of one whose last line has
    no line feed. A line a crash cut short is taken off: it cannot be read, and the next would be joined to it."""
    size = file.seek(0, os.SEEK_END)
    if size:
        file.seek(size - 1)
        if file.read(1) != b"\n":
            file.seek(0)
            tail = file.read().rpartition(b"\n")[2]
            if unfinished(tail):
                size -= len(tail)
                file.truncate(size)
            else:
                file.write(b"\n")
    if not size:
        file.write(json.dumps({"format": "atkit", "version": VERSION}).encode() + b"\n")


def wrote(changes):
    """The fields of a `call_end` that changed files, from {path: (text before, text after)}. None stands for a file
    that is not there. A path is absolute, or from the repository's root. The event holds the paths, the fingerprints
    of the lines that came and went and the sketches of those that came, and none of the text."""
    fields = {"wrote": True, "files": list(changes), "added": {}, "removed": {}, "sketches": {}}
    for path, (before, after) in changes.items():
        old, new = prints(before or ""), prints(after or "")
        fields["added"][path], fields["removed"][path] = sorted(new - old), sorted(old - new)
        fields["sketches"].update((fingerprint(line), sketch(line)) for line in (after or "").split("\n") if fingerprint(line) in new - old)
    return fields
