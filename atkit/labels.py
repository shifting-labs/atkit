"""A check of AtKit's own labels against a person's. A host asks for a sample of results, shows each one to a person
in a screen of its own without AtKit's label, and hands the person's labels back to learn how often the two agree.
AtKit asks no question itself and keeps no answer: where the answers are kept is the host's business. A host keeps each
one under the result's `key`, so a rule can change and be scored again without labelling again."""

from collections import Counter, defaultdict
import random

from atkit.heldup import ranged

SIZE, SEED = 30, 1  # a fixed seed, so the same results always give the same sample
DECIDED = ("held up", "did not hold up")
GIVEN = (*DECIDED, "not clear")  # what a person may answer


def sample(results, size=SIZE, seed=SEED):
    """The results for a person to label: half from those AtKit calls held up and half from those it says did not, in
    a mixed order, so the person cannot tell AtKit's label from where a result stands. A side with too few is made up
    from the other. Results AtKit could not decide are left out: there is no label of its own to check. A host shows
    a result without its label, its signals and its commit."""
    rng = random.Random(seed)
    sides = [sorted((one for one in results if one.label == name), key=lambda one: one.key) for name in DECIDED]
    for side in sides:
        rng.shuffle(side)
    half = size // 2
    rest = sides[0][half:] + sides[1][half:]
    rng.shuffle(rest)
    picked = sides[0][:half] + sides[1][:half]
    picked += rest[:size - len(picked)]
    rng.shuffle(picked)
    return picked


def agreement(results, given):
    """AtKit's labels against a person's, `given` as {a result's key: the person's label}. Returns (share, low, high,
    pairs): the share in percent of the results both decided on which the two agree, with its range drawn by task as
    `share` draws it, and a count for each (AtKit's label, the person's label). A label given to a result that is not
    among those read is counted under "gone". ValueError for a label that is none of the three."""
    by_key = {one.key: one for one in results}
    pairs, tasks = Counter(), defaultdict(lambda: [0, 0])
    for key, theirs in given.items():
        if theirs not in GIVEN:
            raise ValueError(f"{theirs!r} is not a label: give one of {', '.join(GIVEN)}")
        one = by_key.get(key)
        pairs[(one.label if one else "gone", theirs)] += 1
        if one and one.label in DECIDED and theirs in DECIDED:
            tasks[one.task][0] += one.label == theirs
            tasks[one.task][1] += 1
    return (*ranged(list(tasks.values())), pairs)
