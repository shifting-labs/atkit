# AtKit

**Test coding agents on the work they really did.**

AtKit is an open source agent test kit that any agent service and any team can use. Public benchmarks test agents on
other people's code. AtKit tests them on your own work, in three parts:

| Part | It answers | Status |
| --- | --- | --- |
| **Measure** | Was the agents' work kept? Is it moving or stuck? Where do time and money go? | First version |
| **Improve** | Did a new model, prompt or tool help? Which setup is best on your own cases? | First version |
| **Guard** | What would a permission rule let through? Which setup made each change? | Planned |

**[Read the paper](https://github.com/shifting-labs/atkit/blob/main/docs/paper.md)** for the whole design and how it
will be tested. It is a draft.

## The design

![One event format feeds Measure, Improve and Guard. Results not kept return to Improve as cases, and each part ends in a decision.](https://raw.githubusercontent.com/shifting-labs/atkit/main/docs/design.svg)

- **Real work:** every number comes from work your agents did, or from a test case made from it.
- **Private:** Measure and Guard call no model. Improve calls one only where you choose.
- **Honest:** shares and comparisons come with the range they could lie in, and "not clear" is a valid answer.

## What works today

The first version of Measure reads your agents' work and your Git history, and reports:

- **Results:** whether the work your agents called ready was kept, not kept, or is not clear yet.
- **Progress:** which work is moving, stuck or done.
- **Calls:** how often each program and tool ran and failed, and how long it took.

It all runs on your machine. Time and cost for each kept result, and a list of what needs attention, are planned. The
labels have not been checked against people's own judgement yet, so use them as a guide and not as proof.

The first version of Improve compares agents on your repository's merged pull requests. Each agent starts where a pull
request started, reads the issue it fixed, and works without the network. The pull request's own tests then say
whether the agent fixed it:

```sh
atkit experiment new NAME --repo /path/to/clone --agent claude-code@high --agent codex --runs 2
atkit experiment run NAME
atkit experiment results NAME
```

Each `--agent` is a setup: an agent with its model and effort. With two runs of each, the results say how often a setup
repeats its own result, and name the better setup only when the gap is wider than chance.

With `--kind review`, an experiment compares code reviewers instead: each reviews the code people first commented on in
a merged pull request, and a judge counts the people's points it raised and the comments the author's later changes
back. A reviewer is a setup, or a command of your own that writes its review in the shape GitHub takes.

`atkit ui` opens the same experiments on a page in your browser: make one, check its tasks, run it, stop it and read
its results there, without the terminal. Its work goes on when the page is closed.

`atkit check` says whether a change helped: a new model, effort, setup or harness version, or a day you name. It
compares the work before with the work since, like with like, and ends with a failing exit code when a number is
clearly worse, so a CI job can gate a change.

The first version of Guard replays a permission policy on the commands your agents ran: `atkit guard` says how many of
their command lines the policy would have let through, and which of those write outside the workspace, use the
network, delete, or run another command. It also keeps a record of what made each result: the model, the harness's
version and what you allowed on the way.

## Try it

AtKit needs Python 3.11 or newer, and Git. Its tests run on Linux and macOS, and have not run on Windows.

```sh
pip install agent-test-kit
atkit report --days 2    # your own Claude Code and Codex sessions
```

Install `agent-test-kit` and not `atkit`, which is another project on PyPI. For an example with made-up events, run
`atkit report examples/events` from a copy of [the source](https://github.com/shifting-labs/atkit).

## Add it to your agent service

1. Write events as your agents work.
2. Run `atkit report events --out report`.
3. Show the JSON results in your own pages.

## Guides

- [How Measure works](https://github.com/shifting-labs/atkit/blob/main/docs/measure.md)
- [Compare agents on your merged pull requests](https://github.com/shifting-labs/atkit/blob/main/docs/experiments.md)
- [Did a change help?](https://github.com/shifting-labs/atkit/blob/main/docs/check.md)
- [Replay a permission policy](https://github.com/shifting-labs/atkit/blob/main/docs/guard.md)
- [Add AtKit to your agent service](https://github.com/shifting-labs/atkit/blob/main/docs/integrate.md), with the
  event format

AtKit is released under the [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0).
