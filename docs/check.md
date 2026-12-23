# Did a change help?

`atkit check` compares your agents' work before a change with their work since, and says for each of five numbers
whether the change helped, made it worse, or is not clear.

**Experimental.** Its verdicts have not been checked against a change whose effect is known. To compare two setups on
the same work, [run an experiment](experiments.md) instead.

```sh
atkit check                       # each change the agents' logs show
atkit check --since 2026-11-01    # a change of your own, made on that day
```

## What counts as a change

A new model, a new effort, a new setup name or a new version of the harness, found where its value is first seen in
the logs. A value seen from the first day read is no change. With `--since`, the change is one you made yourself on
that day, such as new instructions or a new tool.

## The numbers

| Number | Better when |
| --- | --- |
| Kept share: the results kept, of those kept or not kept | higher |
| Turns completed: the turns that ended by themselves | higher |
| Messages per task: the times a person wrote to the agent | lower |
| Calls that failed | lower |
| Tokens per kept result | lower |

## Like with like

The tasks before and after a change are different tasks, often run with different models. Each side is built from the
groups that appear on both: each model and effort with three tasks or more on each side, weighted by its turns. A week
that ran more turns on a slower model is then not read as the agent getting slower. For a change of model or effort,
the groups leave that out, since otherwise no group could be on both sides.

A change found in the logs is compared only in the work of the agent that showed it, so a new version of one agent is
not read in another agent's work. A change on a day you name is compared in all of it. A change that has no group on
both sides is listed in one line at the end.

Each difference comes with a 95% range, drawn from the tasks of each group again with replacement, 2,000 times with a
fixed seed. A change helped or made a number worse only when the whole range lies on one side of zero. Otherwise it
is not clear.

## In CI

`atkit check` ends with exit code 1 when a number is clearly worse, so a change to a prompt or a tool can be gated:

```sh
atkit check events --since 2026-11-01 --repo .
```

Name the day with `--since` there, so that the job judges your change and not an older one. Chance alone calls about
one number in forty worse, so take a single flag as a lead, and the same flag in the next check as a finding.
