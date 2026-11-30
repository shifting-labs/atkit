"""An example of a host that checks AtKit's labels against a person's own.

AtKit asks no question itself. A host asks it for a sample of results, shows each one to a person without AtKit's
label, keeps the person's answers where it likes, and hands them back to learn how often the two agree. A real host
shows the results in a screen of its own. This one asks in the terminal and keeps the answers in a JSON file.

    python examples/label_by_hand.py examples/events
    python examples/label_by_hand.py --days 3        # Claude Code's own session logs
"""

import argparse
import json
from pathlib import Path

import atkit
from atkit import claude_code

ANSWERS = {"h": "held up", "n": "did not hold up", "u": "not clear"}


def shown(one, said):
    """What the person is told of a result: when it was, where, its files, and what was said around it. Nothing AtKit
    made of the result is here: not its label, its signals or its commit."""
    lines = [f"  {one.at.astimezone():%Y-%m-%d %H:%M}" + (f", in {Path(one.repo).name}" if one.repo else "")]
    if one.files:
        lines.append("  files: " + ", ".join(sorted({Path(name).name for name in one.files})))
    lines += [f"  {who}: {words}" for who, words in zip(("you asked", "the agent said", "you said next", "the task began with"), said) if words]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("events", type=Path, nargs="?", help="A folder of event files (default: Claude Code's own session logs)")
    parser.add_argument("--days", type=int, default=3, help="With no folder: the sessions changed in the last so many days")
    parser.add_argument("--answers", type=Path, default=Path("answers.json"), help="Where this host keeps the person's answers")
    args = parser.parse_args()
    results = list(atkit.held_up(atkit.read(args.events) if args.events else claude_code.read(days=args.days)))
    given = json.loads(args.answers.read_text()) if args.answers.exists() else {}
    # ponytail: the sample is drawn again on every run, and is the same one while the results are the same. A host that
    # reads a growing history keeps the keys it drew.
    todo = [one for one in atkit.sample(results) if one.key not in given]
    for number, one in enumerate(todo, 1):
        # What was said around a result is in the agent's log alone; a folder of events holds none of it.
        print(f"\nResult {number} of {len(todo)}\n" + shown(one, () if args.events else claude_code.said(one.task, one.turn)))
        try:
            answer = input("held up (h), did not hold up (n), cannot tell (u), anything else stops: ").strip().lower()[:1]
        except EOFError:
            answer = ""
        if answer not in ANSWERS:
            break
        given[one.key] = ANSWERS[answer]
        args.answers.write_text(json.dumps(given, indent=2) + "\n")  # after every answer, so a stop loses nothing
    share, low, high, pairs = atkit.agreement(results, given)
    print(f"\n{len(given)} labels given")
    if share is not None:
        print(f"agreement {share:.0f}%" + (f" ({low:.0f} to {high:.0f})" if low is not None else "") + " among the results both decided")
    for (mine, theirs), count in sorted(pairs.items()):
        print(f"  AtKit: {mine:<16} person: {theirs:<16} {count}")


if __name__ == "__main__":
    main()
