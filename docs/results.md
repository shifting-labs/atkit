# Results

What AtKit measured, and what the numbers do not say. The full data of a test stays with whoever ran it, so this page
holds counts alone.

## Two agents on Trino

Claude Code and Codex, each at its own default model and effort, worked on issues that merged pull requests of
[Trino](https://github.com/trinodb/trino) had already fixed. Trino is a large open-source SQL query engine written in
Java.

| Setup | Solved | Range | Same result both times | Middle run |
| --- | --- | --- | --- | --- |
| Claude Code | 12 of 20 runs, 60% | 30 to 85% | 8 of 10 tasks | 3.1 minutes |
| Codex | 12 of 20 runs, 60% | 30 to 90% | 10 of 10 tasks | 1.6 minutes |

**The gap is 0 points, from −30 to +30, so it is not clear which solved more.**

- **The tasks:** 14 pull requests were checked, and 10 became tasks. The tests of the other 4 call code that their fix
  adds, so they do not build before it.
- **The runs:** each agent ran every task twice, without the network, for 45 minutes at most. One version of AtKit
  scored all 40 runs.
- **Where they agree:** both solved 4 tasks in every run, and failed 2 in every run.
- **Where they differ:** each solved one task in both of its runs that the other solved in neither.
- **Why one run is not enough:** Claude Code's two runs ended differently on 2 tasks, so one run of each agent could
  have named either as better.

Ten tasks leave ranges this wide. Telling these two setups apart needs more of them.

## The kept label (experimental)

[`atkit report`](measure.md) labels each piece of work an agent called ready as kept, not kept or not clear. It was
tested on one developer's own sessions with Claude Code and Codex.

**Where it decides, it matches the developer.** They labelled results without seeing AtKit's label, and saw the lines and
the commit that AtKit reads:

| Results drawn | The lines alone agree | With the judge |
| --- | --- | --- |
| 30, as a test | 28 of 30, 93% (83 to 100) | 25 of 30, 83% (69 to 97) |
| 30, from work made after the rules were written | 30 of 30, 100% (90 to 100) | Not run |

Another 90 labelled results shaped the rules, so they are not counted here. The second draw holds only 2 results that
were not kept, because that work had no more of them.

**For most work it cannot tell.** The lines alone gave 2,257 results from 787 tasks these labels:

| Label | Results | Share |
| --- | --- | --- |
| Kept | 791 | 35% (32 to 39) |
| Not kept | 41 | 1.8% (1.0 to 2.8) |
| Not clear | 1,425 | 63% (60 to 67) |

Of those not clear, no build or test ran behind 613, and for 662 the log cannot say whether one passed after the last
change.

**It does not find bugs.** Kept says that the lines stayed, and not that they were right. The developer later reported 27
bugs in the app these agents worked on. Of the work that most likely caused them, going by the history of the lines, 16
had no result, 8 were not clear, 2 were kept, and 1 was not kept for another reason. So use the label to find work that
was thrown away, and not to judge how good the work was.

**On an application's own history it decided nothing.** A desktop application that runs both agents for its user had 747
sessions of Claude Code and 27 of Codex. They gave 61 results, all not clear. Most were code reviews, whose agents try
things out in files that are not meant to be kept.

**A first report is quick.** Installing AtKit took 2 seconds, and a report on two days of a developer's own logs 166
seconds, for 403 results. It called no model.

## What these numbers do not say

- They come from one public repository, one developer and one application. How AtKit does elsewhere is not known.
- The developer saw the lines and the commit that AtKit reads, so their labels and AtKit's are not independent.
- Nobody has confirmed which work caused each of the 27 bugs.
- [`atkit check`](check.md) and [`atkit guard`](guard.md) have no results yet.
