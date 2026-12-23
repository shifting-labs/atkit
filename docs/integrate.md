# Add AtKit to your agent service

An agent service can write events of its own for [`atkit report`](measure.md), [`atkit check`](check.md) and
[`atkit guard`](guard.md), which are experimental. [Comparing setups](experiments.md) needs no events.

The files in `examples` are in the source and not in the package, so run what uses them from a copy of the source.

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

A service in another language writes the same lines itself, as [Events](#events) describes.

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
| `results.json` | One row for each result: its label, its signals, why it has that label, and its commit |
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

AtKit refuses a file whose first line names another version. Every event has `kind`, `task`, `turn` and `at`, its time
in UTC. These are the kinds AtKit reads, and the fields each may have besides those:

| Kind | Says | Its own fields |
| --- | --- | --- |
| `turn_start` | A turn began | `provider`, `model`, `effort`, `setup`, `harness_version`, `base`, `agent_session` |
| `turn_end` | A turn ended | `outcome`: `completed`, `failed`, `stopped` or `interrupted` |
| `message` | The person wrote to the agent | `mode`: `start` where the message began a turn |
| `call_start` | A command or a tool call began | `id`, `type`: `command`, `tool` or `subagent`, `name`, `check`, and `line` for a command |
| `call_end` | That call ended | `id`, `failed`, `exit`, `wrote`, `files`, `added`, `removed`, `sketches`, `asked` |
| `ask` | The agent asked the person to allow something | `id`, `what`: `command`, `file` or `other` |
| `answer` | The ask was settled | `id`, `outcome`: `allowed`, `denied` or `ran out` |
| `usage` | The tokens a turn or a model call spent | `input`, less what came from a cache, `output`, `model`, `effort` |
| `result` | The agent reported its work | `ready`, `commit`, `implied`, `repo` |
| `stage` | The work entered a stage on its way | `stage`, `done` |

A label rests on `call_start`, `call_end`, `message` and `result` alone. The other kinds add to what the report, the
check and Guard can say.

A file holds one task, and a task one file. AtKit reads one file at a time and keeps only the results, so memory
holds one task however long the history is. `atkit.read` and `atkit.results` both give their items one at a time.

A service that runs Claude Code or Codex in a folder of its own needs to write nothing: AtKit finds the agent's
folder by what its files look like. A service that writes events may keep them among its own data, where AtKit finds
them the same way, by the format line that starts each file, or put them in AtKit's inbox, in a folder of its own under
`~/.atkit/events`. Either way `atkit report` finds them with no folder named. Where your service runs an agent that
keeps a log of its own, name that agent's session on each `turn_start` with `agent_session`: AtKit then reads the
session from your events and not again from the agent's log.

A `call_end` that wrote may list the `files` it wrote and the lines it `added` and `removed`, as fingerprints by
file, and a `result` may name its `repo`. The paths stay in the events on the machine: no report prints them. It may
also give in `sketches` the sketch of each line it added, by fingerprint. A sketch tells a line edited a little from a
new one, so that a small fix does not read as the work redone.

A `call_end` may say with `wrote` whether the call could have changed a file: `true` or `false`. Where it says
nothing, a command or a subagent may have, and a tool did not. A command that may have written after the last test
leaves nobody sure what that test saw, so say `false` for one that only reads.

A `result` with `ready` false ends nothing. The work goes on, and is a part of the next result that is ready.

A `call_start` may say whether it is a build or a test, with `"check": true` or `false`. Where it says nothing, the
program's name decides.

A command's `call_start` may give its whole `line`, for `atkit guard` to replay a policy on. The line stays in the
events on the machine: no report prints it. An `ask` with an `id` and `what` (command, file or other) says the agent
asked the person to allow something, and an `answer` with the same `id` says how it was settled: `allowed`, `denied`
or `ran out`. Give an ask the `id` of the call it was about, and say on that call's `call_end` with `asked` whether the
person was asked. Where no `call_end` says, Guard does not know how many asks there were, and does not count them as
none.

For the change record, a `turn_start` may give the `model`, the `effort`, the `setup` name, the `harness_version` and
the `base`, the commit the work started from. A `usage` may give the `model` and the `effort` instead, where a harness
knows them only once the turn has begun.

The fingerprint of a line is made the same way in every language:

1. A line ends at a line feed (`\n`) and at nothing else.
2. Take spaces, tabs, carriage returns, vertical tabs and form feeds off both its ends, and nothing else.
3. Leave the line out when fewer than eight characters are left, counted as Unicode code points.
4. Take the SHA-1 of what is left in UTF-8, and keep the first ten hexadecimal digits in lower case.

The fingerprint of `alpha = compute(1)` is `d6923c8599`. It names a line and protects nothing. A path in `files`,
`added` and `removed` is absolute, or from the repository's root.

The sketch of a line is made the same way in every language too:

1. Take the line as for its fingerprint, and leave it out where its fingerprint is left out.
2. Take each run of three characters in it, each different run once.
3. Take the SHA-1 of each run in UTF-8, and read its first eight bytes as a number, the first byte highest.
4. Set each of the sketch's 64 bits where more than half of those numbers have it set, and write the sketch as 16
   hexadecimal digits in lower case.

The sketch of `alpha = compute(1)` is `13a852f14a859409`. Two lines whose sketches differ in 12 bits or fewer count
as one line edited a little, about 80% alike. A sketch is not enough to read a line.

A command's `name` is its program alone. One with a space or a slash in it is refused, because names are saved and
shown, and a command line must never be. The readers of agents' own logs say `unnamed` wherever the program is not
plain.

`task` is a text and `turn` a whole number. A harness may add to a file while AtKit reads it: a last line with no
line feed yet that is not complete JSON is still being written, and is left out.

Agents differ, so a harness may also write kinds of its own, and any text for a call's `type`. AtKit passes them
through untouched and the report counts the kinds it did not read, so a misspelled kind shows up as a count.

## Lanes

A lane is how AtKit asks a model a question: a function that takes the question as text and returns the answer as
text. AtKit calls no model unless a person switches on a part that needs one. Two lanes come built in, through the
command lines of Claude Code and Codex and the sign-in already there, so no key is set up:

```python
from atkit import lanes

for lane in lanes.available():
    print(lane.name, lane.maker)
```

Each runs with no tools and none of the person's settings or rules, in an empty folder of its own, and saves no
session, so its runs never show up in the logs AtKit reads. It is stopped, with all it started, after five minutes,
and `lanes.LaneError` says when it gave no answer. A service can pass a lane of its own instead:
`lanes.Lane(name, maker, ask)`, where `ask(question)` returns the answer.
