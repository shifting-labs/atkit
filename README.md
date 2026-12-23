# AtKit

**Compare coding agents on your own merged pull requests.**

Is a new model better on your code? Is more effort worth the wait? Public benchmarks answer for other people's code.
AtKit answers with work your repository has already finished: each setup gets the issue that a merged pull request
fixed, and that pull request's own tests say whether the setup fixed it too.

![Each setup gets the issue of a merged pull request and the code from before its fix. The pull request's own tests score every run, and a table says which setup solved more, or that it is not clear.](https://raw.githubusercontent.com/shifting-labs/atkit/main/docs/design.svg)

## What you get

Claude Code and Codex, each at its own default model and effort, ran twice on each of 10 merged pull requests of
[Trino](https://github.com/trinodb/trino), a large SQL query engine written in Java:

| Setup | Solved | Range | Same result both times | Middle run |
| --- | --- | --- | --- | --- |
| Claude Code | 12 of 20 runs, 60% | 30 to 85% | 8 of 10 tasks | 3.1 minutes |
| Codex | 12 of 20 runs, 60% | 30 to 90% | 10 of 10 tasks | 1.6 minutes |

The gap is 0 points and could lie anywhere from −30 to +30, so AtKit says it is not clear which solved more. It names
the better setup only when the whole range is on one side.
[See the results in full](https://github.com/shifting-labs/atkit/blob/main/docs/results.md).

## Try it

You need Python 3.11 or newer, Git, GitHub's `gh` signed in, Claude Code or Codex signed in, and the tools that build
your repository. AtKit's tests run on Linux and macOS, and have not run on Windows.

```sh
pip install agent-test-kit
atkit experiment new demo --repo /path/to/clone \
  --agent claude-code@high --agent codex --runs 2
atkit experiment check demo      # find what can be tested, with no agent
atkit experiment run demo        # run every setup, and score each run
atkit experiment results demo    # print the table
```

Install `agent-test-kit` and not `atkit`, which is another project on PyPI.

- **A setup** is an agent with its model and effort: `claude-code@high`, `codex=MODEL@xhigh` or plain `codex`.
- **Two runs of each** show how often a setup repeats its own result. One run can name the wrong one.
- **It spends your tokens and your time.** The agents run with your own sign-ins. On a large repository plan for hours,
  since every run is scored with all the tests of the modules the pull request changed.
- **A page instead of commands:** `atkit ui` makes, runs and shows experiments in your browser, on your own machine.

[The guide](https://github.com/shifting-labs/atkit/blob/main/docs/experiments.md) has every option, how a run is
scored, and the known limits.

## What makes it fair

- **The same start.** Each run begins in a fresh copy at the commit before the pull request. It gets the issue, and no
  network.
- **Real tests.** A pull request becomes a task only when one of its tests fails before the fix and passes after it. A
  run solves the task when the pull request's tests pass and no other existing test breaks.
- **Honest numbers.** Every share comes with the range it could lie in, and "not clear" is a valid answer.
- **A record of each run.** It holds the agent's version, the model it says it used, and the instruction files it found
  in the repository.

## Compare code reviewers

With `--kind review`, an experiment compares reviewers instead. Each reviews the code people first commented on in a
merged pull request, and a judge counts how many of their points it raised. A reviewer is a setup, or a command of your
own that writes its review in the shape GitHub takes.
[How it works](https://github.com/shifting-labs/atkit/blob/main/docs/experiments.md#review-experiments).

## Experimental

Three more commands read the logs that Claude Code and Codex already keep on your machine. They run and they are tested,
but none of them has yet proved useful for a decision, so take their answers as a guide.

| Command | What it does | What to know |
| --- | --- | --- |
| [`atkit report`](https://github.com/shifting-labs/atkit/blob/main/docs/measure.md) | Says which of your agents' work was kept, and how often each program ran and failed | It cannot tell for most results, and [kept does not mean free of bugs](https://github.com/shifting-labs/atkit/blob/main/docs/results.md#the-kept-label-experimental) |
| [`atkit check`](https://github.com/shifting-labs/atkit/blob/main/docs/check.md) | Compares your agents' work before and after a change | Its verdicts have not been checked against a change whose effect is known |
| [`atkit guard`](https://github.com/shifting-labs/atkit/blob/main/docs/guard.md) | Replays a permission policy on the commands your agents ran | It has not been tried on a real policy yet |

They call no model and send nothing from your machine, unless you switch on the report's judge. An agent service can
[write events of its own](https://github.com/shifting-labs/atkit/blob/main/docs/integrate.md) for them.

## License

AtKit is released under the [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0).
