# How Measure works

Measure is the first part of AtKit. Its first version answers three questions: was the work kept, is it moving or
stuck, and what did the agents run. [The paper](paper.md) has the whole design.

The files in `examples` are in the source and not in the package, so run what uses them from a copy of the source.

## Was the work kept?

A coding agent ends a task by calling its work ready. AtKit checks that claim against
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

The last call that could write matters, because a test that ran before it did not see the work as it was left. Where
nothing says whether a call wrote, a command or a subagent may have, and a tool did not: the tools that write say so.
When a command or a subagent that may have written comes after the last test, whether that test passed or failed, the
first signal is not known. Where every line the work's commit adds or takes out was written by a call the log shows,
the last of those calls is the last write instead: a test after it saw the work the commit holds, whatever ran after
the test and whatever was written that the commit leaves out. A test in a later turn counts too, up to the commit. A
text document, such as a Markdown or a plain text file, is read by no build or test, so writing one is no write a test
must follow, and a commit that changes text documents alone, all written by calls the log shows, needs no test: the
signal is not needed. A test that failed counts against the work only where the same command line passed before the
work was last written, so that the work broke it. One that never passed may have failed before the work began, as a
test broken elsewhere or a command run in the wrong folder does: the tests before it decide, and with none the signal
is not known.

A result is not kept when its commit was reverted, when it was reworked or rewritten, or when the last check that
counts failed. It is reworked when more than half of the lines it wrote, in the files its commit holds, are gone from
its commit or from the main branch. A file the commit leaves out is not in it to be redone: a piece of the work
committed apart, or a scratch file nobody commits. It is rewritten when more than half of its lines are removed later
in the same task, before its commit. Lines a git command brings in from commits, as a cherry-pick, a merge or a
checkout does, are not the work's own writing, unless the task wrote them itself before, as a stash put back does. Either way the work was mostly redone. A line edited a little, as by a small fix,
is not gone. It is kept when all four signals are good.

A commit is reverted when git's own revert names it, or when a commit on the main branch within a week takes out more
than half of the lines it added and puts back more than half of those it took out, whatever its message says and even
with lines of its own besides. Lines it puts in again anywhere were moved, not taken out, and most of what it takes
out must be the work's: a commit that clears away far more, such as a part of the product, is new work. Where the
work only added lines, taking most of them out with little in their place reverts it. With other lines in their place the merged signal is "replaced": a revert or new work, which lines alone
cannot tell, so the result is not clear.

Only what happened before the work was accepted counts against it. Work is accepted when it is committed, and then
when it reaches the main branch. A change made after that is new work: the lines are followed up to the work's
commit, and the main branch is read as it stood when the work arrived there, not as it stands now. Every other result is not clear. Each signal is printed beside the label, because a signal is a sign for a
person to read and not proof.

An agent also writes notes and scratch files that lie in no repository, or in a folder their repository ignores.
Those are not the work. Neither is a file in the agent's own folder, such as Claude Code's memory and plans or
Codex's memories: a call that wrote only those wrote nothing, wherever the work lies. Where a result's repository is known, writing such a file does not count as the last write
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

## Run the report

```sh
atkit report examples/events
atkit report examples/events --repo /path/to/repository
```

Without `--repo` the two signals that read the repository are not known, so no result can be called kept.
A result has to reach the repository's own default branch, the remote's when there is one; `--main` names another.
In a fork's clone that is the default branch of the `upstream` remote, the project's, since the fork's own can lag it
by months. Git notes that branch when it fetches; an older git needs `git remote set-head upstream --auto` once.

The report also lists every program and tool with its runs, its failures and its seconds. A search that found
nothing is counted on its own and not as a failure.

Each result also carries its trial ledger: how often each build and test ran behind it, since the task's last result,
and how many of those runs failed before the last one that passed, or all that failed where none passed. A number the
agent reports stands on that many tries. The report shows the runs and the failures in its Checks run column, and
`results.json` gives them by program in `trials`, as `{"pytest": {"runs": 5, "failed": 3}}`.

Each result also says why its label is what it is. `result.why`, and `why` in `results.json`, give the step of the
rule that gave the label under `rule`, and what each signal rests on under its name, as `"check": "pytest passed at
10:02 after the last write at 10:01."`. The words hold names, counts and times, and no path, command line or message.
Without an install, `python -m atkit.cli report examples/events` runs the same command.

From Python:

```python
import atkit

events = atkit.read("examples/events")
for result in atkit.results(events, repo="."):
    print(result.task, result.label, result.signals)
```

## An agent's own logs

With no folder, `atkit report` reads the agents' own logs of the last 14 days, so the first report needs no setup.
Nobody picks a folder:

- **Known places:** Claude Code's logs in `~/.claude/projects` or the folder `CLAUDE_CONFIG_DIR` names, and Codex's in
  `~/.codex` or the folder `CODEX_HOME` names.
- **Found by their shape:** an application that runs Claude Code or Codex with a folder of its own keeps their usual
  logs there. AtKit looks where applications keep their data and in the hidden folders of your home folder, a few
  folders down, and knows an agent's folder by what its files look like. No application has to know AtKit.
- **AtKit's inbox:** `events` in AtKit's own folder, where any tool may put AtKit's events, in a folder of its own.

A session found in two folders, such as a backup, is read once. `atkit sources` lists every source, how it was found
and its sessions, and `--days` sets how far back it reads.

```sh
atkit report
atkit report --days 3
atkit sources
```

A folder AtKit does not find by itself, such as one on another disk, can be added. A source can be switched off and
back on: off, a folder switches off every source in it, such as all the agents' folders of one application. A source
switched off stays in the list and is not read.

```sh
atkit sources add /Volumes/old/claude
atkit sources off "~/Library/Application Support/Some App"
atkit sources on "~/Library/Application Support/Some App"
```

AtKit keeps what is its own in one folder, `~/.atkit`, or the folder `ATKIT_HOME` names: these choices in
`sources.json`, your labels in `labels.json`, the inbox in `events`, and reports saved with `atkit report --out` and no
folder named in `reports`.

A message counts as yours unless the agent's own log says otherwise. An application that sends the agent requests of
its own, such as to open a pull request, may log them as if you typed them; AtKit reads only what the agent's log
says, the same for every application.

Neither agent logs a claim that the work is ready. So the work you asked for counts as one result, where the agent
last stopped by itself before you wrote again or the session ended. The report counts such results apart as implied.
The harness often starts a turn by itself, with a notice that a background job has finished, a reminder, a summary or
a review. Such a turn goes on with the same work and does not end it. An application that runs Claude Code through
its SDK sends what its person typed, and that counts as yours; what the application makes up by itself, and marks so,
does not. Work that changed no file gives no result, nor
does work the agent was still doing when you wrote. The files tell each result's repository, so `--repo` is not
needed.

Codex keeps a record of each command, each change to files and each call of a tool. An agent it starts keeps a file
of its own that names the session it works for: its work counts for that session, and its words are between agents,
not yours. A session whose turns have no such records is in a shape AtKit does not know. It is left out, and
`atkit sources` counts it, so it is never read as a session where nothing was done.

A Claude Code session that is continued or forked starts a new file with the old one's lines copied into it. A session
that moves to another folder can save its own lines again, in the same file or in one in that folder. Each line counts
once, in the session that logged it, so the same work is not counted again.

A shell command counts as one that wrote nothing only where that is plain: it reads, or it adds, commits or pushes
with Git, and sends no output to a file, unless that file lies in the agent's own folder, as a note does. Such a command is no test either, even when it names a test tool, as
`cat pytest.ini` does. The text a command hands a program, as `cat > notes.md <<EOF` does, is no command either:
a test tool named in it runs nothing. A test, a lint or a type check, such as `npx vitest run`, `npx tsc --noEmit` or
`mvn verify`, writes none of the work either, unless an option such as `--fix`, `--write` or `-u` tells it to. Any
other command may have written. So may an agent that the agent starts.

Claude Code records the files that changed while a command ran, with the lines of each where it has room for them, and
AtKit takes those as the command's writes. A command that wrote none of the work, such as `git diff` or a test run,
wrote none of them: something else changed them while it ran, such as another agent at work in the same folder.

A build or a test sent to the background returns at once, before its outcome is known. Its call ends where the
harness's notice says how it went, and until that notice comes it is not counted. A command that was stopped neither
passed nor failed.

The agent seldom commits its own work: a person commits it later. An agent that does commit may print no commit's
name, as `git commit -q` does. So a call that wrote may name its `files` and the lines it `added` and `removed`, and
a result with no commit is tied to the commit that holds the most of its lines, among the first ten that touch those
files, made from the start of its work to seven days after it. Work is often committed in pieces, so the first such
commit may hold only a part, and one that holds less than a third of the lines does not hold the work. Only lines
the files did not hold as the work began count, here and where a squash merge is looked for on the main branch: a line
the agent moved, or the line it edited a little, is held as it was by every later version of the file. The report
counts such commits apart, because a found commit can hold more than the agent's work.

Work often goes on in steps on the same files, so AtKit follows the lines and not the files. A line is known by a
short fingerprint of its text, without its indentation: enough to tell whether it is still there, and not enough to
read it. A sketch of its text tells a line edited a little, such as a fixed name or number, from a new line, and is
not enough to read it either. A line too short to tell apart, such as a lone brace, is not followed. Where calls name
only their files, a later write to one of them counts as changed again, and such a result is called neither kept nor
not kept.

The kept share counts decided results only, and the report says how few of all the results those are. Read it
with care: none of these labels has been checked against a person's judgement yet, and a result whose lines were
rewritten later in the same conversation may have been a step on the way and not a mistake.

## The judge

`atkit report --judge` and `atkit ui --judge` also let a model read what you wrote after each result the lines leave
open, to find what the lines cannot show: that you reported a bug, asked for a redo, or undid the work. The judge is
off unless you ask for it, and only then do your words leave the machine.

It reads what you asked and your messages after the result, up to the agent's next result in the session, five at most
and each up to 2,000 characters: later messages are about later work. It also reads the subjects of the commits made
in the week after the result that touch its files. It never reads the code or the agent's own words, and every
agent's, model's and maker's name becomes "the agent". It answers small fix, new wish, bug fix, redo, revert or not
clear, and quotes the words of yours it rests on. An answer whose quote is in none of your messages counts as not
clear.

A bug fix, a redo or a revert makes the result not kept. The judge never makes a result kept, and a result the lines
already call not kept is never sent. Its answer is the signal `said`, beside the lane that gave it, and the report
counts the results it read and those your words made not kept.

The judge asks through a lane: Claude Code or Codex on this machine, with the sign-in already there. An agent's work
goes to the other maker's lane where both are installed. Where only its own maker's is, the report counts the result
as judged by the agent's own maker. Each lane runs with no tools and none of your settings, and saves no session. Four
questions run at a time, and a lane has five minutes for each.

## Checking the labels

AtKit's labels come from signs read by a rule, so the rule has to be checked against a person's own judgement. Nobody
who uses AtKit has to do this. It is a check of AtKit itself, for whoever wants proof on their own work.

```sh
atkit ui
atkit ui --days 3
```

`atkit ui` opens AtKit's page in your browser. Its Labelling screen reads the agents' logs the first time it is opened,
which can take a few minutes. It shows 30 results one at a time, without AtKit's label, and you press
Kept, Not kept or Cannot tell. Each result comes with what was asked, what the agent said at the end and what you
said next, each whole, and with the lines it wrote, those written later in the task before its commit, and its
commit's own change to the same files, with what AtKit found of them: its commit, how many of its lines were taken
out again, and whether its commit reached the main branch as it was. You see what the label rests on, but not the
label. Each answer is saved at once in `~/.atkit/labels.json`, so you can stop and
come back; `--labels` names another file. When every result has an answer, the page shows how often you and AtKit
agree, with a range, a count for every pair of labels, and each result with both labels and why AtKit labelled it
so: each signal in turn, with what it rests on, and the step of the rule that gave the label. Where the judge read
your words, the words it quoted are shown too. It says the labels match when the whole range lies at 80% or over, that they do not when it lies under, and otherwise that
it is not clear yet. Done goes back to the experiments, and Ctrl-C where `atkit ui` runs stops the page.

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

A host shows a result without its label. `result.files` and `result.repo` say what it wrote and where,
`atkit.claude_code.said` gives what was asked, what the agent said at the end and what the person said next, and
`atkit.claude_code.wrote` gives the text of what each call wrote, each read from the agent's log when it is shown.
`atkit.codex` has both for Codex. Where no person had asked, as when another
session starts a task, it gives the words the task began with. What the harness puts around a person's own words is
left out.

In a copy of the source, `examples/label_by_hand.py` is a small host of its own, in a terminal.

## Known limits

- One person has labelled 150 results of their own. On 30 drawn from work made after its rules were written, AtKit's
  lines alone agree with them on all 30, from 90 to 100%, over the bar of 80%, but only 2 of the 30 were not kept, and
  the judge did not read that sample. That person saw the lines and the commit AtKit reads, so the two labels are not
  independent. How often its labels match elsewhere is not known.
- Codex's shell commands name no file and no line they wrote, and a file Claude Code lists past its room for patches
  names no line.
- A tool that writes a file or runs a command without saying so, and a Git hook that edits files, are not seen.
- A commit the agent made itself is named only when the command that made it starts with `git` and prints the
  commit's name. Any other is found by the lines it holds, as a person's commit is, and work that only moved lines
  has none to find it by.
- An agent that tries things out in files it does not mean to keep, as a code review can, writes work as far as AtKit
  can tell.
- Where several turns of work are committed together, a later turn that changes an earlier one's lines for a new
  wish reads as rework of the earlier one. AtKit cannot tell a new wish from a repair before the commit.
- The search for a result's commit asks git once for each result, which is slow on a long history.
- There is a writer for Python only. A service in another language writes the lines itself.
- A commit is looked for in the week after a result, so work that was committed later reads as not committed.
