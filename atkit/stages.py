"""Is the work moving, or is it stuck? Work passes through stages on its way, such as working, review, approved and
merged, and a harness writes a `stage` event each time the work enters one. The last of them says where a task's work
stands: done when that stage is its end, moving when it got there lately, and stuck when nothing has moved it since."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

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


def progress(events, now=None, after=STUCK):
    """Where the work of every task in a stream of events stands, as a list of Progress."""
    stages = Stages()
    for event in events:
        stages.add(event)
    return list(stages.progress(now, after))
