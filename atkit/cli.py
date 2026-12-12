"""The atkit command. `atkit report FOLDER` labels every result the agent called ready and counts the labels. With no
folder it reads the agent's own session logs, so the first report needs no setup. Where the events name the stages
of the work, the report also says which work is moving and which is stuck, and where they name none it works the
stages out from the repository. `--out` saves the same report as JSON files, for a host that draws its own pages. `atkit ui` opens AtKit's page on this
machine, where a person checks those labels against their own. `atkit experiment` gives agents a repository's merged pull
requests to fix again, and scores each run with the pull request's own tests."""

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import signal
import sys

from atkit import change, events, experiments, guard, judge, kept, lanes, out, page, sources, stages, tally

LABELS = ("kept", "not kept", "not clear")
MOST = 12  # the programs and tools shown, the most runs first, and the stuck work shown, the longest stuck first
DAYS = 14  # how far back the agent's own logs are read when no folder is named


def report(results, others=None, called=None, standing=(), now=None):
    """The report as text: the counts, the kept share with its range, one line for every result, the work by where it
    stands (`standing`, a list of Progress, the longest in its stage first), the calls by program and tool, and the
    events of kinds AtKit does not read, as {kind: count}."""
    counts = Counter(result.label for result in results)
    lines = ["AtKit report", "", f"{'Results the agent called ready':<34}{len(results):>5}"]
    implied = sum(result.implied for result in results)
    if implied:
        lines.append(f"  {'implied, with no claim logged':<32}{implied:>5}")
    for name, count in (("commit found by its files", sum(result.found for result in results)),
                        ("rewritten later in the task", sum(result.signals["again"] == "rewritten" for result in results)),
                        ("same files changed again", sum(result.signals["again"] == "changed again" for result in results)),
                        ("read by the judge", sum("said" in result.signals for result in results)),
                        ("not kept by your next words", sum(result.signals.get("said") in ("bug fix", "redo", "revert") for result in results)),
                        ("judged by the agent's own maker", sum(result.signals.get("judge", "").endswith("(same maker)") for result in results))):
        if count:
            lines.append(f"  {name:<32}{count:>5}")
    lines += [f"  {name:<32}{counts[name]:>5}" for name in LABELS]
    value, low, high = kept.share(results)
    if value is not None:
        spread = f"({low:.0f} to {high:.0f})" if low is not None else "(too few or too alike for a range)"
        # The share counts decided results only, so it is said beside it how few of all the results those are.
        decided = counts["kept"] + counts["not kept"]
        lines.append(f"  {'kept share':<32}{value:>4.0f}%  {spread}, of the {decided} decided out of {len(results)}")
    if results:
        rows = [("Task", "Label", "Check", "Checks run", "Tests", "Files", "Repository", "Follow-up")]
        rows += [(one.task, one.label, one.signals["check"], tried(one.trials), one.signals["tests"], one.signals["again"], one.signals["merged"], one.signals["follow_up"])
                 for one in results]
        widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
        lines += [""] + ["  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows]
    if standing:
        states = Counter(one.state for one in standing)
        lines += ["", f"{'Work by its stage':<34}{len(standing):>5}"] + [f"  {name:<32}{states[name]:>5}" for name in ("moving", "stuck", "done")]
        value, low, high = stages.stuck_share(standing)
        if value is not None:
            spread = f"({low:.0f} to {high:.0f})" if low is not None else "(too few or too alike for a range)"
            lines.append(f"  {'stuck share':<32}{value:>4.0f}%  {spread}, of the {states['moving'] + states['stuck']} not done")
        stuck = [one for one in standing if one.state == "stuck"]
        if stuck:
            now = now or datetime.now(timezone.utc)
            rows = [("Stuck work", "Stage", "Days there")] + [(one.task, one.stage, str((now - one.since).days)) for one in stuck[:MOST]]
            widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
            lines += [""] + ["  ".join([row[0].ljust(widths[0]), row[1].ljust(widths[1]), row[2].rjust(widths[2])]) for row in rows]
            if len(stuck) > MOST:
                lines.append(f"({len(stuck) - MOST} more pieces of stuck work not shown)")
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


def changed(made):
    """The change check as text: for each change, its five numbers before and since, the change with its range, and the
    verdict."""
    names = {"model": "model", "effort": "effort", "setup": "setup", "harness_version": "harness version"}
    lines, apart = ["AtKit check"], [one for one in made if not one["groups"]]
    for one in made:
        when = one["at"].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M")
        if not one["groups"] and one["field"] is not None:
            continue  # said together below
        lines += ["", f"Your change on {when} UTC" if one["field"] is None else f"{names[one['field']]} {one['value']}, first seen {when} UTC"]
        if not one["groups"]:
            lines.append(f"  not clear: no model and effort ran {change.FEWEST} tasks or more on both sides")
            continue
        lines.append(f"  compared on {one['groups']} {'group' if one['groups'] == 1 else 'groups'} of model and effort: {one['tasks']['before']} tasks before, {one['tasks']['since']} since")
        rows = [("Number", "Before", "Since", "Change", "Range", "Verdict")]
        for name, _, _, _, scale in change.NUMBERS:
            row = one["numbers"][name]
            unit = "%" if scale == 100 else ""
            def shown_(number, sign=""):
                if number is None:
                    return ""
                if scale == 100:
                    return f"{round(number):{sign},}{unit}"  # round() gives a whole number, so a tiny fall is 0 and not -0
                for least, mark, unit_size, digits in ((1e6, "M", 1e6, 1), (1e4, "k", 1e3, 0), (10, "", 1, 0), (0, "", 1, 1)):
                    if abs(number) >= least:
                        return f"{round(number / unit_size, digits) + 0.0:{sign},.{digits}f}{mark}"
            spread = "" if row["low"] is None else f"{shown_(row['low'], '+')} to {shown_(row['high'], '+')}"
            rows.append((name, shown_(row["before"]), shown_(row["since"]), shown_(row["change"], "+"), spread, row["verdict"]))
        widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
        lines += ["  " + "  ".join([row[0].ljust(widths[0]), *(cell.rjust(width) for cell, width in zip(row[1:5], widths[1:5])), row[5]]) for row in rows]
    if [one for one in apart if one["field"] is not None]:
        count = len([one for one in apart if one["field"] is not None])
        lines += ["", f"{count} more {'change' if count == 1 else 'changes'} not compared: no model and effort ran {change.FEWEST} tasks or more on both sides of "
                      f"{'it' if count == 1 else 'them'}"]
    worse = [(one, name) for one in made for name, row in one["numbers"].items() if row["verdict"] == "worse"]
    if worse:
        lines += ["", f"{len(worse)} {'number is' if len(worse) == 1 else 'numbers are'} clearly worse. Chance alone flags one in forty numbers as worse, so take a "
                      "single flag as a lead, and the same flag in the next check as a finding."]
    return "\n".join(lines)


def day(text):
    """A day as a person writes it, as the moment it starts in UTC."""
    found = datetime.fromisoformat(text)
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


def tried(ledger):
    """A result's trial ledger in a few words: the builds and tests that ran behind it, and how many failed before the
    last pass."""
    runs, failed = sum(one["runs"] for one in ledger.values()), sum(one["failed"] for one in ledger.values())
    return "" if not runs else f"{runs}, {failed} failed" if failed else str(runs)


def shown(folder):
    """A folder as a person reads it, with their home folder as ~."""
    return str(folder).replace(str(Path.home()), "~", 1)


def listed(rows, days, gone=()):
    """The sources found, as text: each with how it was found, its sessions, those AtKit cannot read, and its folder;
    then the folders added that are gone."""
    missing = [f"Added, and no longer there or holding nothing AtKit reads: {shown(folder)}" for folder in gone]
    if not rows:
        return "\n".join([f"AtKit found no agent logs: no Claude Code or Codex sessions, and no events in {shown(sources.inbox())}.", *missing])
    table = [("Source", "How", "Sessions", "Cannot read", "Folder")]
    table += [(name, how, str(count), str(unread), shown(folder)) for name, folder, count, unread, how in rows]
    widths = [max(len(row[column]) for row in table) for column in range(5)]
    lines = [f"Logs AtKit finds by itself, sessions changed in the last {'day' if days == 1 else f'{days} days'}", ""]
    lines += ["  ".join([row[0].ljust(widths[0]), row[1].ljust(widths[1]), row[2].rjust(widths[2]), row[3].rjust(widths[3]), row[4]]) for row in table]
    if any(unread for _, _, _, unread, _ in rows):
        lines += ["", "Sessions AtKit cannot read are in a version it does not know yet: a newer AtKit may read them."]
    lines += missing
    return "\n".join(lines)


def guarded(replay, paths):
    """What a policy would let through, as text: the command lines it covers and the risks among those, the asks to the
    person it would answer, and the lines by program."""
    table, unread, rules = replay.table(), replay.unread, replay.rules
    lines_all, covered = sum(row["lines"] for row in table.values()), sum(row["covered"] for row in table.values())
    lines = ["AtKit guard", "", f"Policy: {len(rules['allow'])} allow and {len(rules['deny'])} deny rules about commands, from {', '.join(shown(path) for path in paths) or 'no file'}",
             *([] if rules["allow"] else ["It allows no command, so it covers no line. Name another policy with --policy FILE."]), "",
             f"{'Command lines':<34}{lines_all:>5}", f"  {'covered by the policy':<32}{covered:>5}" + (f"  {100 * covered / lines_all:.0f}%" if lines_all else "")]
    if unread:
        lines.append(f"  {'calls whose line was not logged':<32}{unread:>5}")
    risky = [(label, sum(row[label] for row in table.values())) for label in guard.RISKS]
    if any(count for _, count in risky):
        lines += ["", "Risks among the covered lines, for a closer look"] + [f"  {label:<32}{count:>5}" for label, count in risky if count]
    asked, answered = sum(replay.asks.values()), replay.answered
    if not replay.known:
        lines += ["", "Asks to you: not known, since the logs do not say which calls asked you"]
    else:
        lines += ["", f"{'Asks to you':<34}{asked:>5}  of {replay.known} calls whose logs say"]
        lines += [f"  {what} {outcome}".ljust(34) + f"{count:>5}" for (what, outcome), count in sorted(replay.asks.items())]
        lines.append(f"  {'the policy answers by itself':<32}{answered['asks']:>5}")
        if answered["asks"]:
            lines += [f"    {'minutes until each call ended':<30}{answered['seconds'] / 60:>5.0f}  (the waiting saved is at most this)",
                      f"    {'that you denied':<30}{answered['denied']:>5}"]
            lines += [f"    {label:<30}{answered[label]:>5}" for label in guard.RISKS if answered[label]]
    if table:
        rows = [("Program", "Lines", "Covered", *(label.split()[0].capitalize() for label in guard.RISKS))]
        rows += [(name, str(row["lines"]), str(row["covered"]), *(str(row[label] or "") for label in guard.RISKS)) for name, row in list(table.items())[:MOST]]
        widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
        lines += [""] + ["  ".join([row[0].ljust(widths[0])] + [cell.rjust(width) for cell, width in zip(row[1:], widths[1:])]).rstrip() for row in rows]
        if len(table) > MOST:
            lines.append(f"({len(table) - MOST} more programs not shown)")
    return "\n".join(lines)


def compared(made):
    """An experiment's results as text: for each setup, the share of runs that solved their task with its range, and
    what else the runs did."""
    if made.get("kind") == "review":
        return reviewed(made)
    lines = [f"AtKit experiment {made['experiment']}, on {made['github']}: {made['tasks']} tasks pass the check, of {made['checked']} checked", ""]
    if len(made["scored_by"]) > 1 or "unknown" in made["scored_by"]:
        lines += [f"Its runs were not all scored by one known version of AtKit ({', '.join(made['scored_by'])}), and their rules may differ: "
                  f"atkit experiment rescore {made['experiment']} scores them all again under this one.", ""]
    rows = [("Setup", "Runs", "Solved", "Range", "Same result", "Not built", "Regressed", "Removed tests", "Stopped", "Own tests", "Catch the bug", "Accept the fix",
             "Minutes", "Tokens in", "Tokens out", "Turns", "Calls")]
    for one in made["agents"]:
        share = one["solved"]
        rows.append((one["setup"], str(one["runs"]), "" if share["value"] is None else f"{share['value']:.0f}%",
                     "" if share["low"] is None else f"{share['low']:.0f} to {share['high']:.0f}", "" if one["same"] is None else f"{one['same']['tasks']} of {one['same']['of']}",
                     *(str(one[key]) for key in (
                         "not_built", "regressed", "removed_tests", "stopped", "own_tests", "own_catch", "own_accept")),
                     *("" if one[key] is None else f"{one[key]:g}" if key == "minutes" else str(round(one[key])) for key in ("minutes", "input", "output", "turns", "calls"))))
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    lines += ["  ".join([row[0].ljust(widths[0])] + [cell.rjust(width) for cell, width in zip(row[1:], widths[1:])]) for row in rows]
    lines += ["", "Minutes, tokens, turns and calls are the middle run's. Own tests are the runs that added tests; of those, the runs whose new tests "
              "fail before the fix, and whose new tests all pass with the real fix. Same result counts the tasks run more than once where every run "
              "ended alike."]
    lines += [""] if any(one["value"] is not None for one in made["gaps"]) else []
    for one in made["gaps"]:
        if one["value"] is not None:
            spread = f" ({one['low']:+.0f} to {one['high']:+.0f})" if one["low"] is not None else " (too few tasks for a range)"
            lines.append(f"{one['first']} against {one['second']}: {one['value']:+.0f} points{spread} on the {one['out_of']} tasks both ran, "
                         + (f"so {one['more']} solved more." if one["more"] else "so it is not clear which solved more."))
    return "\n".join(lines)


def reviewed(made):
    """A review experiment's results as text: for each reviewer, the share of the points people typed that its comments
    raised and, apart, of the points posted in one go, each with its range; the comments backed, and what else its runs
    did; then the gaps, and whether the judge is checked."""
    lines = [f"AtKit review experiment {made['experiment']}, on {made['github']}: {made['tasks']} tasks, with {made['points']} points people made, "
             f"{made['batched']} of them posted in one go", ""]
    if len(made["scored_by"]) > 1 or "unknown" in made["scored_by"]:
        lines += [f"Its reviews were not all marked by one known version of AtKit ({', '.join(made['scored_by'])}), and their rules may differ: "
                  f"atkit experiment rescore {made['experiment']} marks them all again under this one.", ""]

    def share(counted):
        return ("" if counted["value"] is None else f"{counted['value']:.0f}%", "" if counted["low"] is None else f"{counted['low']:.0f} to {counted['high']:.0f}")
    rows = [("Reviewer", "Runs", "Typed raised", "Range", "Batched raised", "Range", "Comments backed", "Same points", "Unread", "Stopped", "No answer",
             "Comments", "Minutes", "Tokens in", "Tokens out")]
    for one in made["agents"]:
        backed = one["backed"]
        rows.append((one["setup"] + (" (command)" if one["command"] else ""), str(one["runs"]), *share(one["typed"]), *share(one["batched"]),
                     f"{backed['comments']} of {backed['of']}", "" if one["same"] is None else f"{one['same']['points']} of {one['same']['of']}", str(one["unread"]),
                     str(one["stopped"]), str(one["not_known"]),
                     *("" if one[key] is None else f"{one[key]:g}" if key in ("comments", "minutes") else str(round(one[key])) for key in ("comments", "minutes", "input", "output"))))
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    lines += ["  ".join([row[0].ljust(widths[0])] + [cell.rjust(width) for cell, width in zip(row[1:], widths[1:])]) for row in rows]
    lines += ["", "Typed raised is the share of the points people typed one by one that a reviewer's comments raise. Batched raised is the same for "
              "the points posted in one go, in the same second as another, as a review tool posts a review's comments. Comments backed are its "
              "comments that raise a point or that the author's later changes back; the rest are not called wrong, since people miss things. Same "
              "points counts, of the tasks reviewed more than once, the points every run raised or none did. No answer counts the judge's questions "
              "it did not answer. Comments, minutes and tokens are the middle run's."]
    if any(one["command"] for one in made["agents"]):
        lines.append("A command reviewer is trusted: AtKit cannot keep it off GitHub, and its tokens are what it says.")
    judged = made["judge"]
    lines += ["", f"The judge is checked: a person agrees with it on {judged['share']:g}% of the {judged['decided']} answers both decide." if judged["checked"] else
              f"The judge is not checked yet: {judged['labelled']} of the {judged['of'] or experiments.LABELS} answers drawn for a person are labelled"
              + (f", and they agree on {judged['share']:g}%" if judged["share"] is not None else "") + ". Every count above rests on it."]
    for one in made["gaps"]:
        if one["value"] is not None:
            spread = f" ({one['low']:+.0f} to {one['high']:+.0f})" if one["low"] is not None else " (too few tasks for a range)"
            lines.append(f"{one['first']} against {one['second']}, on the points {'typed' if one['points'] == 'typed' else 'posted in one go'}: "
                         f"{one['value']:+.0f} points{spread} on the {one['out_of']} tasks both reviewed, "
                         + (f"so {one['more']} raised more." if one["more"] else "so it is not clear which raised more."))
    return "\n".join(lines)


def judged(results, makers):
    """The results with the judge's answers, through the lanes on this machine. It says first how many it will ask about,
    and where the words go."""
    found = lanes.available()
    if not found:
        raise ValueError("the judge needs Claude Code or Codex on this machine, to ask through")
    asked = sum(result.label != "not kept" for result in results)
    print(f"The judge reads your next words after up to {asked} results, through {' and '.join(lane.name for lane in found)}. "
          f"Those words go to {' and '.join(lane.maker for lane in found)}.", file=sys.stderr, flush=True)
    return judge.judge(results, sources.later, found, makers)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="atkit", description="An agent test kit: test coding agents on the work they really did.")
    commands = parser.add_subparsers(dest="command", required=True)
    shared = argparse.ArgumentParser(add_help=False)
    # ponytail: one reader so far. Pick among readers here once there is a second.
    shared.add_argument("events", type=Path, nargs="?", help="A folder of event files (default: Claude Code's own session logs)")
    shared.add_argument("--days", type=int, default=DAYS, help=f"With no folder: the sessions changed in the last so many days (default: {DAYS})")
    shared.add_argument("--repo", type=Path, help="The repository of results whose calls name no file; without one two signals are not known")
    shared.add_argument("--main", help="The branch a result has to reach (default: the repository's own default branch)")
    shared.add_argument("--judge", action="store_true", help="Also let a model read your next words after each result the lines leave open. "
                        "Those words go to the maker of the lane that reads them")
    checking = commands.add_parser("check", parents=[shared], help="Say whether a change helped: a new model, effort, setup or harness version, "
                                   "or a day you name. Ends with exit code 1 when a number is clearly worse")
    checking.add_argument("--since", type=day, help="The day of a change of your own, such as 2026-11-01 (default: each change the events show)")
    reporting = commands.add_parser("report", parents=[shared], help="Label every result the agent called ready, and count the labels")
    reporting.add_argument("--stuck", type=float, default=stages.STUCK.days, help="The days in one stage after which work counts as stuck (default: %(default)s)")
    reporting.add_argument("--out", type=Path, nargs="?", const=False,
                           help="Save the report too, as JSON files for another program to read: in this folder, or with no folder named in reports in AtKit's folder")
    paging = commands.add_parser("ui", parents=[shared], help="Open AtKit's page on this machine: its experiments, and the check of its labels against your own")
    paging.add_argument("--labels", type=Path, help="Where the sample and your answers are kept (default: labels.json in AtKit's folder, ~/.atkit or ATKIT_HOME)")
    paging.add_argument("--port", type=int, default=0, help="The port on this machine to serve the page on (default: a free one)")
    listing = commands.add_parser("sources", help="List the logs AtKit finds by itself, or add a folder, or switch one off or on")
    listing.add_argument("change", nargs="?", choices=("add", "off", "on"), help="Add a folder for AtKit to read, or switch a source off or back on")
    listing.add_argument("folder", nargs="?", type=Path, help="The folder to add, or to switch off or on: off, a folder switches off every source in it")
    listing.add_argument("--days", type=int, default=DAYS, help=f"Count the sessions changed in the last so many days (default: {DAYS})")
    guarding = commands.add_parser("guard", help="Replay a permission policy on the commands in the agents' logs: what it would let through, and the risks among them")
    guarding.add_argument("events", type=Path, nargs="?", help="A folder of event files (default: the agents' own logs)")
    guarding.add_argument("--days", type=int, default=DAYS, help=f"With no folder: the sessions changed in the last so many days (default: {DAYS})")
    guarding.add_argument("--policy", type=Path, action="append", help="A policy: Claude Code's settings, whose Bash rules are read, or a file with one allow rule "
                          "per line, such as git status; once for each file (default: Claude Code's own settings)")
    trying = commands.add_parser("experiment", help="Compare agents on a repository's real merged pull requests")
    trying.add_argument("action", choices=("new", "check", "run", "rescore", "results", "label"), help="new: make it and its tasks; check: keep the tasks whose tests "
                        "prove their fix; run: run every setup on each task and score it; rescore: score the saved runs again under this AtKit, with no agent; "
                        "results: what each setup solved; label: check a review experiment's judge by hand, on a page")
    trying.add_argument("name", help="The experiment's name, a folder in AtKit's own")
    trying.add_argument("--repo", type=Path, help="new: the repository's clone on this machine")
    trying.add_argument("--github", help="new: the GitHub repository it came from, owner/name (default: from its upstream or origin remote)")
    trying.add_argument("--since", default=experiments.SINCE, help="new: the pull requests merged on this day or after it (default: %(default)s)")
    trying.add_argument("--limit", type=int, default=experiments.LIMIT, help="new: the minutes each run has (default: %(default)s)")
    trying.add_argument("--runs", type=int, default=experiments.RUNS, help="new: the runs of each agent on each task (default: %(default)s)")
    trying.add_argument("--tasks", type=int, default=experiments.TASKS, help="new: the tasks to run, the newest that pass the check (default: %(default)s)")
    trying.add_argument("--agent", action="append", metavar="AGENT[=MODEL][@EFFORT]", help=f"new: a setup to run, {' or '.join(experiments.AGENTS)} with a model "
                        "and an effort, such as claude-code@high; once for each setup (default: each agent on this machine, with its own default model and effort)")
    trying.add_argument("--kind", choices=("coding", "review"), default="coding", help="new: coding, agents fix the issues merged pull requests fixed; review, "
                        "reviewers comment on pull requests people commented on, on their lines (default: %(default)s)")
    trying.add_argument("--recipe", type=json.loads, help="new: the recipe, as JSON with the fields of the one in experiment.json (default: the one AtKit "
                        "proposes for the repository)")
    args = parser.parse_args(argv)
    if args.command == "experiment":
        try:
            if args.action == "new":
                if not args.repo:
                    parser.error("name the repository's clone: atkit experiment new NAME --repo FOLDER")
                if min(args.limit, args.runs, args.tasks) < 1:
                    parser.error("the limit, the runs and the tasks are each one or more")
                experiments.new(args.name, args.repo, args.github, args.since, args.limit, args.runs, args.tasks, [experiments.setup(one) for one in args.agent or ()],
                                review=args.kind == "review", recipe=args.recipe)
            elif args.action == "results":
                print(compared(experiments.results(args.name)))
            elif args.action == "label":
                app = page.App()
                app.judge(args.name)  # an experiment with no judge to check is said here, before the page opens
                page.serve(app, at=f"judge/{args.name}/")
            else:
                # A stopped experiment stops what it started too: its builds and agents end with it.
                signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
                if args.action == "rescore":
                    experiments.rescore(args.name)
                else:
                    experiments.go(args.name, args.action == "run")
        except (ValueError, OSError) as wrong:
            parser.error(str(wrong))
        return 0
    if args.command == "report" and args.out is False:
        args.out = sources.home() / "reports"
    if args.command == "sources":
        if bool(args.change) != bool(args.folder):
            parser.error("name a change and a folder: atkit sources add|off|on FOLDER")
        try:
            if args.change == "add":
                sources.add(args.folder)
            elif args.change:
                sources.switch(args.folder, args.change == "on")
            print(listed(sources.found(args.days), args.days, sources.gone()))
        except (ValueError, OSError) as wrong:
            parser.error(str(wrong))
        return 0
    if args.command == "ui":
        def labelled():
            """AtKit's labels on the results read now, for a person to check: read once the labelling screen is opened,
            since that can take minutes."""
            if not (args.events or sources.found(args.days)):
                raise ValueError(f"found no agent logs: no Claude Code or Codex sessions, and no events in {shown(sources.inbox())}. "
                                 "Name a folder of events: atkit ui FOLDER")
            makers = {}

            def noted(stream):
                """The same events, with the maker of each task's agent noted on the way past."""
                for event in stream:
                    if event["kind"] == "turn_start" and event.get("provider"):
                        makers.setdefault(event["task"], event["provider"])
                    yield event
            results = list(kept.results(noted(events.read(args.events) if args.events else sources.read(args.days)), args.repo, args.main))
            # What was said around a result, and the text of what it wrote, are in the agent's log alone: a folder of events holds neither.
            return page.Check(judged(results, makers) if args.judge else results, args.labels or sources.home() / "labels.json",
                              None if args.events else sources.said,
                              wrote=None if args.events else sources.wrote)
        page.serve(page.App(labelled), args.port)
        return 0
    try:
        anything = args.events or sources.found(args.days)
    except (ValueError, OSError) as wrong:
        parser.error(str(wrong))
    if not anything:
        parser.error(f"found no agent logs: no Claude Code or Codex sessions, and no events in {shown(sources.inbox())}. Name a folder of events: atkit {args.command} FOLDER")
    if args.command == "check":
        try:
            turns, makers = change.Turns(), {}

            def noted(stream):
                """The same events, with each turn and the maker of each task's agent noted on the way past."""
                for event in stream:
                    turns.add(event)
                    if event["kind"] == "turn_start" and event.get("provider"):
                        makers.setdefault(event["task"], event["provider"])
                    yield event
            results = list(kept.results(noted(events.read(args.events) if args.events else sources.read(args.days)), args.repo, args.main))
            made = change.check(turns.turns(), judged(results, makers) if args.judge else results, args.since)
            print(changed(made) if made else "AtKit check\n\nNo change in the events: name the day of one with --since.")
        except (ValueError, OSError) as wrong:
            parser.error(str(wrong))
        return 1 if any(row["verdict"] == "worse" for one in made for row in one["numbers"].values()) else 0
    if args.command == "guard":
        try:
            paths = args.policy or [path for path in [guard.claude_settings()] if path.is_file()]
            replay, records = guard.Replay(guard.policy(*paths)), guard.Records()
            for event in events.read(args.events) if args.events else sources.read(args.days):
                replay.add(event)
                records.add(event)
            kept_at = sources.home() / "records.jsonl"
            added = guard.keep(records.made, kept_at)
            print(guarded(replay, paths))
            print(f"\nChange record: {len(records.made)} results, {added} not recorded before, kept in {shown(kept_at)}")
        except (ValueError, OSError) as wrong:
            parser.error(str(wrong))
        return 0
    others, called, moving, makers = Counter(), tally.Tally(), stages.Stages(), {}

    def counted(stream):
        """The same events, with the calls and the kinds AtKit does not read counted on the way past."""
        for event in stream:
            if event["kind"] not in events.KINDS:
                others[event["kind"]] += 1
            called.add(event)
            moving.add(event)
            if event["kind"] == "turn_start" and event.get("provider"):
                makers.setdefault(event["task"], event["provider"])
            yield event

    try:
        if args.command == "report" and args.out:
            args.out.mkdir(parents=True, exist_ok=True)  # a folder that cannot be made is said before the long reading
        # Events go by one task at a time and only the results are kept, so a long history does not fill memory.
        source = events.read(args.events) if args.events else sources.read(args.days)
        if not args.events:
            print(f"Reading the last {'day' if args.days == 1 else f'{args.days} days'} of the agents' own logs. This can take several minutes, and a smaller --days takes less.",
                  file=sys.stderr, flush=True)
        results = list(kept.results(counted(source), args.repo, args.main))
        if args.judge:
            results = judged(results, makers)
        # A task whose harness names its stages is one piece of work. For any other, each result is one, and its
        # stage is worked out from the repository.
        after, now = timedelta(days=args.stuck), datetime.now(timezone.utc)  # one moment for the text and the files
        unnamed = [one for one in results if one.task not in moving.last]
        standing = sorted([*moving.progress(now, after), *stages.standing(unnamed, now, after)], key=lambda one: (one.since, one.task))
        if args.out:
            out.save(args.out, out.tables(results, standing, called.table(), others, now))
        # A task's name can hold what the terminal cannot show, and that must not stop the report.
        encoding = sys.stdout.encoding or "utf-8"
        print(report(results, others, called.table(), standing, now).encode(encoding, "replace").decode(encoding))
    except (ValueError, OSError) as wrong:
        parser.error(str(wrong))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
