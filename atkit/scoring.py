"""Scoring: whether a run solved its task. After the agent stops, the pull request's tests go in over its change and run,
with the existing tests of the modules the pull request touched, which are compared with a run at the starting point.
A run solves its task when every test of the pull request that passes at the merge passes on its change too, and no
existing test that passed at the starting point fails; such a test that fails is run once more, and counts as failed only
if it fails again. The agent's own new tests run twice more: at the starting point,
where a good test fails because the bug is there, and at the merge, where a good test passes because the real fix is."""

from pathlib import Path, PurePosixPath
import re
import shutil

from atkit import recipes, tasks

SIGNED = ("-c", "user.name=AtKit", "-c", "user.email=atkit@localhost", "-c", "commit.gpgsign=false")


def existing(copy, recipe, files):
    """The test files of the modules these files belong to, as the copy has them: the existing tests a change to them
    must not break."""
    modules = {recipes.module(copy, path, recipe["build_file"]) for path in files}
    tracked = tasks.git(copy, "ls-files", "-z").split("\0")
    return sorted(path for path in tracked if path and tasks.is_test(path) and PurePosixPath(path).suffix in recipes.CODE
                  and recipes.module(copy, path, recipe["build_file"]) in modules)


def baseline(recipe, prepared, folder, files, log):
    """How the existing tests fare at a task's starting point, {test: state}, run once in a copy of its prepared
    workspace, made in a folder that must not be there yet and removed after. None where they do not build there."""
    copy = tasks.cloned(prepared, folder)
    try:
        return recipes.test(recipe, copy, files, log)
    finally:
        shutil.rmtree(copy, ignore_errors=True)


def score(task, recipe, copy, repo, files, before, log):
    """Score a run in its copy, once the agent has stopped. `files` are the existing tests and `before` how they fared at
    the starting point. Returns {"built", "solved", "passed" and "of" for the pull request's tests, "regressions", the
    existing test files the agent "removed" that the pull request left, and
    "own": the agent's test files, its new tests, how many fail at the starting point and how many pass at the merge,
    None where they do not build there}. Regressions are the existing tests that passed at the starting point and fail,
    other than the pull request's own, which "passed" counts: its version of a test may expect what the old one did not.
    They are None where the existing tests did not build at the starting point. The copy is left at the merge."""
    tasks.git(copy, "add", "--all")
    tasks.git(copy, *SIGNED, "commit", "--quiet", "--no-verify", "--allow-empty", "--message", "The agent's change")
    ran = tasks.git(copy, "rev-parse", "HEAD")
    changed = tasks.git(copy, "diff", "--name-only", "--no-renames", task["start"], ran).splitlines()
    own = [path for path in changed if tasks.is_test(path) and (Path(copy) / path).is_file()]
    # A test the agent removed never runs, so it can fail nothing: how many it removed is said beside the regressions.
    removed = sum(tasks.is_test(path) and not (Path(copy) / path).exists() and path not in task["tests"] for path in changed)
    wanted = task["check"]["proves"] + task["check"]["holds"]
    tasks.overlay(copy, repo, task["merge"], task["tests"])
    tested = sorted(set(task["tests"]) | set(files))
    after = recipes.test(recipe, copy, tested, log)
    if after is None:
        return {"built": False, "solved": False, "passed": 0, "of": len(wanted), "regressions": None, "removed": removed, "own": None}
    # A test known to pass that fails here runs once more, and fails only if it fails again: one that waits on a timer or
    # races can fail on a busy machine whatever the agent did.
    # ponytail: its file is found by a name part equal to the file's stem; a runner that names tests otherwise gets no retry.
    shaky = {name for name, state in (before or {}).items() if state == "passed"} | set(task["check"]["holds"])
    shaky = {name for name in shaky - set(task["check"]["proves"]) if after.get(name) == "failed"}
    if shaky:
        parts = {part for name in shaky for part in re.split(r"[.$]", name)}
        again = recipes.test(recipe, copy, [path for path in tested if PurePosixPath(path).stem in parts], log) or {}
        after.update((name, "passed") for name in shaky if again.get(name) == "passed")
    passed = sum(after.get(name) == "passed" for name in wanted)
    ours = set(wanted)
    regressions = None if before is None else sorted(name for name, state in before.items() if state == "passed" and after.get(name) == "failed"
                                                     and name not in ours)
    found = {}
    for commit in (task["start"], task["merge"]):
        tasks.git(copy, "checkout", "--quiet", "--force", "--detach", commit)
        # The pull request's new tests are not the agent's: where a build compiles every test, they would break its own.
        tasks.git(copy, "clean", "--quiet", "--force", "--", *task["tests"])
        if own:
            tasks.git(copy, "restore", f"--source={ran}", "--worktree", "--", *own)
        found[commit] = recipes.test(recipe, copy, own, log) if own else {}
    at_start, at_merge = found[task["start"]], found[task["merge"]]
    new = sorted({*(at_start or {}), *(at_merge or {})} - set(before or {}))
    return {"built": True, "solved": passed == len(wanted) and not regressions, "passed": passed, "of": len(wanted), "regressions": regressions, "removed": removed,
            "own": {"files": len(own), "new": len(new), "fail_at_start": None if at_start is None else sum(at_start.get(name) == "failed" for name in new),
                    "pass_at_merge": None if at_merge is None else sum(at_merge.get(name) == "passed" for name in new)}}
