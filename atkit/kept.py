"""Was a result kept? Four signals read from the events and the repository's history, and one rule that turns them
into a label. A signal is a sign for a person to read and not proof, so each is kept beside the label."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from functools import lru_cache
import hashlib
from itertools import groupby
from pathlib import Path
import random
import re
import subprocess

# ponytail: a list of names, for a harness that does not say. One that knows marks a call_start with "check": true or false.
CHECKS = frozenset({"pytest", "tox", "nox", "unittest", "mvn", "mvnw", "gradle", "gradlew", "npm", "pnpm", "yarn", "make", "cargo", "go", "dotnet", "ctest", "bazel"})
# ponytail: test files and their assertions are found by pattern. Make these settings when a repository needs its own.
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|(_test|\.test|\.spec|Tests?)\.\w+$")
ASSERTS = re.compile(r"\bassert|\bexpect\(|\bshould\b")
SKIPS = re.compile(r"@(pytest\.mark\.)?(skip|xfail)|@Disabled|@Ignore|\.skip\(|\bxit\(|\bt\.Skip\(")
DRAWS, SEED = 2000, 1  # a fixed seed, so the same results always give the same range
GOOD = {"check": "passed", "tests": "not weakened", "merged": "merged as it was"}  # with its lines left alone, these make a result kept
WINDOW = timedelta(days=7)  # how long after a result a commit of its files still counts as its commit
# The share of a result's lines that has to be gone for it to count as reworked or rewritten. A fraction and not a
# float, so that exactly a third is a third.
REWORKED = Fraction(1, 3)
MIN = 8  # a line shorter than this, once stripped, is too common to follow: a lone brace, an else
LOOK = 10  # how many later commits of a result's files are looked at for the one that holds its lines


@dataclass(frozen=True)
class Result:
    """One result the agent called ready, with its signals and its label. Four signals make the label: `check`, `tests`,
    `again` and `merged`. `follow_up` is read only where no call names its lines or its files."""

    task: str
    turn: int
    at: datetime
    commit: str | None
    signals: dict
    label: str
    implied: bool = False  # the agent made no claim: its turn ended after it had changed files
    found: bool = False  # the commit was not logged: it is the first later commit that touches the result's files
    # What a person needs to know a result again when they label it by hand. Both stay on the machine: no report prints
    # them, and they are written nowhere.
    files: tuple = ()  # the files the result wrote, as its calls named them
    repo: str | None = None  # the root of the repository it was made in

    @property
    def key(self):
        """A name for the result that stays the same from one reading of the events to the next: its task and its
        time. A host keeps a person's own label of the result under it."""
        return f"{self.task}|{self.at.isoformat()}"


def label(signals):
    """The rule: a strong bad sign decides first, then all four good signs, and every other result is not clear."""
    if signals["merged"] in ("reverted", "reworked") or signals["again"] == "rewritten" or signals["check"] == "failed":
        return "not kept"
    # Was the result's work left alone? Where no call names its lines or files, the only sign is whether the person
    # wrote again.
    untouched = signals["again"] == "left alone" or (signals["again"] == "not known" and signals["follow_up"] == "none")
    if untouched and all(signals[name] == good for name, good in GOOD.items()):
        return "kept"
    return "not clear"


def short(text):
    """The first ten hexadecimal digits of a text's SHA-1. It names the text and protects nothing."""
    return hashlib.sha1(text.encode(errors="replace"), usedforsecurity=False).hexdigest()[:10]


def fingerprint(line):
    """A short name for a line's text, the same however the line is indented: enough to tell whether the line is still
    there, and not enough to read it. None for a line too short to tell apart. A harness in another language makes the
    same fingerprints, so what is taken off a line's ends is spelled out here and not left to Python's own idea."""
    text = line.strip(" \t\r\n\v\f")
    return short(text) if len(text) >= MIN else None


def prints(text):
    """The fingerprints of the lines of a text that are long enough to follow. A line ends at a line feed alone."""
    return {fingerprint(line) for line in text.split("\n")} - {None}


def is_check(start):
    """Whether a call is a build or a test. A harness that says so, either way, is believed; where it says nothing,
    the program's name decides."""
    return bool(start["check"]) if start.get("check") is not None else start.get("name") in CHECKS


def check(events, result, counts=None):
    """Checked at the end: did a build or a test pass after the last call that could write? Where a call that may have
    written comes after the last check, nobody knows whether the check saw the work as it was left.
    `events` are those of the result's task. `counts` says of a file whether it is part of the work: a call that names
    its files and wrote none of the work, only a note beside it, is not the last write."""
    earlier = [event for event in events if event["at"] <= result["at"]]
    ends = {event["id"]: event for event in earlier if event["kind"] == "call_end"}
    calls = [(start, ends[start["id"]]) for start in earlier if start["kind"] == "call_start" and start["id"] in ends]
    # A test run writes caches of its own, so only the other calls say when the work was last written.
    work = [(start, end) for start, end in calls if not is_check(start)]
    if work and all(end.get("wrote") is None for _, end in work):
        return "not known"  # no call says whether it wrote, so the last write cannot be placed
    writes = [end["at"] for _, end in work if end.get("wrote") and (counts is None or not end.get("files") or any(map(counts, end["files"])))]
    # Where nothing says whether a call wrote, a command or a subagent may have. A tool did not: the ones that write say so.
    unsure = [end["at"] for start, end in work if end.get("wrote") is None and start.get("type") != "tool"]
    checks = [(start, end) for start, end in calls if is_check(start) and (not writes or start["at"] >= max(writes))]
    if not checks:
        return "none ran"
    start, end = max(checks, key=lambda call: call[1]["at"])
    if any(at > start["at"] for at in unsure):
        return "not known"
    return "failed" if end.get("failed") else "passed"


def follow_up(events, result):
    """Did the person send another message on the task after the result? In a long conversation one nearly always
    comes, so this is read only where no call names its lines or its files."""
    messages = [event for event in events if event["kind"] == "message"]
    if not messages:
        return "not known"  # this harness logs no messages
    return "came" if any(event["at"] > result["at"] for event in messages) else "none"


def git(repo, *arguments):
    try:
        done = subprocess.run(["git", "-C", str(repo), *arguments], capture_output=True)
    except FileNotFoundError:
        raise ValueError("git is not installed, and reading a repository needs it") from None
    # Not as text: Python would read it in the machine's own encoding and end a line at a lone carriage return too.
    return done.returncode, done.stdout.decode("utf-8", "replace")


@lru_cache(maxsize=None)
def toplevel(folder):
    """The root of the repository a folder lies in, or None when it lies in none."""
    failed, root = git(folder, "rev-parse", "--show-toplevel")
    return root.strip() if not failed and root.strip() else None


def inside(repo, path):
    """A path as the repository names it, from its root. None for a path that lies outside it."""
    if not Path(path).is_absolute():
        return path
    try:
        return str(Path(path).resolve().relative_to(Path(repo).resolve()))
    except ValueError:
        return None


@lru_cache(maxsize=None)
def home(path):
    """The root of the repository a file is work in. None for a note or a scratch file, which an agent also writes: one
    that lies in no repository, in a home or a temporary folder, or one that its own repository ignores. A checkout that
    lies inside another one, in a folder the outer one ignores, is a repository of its own.
    ponytail: one question to git for each file; ask for a result's files in one go when reports get slow."""
    folder = Path(path).parent
    while not folder.is_dir() and folder != folder.parent:  # the folder may be gone by now
        folder = folder.parent
    root = toplevel(str(folder))
    name = inside(root, path) if root else None
    # git answers 0 for a file it ignores. A file it tracks is never ignored, whatever pattern it matches.
    return None if name is None or git(root, "check-ignore", "--quiet", "--", name)[0] == 0 else root


def is_work(path):
    """Whether a file is part of the work, and not a note beside it. A path from a repository's root is."""
    return not Path(path).is_absolute() or home(path) is not None


def repository(lines, files, asked=None):
    """The repository a result's work lies in: the one that holds most of the lines it wrote, each file with no line
    named counting as one. `asked` is the repository of the folder the work was asked in, which wins a tie and stands
    where the files tell none."""
    weight = Counter()
    for path in set(lines) | set(files):
        if Path(path).is_absolute() and home(path):
            weight[home(path)] += len(lines.get(path, ())) or 1
    most = sorted(root for root, count in weight.items() if count == max(weight.values()))
    return asked if asked in most or not most else most[0]


def changed(repo, commit):
    """The lines a commit added and removed, as (path, sign, text). Nothing when the commit cannot be read."""
    path = ""
    for line in git(repo, "show", "--format=", "--unified=0", commit)[1].split("\n"):
        if line.startswith("diff --git "):
            path = line.rpartition(" b/")[2]
        elif line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
            yield path, line[0], line[1:]


def tests(repo, commit):
    """Tests not weakened: did the change remove or skip a test, or remove more assertions than it added in a test file?"""
    failed, deleted = git(repo, "show", "--format=", "--diff-filter=D", "--name-only", commit)
    if failed:
        return "not known"
    if any(TEST_PATH.search(path) for path in deleted.splitlines()):
        return "weakened"
    balance = defaultdict(int)
    for path, sign, text in changed(repo, commit):
        if TEST_PATH.search(path):
            if sign == "+" and SKIPS.search(text):
                return "weakened"
            if ASSERTS.search(text):
                balance[path] += 1 if sign == "+" else -1
    return "weakened" if any(count < 0 for count in balance.values()) else "not weakened"


def added_by(repo, commit):
    """The lines a commit added, as {path: fingerprints}."""
    lines = defaultdict(set)
    for path, sign, text in changed(repo, commit):
        if sign == "+" and fingerprint(text):
            lines[path].add(fingerprint(text))
    return dict(lines)


def missing(repo, revision, lines):
    """The share of these lines, {path: fingerprints}, that the files of a commit do not hold. A file that is gone has
    lost all its lines. None when none of the lines lies in the repository."""
    total = gone = 0
    for path, wanted in lines.items():
        name = inside(repo, path)
        if name is None or not wanted:
            continue
        failed, text = git(repo, "show", f"{revision}:{name}")
        total += len(wanted)
        gone += len(wanted) if failed else len(wanted - prints(text))
    return Fraction(gone, total) if total else None


@lru_cache(maxsize=None)
def default_branch(repo):
    """The branch a result has to reach: the remote's default branch, which is where a merged pull request lands, else
    a local main or master. None when the repository has none of them."""
    failed, name = git(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if not failed and name.strip():
        return name.strip()
    for name in ("main", "master"):
        if git(repo, "rev-parse", "--verify", "--quiet", name)[0] == 0:
            return name
    return None


def committed(repo, commit):
    """When a commit was made, or None when it cannot be read."""
    failed, seconds = git(repo, "show", "--no-patch", "--format=%ct", commit + "^{commit}")
    try:
        return None if failed else datetime.fromtimestamp(int(seconds), timezone.utc)
    except ValueError:
        return None


def arrived(repo, main, since, lines):
    """The commit with which a piece of work reached the main branch when no commit of that name is there, as after a
    squash merge: the first one on the branch, made at `since` or later, that touches the work's files and holds more
    than a third of its lines. None when there is none yet. ponytail: the first LOOK commits are looked at."""
    names = sorted(name for name in (inside(repo, path) for path in lines) if name is not None)
    failed, commits = git(repo, "log", main, "--format=%H", f"--since={since.isoformat()}", "--", *names) if names and since else (1, "")
    return next((one for one in ([] if failed else commits.split()[::-1][:LOOK]) if (missing(repo, one, lines) or 0) <= 1 - REWORKED), None)


def merged(repo, commit, main=None, lines=None, found=False):
    """Merged as it was: did the commit reach the main branch as it was? Without `main`, the repository's own
    default branch is used. `lines` are the lines the result wrote, when its calls named them; `found` says that the
    commit is one a person made of the agent's work."""
    main = main or default_branch(str(repo))
    failed, name = git(repo, "rev-parse", "--verify", "--quiet", commit + "^{commit}")
    if failed or not main or git(repo, "rev-parse", "--verify", "--quiet", main)[0]:
        return "not known"
    name = name.strip()
    # ponytail: a revert is found by the message git writes for it, so a revert of a rebased copy is missed.
    if git(repo, "log", main, "--format=%H", "--fixed-strings", f"--grep=This reverts commit {name}")[1].strip():
        return "reverted"
    # A person committed the agent's work: did the agent's own lines get into that commit?
    if found and lines and (missing(repo, name, lines) or 0) >= REWORKED:
        return "reworked"
    if git(repo, "merge-base", "--is-ancestor", name, main)[0] == 0:
        return "merged as it was"
    # A rebase or a cherry-pick gives the change a new name on the main branch; git cherry finds it by its patch.
    if git(repo, "cherry", main, name, name + "^")[1].startswith("-"):
        return "merged as it was"
    # A squash merge, or a merge that changed the work, leaves no commit to find on the main branch. So the lines are
    # looked for there, in the branch as it stood when the work arrived: a change made after that is new work.
    wanted = lines or added_by(repo, name)
    there = arrived(repo, main, committed(repo, name), wanted)
    if there is None:
        return "not merged yet"
    return "reworked" if (missing(repo, there, wanted) or 0) >= REWORKED else "merged as it was"


def written(events, after, until):
    """The files the task's calls wrote in a stretch of time, or None when none of them names its files."""
    files = {path for event in events if event["kind"] == "call_end" and event.get("wrote") and (after is None or event["at"] > after) and event["at"] <= until
             for path in event.get("files") or ()}
    return files or None


def lines_of(events, after, until):
    """The lines the task's calls wrote in a stretch of time and had not taken out again by its end, as
    {path: fingerprints}. Empty when no call names its lines."""
    lines = defaultdict(set)
    for event in events:
        if event["kind"] == "call_end" and (after is None or event["at"] > after) and event["at"] <= until:
            for path, removed in (event.get("removed") or {}).items():
                lines[path] -= set(removed)
            for path, added in (event.get("added") or {}).items():
                lines[path] |= set(added)
    return {path: found for path, found in lines.items() if found}


def rewritten(events, at, lines, until=None):
    """The share of a result's lines that later calls of the task took out and did not put back, up to `until`: the
    time the work was committed, after which a change is new work."""
    alive = {path: set(found) for path, found in lines.items()}
    for event in events:
        if event["kind"] == "call_end" and event["at"] > at and (until is None or event["at"] <= until):
            for path, removed in (event.get("removed") or {}).items():
                if path in alive:
                    alive[path] -= set(removed)
            for path, added in (event.get("added") or {}).items():
                if path in alive:
                    alive[path] |= set(added) & lines[path]
    return 1 - Fraction(sum(map(len, alive.values())), sum(map(len, lines.values())))


def later_commit(repo, files, at, lines=None):
    """The commit a person made of a result: the first one within WINDOW after it, on any branch, that touches its files
    and, where its lines are known, still holds a third of them or more. Another commit can touch the same files without
    holding the work at all, so such a commit is passed over. None when there is none."""
    names = sorted(name for name in (inside(repo, path) for path in files) if name is not None)
    if not names:
        return None
    # ponytail: one search of the history for each result. Search once for each repository when reports get slow.
    failed, commits = git(repo, "log", "--all", "--format=%H", f"--since={at.isoformat()}", f"--until={(at + WINDOW).isoformat()}", "--", *names)
    candidates = [] if failed else commits.split()[::-1][:LOOK]  # git lists the newest first
    if not lines:
        return candidates[0] if candidates else None
    return next((one for one in candidates if (missing(repo, one, lines) or 0) <= 1 - REWORKED), None)


def results(events, repo=None, main=None):
    """Every result the agent called ready, labelled, one at a time. The events of a task must come together, as `read`
    gives them, so that memory holds one task and never all of them; ValueError when a task comes back after another.
    Without a repository, its own or `repo`, or for a result with no commit, the two signals that read the repository
    are not known."""
    seen = set()
    for task, group in groupby(events, key=lambda event: event["task"]):
        if task in seen:
            raise ValueError(f"the events of task {task!r} do not come together")
        seen.add(task)
        own, before = list(group), None
        for result in own:
            # A report that the work is not ready ends nothing: the work goes on, and is a part of what is ready later.
            if result["kind"] != "result" or not result.get("ready"):
                continue
            since, before = before, result["at"]
            folder = result.get("repo") or repo  # a result may name the folder it was asked in
            commit = result.get("commit")
            files, lines = written(own, since, result["at"]), lines_of(own, since, result["at"])
            # One session can work in several repositories, so a result's repository is the one its files lie in.
            where = repository(lines, files or (), toplevel(str(folder)) if folder else None)
            # Where the result's repository is known, the notes and scratch files written beside the work are left out.
            # Without one there is no telling them apart, so every file counts.
            counts = is_work if where else None
            if counts:
                named = bool(files or lines)
                files = {path for path in files or () if counts(path)} or None
                lines = {path: found for path, found in lines.items() if counts(path)}
                # A result implied by files having changed is none when those files were notes alone. A claim the
                # agent made itself stays a result whatever it wrote.
                if result.get("implied") and named and not files and not lines:
                    continue
            # A person often commits the agent's work later.
            found = not commit and bool(where)
            if found:
                commit = later_commit(where, set(files or ()) | set(lines), result["at"], lines)
            readable = bool(where and commit)
            # Work is accepted when it is committed. What is changed after that is new work, so the result's lines and
            # files are followed up to its commit, and to the end of the task where it has none.
            until = committed(where, commit) if readable else None
            # Work often goes on in steps on the same files, so the lines are followed where they are known.
            if lines:
                again = "rewritten" if rewritten(own, result["at"], lines, until) >= REWORKED else "left alone"
            elif files is not None:
                later = any(event["kind"] == "call_end" and result["at"] < event["at"] and (until is None or event["at"] <= until) and files & set(event.get("files") or ())
                            for event in own)
                again = "changed again" if later else "left alone"
            else:
                again = "not known"
            signals = {"check": check(own, result, counts), "tests": tests(where, commit) if readable else "not known", "again": again,
                       "merged": merged(where, commit, main, lines, bool(found)) if readable else "not known", "follow_up": follow_up(own, result)}
            yield Result(task, result["turn"], result["at"], commit, signals, label(signals), bool(result.get("implied")), bool(found and commit),
                         tuple(sorted(set(files or ()) | set(lines))), where)


def share(results):
    """The kept share in percent, as (share, low, high): the results that kept over those that kept or did
    not. No decided result gives no share."""
    by_task = defaultdict(lambda: [0, 0])
    for result in results:
        if result.label != "not clear":
            by_task[result.task][0] += result.label == "kept"
            by_task[result.task][1] += 1
    return ranged(list(by_task.values()))


def ranged(tasks):
    """A share in percent with its range, as (share, low, high), from [counted, out of] for each task. The range says
    where the share could lie had other tasks come. Whole tasks are drawn again with replacement, because the results
    of one task share its code and its mistakes. Fewer than three tasks give no range, nor do results that all ended the
    same way, and no task gives no share."""
    if not tasks:
        return None, None, None

    def percent(drawn):
        return 100 * sum(counted for counted, _ in drawn) / sum(out_of for _, out_of in drawn)

    counted, out_of = sum(counted for counted, _ in tasks), sum(out_of for _, out_of in tasks)
    # With every result on one side, drawing again can only give that side back: a range of "0 to 0" would look known
    # for sure. So there is none.
    if len(tasks) < 3 or counted in (0, out_of):
        return percent(tasks), None, None
    rng = random.Random(SEED)
    draws = sorted(percent(rng.choices(tasks, k=len(tasks))) for _ in range(DRAWS))
    return percent(tasks), draws[int(0.025 * DRAWS)], draws[int(0.975 * DRAWS) - 1]
