"""Tasks: real merged pull requests, replayed. A task is one pull request that names the issue it fixed and changes code
and tests. The agent gets the repository as it was just before the pull request, and the issue's text; the pull
request's own tests then say whether what it made fixes the issue. A review task is one pull request that people
commented on, on its lines: a reviewer gets the code those people first commented on, and what they said is the answer
key. The pull requests, their issues and their comments are read from GitHub once, through the `gh` command line the
person is signed in to, and the heads people reviewed are fetched once. Nothing else here reads GitHub, and nothing
writes to it."""

from collections import Counter
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys

from atkit import kept, recipes

QUERY = """query($q: String!, $endCursor: String) {
  search(query: $q, type: ISSUE, first: 50, after: $endCursor) {
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest {
      number title mergedAt mergeCommit { oid } commits { totalCount }
      files(first: 100) { totalCount nodes { path } }
      closingIssuesReferences(first: 10) { nodes { number title body } } } } } }"""
# ponytail: the first 100 threads of a pull request; one with more loses the rest.
REVIEWED = """query($q: String!, $endCursor: String) {
  search(query: $q, type: ISSUE, first: 25, after: $endCursor) {
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest {
      number title mergedAt mergeCommit { oid } headRefOid author { login }
      files(first: 100) { totalCount nodes { path } }
      reviewThreads(first: 100) { nodes { path diffSide originalLine originalStartLine
        comments(first: 1) { nodes { author { __typename login } body createdAt originalCommit { oid } } } } } } } } }"""
TESTS = {"test", "tests", "__tests__", "spec", "specs"}  # folders that hold only tests
MENTION = re.compile(r"@[\w-]+")


def is_test(path):
    """Whether a file is part of the tests: in a test folder, or named as a test is, such as test_x.py or x.test.ts."""
    *folders, name = PurePosixPath(path).parts
    stem = name.split(".")[0]
    return bool(TESTS & set(folders)) or stem.startswith("test_") or stem.endswith("_test") or any(f".{mark}." in name for mark in ("test", "spec"))


def pulls(github, since, gh="gh", query=QUERY):
    """The pull requests of a GitHub repository, as owner/name, merged on a day or after it, as GitHub gives them."""
    try:
        done = subprocess.run([gh, "api", "graphql", "--paginate", "-f", f"q=repo:{github} is:pr is:merged merged:>={since}", "-f", f"query={query}",
                               "--jq", ".data.search.nodes[]"], capture_output=True, text=True)
    except FileNotFoundError:
        raise ValueError("making tasks reads GitHub through the gh command line, which is not installed") from None
    if done.returncode:
        raise ValueError(f"gh could not list the pull requests of {github}: {done.stderr.strip()[-300:]}")
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


def started(repo, merge, commits, files):
    """Where a merged pull request starts in the repository: the commit before the ones it landed as. Merged as they
    were or rebased, those are as many as it had; squashed, they are one. Each is taken only where it changes exactly
    the files GitHub names. None where neither does, or the repository does not hold the merge."""
    for back in dict.fromkeys((commits, 1)):
        failed, start = kept.git(repo, "rev-parse", "--verify", "--quiet", f"{merge}~{back}^{{commit}}")
        if failed:
            continue
        failed, changed = kept.git(repo, "diff", "--name-only", "-M", start.strip(), merge)
        if not failed and set(changed.splitlines()) == set(files):
            return start.strip()
    return None


def made(github, repo, since, gh="gh"):
    """The tasks among the pull requests of a GitHub repository merged since a day, the newest first, and how many
    pull requests were left out for each reason, as (tasks, {reason: count}). `repo` is the repository's clone on this
    machine, which has to hold the merges."""
    tasks, left = [], Counter()
    for pull in sorted(pulls(github, since, gh), key=lambda one: (one["mergedAt"], one["number"]), reverse=True):
        issues = pull["closingIssuesReferences"]["nodes"]
        files = [one["path"] for one in pull["files"]["nodes"]]
        tests = [path for path in files if is_test(path)]
        start = None
        if not issues:
            left["names no issue"] += 1
        elif not tests:
            left["changes no test"] += 1
        elif len(tests) == len(files):
            left["changes only tests"] += 1
        elif pull["files"]["totalCount"] > len(files):
            left["changes more files than GitHub lists"] += 1
        elif kept.git(repo, "cat-file", "-e", f"{pull['mergeCommit']['oid']}^{{commit}}")[0]:
            left["merged after the clone was last fetched"] += 1
        elif not (start := started(repo, pull["mergeCommit"]["oid"], pull["commits"]["totalCount"], files)):
            left["landed in a way AtKit cannot follow"] += 1
        if start:
            tasks.append({"id": str(pull["number"]), "pull": pull["number"], "title": pull["title"], "merged": pull["mergedAt"], "start": start,
                          "merge": pull["mergeCommit"]["oid"], "issues": [{"number": one["number"], "title": one["title"], "body": one["body"]} for one in issues],
                          "files": files, "tests": tests})
    return tasks, dict(left)


def person(author, pull):
    """Whether a comment's author is a person other than the pull request's own: known, and not a bot."""
    login = (author or {}).get("login") or ""
    return bool(login) and author.get("__typename") != "Bot" and not login.endswith("[bot]") \
        and login.casefold() != ((pull.get("author") or {}).get("login") or "").casefold()


def openers(pull):
    """The first comments of a pull request's line threads that a person other than its author wrote, oldest first,
    each with its place as it was when written: {"path", "side", "start_line", "line", "commit", "at", "words", "by"}."""
    found = []
    for thread in pull["reviewThreads"]["nodes"]:
        first = next(iter(thread["comments"]["nodes"]), None)
        if first and thread.get("originalLine") and first.get("originalCommit") and person(first.get("author"), pull):
            found.append({"path": thread["path"], "side": thread.get("diffSide") or "RIGHT", "start_line": thread.get("originalStartLine") or thread["originalLine"],
                          "line": thread["originalLine"], "commit": first["originalCommit"]["oid"], "at": first["createdAt"], "words": first.get("body") or "",
                          "by": first["author"]["login"]})
    return sorted(found, key=lambda one: one["at"])


def unnamed(words, names):
    """Words with the people's names taken out: every mention, and the names of the people of the pull request."""
    words = MENTION.sub("@someone", words)
    for name in names:
        words = re.sub(rf"(?<![\w-]){re.escape(name)}(?![\w-])", "someone", words, flags=re.IGNORECASE)
    return words


def remote(repo):
    """Where a clone fetches from GitHub: its upstream remote, else its origin. It is used and never kept, since an
    address may hold a token."""
    for name in ("upstream", "origin"):
        failed, address = kept.git(repo, "remote", "get-url", name)
        if not failed and "github.com" in address:
            return address.strip()
    raise ValueError(f"{repo} has no upstream or origin remote on GitHub to fetch the reviewed heads from")


def store(repo, folder):
    """A bare repository in an experiment's own folder for the heads people reviewed, which the clone may not hold. It
    reads the clone's objects where they are, so a fetch brings only what the clone lacks, and the clone is never
    written."""
    folder = Path(folder)
    if not (folder / "HEAD").is_file():
        folder.mkdir(parents=True, exist_ok=True)
        git(folder, "init", "--quiet", "--bare")
        (folder / "objects" / "info" / "alternates").write_text(f"{Path(git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')) / 'objects'}\n")
    return folder


def held(folder, address, commit, name):
    """Fetch a commit from an address into a store as refs/atkit/NAME, so that copies can be made from it, leaving no note
    of the address. Whether the store holds it now: GitHub may no longer have a head that was force-pushed away."""
    try:
        done = subprocess.run(["git", "-C", str(folder), "fetch", "--quiet", "--no-tags", address, f"{commit}:refs/atkit/{name}"], capture_output=True,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, timeout=600)
    except subprocess.TimeoutExpired:
        return False
    finally:
        (Path(folder) / "FETCH_HEAD").unlink(missing_ok=True)
    return not done.returncode


def point(heads, said, start, base, names):
    """A point of the answer key, from the comment that opened a thread: its place, the code its lines held when it
    was written, and its words with no one's name in them."""
    failed, text = kept.git(heads, "show", f"{start if said['side'] == 'RIGHT' else base}:{said['path']}")
    code = "" if failed else "\n".join(text.splitlines()[said["start_line"] - 1:said["line"]])
    return {"path": said["path"], "side": said["side"], "start_line": said["start_line"], "line": said["line"], "code": code,
            "words": unnamed(said["words"], names), "at": said["at"]}


def reviewed(github, repo, since, folder, wanted, gh="gh", address=None):
    """The review tasks among the pull requests of a GitHub repository merged since a day, the newest first, until there
    are as many as wanted, and how many pull requests were left out for each reason, as (tasks, {reason: count}).

    A task starts at the head of the first review that left a line comment, fetched from GitHub into `folder`, the
    experiment's own store, with the pull request's last head. Its base is where that head left the branch it merged
    into, and its points are the threads people other than the author opened on the start, on files the change from
    the base to the start touches. `repo` is the clone, which has to hold the merges; `address` is where the heads are
    fetched from, by default the clone's own GitHub remote."""
    heads, source = store(repo, folder), address or remote(repo)
    found, left = [], Counter()
    for pull in sorted(pulls(github, since, gh, REVIEWED), key=lambda one: (one["mergedAt"], one["number"]), reverse=True):
        if len(found) >= wanted:
            break
        said, files, merge, number = openers(pull), [one["path"] for one in pull["files"]["nodes"]], pull["mergeCommit"]["oid"], pull["number"]
        start = None
        if not said:
            left["has no line comment from a person other than its author"] += 1
        elif pull["files"]["totalCount"] > len(files):
            left["changes more files than GitHub lists"] += 1
        elif kept.git(repo, "cat-file", "-e", f"{merge}^{{commit}}")[0]:
            left["merged after the clone was last fetched"] += 1
        elif not (start := next((one for one in dict.fromkeys(said_one["commit"] for said_one in said) if held(heads, source, one, f"{number}/start")), None)):
            left["has no reviewed head that GitHub still has"] += 1
        if not start:
            continue
        base = git(heads, "merge-base", start, f"{merge}^1")
        last = pull["headRefOid"] if held(heads, source, pull["headRefOid"], f"{number}/last") else merge
        changed = set(git(heads, "diff", "--name-only", base, start).splitlines())
        names = {(pull.get("author") or {}).get("login") or "", *(one["by"] for one in said)} - {""}
        points = [point(heads, one, start, base, names) for one in said if one["commit"] == start and one["path"] in changed]
        if not points:
            left["has no point on a file its change touches"] += 1
            continue
        found.append({"id": str(number), "pull": number, "title": pull["title"], "merged": pull["mergedAt"], "start": start, "base": base, "last": last,
                      "merge": merge, "files": files, "points": points, "later_points": sum(one["commit"] != start for one in said), "cutoff": said[0]["at"]})
    return found, dict(left)


def git(folder, *arguments):
    failed, printed = kept.git(folder, *arguments)
    if failed:
        raise ValueError(f"git {arguments[0]} failed in {folder}")
    return printed.strip()


def fetch(folder, repo, commit):
    """Bring a commit and its history into a copy from the repository, leaving no note of where it came from."""
    git(folder, "fetch", "--quiet", "--no-tags", str(Path(repo).resolve()), commit)
    (Path(folder) / ".git" / "FETCH_HEAD").unlink(missing_ok=True)


def workspace(repo, commit, folder):
    """A copy of a repository at a commit, in a folder that must not be there yet. It is a repository of its own that
    holds the history up to the commit and nothing after it, on a branch named main, with no remote: nothing later is
    there to find, and nothing can be pushed anywhere. AtKit's own files in it, under .atkit, are kept out of git, and
    .atkit/tmp is its temporary folder."""
    folder = Path(folder)
    folder.mkdir(parents=True)
    git(folder, "-c", "init.defaultBranch=main", "init", "--quiet")
    fetch(folder, repo, commit)
    git(folder, "reset", "--quiet", "--hard", commit)
    with open(folder / ".git" / "info" / "exclude", "a", encoding="utf-8") as exclude:
        exclude.write("/.atkit/\n")
    (folder / ".atkit" / "tmp").mkdir(parents=True)  # the copy's own temporary folder, which every sandbox lets it write
    return folder


def cloned(source, folder):
    """A copy of a workspace, in a folder that must not be there yet. On a Mac it takes no room until it changes, and
    keeps the times of the files, so that a build sees nothing to do again."""
    if sys.platform == "darwin" and not subprocess.run(["cp", "-cRp", str(source), str(folder)], capture_output=True).returncode:
        return Path(folder)
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(source, folder, symlinks=True)
    return Path(folder)


def overlay(folder, repo, commit, paths):
    """Put these files of a commit over a copy's own, as the commit has them: one the commit does not hold is removed.
    The commit comes from the repository."""
    fetch(folder, repo, commit)
    git(folder, "restore", f"--source={commit}", "--worktree", "--", *paths)


def ready(task, repo, recipe, folder, log):
    """A task's workspace at its starting point, built as the recipe says, with the network. The copies the agents and
    the checks work in are made from it. What the build made there that git would show is left out of git, so that it
    never reads as the agent's work. None where the build failed."""
    copy = workspace(repo, task["start"], folder)
    if not recipes.prepare(recipe, copy, task["files"], log):
        return None
    made = git(copy, "ls-files", "-z", "--others", "--exclude-standard", "--directory")
    with open(copy / ".git" / "info" / "exclude", "a", encoding="utf-8") as exclude:
        exclude.write("".join(f"/{path}\n" for path in made.split("\0") if path))
    return copy


def check(task, repo, recipe, prepared, folder, log):
    """Whether a task's tests prove its fix: they build at the starting point, and some fail there that pass at the
    merge. Run in a copy of the prepared workspace, in a folder that must not be there yet, which is removed after.
    Returns {"proves": the tests that fail at the starting point and pass at the merge, "holds": the tests that pass at
    both}, or {"left_out": why}."""
    copy = cloned(prepared, folder)
    try:
        overlay(copy, repo, task["merge"], task["tests"])
        before = recipes.test(recipe, copy, task["tests"], log)
        if before is None:
            return {"left_out": "its tests do not build at the starting point"}
        if not before:
            return {"left_out": "none of its tests runs at the starting point"}
        git(copy, "checkout", "--quiet", "--force", "--detach", task["merge"])
        after = recipes.test(recipe, copy, task["tests"], log)
        if after is None:
            return {"left_out": "its tests do not build at the merge"}
        proves = sorted(name for name, state in after.items() if state == "passed" and before.get(name) == "failed")
        if not proves:
            return {"left_out": "none of its tests fails at the starting point and passes at the merge"}
        return {"proves": proves, "holds": sorted(name for name, state in after.items() if state == "passed" and before.get(name) == "passed")}
    finally:
        shutil.rmtree(copy, ignore_errors=True)
