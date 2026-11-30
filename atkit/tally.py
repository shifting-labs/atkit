"""What the calls did: for each program and each tool, its runs, how many failed, and their seconds."""

from collections import defaultdict

# With exit code 1 these found nothing. That is an answer and not a failure, so it is counted on its own.
SEARCHES = frozenset({"rg", "grep", "ag", "ack"})


class Tally:
    """Counts calls as their events go by, so a long history is never held in memory."""

    def __init__(self):
        self.rows = defaultdict(lambda: {"runs": 0, "failed": 0, "nothing": 0, "seconds": 0.0})
        self.open, self.task = {}, None

    def add(self, event):
        if event["task"] != self.task:
            self.open, self.task = {}, event["task"]  # a call that never ended goes with its task
        if event["kind"] == "call_start":
            self.open[event["id"]] = event
        elif event["kind"] == "call_end" and event["id"] in self.open:
            start = self.open.pop(event["id"])
            row = self.rows[(str(start.get("type") or "call"), str(start.get("name") or "unnamed"))]
            nothing = start.get("name") in SEARCHES and event.get("exit") == 1
            row["runs"] += 1
            row["nothing"] += nothing
            row["failed"] += bool(event.get("failed")) and not nothing
            row["seconds"] += (event["at"] - start["at"]).total_seconds()

    def table(self):
        """{(type, name): {"runs", "failed", "nothing", "seconds"}}, the most runs first."""
        return dict(sorted(self.rows.items(), key=lambda item: (-item[1]["runs"], item[0])))


def calls(events):
    """The table of every program and tool in a stream of events. The events of a task must come together."""
    tally = Tally()
    for event in events:
        tally.add(event)
    return tally.table()
