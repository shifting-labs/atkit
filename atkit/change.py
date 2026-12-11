"""The change check: did a change help? A change is a new model, a new effort, a new setup name or a new version of the
harness, found in the events where its value is first seen, or a day the person names. For each change the work
before it is compared with the work since, on five numbers: the kept share, the turns completed, the messages a task
needed, the calls that failed and the tokens for each kept result.

Like with like: the tasks before and after a change are different tasks, often run with different models. Each side is
therefore built from the groups that appear on both, each model and effort with three tasks or more on each side,
weighted by its turns. The range of the difference draws each group's tasks again with replacement. A change helped
or made a number worse when the whole range lies on one side of zero; otherwise it is not clear."""

from collections import Counter, defaultdict
import random

from atkit import kept

FIELDS = ("model", "effort", "setup", "harness_version")
FEWEST = 3  # the tasks a group needs on each side of a change to be compared
# Each number as its name, the sums it divides, whether higher is better, and the scale it is shown in.
NUMBERS = (("kept share", "kept", "decided", True, 100), ("turns completed", "completed", "ended", True, 100),
           ("messages per task", "messages", "tasks", False, 1), ("calls that failed", "failed", "calls", False, 100),
           ("tokens per kept result", "tokens", "kept", False, 1))


def real(model):
    """Whether a name is a model's: a log may name a message no model wrote with a mark such as <synthetic>."""
    return isinstance(model, str) and bool(model) and not model.startswith("<")


class Turns:
    """Each turn in a stream of events, as they go by, kept as names and counts only: its task, when it started, what
    ran it, and what happened in it."""

    def __init__(self):
        self.rows = {}

    def add(self, event):
        key = (event["task"], event["turn"])
        if event["kind"] == "turn_start":
            self.rows[key] = {"task": event["task"], "at": event["at"], "models": Counter(), "tokens": 0, "messages": 0, "calls": 0, "failed": 0, "ended": 0,
                              "completed": 0, "provider": event.get("provider"), **{field: event.get(field) for field in FIELDS}}
            if real(event.get("model")):
                self.rows[key]["models"][event["model"]] += 1
            return
        row = self.rows.get(key)
        if row is None:
            return  # a turn whose start is not in the events
        if event["kind"] == "usage":
            if real(event.get("model")):
                row["models"][event["model"]] += 1
            row["effort"] = event.get("effort") or row["effort"]
            row["tokens"] += sum(event.get(name) or 0 for name in ("input", "output"))  # as experiments count them: cached input is far larger and cheap
        elif event["kind"] == "message" and event.get("mode") == "start":
            row["messages"] += 1
        elif event["kind"] == "call_end":
            row["calls"] += 1
            row["failed"] += bool(event.get("failed"))
        elif event["kind"] == "turn_end":
            row["ended"] += 1
            row["completed"] += event.get("outcome") == "completed"

    def turns(self):
        """The turns, each with its model: the one that answered it most."""
        return [{**row, "model": row["models"].most_common(1)[0][0] if row["models"] else None} for row in self.rows.values()]


def changes(turns):
    """The changes in the events: each value of a field first seen after the first turn, as (field, value, when, maker),
    the earliest first. The maker is that of the agent whose turn showed it first. A value seen from the start is no
    change."""
    if not turns:
        return []
    first, start = {}, min(row["at"] for row in turns)
    for row in turns:
        for field in FIELDS:
            if row[field] is not None and (row[field] not in first.get(field, {}) or row["at"] < first[field][row[field]][0]):
                first.setdefault(field, {})[row[field]] = (row["at"], row["provider"])
    return sorted(((field, value, at, maker) for field, seen in first.items() for value, (at, maker) in seen.items() if at > start), key=lambda one: one[2])


def sides(turns, results, when, apart, maker=None):
    """The tasks on each side of a moment, as {group: [sums of one task]} for "before" and "since". A task's turns and
    results fall on the side of their own time, so a task that spans the change counts on both. A task's group is the
    maker, the model and the effort that ran most of its turns on that side, less `apart` where the model or the effort
    is what changed: grouped by it, no group could be on both sides. The maker keeps one agent's change from being
    read in another agent's work, and with `maker` named only that maker's tasks are compared."""
    turns = [row for row in turns if maker is None or row["provider"] == maker]
    mine = {row["task"] for row in turns}
    found = {"before": defaultdict(lambda: Counter()), "since": defaultdict(lambda: Counter())}
    groups = {"before": defaultdict(Counter), "since": defaultdict(Counter)}
    for row in turns:
        side = "since" if row["at"] >= when else "before"
        sums = found[side][row["task"]]
        for name in ("tokens", "messages", "calls", "failed", "ended", "completed"):
            sums[name] += row[name]
        sums["turns"] += 1
        sums["tasks"] = 1
        groups[side][row["task"]][tuple(row[field] for field in ("provider", "model", "effort") if field != apart)] += 1
    for one in results:
        if one.task not in mine:
            continue
        side = "since" if one.at >= when else "before"
        sums = found[side][one.task]
        sums["kept"] += one.label == "kept"
        sums["decided"] += one.label != "not clear"
        sums["tasks"] = 1
    return {side: _grouped(found[side], groups[side]) for side in found}


def _grouped(tasks, groups):
    by = defaultdict(list)
    for task, sums in tasks.items():
        by[groups[task].most_common(1)[0][0] if groups[task] else ()].append(sums)
    return by


def value(by, shared, weights, top, bottom):
    """A number over the shared groups, each group's own share weighted by its turns. None where no group has anything
    to divide by."""
    parts = [(weights[group], sum(one[top] for one in by[group]) / sum(one[bottom] for one in by[group])) for group in shared
             if sum(one[bottom] for one in by[group])]
    total = sum(weight for weight, _ in parts)
    return sum(weight * share for weight, share in parts) / total if total else None


def compare(before, since):
    """Each number on both sides, with the difference, its range and the verdict, as {name: {...}}, over the groups
    with FEWEST tasks or more on each side."""
    shared = sorted(group for group in before if len(before[group]) >= FEWEST and len(since.get(group, ())) >= FEWEST)
    weights = {group: sum(one["turns"] for one in before[group]) + sum(one["turns"] for one in since[group]) for group in shared}
    rng, found = random.Random(kept.SEED), {}
    draws = [({group: rng.choices(before[group], k=len(before[group])) for group in shared},
              {group: rng.choices(since[group], k=len(since[group])) for group in shared}) for _ in range(kept.DRAWS if shared else 0)]
    for name, top, bottom, higher, scale in NUMBERS:
        was, now = value(before, shared, weights, top, bottom), value(since, shared, weights, top, bottom)
        if was is None or now is None:
            found[name] = {"before": was and was * scale, "since": now and now * scale, "change": None, "low": None, "high": None, "verdict": "not clear"}
            continue
        diffs = sorted(d for first, second in draws if (d := _difference(first, second, shared, weights, top, bottom)) is not None)
        low, high = (diffs[int(0.025 * len(diffs))] * scale, diffs[int(0.975 * len(diffs)) - 1] * scale) if len(diffs) > 1 else (None, None)
        better = low is not None and (low > 0 if higher else high < 0)
        worse = low is not None and (high < 0 if higher else low > 0)
        found[name] = {"before": was * scale, "since": now * scale, "change": (now - was) * scale, "low": low, "high": high,
                       "verdict": "helped" if better else "worse" if worse else "not clear"}
    return {"groups": len(shared), "tasks": {"before": sum(len(before[group]) for group in shared), "since": sum(len(since[group]) for group in shared)}, "numbers": found}


def _difference(before, since, shared, weights, top, bottom):
    was, now = value(before, shared, weights, top, bottom), value(since, shared, weights, top, bottom)
    return None if was is None or now is None else now - was


def check(turns, results, when=None):
    """Every change found in the turns, or the one at `when`, each as {"field", "value", "at", **compare(...)}, the
    earliest first. `turns` are those Turns gives, and `results` the labelled results of the same events."""
    checked = []
    for field, named, at, maker in [(None, None, when, None)] if when else changes(turns):
        both = sides(turns, results, at, field, maker)
        checked.append({"field": field, "value": named, "at": at, **compare(both["before"], both["since"])})
    return checked
