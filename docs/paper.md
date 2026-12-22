# AtKit: testing coding agents on the work they really did

*This is a draft. It sets out the whole design. Most of its findings are expected and not tested yet; Sections 4.1 to 4.4 report the first checks. [What works today](../README.md#what-works-today) says what is built.*

## Abstract

A coding agent reports its own work as ready, and that report is the only quality signal most of its users have. Public benchmarks say little about a team's own code, a change of model, prompt or tool is judged by impression, and permissions are granted by guess. We present AtKit, a common test kit for coding agents that any harness and any team can use. AtKit closes the distance between what an agent claims and what really happened, so a team can tell whether its agents' work was kept as they left it, whether a change to its setup helped, and what its agents were allowed to do. Three ideas guide it. An agent is judged by the work it really did for its user, not by a score on someone else's tasks. The evidence a team needs is already in its own work, so nothing has to leave its machines. And an honest answer carries its uncertainty, so "not clear" is a valid result. We set out the design and the findings we expect, each with the test that decides it.

## 1 The problem

A team that uses coding agents cannot tell, from its own work, how good those agents are. Four gaps cause this.

**Ready is the agent's own word.** An agent ends a task by reporting its change ready. Nothing checks that report against what followed: whether a test passed after the last edit, whether tests were weakened so that they pass, whether a person had to correct the work, or whether the change was reworked or reverted before it was merged. A quiet wrong answer costs more than a slow one, and it is the answer nobody counts.

**Public benchmarks measure other people's code.** A benchmark fixes its tasks, its languages and its repositories. A team whose code is in a rare language, or built on a private framework, learns little from a score on public projects. The team's own history holds better evidence: real tasks, real fixes and real review comments.

**Setup changes go unchecked.** Users switch models, raise the effort, edit instruction files and add tools, and judge each change by impression. The tasks before and after a change are different tasks, often run with different models, so a plain comparison of averages misleads. An agent also does not behave the same way twice, so one run on each side decides nothing \[15\].

**Permissions are set by guess.** A user answers approval requests one at a time, or writes allow rules without seeing what a rule would have let through on the requests already made.

AtKit closes these gaps with what the user already has: the agent's logs and the repository's history.

## 2 Related work

Earlier work falls into five groups. Each gives part of what a team needs, and none of the works read here joins an agent's claim to what happened after it.

### 2.1 Viewers of agent logs

Several tools read the session logs that coding agents already keep on the user's machine, and show them there. RunWhy \[1\] replays a session and can diagnose where its time went. agentlog \[2\] writes a daily digest, and marks a project done only when the log holds a receipt such as a commit, a push or a release. agtrace \[3\] is a live monitor of the context window, the cost and the turns. agentsview \[4\] offers search and dashboards of tokens, cost, tool use and activity across many agents. sniffly \[5\] shows usage and a breakdown of errors for one agent.

These tools show what happened inside a session. None of them describes a check of what followed the agent's claim, a comparison before and after a change of setup, or a replay of permission rules. AtKit reads the same logs and adds those three.

### 2.2 Telemetry

The OpenTelemetry conventions for generative AI \[6\] give an agent's run a shared shape: a span for the agent's invocation, with child spans for each model call and each tool run that carry the model, the token counts and the duration. Coding agents export metrics and log events in this shape, and content such as prompts is captured only when the user turns it on. The uses the conventions name are cost and latency, and they carry no judgement of the work. AtKit takes such telemetry as one of its sources.

### 2.3 Public benchmarks for code review

ReviewBench \[7\] holds 219 pull requests from 187 repositories in 19 languages. Its answer key joins human review comments, issues inferred from follow-up commits, static analysis and the findings of several models, each validated by a model grader under a published rubric. Engineers who did not build the set agreed with its labels 96.6% of the time. c-CRAB \[8\] turns 234 human review comments on 184 pull requests into tests, and scores a review by whether a coding agent that follows it makes those tests pass. Four review tools together passed about 40% of them. SWE-PRBench \[9\] scores models against human review comments on 350 pull requests with a model judge, and reports that eight models found 15% to 31% of the issues people had flagged when given the diff alone.

These benchmarks establish both ways of scoring a review that AtKit uses, the judge and the test. They score a fixed public set, and a team's own code is outside it.

### 2.4 Benchmarks built from one's own repository

RepoAgentBench \[10\], CodeProbe \[11\] and SelfBench \[12\] turn a repository's merged pull requests into tasks. The code is pinned at the commit before the change, the pull request's own tests or tests written for it decide a run, and agents run in isolation. CodeProbe reports the difference between two configurations with a confidence interval, and SelfBench sets accuracy against cost for each model and harness.

This group is the closest to AtKit's experiments, which pin and isolate their cases in the same way, and which also replay merged pull requests. The difference is what else the cases come from and what they are tied to. AtKit also draws them from the agent's own results that were not kept, and ties each experiment to the numbers it measures in daily use.

### 2.5 Studies of instruction files

Three works ask whether a repository's instruction file changes what an agent does, and their answers differ. Lulla et al. \[13\] ran one agent on 124 small merged pull requests from 10 repositories, with the file and without it. With the file the median run was 28.6% shorter and wrote 16.6% fewer output tokens. Correctness was not scored. Gloaguen et al. \[14\] measured task success on 438 tasks across four pairs of agent and model. Such files did not significantly improve success, and they raised cost by more than 20%. Griffiths \[15\] reports that a single run on each side pointed the wrong way, and that the medians of five runs reversed it.

Together these show that the effect depends on the repository, the agent and the measure, and that one run decides nothing. A team therefore has to measure its own change, which is what AtKit's change check and experiments are for.

### 2.6 Position

AtKit does not claim the viewer, the telemetry, the mined task or either way of scoring as new. Its contribution is to join them over one event format: a label taken from what followed the agent's claim, a check of each change in real use with honest ranges, cases cut from the user's own failures, and a replay of permissions.

## 3 Design

AtKit has one input, three parts and five rules.

The input is a stream of events that a harness writes while its agents work (Section 3.1). Measure turns the events and the repository's history into numbers and labels (3.2). Improve uses them to check changes and to compare setups (3.3). Guard uses them to test permission rules and to keep a record of each change (3.4). Section 3.8 describes the report, and Section 3.9 shows two ways to use AtKit.

Five rules hold in every part:

1. **Real work first.** Every number comes from work an agent really did for its user, or from a case cut from that work.
2. **Nothing leaves.** AtKit reads logs and git on the user's machine. A saved result holds names, counts and times, and never a prompt, a command line, a path or code. Guard calls no model. Measure calls one only when the user switches its judge on, and Improve only through the lane the user chooses.
3. **Honest numbers.** A number states what it counts and the range it could lie in. A value that is not known is shown as not known, never as zero.
4. **A decision at the end.** Every report and every page ends in a decision with its evidence.
5. **One format.** Every part reads the same events, so AtKit does not depend on one harness.

![One event format feeds Measure, Improve and Guard. Results not kept return to Improve as cases, and each part ends in a decision.](design.svg)

Figure 1. Readers turn each source into one event format, and the three parts read it. A result that was not kept returns to Improve as a new case.

### 3.1 The event format

An event is one JSON object on one line of a file. A harness appends events as its agents work, one file for each task. AtKit reads one file at a time and keeps only the results, so its memory holds one task and never the whole history. Every event carries four fields: `kind`, `task`, `turn`, and `at`, the time in UTC.

| Kind | Says | Its own fields |
| --- | --- | --- |
| `turn_start` | A turn began | `provider`, `model`, `effort`, `setup`, `harness_version`, `base`, `started_by`, `agent_session` |
| `turn_end` | A turn ended | `outcome`: completed, failed, stopped or interrupted |
| `message` | The person sent a message | `mode`: start, queued or steer |
| `call_start` | A command or a tool call began | `id`, `type`: command, tool or subagent, `name`, `check`, and `line` for a command |
| `call_end` | That call ended | `id`, `failed`, `exit`, `wrote`, `files`, `added`, `removed`, `sketches`, `asked`, `characters` |
| `ask` | The agent asked the person to allow something | `id`, `what`: command, file or other |
| `answer` | The ask was settled | `id`, `outcome`: allowed, denied or ran out |
| `usage` | The tokens a turn or a model call spent | `input`, `cached_input`, `output`, `cost`, `model`, `effort` |
| `result` | The agent reported its work | `ready`, `commit`, `implied`, `repo` |
| `stage` | The work entered a stage on its way | `stage`, `done` |

```json
{"kind": "call_start", "task": "t1", "turn": 3, "at": "2026-11-29T10:01:40Z", "id": "c7", "type": "command", "name": "pytest", "line": "pytest tests/test_rows.py"}
{"kind": "call_end", "task": "t1", "turn": 3, "at": "2026-11-29T10:02:07Z", "id": "c7", "failed": false, "exit": 0, "wrote": false}
{"kind": "result", "task": "t1", "turn": 3, "at": "2026-11-29T10:02:30Z", "ready": true, "commit": "4f2a9c1"}
```

Eleven points fix how the format is read:

- **Names, not text.** `name` is a program or a tool name without its arguments. A command's name with a space or a slash in it is refused, because it holds more than the program. A reader that cannot tell the program plainly from a command line says that it is unnamed. `line` is the one field that holds free text. It stays in the events on the user's machine, where Guard reads it in memory, and no saved result copies it.
- **Setup.** `setup` is a short name the harness gives to the instructions and the tools a turn ran with, so a change to either gives a new name.
- **Writes.** `wrote` says whether a call could have changed a file: yes, no or not known. Where it is not known, a command or a subagent may have written, and a tool did not, because the tools that write say so. A call that wrote may name the files it wrote. Like the command line, those paths stay in the events on the user's machine, and no saved result copies them. It may also name the lines it added and removed, each as a short fingerprint of the line's text: enough to tell whether a line is still there, and not enough to read it. With each added line it may give a sketch of the text, which tells a line edited a little from a new one and is not enough to read it either. An agent also writes notes and scratch files that lie in no repository, or that their repository ignores, and notes in its own folder, such as its memory. Those are not the work: writing one does not count as the last write before a check, and its lines are not followed.
- **Line fingerprints.** Every language must give a line the same fingerprint. A line ends at a line feed. Spaces, tabs, carriage returns, vertical tabs and form feeds are taken off both its ends, and a line with fewer than eight characters (Unicode code points) left is not followed. The fingerprint is the first ten hexadecimal digits, in lower case, of the SHA-1 of what is left, in UTF-8. It names a line and protects nothing. The sketch of a line is 64 bits, written as 16 hexadecimal digits: each different run of three characters in what is left gives the first eight bytes of the SHA-1 of its UTF-8 as a number, and a bit is set where it is set in more than half of those numbers. Two lines whose sketches differ in 12 bits or fewer count as one line edited a little.
- **Outcomes.** A call ends where its outcome is known. A call the agent sends to the background returns at once, so its `call_end` is written when the harness reports how it went. Until then the call has no end, and no analysis counts it. A harness may say with `check` whether a call is a build or a test, and where it says nothing the program's name decides.
- **Required kinds.** Only `turn_start`, `turn_end`, `call_start`, `call_end` and `result` are required. Each analysis names the kinds it needs, and a turn that lacks one is "not known" for that analysis.
- **Other kinds.** Agents differ, so a harness may write kinds of its own, and any value for a call's `type`. AtKit passes them through untouched and its report counts the kinds it did not read, so a misspelled kind shows up as a count and is never read as nothing having happened.
- **Implied results.** Some agents log no claim that the work is ready. For those, the work a person asked for counts as one result, marked `implied`, at the point where the agent last stopped by itself before the person wrote again or the task ended. A harness often starts a turn by itself, with a notice that a background job has finished, a reminder or a summary. Such a turn goes on with the same work and does not end it. Work that changed no file of a repository gives no result: a note or a scratch file alone is not work that was called ready. Nor does work the agent was still doing when the person wrote. Reports count implied results apart.
- **Repository.** A result may name its repository with `repo`, a path that stays on the user's machine. A reader of an agent's own logs sets it, because each session there can work in another repository. One session can also work in several, so where a result's calls name their files, its repository is the one those files lie in.
- **Readers.** A reader maps another source to this format: OpenTelemetry spans, a harness's own session logs, or a host application's log. A harness can also write the format directly. A reader counts each logged line once: a harness that copies a session's history into a new file when the session goes on would otherwise give the same work twice. The first line of a file names the format's version. AtKit finds the logs itself: each reader knows where its harness keeps them, and AtKit also looks where applications keep their data and knows a harness's folder by what its files look like, so an application that runs a harness needs to know nothing of AtKit. A harness that writes the format directly may put its files in AtKit's inbox, a folder of its own under `~/.atkit/events`. A person can add a folder or switch a source off, and a session found in two folders is read once. A file in a version AtKit does not know is refused, never read wrongly. Where a host application's events name the agent session behind them with `agent_session`, the agent's own log of that session is not read again.
- **Unfinished lines.** A harness appends to a file while AtKit may be reading it. A last line that has no line feed yet and is not complete JSON is still being written, and is left out. Any other line that is not an event stops the reading, and the message names its file and its line.

### 3.2 Measure

Measure answers two questions about every turn and one about every result.

**Where the time went.** Every second of a turn is in one of three states: the model works and nothing else runs, a call runs, or the turn waits for the person. When several things run at once, a second counts once, under the first that applies in a fixed order: the person, builds and tests, other commands, tools, the model.

**What the calls did.** For each program and each tool, Measure counts its runs, how many failed, and their seconds. A search that finds nothing is counted on its own and not as a failure.

**Whether a result was kept.** For each `result` whose `ready` is true, Measure reads four signals. Kept means the work stayed as the agent left it, and not kept means it had to be fixed, redone or thrown away.

| Signal | Asks | Reads | Values |
| --- | --- | --- | --- |
| Checked at the end | Did a build or a test pass after the last call that could write? | Events | passed, not needed, failed, none ran, not known |
| Tests not weakened | Did the change remove or skip a test, or remove more assertions than it added in a test file it touched? | The diff of `commit` | not weakened, weakened, not known |
| Left alone | Were the lines the result wrote left alone for the rest of the task? Where calls name only their files: did a later call write one of them? Where they name neither: did the person send another message? | Events | left alone, rewritten, changed again, not known |
| Merged as it was | Did the commit reach the main branch as it was? | Git history | merged as it was, reworked, reverted, replaced, not merged yet |
| Said | What did the person's next words say of the work? Read only by the judge, when it is switched on | The person's words and later commit subjects | small fix, new wish, bug fix, redo, revert, not clear |

When a command or a subagent that may have written comes after the last check, nobody knows whether that check saw the work as it was left, and the first signal is not known. Where every line the work's commit adds or takes out was written by a call the log shows, the last of those calls is the last write instead: a check after it saw the work the commit holds, whatever ran after the check and whatever was written that the commit leaves out. A check in a later turn counts too, up to the commit. A text document, such as a Markdown or a plain text file, is read by no build or test, so writing one is no write a check must follow, and a commit that changes text documents alone, all written by calls the log shows, needs no check: the signal is not needed. A check that failed counts against the work only where the same command passed before the work was last written, so that the work broke it: one that never passed may have failed before the work began, and the checks before it decide. A report that the work is not ready ends no result: what was done before it is a part of the next ready one. A result is reworked when more than half of the lines it wrote, in the files its commit holds, are gone from its commit, or from the main branch after a merge that changed it. A file the commit leaves out, a piece committed apart or a scratch file nobody commits, is not in it to be redone. It is rewritten when more than half of them are removed later in the same task, before the work is committed. Lines a git command brings in from commits, as a cherry-pick or a merge does, are not the work's own writing. Either way the work was mostly redone. A line edited a little, as by a small fix, is not gone. It is reverted when a later commit on the main branch reverts its commit: git's own revert names it, or, whatever its message says, a commit within a week takes out more than half of the lines it added and puts back more than half of those it took out, even with lines of its own besides. Lines it puts in again anywhere were moved, not taken out, and most of what it takes out must be the work's: a commit that clears away far more, such as a part of the product, is new work. Where the work only added lines, taking most of them out with little in their place reverts it, and with other lines in their place the signal is "replaced": a revert or new work, which lines alone cannot tell. A line is followed by its text without its indentation, and a line too short to tell apart, such as a lone brace, is not followed. Only what happened before the work was accepted counts against it. Work is accepted when it is committed, and then when it reaches the main branch. A change made after that is new work: the lines are followed up to the work's commit, and the main branch is read as it stood when the work arrived there, not as it stands now.

**A result with no commit.** Many results are never committed by the agent: a person commits the work later. An agent that does commit may print no commit's name. Such a result is tied to the commit that holds the most of its lines among those that touch the files it wrote, made from the start of its work to seven days after it. Work is often committed in pieces, so the first such commit may hold only a part, and one that holds less than a third of its lines does not hold the work. Another commit can touch the same files without holding the work at all, and is passed over. Only lines the files did not hold as the work began count, since every later version of a file holds the lines the work moved or edited a little. The report counts these apart, because a found commit can hold more than the agent's work.

**Left alone, rewritten, changed again.** Work often goes on in steps on the same files, so a later change to a file is not a sign by itself. AtKit follows the lines. A result whose lines stay is left alone, even when other parts of its files change later, and it is still tied to a commit. A result that loses more than half of its lines later in the task, before its commit, was rewritten, and is not kept. Where calls name only their files, a later write to one of them counts as changed again: such a result is called neither kept nor not kept, and is not tied to a commit. A later message from the person is used only where calls name neither lines nor files.

The label follows one rule, applied in this order:

1. **Not kept**: the commit was reverted, the result was reworked or rewritten, a check the work broke failed, or, with the judge switched on, the person's words name a bug fix, a redo or a revert.
2. **Kept**: the commit was merged as it was, the check at the end passed or was not needed, the tests were not weakened, and its files were left alone.
3. **Not clear**: every other result.

Each signal is shown beside the label, with what it rests on and the step of the rule that gave the label, so nobody has to trust the rule. A weakened test and a file changed again are flags for a person to read. They are not proof of a wrong result: work often goes on in steps on the same files, and a removed test can be right.

AtKit does not judge the code itself. It reads what followed the agent's claim, as one judges a repair by whether it had to be redone. The rule is short enough to state as code:

```python
def label(r):
    if r.reverted or r.reworked or r.rewritten or r.check == "failed" or r.said in ("bug fix", "redo", "revert"):
        return "not kept"
    if r.merged_as_is and r.check in ("passed", "not needed") and r.tests_not_weakened and r.left_alone:
        return "kept"
    return "not clear"
```

Three tasks show how it reads:

| Task | What happened | Label |
| --- | --- | --- |
| A | The agent edits, runs the tests, they pass, and it reports ready. The person merges the commit as it is, and its files are not changed again | Kept |
| B | The agent reports ready. The person finds a fault and rewrites ten of its lines before merging | Not kept |
| C | The tests pass and its files are left alone, but the commit is not merged yet | Not clear |

**The judge.** Some results look kept in the lines while the person said they were wrong. An optional judge reads the person's words to find them: what they asked, their messages after the result up to the agent's next one, and the subjects of later commits on the result's files. It answers small fix, new wish, bug fix, redo, revert or not clear, and quotes the words it rests on. Five rules keep a model's bias from mattering. It reads words, never code. It sees no agent or model names, and none of the agent's own words. Its quote must appear in the person's message, or the answer counts as not clear. It can make a result not kept but never kept, and it reads the words only of results the lines do not already call not kept. Its agreement with a person is measured on a sample it was not tuned on, split by agent and with names swapped, and one maker's agent is judged through another maker's lane where both are installed. A lane is how AtKit reaches a model: a function that takes a question and returns text. The built-in lanes use two agents' own command lines, with no tools and no saved session. The judge is off until the user switches it on, and only then do those words leave the machine.

Two numbers come from the labels. The kept share is the results that were kept over those that were kept or not kept, with the not-clear count beside it. The cost per kept result divides the minutes, tokens and dollars of all tasks by the results that were kept, so a setup that often misses pays for its misses.

**The tries behind a result.** Each result also carries a trial ledger: how often each build and test ran behind it, since the task's last result, and how many of those runs failed before the last one that passed, or all of them where none passed. A test the agent reports as passing stands on that many tries.

**Whether work is moving.** Kept or not kept is asked of work that is finished. A second question is asked of work on its way: is it moving, or is it stuck? Work passes through stages, such as working, review, approved and merged, and a harness writes a `stage` event each time the work enters one. Measure reads the last of them for each task. The work is done when that event says the stage is its end. It is moving when the stage was entered within the last two days, and stuck when nothing has moved it since. Two days is a setting. Measure reports the work that is stuck, with its stage and how long it has been there, and the stuck share of the work that is not done, with its range. A stage's name is the harness's own, and AtKit reads only which stage is the end. Where a harness names no stage, Measure works three out from the repository, for each result whose lines were left alone: not committed, committed, and merged, which is the end. A result that was rewritten, reworked or reverted is no longer on its way, and is left out.

**Leads.** Measure ends in a list of leads, ranked by the agent minutes a week each one costs: a program that fails often for a reason the agent could avoid, asks that ran out and ended a turn, long single runs, and results that were not kept, grouped by signal. A lead states what was seen, the number to watch, and the most a change could save. It names what happened and not a measured cause. The change check of Section 3.3 decides whether acting on a lead helped.

### 3.3 Improve

Improve answers two questions: did a change help, and which setup is better on the user's own cases.

**The change check.** A change is a new model, a new effort, a new `setup` name, a new version of the harness, or a change the user notes by hand. AtKit finds the first four in the events. For each change it compares the days before with the days since, on the numbers of Measure: the kept share, the cost per kept result, the share of turns completed, the messages a task needed, and the share of calls that failed. The comparison is like with like (Section 3.5). Its verdict is one of three: helped, worse, or not clear.

**Cases from real work.** A result that was not kept becomes a case, together with the person's fix: the repository frozen at the task's base commit, the ask, and the fix as the answer key. A reviewed pull request gives a second kind of case: the repository at the commit its reviewers first commented on, with their comments and the author's later changes as the key. A merged pull request that names the issue it fixed gives a third: the repository at the commit before it, the issue as the ask, and the pull request's own tests as the key. A case's input is exported as plain files with their hashes, so every run sees the same input.

**Experiments.** An experiment runs each case under each setup several times. A setup is an agent with a model and an effort. Each run records what made it: the agent's version, the model it named, the rules files in the repository at the start with a fingerprint, and the version of AtKit that ran and scored it. Runs scored by different versions of AtKit are not compared as they stand: each is scored again from the change it saved, with no agent. A scorer marks each run against the answer key, and AtKit defines two, after the test-based \[8\] and the judge-based \[7, 9\] benchmarks of Section 2.3. The test scorer runs the tests that the person's fix or the pull request added or changed, with the existing tests of the modules it changed, which must still pass. The judge scorer asks a model whether the run raised each of the reviewer's points, and whether the author's later changes back each of its other comments, as \[7\] infers issues from follow-up commits. The judge is checked before it is trusted: a person labels a sample of its calls without seeing its answers, and the experiment reports how often the two agree.

**Unseen cases.** A case whose answer anyone has read while tuning is a tuning case. An experiment marked unseen shows only each setup's totals and ranges, never a single run or comment. After three changes chosen on the same unseen cases, those cases are replaced.

**The table.** An experiment ends in one table with a row for each setup: the cases it got right, how often its runs of one case ended alike, and the minutes, tokens and dollars for each case it got right, every number with its range. Setups ran the same cases, so the gap between two setups is drawn with each case's two results together, and one setup is called better only where the whole range favours it.

### 3.4 Guard

Guard answers two questions: what would a permission policy let through, and what made a change.

**Policy replay.** A policy is a set of allow rules. A rule names the words a command starts with, and it covers a command line only when every command in that line matches a rule. A line that can run more than its words say, through command substitution or a variable set in front of it, is never covered. Guard replays a policy against the asks and the commands in the events and reports five counts: the asks the policy would answer by itself, the minutes of waiting it would save, the asks the person denied that it would allow, the risks among the asks it answers, and the share of all commands it covers. A risk is a label that calls for a closer look, such as a write outside the workspace, network access, a delete, or a command that runs another command. It is never a judgement that a line is safe. A log that does not say whether the person was asked about a call leaves the ask counts not known, never zero.

**The change record.** For each result Guard keeps one record: the model that answered, the effort, the `setup` name, the harness's version, the asks by kind and outcome, the base commit and the result's commit. Records are appended to one file and never rewritten. For any change in its repository, a team can then say which agent setup made it and what a person allowed on the way.

### 3.5 Honest numbers

Every number AtKit reports comes with the range it could lie in, and every comparison ends in one of three verdicts.

**Ranges.** A 95% range says where a number could lie had other tasks come. AtKit draws the tasks again with replacement \[16\], 2,000 times with a fixed seed, so the same data always gives the same range. It draws whole tasks and not single turns, because the turns of one task share its code, its prompt and its mistakes. A number with fewer than three tasks behind it has no range.

**Like with like.** The tasks before and after a change are different tasks, often run with different models. AtKit therefore builds each side from the groups that appear on both: every model and effort with three tasks or more on each side, weighted by its turns. A week that ran more turns on a slower model is then not read as the agent getting slower.

**Verdicts.** A change helped or made things worse when its whole range lies on one side of zero, for a number where one direction is plainly better. Otherwise it is not clear. Two settings that ran the same cases are compared case by case, and a sign test \[17\] says how often chance alone gives a split as uneven.

**An example.** A rise of 14 points whose range runs from +2 to +26 helped. The same rise with a range from -5 to +30 is not clear.

```python
def verdict(before, after):
    diffs = [share(resample(after)) - share(resample(before)) for _ in range(2000)]
    low, high = percentile(diffs, 2.5), percentile(diffs, 97.5)
    return "helped" if low > 0 else "worse" if high < 0 else "not clear"
```

**Many numbers.** A report that checks ten numbers flags about one as worse by chance in one report out of five. AtKit says so, and treats a single flag as a lead and the same flag in the next report as a finding.

### 3.6 The interface

A third party uses AtKit through four surfaces, and each carries a version.

| Surface | Who uses it | What it is |
| --- | --- | --- |
| Events in | A harness in any language | The event format of Section 3.1 |
| Results out | A host application that draws its own pages | JSON files of names, counts and times, one for each table |
| Command line | A person, a script or CI | `atkit report`, `atkit check`, `atkit experiment`, `atkit guard`, `atkit sources` and `atkit ui` |
| Python functions | A Python harness or a notebook | The same steps as calls that return plain data |

`report` runs Measure and `check` the change check, `experiment` cuts cases from merged pull requests and runs experiments, `guard` replays a policy and adds to the change record, `sources` lists the logs AtKit found and lets a person add a folder or switch one off, and `ui` opens the local page.

**Events in.** A Python harness can use AtKit's writer. It checks each event before it writes it, so a wrong one is refused where it was made, and it keeps one file for each task. After a crash it takes off a line that was cut short before it adds the next. A harness in another language writes the same lines itself, and `atkit report` names the file and the line of anything that is not an event. One process writes a task's file at a time.

**Results out.** With an output folder named, `atkit report` writes four JSON files. `summary.json` holds the counts, and the shares with their ranges. `results.json` has one row for each result, `work.json` one for each piece of work and its stage, and `calls.json` one for each program and tool. Each file names its format, its version, its table and the time of the run. That time is the same in all four, so a reader can tell that they belong together. Every run writes all four, and replaces each in one step, so a reader never finds half a file. A number that is not known is null and never zero. The files hold names, counts and times, and no path.

The interface also lets a host check AtKit itself. `sample` gives results for a person to label without seeing AtKit's label, and `agreement` takes the person's labels back and says how often the two match. AtKit asks no question and keeps no answer: the host shows the results in a screen of its own, as AtKit's own page does, and no one who uses AtKit has to label anything.

```sh
pip install agent-test-kit
atkit report
atkit check --since 2026-11-01
atkit experiment new NAME --repo /path/to/clone --agent claude-code --agent codex
atkit ui
```

```python
import atkit

turns = atkit.read("events/")
for result in atkit.results(turns, repo="."):
    print(result.task, result.label, result.signals)
```

A host application integrates in three steps:

1. Write events as its agents work, or supply a reader for the log it already keeps.
2. Run a command, or call a function, on demand or on a schedule. The results land in one folder.
3. Show the results: open AtKit's own page, or read the result files and draw its own.

Four rules keep integration easy:

- **No setup for the first report.** With no events folder named, AtKit looks for the logs of the harnesses it has readers for.
- **A gate for CI.** `atkit check` ends with a failing exit code when a number is clearly worse, so a change to a prompt or a tool can be gated.
- **Versions.** A change that breaks a reader of any surface gets a new version of that surface.
- **Examples that run.** Every example ships with the project and runs as one of its tests. There are three: a first report from a harness's own logs, a small harness that writes events, and a host application's integration.

### 3.7 The UI

The local page lets a user run every step and see every result without a terminal. It has five pages, and each answers one question.

| Page | Question it answers | What the user can do |
| --- | --- | --- |
| Home | What needs a look now? | Analyze now, and open the worst item |
| Results | Was the agent's work kept? | Filter by days, model and repository, open a result with its four signals, and label a sample by hand to check AtKit's own labels |
| Changes | Did a change help? | Note a change, and see helped, worse or not clear with its range |
| Experiments | Which setting is better on our own cases? | Make an experiment from a repository's merged pull requests, check its cases, run and stop it, and compare its setups |
| Guard | What would this policy let through? | Test rules against real asks, and export the change record |

The Experiments page lists each experiment with its setups, how far it has got and its state. A new experiment first checks what it needs on the machine, and can copy how to build and test the repository from another experiment on it. The page then checks the experiment's cases, runs it and stops it. The work runs as its own process, the same command a person would type, so it goes on when the page is closed, and the page shows where it is when it is opened again. Its results give each setup's solved runs with their range and the cases whose runs all ended alike, each case's runs beside the pull request's own change, and, for an experiment of reviewers, the check of its judge.

Five rules hold on every page:

- The first page works with no setup.
- Every number says what it counts and the range it could lie in.
- A number that is not known is shown as not known, never as zero.
- Every command has a button that runs the same code.
- Each page ends in one decision.

The page is served to the user's own machine only. It is an optional part of the install, so a harness or a CI job that needs only the commands does not carry it.

### 3.8 The report

AtKit turns its input into a report in four steps. It reads the events, reads the repository's history, labels each ready result by the rule of Section 3.2, and then counts and compares.

A report has six parts, and it ends in a decision.

| Part | What it holds |
| --- | --- |
| Labels | The results that were kept, not kept, and not clear, with the kept share and its range |
| Setups | For each model and effort, its kept share and the minutes and dollars for each kept result |
| Changes | Each change with its number before and since, its range and its verdict |
| Leads | What costs the most agent time, the costliest first |
| Coverage | What was read and what was missing, so that a gap is never read as a zero |
| Decision | What the numbers support, and no more. Where two ranges overlap, the report asks for an experiment and names no winner |

Three of these carry most of the value. The count of results that were not kept is the first number that comes from what happened and not from the agent. The cost for each kept result puts the choice of model in money, on the user's own work. The verdict says whether a change worked, and how sure that is.

### 3.9 Two ways to use it

AtKit is taken up in two stages: it is wired in once, and its answers are then read and acted on. Two users show the range.

**A host application.** A desktop application that runs coding agents for its user wires AtKit in with three steps.

1. Its backend already keeps a log for every agent task. One small class, in the application's own language, also writes AtKit's events: a turn started, a command ended, an ask was answered, the agent reported ready with its commit.
2. Its build packs a pinned Python and AtKit, so its users install nothing.
3. One button runs `atkit report` on the events folder and `atkit ui` on a free local port, and shows the page in a tab.

The application's user then works from four places:

- **Results.** Each task the agent called ready carries its label and its four signals.
- **Leads.** A lead opens as a task brief inside the application, so acting on it is one click.
- **Changes.** When the application ships a new prompt, AtKit finds the new setup name by itself and gives its verdict once enough tasks have run.
- **CI.** A pull request that touches a prompt runs `atkit check`, and the build fails when a number is clearly worse.

**A team with its own analysis platform.** A firm, for example a quantitative trading firm, runs an internal agent service that its researchers use to write analysis code on the firm's own data platform. An engineer on that service's team wires AtKit in with three steps.

1. The service writes events to a folder on the firm's own machines, in whatever language the service is written in.
2. AtKit is installed from the firm's internal package mirror. Guard calls no model, Measure calls one only if the judge is switched on, and nothing else leaves.
3. A nightly job runs `atkit report` and `atkit check`. The results are plain JSON files.

The team does not need AtKit's page. It reads the result files in the notebooks and dashboards it already uses.

Four decisions follow from it:

- **Which model for which team.** Cases are cut from the firm's own failed results, each model runs them, and the table gives the cost for each case a model got right.
- **A new model arrives.** The same cases are run again, so the model is judged on the firm's code and not on a public benchmark.
- **Permissions.** Allow rules are replayed on last month's real asks before they are rolled out.
- **Audit.** For any change in a repository, the change record says which model and setup made it and what a person allowed.

## 4 Expected findings and the test plan

Seven findings are expected. Each is a claim until its test supports it, and a claim the test does not support is changed or removed.

The test runs on a host application whose agents write a log for every task, and on that application's own history of agent work. The application integrates AtKit through the interface of Section 3.6.

| # | Expected finding | Test | Count | Bar |
| --- | --- | --- | --- | --- |
| 1 | The kept label matches a person's judgement | A person labels 30 ready results from the application's history without seeing AtKit's label | The share that agree, among results both decide | 80% or more |
| 2 | Ready is not enough | Label every ready result in the history | The shares that were kept, not kept, and not clear | At least one ready result in ten was not kept |
| 3 | The leads point at real problems | A person checks each lead AtKit reports on the application | Confirmed leads against false alarms | Two of three confirmed, or more |
| 4 | Acting on the leads helps | Act on the five leads ranked first, then run the change check on each | Helped, worse, not clear | More helped than worse, and at least one helped |
| 5 | The first report is quick | Install on a clean machine and ask for a report on a harness's own logs | Minutes, setup files, model calls | Five minutes or less, no file, no call |
| 6 | The interface is enough | The application's integration | Places where it reaches past the four surfaces | None |
| 7 | The format is general | Run Measure on two sources: the application's events and a second harness's own logs | Analyses that run on both with no change to the format | All of Measure |

Four rules govern the test:

- **Bars first.** Each bar is fixed before its results are read.
- **Blind labels.** The 30 results of finding 1 are drawn at random with a fixed seed, half from the results AtKit calls kept and half from those it calls not kept, the other side filling in where one runs short, in a mixed order. The person labels them without seeing AtKit's label or the step of the rule that gave it. They see when a result was made, what was said around it, the lines it wrote and what became of them, and its commit. The labels are kept, so a rule can change and be scored again without labelling again.
- **Small samples said plainly.** With 30 labels, an agreement of 80% could lie anywhere from about 63% to 90%. Finding 1 gives a first number, not a final one.
- **Tuned here, checked elsewhere.** AtKit's rules were shaped on the first application's data. Findings 1 to 4 therefore show that it works where it was tuned. Findings 5 and 7 use a second source that it was not built on.

The full results of such a test are the data of the team that ran it, and they stay with that team. This paper sets out the method, so that any team can run the same test on its own work. Section 4.1 reports, as counts alone, a first check of finding 1, Section 4.2 a first experiment of Section 3.3 on public code, Section 4.3 a first run of the whole test on a host application's history, and Section 4.4 a count of finding 2 on a developer's own sessions.

### 4.1 A first check

One developer labelled 150 ready results from their own sessions with a coding agent, in five samples of 30 drawn as the rules above describe, each from tasks the samples before it did not hold. The first three shaped AtKit's rules: where AtKit and the person differed, the signals behind each result were read, and a rule that misread them was changed. The fourth was drawn after that as the test of finding 1, and its one misreading was fixed as well. The fifth was drawn only from work made after every rule of Section 3.2 was written, so no rule was shaped on it. The first 90 were labelled from the words alone, and the last 60 from the words, the lines and the commit, as the rules above describe.

| Sample | Lines alone | With the judge |
| --- | --- | --- |
| First 30 | 11 of 13 agree, 85% (67 to 100) | 12 of 13 agree, 92% (80 to 100) |
| Second 30 | 12 of 18 agree, 67% (43 to 88) | 14 of 18 agree, 78% (56 to 95) |
| First 60 | 23 of 31 agree, 74% (58 to 90) | 26 of 31 agree, 84% (71 to 97) |
| Third 30 | 16 of 23 agree, 70% (48 to 87) | 17 of 23 agree, 74% (57 to 91) |
| Fourth 30 | 28 of 30 agree, 93% (83 to 100) | 25 of 30 agree, 83% (69 to 97) |
| Fifth 30 | 30 of 30 agree, 100% (90 to 100) | Not run |

Each count is of the results that both AtKit and the person decided, with a 95% range drawn by task. On the first 60 the share with the judge is over the bar of 80%, but its range is not. The third sample was drawn as the test, and it is under the bar with the judge and without it; its misreadings were fixed after it was scored, so it shaped the rules too. On the fourth, the lines alone agree with the person on 28 of 30 results, and the whole range lies over the bar, so this sample supports finding 1. Both decided all 30. With the judge, AtKit agrees with the person on 25 of 30, 83% (69 to 97), a range that reaches under the bar. On the fifth, the lines alone agree with the person on all 30, 28 kept and 2 not kept. With every answer alike, drawing tasks again gives no range, so its range is the rule of three, and it lies over the bar: the fifth supports finding 1 on work no rule was shaped on. Its 2 not kept are the only ones among that work's 191 ready results, and 132 of the 191 could not be told, most often because the log cannot say whether a check passed after the last write (80) or none ran (27), so the sample says nothing of those. Seeing the lines and the commit, the person judged from much of what the lines read, so the two are not independent, and 60 results from one developer are two checks, not a final number.

On the first 60, the lines and the person decide 8 results differently. On 7 of them the lines see work kept that the person called not kept: a test passed after the last write, no test was weakened, the lines were left alone, and the commit was merged as it was. Only the person's words tell these apart. The eighth lost most of its lines to a change the person asked for before the commit, which the person did not count against it.

The judge read the person's words for the 54 results the lines did not call not kept and that the person wrote after. It found 4 of those 7, and it made 1 result not kept that the person called kept.

On the third sample, the lines and the person decide 7 results differently. On 6 the lines call the work not kept and the person called it kept, because most of its lines were taken out again in the same task (4) or were missing from its commit (2). Shown AtKit's reading of the lines afterwards, the person sided with it on 5 of the 6, yet 3 of the 6 were misread. On the seventh the lines call the work kept and the person called it not kept. The judge, reading the person's words after 14 results, found that one and made none of the person's kept results not kept.

The third sample showed three ways the lines were misread: lines a git command brought in from commits were taken for the work's own, a test tool named only in the text a command wrote to a file was taken for a test, and an agent's notes in its own folder were taken for work. By AtKit's rules, which handle all three, the lines alone agree with the person on 15 of 19 results of this sample, 79% (58 to 95), but this sample shaped them. Rework shows only in the lines, and these 90 were labelled from the words alone, which is why the person sees the lines and the commit as well.

On the fourth sample, the lines and the person decide 2 results differently, and both are one misreading. Claude Code records every file that changes while a command runs. While this agent's tests, lint or type check ran, another agent at work in the same folder edited other files, and AtKit took those edits for the result's own. It found the other agent's commit for them, and read the lines that commit lacks as rework. By AtKit's rules a test, a lint or a type check writes none of the work unless an option tells it to. With that, one of the 30 is no result, because its turn only ran the checks again. Of the other 29, the lines decide all 29 and agree with the person on each, but this sample shaped those rules.

The judge read the person's words after 19 results of the fourth sample and made 3 of the person's kept results not kept. In each, the person's next words asked for a further change to the same work and their message after that asked for a commit; the judge read the change as a redo (2) or a bug fix (1). It cannot reach the 2 results the lines decide differently, because it never reads a result the lines call not kept.

### 4.2 A first experiment

Claude Code and Codex, each at its own default model and effort, replayed the merged pull requests of Trino \[18\], a large open-source SQL query engine written in Java. Of 14 pull requests checked, 10 became tasks; the tests of the other 4 call code their fix adds, so they do not build before it. Each run started at the commit before its pull request, read only the issue, had no network, and stopped after 45 minutes. Each agent ran every task twice. A run solved its task when every test of the pull request passed and no existing test of the modules the pull request changed broke. One version of AtKit scored all 40 runs.

| Setup | Solved | Same result |
| --- | --- | --- |
| Claude Code | 12 of 20 runs, 60% (30 to 85) | 8 of 10 tasks |
| Codex | 12 of 20 runs, 60% (30 to 90) | 10 of 10 tasks |

Same result counts the tasks where both runs of a setup ended alike. The gap between the two setups is 0 points, with a range of −30 to +30, so it is not clear which solved more.

Both setups solved 4 tasks in every run and failed 2 in every run. Codex solved one task in both runs that Claude Code solved in neither, and Claude Code did the same on another. Claude Code's two runs ended differently on 2 tasks, so one run of each setup could have named either as better. The middle run took Claude Code 3.1 minutes and Codex 1.6. Ten tasks leave ranges this wide: telling these two setups apart needs more tasks.

### 4.3 A first run of the test

The test ran on the history of a desktop application that runs Claude Code and Codex for its user: 747 Claude Code sessions from 14 days, and 27 Codex sessions from one day. The application does not host AtKit. AtKit found the agents' folders among the application's data by itself, with no change to the application, and called no model.

| # | Count | Outcome |
| --- | --- | --- |
| 1 | No result here was decided, so no label could be compared. On a developer's own sessions, a sample of work made after the rules were written agrees with the person on all 30 by the lines alone, from 90 to 100% (Section 4.1) | Supported in Section 4.1, not run here |
| 2 | 61 ready results, all implied: 0 kept, 0 not kept, 61 not clear. On a developer's own sessions, 1.8% of 2,257 were not kept, from 1.0 to 2.8%, and 63% not clear (Section 4.4) | Cannot be told here; not supported in Section 4.4 |
| 3, 4 | AtKit builds no leads yet | Not run |
| 5 | An install from PyPI in 2 seconds, and a first report on two days of a developer's own logs in 166 seconds: 403 results, no file written, no model called | Supported |
| 6 | The application does not host AtKit, so nothing reached past the four surfaces or needed to | Not run as written |
| 7 | Measure ran on both agents' logs with no change to the format: 58 results and 101 programs and tools from Claude Code, 3 results and 19 from Codex. The application writes no events of its own | Runs on two harnesses' logs |

Two things left every result not clear. Most were code reviews, whose agents try things out in files that are not meant to be kept. For the development work, AtKit found a commit for 7 results, and its merged signal agreed with the code host on all 7: 3 merged as they were, and 4 not merged yet. Kept also needs a build or a test that passed after the last write. In 3 of the 7 none ran, in 3 a write after the last check leaves it not known, and the one that passed is not merged yet. Seven results are too few for finding 2 in any case.

### 4.4 Ready on a developer's own sessions

The test of finding 2 also ran on the developer's own sessions of Section 4.1: every ready result in four and a half months of Claude Code's and Codex's own logs, by the lines alone, 2,257 results from 787 tasks. AtKit called no model, and the run took 19 minutes.

| Label | Results | Share, by task |
| --- | --- | --- |
| Kept | 791 | 35% (32 to 39) |
| Not kept | 41 | 1.8% (1.0 to 2.8) |
| Not clear | 1,425 | 63% (60 to 67) |

The bar is one ready result in ten not kept. Of all the ready results, 1.8% were not kept, and of the 832 AtKit decided, 41 were, 4.9% (2.7 to 7.8). Both ranges lie under the bar, so this count does not support finding 2.

Nor does it show that ready is enough, because 63% of the results could not be told. Kept needs a build or a test that passed after the last write: for 613 results none ran, and for 662 the log cannot say whether one passed after the last write. So 1.8% is the least share that was not kept, not the share itself.

Three rules of Section 3.2 were shaped on these sessions: a commit whose every line the log shows written keeps the check after those lines, a check in a later turn counts up to the commit, and a commit of text documents alone needs no check. They decide 413 results that would not be clear without them, all as kept. The person labelled 8 of them, and called 7 kept and 1 not clear.

The person's labels of Section 4.1 hint at what the results that could not be told hold. 20 of them are among the 150 the person labelled, and the person called 18 kept and none not kept. Those 20 are no fair draw: the samples were drawn from results AtKit decided, under rules other than these. Of the 41 not kept, the person labelled 21, decided 16, and agreed with AtKit on 12.

## 5 Limitations

The test covers one project, and several parts of the design rest on signals that can mislead.

- **One project, one main user.** A test on one application shows that AtKit works there, not that it works everywhere.
- **Tuned where it is tested.** Most findings are measured on the data that shaped AtKit's rules.
- **The labels see the evidence.** The person who labels sees the lines and the commit that AtKit reads, so the two labels are not independent.
- **Signals are not proof.** A revert can have another cause, an edit before a merge can be taste, and the patterns that spot a weakened test depend on the language.
- **A repository is needed.** The check needs commits and a main branch. Work that is never committed has no signal from the repository.
- **Implied results are weaker.** A turn can end with a question and not a claim. Where no call names its files, AtKit can only ask whether a later message came, and in a long conversation one nearly always does.
- **What happened is not a cause.** A change check compares different tasks before and after. Only an experiment on the same cases is a fair comparison.
- **Small counts.** Few tasks give wide ranges, and AtKit then says not clear.
- **The judge is a model.** Its agreement with a person is measured on a sample only.
- **No second organisation.** That the design suits a team with private code in a rare language is a design goal. It is not tested here.

## References

1. Coratch. RunWhy. [github.com/Coratch/runwhy](https://github.com/Coratch/runwhy)
2. stillworks contributors. agentlog, version 0.8.1. 2026. [pypi.org/project/agentlog-tool](https://pypi.org/project/agentlog-tool/)
3. lanegrid. agtrace. 2026. [github.com/lanegrid/agtrace](https://github.com/lanegrid/agtrace)
4. kenn-io. agentsview, version 0.48.0. [github.com/wesm/agentsview](https://github.com/wesm/agentsview)
5. chiphuyen. sniffly. [github.com/chiphuyen/sniffly](https://github.com/chiphuyen/sniffly)
6. OpenTelemetry. Inside the LLM Call: GenAI Observability with OpenTelemetry. 2026. [opentelemetry.io/blog/2026/genai-observability](https://opentelemetry.io/blog/2026/genai-observability/)
7. M. Zhou and A. Carderera de Diego. ReviewBench: An open benchmark for AI code review. GitHub Blog, 5 October 2026. [github.blog](https://github.blog/ai-and-ml/reviewbench-an-open-benchmark-for-ai-code-review/)
8. Y. Zhang, Z. Pan, I. N. B. Yusuf, H. Ruan, R. Shariffdeen and A. Roychoudhury. Code Review Agent Benchmark. 2026. [arXiv:2603.23448](https://arxiv.org/abs/2603.23448)
9. D. Kumar. SWE-PRBench: Benchmarking AI Code Review Quality Against Pull Request Feedback. 2026. [arXiv:2603.26130](https://arxiv.org/abs/2603.26130)
10. H. Sun. RepoAgentBench, version 0.1.0. 2026. [github.com/HumphreySun98/repoagentbench](https://github.com/HumphreySun98/repoagentbench)
11. CodeProbe contributors. CodeProbe. 2026. [github.com/sjarmak/codeprobe](https://github.com/sjarmak/codeprobe)
12. Mupt AI. SelfBench. 2026. [github.com/mupt-ai/self-bench](https://github.com/mupt-ai/self-bench)
13. J. L. Lulla, S. Mohsenimofidi, M. Galster, J. M. Zhang, S. Baltes and C. Treude. On the Impact of AGENTS.md Files on the Efficiency of AI Coding Agents. 2026. [arXiv:2601.20404](https://arxiv.org/abs/2601.20404)
14. T. Gloaguen, N. Mündler-Sasahara, M. N. Müller, V. Raychev and M. Vechev. Evaluating AGENTS.md: Are Repository-Level Context Files Helpful for Coding Agents? 2026. [arXiv:2602.11988](https://arxiv.org/abs/2602.11988)
15. A. Griffiths. Measuring AGENTS.md: What Five Runs Show That One Doesn't. Agentic AI Foundation, 22 July 2026. [aaif.io](https://aaif.io/blog/measuring-agents-md-what-five-runs-show-that-one-doesn-t)
16. B. Efron. Bootstrap methods: another look at the jackknife. The Annals of Statistics, 7(1):1-26, 1979.
17. W. J. Conover. Practical Nonparametric Statistics, third edition. Wiley, 1999.
18. Trino Software Foundation. Trino: a distributed SQL query engine. [github.com/trinodb/trino](https://github.com/trinodb/trino)
