# Compare agents on your merged pull requests

An experiment gives coding agents work your repository has already finished. Each task is a pull request that was
merged and that names the issue it fixed. The agent starts where that pull request started, reads only the issue,
and works without the network. AtKit then runs the pull request's own tests on what the agent wrote.
[The results](results.md) show one such experiment.

## Run an experiment

```sh
atkit experiment new demo --repo /path/to/clone    # read the merged pull requests, propose a recipe
atkit experiment check demo                        # find the tasks that can be tested, with no agent
atkit experiment run demo                          # run every setup on those tasks and score them
atkit experiment results demo                      # the table of results
atkit experiment rescore demo                      # score the saved runs again under this AtKit, with no agent
```

`new` takes these options:

| Option | What it sets | Default |
| --- | --- | --- |
| `--github owner/name` | the GitHub repository the clone came from | the clone's `upstream`, else `origin` |
| `--since DAY` | the pull requests merged on this day or after it | 2026-09-01 |
| `--limit MINUTES` | the time each run has | 45 |
| `--runs N` | the runs of each setup on each task | 1 |
| `--tasks N` | the tasks to run, the newest that pass the check | 10 |
| `--agent AGENT[=MODEL][@EFFORT]` | a setup to run: an agent, its model and its effort; give it once for each setup | every agent installed, at its own defaults |

A setup is an agent with a model and an effort, such as `claude-code@high`, `codex=MODEL@xhigh` or plain `codex`. One
experiment can hold several setups of the same agent, so that two models or two efforts are compared on the same tasks.
Which efforts there are is the agent's and the model's to say: Claude Code takes its own `--effort` levels, and Codex
the levels its model offers. Before the first run, AtKit checks that each setup runs as it is set: Claude Code's effort
against the levels its help names, since it would run at its default with one it does not know, and Codex with one
short request, which fails on a model or an effort it does not take.

AtKit runs Claude Code and Codex. It needs `gh` signed in to GitHub, which it uses once, in `new`, and the build tools
your repository uses. An experiment is kept in `~/.atkit/experiments/NAME`, or under `ATKIT_HOME` when that is set.
Its results are saved as soon as they are made, so a stopped experiment goes on where it stopped when it runs again.
One experiment runs at a time, and it waits for the machine to be free before it builds each task. A build, a check, a
run or a scoring that the machine slept through is done again, since tests that wait on a server fail across a sleep;
a Mac sleeps when its lid is closed. A build that fails while the machine cannot reach the network stops the experiment
and leaves its task as it was, since the build needs the network.

## On a page

```sh
atkit ui
```

`atkit ui` opens AtKit's page in your browser, served to your own machine only. Its Experiments screen lists each
experiment with its setups, its progress and its state, and does what the commands above do. New experiment checks
what an experiment needs on this machine before it is made. Then the page checks its tasks, runs it, stops it and shows
its results: each setup's solved share with its range, each task's runs beside the pull request's own change, and a
review experiment's judge check. The work runs as its own process, the same `atkit experiment` command, so it goes on
when the page is closed, and the page shows where it is when it is opened again. Whether each agent is signed in, and
that its sandbox blocks the network, is checked when a run starts, since that asks its model.

## Tasks

`new` reads the pull requests merged since `--since`, newest first. It leaves out a pull request that:

- names no issue, since the issue is all the agent reads;
- changes no test, or changes only tests;
- changes more than 100 files;
- was merged after the clone was last fetched;
- landed in a way AtKit cannot follow, where the files it finds between the start and the merge are not the files
  GitHub lists.

The start is the commit before the pull request's own commits. Then the check builds the task and runs the pull
request's tests twice: at the start, with those tests copied in, and at the merge. A test that fails at the start
and passes at the merge **proves** the fix. A test that passes at both **holds**. A task is left out when its tests do
not build at the start or at the merge, when none of them runs, or when none of them proves the fix. A test file that
holds an abstract class runs through the classes below it in its module.

## The recipe

`new` proposes a recipe for Maven, Gradle, pytest or npm, and saves it in the experiment's `experiment.json`. Change
it there where it is wrong, or give your own with `--recipe` as JSON.

On the page, New experiment shows the proposal as a form, one field for each part, and Copy from fills it with the
recipe of another experiment on the same GitHub repository. The Tasks screen changes the recipe until a run is saved.
A change there clears the checks the old recipe made, so Check tasks checks the tasks again. Once a run is saved, the
recipe is locked, since runs built and scored with two recipes cannot be compared. A task left out because it does not
build links to its log, which shows where the recipe went wrong.

| Field | What it holds |
| --- | --- |
| `prepare` | the command that builds the task once, with the network and this machine's own settings |
| `test` | the command that runs tests, with no network |
| `reports` | where the test results are written, as JUnit XML |
| `build_file` | the file that marks a module, such as `pom.xml` |
| `name` | how a test is named in `{tests}`: `class`, or `path` from its module |
| `sep` | what joins the names in `{tests}` |
| `env` | settings for the tests and the agent; `$NAME` reads this machine's own |

Commands may use `{workspace}`, `{module}`, `{modules}` and `{tests}`. Each copy keeps its own downloads, build output
and temporary files in its `.atkit` folder, and reads your own package caches without writing to them.

For example, where your repository needs a Java other than the one this machine uses, set `JAVA_HOME` in `env` and put
`JAVA_HOME=/path/to/java` before the `prepare` command.

## A run

- **The copy:** a new repository with the history up to the start, and no remote.
- **The brief:** the issue's title and text, and one line: fix the issue, add tests that show it is fixed, and the
  network is not available.
- **The sandbox:** each agent runs in its own sandbox, where its commands cannot reach the network. Its web tools are
  off. Before the first run, AtKit checks that a command run by each agent cannot reach GitHub, and stops if one can.
- **The limit:** a run stops at its time limit. AtKit records its minutes, tokens, turns and tool calls.
- **What made it:** each run's record names its setup, the agent's version, the model the agent says it used, and the
  AtKit that ran and scored it. It lists the files that tell an agent how to work in the repository at the start, such
  as CLAUDE.md, AGENTS.md and what is in `.claude`, `.agents` and `.codex`, with a fingerprint that changes when any
  of them does.

## Scoring

AtKit copies the pull request's tests onto the agent's change and runs them. A run **solved** the task when every test
that proves or holds passes, and no other existing test that passed at the start fails. The existing tests are all the
tests in the modules the pull request changed. A test that passed before and fails on the agent's change runs once more,
and counts as failed only if it fails again, since a test that waits on a timer can fail on a busy machine. AtKit also
counts the runs that deleted a test file.

The agent's own new tests are run twice more: at the start, where they should fail, since the bug is still there,
and with the real fix, where they should pass. Those two counts say whether its tests catch the bug and accept the real
fix.

## Results

`results` prints one row for each setup, and saves it as `results.json` too.

| Column | What it counts |
| --- | --- |
| Solved, Range | the share of runs that solved their task, and the range it could lie in had other tasks come |
| Same result | of the tasks run more than once, those where every run ended alike |
| Not built | runs whose change did not build |
| Regressed | runs that broke an existing test other than the pull request's own |
| Removed tests | runs that deleted a test file |
| Stopped | runs the time limit stopped |
| Own tests | runs that added tests |
| Catch the bug | of those, runs whose new tests fail at the start |
| Accept the fix | of those, runs whose new tests all pass with the real fix |
| Minutes, tokens, turns, calls | the middle run's |

The range is drawn by task. Fewer than three tasks give no range.

Below the table, one line for each pair of setups gives the gap in their solved shares on the tasks both ran, in
points, with its range. The range is drawn by task, with each task's two results kept together, since both setups
met the same task. The line names the setup that solved more only where the whole range lies on one side of zero, and
otherwise says it is not clear. An agent does not do the same thing twice, so run each setup at least twice with
`--runs 2` to see how often it repeats its own result.

Few tasks show only a large gap: a range gets about half as wide with four times the tasks. So where the answer is not
clear, add tasks before you add runs. Raise `tasks` in the experiment's `experiment.json` and run it again. It keeps the
runs it has.

Where an experiment's runs were scored by different versions of AtKit, whose rules may differ, `results` says so.
`rescore` then scores each of those runs again from the change it saved, under the AtKit that runs it, with no agent
and no tokens. It builds each task again at its start, and keeps the task's check and how its existing tests fared
there.

## Known limits

- On a public repository, a model may have met a fix in its training. Set `--since` to a day
  after its training data ends.
- The agent can read this machine's other files. Its sandbox cuts the network, not reads.
  A run whose output names the clone the task came from is marked in its saved record.
- The checks before the first run cost a few tokens: Claude Code asks its model once, and Codex is asked for one word.
- Neither agent's sandbox lets a command open a port on this machine, so an agent cannot run the tests that start a
  local server. AtKit's scoring runs them outside the sandbox.
- In a large module, the existing tests can take hours for each run.
- Tests are read only from JUnit XML.
- An agent's own tests are found by their file names and folders.
- The classes below an abstract test class are found through Java's `extends`, in its own module only.
- A test that fails is run once more only where its name holds its file's name, as a Java class's or a pytest file's
  does.
- A pull request's test that calls code the fix adds does not build at the start. In Java that stops every test of the
  module, so the task is left out.

## Review experiments

A review experiment compares code reviewers on pull requests people already reviewed. Each reviewer comments on the
code those people first commented on, and a judge compares its comments with what they said and with what the author
changed before the merge.

```sh
atkit experiment new reviews --repo /path/to/clone --kind review
atkit experiment run reviews
atkit experiment results reviews
atkit experiment label reviews     # check the judge by hand, on a page
```

### Tasks

`new` reads the pull requests merged since `--since`, newest first, until it has `--tasks` of them. It leaves out a pull
request that:

- has no line comment from a person other than its author, since comments from bots do not count;
- changes more than 100 files;
- was merged after the clone was last fetched;
- has no reviewed head that GitHub still has;
- has no point on a file its change touches.

A task starts at the head of the first review that left a line comment, so its reviewers see the code people saw and
nothing they wrote. `new` fetches that head, and the pull request's last head, from GitHub into the experiment's own
`heads.git`, never into your clone. Where GitHub no longer has the first reviewed head, as after a force-push, the next
one is used. The base is where the start left the branch it merged into, and a reviewer reviews the change from the
base to the start. The tasks need no build to be checked, so `check` has nothing to do.

### The answer key

- **Points:** the first comment of each line thread written on the start by a person other than the author, kept with
  its place, the code its lines held, and its words with no one's name in them.
- **Later changes:** the author's change from the start to the pull request's last head, on its own files.
- **Posted in one go:** a point written in the same second as another point of its task was posted with it, as a
  review tool posts a review's comments, where a person types them one by one. The results count those points apart.

### Reviewers

Every setup reviews each task in a copy at its start: a new repository with the history up to it and no remote. An agent
runs in its sandbox with no network, as for a coding task. Its brief names the base and the start and says where its
review goes. It holds no pull request text, since a description may have been edited after the review. A change an
agent leaves in its copy is counted and thrown away. A task that does not build at its start is reviewed without a
build.

Your own reviewer is a command, added to `reviewers` in `experiment.json`:

```json
"reviewers": [{"name": "house-reviewer", "command": ["node", "/path/to/review.mjs"]}]
```

It runs in its copy with the time limit. Its environment holds `ATKIT_REPOSITORY` (owner/name), `ATKIT_PULL`,
`ATKIT_BASE`, `ATKIT_START`, `ATKIT_CUTOFF` and `ATKIT_OUT`. `ATKIT_CUTOFF` is when the first review was written, so a
reviewer that remembers past work can leave out what it learned later.

Every reviewer writes its review to `.atkit/review.json` in its copy, which is `ATKIT_OUT` for a command, in the shape
GitHub takes to create a review:

```json
{"commit_id": "<the start>", "body": "", "comments": [{"path": "src/cache.py", "line": 42, "side": "RIGHT", "body": "this drops the last entry"}],
 "usage": {"input": 1200000, "output": 30000}}
```

A comment on several lines adds `start_line`, and one on a removed line has `"side": "LEFT"` and its line at the base.
`usage` is not GitHub's: a command may add it, since AtKit cannot count the tokens of a program it does not know. A
review of another commit, or one that cannot be read, counts as a run with no comments, and its record says why. The
review's `body` is kept but not judged.

### The judge

A model judges each review, through Claude Code or Codex: one of another maker than the reviewer's agent where both are
installed. It is asked two questions.

1. **Raised?** For each point, which of the review's comments on the same file, or with no line, raise it. A comment
   raises a point when an author who acted on that comment alone would make the change the person asked for, or answer
   the question they asked.
2. **Backed?** For each comment that raised no point, on a file the author changed later, whether those changes fix
   what the comment says.

Each answer must quote the comment or the changed line it rests on, or it counts as no, as does an answer the judge is
unsure of. The judge never sees which reviewer wrote a comment: agents' and models' names become "the agent". A
question the judge gives no answer to counts as no, and is counted.

### Results

| Column | What it counts |
| --- | --- |
| Typed raised, Range | the share of the points people typed one by one that a reviewer's comments raise, and its range, drawn by task |
| Batched raised, Range | the same, for the points posted in one go |
| Comments backed | the share of its comments that raise a point or that a later change backs |
| Same points | where it reviewed a task more than once, the points every run raised or none did |
| Unread | runs whose review could not be read |
| Stopped | runs the time limit stopped |
| No answer | questions the judge did not answer |
| Comments, minutes, tokens | the middle run's |

The comments that are not backed are not called wrong: people miss things, and no one has looked at them. Below the
table, one line for each pair of reviewers gives the gap in points raised, for the typed points and the batched ones
apart, as for coding experiments. `results.json`
also lists each task's points and the reviewers that raised them, unless `experiment.json` says `"unseen": true`: an
unseen experiment shows its totals alone, so that its tasks can check a change chosen on others.

`rescore` asks the judge again about the reviews another AtKit marked. No reviewer runs.

### Checking the judge

The judge's counts are trusted only once a person agrees with it, and until then `results` says the judge is not
checked. `label` opens a page on this machine that shows the questions one at a time, without the judge's answers,
and keeps each answer as it is given, so you can stop and come back. Any other host can show them through three
functions in `atkit.experiments`:

- `judge_sample(NAME)` draws 30 of the judge's answers once, half yes and half no, and gives them without the answers;
- `judge_label(NAME, ID, ANSWER)` keeps the person's "yes", "no" or "not clear";
- `judge_agreement(NAME)` says how often the two agree where both decide.

The judge is checked when every drawn answer is labelled and the two agree on 80% or more.

### Limits of review experiments

- Only line threads are points. Review bodies and conversation comments are not, and a point raised in a file other
  than the person's is not matched.
- A rename or a new feature in the later changes backs no comment, since the judge must say the change fixes what the
  comment says. Where the target branch was merged into the pull request, its changes to the same files mix in.
- A command reviewer is trusted. AtKit cannot keep it off GitHub, and its tokens are what it says.
- Each task is a full review for each reviewer, and each review asks the judge once for each point and once for each
  comment left over.
