# Compare agents on your merged pull requests

An experiment gives coding agents work your repository has already finished. Each task is a pull request that was
merged and that names the issue it fixed. The agent starts where that pull request started, reads only the issue,
and works without the network. AtKit then runs the pull request's own tests on what the agent wrote.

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
a Mac sleeps when its lid is closed.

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
it there where it is wrong.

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

Where an experiment's runs were scored by different versions of AtKit, whose rules may differ, `results` says so.
`rescore` then scores each of those runs again from the change it saved, under the AtKit that runs it, with no agent
and no tokens. It builds each task again at its start, and keeps the task's check and how its existing tests fared
there.

## Known limits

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
