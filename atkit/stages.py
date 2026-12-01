"""Is the work moving, or is it stuck? Work passes through stages on its way, such as working, review, approved and
merged, and a harness writes a `stage` event each time the work enters one. The last of them says where a task's work
stands: done when that stage is its end, moving when it got there lately, and stuck when nothing has moved it since.
Where a harness names no stage, three are worked out from the repository: not committed, committed and merged."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from atkit.kept import committed, ranged

STUCK = timedelta(days=2)  # how long work may stay in one stage before it counts as stuck


@dataclass(frozen=True)
class Progress:
    """Where one task's work stands: the stage it is in, when it got there, and whether it is moving, stuck or done."""

    task: str
    stage: str
    since: datetime
    state: str


class Stages:
    """Keeps the last stage of each task as its events go by, so a long history is never held in memory."""

    def __init__(self):
        self.last = {}

    def add(self, event):
        if event["kind"] == "stage" and (event["task"] not in self.last or event["at"] >= self.last[event["task"]]["at"]):
            self.last[event["task"]] = event

    def progress(self, now=None, after=STUCK):
        """Every task that named a stage, the one longest in its stage first. A task that names none is not here:
        where its work stands is not known."""
        now = now or datetime.now(timezone.utc)
        for event in sorted(self.last.values(), key=lambda event: (event["at"], event["task"])):
            state = "done" if event.get("done") else "stuck" if now - event["at"] > after else "moving"
            yield Progress(event["task"], event["stage"], event["at"], state)


def standing(results, now=None, after=STUCK):
    """Where the work of results stands when no harness names its stages, worked out from the repository, one Progress
    for each result: not committed, committed, or merged, which is its end. Only a result whose lines or files were
    left alone, in a repository that is known, is work on its way. One that was rewritten, reworked or reverted is not,
    and of one that names no file nothing can be said.
    ponytail: a commit is looked for in the week after a result, so work committed later reads as not committed."""
    now = now or datetime.now(timezone.utc)
    found = []
    for one in results:
        landed = one.signals.get("merged")
        if one.signals.get("again") != "left alone" or not one.repo or (one.commit and landed not in ("merged as it was", "not merged yet")):
            continue
        if not one.commit:
            stage, since = "not committed", one.at
        elif landed == "merged as it was":
            stage, since = "merged", one.at
        else:
            stage, since = "committed", committed(one.repo, one.commit) or one.at
        found.append(Progress(one.task, stage, since, "done" if stage == "merged" else "stuck" if now - since > after else "moving"))
    return sorted(found, key=lambda one: (one.since, one.task))


def stuck_share(standing):
    """The share of the work not done that is stuck, in percent, as (share, low, high). The pieces of work of one task
    share its fate, so the range is drawn by task."""
    by_task = {}
    for one in standing:
        if one.state != "done":
            pair = by_task.setdefault(one.task, [0, 0])
            pair[0] += one.state == "stuck"
            pair[1] += 1
    return ranged(list(by_task.values()))


def progress(events, now=None, after=STUCK):
    """Where the work of every task in a stream of events stands, as a list of Progress."""
    stages = Stages()
    for event in events:
        stages.add(event)
    return list(stages.progress(now, after))
