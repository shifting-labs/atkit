"""The atkit command. `atkit report FOLDER` labels every result the agent called ready and counts the labels. With no
folder it reads the agent's own session logs, so the first report needs no setup. `atkit ui` opens AtKit's page on this
machine, where a person checks those labels against their own."""

import argparse
from collections import Counter
from pathlib import Path
import sys

from atkit import claude_code, events, heldup, page, tally

LABELS = ("held up", "did not hold up", "not clear")
MOST = 12  # the programs and tools shown, the most runs first
DAYS = 14  # how far back the agent's own logs are read when no folder is named


def report(results, others=None, called=None):
    """The report as text: the counts, the held-up share with its range, one line for every result, the calls by
    program and tool, and the events of kinds AtKit does not read, as {kind: count}."""
    counts = Counter(result.label for result in results)
    lines = ["AtKit report", "", f"{'Results the agent called ready':<34}{len(results):>5}"]
    implied = sum(result.implied for result in results)
    if implied:
        lines.append(f"  {'implied, with no claim logged':<32}{implied:>5}")
    for name, count in (("commit found by its files", sum(result.found for result in results)),
                        ("rewritten later in the task", sum(result.signals["again"] == "rewritten" for result in results)),
                        ("same files changed again", sum(result.signals["again"] == "changed again" for result in results))):
        if count:
            lines.append(f"  {name:<32}{count:>5}")
    lines += [f"  {name:<32}{counts[name]:>5}" for name in LABELS]
    value, low, high = heldup.share(results)
    if value is not None:
        spread = f"({low:.0f} to {high:.0f})" if low is not None else "(too few or too alike for a range)"
        # The share counts decided results only, so it is said beside it how few of all the results those are.
        decided = counts["held up"] + counts["did not hold up"]
        lines.append(f"  {'held-up share':<32}{value:>4.0f}%  {spread}, of the {decided} decided out of {len(results)}")
    if results:
        rows = [("Task", "Label", "Check", "Tests", "Files", "Repository", "Follow-up")]
        rows += [(one.task, one.label, one.signals["check"], one.signals["tests"], one.signals["again"], one.signals["kept"], one.signals["follow_up"]) for one in results]
        widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
        lines += [""] + ["  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows]
    if called:
        rows = [("Calls", "Runs", "Failed", "Found nothing", "Seconds")]
        rows += [(f"{kind} {name}", str(row["runs"]), str(row["failed"]), str(row["nothing"]), f"{row['seconds']:.0f}") for (kind, name), row in list(called.items())[:MOST]]
        widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
        lines += [""] + ["  ".join([row[0].ljust(widths[0])] + [cell.rjust(width) for cell, width in zip(row[1:], widths[1:])]) for row in rows]
        if len(called) > MOST:
            lines.append(f"({len(called) - MOST} more programs and tools not shown)")
    if others:
        lines += ["", "Events of kinds AtKit does not read: " + ", ".join(f"{kind} {count}" for kind, count in sorted(others.items()))]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="atkit", description="A test kit for coding agents: did the work they called ready hold up?")
    commands = parser.add_subparsers(dest="command", required=True)
    shared = argparse.ArgumentParser(add_help=False)
    # ponytail: one reader so far. Pick among readers here once there is a second.
    shared.add_argument("events", type=Path, nargs="?", help="A folder of event files (default: Claude Code's own session logs)")
    shared.add_argument("--days", type=int, default=DAYS, help=f"With no folder: the sessions changed in the last so many days (default: {DAYS})")
    shared.add_argument("--repo", type=Path, help="The repository of results whose calls name no file; without one two signals are not known")
    shared.add_argument("--main", help="The branch a result has to reach (default: the repository's own default branch)")
    commands.add_parser("report", parents=[shared], help="Label every result the agent called ready, and count the labels")
    paging = commands.add_parser("ui", parents=[shared], help="Open AtKit's page on this machine, to check its labels against your own")
    paging.add_argument("--labels", type=Path, default=page.FILE, help="Where the sample and your answers are kept (default: %(default)s)")
    paging.add_argument("--port", type=int, default=0, help="The port on this machine to serve the page on (default: a free one)")
    args = parser.parse_args(argv)
    others, called = Counter(), tally.Tally()

    def counted(stream):
        """The same events, with the calls and the kinds AtKit does not read counted on the way past."""
        for event in stream:
            if event["kind"] not in events.KINDS:
                others[event["kind"]] += 1
            called.add(event)
            yield event

    try:
        # Events go by one task at a time and only the results are kept, so a long history does not fill memory.
        source = events.read(args.events) if args.events else claude_code.read(days=args.days)
        if args.command == "ui":
            print("Reading the results, which can take a few minutes on a long history.", file=sys.stderr)
        results = list(heldup.held_up(counted(source), args.repo, args.main))
        if args.command == "ui":
            # What was said around a result is in the agent's log alone; a folder of events holds none of it.
            page.serve(page.Check(results, args.labels, None if args.events else claude_code.said), args.port)
        else:
            print(report(results, others, called.table()))
    except ValueError as wrong:
        parser.error(str(wrong))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
