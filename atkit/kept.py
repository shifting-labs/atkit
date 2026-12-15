"""Was a result kept? Four signals read from the events and the repository's history, and one rule that turns them
into a label. A signal is a sign for a person to read and not proof, so each is kept beside the label."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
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
GOOD = {"check": ("passed", "not needed"), "tests": ("not weakened",), "merged": ("merged as it was",)}  # with its lines left alone, these make a result kept
DOCUMENTS = frozenset({".md", ".txt", ".rst", ".adoc"})  # text that a build or a test does not read
WINDOW = timedelta(days=7)  # how long after a result a commit of its files still counts as its commit
# A result is reworked or rewritten when more than this share of its lines is gone: mostly redone, and not fixed here
# and there. A commit holds a piece of work when it holds at least HOLDS of its lines. Fractions and not floats, so
# that exactly a half is a half.
REWORKED = Fraction(1, 2)
HOLDS = Fraction(1, 3)
MIN = 8  # a line shorter than this, once stripped, is too common to follow: a lone brace, an else
NEAR = 12  # the most bits two lines' sketches differ by when one is the other edited a little: about 80% alike
LOOK = 10  # how many later commits of a result's files are looked at for the one that holds its lines
# A git command that brings in lines from commits: another's work, or lines from before, not the work's own writing.
# ponytail: found by the words of the command line, as a check is. A git word in a text the line holds counts too.
BROUGHT = re.compile(r"\bgit(?:\s+-[Cc]\s+\S+)*\s+(?:cherry-pick|merge|rebase|pull|am|revert|checkout|switch|reset|restore|stash)(?![\w-])")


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
    found: bool = False  # the commit was not logged: it is the one of the result's files that holds most of its lines
    # What a person needs to know a result again when they label it by hand. Both stay on the machine: no report prints
    # them, and they are written nowhere.
    files: tuple = ()  # the files the result wrote, as its calls named them
    repo: str | None = None  # the root of the repository it was made in
    # The trial ledger: how often each build or test ran behind the result, as {program: {"runs", "failed"}}, where
    # failed counts the runs that failed before its last pass, or every failed run where none passed.
    trials: dict = field(default_factory=dict)
    # Why the label is what it is: the step of the rule that gave it, under "rule", and what each signal rests on, as
    # {name: words}. The words hold names, counts and times, and no path, line or message.
    why: dict = field(default_factory=dict)
    quote: str | None = None  # the person's words the judge's answer rests on: AtKit's page shows them, no file keeps them

    @property
    def key(self):
        """A name for the result that stays the same from one reading of the events to the next: its task and its
        time. A host keeps a person's own label of the result under it."""
        return f"{self.task}|{self.at.isoformat()}"


def label(signals):
    """The rule: a strong bad sign decides first, then all four good signs, and every other result is not clear. The
    person's words, where the judge read them, are a strong bad sign when they name a bug fix, a redo or a revert."""
    if (signals["merged"] in ("reverted", "reworked") or signals["again"] == "rewritten" or signals["check"] == "failed"
            or signals.get("said") in ("bug fix", "redo", "revert")):
        return "not kept"
    # Was the result's work left alone? Where no call names its lines or files, the only sign is whether the person
    # wrote again.
    untouched = signals["again"] == "left alone" or (signals["again"] == "not known" and signals["follow_up"] == "none")
    if untouched and all(signals[name] in good for name, good in GOOD.items()):
        return "kept"
    return "not clear"


def because(signals):
    """The step of the rule that gave the label, in words: the strong bad signs, or the good ones that are missing."""
    bad = [words for found, words in ((signals["merged"] == "reverted", "its commit was reverted"), (signals["merged"] == "reworked", "its commit was reworked"),
                                      (signals["again"] == "rewritten", "most of its lines were taken out again before it was committed"),
                                      (signals["check"] == "failed", "a test the work broke failed"),
                                      (signals.get("said") in ("bug fix", "redo", "revert"), f"your next words ask for a {signals.get('said')}")) if found]
    if bad:
        return f"Not kept, because {' and '.join(bad)}."
    if label(signals) == "kept":
        checked = "a test passed after the last write" if signals["check"] == "passed" else "its commit changes only text documents, which no test reads"
        return f"Kept, because {checked}, no test was weakened, its lines were left alone and its commit was merged as it was."
    short = [f"{name} {signals[name]}" for name, good in GOOD.items() if signals[name] not in good]
    if signals["again"] != "left alone":
        short.append(signals["again"] if signals["again"] != "not known" else "nothing names what it wrote, and you " +
                     {"came": "wrote again", "none": "did not write again"}.get(signals["follow_up"], "may have written again"))
    return f"Not clear: no strong bad sign, but not every good one: {', '.join(short)}."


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


@lru_cache(maxsize=1 << 16)
def sketch(line):
    """A short sketch of a line, as 16 hexadecimal digits, or None for a line too short to follow. A line edited a little
    has a sketch that differs from the old one's in few bits, and a sketch is not enough to read the line. Every
    language must give a line the same sketch: of the line as `fingerprint` takes it, each run of three characters
    (code points), counted once, gives the first 8 bytes of the SHA-1 of its UTF-8 as a number, and each of the
    sketch's 64 bits is set where it is set in more than half of those numbers.
    ponytail: about one in four lines that are 80% alike come out further apart than NEAR; a longer sketch is closer."""
    text = line.strip(" \t\r\n\v\f")
    if len(text) < MIN:
        return None
    runs = [format(int.from_bytes(hashlib.sha1(run.encode(errors="replace"), usedforsecurity=False).digest()[:8], "big"), "064b")
            for run in {text[place:place + 3] for place in range(len(text) - 2)}]
    return format(int("".join("1" if column.count("1") * 2 > len(runs) else "0" for column in zip(*runs)), 2), "016x")


def apart(one, other):
    """How many bits two sketches differ by. Within NEAR, one line is the other edited a little."""
    return (int(one, 16) ^ int(other, 16)).bit_count()


def twins(marks, sketches, others):
    """Which of these lines, by fingerprint, another line is the edited copy of, as {mark: its key}. `sketches` gives
    the lines' sketches and `others` the other lines', as {key: sketch}. Lines alike, such as a list of calls, are each
    their own line, so each other line is the copy of one line at most, the nearest it can be."""
    free = {key: int(one, 16) for key, one in others.items()}
    pairs = sorted((bits, mark, key) for mark in marks & sketches.keys() for key, code in free.items()
                   if (bits := (int(sketches[mark], 16) ^ code).bit_count()) <= NEAR)
    found, taken = {}, set()
    for bits, mark, key in pairs:
        if mark not in found and key not in taken:
            found[mark] = key
            taken.add(key)
    return found


def sketched(changes, sign="+"):
    """The sketches of the changed lines with this sign, as {fingerprint: sketch}."""
    return {fingerprint(text): sketch(text) for path, mark, text in changes if mark == sign and fingerprint(text)}


def is_check(start):
    """Whether a call is a build or a test. A harness that says so, either way, is believed; where it says nothing,
    the program's name decides."""
    return bool(start["check"]) if start.get("check") is not None else start.get("name") in CHECKS


def clock(moment):
    """A time as a person reads it in evidence: hours and minutes, on this machine's clock."""
    return f"{moment.astimezone():%H:%M}"


def check(events, result, counts=None, told=None, since=None, upto=None):
    """Checked at the end: did a build or a test pass after the last call that could write? Where a call that may have
    written comes after the last check, nobody knows whether the check saw the work as it was left. A check that failed
    counts against the work only where the same command passed before the work was last written, so that the work broke
    it. One that never passed may have failed before the work began, as a test broken elsewhere or a command run in the
    wrong folder does, and says nothing of the work: the checks before it decide, and with none, nobody knows.
    `events` are those of the result's task. `counts` says of a file whether it is part of the work: a call that names
    its files and wrote none of the work, only a note beside it, is not the last write. `told`, a dict, is given what
    the answer rests on, under "check". `since`, where given, is when the work its commit holds was last written, as
    `traced` tells it: that is the last write, and a call after the check that may have written did not write that work.
    `upto` is when the calls stop counting, the result's own time by default. A text document is read by no build or
    test, so writing one is not a write that a check must follow."""
    def said(value, text):
        if told is not None:
            told["check"] = text
        return value

    earlier = [event for event in events if event["at"] <= (upto or result["at"])]
    ends = {event["id"]: event for event in earlier if event["kind"] == "call_end"}
    calls = [(start, ends[start["id"]]) for start in earlier if start["kind"] == "call_start" and start["id"] in ends]
    # A test run writes caches of its own, so only the other calls say when the work was last written.
    work = [(start, end) for start, end in calls if not is_check(start)]
    if since is None and work and all(end.get("wrote") is None for _, end in work):
        return said("not known", "No call says whether it wrote a file, so the last write cannot be placed.")
    read = lambda path: (counts is None or counts(path)) and Path(path).suffix.lower() not in DOCUMENTS
    writes = [since] if since else [end["at"] for _, end in work if end.get("wrote") and (not end.get("files") or any(map(read, end["files"])))]
    last = f" after the last write at {clock(max(writes))}" if writes else ""
    # Where nothing says whether a call wrote, a command or a subagent may have. A tool did not: the ones that write say so.
    unsure = [] if since else [end["at"] for start, end in work if end.get("wrote") is None and start.get("type") != "tool"]
    checks = [(start, end) for start, end in calls if is_check(start) and (not writes or start["at"] >= max(writes))]
    if not checks:
        return said("none ran", f"No build or test ran{last}.")
    # ponytail: the same command is the same command line, exactly. Match more loosely if agents vary their lines.
    same = lambda start: start.get("line") or start.get("name")
    name = lambda start: str(start.get("name") or "A check")
    passed = {}
    for start, end in calls:
        if is_check(start) and not end.get("failed") and writes and end["at"] <= max(writes):
            passed[same(start)] = end["at"]
    counted = [(start, end) for start, end in checks if not end.get("failed") or same(start) in passed]
    aside = sorted({name(start) for start, end in checks if (start, end) not in counted})
    never = f"{', '.join(aside)} failed{last}, but never passed before the work was last written, so it may have failed before the work began."
    if not counted:
        return said("not known", never)
    start, end = max(counted, key=lambda call: call[1]["at"])
    ran = f"{name(start)} {'failed' if end.get('failed') else 'passed'} at {clock(end['at'])}"
    if any(at > start["at"] for at in unsure):
        return said("not known", f"{ran}, but a command that may have written ran after it.")
    if end.get("failed"):
        return said("failed", f"{ran}. The same command passed at {clock(passed[same(start)])}, before the last write at {clock(max(writes))}, so the work broke it.")
    return said("passed", f"{ran}{last}." + (f" {never}" if aside else ""))


def trials(events, after, until):
    """The trial ledger of a stretch of a task's work: for each build or test that ran in it, its runs, and the runs
    that failed before its last pass, or all that failed where none passed. A number the agent reports stands on this
    many tries."""
    ends = {event["id"]: event for event in events if event["kind"] == "call_end"}
    runs = defaultdict(list)
    for start in events:
        if start["kind"] == "call_start" and is_check(start) and (after is None or start["at"] > after) and start["at"] <= until and start["id"] in ends:
            runs[str(start.get("name") or "unnamed")].append(bool(ends[start["id"]].get("failed")))
    ledger = {}
    for name, failed in sorted(runs.items()):
        passed = [number for number, one in enumerate(failed) if not one]
        ledger[name] = {"runs": len(failed), "failed": sum(failed[:passed[-1]] if passed else failed)}
    return ledger


def follow_up(events, result):
    """Did the person send another message on the task after the result? In a long conversation one nearly always
    comes, so this is read only where no call names its lines or its files."""
    messages = [event for event in events if event["kind"] == "message"]
    if not messages:
        return "not known"  # this harness logs no messages
    return "came" if any(event["at"] > result["at"] for event in messages) else "none"


def run(repo, *arguments, given=None):
    """git's exit code and what it printed, as bytes. `given` is what git reads."""
    try:
        # AtKit reads history and never asks what changed on disk, so git's file monitor is turned off: a monitor that is
        # behind makes every read of the index wait for it. An empty value turns it off in old versions of git as well.
        done = subprocess.run(["git", "-C", str(repo), "-c", "core.fsmonitor=", *arguments], input=given, capture_output=True)
    except FileNotFoundError:
        raise ValueError("git is not installed, and reading a repository needs it") from None
    return done.returncode, done.stdout


def git(repo, *arguments):
    failed, printed = run(repo, *arguments)
    # Not as text: Python would read it in the machine's own encoding and end a line at a lone carriage return too.
    return failed, printed.decode("utf-8", "replace")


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


HOMES = {}  # each file's repository, as `home` tells it, kept as it is asked for


def home(path):
    """The root of the repository a file is work in. None for a note or a scratch file, which an agent also writes: one
    that lies in no repository, in a home or a temporary folder, or one that its own repository ignores. A checkout that
    lies inside another one, in a folder the outer one ignores, is a repository of its own."""
    if path not in HOMES:
        homes([path])
    return HOMES[path]


def homes(paths):
    """Tell `home` for many files at once, with one question to git for each repository they lie in."""
    asked = defaultdict(dict)
    for path in set(paths) - HOMES.keys():
        folder = Path(path).parent
        while not folder.is_dir() and folder != folder.parent:  # the folder may be gone by now
            folder = folder.parent
        root = toplevel(str(folder))
        name = inside(root, path) if root else None
        if name is None:
            HOMES[path] = None
        else:
            asked[root].setdefault(name, []).append(path)  # a file can be named in more than one way
    for root, names in asked.items():
        # git names the files it ignores. A file it tracks is never ignored, whatever pattern it matches.
        failed, printed = run(root, "check-ignore", "--stdin", "-z", given="".join(name + "\0" for name in names).encode())
        ignored = set(printed.decode("utf-8", "replace").split("\0")) if failed == 0 else set()
        HOMES.update((path, None if name in ignored else root) for name, spelled in names.items() for path in spelled)


def is_work(path):
    """Whether a file is part of the work, and not a note beside it. A path from a repository's root is."""
    return not Path(path).is_absolute() or home(path) is not None


def repository(lines, files, asked=None):
    """The repository a result's work lies in: the one that holds most of the lines it wrote, each file with no line
    named counting as one. `asked` is the repository of the folder the work was asked in, which wins a tie and stands
    where the files tell none."""
    weight = Counter()
    homes(path for path in set(lines) | set(files) if Path(path).is_absolute())
    for path in set(lines) | set(files):
        if Path(path).is_absolute() and home(path):
            weight[home(path)] += len(lines.get(path, ())) or 1
    most = sorted(root for root, count in weight.items() if count == max(weight.values()))
    return asked if asked in most or not most else most[0]


def changed(repo, commit):
    """The lines a commit added and removed, as (path, sign, text). Nothing when the commit cannot be read."""
    return diff(git(repo, "show", "--format=", "--unified=0", commit)[1])


def diff(text):
    """The lines a diff that git printed added and removed, as (path, sign, text). Only a hunk holds them: the lines
    before its first one name the files, and an added line can begin with "++" as well as a file's name can."""
    path, hunk = "", False
    for line in text.split("\n"):
        if line.startswith("diff --git "):
            path, hunk = line.rpartition(" b/")[2], False
        elif line.startswith("@@"):
            hunk = True
        elif hunk and line[:1] in ("+", "-"):
            yield path, line[0], line[1:]


def by_path(changes, sign):
    """The fingerprints of the changed lines with this sign, as {path: fingerprints}."""
    lines = defaultdict(set)
    for path, mark, text in changes:
        if mark == sign and fingerprint(text):
            lines[path].add(fingerprint(text))
    return dict(lines)


def documents(repo, commit):
    """Whether a commit changes text documents alone."""
    failed, names = git(repo, "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "-z", commit)
    names = [name for name in names.split("\0") if name]
    return not failed and bool(names) and all(Path(name).suffix.lower() in DOCUMENTS for name in names)


def traced(events, repo, commit, until):
    """When the task's calls last wrote a line that a commit adds or takes out, up to `until`. None where the commit
    changes a line that no call of the task wrote by then: something the log does not show wrote it, a command or a
    person. Then nobody knows that a check saw the work the commit holds.
    ponytail: lines too short to follow and files git shows no lines of, as images, are not looked at."""
    done = {"+": defaultdict(dict), "-": defaultdict(dict)}  # {sign: {name in the repository: {fingerprint: when}}}
    for event in events:
        if event["kind"] == "call_end" and event["at"] <= until:
            for sign, key in (("+", "added"), ("-", "removed")):
                for path, marks in (event.get(key) or {}).items():
                    name = inside(repo, path)
                    for mark in marks if name is not None else ():
                        done[sign][name][mark] = event["at"]
    last = None
    for path, sign, text in changed(repo, commit):
        mark = fingerprint(text)
        if mark is None:
            continue
        when = done[sign][path].get(mark)
        if when is None:
            return None
        last = max(last, when) if last else when
    return last


def tests(repo, commit, told=None):
    """Tests not weakened: did the change remove or skip a test, or remove more assertions than it added in a test file?
    `told`, a dict, is given what the answer rests on, under "tests"."""
    def said(value, text):
        if told is not None:
            told["tests"] = text
        return value

    failed, deleted = git(repo, "show", "--format=", "--diff-filter=D", "--name-only", commit)
    if failed:
        return said("not known", f"Commit {commit[:10]} cannot be read.")
    if any(TEST_PATH.search(path) for path in deleted.splitlines()):
        return said("weakened", f"Commit {commit[:10]} deletes a test file.")
    balance = defaultdict(int)
    for path, sign, text in changed(repo, commit):
        if TEST_PATH.search(path):
            if sign == "+" and SKIPS.search(text):
                return said("weakened", f"Commit {commit[:10]} marks a test to be skipped.")
            if ASSERTS.search(text):
                balance[path] += 1 if sign == "+" else -1
    fewer = sum(1 for count in balance.values() if count < 0)
    if fewer:
        return said("weakened", f"Commit {commit[:10]} takes out more assertions than it adds in {fewer} test {'file' if fewer == 1 else 'files'}.")
    return said("not weakened", f"Commit {commit[:10]} deletes no test, skips none, and keeps the assertions of the tests it changes.")


FOUND = re.compile(rb"[0-9a-f]{40,64} (\w+) (\d+)")  # what git cat-file prints before an object it has


def blobs(repo, revision, names):
    """The text of each of these files at a revision, {name: text}, read with one git call. A file the revision does
    not hold is left out."""
    if not names:
        return {}
    names = list(names)
    failed, printed = run(repo, "cat-file", "--batch", given="".join(f"{revision}:{name}\n" for name in names).encode())
    texts, at = {}, 0
    for name in [] if failed else names:
        end = printed.index(b"\n", at)
        found = FOUND.fullmatch(printed, at, end)
        at = end + 1
        if found:  # anything else, such as a file the revision does not hold, has nothing after it
            size = int(found.group(2))
            if found.group(1) == b"blob":
                texts[name] = printed[at:at + size].decode("utf-8", "replace")
            at += size + 1
    return texts


def missing(repo, revision, lines, sketches=None, old=None):
    """The share of these lines, {path: fingerprints}, that the files of a commit do not hold. A file that is gone has
    lost all its lines. A line edited a little is still held: where `sketches`, {fingerprint: sketch}, has a line's
    sketch, a line of the file near it holds it, unless `old`, {path: fingerprints}, says the file held that line
    before the work. None when none of the lines lies in the repository."""
    total = gone = 0
    named = [(path, name, wanted) for path, name, wanted in ((path, inside(repo, path), wanted) for path, wanted in lines.items()) if name is not None and wanted]
    texts = blobs(repo, revision, {name for _, name, _ in named})
    for path, name, wanted in named:
        text = texts.get(name)
        total += len(wanted)
        lost = wanted if text is None else wanted - prints(text)
        if lost and text is not None and sketches:
            # The file's lines that are none of the wanted ones may be them edited a little.
            before = (old or {}).get(path, ())
            others = {place: sketch(line) for place, line in enumerate(text.split("\n")) if sketch(line) and fingerprint(line) not in wanted and fingerprint(line) not in before}
            lost -= twins(lost, sketches, others).keys()
        gone += len(lost)
    return Fraction(gone, total) if total else None


def new(repo, base, lines):
    """The ones of these lines, {path: fingerprints}, that the files did not hold at a commit from before the work, and
    what those files held then. Only new lines tell where the work went: a line it moved, or the line it edited a
    little, is held as it was by every later version of the file."""
    named = {path: inside(repo, path) for path in lines}
    texts = blobs(repo, base, {name for name in named.values() if name is not None})
    old = {path: prints(texts.get(name, "")) for path, name in named.items() if name is not None}
    return {path: fresh for path, wanted in lines.items() if path in old and (fresh := set(wanted) - old[path])}, old


@lru_cache(maxsize=None)
def default_branch(repo):
    """The branch a result has to reach: the remote's default branch, which is where a merged pull request lands, else
    a local main or master. None when the repository has none of them. In a fork's clone the project is the upstream
    remote, and the fork's own default branch can lag it by months."""
    for remote in ("upstream", "origin"):
        failed, name = git(repo, "symbolic-ref", "--quiet", "--short", f"refs/remotes/{remote}/HEAD")
        if not failed and name.strip():
            return name.strip()
    for name in ("main", "master"):
        if git(repo, "rev-parse", "--verify", "--quiet", name)[0] == 0:
            return name
    return None


def committed(repo, commit):
    """When a commit was made, or None when it cannot be read."""
    try:
        return made(repo, commit)
    except (LookupError, ValueError):
        return None


@lru_cache(maxsize=4096)
def made(repo, commit):
    """When a commit was made. One not fetched yet raises, so that a later read finds it."""
    failed, seconds = git(repo, "show", "--no-patch", "--format=%ct", commit + "^{commit}")
    if failed:
        raise LookupError(commit)
    return datetime.fromtimestamp(int(seconds), timezone.utc)


def arrived(repo, main, since, lines, sketches=None, base=None):
    """The commit with which a piece of work reached the main branch when no commit of that name is there, as after a
    squash merge: the first one on the branch, made at `since` or later, that touches the work's files and holds the
    work: HOLDS of its lines that are new since `base`, a commit from before it. None when there is none yet.
    ponytail: the first LOOK commits are looked at."""
    lines, old = new(repo, base, lines) if base else (lines, None)
    names = sorted(name for name in (inside(repo, path) for path in lines) if name is not None)
    failed, commits = git(repo, "log", main, "--format=%H", f"--since={since.isoformat()}", "--", *names) if names and since else (1, "")
    return next((one for one in ([] if failed else commits.split()[::-1][:LOOK]) if (missing(repo, one, lines, sketches, old) or 0) <= 1 - HOLDS), None)


def merged(repo, commit, main=None, lines=None, found=False, sketches=None, told=None):
    """Merged as it was: did the commit reach the main branch as it was? Without `main`, the repository's own
    default branch is used. `lines` are the lines the result wrote, when its calls named them, and `sketches` their
    sketches; `found` says that the commit is one a person made of the agent's work. `told`, a dict, is given what the
    answer rests on, under "merged"."""
    def said(value, text):
        if told is not None:
            told["merged"] = text
        return value

    main = main or default_branch(str(repo))
    failed, name = git(repo, "rev-parse", "--verify", "--quiet", commit + "^{commit}")
    lost, tip = git(repo, "rev-parse", "--verify", "--quiet", main) if main else (1, "")
    if failed or lost:
        return said("not known", f"Commit {commit[:10]} cannot be read." if failed else "The repository has no main branch to reach.")
    name = name.strip()
    short = name[:10]
    # The message git writes for a revert names the commit. A revert made by hand is found by its lines, below.
    if git(repo, "log", main, "--format=%H", "--fixed-strings", f"--grep=This reverts commit {name}")[1].strip():
        return said("reverted", f"A commit on {main} says it reverts {short}.")
    if lines:
        # The work's lines in a file its commit leaves out are not in it to be redone: a piece of the work committed
        # apart, or a scratch file nobody commits.
        touched = set(git(repo, "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "-z", name)[1].split("\0"))
        lines = {path: found for path, found in lines.items() if inside(repo, path) in touched}
    # Where the result's own lines are not known, they are those the commit added, and the commit shows their text.
    own = None if lines else list(changed(repo, name))
    wanted = lines or by_path(own, "+")
    sketches = sketched(own) if own is not None else sketches or {}
    # A person committed the agent's work: did the agent's own lines get into that commit?
    share = (missing(repo, name, lines, sketches) or 0) if found and lines else 0
    if share > REWORKED:
        landed, how = "reworked", f"{float(share):.0%} of its lines, in the files {short} holds, are not in it."
    elif git(repo, "merge-base", "--is-ancestor", name, main)[0] == 0:
        landed, how = "merged as it was", f"{short} is on {main}."
    # A rebase or a cherry-pick gives the change a new name on the main branch; git cherry finds it by its patch.
    elif git(repo, "cherry", main, name, name + "^")[1].startswith("-"):
        landed, how = "merged as it was", f"A copy of {short} with the same change is on {main}."
    else:
        # A squash merge, or a merge that changed the work, leaves no commit to find on the main branch. So the lines
        # are looked for there, in the branch as it stood when the work arrived: a change made after that is new work.
        there = arrived(repo, main, committed(repo, name), wanted, sketches, name + "^")
        if there is None:
            return said("not merged yet", f"Neither {short} nor its lines have reached {main}.")
        share = missing(repo, there, wanted, sketches) or 0
        landed = "reworked" if share > REWORKED else "merged as it was"
        how = f"Its lines reached {main} in {there[:10]}, without {float(share):.0%} of them."
    undid = undone(repo, tip.strip(), name, wanted, sketches, own)
    if undid:
        return said(undid[0], f"{how} Then {undid[1][:10]}, within a week, " + ("takes most of them out and puts back what they replaced."
                                                                                if undid[0] == "reverted" else "takes most of them out and puts other lines in their place."))
    return said(landed, how)


@lru_cache(maxsize=256)
def removals(repo, tip, since, until, names):
    """The commits of a branch, from the commit `tip` back, made in a stretch of time and touching these files, oldest
    first, each with the lines it took out of them: [(commit, {path: fingerprints})]. Read once for a branch as it
    stands, as the results of one piece of work ask for the same."""
    failed, log = git(repo, "log", tip, "--format=%x00%H", "--unified=0", f"--since={since}", f"--until={until}", "--", *names)
    pieces = [] if failed else [one.partition("\n") for one in log.split("\0")[:0:-1]]  # git lists the newest first
    return [(name, by_path(diff(text), "-")) for name, _, text in pieces]


def undone(repo, tip, commit, lines, sketches, own=None):
    """Was the work undone on the main branch, whatever the message of the commit that did it says? A later commit,
    within WINDOW of the work's, reverts it when it takes out more than half of the lines the work added and puts back
    more than half of those it took out, even with lines of its own besides. Lines taken out with other lines in their
    place, and nothing of the old put back, are new work: a change after the work was accepted. Where the work only
    added lines there is nothing to put back. Taking them out with little in their place reverts it, and with other
    lines in their place it is "replaced": a revert or new work, which lines alone cannot tell.
    A revert is about the work. Lines it puts in again anywhere were moved, a file it renamed was not taken out, and a
    line it edited a little is still there. And most of what it takes out was added by the work's commit: a commit that
    clears away far more, such as a part of the product, is new work. `tip` is the main branch's commit, `sketches`
    the lines' sketches, and `own` the work commit's changes where they were read already. The answer, with the commit
    that undid the work, or None when no commit did.
    ponytail: a removal after WINDOW reads as new work; why lines went is for a judge of the words."""
    names = {inside(repo, path): found for path, found in lines.items()}
    names.pop(None, None)
    start = committed(repo, commit)
    if not names or start is None:
        return None
    total = sum(map(len, names.values()))
    took = None
    for name, out in removals(repo, tip, start.isoformat(), (start + WINDOW).isoformat(), tuple(sorted(names))):
        if sum(len(found & out.get(path, set())) for path, found in names.items()) * 2 <= total:
            continue
        if took is None:  # the work's own commit is read only for a commit that may undo it
            own = list(changed(repo, commit)) if own is None else own
            took = {path: found for path, found in by_path(own, "-").items() if path in names}
            old, gave = set().union(*took.values()), set().union(*by_path(own, "+").values())
        # Only the work's files were shown above. The whole commit says what was moved or renamed.
        changes = list(changed(repo, name))
        back = by_path(changes, "+")
        anywhere = set().union(*back.values())
        # A line the work took out and this commit puts back is no edit: that is what a revert does.
        removed = by_path(changes, "-")
        out = set().union(*removed.values()) - anywhere
        out -= twins(out, sketches, {mark: one for mark, one in sketched(changes).items() if mark not in old}).keys()
        out = {path: found & out for path, found in removed.items()}
        gone = set().union(*out.values())
        taken = sum(len(found & out.get(path, set())) for path, found in names.items())
        if taken * 2 <= total or len(gone & gave) * 2 <= len(gone):
            continue
        if took:
            if sum(len(found & back.get(path, set())) for path, found in took.items()) * 2 > sum(map(len, took.values())):
                return "reverted", name
        else:
            return ("reverted" if sum(len(back.get(path, ())) for path in names) < taken * HOLDS else "replaced"), name
    return None


def written(events, after, until):
    """The files the task's calls wrote in a stretch of time, or None when none of them names its files."""
    files = {path for event in events if event["kind"] == "call_end" and event.get("wrote") and (after is None or event["at"] > after) and event["at"] <= until
             for path in event.get("files") or ()}
    return files or None


def lines_of(events, after, until):
    """The lines the task's calls wrote in a stretch of time and had not taken out again by its end, as
    {path: fingerprints}. Empty when no call names its lines. A git command that brings in lines, as a cherry-pick or
    a merge does, adds only those the task wrote itself before, as a stash put back does."""
    brought = {event["id"] for event in events if event["kind"] == "call_start" and BROUGHT.search(str(event.get("line") or ""))}
    lines, own = defaultdict(set), defaultdict(set)
    for event in events:
        if event["kind"] != "call_end" or event["at"] > until:
            continue
        inside = after is None or event["at"] > after
        for path, removed in (event.get("removed") or {}).items():
            if inside:
                lines[path] -= set(removed)
        for path, added in (event.get("added") or {}).items():
            added = set(added) & own[path] if event.get("id") in brought else set(added)
            own[path] |= added
            if inside:
                lines[path] |= added
    return {path: found for path, found in lines.items() if found}


def rewritten(events, at, lines, until=None, sketches=None):
    """The share of a result's lines that later calls of the task took out and did not put back, up to `until`: the
    time the work was committed, after which a change is new work. A line that a call edited a little, as `sketches`
    tells, is still there, and its new text stands for it from then on."""
    sketches = sketches or {}
    alive = {path: set(found) for path, found in lines.items()}
    for event in events:
        if event["kind"] == "call_end" and event["at"] > at and (until is None or event["at"] <= until):
            added = event.get("added") or {}
            for path, removed in (event.get("removed") or {}).items():
                if path in alive:
                    cut = alive[path] & set(removed)
                    alive[path] -= cut
                    alive[path] |= set(twins(cut, sketches, {mark: sketches[mark] for mark in added.get(path, ()) if mark in sketches}).values())
            for path, found in added.items():
                if path in alive:
                    alive[path] |= set(found) & lines[path]
    return 1 - Fraction(sum(map(len, alive.values())), sum(map(len, lines.values())))


def later_commit(repo, files, start, at, lines=None, sketches=None):
    """The commit that holds a result whose commit was not logged: of the first LOOK made from the start of its work to
    WINDOW after it, on any branch, that touch its files, the one that holds the most of its lines, the earlier of two
    that hold as many. A person often commits the work after the result, and an agent can commit it during the work
    without printing the commit's name, as `git commit -q` does. Work is often committed in pieces, and a commit of
    another piece, or of another change to one of the files, can come first. One that holds less than HOLDS of the
    lines does not hold the work, and where none holds more there is none. Only lines that are new since the work began
    count, and where there are none there is no commit. Where the lines are not known, it is the first."""
    names = sorted(name for name in (inside(repo, path) for path in files) if name is not None)
    if not names:
        return None
    old = None
    if lines:
        # The repository as the work began: the last commit made before it, on the branch checked out now.
        failed, base = git(repo, "rev-list", "-1", "--first-parent", f"--before={start.isoformat()}", "HEAD")
        if not failed and base.strip():
            lines, old = new(repo, base.strip(), lines)
            if not lines:
                return None
    # ponytail: one search of the history for each result. Search once for each repository when reports get slow.
    failed, commits = git(repo, "log", "--all", "--format=%H", f"--since={start.isoformat()}", f"--until={(at + WINDOW).isoformat()}", "--", *names)
    candidates = [] if failed else commits.split()[::-1][:LOOK]  # git lists the newest first
    if not lines:
        return candidates[0] if candidates else None
    best = None
    for one in candidates:
        gone = missing(repo, one, lines, sketches, old) or 0
        if best is None or gone < best[0]:
            best = (gone, one)
        if not gone:
            break  # none can hold more
    return best[1] if best and best[0] <= 1 - HOLDS else None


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
        sketches = {mark: one for event in own if event["kind"] == "call_end" for mark, one in (event.get("sketches") or {}).items()}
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
            # A person often commits the agent's work later, and the agent can commit it quietly: the work starts after
            # the task's result before this one, or with the task.
            found = not commit and bool(where)
            if found:
                commit = later_commit(where, set(files or ()) | set(lines), since or own[0]["at"], result["at"], lines, sketches)
            readable = bool(where and commit)
            # Work is accepted when it is committed. What is changed after that is new work, so the result's lines and
            # files are followed up to its commit, and to the end of the task where it has none.
            until = committed(where, commit) if readable else None
            told = {"commit": (f"AtKit found {commit[:10]}, the commit that holds the most of its lines." if found else f"The agent named {commit[:10]}.")
                      if readable else "No commit holds it that AtKit can find." if where else "No repository holds what it wrote."}
            # Work often goes on in steps on the same files, so the lines are followed where they are known.
            whole = sum(map(len, lines.values()))
            if lines:
                gone = rewritten(own, result["at"], lines, until, sketches)
                again = "rewritten" if gone > REWORKED else "left alone"
                told["again"] = f"{round(gone * whole)} of its {whole} lines were taken out again later" + (" before it was committed." if until else " in the task.")
            elif files is not None:
                later = any(event["kind"] == "call_end" and result["at"] < event["at"] and (until is None or event["at"] <= until) and files & set(event.get("files") or ())
                            for event in own)
                again = "changed again" if later else "left alone"
                told["again"] = "A later call wrote one of its files again." if later else "No later call wrote its files."
            else:
                again = "not known"
                told["again"] = "No call names the lines or the files it wrote."
            checked = check(own, result, counts, told)
            if checked in ("none ran", "not known") and readable:
                # The commit is the work that was kept. Where the calls the log shows wrote every line it holds, a check
                # after the last of them saw that work, whatever ran after the check and whatever was left out of it, and
                # one in a later turn did too, up to the commit. A commit of text documents alone needs no check.
                reach = max(result["at"], until) if until else result["at"]
                vouched, since = {}, traced(own, where, commit, reach)
                if since and documents(where, commit):
                    checked, told["check"] = "not needed", f"{commit[:10]} changes only text documents, which no build or test reads, and calls the log shows wrote all of it."
                elif since and check(own, result, counts, vouched, since, reach) == "passed":
                    checked, told["check"] = "passed", f"{vouched['check']} Every line {commit[:10]} changes was written by then, by calls the log shows."
            signals = {"check": checked, "tests": tests(where, commit, told) if readable else "not known", "again": again,
                       "merged": merged(where, commit, main, lines, bool(found), sketches, told) if readable else "not known", "follow_up": follow_up(own, result)}
            if not readable:
                told["tests"] = told["merged"] = "With no commit there is nothing to read."
            if again == "not known":
                told["follow_up"] = {"came": "You wrote again after it.", "none": "You did not write again after it."}.get(signals["follow_up"], "The log keeps no messages.")
            yield Result(task, result["turn"], result["at"], commit, signals, label(signals), bool(result.get("implied")), bool(found and commit),
                         tuple(sorted(set(files or ()) | set(lines))), where, trials(own, since, result["at"]), {"rule": because(signals), **told})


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
