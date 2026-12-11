"""The report as data, for a host that draws its own pages: four tables, each saved as one JSON file. They hold names,
counts and times, and no path. A number that is not known is None and never zero."""

from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path

from atkit import kept, stages

FORMAT, VERSION = "atkit-report", 1
SIGNALS = ("check", "tests", "again", "merged", "follow_up", "said", "judge")


def utc(at):
    return at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def ranged(numbers, out_of):
    """A share in percent with its range and what it is a share of."""
    return {**{name: None if number is None else round(number, 1) for name, number in zip(("value", "low", "high"), numbers)}, "out_of": out_of}


def tables(results, standing=(), called=None, others=None, now=None):
    """The four tables by name. `standing` is a list of Progress, `called` the table of `calls`, and `others` the
    events of kinds AtKit does not read, as {kind: count}."""
    labels, states = Counter(one.label for one in results), Counter(one.state for one in standing)
    summary = {"results": {"all": len(results), "implied": sum(one.implied for one in results), "commit_found": sum(one.found for one in results),
                           "kept": labels["kept"], "not_kept": labels["not kept"], "not_clear": labels["not clear"]},
               "kept_share": ranged(kept.share(results), labels["kept"] + labels["not kept"]),
               "work": {state: states[state] for state in ("moving", "stuck", "done")},
               "stuck_share": ranged(stages.stuck_share(standing), states["moving"] + states["stuck"]),
               "kinds_not_read": dict(sorted((others or {}).items()))}
    rows = {"results": [{"key": one.key, "task": one.task, "turn": one.turn, "at": utc(one.at), "label": one.label, "implied": one.implied, "commit": one.commit,
                         "commit_found": one.found, "signals": {name: one.signals.get(name) for name in SIGNALS}, "trials": one.trials, "why": one.why} for one in results],
            "work": [{"task": one.task, "stage": one.stage, "since": utc(one.since), "state": one.state} for one in standing],
            "calls": [{"type": kind, "name": name, "runs": row["runs"], "failed": row["failed"], "found_nothing": row["nothing"], "seconds": round(row["seconds"], 1)}
                      for (kind, name), row in (called or {}).items()]}
    made = utc(now or datetime.now(timezone.utc))  # the same in all four, so a reader can tell that they belong together
    contents = {"summary": summary, **{name: {"rows": found} for name, found in rows.items()}}
    return {name: {"format": FORMAT, "version": VERSION, "table": name, "made": made, **content} for name, content in contents.items()}


def save(folder, made):
    """Save every table as a JSON file of its name, an empty one too, so that none is left from an older run."""
    for name, table in made.items():
        replace(Path(folder) / f"{name}.json", table)


def replace(path, value):
    """Save a value as JSON, replacing the file in one step, so that no reader finds half of it and a stop in the
    middle loses nothing. ponytail: two runs into one folder at the same time can take each other's new file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_name(path.name + ".new")
    fresh.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    fresh.replace(path)
