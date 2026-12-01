# AtKit

AtKit is an agent test kit. A coding agent ends a task by calling its work ready. AtKit checks that claim against
what happened next, and labels each result **kept**, **not kept** or **not clear**. Kept means the work stayed as
the agent left it. Not kept means it had to be fixed, redone or thrown away.

It reads four signals, from the agent's events and the repository's history. No model is called, and nothing leaves
the machine.

| Signal | Asks |
| --- | --- |
| Checked at the end | Did a build or a test pass after the last call that could write? |
| Tests not weakened | Did the change remove or skip a test, or remove more assertions than it added in a test file? |
| Left alone | Were the lines the result wrote left alone for the rest of the task? Where calls name only their files: did a later call write one of them? Where they name neither: did the person send another message? |
| Merged as it was | Did the commit reach the main branch as it was, or was it reworked or reverted? |

A result is not kept when its commit was reverted, when it was reworked or rewritten, or when its last check
failed. It is reworked when a third or more of the lines it wrote are gone from its commit or from the main branch,
and rewritten when a third or more of them are removed later in the same task, before its commit. It is kept when
all four signals are good.

Only what happened before the work was accepted counts against it. Work is accepted when it is committed, and then
when it reaches the main branch. A change made after that is new work: the lines are followed up to the work's
commit, and the main branch is read as it stood when the work arrived there, not as it stands now. Every other result is not clear. Each signal is printed beside the label, because a signal is a sign for a
person to read and not proof.

An agent also writes notes and scratch files that lie in no repository, or in a folder their repository ignores.
Those are not the work. Where a result's repository is known, writing such a file does not count as the last write
before a check, and its lines are not followed. A result that is only implied, by files having changed, is none when
those files were notes alone.

One session can work in several repositories, so a result's repository is the one its files lie in: the one that
holds most of the lines it wrote. A second checkout kept in a folder the first one ignores is a repository of its
own. The folder the work was asked in, or `--repo`, stands where no call names a file.

## Moving or stuck

Kept or not kept is asked of work that is finished. A second question is asked of work on its way: is it moving, or
is it stuck?

Work passes through stages, such as working, review, approved and merged. A harness writes a `stage` event each
time the work enters one:

```json
{"kind": "stage", "task": "t1", "turn": 3, "at": "2026-11-29T10:05:00Z", "stage": "review"}
{"kind": "stage", "task": "t1", "turn": 5, "at": "2026-11-30T09:00:00Z", "stage": "merged", "done": true}
```

AtKit reads the last of them for each task. The work is **done** when that event says the stage is its end,
**moving** when it got to its stage in the last two days, and **stuck** when nothing has moved it since. The report
counts the three, gives the stuck share of the work that is not done, and lists the stuck work with its stage and
its days there. `--stuck` sets the days. A stage's name is the harness's own.

```python
import atkit

for one in atkit.progress(atkit.read("examples/events")):
    print(one.task, one.stage, one.state)
```

An agent's own logs name no stage. For those, AtKit works three stages out from the repository, one for each
result: **not committed**, **committed**, and **merged**, which is the end. Work with no commit is timed from the
result, and committed work from its commit. Only a result whose lines were left alone is counted: one that was
rewritten, reworked or reverted is no longer on its way, and of one that names no file nothing can be said.
`atkit.standing(results)` gives the same list from Python.

## Try it

AtKit needs Python 3.10 or newer, and Git. Its tests have run on macOS with Python 3.12 to 3.15. They have not run on
Python 3.10 or 3.11, on Linux or on Windows.

```sh
pip install agent-test-kit
atkit report --days 2
```

The package is `agent-test-kit` and its command is `atkit`. The package named `atkit` on PyPI is another project, so
do not install that one.

This first report reads Claude Code's own logs and needs no setup, as the section on an agent's own logs says.
For another agent, name the folder of its events. The examples are in the source and not in the package, so run these
from a copy of the source:

```sh
pip install -e .
atkit report examples/events
atkit report examples/events --repo /path/to/repository
```

Without `--repo` the two signals that read the repository are not known, so no result can be called kept.
A result has to reach the repository's own default branch, the remote's when there is one; `--main` names another.

The report also lists every program and tool with its runs, its failures and its seconds. A search that found
nothing is counted on its own and not as a failure.
Without an install, `python -m atkit.cli report examples/events` runs the same command.

From Python:

```python
import atkit

events = atkit.read("examples/events")
for result in atkit.results(events, repo="."):
    print(result.task, result.label, result.signals)
```

## Plug it into an agent service

A service needs three things: it writes events as its agents work, runs one command, and reads four JSON files.

**1. Write events.** A Python harness can use the writer:

```python
import atkit

text_before, text_after = "", "def login(name):\n    return find_user(name)\n"  # app.py before and after the change
writer = atkit.Writer("events", "fix-login")        # one writer for each task, in one folder for them all
writer.write("turn_start", 1, model="model-a")
writer.write("call_start", 1, id="c1", type="tool", name="edit")
writer.write("call_end", 1, id="c1", failed=False, **atkit.wrote({"app.py": (text_before, text_after)}))
writer.write("call_start", 1, id="c2", type="command", name="pytest", check=True)
writer.write("call_end", 1, id="c2", failed=False, wrote=False)
writer.write("result", 1, ready=True, commit="4f2a9c1", repo="/path/to/repository")
writer.write("stage", 1, stage="review")
```

`write` checks each event first. A wrong one raises an error and nothing is written, so a service that must not stop
for it should catch `ValueError` and `TypeError`, and `OSError` for the disk. `wrote` turns the text before and after
a change into line fingerprints, and none of the text is saved. One process writes a task at a time; its threads may
share one.

A service in another language writes the same lines itself, as the Events section describes.

**2. Run the report**, on demand or on a schedule:

```sh
atkit report events --out report
```

It ends with exit code 0 when all went well. Otherwise it says why on standard error, naming the file and the line of
anything that is not an event.

**3. Read the results.** The `report` folder then holds:

| File | Holds |
| --- | --- |
| `summary.json` | The counts, the kept share and the stuck share with their ranges, and the kinds AtKit did not read |
| `results.json` | One row for each result: its label, its signals and its commit |
| `work.json` | One row for each piece of work: its stage, since when, and whether it is moving, stuck or done |
| `calls.json` | One row for each program and tool: its runs, failures, searches that found nothing, and seconds |

Each file says `"format": "atkit-report"`, its `version`, its `table`, and `made`, the time of the run. That time is
the same in all four, so a host that reads files of two runs can see it and read them again. Every run writes all
four and replaces each in one step. A number that is not known is `null` and never zero. No file holds a path.

From Python, `atkit.tables(results, standing, called)` gives the same four tables without saving them.

Two examples run all three steps:

```sh
python examples/small_harness.py events
python examples/host_app.py events report
```

## Events

A harness writes one file for each task, one JSON object on each line. The first line names the format:

```json
{"format": "atkit", "version": 1}
{"kind": "call_start", "task": "t1", "turn": 3, "at": "2026-11-29T10:01:40Z", "id": "c7", "type": "command", "name": "pytest"}
{"kind": "call_end", "task": "t1", "turn": 3, "at": "2026-11-29T10:02:07Z", "id": "c7", "failed": false, "wrote": false}
{"kind": "result", "task": "t1", "turn": 3, "at": "2026-11-29T10:02:30Z", "ready": true, "commit": "4f2a9c1"}
```

Every event has `kind`, `task`, `turn` and `at`, its time in UTC. The kinds are `turn_start`, `turn_end`, `message`,
`call_start`, `call_end`, `ask`, `answer`, `usage`, `result` and `stage`. The check reads four of them: `call_start`,
`call_end`, `message` and `result`.

A file holds one task, and a task one file. AtKit reads one file at a time and keeps only the results, so memory
holds one task however long the history is. `atkit.read` and `atkit.results` both give their items one at a time.

A `call_end` that wrote may list the `files` it wrote and the lines it `added` and `removed`, as fingerprints by
file, and a `result` may name its `repo`. The paths stay in the events on the machine: no report prints them.

A `call_start` may say whether it is a build or a test, with `"check": true` or `false`. Where it says nothing, the
program's name decides.

The fingerprint of a line is made the same way in every language:

1. A line ends at a line feed (`\n`) and at nothing else.
2. Take spaces, tabs, carriage returns, vertical tabs and form feeds off both its ends, and nothing else.
3. Leave the line out when fewer than eight characters are left, counted as Unicode code points.
4. Take the SHA-1 of what is left in UTF-8, and keep the first ten hexadecimal digits in lower case.

The fingerprint of `alpha = compute(1)` is `d6923c8599`. It names a line and protects nothing. A path in `files`,
`added` and `removed` is absolute, or from the repository's root.

A command's `name` is its program alone. One with a space or a slash in it is refused, because names are saved and
shown, and a command line must never be. Claude Code's reader says `unnamed` wherever the program is not plain.

`task` is a text and `turn` a whole number. A harness may add to a file while AtKit reads it: a last line with no
line feed yet that is not complete JSON is still being written, and is left out.

Agents differ, so a harness may also write kinds of its own, and any text for a call's `type`. AtKit passes them
through untouched and the report counts the kinds it did not read, so a misspelled kind shows up as a count.

## An agent's own logs

With no folder, `atkit report` reads Claude Code's own session logs of the last 14 days, so the first report needs no
setup. `--days` sets how far back it reads.

```sh
atkit report
atkit report --days 3
```

Claude Code logs no claim that the work is ready. So the work you asked for counts as one result, where the agent
last stopped by itself before you wrote again or the session ended. The report counts such results apart as implied.
The harness often starts a turn by itself, with a notice that a background job has finished, a reminder or a summary.
Such a turn goes on with the same work and does not end it. Work that changed no file gives no result, nor does work
the agent was still doing when you wrote. The files tell each result's repository, so `--repo` is not needed.

A session that is continued or forked starts a new file with the old one's lines copied into it. A session that
moves to another folder can save its own lines again, in the same file or in one in that folder. Each line counts
once, in the session that logged it, so the same work is not counted again.

A build or a test sent to the background returns at once, before its outcome is known. Its call ends where the
harness's notice says how it went, and until that notice comes it is not counted. A command that was stopped neither
passed nor failed.

The agent seldom commits its own work: a person commits it later. So a call that wrote may name its `files` and
the lines it `added` and `removed`, and a result with no commit is tied to the first commit made within seven days
after it that touches those files and still holds a third of its lines or more. The report counts such commits
apart, because a found commit can hold more than the agent's work.

Work often goes on in steps on the same files, so AtKit follows the lines and not the files. A line is known by a
short fingerprint of its text, without its indentation: enough to tell whether it is still there, and not enough to
read it. A line too short to tell apart, such as a lone brace, is not followed. Where calls name only their files, a
later write to one of them counts as changed again, and such a result is called neither kept nor not kept.

The kept share counts decided results only, and the report says how few of all the results those are. Read it
with care: none of these labels has been checked against a person's judgement yet, and a result whose lines were
rewritten later in the same conversation may have been a step on the way and not a mistake.

## Checking the labels

AtKit's labels come from signs read by a rule, so the rule has to be checked against a person's own judgement. Nobody
who uses AtKit has to do this. It is a check of AtKit itself, for whoever wants proof on their own work.

```sh
atkit ui
atkit ui --days 3
```

`atkit ui` opens AtKit's page in your browser. It shows 30 results one at a time, without AtKit's label, and you press
Kept, Not kept or Cannot tell. Each answer is saved at once in `~/.atkit/labels.json`, so you can stop and
come back; `--labels` names another file. When every result has an answer, the page shows how often you and AtKit
agree, with a range, a count for every pair of labels, and each result with both labels and AtKit's signs. It says
the labels match when the whole range lies at 80% or over, that they do not when it lies under, and otherwise that
it is not clear yet. Done on the page stops it.

The page is served to your own machine only, at an address that holds a secret, and it loads nothing from anywhere
else. The labels file holds each result's task, its time and your answer: no path and no text.

The page is one host of two functions that any application can call. The library itself asks no question and keeps
no answer:

```python
import atkit

results = list(atkit.results(atkit.read("events"), repo="."))
given = {}
for result in atkit.sample(results):      # 30 results, half from each side, in a mixed order
    ...                                   # show it without its label, and keep the person's answer
    given[result.key] = "kept"            # or "not kept", or "not clear"

share, low, high, pairs = atkit.agreement(results, given)
```

`sample` draws the same results every time, half from those AtKit calls kept and half from those it calls not kept.
`agreement` gives the share of the results both decided on which the two agree, with a range drawn by task, and a
count for every pair of labels. A result's `key` is its task and its time, so the answers outlive a change of the
rule and can be scored again.

A host shows a result without its label, its signals and its commit. `result.files` and `result.repo` say what it
wrote and where, and `atkit.claude_code.said` gives the start of what was asked, what the agent said at the end and
what the person said next, read from the agent's log when it is shown. Where no person had asked, as when another
session starts a task, it gives the words the task began with. What the harness puts around a person's own words is
left out.

In a copy of the source, `examples/label_by_hand.py` is a small host of its own, in a terminal.

## Not built yet

- No one has labelled a sample yet, so how often AtKit's labels match a person's own is not known.
- A write made by a shell command names no file and no line.
- A commit the agent made itself during the work is seen only when the command that made it starts with `git`.
- Where several turns of work are committed together, a later turn that changes an earlier one's lines for a new
  wish reads as rework of the earlier one. AtKit cannot tell a new wish from a repair before the commit.
- The search for a result's commit asks git once for each result, which is slow on a long history.
- The local page has its first screen only, the check of the labels.
- There is a writer for Python only. A service in another language writes the lines itself.
- A commit is looked for in the week after a result, so work that was committed later reads as not committed.
- The change check, experiments and the guard part are not started.

## Tests

```sh
python -m unittest
```

## License

AtKit is released under the [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0).
