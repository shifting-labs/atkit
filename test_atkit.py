"""Run with `python -m unittest` from the repository's root."""

import contextlib
from collections import Counter
from datetime import datetime, timedelta, timezone
from fractions import Fraction
import io
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request

import atkit
from atkit import change, claude_code, cli, codex, events, experiments, guard, judge, kept, lanes, marking, out, page, recipes, runs, scoring, sources, stages, tasks, writer

# No test reads this machine's own Codex logs or AtKit's own folder: a test that wants some makes its own.
os.environ["CODEX_HOME"] = str(Path(__file__).with_name("no codex here"))
os.environ["ATKIT_HOME"] = str(Path(__file__).with_name("no atkit here"))
sources.places = lambda: []  # nor searches this machine's folders

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
EXAMPLES = Path(__file__).parent / "examples" / "events"
GOOD = {"check": "passed", "tests": "not weakened", "again": "left alone", "merged": "merged as it was", "follow_up": "none"}


def at(seconds):
    return START + timedelta(seconds=seconds)


def call(name, start, end, task="t", **ended):
    identity = f"{name}-{start}"
    return [{"kind": "call_start", "task": task, "turn": 1, "at": at(start), "id": identity, "type": "command", "name": name},
            {"kind": "call_end", "task": task, "turn": 1, "at": at(end), "id": identity, **ended}]


def result(seconds=100, task="t", **fields):
    return {"kind": "result", "task": task, "turn": 1, "at": at(seconds), "ready": True, **fields}


def message(seconds, task="t"):
    return {"kind": "message", "task": task, "turn": 1, "at": at(seconds), "mode": "start"}


class TestLabel(unittest.TestCase):
    def test_all_good_signs_make_a_result_kept(self):
        self.assertEqual(atkit.label(GOOD), "kept")

    def test_a_strong_bad_sign_decides_first(self):
        for bad in ({"merged": "reverted"}, {"merged": "reworked"}, {"check": "failed"}):
            self.assertEqual(atkit.label({**GOOD, **bad}), "not kept")

    def test_anything_else_is_not_clear(self):
        for unsure in ({"merged": "not merged yet"}, {"check": "none ran"}, {"tests": "weakened"}, {"again": "changed again"}, {"merged": "not known"}):
            self.assertEqual(atkit.label({**GOOD, **unsure}), "not clear")

    def test_a_later_message_counts_only_where_no_call_names_its_files(self):
        # With the files known and left alone, a later message is new work and does not keep the result from holding up.
        self.assertEqual(atkit.label({**GOOD, "follow_up": "came"}), "kept")
        self.assertEqual(atkit.label({**GOOD, "again": "not known", "follow_up": "none"}), "kept")
        self.assertEqual(atkit.label({**GOOD, "again": "not known", "follow_up": "came"}), "not clear")
        self.assertEqual(atkit.label({**GOOD, "again": "not known", "follow_up": "not known"}), "not clear")


class TestCheck(unittest.TestCase):
    def check(self, *calls):
        return kept.check([event for one in calls for event in one], result())

    def test_a_test_that_passes_after_the_last_write(self):
        self.assertEqual(self.check(call("edit", 10, 11, wrote=True), call("pytest", 20, 30, failed=False)), "passed")

    def test_a_test_that_ran_before_the_last_write_does_not_count(self):
        self.assertEqual(self.check(call("pytest", 20, 30, failed=False), call("edit", 40, 41, wrote=True)), "none ran")

    def test_a_test_the_work_broke_fails_it(self):
        # It passed before the last write and failed after it: the work broke it. The last test that counts decides.
        before, edit = call("pytest", 1, 5, failed=False), call("edit", 10, 11, wrote=True)
        self.assertEqual(self.check(before, edit, call("pytest", 40, 50, failed=True)), "failed")
        self.assertEqual(self.check(before, edit, call("pytest", 40, 50, failed=True), call("mvn", 60, 70, failed=False)), "passed")

    def test_the_check_says_what_it_rests_on(self):
        def told(*calls):
            words = {}
            kept.check([event for one in calls for event in one], result(), told=words)
            return words["check"]

        edit = call("edit", 10, 11, wrote=True)
        self.assertRegex(told(edit, call("pytest", 20, 30, failed=False)), r"^pytest passed at \d\d:\d\d after the last write at \d\d:\d\d\.$")
        self.assertRegex(told(call("pytest", 1, 5, failed=False), edit, call("pytest", 20, 30, failed=True)),
                         r"^pytest failed at \d\d:\d\d\. The same command passed at \d\d:\d\d, before the last write at \d\d:\d\d, so the work broke it\.$")
        self.assertRegex(told(edit, call("pytest", 20, 30, failed=True)), r"^pytest failed after the last write at \d\d:\d\d, but never passed before")
        self.assertRegex(told(edit, call("mvn", 20, 30, failed=False), call("pytest", 40, 50, failed=True)), r"^mvn passed at .*\. pytest failed after .*never passed")
        self.assertRegex(told(edit), r"^No build or test ran after the last write at \d\d:\d\d\.$")

    def test_a_test_that_never_passed_says_nothing_of_the_work(self):
        def ran(line, start, end, **ended):
            one = call("pytest", start, end, **ended)
            one[0]["line"] = line
            return one

        edit = call("edit", 10, 11, wrote=True)
        # It may have failed before the work began, so the checks before it decide, and with none nobody knows.
        self.assertEqual(self.check(edit, call("pytest", 40, 50, failed=True)), "not known")
        self.assertEqual(self.check(edit, ran("pytest tests/a.py", 20, 30, failed=False), ran("pytest", 40, 50, failed=True)), "passed")
        # It passed after the last write and failed with nothing written since: the work did not break it.
        self.assertEqual(self.check(edit, call("pytest", 20, 30, failed=False), call("pytest", 40, 50, failed=True)), "passed")
        # The same command is the same line: another one that passed before the work does not count for it.
        self.assertEqual(self.check(ran("pytest tests/a.py", 1, 5, failed=False), edit, ran("pytest", 40, 50, failed=True)), "not known")
        self.assertEqual(self.check(ran("pytest", 1, 5, failed=False), edit, ran("pytest", 40, 50, failed=True)), "failed")

    def test_no_call_says_whether_it_wrote(self):
        self.assertEqual(self.check(call("edit", 10, 11), call("pytest", 20, 30, failed=False)), "not known")

    def test_a_test_writing_its_own_caches_is_not_a_write(self):
        self.assertEqual(self.check(call("edit", 10, 11, wrote=True), call("pytest", 20, 30, failed=False, wrote=True)), "passed")

    def test_the_trial_ledger_counts_the_tries_behind_a_result(self):
        tries = [call("pytest", 1, 2, failed=False)]  # behind the task's earlier result, so not behind this one
        tries += [call("pytest", 10 * n, 10 * n + 5, failed=failed) for n, failed in enumerate((True, True, False, True, False), 2)]
        tries += [call("mvn", 80, 85, failed=True), call("mvn", 86, 87, failed=True), call("edit", 88, 89, wrote=True)]
        events = [event for one in tries for event in one]
        self.assertEqual(kept.trials(events, at(3), at(100)), {"mvn": {"runs": 2, "failed": 2}, "pytest": {"runs": 5, "failed": 3}})
        (first, second) = kept.results([*events, result(5), result(100)])
        self.assertEqual((first.trials, second.trials["pytest"]), ({"pytest": {"runs": 1, "failed": 0}}, {"runs": 5, "failed": 3}))
        self.assertEqual((cli.tried(second.trials), cli.tried(first.trials), cli.tried({})), ("7, 5 failed", "1", ""))
        self.assertEqual(out.tables([second])["results"]["rows"][0]["trials"]["mvn"], {"runs": 2, "failed": 2})

    def test_a_harness_can_mark_its_own_check(self):
        marked = call("verify.sh", 20, 30, failed=False)
        marked[0]["check"] = True
        self.assertEqual(self.check(call("edit", 10, 11, wrote=True), marked), "passed")

    def test_a_harness_that_says_a_call_is_no_check_is_believed(self):
        # The name alone would make it a check; the harness knows it was, say, sent to the background.
        unmarked = call("pytest", 20, 30, failed=False)
        self.assertEqual(self.check(call("edit", 10, 11, wrote=True), unmarked), "passed")
        unmarked[0]["check"] = False
        self.assertEqual(self.check(call("edit", 10, 11, wrote=True), unmarked), "none ran")

    def test_a_call_that_may_have_written_after_the_last_test(self):
        edit, passed, failed = call("edit", 10, 11, wrote=True), call("pytest", 20, 30, failed=False), call("pytest", 20, 30, failed=True)
        edit = [*call("pytest", 1, 5, failed=False), *edit]  # the test passed before the work, so its failure counts

        def later(kind="command", **ended):
            one = call("python", 40, 41, **ended)
            one[0]["type"] = kind
            return one

        # Nothing says whether these wrote, so the work may not be what the test saw. That goes for a test that failed too.
        for unsure in (later(), later("subagent"), later("a kind of the harness's own")):
            self.assertEqual(self.check(edit, passed, unsure), "not known")
            self.assertEqual(self.check(edit, failed, unsure), "not known")
            # A test that runs after it settles the matter, and one that ran before the last known write never counted.
            self.assertEqual(self.check(edit, unsure, call("pytest", 50, 60, failed=False)), "passed")
            self.assertEqual(self.check(passed, unsure, call("edit", 70, 71, wrote=True)), "none ran")
        # These did not write: the harness says so, or it is a tool and the tools that write say so.
        for sure in (later(wrote=False), later("tool"), later("tool", wrote=False)):
            self.assertEqual(self.check(edit, passed, sure), "passed")
            self.assertEqual(self.check(edit, failed, sure), "failed")
        # A call still running when the test started may have written after that.
        self.assertEqual(self.check(edit, call("python", 15, 25), passed), "not known")
        self.assertEqual(self.check(edit, call("python", 15, 20), passed), "passed")

    def test_a_test_after_the_result_does_not_count(self):
        self.assertEqual(self.check(call("edit", 10, 11, wrote=True), call("pytest", 120, 130, failed=False)), "none ran")


LINES = ("alpha = compute(1)", "beta = compute(2)", "gamma = compute(3)", "delta = compute(4)")
SKETCHED = "13a852f14a859409"  # the sketch of LINES[0]
EDITED = tuple(line.replace(")", "0)") for line in LINES)  # each line edited a little: compute(10) for compute(1)


def wrote(seconds, path, added=(), removed=(), task="t"):
    """A call that wrote a file, naming the lines it added and removed by their fingerprints, with the added ones' sketches."""
    events = call(f"edit{seconds}", seconds, seconds + 1, task=task, wrote=True)
    events[1].update(files=[path], added={path: [kept.fingerprint(line) for line in added]}, removed={path: [kept.fingerprint(line) for line in removed]},
                     sketches={kept.fingerprint(line): kept.sketch(line) for line in added})
    return events


class TestLines(unittest.TestCase):
    def again(self, *later, first=None):
        events = [*(first or wrote(10, "app.py", LINES[:3])), result(), *(event for one in later for event in one)]
        return next(atkit.results(events))

    def test_a_line_is_followed_by_its_text_and_not_its_indentation(self):
        self.assertEqual(kept.fingerprint("    alpha = compute(1)"), kept.fingerprint("alpha = compute(1)\n"))
        self.assertNotEqual(kept.fingerprint("alpha = compute(1)"), kept.fingerprint("alpha = compute(2)"))
        self.assertEqual([kept.fingerprint(short) for short in ("}", "    else:", "")], [None, None, None])
        self.assertEqual(len(kept.prints("alpha = compute(1)\n}\n  alpha = compute(1)\n")), 1)

    def test_a_fingerprint_is_the_same_in_every_language(self):
        # Values for a harness in another language to check its own against.
        self.assertEqual(kept.fingerprint("alpha = compute(1)"), "d6923c8599")
        self.assertEqual(kept.fingerprint(" \t\v\falpha = compute(1) \r\n"), "d6923c8599")
        # Only those characters are taken off, and only a line feed ends a line, whatever else Python calls a space or a line's end.
        self.assertNotEqual(kept.fingerprint("\u00a0alpha = compute(1)"), "d6923c8599")
        for inside in ("\r", "\f", "\v", "\x1c", "\x85", "\u2028"):
            self.assertEqual(kept.prints(f"alpha = {inside}compute(1)\n"), {kept.fingerprint(f"alpha = {inside}compute(1)")}, repr(inside))
        # A character outside the basic plane counts once, and half of one, which no text should hold, stops nothing.
        self.assertEqual((kept.fingerprint("\U0001f600" * 7), kept.fingerprint("\U0001f600" * 8) is None), (None, False))
        self.assertEqual(kept.fingerprint("alpha = \ud83d"), kept.fingerprint("alpha = ?"))

    def test_other_parts_of_the_file_changing_later_leave_the_result_alone(self):
        self.assertEqual(self.again(wrote(200, "app.py", ["something else entirely"])).signals["again"], "left alone")
        self.assertEqual(self.again().signals["again"], "left alone")

    def test_a_line_s_sketch_is_the_same_in_every_language_and_near_after_a_little_edit(self):
        # A value for a harness in another language to check its own against.
        self.assertEqual(kept.sketch("alpha = compute(1)"), SKETCHED)
        self.assertEqual(kept.sketch(" \talpha = compute(1)\r\n"), SKETCHED)
        self.assertEqual([kept.sketch(short) for short in ("}", "    else:")], [None, None])
        self.assertLessEqual(kept.apart(SKETCHED, kept.sketch(EDITED[0])), kept.NEAR)
        self.assertGreater(min(kept.apart(SKETCHED, kept.sketch(other)) for other in ("a better alpha line", "result = fetch_from_server()")), kept.NEAR)
        # Lines alike are each their own: one edited copy stands for one line, the nearest.
        marks = {kept.fingerprint(line): kept.sketch(line) for line in LINES}
        self.assertEqual(kept.twins(set(marks), marks, {"copy": kept.sketch(EDITED[0])}), {kept.fingerprint(LINES[0]): "copy"})

    def test_lines_a_git_command_brings_in_are_not_the_work_s_own(self):
        def git(seconds, line, added=(), removed=()):
            events = wrote(seconds, "app.py", added, removed)
            events[0]["line"] = line
            return events

        mine = {kept.fingerprint(line) for line in LINES[:2]}
        # A cherry-pick brings in another session's lines: only the lines the work wrote itself are its own.
        picked = [*wrote(10, "app.py", LINES[:2]), *git(20, "cd /x && git -C /x cherry-pick 4f2a9c1", LINES[2:]), result()]
        self.assertEqual(kept.lines_of(picked, None, at(100)), {"app.py": mine})
        # A stash taken and put back brings back the work's own lines, and they still count.
        stashed = [*wrote(10, "app.py", LINES[:2]), *git(20, "git stash", removed=LINES[:2]), *git(30, "git stash pop", LINES[:2]), result()]
        self.assertEqual(kept.lines_of(stashed, None, at(100)), {"app.py": mine})
        # A command that only names a git word in its text brings in nothing.
        self.assertEqual(kept.lines_of([*git(20, "echo 'merge the branch' > app.py", LINES[2:]), result()], None, at(100)), {"app.py": {kept.fingerprint(line) for line in LINES[2:]}})

    def test_more_than_half_of_its_lines_gone_later_makes_it_rewritten(self):
        one = self.again(wrote(200, "app.py", ["a better alpha line", "a better beta line"], LINES[:2]))
        self.assertEqual((one.signals["again"], one.label), ("rewritten", "not kept"))
        self.assertEqual((one.why["again"], one.why["rule"]), ("2 of its 3 lines were taken out again later in the task.",
                                                               "Not kept, because most of its lines were taken out again before it was committed."))
        # Two lines of four are not more than half.
        four = self.again(wrote(200, "app.py", [], LINES[:2]), first=wrote(10, "app.py", LINES))
        self.assertEqual(four.signals["again"], "left alone")
        # The same lines in another file are not this result's lines.
        self.assertEqual(self.again(wrote(200, "other.py", [], LINES[:3])).signals["again"], "left alone")

    def test_a_line_edited_a_little_is_still_there(self):
        # Each line changed by a character, as when a number is fixed: the work stays.
        edited = EDITED[:3]
        self.assertEqual(self.again(wrote(200, "app.py", edited, LINES[:3])).signals["again"], "left alone")
        # Edited a little and then taken out, it is gone.
        self.assertEqual(self.again(wrote(200, "app.py", edited, LINES[:3]), wrote(300, "app.py", [], edited)).signals["again"], "rewritten")
        # Without sketches nothing tells an edit from a new line.
        bare = wrote(200, "app.py", edited, LINES[:3])
        del bare[1]["sketches"]
        self.assertEqual(self.again(bare).signals["again"], "rewritten")

    def test_a_line_taken_out_and_put_back_is_still_there(self):
        self.assertEqual(self.again(wrote(200, "app.py", [], LINES[:2]), wrote(300, "app.py", LINES[:2])).signals["again"], "left alone")

    def test_a_line_taken_out_before_the_result_is_not_the_result_s(self):
        first = [*wrote(10, "app.py", LINES[:2]), *wrote(20, "app.py", [], LINES[1:2])]
        # Only the first line is the result's. Taking the second out again later touches nothing of it.
        self.assertEqual(self.again(wrote(200, "app.py", [], LINES[1:2]), first=first).signals["again"], "left alone")
        self.assertEqual(self.again(wrote(200, "app.py", [], LINES[:1]), first=first).signals["again"], "rewritten")


class TestFollowUp(unittest.TestCase):
    def test_follow_up(self):
        self.assertEqual(kept.follow_up([message(0)], result()), "none")
        self.assertEqual(kept.follow_up([message(0), message(200)], result()), "came")
        self.assertEqual(kept.follow_up([], result()), "not known")


class TestRepository(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.git("init", "--quiet", "--initial-branch=main")
        self.commit("base", {"app.py": "def add(a, b):\n    return a + b\n", "tests/test_app.py": "def test_add():\n    assert add(1, 2) == 3\n    assert add(0, 0) == 0\n",
                             "tests/test_smoke.py": "def test_smoke():\n    add(1, 1)\n"}, date="2025-12-01T00:00:00+00:00")

    def git(self, *arguments, date=None):
        dated = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date} if date else None
        done = subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *arguments],
                              capture_output=True, text=True, check=True, env=dated)
        return done.stdout.strip()

    def commit(self, subject, files, remove=(), date=None):
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        for name in remove:
            (self.repo / name).unlink()
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", subject, date=date)
        return self.git("rev-parse", "HEAD")

    def work(self, subject, files, remove=()):
        """A commit on a branch of its own, off the main branch."""
        self.git("checkout", "--quiet", "-b", subject.replace(" ", "-"), "main")
        name = self.commit(subject, files, remove)
        self.git("checkout", "--quiet", "main")
        return name

    def test_a_merged_commit_with_its_tests_kept(self):
        name = self.work("add sub", {"app.py": "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n",
                                     "tests/test_app.py": "def test_add():\n    assert add(1, 2) == 3\n    assert add(0, 0) == 0\n\n\ndef test_sub():\n    assert sub(3, 1) == 2\n"})
        self.assertEqual(kept.merged(self.repo, name, "main"), "not merged yet")
        self.git("merge", "--quiet", "--ff-only", "add-sub")
        self.assertEqual(kept.merged(self.repo, name, "main"), "merged as it was")
        self.assertEqual(kept.tests(self.repo, name), "not weakened")

    def test_a_rebased_copy_counts_as_merged(self):
        name = self.work("add doc", {"app.py": "def add(a, b):\n    \"\"\"Add.\"\"\"\n    return a + b\n"})
        self.commit("other work on main", {"notes.txt": "x\n"})
        self.git("cherry-pick", name)
        self.assertNotEqual(self.git("rev-parse", "HEAD"), name)
        self.assertEqual(kept.merged(self.repo, name, "main"), "merged as it was")

    def test_a_reverted_commit(self):
        name = self.work("add doc", {"app.py": "def add(a, b):\n    \"\"\"Add.\"\"\"\n    return a + b\n"})
        self.git("merge", "--quiet", "--ff-only", "add-doc")
        self.git("revert", "--no-edit", name)
        self.assertEqual(kept.merged(self.repo, name, "main"), "reverted")

    def test_weakened_tests(self):
        fewer = self.work("drop an assert", {"tests/test_app.py": "def test_add():\n    assert add(1, 2) == 3\n"})
        skipped = self.work("skip a test", {"tests/test_app.py": "import pytest\n\n\n@pytest.mark.skip\ndef test_add():\n    assert add(1, 2) == 3\n    assert add(0, 0) == 0\n"})
        # This file has no line an assertion pattern finds, so only its deletion says the tests were weakened.
        deleted = self.work("delete a test file", {}, remove=["tests/test_smoke.py"])
        for name in (fewer, skipped, deleted):
            self.assertEqual(kept.tests(self.repo, name), "weakened")

    def test_the_repository_s_own_default_branch_is_used(self):
        name = self.work("add doc", {"app.py": "def add(a, b):\n    \"\"\"Add.\"\"\"\n    return a + b\n"})
        self.git("merge", "--quiet", "--ff-only", "add-doc")
        self.assertEqual(kept.merged(self.repo, name), "merged as it was")  # a local main
        clone = tempfile.TemporaryDirectory()
        self.addCleanup(clone.cleanup)
        subprocess.run(["git", "clone", "--quiet", str(self.repo), clone.name], check=True, capture_output=True)
        subprocess.run(["git", "-C", clone.name, "branch", "--quiet", "-m", "main", "work"], check=True, capture_output=True)
        self.assertEqual(kept.default_branch(clone.name), "origin/main")  # where a merged pull request lands
        self.assertEqual(kept.merged(clone.name, name), "merged as it was")
        self.git("branch", "--quiet", "-m", "main", "trunk")
        kept.default_branch.cache_clear()
        self.assertEqual(kept.merged(self.repo, name), "not known")  # no main, no master and no remote

    def test_a_fork_s_work_has_to_reach_the_project(self):
        name = self.work("add doc", {"app.py": "def add(a, b):\n    \"\"\"Add.\"\"\"\n    return a + b\n"})
        fork = tempfile.TemporaryDirectory()
        self.addCleanup(fork.cleanup)
        subprocess.run(["git", "clone", "--quiet", str(self.repo), fork.name], check=True, capture_output=True)
        self.git("merge", "--quiet", "--ff-only", "add-doc")  # the project merges it; the fork's main stays behind
        for command in (["remote", "add", "upstream", str(self.repo)], ["fetch", "--quiet", "upstream"], ["remote", "set-head", "upstream", "--auto"]):
            subprocess.run(["git", "-C", fork.name, *command], check=True, capture_output=True)
        self.assertEqual(kept.default_branch(fork.name), "upstream/main")
        self.assertEqual(kept.merged(fork.name, name), "merged as it was")

    def uncommitted(self, *files, later=()):
        """A task that edits these files, passes its tests and ends at second 100 with no commit; `later` writes follow."""
        edit = call("edit", 10, 11, wrote=True)
        edit[1]["files"] = list(files)
        events = [message(0), *edit, *call("pytest", 20, 30, failed=False), result()]
        for number, name in enumerate(later):
            again = call(f"edit{number}", 200 + number, 201 + number, wrote=True)
            again[1]["files"] = [name]
            events += again
        return events

    def test_an_uncommitted_result_is_tied_to_the_first_later_commit_of_its_files(self):
        app = "def add(a, b):\n    return a + b  # %s\n"
        self.commit("before the result", {"app.py": app % 0}, date="2025-12-31T00:00:00+00:00")
        first = self.commit("the person commits it", {"app.py": app % 1}, date="2026-01-01T01:00:00+00:00")
        self.commit("more work", {"app.py": app % 2}, date="2026-01-02T00:00:00+00:00")
        (one,) = atkit.results(self.uncommitted("app.py"), repo=self.repo)
        self.assertEqual((one.commit, one.found, one.signals["again"]), (first, True, "left alone"))
        self.assertEqual((one.label, one.signals), ("kept", GOOD))
        # Why it is kept: the step of the rule first, then what each signal rests on, with no path in it.
        self.assertEqual(list(one.why), ["rule", "commit", "again", "check", "tests", "merged"])
        self.assertTrue(one.why["rule"].startswith("Kept, because a test passed after the last write"))
        self.assertEqual((one.why["commit"], one.why["merged"]), (f"AtKit found {first[:10]}, the commit that holds the most of its lines.", f"{first[:10]} is on main."))
        self.assertEqual(one.why["again"], "No later call wrote its files.")
        self.assertRegex(one.why["check"], r"^pytest passed at \d\d:\d\d after the last write")
        self.assertNotIn("app.py", str(one.why))
        self.assertEqual(out.tables([one])["results"]["rows"][0]["why"], one.why)
        # A result no commit holds says so, and what keeps it from being kept.
        (alone,) = atkit.results(self.uncommitted("notes.txt"), repo=self.repo)
        self.assertEqual((alone.why["commit"], alone.why["merged"]), ("No commit holds it that AtKit can find.", "With no commit there is nothing to read."))
        self.assertEqual(alone.why["rule"], "Not clear: no strong bad sign, but not every good one: tests not known, merged not known.")
        # A path given in full is found too, and one outside the repository ties nothing.
        self.assertEqual(next(atkit.results(self.uncommitted(str(self.repo / "app.py")), repo=self.repo)).commit, first)
        (outside,) = atkit.results(self.uncommitted("/elsewhere/app.py"), repo=self.repo)
        self.assertEqual((outside.commit, outside.found), (None, False))
        # A file outside the repository must not stop the search for the ones inside it.
        self.assertEqual(next(atkit.results(self.uncommitted("/elsewhere/app.py", "app.py"), repo=self.repo)).commit, first)

    def test_a_result_owns_only_the_files_written_since_the_result_before_it(self):
        first = self.commit("the person commits it", {"app.py": "def add(a, b):\n    return b + a\n"}, date="2026-01-01T01:00:00+00:00")
        notes = call("note", 200, 201, wrote=True)
        notes[1]["files"] = ["notes.txt"]
        one, two = atkit.results([*self.uncommitted("app.py"), *notes, result(300)], repo=self.repo)
        self.assertEqual((one.commit, one.signals["again"]), (first, "left alone"))
        # The second result wrote notes.txt alone, which no commit touches: the commit of app.py is not its commit.
        self.assertEqual((two.commit, two.found, two.signals["again"]), (None, False, "left alone"))

    def test_a_commit_of_lines_the_log_shows_written_keeps_the_check_after_them(self):
        code, other = str(self.repo / "app.py"), str(self.repo / "other.py")
        name = self.commit("work", {"app.py": "def add(a, b):\n    return a + b\n" + "\n".join(LINES[:2]) + "\n"})
        events, unsure = [message(0), *wrote(10, code, LINES[:2]), *call("pytest", 20, 30, failed=False)], call("python3", 40, 41)
        (one,) = atkit.results([*events, *unsure, result(commit=name)], repo=self.repo)
        # The command after the test may have written, but not the work the commit holds: the calls wrote all of it.
        self.assertEqual(one.signals["check"], "passed")
        self.assertRegex(one.why["check"], rf"^pytest passed at \d\d:\d\d after the last write at \d\d:\d\d\. Every line {name[:10]} changes was written by then")
        # Work written after the test that the commit leaves out is not the work it holds; work the commit holds is.
        self.assertEqual(next(atkit.results([*events, *wrote(50, other, LINES[2:]), result(commit=name)], repo=self.repo)).signals["check"], "passed")
        self.assertEqual(next(atkit.results([*events, *wrote(50, code, LINES[1:2]), result(commit=name)], repo=self.repo)).signals["check"], "none ran")
        # A line of the commit that no call wrote, a command's or a person's, leaves it not known.
        third = self.commit("more", {"app.py": "def add(a, b):\n    return a + b\n" + "\n".join(LINES[:3]) + "\n"})
        self.assertEqual(next(atkit.results([*events, *unsure, result(commit=third)], repo=self.repo)).signals["check"], "not known")
        self.assertIsNone(kept.traced(events, self.repo, third, at(100)))

    def test_a_check_in_a_later_turn_counts_and_a_commit_of_text_alone_needs_none(self):
        code, readme = str(self.repo / "app.py"), str(self.repo / "README.md")
        name = self.commit("work", {"app.py": "def add(a, b):\n    return a + b\n" + "\n".join(LINES[:2]) + "\n"})
        events = [message(0), *wrote(10, code, LINES[:2]), result(commit=name)]
        self.assertEqual(next(atkit.results(events, repo=self.repo)).signals["check"], "none ran")
        # The tests ran in a later turn, before the commit, and the calls had written all it holds by then.
        (one,) = atkit.results([*events, message(120), *call("pytest", 150, 160, failed=False)], repo=self.repo)
        self.assertEqual(one.signals["check"], "passed")
        # A commit that changes text documents alone, all written by the calls, needs no check to be kept.
        docs = self.commit("docs", {"README.md": "\n".join(LINES[2:]) + "\n"})
        (text,) = atkit.results([message(300), *wrote(310, readme, LINES[2:]), result(400, commit=docs)], repo=self.repo)
        self.assertEqual((text.signals["check"], text.label), ("not needed", "kept"))
        self.assertTrue(text.why["rule"].startswith("Kept, because its commit changes only text documents"))
        # One with a line no call wrote is not known to be that alone.
        self.assertEqual(next(atkit.results([message(300), *wrote(310, readme, LINES[2:3]), result(400, commit=docs)], repo=self.repo)).signals["check"], "none ran")

    def named(self, *lines):
        """The task of `uncommitted`, with its edit of app.py naming these lines as the ones it added."""
        events = self.uncommitted("app.py")
        events[2]["added"] = {"app.py": [kept.fingerprint(line) for line in lines]}
        return events

    def test_a_found_commit_that_lost_the_agent_s_lines_is_reworked(self):
        self.commit("the person commits it as it was", {"app.py": "\n".join(LINES[:3]) + "\n"}, date="2026-01-01T01:00:00+00:00")
        (whole,) = atkit.results(self.named(*LINES[:3]), repo=self.repo)
        self.assertEqual((whole.found, whole.signals["merged"], whole.label), (True, "merged as it was", "kept"))

    def test_a_found_commit_where_the_person_changed_the_lines(self):
        self.commit("the person rewrites two lines first", {"app.py": LINES[0] + "\nmy own beta line\nmy own gamma line\n"}, date="2026-01-01T01:00:00+00:00")
        (one,) = atkit.results(self.named(*LINES[:3]), repo=self.repo)
        self.assertEqual((one.found, one.signals["merged"], one.label), (True, "reworked", "not kept"))

    def test_a_later_commit_that_holds_none_of_the_lines_is_not_the_result_s_commit(self):
        # Another commit can touch the same file without holding the work: one from elsewhere, or one that drops the file.
        self.commit("someone else's change to the file", {"app.py": "nothing of the agent's here\n"}, date="2026-01-01T00:30:00+00:00")
        (alone,) = atkit.results(self.named(*LINES[:3]), repo=self.repo)
        self.assertEqual((alone.commit, alone.found, alone.signals["merged"]), (None, False, "not known"))
        mine = self.commit("the person commits the agent's work", {"app.py": "\n".join(LINES[:3]) + "\n"}, date="2026-01-01T01:00:00+00:00")
        (tied,) = atkit.results(self.named(*LINES[:3]), repo=self.repo)
        self.assertEqual((tied.commit, tied.found, tied.label), (mine, True, "kept"))

    def test_a_commit_the_agent_made_quietly_during_the_work_is_its_commit(self):
        # `git commit -q` prints no name, so the commit is looked for from the start of the work, and not only after it.
        mine = self.commit("the agent's quiet commit", {"app.py": "\n".join(LINES[:3]) + "\n"}, date=at(50).isoformat())
        (one,) = atkit.results(self.named(*LINES[:3]), repo=self.repo)
        self.assertEqual((one.commit, one.found, one.label), (mine, True, "kept"))

    def test_a_commit_from_before_the_work_is_not_its_commit(self):
        self.commit("the same lines, before the task began", {"app.py": "\n".join(LINES[:3]) + "\n"}, date="2025-12-31T23:00:00+00:00")
        (one,) = atkit.results(self.named(*LINES[:3]), repo=self.repo)
        self.assertEqual((one.commit, one.found), (None, False))

    def test_a_later_commit_that_holds_only_the_lines_as_they_were_before_the_work_is_not_its_commit(self):
        # The agent edits each line a little and nobody commits it. Someone else's later change to the file still holds
        # the lines as they were, as near the agent's as they ever were: they say nothing of the work.
        self.commit("the lines as they were", {"app.py": "\n".join(LINES[:3]) + "\n"}, date="2025-12-31T00:00:00+00:00")
        events = self.named(*EDITED[:3])
        events[2]["sketches"] = {kept.fingerprint(line): kept.sketch(line) for line in EDITED[:3]}
        self.commit("someone else adds a line", {"app.py": "\n".join(LINES[:3]) + "\nan unrelated line here\n"}, date="2026-01-01T01:00:00+00:00")
        (one,) = atkit.results(events, repo=self.repo)
        self.assertEqual((one.commit, one.found), (None, False))

    def test_the_files_of_a_commit_are_read_in_one_go(self):
        name = self.commit("files", {"a b.py": "one\ntwo\n", "dir/c.py": "three\n", "d.py": "caf\u00e9\n"})
        texts = kept.blobs(self.repo, name, ["gone.py", "a b.py", "dir", "dir/c.py", "d.py"])
        self.assertEqual(texts, {"a b.py": "one\ntwo\n", "dir/c.py": "three\n", "d.py": "caf\u00e9\n"})
        self.assertEqual(kept.blobs(self.repo, "0" * 40, ["d.py"]), {})

    def test_a_found_commit_that_deleted_the_file_holds_none_of_its_lines(self):
        self.commit("the person throws the file away", {}, remove=["app.py"], date="2026-01-01T01:00:00+00:00")
        (one,) = atkit.results(self.named(*LINES[:3]), repo=self.repo)
        self.assertEqual((one.found, one.signals["merged"]), (False, "not known"))

    def test_work_committed_in_pieces_is_tied_to_the_commit_that_holds_the_most_of_it(self):
        # Half of the work goes in first, with another change to the file, and the rest just after.
        self.commit("another change, with half of the work", {"app.py": "\n".join(LINES[:2]) + "\n"}, date="2026-01-01T00:30:00+00:00")
        whole = self.commit("the rest of the work", {"app.py": "\n".join(LINES) + "\n"}, date="2026-01-01T00:40:00+00:00")
        (one,) = atkit.results(self.named(*LINES), repo=self.repo)
        self.assertEqual((one.commit, one.signals["merged"], one.label), (whole, "merged as it was", "kept"))

    def test_work_in_a_file_its_commit_leaves_out_is_not_redone(self):
        # The agent also wrote a scratch file, which nobody commits: more than half of its lines are in no commit.
        scratch = ("scratch line number one", "scratch line number two", "scratch line number three", "scratch line number four")
        events = self.uncommitted("app.py", "scratch.py")
        events[2]["added"] = {"app.py": [kept.fingerprint(line) for line in LINES[:3]], "scratch.py": [kept.fingerprint(line) for line in scratch]}
        self.commit("the person commits app.py", {"app.py": "\n".join(LINES[:3]) + "\n"}, date="2026-01-01T01:00:00+00:00")
        (one,) = atkit.results(events, repo=self.repo)
        self.assertEqual((one.found, one.signals["merged"], one.label), (True, "merged as it was", "kept"))
        # The same where the agent committed it and the commit reached the main branch squashed.
        name = self.work("the agent's commit", {"app.py": "\n".join(LINES) + "\n"})
        self.commit("squashed", {"app.py": "\n".join(LINES) + "\n# squashed\n"})
        lines = {"app.py": {kept.fingerprint(line) for line in LINES}, "scratch.py": {kept.fingerprint(line) for line in scratch}}
        self.assertEqual(kept.merged(self.repo, name, "main", lines), "merged as it was")

    def test_a_file_its_commit_holds_still_counts_beside_one_it_leaves_out(self):
        # A person committed the agent's work with two of its three lines in app.py rewritten; the scratch file stays out.
        mine = self.commit("the person rewrites two lines", {"app.py": LINES[0] + "\nmy own beta line\nmy own gamma line\n"})
        lines = {"app.py": {kept.fingerprint(line) for line in LINES[:3]}, "scratch.py": {kept.fingerprint("scratch line number one")}}
        self.assertEqual(kept.merged(self.repo, mine, "main", lines, found=True), "reworked")

    def adds_lines(self):
        """A commit on the main branch, on the first of January, that only adds four lines to app.py."""
        return self.commit("the work adds four lines", {"app.py": "def add(a, b):\n    return a + b\n" + "\n".join(LINES) + "\n"}, date="2026-01-01T00:00:00+00:00")

    def test_a_revert_made_by_hand_is_found_by_its_lines(self):
        name = self.commit("the work changes a line and adds three", {"app.py": "def add(a, b):\n    return b + a\n" + "\n".join(LINES[:3]) + "\n"})
        self.assertEqual(kept.merged(self.repo, name, "main"), "merged as it was")
        # Put back as it was, with a line of its own besides, by a commit that says nothing of a revert.
        self.commit("tidy up app.py", {"app.py": "def add(a, b):\n    return a + b\n# a note of my own here\n"})
        self.assertEqual(kept.merged(self.repo, name, "main"), "reverted")
        # The same where the result's calls named its lines: the commit is still read for what the work took out.
        lines = {str(self.repo / "app.py"): kept.prints("    return b + a\n" + "\n".join(LINES[:3]))}
        self.assertEqual(kept.merged(self.repo, name, "main", lines=lines), "reverted")

    def test_the_first_commit_that_undoes_the_work_says_what_happened_to_it(self):
        name = self.adds_lines()
        self.commit("another way", {"app.py": "def add(a, b):\n    return a + b\nepsilon = other(1)\nzeta = other(2)\n"}, date="2026-01-02T00:00:00+00:00")
        self.commit("back again", {"app.py": "def add(a, b):\n    return a + b\n" + "\n".join(LINES) + "\n"}, date="2026-01-03T00:00:00+00:00")
        self.commit("drop it all", {"app.py": "def add(a, b):\n    return a + b\n"}, date="2026-01-04T00:00:00+00:00")
        self.assertEqual(kept.merged(self.repo, name, "main"), "replaced")

    def test_lines_taken_out_with_nothing_in_their_place_are_reverted(self):
        name = self.adds_lines()
        self.commit("drop half", {"app.py": "def add(a, b):\n    return a + b\n" + "\n".join(LINES[:2]) + "\n"}, date="2026-01-02T00:00:00+00:00")
        self.assertEqual(kept.merged(self.repo, name, "main"), "merged as it was")  # half is not more than half
        self.commit("drop the rest", {"app.py": "def add(a, b):\n    return a + b\n# one line of my own\n"}, date="2026-01-02T01:00:00+00:00")
        self.assertEqual(kept.merged(self.repo, name, "main"), "merged as it was")  # each took out half
        name = self.adds_lines()
        self.commit("drop it all", {"app.py": "def add(a, b):\n    return a + b\n# one line of my own\n"}, date="2026-01-03T00:00:00+00:00")
        self.assertEqual(kept.merged(self.repo, name, "main"), "reverted")

    def test_lines_taken_out_with_others_in_their_place_may_be_a_revert_or_new_work(self):
        name = self.adds_lines()
        self.commit("another way", {"app.py": "def add(a, b):\n    return a + b\nepsilon = other(1)\nzeta = other(2)\n"}, date="2026-01-02T00:00:00+00:00")
        self.assertEqual(kept.merged(self.repo, name, "main"), "replaced")
        self.assertEqual(kept.label({**GOOD, "merged": "replaced"}), "not clear")

    def test_lines_edited_a_little_later_are_not_taken_out(self):
        name = self.adds_lines()
        self.commit("fix a number in each", {"app.py": "def add(a, b):\n    return a + b\n" + "\n".join(EDITED) + "\n"}, date="2026-01-02T00:00:00+00:00")
        self.assertEqual(kept.merged(self.repo, name, "main"), "merged as it was")

    def test_a_revert_of_a_small_change_is_found(self):
        # The work's line and the old one it replaced are near each other. Putting the old one back is still a revert.
        name = self.commit("the work", {"app.py": "def add(a, b):\n    return a + b + 0\n"}, date="2026-01-01T00:00:00+00:00")
        self.commit("put it back", {"app.py": "def add(a, b):\n    return a + b\n"}, date="2026-01-02T00:00:00+00:00")
        self.assertEqual(kept.merged(self.repo, name, "main"), "reverted")

    def test_lines_taken_out_more_than_a_week_on_are_new_work(self):
        name = self.adds_lines()
        self.commit("drop it", {"app.py": "def add(a, b):\n    return a + b\n"}, date="2026-01-09T00:00:00+00:00")
        self.assertEqual(kept.merged(self.repo, name, "main"), "merged as it was")

    def test_a_changed_line_rewritten_later_is_new_work(self):
        # Changed on Monday and rewritten on Thursday for a new wish: nothing of the old is put back, so Monday's work was kept.
        name = self.commit("monday", {"app.py": "def add(a, b):\n    return b + a  # monday\n"}, date="2026-01-05T00:00:00+00:00")
        self.commit("thursday", {"app.py": "def add(a, b):\n    return sum((a, b))  # thursday\n"}, date="2026-01-08T00:00:00+00:00")
        self.assertEqual(kept.merged(self.repo, name, "main"), "merged as it was")

    def test_lines_moved_to_another_file_or_a_file_renamed_are_not_taken_out(self):
        name = self.adds_lines()
        self.commit("move them", {"app.py": "def add(a, b):\n    return a + b\n", "more.py": "\n".join(LINES) + "\n"}, date="2026-01-02T00:00:00+00:00")
        self.assertEqual(kept.merged(self.repo, name, "main"), "merged as it was")
        name = self.commit("the work adds a file", {"work.py": "\n".join(LINES) + "\n"}, date="2026-01-03T00:00:00+00:00")
        self.git("mv", "work.py", "renamed.py")
        self.git("commit", "--quiet", "--message", "rename it", date="2026-01-04T00:00:00+00:00")
        self.assertEqual(kept.merged(self.repo, name, "main"), "merged as it was")

    def test_clearing_away_far_more_than_the_work_is_new_work(self):
        name = self.adds_lines()
        part = {f"part{n}.py": "\n".join(f"part_{n}_line = value({k})" for k in range(5)) + "\n" for n in range(3)}
        self.commit("a part of the product", part, date="2026-01-01T12:00:00+00:00")
        self.commit("remove that part of the product", {"app.py": "def add(a, b):\n    return a + b\n"}, remove=list(part), date="2026-01-02T00:00:00+00:00")
        self.assertEqual(kept.merged(self.repo, name, "main"), "merged as it was")

    def test_a_commit_that_moves_lines_does_not_undo_itself(self):
        self.commit("four lines", {"app.py": "\n".join(LINES) + "\n"}, date="2025-12-31T00:00:00+00:00")
        name = self.commit("the work moves them", {"app.py": "\n".join(reversed(LINES)) + "\n"}, date="2026-01-01T00:00:00+00:00")
        self.assertEqual(kept.merged(self.repo, name, "main"), "merged as it was")

    def test_more_than_half_gone_is_reworked_and_exactly_half_is_not(self):
        self.commit("two lines of four changed", {"app.py": "\n".join(LINES[:2]) + "\nmy own gamma line\nmy own delta line\n"}, date="2026-01-01T01:00:00+00:00")
        self.assertEqual(next(atkit.results(self.named(*LINES[1:]), repo=self.repo)).signals["merged"], "reworked")  # two of three
        self.assertEqual(next(atkit.results(self.named(*LINES), repo=self.repo)).signals["merged"], "merged as it was")  # two of four
        self.assertEqual(next(atkit.results(self.named(*LINES[:2]), repo=self.repo)).signals["merged"], "merged as it was")  # none of two

    def test_a_commit_that_holds_the_lines_edited_a_little_holds_them(self):
        self.commit("the person fixes a number in each", {"app.py": "\n".join(EDITED[:3]) + "\n"}, date="2026-01-01T01:00:00+00:00")
        events = self.named(*LINES[:3])
        # Without sketches the commit holds none of the lines, and is not the result's.
        self.assertEqual(next(atkit.results(events, repo=self.repo)).found, False)
        events[2]["sketches"] = {kept.fingerprint(line): kept.sketch(line) for line in LINES[:3]}
        (one,) = atkit.results(events, repo=self.repo)
        self.assertEqual((one.found, one.signals["merged"], one.label), (True, "merged as it was", "kept"))
        # A line that is there as it was holds itself alone, and not also a lost line like it.
        self.commit("one line", {"one.py": EDITED[0] + "\n"}, date="2026-01-01T02:00:00+00:00")
        both = {kept.fingerprint(line): kept.sketch(line) for line in (EDITED[0], LINES[0])}
        self.assertEqual(kept.missing(self.repo, "HEAD", {"one.py": set(both)}, both), Fraction(1, 2))

    def test_a_line_is_the_same_in_git_as_in_the_events(self):
        odd = "alpha = \rcompute(1)\nbeta = \u2028compute(2)\ngamma = \x0ccompute(3) é\r\n"
        # A diff marks each line with + or -, so these two show as "+++counter" and "+-- a comment" there.
        odd += "++counter_value;\n-- a comment line\n"
        (self.repo / "odd.py").write_bytes(odd.encode())
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "odd lines")
        name = self.git("rev-parse", "HEAD")
        self.assertEqual((kept.missing(self.repo, name, {"odd.py": kept.prints(odd)}), len(kept.prints(odd))), (0, 5))
        self.assertEqual(kept.by_path(kept.changed(self.repo, name), "+"), {"odd.py": kept.prints(odd)})

    def test_the_judge_reads_the_subjects_of_the_week_s_commits_on_the_result_s_files(self):
        self.commit("fix the crash", {"app.py": "x = 1\n"}, date="2026-01-02T00:00:00+00:00")
        self.commit("something else", {"notes.txt": "x\n"}, date="2026-01-03T00:00:00+00:00")
        self.commit("much later", {"app.py": "x = 2\n"}, date="2026-01-20T00:00:00+00:00")
        one = atkit.Result("t1", 1, at(0), None, GOOD, "kept", files=("app.py",), repo=str(self.repo))
        self.assertEqual(judge.subjects(one), ["fix the crash"])
        self.assertEqual(judge.subjects(atkit.Result("t1", 1, at(0), None, GOOD, "kept", files=("app.py",))), [])

    def test_a_squash_merge_is_found_by_its_lines(self):
        name = self.work("four lines", {"app.py": "\n".join(LINES) + "\n"})
        self.assertEqual(kept.merged(self.repo, name), "not merged yet")
        self.commit("squashed with another change", {"app.py": "\n".join(LINES) + "\n", "notes.txt": "x\n"})
        self.assertEqual(kept.merged(self.repo, name), "merged as it was")
        # The branch is read as it stood when the work arrived. What is rewritten there later is new work.
        self.commit("half of it rewritten later", {"app.py": "\n".join(LINES[:2]) + "\nsomething else here\nand another line\n"})
        self.assertEqual(kept.merged(self.repo, name), "merged as it was")

    def test_a_later_change_to_lines_the_work_edited_is_not_where_it_arrived(self):
        self.commit("four lines", {"app.py": "\n".join(LINES) + "\n"})
        name = self.work("each edited a little", {"app.py": "\n".join(EDITED) + "\n"})
        moved = self.work("the same lines in another order", {"app.py": "\n".join(LINES[::-1]) + "\n"})
        # The main branch still holds the lines as they were, as near the work's as they ever were.
        self.commit("another change to the file", {"app.py": "\n".join(LINES) + "\nan unrelated line here\n"})
        self.assertEqual(kept.merged(self.repo, name), "not merged yet")
        # Lines the work only moved were there before it, and every later version of the file holds them.
        self.assertEqual(kept.merged(self.repo, moved), "not merged yet")
        self.commit("squashed", {"app.py": "\n".join(EDITED) + "\nan unrelated line here\n"})
        self.assertEqual(kept.merged(self.repo, name), "merged as it was")

    def test_a_squash_merge_that_changed_the_work_is_reworked(self):
        name = self.work("three lines", {"app.py": "\n".join(LINES[:3]) + "\n"})
        # Someone else's change to the file comes first and holds none of the work: it is not where the work arrived.
        self.commit("another change to the file", {"app.py": "nothing of the agent's here\n"})
        self.assertEqual(kept.merged(self.repo, name), "not merged yet")
        self.commit("squashed, with most of it changed", {"app.py": LINES[0] + "\nsomething else here\nand another line\n"})
        self.assertEqual(kept.merged(self.repo, name), "reworked")
        self.commit("the rest put back later", {"app.py": "\n".join(LINES[:3]) + "\n"})
        self.assertEqual(kept.merged(self.repo, name), "reworked")

    def test_lines_that_were_on_the_main_branch_before_the_work_are_not_its_arrival(self):
        self.commit("an old version with these lines", {"app.py": "\n".join(LINES) + "\n"}, date="2025-12-15T00:00:00+00:00")
        self.commit("the lines taken out", {"app.py": "def add(a, b):\n    return a + b\n"}, date="2025-12-20T00:00:00+00:00")
        name = self.work("the lines written again", {"app.py": "\n".join(LINES) + "\n"})
        self.assertEqual(kept.merged(self.repo, name), "not merged yet")

    def test_a_change_after_the_work_s_commit_is_new_work(self):
        self.commit("the person commits it as it was", {"app.py": "\n".join(LINES[:3]) + "\n"}, date="2026-01-01T01:00:00+00:00")
        events = self.named(*LINES[:3])
        # Rewritten two hours on, after the commit an hour on: the first work was kept, and this is new work.
        (after,) = atkit.results([*events, *wrote(7200, "app.py", removed=LINES[:2])], repo=self.repo)
        self.assertEqual((after.found, after.signals["again"], after.label), (True, "left alone", "kept"))
        # Rewritten before it was committed: the work did not stay as the agent left it.
        (before,) = atkit.results([*events, *wrote(200, "app.py", removed=LINES[:2])], repo=self.repo)
        self.assertEqual((before.found, before.signals["again"], before.label), (True, "rewritten", "not kept"))
        # The same holds for a commit the agent made itself, and to the very second of the commit.
        own = self.commit("the agent's own commit", {"app.py": "\n".join(LINES[:3]) + "\n# more\n"}, date="2026-01-01T00:03:20+00:00")
        mine = [*wrote(10, "app.py", LINES[:3]), *call("pytest", 20, 30, failed=False), result(commit=own)]
        # (A write that starts at second 199 ends at second 200, the second of the commit.)
        self.assertEqual(next(atkit.results([*mine, *wrote(199, "app.py", removed=LINES[:2])], repo=self.repo)).signals["again"], "rewritten")
        self.assertEqual(next(atkit.results([*mine, *wrote(200, "app.py", removed=LINES[:2])], repo=self.repo)).signals["again"], "left alone")
        self.assertEqual(kept.committed(self.repo, own), at(200))
        self.assertIsNone(kept.committed(self.repo, "0" * 40))

    def test_a_commit_s_time_is_read_whatever_its_zone(self):
        for date in ("2026-01-01T00:03:20+00:00", "2026-01-01T08:03:20+08:00", "2025-12-31T18:33:20-05:30"):
            self.assertEqual(kept.committed(self.repo, self.commit(date, {"app.py": date}, date=date)), at(200), date)

    def test_a_commit_long_after_the_result_is_not_its_commit(self):
        self.commit("a month later", {"app.py": "def add(a, b):\n    return b + a\n"}, date="2026-02-01T00:00:00+00:00")
        (one,) = atkit.results(self.uncommitted("app.py"), repo=self.repo)
        self.assertEqual((one.commit, one.found, one.label), (None, False, "not clear"))

    def test_a_result_whose_files_were_changed_again_before_its_commit_is_flagged(self):
        later = self.commit("the later state", {"app.py": "def add(a, b):\n    return b + a\n"}, date="2026-01-01T01:00:00+00:00")
        (again,) = atkit.results(self.uncommitted("app.py", later=["app.py"]), repo=self.repo)
        self.assertEqual((again.signals["again"], again.commit, again.found, again.label), ("changed again", later, True, "not clear"))
        # A write to the same file after that commit is new work.
        after = call("edit9", 7200, 7201, wrote=True)
        after[1]["files"] = ["app.py"]
        self.assertEqual(next(atkit.results([*self.uncommitted("app.py"), *after], repo=self.repo)).signals["again"], "left alone")
        (other,) = atkit.results(self.uncommitted("app.py", later=["notes.txt"]), repo=self.repo)
        self.assertEqual((other.signals["again"], other.found), ("left alone", True))
        # With no call naming its files, nothing can be said about them.
        self.assertEqual(next(atkit.results([message(0), *call("edit", 10, 11, wrote=True), result()], repo=self.repo)).signals["again"], "not known")

    def beside(self):
        """A folder that lies in no repository, as an agent's notes and scratch files do."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return Path(folder.name)

    def test_a_note_written_beside_the_work_is_not_the_work(self):
        code, note = str(self.repo / "app.py"), str(self.beside() / "gone" / "notes.md")
        events = [*wrote(10, code, LINES[:3]), *call("pytest", 20, 30, failed=False), *wrote(40, note, ["a note about the work", "and one more line of it"]), result()]
        (one,) = atkit.results(events, repo=self.repo)
        # The note came after the test and cannot undo it, and it is not among the result's files.
        self.assertEqual((one.signals["check"], one.files), ("passed", (code,)))
        # Its lines are not followed: the note rewritten later is no sign that the work was.
        rewrote_note = [*events, *wrote(200, note, removed=["a note about the work", "and one more line of it"])]
        self.assertEqual(next(atkit.results(rewrote_note, repo=self.repo)).signals["again"], "left alone")
        # And a long note does not hide that the code was rewritten.
        long_note = [*wrote(5, note, [f"line {number} of a long note" for number in range(20)]), *events, *wrote(200, code, removed=LINES[:2])]
        self.assertEqual(next(atkit.results(long_note, repo=self.repo)).signals["again"], "rewritten")
        # A call that wrote the code and a note in one go wrote the work, and so did one that names no file at all.
        both = wrote(40, code)
        both[1]["files"] = [note, code]
        for last in (both, call("edit", 40, 41, wrote=True)):
            self.assertEqual(next(atkit.results([*events[:4], *last, result()], repo=self.repo)).signals["check"], "none ran")
        # The files tell the repository by themselves, with none named.
        self.assertEqual(next(atkit.results(events)).signals["check"], "passed")
        # Where no file lies in a repository there is no telling a scratch file from the work, so every write counts.
        plain = self.beside()
        nowhere = [*wrote(10, str(plain / "app.py"), LINES[:3]), *call("pytest", 20, 30, failed=False), *wrote(40, str(plain / "scratch.py"), ["a note about the work"]), result(implied=True)]
        (unknown,) = atkit.results(nowhere)
        self.assertEqual((unknown.signals["check"], unknown.repo, len(unknown.files)), ("none ran", None, 2))
        # A text document is read by no test, so writing one after the test leaves the test standing.
        nowhere[4:6] = wrote(40, str(plain / "notes.md"), ["a note about the work"])
        self.assertEqual(next(atkit.results(nowhere)).signals["check"], "passed")

    def test_a_file_in_another_repository_is_work_and_a_result_of_notes_alone_names_no_file(self):
        other = self.beside()
        subprocess.run(["git", "-C", str(other), "init", "--quiet"], check=True)
        elsewhere = [*wrote(10, str(self.repo / "app.py"), LINES[:3]), *call("pytest", 20, 30, failed=False), *wrote(40, str(other / "lib.py"), LINES[3:]), result()]
        self.assertEqual(next(atkit.results(elsewhere, repo=self.repo)).signals["check"], "none ran")
        note = str(self.beside() / "notes.md")
        alone = next(atkit.results([*wrote(10, note, LINES[:3]), result(), *wrote(200, note, removed=LINES[:3])], repo=self.repo))
        self.assertEqual((alone.files, alone.signals["again"], alone.label), ((), "not known", "not clear"))
        # A path from the repository's root lies in it, and a folder that is gone is looked for by what is left of it.
        self.assertEqual([kept.is_work(path) for path in ("app.py", str(self.repo / "gone" / "deep" / "app.py"), note, str(other / "lib.py"))], [True, True, False, True])
        # A path from the root belongs to the result's repository, whatever the folder the report is run in ignores.
        self.assertTrue(kept.is_work("build/app.py"))

    def ignoring(self, *patterns):
        (self.repo / ".gitignore").write_text("".join(pattern + "\n" for pattern in patterns))
        self.git("add", ".gitignore")
        self.git("commit", "--quiet", "--message", "ignore")

    def test_a_file_its_repository_ignores_is_a_note(self):
        self.commit("a log that is kept all the same", {"kept.log": "one line of the log\n"})
        self.ignoring(".notes/", "*.log")
        code, note = str(self.repo / "app.py"), str(self.repo / ".notes" / "plan.md")
        events = [*wrote(10, code, LINES[:3]), *call("pytest", 20, 30, failed=False), *wrote(40, note, ["a note about the work", "and one more line of it"]), result()]
        (one,) = atkit.results(events, repo=self.repo)
        self.assertEqual((one.signals["check"], one.files), ("passed", (code,)))
        rewrote_note = [*events, *wrote(200, note, removed=["a note about the work", "and one more line of it"])]
        self.assertEqual(next(atkit.results(rewrote_note, repo=self.repo)).signals["again"], "left alone")
        self.assertEqual(list(atkit.results([*wrote(10, note, LINES), result(implied=True)], repo=self.repo)), [])
        # A file git tracks is work whatever pattern it matches, and so is a new file no pattern matches.
        root = kept.toplevel(str(self.repo))
        self.assertEqual([kept.home(str(self.repo / name)) for name in ("kept.log", "new.py", "other.log", ".notes/deep/plan.md")], [root, root, None, None])

    def test_the_files_of_a_repository_are_asked_about_in_one_go(self):
        self.ignoring("*.log")
        asked, real = [], kept.run

        def counted(repo, *arguments, given=None):
            asked.append(arguments[0])
            return real(repo, *arguments, given=given)
        self.addCleanup(setattr, kept, "run", real)
        kept.run = counted
        twice = str(self.repo / "sub" / ".." / "new.py")  # the same file, named another way
        names = [str(self.repo / name) for name in ("app.py", "new.py", "run.log")] + [twice]
        root = kept.toplevel(str(self.repo))
        self.assertEqual(kept.repository({}, names), root)
        self.assertEqual([kept.home(name) for name in names], [root, root, None, root])
        self.assertEqual(asked.count("check-ignore"), 1)

    def test_a_result_s_repository_is_where_its_files_lie(self):
        # A second checkout in a folder the first one ignores, as an agent's own worktrees are kept. The session was
        # asked in the first, and worked in the second.
        self.ignoring(".trees/")
        tree = self.repo / ".trees" / "w"
        self.git("worktree", "add", "--quiet", "-b", "w", str(tree))
        (tree / "app.py").write_text("def add(a, b):\n    return a + b\n" + "".join(line + "\n" for line in LINES))
        subprocess.run(["git", "-C", str(tree), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "commit", "--quiet", "--all", "--message", "the work"],
                       check=True, env={**os.environ, "GIT_AUTHOR_DATE": "2026-01-01T01:00:00+00:00", "GIT_COMMITTER_DATE": "2026-01-01T01:00:00+00:00"})
        work = self.git("rev-parse", "w")
        events = [*wrote(10, str(tree / "app.py"), LINES), *call("pytest", 20, 30, failed=False), result(repo=str(self.repo))]
        (one,) = atkit.results(events)
        self.assertEqual((Path(one.repo).resolve(), one.commit, one.found, one.signals["merged"]), (tree.resolve(), work, True, "not merged yet"))
        self.git("merge", "--quiet", "--ff-only", "w")
        self.assertEqual(next(atkit.results(events)).label, "kept")
        # Most of the lines decide, the folder it was asked in wins a tie, and a note has no say.
        other = self.beside()
        subprocess.run(["git", "-C", str(other), "init", "--quiet"], check=True)
        here, there, note = str(self.repo / "app.py"), str(other / "lib.py"), str(self.beside() / "notes.md")

        def where(*writes, asked=self.repo):
            return Path(next(atkit.results([*(event for one in writes for event in one), result(repo=str(asked))])).repo).resolve()

        self.assertEqual(where(wrote(10, here, LINES[:1]), wrote(11, there, LINES[1:]), wrote(12, note, LINES)), other.resolve())
        self.assertEqual(where(wrote(10, here, LINES[:2]), wrote(11, there, LINES[2:]), wrote(12, note, LINES)), self.repo.resolve())
        self.assertEqual(where(wrote(10, there, LINES[:2]), wrote(11, here, LINES[2:])), self.repo.resolve())
        self.assertEqual(where(wrote(10, there, LINES[:2]), wrote(11, here, LINES[2:]), asked=other), other.resolve())
        self.assertEqual(where(wrote(10, here), wrote(11, there), wrote(12, str(other / "more.py"))), other.resolve())

    def test_a_result_implied_by_notes_alone_is_none(self):
        note, code = str(self.beside() / "notes.md"), str(self.repo / "app.py")

        def results(*events, repo=True):
            return [(one.at, one.files) for one in atkit.results([event for one in events for event in (one if isinstance(one, list) else [one])], repo=self.repo if repo else None)]

        # The agent claimed nothing: its turn ended after a note changed, and a note is no work on a repository.
        self.assertEqual(results(wrote(10, note, LINES), result(implied=True)), [])
        # The work after it is still a result, with its own files alone.
        self.assertEqual(results(wrote(10, note, LINES), result(implied=True), wrote(150, code, LINES), wrote(160, note), result(200, implied=True)), [(at(200), (code,))])
        # A claim the agent made itself stays a result, whatever it wrote.
        self.assertEqual(results(wrote(10, note, LINES), result()), [(at(100), ())])
        # Where no call names its files there is nothing to tell notes by, nor where no repository is known.
        self.assertEqual(results(call("edit", 10, 11, wrote=True), result(implied=True)), [(at(100), ())])
        self.assertEqual(results(wrote(10, note, LINES), result(implied=True), repo=False), [(at(100), (note,))])
        # Lines named without their files are enough to know the work by.
        lines_alone = wrote(10, "app.py", LINES)
        del lines_alone[1]["files"]
        self.assertEqual(results(lines_alone, result(implied=True)), [(at(100), ("app.py",))])
        note_lines_alone = wrote(10, note, LINES)
        del note_lines_alone[1]["files"]
        self.assertEqual(results(note_lines_alone, result(implied=True)), [])
        # And files named without their lines.
        self.assertEqual(results(wrote(10, code), result(implied=True)), [(at(100), (code,))])

    def standing(self, commit=None, merged="not known", again="left alone", repo=True, task="t", seconds=0):
        return atkit.Result(task, 1, at(seconds), commit, {**GOOD, "merged": merged, "again": again}, "not clear", repo=str(self.repo) if repo else None)

    def test_stages_are_worked_out_from_the_repository_where_none_is_named(self):
        self.git("checkout", "--quiet", "-b", "side", "main")
        name = self.commit("on a branch", {"app.py": "def add(a, b):\n    return a + b + 0\n"}, date="2026-01-03T00:00:00+00:00")
        self.git("checkout", "--quiet", "main")
        results = [self.standing(task="never committed"), self.standing(name, "not merged yet", task="on a branch"), self.standing(name, "merged as it was", task="landed", seconds=50)]
        day = 86400
        self.assertEqual(atkit.standing(results, at(5 * day)), [atkit.Progress("never committed", "not committed", at(0), "stuck"), atkit.Progress("landed", "merged", at(50), "done"),
                                                              atkit.Progress("on a branch", "committed", at(2 * day), "stuck")])
        # Work is stuck when nothing moved it for more than two days: from the result where it has no commit, and from
        # the commit where it has one.
        self.assertEqual([one.state for one in atkit.standing(results, at(2 * day))], ["moving", "done", "moving"])
        self.assertEqual([one.state for one in atkit.standing(results, at(2 * day + 1))], ["stuck", "done", "moving"])
        self.assertEqual([one.state for one in atkit.standing(results, at(4 * day + 1))], ["stuck", "done", "stuck"])
        self.assertEqual([one.state for one in atkit.standing(results, at(9 * day), after=timedelta(days=30))], ["moving", "done", "moving"])
        # Work that was changed again, reworked or reverted is no longer on its way, and of work that names no file
        # or no repository nothing can be said.
        away = [self.standing(again="rewritten"), self.standing(again="changed again"), self.standing(again="not known"), self.standing(repo=False),
                self.standing(name, "reworked"), self.standing(name, "reverted"), self.standing(name, "not known")]
        self.assertEqual(atkit.standing(away, at(5 * day)), [])

    def test_the_report_works_the_stages_out_for_a_task_that_names_none(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)

        def write(name, *events):
            lines = ['{"format": "atkit", "version": 1}'] + [json.dumps({**event, "task": name, "at": event["at"].isoformat()}) for event in events]
            (Path(folder.name) / f"{name}.jsonl").write_text("\n".join(lines) + "\n")

        write("plain", *wrote(10, "app.py", LINES[:3]), result(), *wrote(110, "app.py", ["one more line of it"]), result(200))
        write("staged", *wrote(10, "app.py", LINES[:3]), result(), stage(150, "review"))
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(cli.main(["report", folder.name, "--repo", str(self.repo)]), 0)
        # The task that names its stage is one piece of work. In the other, each result is one, and neither was committed.
        self.assertRegex(printed.getvalue(), r"Work by its stage\s+3\n  moving\s+0\n  stuck\s+3\n  done\s+0\n  stuck share\s+100%")
        # The longest in its stage comes first, whichever way its stage was known.
        self.assertRegex(printed.getvalue(), r"\nStuck work  Stage\s+Days there\nplain\s+not committed\s+\d+\nstaged\s+review\s+\d+\nplain\s+not committed\s+\d+\n")
        patient = io.StringIO()
        with contextlib.redirect_stdout(patient):
            cli.main(["report", folder.name, "--repo", str(self.repo), "--stuck", "99999"])
        self.assertRegex(patient.getvalue(), r"Work by its stage\s+3\n  moving\s+3\n  stuck\s+0\n")

    def test_a_commit_the_repository_does_not_have(self):
        self.assertEqual(kept.merged(self.repo, "0" * 40, "main"), "not known")
        self.assertEqual(kept.tests(self.repo, "0" * 40), "not known")

    def test_a_result_that_was_kept_end_to_end(self):
        name = self.work("add doc", {"app.py": "def add(a, b):\n    \"\"\"Add.\"\"\"\n    return a + b\n"})
        self.git("merge", "--quiet", "--ff-only", "add-doc")
        events = [message(0), *call("edit", 10, 11, wrote=True), *call("pytest", 20, 30, failed=False), result(commit=name)]
        (one,) = atkit.results(events, repo=self.repo)
        # No call here names its files, so the rule falls back on whether the person wrote again.
        self.assertEqual((one.label, one.signals), ("kept", {**GOOD, "again": "not known"}))
        self.assertEqual(next(atkit.results([*events, message(200)], repo=self.repo)).label, "not clear")
        # Without the repository the same result cannot be called kept.
        self.assertEqual(next(atkit.results(events)).label, "not clear")
        # A result may name its own repository, as a reader of an agent's logs does.
        own = [*events[:-1], result(commit=name, repo=str(self.repo))]
        self.assertEqual(next(atkit.results(own)).label, "kept")
        # A result knows where it was made and what it wrote, for the person who labels it by hand.
        lines_alone = wrote(5, "lib/util.py", LINES)
        del lines_alone[1]["files"]  # a harness may name a call's lines and leave its files out
        named = next(atkit.results([*lines_alone, *wrote(6, "app.py"), *events], repo=self.repo / "tests"))
        self.assertEqual((Path(named.repo).resolve(), named.files), (self.repo.resolve(), ("app.py", "lib/util.py")))
        self.assertEqual((one.files, next(atkit.results(events)).repo), ((), None))


class TestCalls(unittest.TestCase):
    def test_runs_failures_and_seconds_by_name(self):
        ended = lambda one, **more: [one[0], {**one[1], **more}]
        events = [*call("pytest", 0, 10, failed=False), *call("pytest", 20, 50, failed=True), *ended(call("rg", 60, 61, failed=True), exit=1),
                  call("mvn", 70, 80)[0],  # never ended, so it is not a run
                  *call("edit", 0, 5, task="u", failed=False)]
        table = atkit.calls(events)
        self.assertEqual(list(table)[0], ("command", "pytest"))  # the most runs first
        self.assertEqual(table[("command", "pytest")], {"runs": 2, "failed": 1, "nothing": 0, "seconds": 40.0})
        # A search that found nothing is counted on its own and not as a failure.
        self.assertEqual(table[("command", "rg")], {"runs": 1, "failed": 0, "nothing": 1, "seconds": 1.0})
        self.assertNotIn(("command", "mvn"), table)
        self.assertEqual(table[("command", "edit")]["runs"], 1)


class TestWindow(unittest.TestCase):
    def files(self, *events):
        return [(one.at, one.files) for one in atkit.results(events)]

    def test_a_report_that_work_is_not_ready_ends_no_result(self):
        first, second = wrote(10, "app.py", LINES), wrote(60, "other.py", LINES)
        # The work done before the agent said it was not ready is a part of what it then called ready.
        self.assertEqual(self.files(*first, result(50, ready=False), result(100)), [(at(100), ("app.py",))])
        self.assertEqual(self.files(*first, result(50, ready=False), *second, result(100)), [(at(100), ("app.py", "other.py"))])
        # What was called ready before is a result of its own.
        self.assertEqual(self.files(*first, result(50), *second, result(100)), [(at(50), ("app.py",)), (at(100), ("other.py",))])
        self.assertEqual(self.files(*first, result(50), result(55, ready=False), *second, result(100)), [(at(50), ("app.py",)), (at(100), ("other.py",))])


class TestStream(unittest.TestCase):
    def test_results_come_one_task_at_a_time(self):
        def source():
            yield from (message(0, task="a"), result(task="a"), message(0, task="b"))
            raise AssertionError("read further than the first task needed")

        self.assertEqual(next(atkit.results(source())).task, "a")

    def test_a_task_that_comes_back_is_refused(self):
        with self.assertRaisesRegex(ValueError, "the events of task 'a' do not come together"):
            list(atkit.results([message(0, task="a"), message(0, task="b"), result(task="a")]))


class TestRead(unittest.TestCase):
    def folder(self, files):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name, lines in files.items():
            (Path(folder.name) / name).write_text("\n".join(lines) + "\n")
        return folder.name

    def write(self, *lines):
        return self.folder({"t.jsonl": lines})

    def test_events_come_back_in_order_with_their_times(self):
        events = list(atkit.read(self.write('{"format": "atkit", "version": 1}',
                                            '{"kind": "result", "task": "t", "turn": 1, "at": "2026-01-01T00:01:40Z", "ready": true}',
                                            '{"kind": "message", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "mode": "start"}')))
        self.assertEqual([event["kind"] for event in events], ["message", "result"])
        self.assertEqual(events[1]["at"], at(100))

    def test_what_is_not_an_event_is_named_by_file_and_line(self):
        header = '{"format": "atkit", "version": 1}'
        for lines, said in (((header, "not json"), "t.jsonl:2: not JSON"),
                            (('{"kind": "result"}',), "t.jsonl:1: the first line must be"),
                            ((header, '{"kind": "result", "task": "t", "turn": 1}'), "t.jsonl:2: missing at"),
                            ((header, '{"kind": 7, "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z"}'), "kind is not a name"),
                            ((header, '{"kind": "result", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00"}'), "no time zone"),
                            ((header, '{"kind": "call_start", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "name": "pytest"}'), "a call needs an id"),
                            ((header, '{"kind": "call_end", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "id": "c", "files": "app.py"}'), "files is not a list of paths"),
                            ((header, '{"kind": "call_end", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "id": "c", "added": ["3fa9c1d2aa"]}'), "added is not a table of line fingerprints by file"),
                            ((header, '{"kind": "call_end", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "id": "c", "sketches": {"3fa9c1d2aa": "0x13a852f14a8594"}}'),
                             "sketches is not a table of line sketches by fingerprint"),
                            ((header, '{"kind": "message", "task": 5, "turn": 1, "at": "2026-01-01T00:00:00Z"}'), "task is not a name: 5"),
                            ((header, '{"kind": "message", "task": "", "turn": 1, "at": "2026-01-01T00:00:00Z"}'), "task is not a name"),
                            ((header, '{"kind": "message", "task": "t", "turn": "1", "at": "2026-01-01T00:00:00Z"}'), "turn is not a whole number: '1'"),
                            ((header, '{"kind": "message", "task": "t", "turn": true, "at": "2026-01-01T00:00:00Z"}'), "turn is not a whole number"),
                            ((header, '{"kind": "call_start", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "id": "c", "name": ["pytest"]}'), "a call's name is not a name"),
                            ((header, '{"kind": "call_start", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "id": "c", "type": 3}'), "a call's type is not a name"),
                            ((header, '{"kind": "call_start", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "id": "c", "type": "command", "name": "git log"}'), "program alone"),
                            ((header, '{"kind": "call_start", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "id": "c", "type": "command", "name": "/usr/bin/git"}'), "program alone"),
                            ((header, '{"kind": "call_start", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "id": "c", "type": "command", "name": "bin\\\\git"}'), "program alone"),
                            # A commit is passed to git, so a value git could read as an option must never get that far.
                            ((header, '{"kind": "result", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "ready": true, "commit": "--output=/tmp/x"}'), "commit is not a commit's name")):
            with self.assertRaisesRegex(ValueError, said):
                list(atkit.read(self.write(*lines)))

    def test_a_command_line_given_as_a_name_is_refused_and_not_repeated(self):
        start = {"kind": "call_start", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "id": "c"}
        with self.assertRaises(ValueError) as refused:
            events.checked({**start, "type": "command", "name": "curl --token secret"})
        self.assertNotIn("secret", str(refused.exception))
        # A tool is named as its harness likes, and a command may have no name at all.
        for fine in ({"type": "tool", "name": "server/Web Search"}, {"type": "command"}, {"type": "command", "name": None}, {"type": "command", "name": "g++"}):
            self.assertEqual(events.checked({**start, **fine})["id"], "c")

    def test_a_last_line_that_is_still_being_written_is_left_out(self):
        header = b'{"format": "atkit", "version": 1}\n'
        line = '{"kind": "message", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "mode": "ést"}'.encode()
        folder = Path(self.folder({}))

        def read(content):
            (folder / "t.jsonl").write_bytes(content)
            return len(list(atkit.read(folder)))

        # Wherever the line stops, in the middle of a character too, the whole lines before it are read.
        self.assertEqual({read(header + line + b"\n" + line[:cut]) for cut in range(len(line))}, {1})
        self.assertEqual({read(header[:cut]) for cut in range(len(header) - 1)}, {0})
        # A last line that is whole counts, with its line feed or without.
        self.assertEqual((read(header + line + b"\n" + line), read(header + line + b"\n" + line + b"\n"), read(header.strip())), (2, 2, 0))
        # A broken line anywhere else is an error, and so is a last one that says it is whole.
        for broken in (line[:20] + b"\n" + line, line[:20] + b"\n", b"\xff\xfe\n"):
            with self.assertRaisesRegex(ValueError, "t.jsonl:2: not JSON"):
                read(header + broken)

    def test_a_time_can_have_any_number_of_digits(self):
        for digits, microsecond in ((".5", 500000), (".1234", 123400), (".123456", 123456), (".123456789", 123456), ("", 0)):
            event = events.checked({"kind": "message", "task": "t", "turn": 1, "at": f"2026-01-01T00:00:00{digits}Z"})
            self.assertEqual(event["at"], datetime(2026, 1, 1, microsecond=microsecond, tzinfo=timezone.utc), digits)

    def test_a_kind_of_the_harness_s_own_passes_through_and_is_counted(self):
        folder = self.write('{"format": "atkit", "version": 1}',
                            '{"kind": "compaction", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "tokens": 9000}',
                            '{"kind": "result", "task": "t", "turn": 1, "at": "2026-01-01T00:01:40Z", "ready": true}')
        events = list(atkit.read(folder))
        self.assertEqual((events[0]["kind"], events[0]["tokens"]), ("compaction", 9000))
        self.assertEqual(len(list(atkit.results(events))), 1)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            cli.main(["report", folder])
        self.assertIn("Events of kinds AtKit does not read: compaction 1", printed.getvalue())

    def test_files_are_read_one_at_a_time(self):
        header, event = '{"format": "atkit", "version": 1}', '{"kind": "message", "task": "%s", "turn": 1, "at": "2026-01-01T00:00:00Z"}'
        stream = atkit.read(self.folder({"a.jsonl": (header, event % "a"), "b.jsonl": (header, "not json")}))
        self.assertEqual(next(stream)["task"], "a")  # the broken file has not been opened yet
        with self.assertRaisesRegex(ValueError, "b.jsonl:2: not JSON"):
            next(stream)

    def test_a_file_holds_one_task_and_a_task_one_file(self):
        header, event = '{"format": "atkit", "version": 1}', '{"kind": "message", "task": "%s", "turn": 1, "at": "2026-01-01T00:00:00Z"}'
        with self.assertRaisesRegex(ValueError, "t.jsonl:3: a file holds one task, and this one holds 'a' and 'b'"):
            list(atkit.read(self.write(header, event % "a", event % "b")))
        with self.assertRaisesRegex(ValueError, "b.jsonl: task 'a' is in another file too"):
            list(atkit.read(self.folder({"a.jsonl": (header, event % "a"), "b.jsonl": (header, event % "a")})))

    def test_a_folder_that_is_not_there(self):
        with self.assertRaisesRegex(ValueError, "is not a folder"):
            atkit.read("/no/such/folder")


class TestShare(unittest.TestCase):
    def results(self, *labels):
        return [atkit.Result(f"t{number}", 1, at(0), None, {}, one) for number, one in enumerate(labels)]

    def test_the_share_leaves_out_what_is_not_clear(self):
        value, low, high = atkit.share(self.results("kept", "kept", "kept", "not kept", "not clear"))
        self.assertEqual(value, 75)
        self.assertTrue(0 <= low <= value <= high <= 100)
        self.assertEqual(atkit.share(self.results("kept", "kept", "kept", "not kept", "not clear")), (value, low, high))

    def test_too_few_tasks_give_no_range(self):
        self.assertEqual(atkit.share(self.results("kept", "not kept")), (50, None, None))

    def test_results_that_all_ended_the_same_way_give_no_range(self):
        # Drawn again, three failures can only give three failures: "0 to 0" would look known for sure.
        self.assertEqual(atkit.share(self.results("not kept", "not kept", "not kept")), (0, None, None))
        self.assertEqual(atkit.share(self.results("kept", "kept", "kept")), (100, None, None))

    def test_nothing_decided_gives_no_share(self):
        self.assertEqual(atkit.share(self.results("not clear")), (None, None, None))


def stage(seconds, name, task="t", **more):
    return {"kind": "stage", "task": task, "turn": 1, "at": at(seconds), "stage": name, **more}


class TestStages(unittest.TestCase):
    DAY = 86400

    def test_the_last_stage_says_where_the_work_stands(self):
        events = [stage(0, "working", "a"), stage(50, "review", "a"), stage(0, "working", "b"), stage(90, "merged", "b", done=True), stage(10, "working", "c"),
                  result(task="c"), *call("pytest", 20, 30, task="d")]
        now = at(3 * self.DAY)
        self.assertEqual(atkit.progress(events, now), [atkit.Progress("c", "working", at(10), "stuck"), atkit.Progress("a", "review", at(50), "stuck"),
                                                       atkit.Progress("b", "merged", at(90), "done")])
        # The last stage is the latest one, in whatever order the lines come, and of two at one moment the later line.
        self.assertEqual([one.stage for one in atkit.progress([stage(50, "review"), stage(0, "working")], now)], ["review"])
        self.assertEqual([one.stage for one in atkit.progress([stage(50, "review"), stage(50, "approved")], now)], ["approved"])
        # A task that names no stage is not here: where its work stands is not known.
        self.assertEqual(atkit.progress([result(), *call("pytest", 20, 30)], now), [])

    def test_work_is_stuck_when_nothing_moved_it_for_two_days(self):
        def state(now, **more):
            return [one.state for one in atkit.progress([stage(100, "review")], at(now), **more)]

        self.assertEqual((state(100 + 2 * self.DAY), state(101 + 2 * self.DAY), state(200)), (["moving"], ["stuck"], ["moving"]))
        self.assertEqual((state(100 + 5 * self.DAY, after=timedelta(days=7)), state(160, after=timedelta(seconds=30))), (["moving"], ["stuck"]))
        # Work at its end is done, however long ago it got there, and a move back starts the clock again.
        self.assertEqual([one.state for one in atkit.progress([stage(100, "merged", done=True)], at(900 * self.DAY))], ["done"])
        back = [stage(0, "review"), stage(4 * self.DAY, "working")]
        self.assertEqual([(one.stage, one.state) for one in atkit.progress(back, at(5 * self.DAY))], [("working", "moving")])
        self.assertEqual(stages.STUCK, timedelta(days=2))

    def test_the_report_says_what_is_moving_and_what_is_stuck(self):
        standing = [atkit.Progress("old-task", "review", at(0), "stuck"), atkit.Progress("b", "working", at(self.DAY), "stuck"), atkit.Progress("c", "review", at(4 * self.DAY), "moving"),
                    atkit.Progress("d", "review", at(4 * self.DAY), "moving"), atkit.Progress("e", "merged", at(0), "done")]
        text = cli.report([], standing=standing, now=at(5 * self.DAY + 100))
        self.assertRegex(text, r"Work by its stage\s+5\n  moving\s+2\n  stuck\s+2\n  done\s+1\n  stuck share\s+50%  \(\d+ to \d+\), of the 4 not done\n")
        self.assertRegex(text, r"\nStuck work  Stage    Days there\nold-task    review            5\nb           working           4$")
        # Nothing is said of stages where no task names one, and no table where nothing is stuck.
        self.assertNotIn("stage", cli.report([]))
        self.assertNotIn("Stuck work", cli.report([], standing=standing[2:]))
        # Only the longest stuck are listed, and the share's range is drawn by task: one task's work is too few for one.
        many = [atkit.Progress(f"t{number:02}", "review", at(number), "stuck") for number in range(15)] + [atkit.Progress("t99", "review", at(99), "moving")]
        listed = cli.report([], standing=many, now=at(9 * self.DAY))
        self.assertRegex(listed, r"\nt11\s+review\s+8\n\(3 more pieces of stuck work not shown\)$")
        self.assertRegex(listed, r"stuck share\s+94%  \(\d+ to 100\), of the 16 not done\n")
        one_task = [atkit.Progress("t", "not committed", at(number), "stuck" if number % 2 else "moving") for number in range(6)]
        self.assertRegex(cli.report([], standing=one_task, now=at(9 * self.DAY)), r"stuck share\s+50%  \(too few or too alike for a range\), of the 6 not done\n")
        self.assertRegex(cli.report([], standing=standing[4:]), r"done\s+1$")

    def test_the_days_that_make_work_stuck_are_a_setting(self):
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(cli.main(["report", str(EXAMPLES), "--stuck", "99999"]), 0)
        self.assertRegex(printed.getvalue(), r"Work by its stage\s+3\n  moving\s+2\n  stuck\s+0\n  done\s+1\n")
        self.assertNotIn("Stuck work", printed.getvalue())

    def test_a_stage_needs_its_name(self):
        for wrong, why in (({}, "a stage needs its name"), ({"stage": ""}, "a stage needs its name"), ({"stage": 3}, "a stage needs its name"), ({"stage": "review", "done": "yes"}, "done is true or false")):
            with self.assertRaisesRegex(ValueError, why):
                events.checked({"kind": "stage", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", **wrong})
        self.assertEqual(events.checked({"kind": "stage", "task": "t", "turn": 1, "at": "2026-01-01T00:00:00Z", "stage": "review", "done": False})["stage"], "review")
        self.assertIn("stage", events.KINDS)


class TestLabels(unittest.TestCase):
    def results(self, held, not_held, unclear=0):
        names = ["kept"] * held + ["not kept"] * not_held + ["not clear"] * unclear
        return [atkit.Result(f"t{number % 3}", number, at(number), None, {}, one) for number, one in enumerate(names)]

    def test_the_sample_is_half_and_half_and_the_same_every_time(self):
        results = self.results(20, 20, 10)
        drawn = [one.label for one in atkit.sample(results, 10)]
        self.assertEqual((drawn.count("kept"), drawn.count("not kept")), (5, 5))
        # A mixed order: where a result stands in the sample must not give AtKit's label away.
        self.assertNotIn(drawn, (sorted(drawn), sorted(drawn, reverse=True)))
        self.assertEqual(atkit.sample(results, 10), atkit.sample(results[::-1], 10))
        # Another seed draws other results, and not the same ones in another order.
        self.assertNotEqual({one.key for one in atkit.sample(results, 10)}, {one.key for one in atkit.sample(results, 10, seed=2)})
        self.assertEqual(len({one.key for one in atkit.sample(results, 10)}), 10)
        self.assertEqual(len(atkit.sample(self.results(40, 40))), 30)

    def test_a_side_with_too_few_is_made_up_from_the_other(self):
        drawn = [one.label for one in atkit.sample(self.results(2, 20, 10), 10)]
        self.assertEqual((drawn.count("kept"), drawn.count("not kept")), (2, 8))
        self.assertEqual(len(atkit.sample(self.results(2, 3, 10), 10)), 5)
        self.assertEqual(atkit.sample(self.results(0, 0, 10), 10), [])

    def test_a_result_s_key_is_its_task_and_its_time(self):
        # Two tasks can end a result at the same moment, and one task ends many: a label is kept under both.
        same_moment = [atkit.Result(task, 1, at(0), None, {}, "kept") for task in ("a", "b")] + [atkit.Result("a", 2, at(1), None, {}, "kept")]
        self.assertEqual(len({one.key for one in same_moment}), 3)
        # What AtKit makes of a result can change with its rules, and the key must not.
        self.assertEqual(same_moment[0].key, atkit.Result("a", 1, at(0), "4f2a9c1", GOOD, "not kept", found=True).key)

    def test_agreement_counts_the_results_both_decided(self):
        results = self.results(3, 3, 1)
        given = dict(zip((one.key for one in results), ["kept", "kept", "not kept", "not kept", "not kept", "not clear", "kept"]))
        given["t9|gone"] = "kept"
        value, low, high, pairs = atkit.agreement(results, given)
        # Five results were decided by both, in three tasks, and the two agree on four of them.
        self.assertEqual(value, 80)
        self.assertTrue(0 <= low <= value <= high <= 100)
        self.assertEqual(dict(pairs), {("kept", "kept"): 2, ("kept", "not kept"): 1, ("not kept", "not kept"): 2,
                                       ("not kept", "not clear"): 1, ("not clear", "kept"): 1, ("gone", "kept"): 1})
        # The range is drawn by task: the same answers in one task give none.
        one_task = [atkit.Result("t", one.turn, one.at, None, {}, one.label) for one in results]
        self.assertEqual(atkit.agreement(one_task, {one.key: given[other.key] for one, other in zip(one_task, results)})[:3], (80, None, None))

    def test_agreement_without_a_result_both_decided_and_with_a_wrong_label(self):
        results = self.results(1, 1, 1)
        self.assertEqual(atkit.agreement(results, {})[:3], (None, None, None))
        self.assertEqual(atkit.agreement(results, {results[0].key: "not clear", results[2].key: "kept"})[:3], (None, None, None))
        with self.assertRaisesRegex(ValueError, "'fine' is not a label"):
            atkit.agreement(results, {results[0].key: "fine"})


def stamp(seconds):
    return at(seconds).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def prompt(seconds, **more):
    return {"type": "user", "timestamp": stamp(seconds), "cwd": "/no/such/repo", "message": {"role": "user", "content": "please"}, **more}


def use(seconds, identity, name, message=None, **inputs):
    return {"type": "assistant", "timestamp": stamp(seconds), "cwd": "/no/such/repo",
            "message": {"id": message or f"m-{identity}", "model": "model-a", "stop_reason": "tool_use", "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 2},
                        "content": [{"type": "tool_use", "id": identity, "name": name, "input": inputs}]}}


def back(seconds, identity, error=False, **outcome):
    return {"type": "user", "timestamp": stamp(seconds), "cwd": "/no/such/repo", "toolUseResult": outcome,
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": identity, "is_error": error, "content": "x"}]}}


def done(seconds):
    return {"type": "assistant", "timestamp": stamp(seconds), "cwd": "/no/such/repo",
            "message": {"id": f"end-{seconds}", "model": "model-a", "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 1}, "content": [{"type": "text", "text": "done"}]}}


class TestClaudeCode(unittest.TestCase):
    def sessions(self, **files):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name, entries in files.items():
            path = Path(folder.name) / "project" / f"{name}.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            # Written as the agent writes them: compact, one object on a line.
            path.write_text("".join(json.dumps(entry, separators=(",", ":")) + "\n" for entry in entries))
        return folder.name

    def read(self, *entries):
        return list(claude_code.read(self.sessions(s1=entries)))

    WORK = (prompt(0), use(1, "a", "Edit", file_path="x"), back(2, "a"), use(3, "b", "Bash", command="cd /x && FOO=1 uv run python -m unittest"), back(4, "b"),
            use(5, "c", "Bash", command="git commit -m x"), back(6, "c", stdout="[main 4f2a9c1] x\n 1 file changed"), done(7))

    def test_a_turn_that_changed_files_and_ended_is_an_implied_result(self):
        events = self.read(*self.WORK)
        (one,) = atkit.results(events)
        self.assertEqual((one.task, one.implied, one.commit, one.at), ("s1", True, "4f2a9c1", at(7)))
        # The repository named by the session is not there, so its two signals are not known.
        self.assertEqual(one.signals, {"check": "passed", "tests": "not known", "again": "left alone", "merged": "not known", "follow_up": "none"})
        result = [event for event in events if event["kind"] == "result"][0]
        self.assertEqual((result["repo"], result["implied"]), ("/no/such/repo", True))

    def test_a_later_message_from_the_person_is_a_follow_up_and_a_notice_is_not(self):
        notice = self.read(*self.WORK, prompt(20, promptSource="system"))
        self.assertEqual(next(atkit.results(notice)).signals["follow_up"], "none")
        self.assertEqual([event["started_by"] for event in notice if event["kind"] == "turn_start"], ["person", "automation"])
        asked = self.read(*self.WORK, prompt(20, promptSource="sdk"))
        self.assertEqual(next(atkit.results(asked)).signals["follow_up"], "came")

    def test_no_result_without_a_change_or_without_the_turn_s_own_end(self):
        nothing_changed = self.read(prompt(0), use(1, "a", "Read", file_path="x"), back(2, "a"), done(3))
        cut_short = self.read(prompt(0), use(1, "a", "Edit", file_path="x"), back(2, "a"), prompt(9))
        failed_edit = self.read(prompt(0), use(1, "a", "Edit", file_path="x"), back(2, "a", error=True), done(3))
        # The edit of a turn that was cut short must not count for the next turn, which only read.
        carried = self.read(prompt(0), use(1, "a", "Edit", file_path="x"), back(2, "a"), prompt(9), use(10, "b", "Read", file_path="x"), back(11, "b"), done(12))
        for events in (nothing_changed, cut_short, failed_edit, carried):
            self.assertEqual([event for event in events if event["kind"] == "result"], [])
        # An edit that failed wrote nothing, so it names no file.
        self.assertEqual([event.get("files") for event in failed_edit if event["kind"] == "call_end"], [None])

    def test_a_writing_tool_names_its_file(self):
        events = self.read(*self.WORK, prompt(20), use(21, "d", "Edit", file_path="x"), back(22, "d"), done(23))
        self.assertEqual([event.get("files") for event in events if event["kind"] == "call_end"], [["x"], None, None, ["x"]])
        # The first result's file was changed again in the next turn; the second one's was not.
        self.assertEqual([one.signals["again"] for one in atkit.results(events)], ["changed again", "left alone"])

    def test_an_edit_names_the_lines_it_added_and_removed(self):
        patch = [{"oldStart": 1, "lines": [" a line of context", "-the old line of code", "+the new line of code", "+}"]}]
        events = self.read(prompt(0), use(1, "a", "Edit", file_path="x"), back(2, "a", structuredPatch=patch),
                           use(3, "b", "Write", file_path="y"), back(4, "b", structuredPatch=[], content="first line of the file\nsecond line of the file\n"),
                           use(5, "c", "Edit", file_path="z"), back(6, "c", error=True, structuredPatch=patch))
        ends = [event for event in events if event["kind"] == "call_end"]
        self.assertEqual((ends[0]["added"], ends[0]["removed"]), ({"x": [kept.fingerprint("the new line of code")]}, {"x": [kept.fingerprint("the old line of code")]}))
        # A file that was created has no patch: all of its lines were added.
        self.assertEqual(ends[1]["added"], {"y": sorted(kept.prints("first line of the file\nsecond line of the file"))})
        self.assertNotIn("removed", ends[1])
        self.assertNotIn("added", ends[2])  # the edit failed, so it wrote no line
        # No text of the file is in the events, only fingerprints.
        self.assertNotIn("line of code", json.dumps(events, default=str))

    def test_the_text_of_what_each_call_wrote_is_read_to_be_shown(self):
        patch = [{"oldStart": 1, "lines": [" a line of context", "-the old line of code", "+the new line of code"]}, {"oldStart": 9, "lines": ["+a second place"]}]
        folder = self.sessions(s1=(prompt(0), use(1, "a", "Edit", file_path="x"), back(2, "a", structuredPatch=patch),
                                   use(3, "b", "Write", file_path="y"), back(4, "b", structuredPatch=[], content="first\nsecond"),
                                   use(5, "c", "Edit", file_path="z"), back(6, "c", error=True, structuredPatch=patch), done(7)))
        self.assertEqual([(when, path, lines) for when, path, lines in claude_code.wrote("s1", folder)],
                         [(at(2), "x", [" a line of context", "-the old line of code", "+the new line of code", "@@", "+a second place"]), (at(4), "y", ["+first", "+second"])])
        self.assertEqual(list(claude_code.wrote("s*", folder)), [])

    def test_a_write_to_the_agent_s_own_folder_is_no_work(self):
        note = str(claude_code.HOME.parent / "projects" / "p" / "memory" / "note.md")
        diff = {"changedFiles": [note], "files": [{"filePath": note, "hunks": [{"lines": ["+a note of the agent's own"]}]}]}
        events = self.read(prompt(0), use(1, "a", "Write", file_path=note), back(2, "a", structuredPatch=[], content="a note of the agent's own\n"),
                           use(3, "b", "Bash", command=f"cat >> {note} <<'EOF'\nmore\nEOF"), back(4, "b", bashEditDiff=diff), done(5))
        ends = [event for event in events if event["kind"] == "call_end"]
        self.assertEqual([(end["wrote"], end.get("files")) for end in ends], [(False, None), (False, None)])
        # A turn that wrote only the agent's own notes is no result.
        self.assertEqual([event for event in events if event["kind"] == "result"], [])
        # A command that writes only there, in a quoted text, writes no work: it cannot undo a check before it.
        folder = Path(note).parent
        for command in (f"cd {folder} && cat >> note.md <<'EOF'\nthe agent's note: make the tests pass with pytest\nEOF", f"cat > {note} <<\"EOF\"\nx\nEOF"):
            self.assertTrue(claude_code.changes_nothing(command), command)
            self.assertFalse(claude_code.checks(command), command)
        for command in ("cat >> note.md <<'EOF'\nx\nEOF", f"cat > {note} <<EOF\n$(touch app.py)\nEOF", f"cd {folder} && cat >> note.md <<'EOF'\nx\nEOF\ntouch app.py",
                        "cat <<'EOF' > app.py\nx\nEOF", f"cd {folder} && cd /x && cat > note.md <<'EOF'\nx\nEOF"):
            self.assertFalse(claude_code.changes_nothing(command), command)

    def test_a_command_names_the_files_and_lines_the_harness_saw_it_change(self):
        # The harness lists every file that changed while the command ran, and gives the patch of those it has room for.
        record = {"changedFiles": ["/w/x", "/w/big"], "createdFiles": ["/w/new"], "moreFiles": 1,
                  "files": [{"filePath": "/w/x", "hunks": [{"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 1, "lines": ["-the old line of code", "+the new line of code"]}]},
                            {"filePath": "/w/new", "created": True, "hunks": [{"oldStart": 0, "oldLines": 0, "newStart": 1, "newLines": 1, "lines": ["+first line of the file"]}]}]}
        events = self.read(prompt(0), use(1, "a", "Bash", command="python3 fix.py"), back(2, "a", bashEditDiff=record), done(3),
                           prompt(10), use(11, "b", "Bash", command="git diff"), back(12, "b", bashEditDiff=record), done(13))
        ends = [event for event in events if event["kind"] == "call_end"]
        self.assertEqual((ends[0]["wrote"], ends[0]["files"]), (True, ["/w/big", "/w/new", "/w/x"]))
        self.assertEqual(ends[0]["added"], {"/w/new": [kept.fingerprint("first line of the file")], "/w/x": [kept.fingerprint("the new line of code")]})
        self.assertEqual(ends[0]["removed"], {"/w/x": [kept.fingerprint("the old line of code")]})
        self.assertNotIn("line of code", json.dumps(events, default=str))
        # A command that plainly changes nothing wrote nothing: something else changed the files while it ran. So the
        # second turn has no result.
        self.assertEqual((ends[1]["wrote"], ends[1].get("files")), (False, None))
        self.assertEqual([event["at"] for event in events if event["kind"] == "result"], [at(3)])

    def test_what_changes_while_a_check_runs_is_not_the_agent_s_writing(self):
        # Another agent at work in the same folder edits a file while this one's tests run. A test, a lint or a type
        # check writes no work, so those lines are not this agent's; one told to fix or update files does write.
        record = {"changedFiles": ["/w/other.java"], "files": [{"filePath": "/w/other.java", "hunks": [{"lines": ["+another agent's line"]}]}]}
        checked = "cd /w/web && npx vitest run src/a.test.ts 2>&1 | tail -5; npx eslint src/a.ts && npx tsc --noEmit && npm run lint"
        events = self.read(prompt(0), use(1, "a", "Bash", command=checked), back(2, "a", bashEditDiff=record),
                           use(3, "b", "Bash", command="npx eslint --fix src/a.ts"), back(4, "b", bashEditDiff=record), done(5))
        self.assertEqual([event["check"] for event in events if event["kind"] == "call_start"], [True, False])
        ends = [event for event in events if event["kind"] == "call_end"]
        self.assertEqual([(end["wrote"], end.get("files")) for end in ends], [(False, None), (True, ["/w/other.java"])])
        # Nor are those lines shown as its own.
        folder = self.sessions(s1=(prompt(0), use(1, "a", "Bash", command=checked), back(2, "a", bashEditDiff=record),
                                   use(3, "b", "Bash", command="git diff"), back(4, "b", bashEditDiff=record),
                                   use(5, "c", "Bash", command="npx eslint --fix src/a.ts"), back(6, "c", bashEditDiff=record), done(7)))
        self.assertEqual(list(claude_code.wrote("s1", folder)), [(at(6), "/w/other.java", ["+another agent's line"])])
        for command in ("mvn -T 2 -pl :app -amd -q verify 2>&1 | tail", "./mvnw -DskipTests install", "pnpm vitest run", "uv run pytest -q", "python3 -m pytest"):
            self.assertTrue(claude_code.changes_nothing(command, checking=True), command)
            self.assertFalse(claude_code.changes_nothing(command), command)
        for command in ("npx vitest run -u", "npm test -- -u", "npx tsc", "mvn spotless:apply", "npm run build", "npx prettier --write .",
                        "npx vitest run > out.txt", "npx vitest run && python3 fix.py", "uv run python fix.py"):
            self.assertFalse(claude_code.changes_nothing(command, checking=True), command)

    def test_a_commit_belongs_to_its_own_turn(self):
        events = self.read(*self.WORK, prompt(20), use(21, "d", "Write", file_path="y"), back(22, "d"), done(23))
        self.assertEqual([one.commit for one in atkit.results(events)], ["4f2a9c1", None])

    PATCH = [{"lines": ["+alpha = compute(1)", "+beta = compute(2)", "+gamma = compute(3)"]}]
    FIXED = [{"lines": ["-alpha = compute(1)", "-beta = compute(2)", "+result_one = fetch_from_server()", "+result_two = parse_the_response()"]}]
    NOTICE = {"promptSource": "system", "origin": {"kind": "task-notification"}, "turnOrigin": "task_notification"}

    def test_a_turn_the_harness_starts_goes_on_with_the_same_work(self):
        # The agent stops to wait for a job in the background, the job's notice starts a turn, and the agent fixes what
        # the job found. That is one piece of work, with one result where the agent last stopped, and not a first
        # result that was then rewritten.
        waited = (prompt(0), use(1, "a", "Edit", file_path="x"), back(2, "a", structuredPatch=self.PATCH), done(3),
                  prompt(10, **self.NOTICE), use(11, "b", "Edit", file_path="x"), back(12, "b", structuredPatch=self.FIXED),
                  use(13, "c", "Bash", command="git commit -m x"), back(14, "c", stdout="[main 4f2a9c1] x"), done(15))
        # An edit names the lines it added by fingerprint and sketch, and those it took out by fingerprint.
        (first, *_) = [event for event in self.read(*waited) if event["kind"] == "call_end"]
        self.assertEqual((first["sketches"], sorted(first["added"]["x"])), ({kept.fingerprint(line): kept.sketch(line) for line in LINES[:3]}, sorted(map(kept.fingerprint, LINES[:3]))))
        for events in (self.read(*waited), self.read(*waited, prompt(20))):
            (one,) = atkit.results(events)
            self.assertEqual((one.at, one.turn, one.commit, one.signals["again"]), (at(15), 2, "4f2a9c1", "left alone"))
        # The same fix asked for by the person is a result of its own, and the first one was rewritten.
        asked = self.read(*waited[:4], prompt(10), *waited[5:])
        self.assertEqual([(one.at, one.commit, one.signals["again"]) for one in atkit.results(asked)], [(at(3), None, "rewritten"), (at(15), "4f2a9c1", "left alone")])

    def test_a_result_lies_where_the_agent_last_stopped_by_itself(self):
        work = (prompt(0), use(1, "a", "Edit", file_path="x"), back(2, "a"), done(3))
        # A reminder the agent does not answer leaves the result where it was: in the turn the agent ended, and in the
        # folder it worked in, whatever the person's next message says of either.
        (unanswered,) = [event for event in self.read(*work, prompt(10, **self.NOTICE), {**prompt(20), "cwd": "/another/place"}) if event["kind"] == "result"]
        self.assertEqual((unanswered["at"], unanswered["turn"], unanswered["repo"]), (at(3), 1, "/no/such/repo"))
        # An agent that was at work again when the person wrote had not called anything ready.
        at_work = self.read(*work, prompt(10, **self.NOTICE), use(11, "b", "Read", file_path="x"), back(12, "b"), prompt(20))
        self.assertEqual([event for event in at_work if event["kind"] == "result"], [])
        # A notice alone changes nothing, and the work before it is not counted twice.
        answered = self.read(*work, prompt(10, **self.NOTICE), done(11), prompt(20), done(21), prompt(30))
        self.assertEqual([(event["at"], event["turn"]) for event in answered if event["kind"] == "result"], [(at(11), 2)])

    def test_who_starts_a_turn(self):
        for marks, person in (({}, True), ({"promptSource": "sdk"}, True), ({"promptSource": "sdk", "origin": {"kind": "human"}, "turnOrigin": "human"}, True),
                              ({"promptSource": "sdk", "turnOrigin": "sdk"}, True),  # a host relaying its person through the SDK
                              ({"promptSource": "system"}, False), (self.NOTICE, False), ({"promptSource": "sdk", "turnOrigin": "host_synthetic"}, False),
                              ({"promptSource": "sdk", "turnOrigin": "auto_continuation"}, False), ({"turnOrigin": "human", "isCompactSummary": True}, False),
                              ({"origin": {"kind": "peer"}, "turnOrigin": "human"}, False), ({"promptSource": "system", "origin": {"kind": "human"}}, True)):
            self.assertEqual(claude_code.by_person(prompt(0, **marks)), person, marks)
        events = self.read(prompt(0), prompt(1, promptSource="sdk", turnOrigin="host_synthetic"), prompt(2, turnOrigin="human", isCompactSummary=True))
        self.assertEqual([(event["turn"], event["started_by"]) for event in events if event["kind"] == "turn_start"], [(1, "person"), (2, "automation"), (3, "automation")])
        self.assertEqual(len([event for event in events if event["kind"] == "message"]), 1)
        # A reminder is not what the person said next.
        folder = self.sessions(s2=(prompt(0), done(1), prompt(2, promptSource="sdk", turnOrigin="host_synthetic"), done(3)))
        self.assertEqual(claude_code.said("s2", 1, folder), ("please", "done", None, None))

    def notice(self, seconds, call, status="completed", code=0, said="Run the tests", **marks):
        """The line the harness writes when a command it ran in the background is over."""
        summary = f'Background command "{said}" {status}' + (f" (exit code {code})" if code is not None else "")
        words = f"<task-notification>\n<task-id>b1</task-id>\n<tool-use-id>{call}</tool-use-id>\n<output-file>/tmp/b1</output-file>\n<status>{status}</status>\n<summary>{summary}</summary>\n</task-notification>"
        return {**prompt(seconds, **(marks or self.NOTICE)), "message": {"role": "user", "content": words}}

    def background(self, *after, asked=True, **outcome):
        """A turn that edits a file, sends its tests to the background and stops to wait, with what comes after."""
        return self.read(prompt(0), use(1, "a", "Edit", file_path="x"), back(2, "a"), use(3, "b", "Bash", command="pytest", **({"run_in_background": True} if asked else {})),
                         back(4, "b", **(outcome or {"backgroundTaskId": "b1"})), done(5), *after)

    def test_a_command_in_the_background_ends_where_its_notice_says_how_it_went(self):
        passed = self.background(self.notice(10, "b"), done(11))
        # The line that says the command started is not its end: counting it would call a test passed that had not run.
        self.assertEqual([(event["at"], event["failed"], event["turn"]) for event in passed if event["kind"] == "call_end" and event["id"] == "b"], [(at(10), False, 2)])
        (one,) = atkit.results(passed)
        self.assertEqual((one.at, one.signals["check"]), (at(11), "passed"))
        self.assertEqual(atkit.calls(passed)[("command", "pytest")], {"runs": 1, "failed": 0, "nothing": 0, "seconds": 7.0})
        failing = self.background(self.notice(10, "b", "failed", 1), done(11))
        self.assertEqual([event["failed"] for event in failing if event["kind"] == "call_end" and event["id"] == "b"], [True])
        # The test never passed before the work, so its failure says nothing of the work.
        self.assertEqual(next(atkit.results(failing)).signals["check"], "not known")
        # With no notice the command has no end, and a command that was stopped neither passed nor failed.
        for events in (self.background(), self.background(self.notice(10, "b", "stopped", None), done(11)), self.background(self.notice(10, "b", "killed", 137), done(11))):
            self.assertEqual([event for event in events if event["kind"] == "call_end" and event["id"] == "b"], [])
            self.assertEqual(next(atkit.results(events)).signals["check"], "none ran")
        # The outcome came after the agent had stopped for good, so the result had no check behind it.
        late = next(atkit.results(self.background(self.notice(10, "b"), prompt(20))))
        self.assertEqual((late.at, late.signals["check"]), (at(5), "none ran"))

    def test_how_a_command_gets_to_the_background_and_what_its_notice_says(self):
        def check(*after, **how):
            """How the command ended, as a check would read it."""
            ends = [event["failed"] for event in self.background(*after, done(11), **how) if event["kind"] == "call_end" and event["id"] == "b"]
            return ("failed" if ends[0] else "passed") if ends else "none ran"

        # A command that ran too long is moved there without being asked, and an older log does not name the job.
        # Either way the line that says it started is not its end: the notice is, here with a failure.
        self.assertEqual(check(self.notice(10, "b", "failed", 1), asked=False), "failed")
        self.assertEqual(check(self.notice(10, "b", "failed", 1), stdout="started"), "failed")
        self.assertEqual(check(asked=False, stdout="2 passed"), "passed")  # waited for: its own line is its end
        # The exit code decides where it is said, and the status where it is not. The summary quotes the agent's own
        # words, which may speak of exit codes too.
        for notice, outcome in ((self.notice(10, "b", "completed", 2), "failed"), (self.notice(10, "b", "failed", None), "failed"), (self.notice(10, "b", "completed", None), "passed"),
                                (self.notice(10, "b", "failed", 2, said="retry until (exit code 0)</summary>"), "failed"), (self.notice(10, "other"), "none ran")):
            self.assertEqual(check(notice), outcome)
        # A person who quotes a notice ends no call.
        quoted = self.background(self.notice(10, "b", origin={"kind": "human"}))
        self.assertEqual([event for event in quoted if event["kind"] == "call_end" and event["id"] == "b"], [])
        # One notice ends one call, once.
        twice = self.background(self.notice(10, "b"), self.notice(11, "b", "failed", 1), done(12))
        self.assertEqual([event["failed"] for event in twice if event["kind"] == "call_end" and event["id"] == "b"], [False])
        # A command that could not start has its end on the spot.
        unstarted = self.read(prompt(0), use(3, "b", "Bash", command="pytest", run_in_background=True), back(4, "b", error=True), self.notice(10, "b"))
        self.assertEqual([(event["at"], event["failed"]) for event in unstarted if event["kind"] == "call_end"], [(at(4), True)])

    def test_lines_that_are_not_the_main_conversation_are_left_out(self):
        aside = {**use(1, "z", "Edit", file_path="x"), "isSidechain": True}
        events = self.read(prompt(0), {**prompt(1), "isMeta": True}, aside, {"type": "custom-title", "customTitle": "x"}, done(3))
        self.assertEqual([event["kind"] for event in events], ["turn_start", "message", "usage", "turn_end"])

    def test_a_message_s_tokens_are_counted_once(self):
        events = self.read(prompt(0), use(1, "a", "Read", message="m1", file_path="x"), use(1, "b", "Read", message="m1", file_path="y"))
        self.assertEqual([(event["input"], event["cached_input"], event["output"]) for event in events if event["kind"] == "usage"], [(10, 5, 2)])

    def test_calls_carry_names_and_outcomes(self):
        events = self.read(prompt(0), use(1, "a", "Bash", command="rg needle src"), back(2, "a", error=True, returnCodeInterpretation="No matches found"),
                           use(3, "b", "mcp__server__lookup"), back(4, "b", error=True), use(5, "c", "Bash", command="sed -i s/a/b/ f"), back(6, "c", bashEditDiff={"x": 1}))
        table = atkit.calls(events)
        self.assertEqual(table[("command", "rg")], {"runs": 1, "failed": 0, "nothing": 1, "seconds": 1.0})
        self.assertEqual(table[("tool", "lookup")]["failed"], 1)
        self.assertEqual([event.get("wrote") for event in events if event["kind"] == "call_end"], [False, None, True])
        # The event keeps the log's own word; it is the tally that knows a search with exit code 1 found nothing.
        self.assertEqual([(event["failed"], event.get("exit")) for event in events if event["kind"] == "call_end"], [(True, 1), (True, None), (False, None)])
        starts = {event["name"]: event.get("check") for event in events if event["kind"] == "call_start"}
        self.assertEqual(starts, {"rg": False, "lookup": None, "sed": False})
        # A command's whole line stays in the events on this machine, for Guard to read; a tool has none.
        self.assertEqual({event["name"]: event.get("line") for event in events if event["kind"] == "call_start"}, {"rg": "rg needle src", "lookup": None, "sed": "sed -i s/a/b/ f"})

    def test_an_ask_to_the_person_and_their_answer_come_from_who_decided_each_call(self):
        person = {"permissionDecision": {"decision": "accept", "source": "user_temporary", "grantScope": "once"}}
        events = self.read(prompt(0, version="2.1.9"), use(1, "a", "Bash", command="git push"), {**back(31, "a"), **person},
                           use(32, "b", "Edit", file_path="x"), {**back(40, "b", error=True), "toolDenialKind": "user-rejected"},
                           use(41, "c", "Bash", command="ls"), {**back(42, "c"), "permissionDecision": {"decision": "accept", "source": "config", "reasonType": "rule"}},
                           use(43, "d", "Bash", command="pwd"), back(44, "d"), use(46, "e", "AskUserQuestion"), {**back(50, "e"), **person}, done(51))
        self.assertEqual([(one["kind"], one["id"], one.get("what") or one.get("outcome"), one["at"].second) for one in events if one["kind"] in ("ask", "answer")],
                         [("ask", "a", "command", 1), ("answer", "a", "allowed", 31), ("ask", "b", "file", 32), ("answer", "b", "denied", 40)])
        self.assertEqual([one["harness_version"] for one in events if one["kind"] == "turn_start"], ["2.1.9"])
        # A call whose log does not say who decided is not known to have asked or not.
        self.assertEqual({one["id"]: one.get("asked") for one in events if one["kind"] == "call_end"}, {"a": True, "b": True, "c": False, "d": None, "e": False})

    def test_the_program_of_a_command_line(self):
        for command, name in (("cd /x && FOO=1 uv run pytest -q", "uv"), ("/usr/bin/git status", "git"), ("env A=1 make test", "make"), ("echo 'unbalanced", "echo"), ("", "unnamed"),
                              ("cd /x; ls -la", "ls"), ("cd /x\ngit log", "git"), ("cd /a && cd b && rg x", "rg"), ("cd /x", "cd"),
                              ("# Look first\n  # and then\ncd /x && git log", "git"), ("pwd;", "pwd"), ("A=1; B='two words' rg x", "rg"), ("A+=x rg y", "rg"),
                              # A quote left open after the program, as in a text the line holds, hides nothing.
                              ("cat <<'EOF'\nit's here\nEOF", "cat"), ("python3.12 -c \"it's\"", "python3.12"), ("g++ a.cc", "g++"),
                              # A value that is whole is stepped over, whatever it runs.
                              ("X=$(date) make", "make"), ('X="$(cat secret.md)" make', "make"), ("X=`date` make", "make"), ("X=${Y} make", "make"), ("X=a#b make", "make"),
                              ("$HOME/bin/tool x", "tool"), ("/opt/jdk@21/bin/java -version", "java"), ("./gradlew test", "gradlew"), ("~/bin/x", "x")):
            self.assertEqual(claude_code.program(command), name, command)
        # A name must never be another piece of the line: an argument, a file, a query or a flag.
        for command in ("X=$(grep secret notes.md); echo", "X=`grep secret notes.md` make", "FILES=(one.md secret.md other.md); ls", "X='an open quote secret", "command -v secret", "env -u SECRET make",
                        "(secret thing)", "secret() { ls; }", "$SECRET x", "'secret words' x", "\"select * from secret\"", "{ secret; }", "# only a secret comment", "-secret", "sécret x", "secret|less",
                        "X=${Y:-one secret two} make", "2>/private/secret.md make", ">/private/secret make", "</private/secret make", "x&&/private/secret", "a;b/secret", "(x)/secret", "`x`/secret",
                        "'/private/two words/secret'", "/private/"):
            self.assertEqual(claude_code.program(command), "unnamed", command)
        self.assertTrue(claude_code.checks("cd /x && FOO=1 uv run pytest -q"))
        self.assertFalse(claude_code.checks("git status"))
        # The text a command writes to a file names no build or test it runs; what comes after that text can.
        note = "cat > notes.md <<'EOF'\nmake the tests pass, then run pytest\nEOF"
        self.assertFalse(claude_code.checks(note))
        self.assertTrue(claude_code.checks(note + "\nmake test"))
        self.assertFalse(claude_code.checks("python3 - <<EOF\nprint('npm test')\nEOF"))

    def test_only_sessions_of_the_last_days(self):
        folder = self.sessions(old=self.WORK, new=self.WORK)
        long_ago = at(0).timestamp()
        os.utime(Path(folder) / "project" / "old.jsonl", (long_ago, long_ago))
        self.assertEqual({event["task"] for event in claude_code.read(folder, days=3)}, {"new"})
        self.assertEqual({event["task"] for event in claude_code.read(folder)}, {"new", "old"})

    def test_what_was_said_around_a_turn(self):
        def say(seconds, text):
            return {**done(seconds), "message": {"id": f"say-{seconds}", "stop_reason": "end_turn", "content": [{"type": "text", "text": text}]}}

        long = "fix   the\nparser " + "x" * 400
        folder = self.sessions(s1=(say(0, "before any turn"), prompt(1), say(2, "a first step"), use(3, "a", "Read", file_path="x"), say(4, "all  done\nhere"),
                                   {**prompt(5), "message": {"role": "user", "content": [{"type": "text", "text": long}]}}, say(6, "second answer"),
                                   use(6, "b", "Read", file_path="x"),  # a call after the agent's last words does not take them away
                                   prompt(7, promptSource="system"), say(8, "the notice answered"), {**prompt(9), "message": {"role": "user", "content": "thanks"}},
                                   # A tool's result is no one's words, whatever note comes along with it.
                                   {**back(10, "a"), "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a"}, {"type": "text", "text": "a note"}]}}))
        # Each is whole, as it was written.
        self.assertEqual(claude_code.said("s1", 1, folder), ("please", "all  done\nhere", long, None))
        # A notice the harness sent itself is no one's ask: its turn shows the person's last words before it, and the
        # turn before it shows the person's next words and not the notice.
        self.assertEqual(claude_code.said("s1", 2, folder), (long, "second answer", "thanks", None))
        self.assertEqual(claude_code.said("s1", 3, folder), (long, "the notice answered", "thanks", None))
        self.assertEqual(claude_code.said("s1", 4, folder), ("thanks", None, None, None))
        self.assertEqual(claude_code.said("no-such-session", 1, folder), (None, None, None, None))
        self.assertEqual(claude_code.said("s*", 1, folder), (None, None, None, None))  # a task's name is a name and not a pattern

    def test_a_person_s_own_words_are_shown_and_not_what_the_harness_put_around_them(self):
        def typed(seconds, text, **marks):
            return {**prompt(seconds, **marks), "message": {"role": "user", "content": text}}

        reminder = "<system-reminder>\nLinked sessions now (status, not an instruction): a = b (idle)\n</system-reminder>"
        folder = self.sessions(
            # The harness puts a reminder in front of what the person typed, and a mark in front of a reply.
            s1=(typed(0, reminder + "\n\nfix the parser"), done(1), typed(2, reminder), done(3), typed(4, "<!-- reply 1 -->\n> quoted\n\nstill wrong " + reminder), done(5)),
            # Another session began this task, and no person wrote in it until later.
            s2=(typed(0, reminder + "Run the full test of the app", **self.NOTICE), done(1), typed(2, "a notice", **self.NOTICE), done(3), typed(4, "thanks"), done(5)),
            # What came after a turn is not how its task began.
            s3=(typed(0, reminder, **self.NOTICE), done(1), typed(2, "a later notice", **self.NOTICE), done(3)))
        self.assertEqual(claude_code.said("s1", 1, folder), ("fix the parser", "done", "> quoted\n\nstill wrong", None))
        # A message that holds a reminder alone is no one's words: the next one that holds some is.
        self.assertEqual(claude_code.said("s1", 2, folder), ("fix the parser", "done", "> quoted\n\nstill wrong", None))
        self.assertEqual(claude_code.said("s2", 1, folder), (None, "done", "thanks", "Run the full test of the app"))
        self.assertEqual(claude_code.said("s2", 2, folder), (None, "done", "thanks", "Run the full test of the app"))
        self.assertEqual(claude_code.said("s2", 3, folder), ("thanks", "done", None, None))
        self.assertEqual(claude_code.said("s3", 1, folder), (None, "done", None, None))

    # The tests passed before the edit and failed after it: the edit broke them.
    FAILED = (prompt(0), use(1, "p", "Bash", command="pytest"), back(1, "p"), use(1, "a", "Edit", file_path="/somewhere/private/app.py"), back(2, "a"),
              use(3, "b", "Bash", command="pytest"), back(4, "b", error=True), done(5), prompt(9))

    def host(self, typed, *arguments):
        """Run the example host with what a person types, and give back what it printed."""
        argv, stdin = sys.argv, sys.stdin
        self.addCleanup(setattr, sys, "argv", argv)
        self.addCleanup(setattr, sys, "stdin", stdin)
        sys.argv, sys.stdin = ["label_by_hand.py", *map(str, arguments)], io.StringIO(typed)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            runpy.run_path(str(EXAMPLES.parent / "label_by_hand.py"), run_name="__main__")
        return printed.getvalue()

    def test_the_example_host_labels_by_hand(self):
        home = claude_code.HOME
        self.addCleanup(setattr, claude_code, "HOME", home)
        claude_code.HOME = Path(self.sessions(s1=self.FAILED))
        answers = claude_code.HOME / "answers.json"
        text = self.host("n\n", "--answers", answers)
        self.assertRegex(text, r"Result 1 of 1\n  \d{4}-\d\d-\d\d \d\d:\d\d\n  files: app\.py\n  you asked: please\n  the agent said: done\n  you said next: please\n")
        self.assertNotIn("/somewhere/private", text)  # a file is named, and the folder it lies in is not
        # Nothing AtKit made of the result is shown before the person has answered.
        self.assertNotIn("failed", text.split("1 labels given")[0])
        self.assertEqual(list(json.loads(answers.read_text()).values()), ["not kept"])
        self.assertRegex(text, r"1 labels given\nagreement 100% among the results both decided\n  AtKit: not kept\s+person: not kept\s+1\n")
        # A later run asks only for what is left, and a folder of events works the same way.
        self.assertNotIn("Result 1", self.host("", "--answers", answers))
        events = self.host("", EXAMPLES, "--answers", claude_code.HOME / "none.json")
        self.assertRegex(events, r"Result 1 of 1\n  \d{4}-\d\d-\d\d \d\d:\d\d\nkept \(k\).*\n0 labels given\n$")

    def test_a_command_line_that_changes_nothing(self):
        for line in ("cat app.py", "ls -la src", "cd src && ls", "grep -rn 'a > b' . | head -5", "rg pytest", "git status", "git -C /x --no-pager diff --stat HEAD~1 -- a b",
                     "git log --oneline -5; git show HEAD", "sed -n '1,40p;60p' app.py", "cat app.py 2>/dev/null || echo none", "ls missing 2>&1 | wc -l", "grep x a.py > /dev/null && echo yes",
                     "cat < app.py", "git status\ncat app.py\n", "echo 'rm -rf x; touch y'", 'echo "a\nb"', "cat a.py &> /dev/null", "[ -f app.py ] && cat app.py",
                     "git add -A && git commit -m 'make it faster'", "git commit -q -F message.txt; git push origin main", "git push",
                     "git commit -m \"$(cat <<'EOF'\nFix the parser\n\nIt's `odd`; rm $(x) > y\nEOF\n)\"", "git commit -m \"$(cat <<'END'\nEOF\nEND\n  )\" && git status", "cat <<'EOF'\nx\nEOF",
                     "git commit -m 'Add --output and -O2'", "git log --oneline --pretty=%h -- a", "git diff --exit-code --output-indicator-new=+", "git grep -n --only-matching x", "git show HEAD@{1}", "rg --pretty x",
                     "git push --recurse-submodules=no", "sed -n '$p' a", "printf '%s\\n' \"$HOME\" ${HOME}", "cat a; echo $?", "grep 'x$' a", "ls {a,b}",
                     "echo ';' '>' \\> \"<\" b", "grep '<<' a.py", "grep -c \";\" a.py ; ls", "echo a\\\\\nls", "echo 'a\\' ; ls", "echo \"\" ''"):
            self.assertTrue(claude_code.changes_nothing(line), line)
        for line in ("", "python3 fix.py", "touch x", "echo x > app.py", "echo x >> app.py", "cat a | tee b", "cat a\nrm b", "cat a; rm b", "cat a && rm b", "cat a || rm b", "cat a & rm b",
                     "cat $(rm b)", "cat `rm b`", "echo \"$(rm b)\"", "cat <(rm b)", "cat <<EOF > b\nx\nEOF", "cat <<EOF\n$(rm b)\nEOF", "cat <> b", "cat a\n> b", "cat a >| b", "cat a >&b",
                     "cat a 2> errors", "A=1 cat a", "GIT_EXTERNAL_DIFF=./x git diff", "$TOOL a", "sudo cat a", "env cat a", "xargs cat", "cat() { rm b; }; cat a", "{ rm b; }", "(rm b)",
                     "if true; then rm b; fi", "for f in *; do rm $f; done", "find . -delete", "sort -o a b", "awk '{print > \"b\"}' a", "sed -i s/a/b/ x", "sed -n 's/a/b/w out' x",
                     "sed -n 1p -i x", "sed 1d x", "git commit -m \"$(make x)\"", "git commit -m x && pytest", "git checkout .",
                     # A command hidden after the text's end mark, in a text the shell does read, and beside a text.
                     "git commit -m \"$(cat <<'EOF'\nx\nEOF\nrm b\ncat <<'EOF'\ny\nEOF\n)\"", "git commit -m \"$(cat <<EOF\n$(rm b)\nEOF\n)\"",
                     "git commit -m \"$(cat <<'EOF'\nx\nEOF\n)\"; rm b", "git commit -m \"$(cat <<'EOF'\nx\nEOF\n; rm b)\"", "git commit -m \"$(cat x; rm b)\"",
                     "git commit -m \"$(cat <<'EOF' > b\nx\nEOF\n)\"", "python3 -c \"$(cat <<'EOF'\nopen('b', 'w')\nEOF\n)\"", "git apply x", "git stash", "git fetch --upload-pack=./x", "git push --receive-pack=./x", "git push --exec=./x", "git", "git -C", "git -c core.pager=./x log", "git $SUB", "git diff --output=b",
                     "git diff --output b", "git grep -O./x y", "git log --ext-diff", "rg --pre ./x y", "rg --pre=./x y", "rg --hostname-bin ./x y", "cat 'unfinished", "/tmp/cat a", "./cat a",
                     # What these do is not plain: real shells wrote a file for lines like them.
                     "echo x 2>&1\\\na", "cat a\\\\\ntouch b", "cat a \\\n  b", "ls 2>&1\r", "cat a\rtouch b", "cat a # it's\ntouch b # '",
                     "cat a \\<> b", "cat '<' > b", "cat \\; > b", "git diff ';' cat --output=b", "git diff \"--out\"put=b", "git diff $\"--output=b\"", "cat a >", "cat a > > b",
                     "cat a < > b", "cat a\u00a0b", "cat a >/dev/null\"b\"",
                     # A text that no quote opens, and one that is an option or a part of one.
                     "cat a \\\"$(cat <<'EOF'\nx\nEOF\n)\"\">\" do \"\n\"","echo '\"$(cat <<'EOF'\nit's\ntouch b\nEOF\n)\"'", "git diff \"$(cat <<'EOF'\n--output=b\nEOF\n)\"",
                     "git diff --\"$(cat <<'EOF'\noutput=b\nEOF\n)\"", "git diff \"$(cat <<'EOF'\nEOF\n)\"--output=b",
                     "echo 'x \"$(cat <<'EOF'\nit's\ntouch b\nEOF\n)\" '", "git log -p \"--format=%s \"$(cat <<'EOF'\ny --output=b\nEOF\n)\" z\"", "git log -p --format=\\\"%s\" \"$(cat <<'EOF'\ny --output=b\nEOF\n)\" z\"",
                     "echo $'\\'' ; touch b #'",
                     # Git takes the start of a long option's name, and -O in a row of short options.
                     "git diff --o=b", "git grep --op=./x y", "git grep -lO./x y", "git push --e=./x", "git push --exe ./x", "git push --rece=./x", "git show --ext",
                     # The shell makes words out of braces and variables, and runs some of what stands in ${}.
                     "git diff --{output=b,stat}", "git diff {--output=b,--stat}", "git -C x{,y} show z", "git diff {-..-}", "rg {--pre,./x} y", "sed -n 1p {-i,a}", "git diff $_", "git diff --$X",
                     "sed -n 1p $_", "printf -v PATH .; cat a", "printf -vPATH .", "printf {-v,PATH} .", "echo \"${(e):-${:-\\$}(touch b)}\"", "echo ${x:=y}", "echo $[x]"):
            self.assertFalse(claude_code.changes_nothing(line), line)

    def test_commands_say_whether_they_wrote_and_only_a_run_is_a_test(self):
        def of(name, **inputs):
            events = self.read(prompt(0), use(1, "a", name, **inputs), back(2, "a"))
            start, end = ([event for event in events if event["kind"] == kind][0] for kind in ("call_start", "call_end"))
            return start["type"], start.get("check"), end["wrote"]

        self.assertEqual(of("Bash", command="git diff --stat"), ("command", False, False))
        self.assertEqual(of("Bash", command="python3 fix.py"), ("command", False, None))
        # A test run writes none of the work. A build may write, as `make` can run anything.
        self.assertEqual(of("Bash", command="cd /x && pytest -q"), ("command", True, False))
        self.assertEqual(of("Bash", command="cd /x && make test"), ("command", True, None))
        # A line that only names a test tool runs no test.
        for line in ("cat pytest.ini", "rg vitest package.json", "git log --grep=make", "git commit -m 'make it faster'", "ls tox.ini && grep -n pytest setup.cfg"):
            self.assertEqual(of("Bash", command=line), ("command", False, False), line)
        # A helper agent can write what this log does not hold. A tool that writes is marked as such.
        for name in ("Agent", "Task", "Workflow"):
            self.assertEqual(of(name, prompt="x"), ("subagent", None, None))
        self.assertEqual(of("mcp__host__notify"), ("tool", None, None))
        self.assertEqual(of("Edit", file_path="x"), ("tool", None, True))

    def test_what_runs_after_the_last_test_decides_whether_it_still_counts(self):
        def checked(*after):
            work = (prompt(0), use(1, "a", "Edit", file_path="x"), back(2, "a"), use(3, "b", "Bash", command="pytest"), back(4, "b"))
            return next(atkit.results(self.read(*work, *after, done(9)))).signals["check"]

        for same in ((use(5, "c", "Bash", command="git diff"), back(6, "c")), (use(5, "c", "mcp__host__notify"), back(6, "c")), (use(5, "c", "Bash", command="cat pytest.ini"), back(6, "c")),
                     (use(5, "c", "Bash", command="git add -A && git commit -m x && git push"), back(6, "c"))):
            self.assertEqual(checked(*same), "passed")
        for unsure in ((use(5, "c", "Bash", command="python3 fix.py"), back(6, "c")), (use(5, "c", "Agent", prompt="x"), back(6, "c"))):
            self.assertEqual(checked(*unsure), "not known")
            self.assertEqual(checked(*unsure, use(7, "d", "Bash", command="pytest"), back(8, "d")), "passed")

    def test_a_line_copied_from_another_session_counts_in_its_own_alone(self):
        def of(session, *entries):
            return [{**entry, "sessionId": session} for entry in entries]

        # A session that goes on in a new file copies its history there. Each copied line still names the first session.
        first = of("first", prompt(0), use(1, "a", "Edit", file_path="x"), back(2, "a"), use(3, "b", "Bash", command="pytest"), back(4, "b"), done(5))
        went_on = of("later", {**prompt(10), "message": {"role": "user", "content": "now the next part"}}, use(11, "c", "Edit", file_path="y"), back(12, "c"), done(13))
        for names in (("first", "later"), ("later", "first")):  # whichever file is read first
            folder = self.sessions(**{names[0]: first if names[0] == "first" else first + went_on, names[1]: first if names[1] == "first" else first + went_on})
            events = list(claude_code.read(folder))
            self.assertEqual(sorted((one.task, one.at, one.files) for one in atkit.results(events)), [("first", at(5), ("x",)), ("later", at(13), ("y",))])
            self.assertEqual(atkit.calls(events)[("command", "pytest")]["runs"], 1)
            self.assertEqual(len([event for event in events if event["kind"] == "usage"]), 5)  # eight if the copies counted
            self.assertEqual(Counter(event["task"] for event in events if event["kind"] == "turn_start"), {"first": 1, "later": 1})
            # The new session's turns are counted from its own first line, and what was asked before it is still known.
            self.assertEqual(claude_code.said("later", 1, folder), ("now the next part", "done", None, None))
            self.assertEqual(claude_code.said("first", 1, folder), ("please", "done", None, None))
            # Before its own first turn the new session said nothing: the words in the lines it copied are the old one's.
            self.assertEqual(claude_code.said("later", 0, folder), ("please", None, "now the next part", None))
        # A session that went on with no new ask: the work it finishes is its own, asked for in the lines it copied.
        folder = self.sessions(first=first[:3], later=first[:3] + of("later", use(11, "c", "Edit", file_path="y"), back(12, "c"), done(13)))
        self.assertEqual([(one.task, one.files) for one in atkit.results(claude_code.read(folder))], [("later", ("y",))])
        self.assertEqual(claude_code.said("later", 0, folder), ("please", "done", None, None))
        # A line that names no session is its file's own, as before.
        self.assertFalse(claude_code.copied(prompt(0), "any"))

    def test_a_line_counts_once_however_often_its_session_saved_it(self):
        def named(*entries):
            return [{**entry, "uuid": f"line at {entry['timestamp']}"} for entry in entries]

        whole = named(*self.WORK, {**prompt(20), "message": {"role": "user", "content": "now the next part"}}, use(21, "d", "Edit", file_path="y"), back(22, "d"), done(23))
        other = named(prompt(10), use(11, "e", "Edit", file_path="z"), back(12, "e"), done(13))
        expected = self.read(*whole)
        self.assertEqual([one.at for one in atkit.results(expected)], [at(7), at(23)])
        # A log can save its lines again, as when the session moves to another folder.
        self.assertEqual(self.read(*whole[:6], *({**entry, "cwd": "/another/place"} for entry in whole[2:6]), *whole[6:]), expected)
        # A session's log can also lie in two folders: whole in both, in part in either, or with lines of its own in each.
        for one, two in ((whole, whole), (whole, whole[:5]), (whole[:5], whole), (whole[:3] + whole[8:], whole[:8]), (whole[:8], whole[:3] + whole[8:])):
            for between in ({}, {"b/s2": other}):
                folder = self.sessions(**{"a/s1": one, **between, "c/s1": two})
                events = list(claude_code.read(folder))
                self.assertEqual([event for event in events if event["task"] == "s1"], expected)
                self.assertEqual([one.task for one in atkit.results(events)], ["s1", "s1"] + ["s2"] * len(between))
                self.assertEqual(claude_code.said("s1", 2, folder), ("now the next part", "done", None, None))
        # A session is as new as the newest of its logs, and is then read from them all.
        os.utime(Path(folder) / "project" / "a" / "s1.jsonl", (0, 0))
        self.assertEqual([event for event in claude_code.read(folder, days=1) if event["task"] == "s1"], expected)

    def test_the_report_needs_no_folder(self):
        home = claude_code.HOME
        self.addCleanup(setattr, claude_code, "HOME", home)
        claude_code.HOME = Path(self.sessions(s1=self.WORK))
        printed, said = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(said):
            self.assertEqual(cli.main(["report", "--days", "1"]), 0)
        self.assertRegex(printed.getvalue(), r"Results the agent called ready\s+1\n  implied, with no claim logged\s+1\n")
        self.assertRegex(printed.getvalue(), r"s1\s+not clear\s+passed")
        # A long history takes a while, so it says what it is doing before it starts, and apart from the report.
        self.assertIn("Reading the last day of the agents' own logs.", said.getvalue())
        # Where it finds no logs at all, it says what to do for another agent.
        claude_code.HOME = claude_code.HOME / "none"
        said = io.StringIO()
        with contextlib.redirect_stderr(said), self.assertRaises(SystemExit):
            cli.main(["report"])
        found = f"found no agent logs: no Claude Code or Codex sessions, and no events in {cli.shown(sources.inbox())}. Name a folder of events: atkit"
        self.assertIn(f"{found} report FOLDER", said.getvalue())
        self.assertNotIn("Reading", said.getvalue())
        # The page opens all the same, for its experiments, and its labelling screen says what is missing.
        served = []
        with mock.patch.object(page, "serve", lambda app, port: served.append(app)):
            self.assertEqual(cli.main(["ui"]), 0)
        with self.assertRaisesRegex(ValueError, re.escape(f"{found} ui FOLDER")):
            served[0].labelled()


def codex_line(seconds, kind, **payload):
    return {"timestamp": stamp(seconds), "type": kind, "payload": payload}


def codex_meta(ident, parent=None):
    return codex_line(0, "session_meta", id=ident, session_id=parent or ident, cwd="/no/such/repo", cli_version="0.171.0", **({"parent_thread_id": parent} if parent else {}))


def codex_turn(seconds, trigger="composer"):
    return codex_line(seconds, "event_msg", type="task_started", turn_attribution={"turn_trigger": trigger})


def codex_end(seconds, stopped=True):
    return codex_line(seconds, "event_msg", type="task_complete" if stopped else "turn_aborted")


def codex_item(start, end, ident, kind, **fields):
    milliseconds = int(at(start).timestamp() * 1000), int(at(end).timestamp() * 1000)
    return codex_line(end, "event_msg", type="item_completed", started_at_ms=milliseconds[0], completed_at_ms=milliseconds[1], item={"id": ident, "type": kind, **fields})


def codex_words(seconds, ident, kind, words):
    return codex_item(seconds, seconds, ident, kind, content=[{"type": "text", "text": words}])


def codex_change(start, ident, path="app.py", old=LINES[0], new=LINES[1]):
    return codex_item(start, start + 1, ident, "FileChange", status="completed", changes={path: {"type": "update", "unified_diff": f"@@ -1 +1 @@\n-{old}\n+{new}\n", "move_path": None}})


def codex_command(start, ident, line, code=0, output=""):
    return codex_item(start, start + 1, ident, "CommandExecution", command=json.dumps(["/bin/zsh", "-lc", line]), exit_code=code, status="completed" if code == 0 else "failed",
                      aggregated_output=output)


class TestCodex(unittest.TestCase):
    def home(self, **files):
        """A Codex folder whose sessions folder holds these files, by name, each a list of lines."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        day = Path(folder.name) / "sessions" / "2026" / "01" / "01"
        day.mkdir(parents=True)
        for name, lines in files.items():
            (day / f"rollout-{name}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
        return Path(folder.name)

    def read(self, **files):
        return list(codex.read(self.home(**files)))

    WORK = [codex_meta("s1"), codex_line(0, "turn_context", cwd="/no/such/repo", model="model-b"), codex_turn(1), codex_words(1, "u1", "UserMessage", "please fix it"),
            codex_change(2, "f1"), codex_command(4, "c1", "pytest -q", output="1 passed"), codex_words(6, "a1", "AgentMessage", "done, the tests pass"), codex_end(7)]

    def test_a_turn_that_changed_files_and_stopped_is_an_implied_result(self):
        events = self.read(s1=[*self.WORK, codex_turn(20), codex_words(20, "u2", "UserMessage", "now the docs")])
        (result,) = [event for event in events if event["kind"] == "result"]
        self.assertEqual((result["at"], result["turn"], result["implied"], result["repo"]), (at(7), 1, True, "/no/such/repo"))
        change = next(event for event in events if event["kind"] == "call_end" and event["id"] == "f1")
        one = kept.fingerprint
        self.assertEqual((change["at"], change["wrote"], change["files"], change["added"], change["removed"], change["sketches"]),
                         (at(3), True, ["app.py"], {"app.py": [one(LINES[1])]}, {"app.py": [one(LINES[0])]}, {one(LINES[1]): kept.sketch(LINES[1])}))
        test = next(event for event in events if event["kind"] == "call_start" and event["id"] == "c1")
        self.assertEqual((test["at"], test["type"], test["name"], test["check"]), (at(4), "command", "pytest", True))
        self.assertNotIn("please", json.dumps([{**event, "at": str(event["at"])} for event in events]))  # no words go into an event
        (labelled,) = atkit.results(events)
        self.assertEqual((labelled.signals["check"], labelled.signals["again"]), ("passed", "left alone"))
        # The session's end ends the work too, as a person writing again does.
        self.assertEqual(len([event for event in self.read(s1=self.WORK) if event["kind"] == "result"]), 1)

    def test_an_agent_s_own_file_counts_for_its_session_and_its_words_are_no_person_s(self):
        main = [codex_meta("s1"), codex_turn(1), codex_end(8), codex_turn(20)]
        agent = [codex_meta("c1", parent="s1"), codex_turn(2), codex_words(2, "u9", "UserMessage", "do the change"), codex_change(3, "f9"), codex_end(5)]
        events = self.read(s1=main, x1=agent)  # the agent's file comes after the session's own
        self.assertEqual([event["kind"] for event in events if event["kind"] in ("turn_start", "message", "result")],
                         ["turn_start", "message", "result", "turn_start", "message"])
        self.assertEqual({event["task"] for event in events}, {"s1"})
        # A record kept in two files counts once.
        twice = self.read(s1=[*main[:2], codex_change(3, "f9"), *main[2:]], x1=agent)
        self.assertEqual(len([event for event in twice if event["kind"] == "call_start"]), 1)

    def test_a_turn_something_else_starts_goes_on_with_the_work_and_a_stopped_turn_ends_none(self):
        reviewed = [codex_meta("s1"), codex_turn(1), codex_change(2, "f1"), codex_end(5), codex_turn(6, trigger="guardian_review"), codex_end(9), codex_turn(20)]
        (result,) = [event for event in self.read(s1=reviewed) if event["kind"] == "result"]
        self.assertEqual((result["at"], result["turn"]), (at(9), 2))
        stopped = [codex_meta("s1"), codex_turn(1), codex_change(2, "f1"), codex_end(5, stopped=False), codex_turn(20)]
        self.assertEqual([event for event in self.read(s1=stopped) if event["kind"] == "result"], [])
        # A review still at work when the person writes again: the agent had not stopped, so nothing was called ready.
        busy = [codex_meta("s1"), codex_turn(1), codex_change(2, "f1"), codex_end(5), codex_turn(6, trigger="guardian_review"), codex_turn(20)]
        self.assertEqual([event for event in self.read(s1=busy) if event["kind"] == "result"], [])

    def test_a_commit_and_the_tokens(self):
        usage = codex_line(6, "token_usage_record", response_id="r1", usage={"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 7})
        lines = [*self.WORK[:-1], codex_command(5, "g1", "git commit -m x", output="[main 4f2a9c1] x\n 1 file changed"), usage, usage, self.WORK[-1]]
        events = self.read(s1=lines)
        (result,) = [event for event in events if event["kind"] == "result"]
        self.assertEqual(result["commit"], "4f2a9c1")
        self.assertIn("git commit -m x", [event.get("line") for event in events if event["kind"] == "call_start"])
        (spent,) = [event for event in events if event["kind"] == "usage"]
        self.assertEqual((spent["model"], spent["input"], spent["cached_input"], spent["output"]), ("model-b", 40, 60, 7))
        self.assertEqual([event["harness_version"] for event in events if event["kind"] == "turn_start"], ["0.171.0"])
        with_effort = [codex_line(0, "turn_context", cwd="/no/such/repo", model="model-b", effort="high") if line.get("type") == "turn_context" else line for line in lines]
        (spent,) = [event for event in self.read(s1=with_effort) if event["kind"] == "usage"]
        self.assertEqual(spent["effort"], "high")

    def test_a_file_in_another_shape_is_left_out_and_counted(self):
        home = self.home(s1=self.WORK, s2=[codex_meta("s2"), codex_turn(1), codex_end(5)], s3=[{"type": "something else", "payload": {}}])
        self.assertEqual({event["task"] for event in codex.read(home)}, {"s1"})
        self.assertEqual(codex.unknown(home), 1)
        # A session with no turns yet is in no other shape.
        self.assertEqual(codex.unknown(self.home(s4=[codex_meta("s4")])), 0)

    def test_a_change_to_codex_s_own_folder_is_no_work(self):
        note = str(codex.home() / "memories" / "note.md")
        events = self.read(s1=[codex_meta("s1"), codex_turn(1), codex_words(1, "u1", "UserMessage", "please"), codex_change(2, "f1", path=note), codex_end(7)])
        (end,) = [event for event in events if event["kind"] == "call_end"]
        self.assertEqual((end["wrote"], end.get("files")), (False, None))
        self.assertEqual([event for event in events if event["kind"] == "result"], [])

    def test_what_was_said_around_a_turn(self):
        # A review's own prompt between the person's messages is no word of the person's.
        review = [codex_turn(10, trigger="guardian_review"), codex_words(10, "r1", "UserMessage", "review this"), codex_end(12)]
        home = self.home(s1=[*self.WORK, *review, codex_turn(20), codex_words(20, "u2", "UserMessage", "now the docs")])
        self.assertEqual(codex.said("s1", 1, home), ("please fix it", "done, the tests pass", "now the docs", None))
        self.assertEqual(codex.said("s9", 1, home), (None, None, None, None))
        self.assertEqual([(path, lines) for _, path, lines in codex.wrote("s1", home)], [("app.py", [f"-{LINES[0]}", f"+{LINES[1]}"])])

    def test_a_command_line_and_a_change_as_codex_records_them(self):
        self.assertEqual(codex.command(json.dumps(["/bin/zsh", "-lc", "cd /x && pytest -q"])), "cd /x && pytest -q")
        self.assertEqual(codex.command(json.dumps(["git", "status", "a b"])), "git status 'a b'")
        self.assertEqual(codex.command("ls -la"), "ls -la")
        one = kept.fingerprint
        fields = codex.edits({"new.py": {"type": "add", "content": "\n".join(LINES[:2])}, "old.py": {"type": "delete", "content": LINES[2]}})
        self.assertEqual((fields["files"], fields["added"], fields["removed"]), (["new.py", "old.py"], {"new.py": sorted(map(one, LINES[:2]))}, {"old.py": [one(LINES[2])]}))


class TestChange(unittest.TestCase):
    def work(self, version, start, label, messages, tasks=6, model="model-a", provider="anthropic"):
        """Events and results of a few tasks of one turn each, run by one harness version."""
        made, results = [], []
        for n in range(tasks):
            task, begin = f"{version}-{start}-{n}", at(start + 10 * n)
            made += [{"kind": "turn_start", "task": task, "turn": 1, "at": begin, "harness_version": version, "provider": provider},
                     {"kind": "usage", "task": task, "turn": 1, "at": begin, "model": model, "input": 100, "output": 10},
                     *({"kind": "message", "task": task, "turn": 1, "at": begin, "mode": "start"} for _ in range(messages)),
                     {"kind": "call_end", "task": task, "turn": 1, "at": begin, "id": "c", "failed": False},
                     {"kind": "turn_end", "task": task, "turn": 1, "at": begin, "outcome": "completed"}]
            results.append(kept.Result(task, 1, begin, None, {}, label))
        return made, results

    def checked(self, *parts, when=None):
        turns = change.Turns()
        for made, _ in parts:
            for event in made:
                turns.add(event)
        return turns, change.check(turns.turns(), [one for _, results in parts for one in results], when)

    def test_a_new_harness_version_is_a_change_and_each_number_gets_its_verdict(self):
        turns, (found,) = self.checked(self.work("1.0", 0, "not kept", 1), self.work("1.1", 1000, "kept", 3))
        self.assertEqual((found["field"], found["value"], found["at"], found["groups"], found["tasks"]), ("harness_version", "1.1", at(1000), 1, {"before": 6, "since": 6}))
        numbers = found["numbers"]
        self.assertEqual({name: row["verdict"] for name, row in numbers.items()},
                         {"kept share": "helped", "turns completed": "not clear", "messages per task": "worse", "calls that failed": "not clear",
                          "tokens per kept result": "not clear"})
        self.assertEqual((numbers["kept share"]["before"], numbers["kept share"]["since"], numbers["messages per task"]["change"]), (0.0, 100.0, 2.0))
        self.assertIsNone(numbers["tokens per kept result"]["before"])  # nothing was kept before
        # A value seen from the start is no change, and a model named <synthetic> is no model.
        self.assertEqual([one[:2] + one[3:] for one in change.changes(turns.turns())], [("harness_version", "1.1", "anthropic")])
        self.assertFalse(change.real("<synthetic>"))

    def test_groups_too_small_or_on_one_side_compare_nothing(self):
        _, (found,) = self.checked(self.work("1.0", 0, "kept", 1, tasks=2), self.work("1.1", 1000, "kept", 1))
        self.assertEqual((found["groups"], {row["verdict"] for row in found["numbers"].values()}), (0, {"not clear"}))
        # A model change is compared by effort alone: grouped by the model too, no group would be on both sides.
        _, found = self.checked(self.work("1.0", 0, "kept", 1, model="model-a"), self.work("1.0", 1000, "kept", 1, model="model-b"))
        self.assertEqual([(one["field"], one["value"], one["groups"]) for one in found], [("model", "model-b", 1)])
        # Another agent's new version is not read in this agent's work, and a change that compares nothing is said in one line.
        _, found = self.checked(self.work("1.0", 0, "kept", 1), self.work("1.0", 1000, "kept", 1), self.work("0.9", 500, "kept", 1, model="model-o", provider="openai"))
        self.assertEqual([(one["field"], one["value"], one["groups"]) for one in found], [("model", "model-o", 0), ("harness_version", "0.9", 0)])
        self.assertIn("2 more changes not compared: no model and effort ran 3 tasks or more on both sides of them", cli.changed(found))

    def test_the_check_names_a_day_and_fails_a_ci_job_when_a_number_is_worse(self):
        _, (found,) = self.checked(self.work("1.0", 0, "kept", 1), self.work("1.0", 1000, "kept", 3), when=at(500))
        self.assertEqual((found["field"], found["numbers"]["messages per task"]["verdict"]), (None, "worse"))
        text = cli.changed([found])
        self.assertIn("Your change on 2026-01-01 00:08 UTC", text)
        self.assertRegex(text, r"messages per task +1\.0 +3\.0 +\+2\.0 +\+2\.0 to \+2\.0 +worse")
        self.assertIn("1 number is clearly worse", text)
        with tempfile.TemporaryDirectory() as folder:
            made = self.work("1.0", 0, "kept", 1)[0] + self.work("1.0", 1000, "kept", 3)[0]
            for task in {one["task"] for one in made}:
                lines = [{"format": "atkit", "version": 1}] + [{**one, "at": one["at"].isoformat()} for one in made if one["task"] == task]
                (Path(folder) / f"{task}.jsonl").write_text("".join(json.dumps(one) + "\n" for one in lines))
            with contextlib.redirect_stdout(io.StringIO()) as said:
                self.assertEqual(cli.main(["check", folder, "--since", "2026-01-01T00:08:00"]), 1)
                self.assertEqual(cli.main(["check", folder]), 0)
            self.assertIn("No change in the events: name the day of one with --since.", said.getvalue())


class TestGuard(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        environ = mock.patch.dict(os.environ, {"ATKIT_HOME": str(self.root / "atkit")})
        environ.start()
        self.addCleanup(environ.stop)

    def test_each_result_gets_one_record_of_what_made_it_kept_once(self):
        def at(seconds):
            return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)
        made = [{"kind": "turn_start", "task": "t", "turn": 1, "at": at(0), "harness_version": "1.2", "setup": "s1", "effort": "high", "base": "abc1234", "started_by": "person"},
                {"kind": "usage", "task": "t", "turn": 1, "at": at(1), "model": "model-a"},
                {"kind": "ask", "task": "t", "turn": 1, "at": at(2), "id": "c1", "what": "command"},
                {"kind": "answer", "task": "t", "turn": 1, "at": at(3), "id": "c1", "outcome": "allowed"},
                {"kind": "result", "task": "t", "turn": 1, "at": at(4), "ready": True, "commit": "4f2a9c1", "repo": "/a/secret/path"},
                {"kind": "turn_start", "task": "t", "turn": 2, "at": at(5)},
                {"kind": "usage", "task": "t", "turn": 2, "at": at(6), "model": "model-b", "effort": "low"},
                {"kind": "result", "task": "t", "turn": 2, "at": at(7), "ready": False},
                {"kind": "result", "task": "t", "turn": 2, "at": at(8), "ready": True, "implied": True}]
        records = guard.Records()
        for one in made:
            records.add(one)
        first, second = records.made
        self.assertEqual(first, {"format": "atkit-record", "version": 1, "task": "t", "turn": 1, "at": "2026-01-01T00:00:04Z", "models": ["model-a"], "effort": "high",
                                 "setup": "s1", "harness_version": "1.2", "base": "abc1234", "asks": {"command allowed": 1}, "commit": "4f2a9c1", "implied": False})
        self.assertEqual((second["models"], second["effort"], second["asks"], second["commit"], second["implied"]), (["model-b"], "low", {}, None, True))
        path = self.root / "records.jsonl"
        self.assertEqual((guard.keep(records.made, path), guard.keep(records.made, path)), (2, 0))  # read again, nothing twice
        path.write_text(path.read_text() + '{"task": "cut sh')  # a stop cut the last line short
        self.assertEqual(guard.keep([{**first, "turn": 9}], path), 1)
        lines = path.read_text().splitlines()
        self.assertEqual((len(lines), json.loads(lines[-1])["turn"]), (4, 9))
        self.assertNotIn("secret", path.read_text())

    def test_a_line_is_split_into_its_commands_and_one_that_can_run_more_is_never_covered(self):
        words = lambda line: [one["words"] for one in guard.commands(line)]
        self.assertEqual(words("git status && mvn -q test 2>&1 | tail -5; ls\nrm b"), [["git", "status"], ["mvn", "-q", "test"], ["tail", "-5"], ["ls"], ["rm", "b"]])
        self.assertEqual(words('echo "a;b" "(c)" | grep a'), [["echo", "a;b", "(c)"], ["grep", "a"]])  # quoted, they are words
        self.assertEqual([(one["words"], one["writes"]) for one in guard.commands("sort < in.txt > out.txt 2>/dev/null >&2")], [(["sort"], ["out.txt", "/dev/null"])])
        for line in ("echo $(whoami)", "echo `id`", "diff <(ls a) b", "FOO=1 make", "(cd x && ls)", "f() { ls; }", "echo 'open"):
            self.assertIsNone(guard.commands(line), line)
        rules = {"allow": [("prefix", ("git", "status")), ("prefix", ("mvn",)), ("prefix", ("tail",)), ("prefix", ("ls",))], "deny": [("prefix", ("mvn", "deploy"))]}
        self.assertEqual([guard.covered(rules, line) for line in ("git status --short | tail -3", "mvn test 2>&1 | tail -5", "git status && git push", "mvn deploy",
                                                                  "FOO=1 ls", "ls $(pwd)", "", "> out.txt")], [True, True, False, False, False, False, False, False])

    def test_a_policy_is_read_from_claude_code_s_settings_or_from_one_rule_per_line(self):
        settings = self.root / "settings.json"
        settings.write_text(json.dumps({"permissions": {"allow": ["Bash(git log:*)", "Bash(npm run build)", "Bash(ls *)", "Read", "WebFetch(domain:example.com)", 7],
                                                        "deny": ["Bash(git log -p:*)"]}}))
        plain = self.root / "policy.txt"
        plain.write_text("# what CI may run\npytest -q\n\ngit 'diff'\n")
        rules = guard.policy(settings, plain)
        self.assertEqual(rules, {"allow": [("prefix", ("git", "log")), ("exact", ("npm", "run", "build")), ("glob", "ls *"), ("prefix", ("pytest", "-q")), ("prefix", ("git", "diff"))],
                                 "deny": [("prefix", ("git", "log", "-p"))]})
        self.assertEqual([guard.covered(rules, line) for line in ("git log --oneline", "git log -p x", "npm run build", "npm run build --prod", "ls -la", "pytest -q tests", "pytest")],
                         [True, False, True, False, True, True, False])
        self.assertEqual((guard.claude("Bash"), guard.claude("Bash(*)"), guard.claude("Edit(src/**)")), (("prefix", ()), ("prefix", ()), None))
        plain.write_text("git 'log\n")
        with self.assertRaisesRegex(ValueError, "policy.txt:1: an unclosed quote"):
            guard.policy(plain)
        with self.assertRaisesRegex(ValueError, "cannot read the policy"):
            guard.policy(self.root / "none.json")

    def test_each_line_gets_the_risks_to_look_at_again(self):
        for line, found in (("rm -rf build", {"deletes"}), ("git clean -fdx", {"deletes"}), ("find . -name '*.o' -delete", {"deletes"}),
                            ("curl -s https://example.com", {"network"}), ("git push origin main", {"network"}), ("npm install left-pad", {"network"}),
                            ("cp a /etc/b", {"writes outside the workspace"}), ("cp /etc/hosts ./h", set()), ("echo x > ../out", {"writes outside the workspace"}),
                            ("echo x 2>/dev/null", set()), ("tee -a ~/notes", {"writes outside the workspace"}), ("dd if=a of=/tmp/b", {"writes outside the workspace"}),
                            ("xargs rm < list", {"runs another command", "deletes"}), ("bash -c 'ls'", {"runs another command"}), ("echo $(id)", {"runs another command"}),
                            ("find . -exec cat {} +", {"runs another command"}), ("env", set()), ("git status", set())):
            self.assertEqual(guard.risks(line), found, line)

    def test_guard_counts_the_asks_a_policy_would_answer_by_itself(self):
        def at(seconds):
            return datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)
        made = []
        for n, (line, outcome) in enumerate((("git push", "allowed"), ("rm -rf build", "denied"), ("make", "allowed"), (None, "allowed"))):
            ident = f"c{n}"
            made += [{"kind": "call_start", "task": "t", "turn": 1, "at": at(100 * n), "id": ident, "type": "command" if line else "tool", "name": "x", "line": line},
                     {"kind": "ask", "task": "t", "turn": 1, "at": at(100 * n), "id": ident, "what": "command" if line else "file"},
                     {"kind": "answer", "task": "t", "turn": 1, "at": at(100 * n + 90), "id": ident, "outcome": outcome},
                     {"kind": "call_end", "task": "t", "turn": 1, "at": at(100 * n + 91), "id": ident, "asked": True}]
        made.append({"kind": "call_end", "task": "t", "turn": 1, "at": at(999), "id": "other", "asked": False})
        replay = guard.Replay(guard.policy(self.policy("git\nrm\n")))
        for one in made:
            replay.add(one)
        self.assertEqual((replay.known, dict(replay.asks)), (5, {("command", "allowed"): 2, ("command", "denied"): 1, ("file", "allowed"): 1}))
        self.assertEqual(replay.answered, {"asks": 2, "seconds": 180.0, "denied": 1, "writes outside the workspace": 0, "network": 1, "deletes": 1, "runs another command": 0})
        text = cli.guarded(replay, [Path("p")])
        self.assertRegex(text, r"Asks to you +4  of 5 calls whose logs say\n  command allowed +2\n  command denied +1\n  file allowed +1\n  the policy answers by itself +2\n"
                               r"    minutes until each call ended +3  \(the waiting saved is at most this\)\n    that you denied +1")
        self.assertIn("Asks to you: not known", cli.guarded(guard.Replay(replay.rules), [Path("p")]))

    def policy(self, text):
        path = self.root / "policy.txt"
        path.write_text(text)
        return path

    def test_guard_replays_a_policy_on_the_logs_and_shows_no_line(self):
        folder = self.root / "events"
        folder.mkdir()
        lines = ["git status", "git push origin main", "rm -rf build", "pytest -q", "pytest -q --secret-word"]
        made = [{"format": "atkit", "version": 1}] + [{"kind": "call_start", "task": "t", "turn": 1, "at": f"2026-01-01T00:00:0{n}Z", "id": f"c{n}", "type": "command",
                                                       "name": line.split()[0], "line": line} for n, line in enumerate(lines)]
        made.append({"kind": "call_start", "task": "t", "turn": 1, "at": "2026-01-01T00:00:09Z", "id": "c9", "type": "command", "name": "make"})  # no line logged
        (folder / "t.jsonl").write_text("".join(json.dumps(one) + "\n" for one in made))
        policy = self.root / "policy.txt"
        policy.write_text("git\nrm\n")
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(cli.main(["guard", str(folder), "--policy", str(policy)]), 0)
        text = said.getvalue()
        self.assertIn("Policy: 2 allow and 0 deny rules about commands", text)
        self.assertRegex(text, r"Command lines +5\n  covered by the policy +3  60%\n  calls whose line was not logged +1")
        self.assertRegex(text, r"network +1\n  deletes +1")
        self.assertRegex(text, r"\ngit +2 +2 +1")
        self.assertNotIn("secret-word", text)
        self.assertIn("Change record: 0 results, 0 not recorded before", text)
        policy.write_text("# nothing yet\n")
        with contextlib.redirect_stdout(io.StringIO()) as said:
            cli.main(["guard", str(folder), "--policy", str(policy)])
        self.assertIn("It allows no command, so it covers no line.", said.getvalue())
        with contextlib.redirect_stderr(io.StringIO()) as said, self.assertRaises(SystemExit):
            cli.main(["guard", str(folder), "--policy", str(self.root / "none.txt")])
        self.assertIn("cannot read the policy", said.getvalue())


class TestSources(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.addCleanup(setattr, claude_code, "HOME", claude_code.HOME)
        claude_code.HOME = self.root / "claude"
        environ = mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root / "codex"), "ATKIT_HOME": str(self.root / "atkit")})
        environ.start()
        self.addCleanup(environ.stop)

    def app(self, *written):
        (self.root / "atkit" / "events" / "an-app").mkdir(parents=True)
        lines = [{"format": "atkit", "version": events.VERSION}, *written]
        (self.root / "atkit" / "events" / "an-app" / "t1.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))

    def codex(self, **files):
        day = self.root / "codex" / "sessions" / "2026" / "01" / "01"
        day.mkdir(parents=True, exist_ok=True)
        for name, lines in files.items():
            (day / f"rollout-{name}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))

    def test_every_source_is_found_without_naming_a_folder(self):
        self.assertEqual(sources.found(), [])
        (self.root / "claude" / "p").mkdir(parents=True)
        (self.root / "claude" / "p" / "c1.jsonl").write_text("".join(json.dumps(entry, separators=(",", ":")) + "\n" for entry in TestClaudeCode.WORK))
        self.codex(s1=TestCodex.WORK, s2=[codex_meta("s2"), codex_turn(1)])
        self.app({"kind": "turn_start", "task": "t1", "turn": 1, "at": "2026-01-01T00:00:00Z"})
        self.assertEqual([(name, count, unread) for name, _, count, unread, _ in sources.found()], [("Claude Code", 1, 0), ("Codex", 2, 1), ("an-app", 1, 0)])
        self.assertEqual({event["task"] for event in sources.read()}, {"t1", "c1", "s1"})
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(cli.main(["sources", "--days", "100000"]), 0)
        self.assertRegex(printed.getvalue(), r"Codex\s+known\s+2\s+1\s+\S+codex\n")
        self.assertIn("a newer AtKit may read them", printed.getvalue())

    def test_a_session_an_application_already_holds_is_not_read_again(self):
        self.codex(s1=TestCodex.WORK)
        self.app({"kind": "turn_start", "task": "t1", "turn": 1, "at": "2026-01-01T00:00:00Z", "agent_session": "s1"})
        self.assertEqual({event["task"] for event in sources.read()}, {"t1"})

    def claude(self, projects, name):
        """A Claude Code session in a projects folder, its lines as the agent writes them."""
        (projects / "p").mkdir(parents=True, exist_ok=True)
        lines = [{**entry, "sessionId": name, "uuid": f"{name}-{place}"} for place, entry in enumerate(TestClaudeCode.WORK)]
        (projects / "p" / f"{name}.jsonl").write_text("".join(json.dumps(line, separators=(",", ":")) + "\n" for line in lines))

    def search(self, *places):
        self.addCleanup(setattr, sources, "places", sources.places)
        sources.places = lambda: list(places)

    def test_agents_folders_are_found_by_their_shape_wherever_an_app_keeps_them(self):
        apps, home = self.root / "apps", self.root / "home"
        self.search((apps, sources.DEEP, False), (home, sources.SHALLOW, True))
        self.claude(apps / "An App" / "claude-home" / "projects", "c1")
        self.claude(apps / "An App" / "runtime" / "sdk" / "accounts" / "work" / "projects", "c2")
        self.claude(apps / "Deep" / "a" / "b" / "c" / "d" / "e" / "projects", "c3")  # as deep as AtKit looks
        self.claude(apps / "Deeper" / "a" / "b" / "c" / "d" / "e" / "f" / "projects", "c4")
        day = apps / "Other" / "codex-home" / "sessions" / "2026" / "01" / "01"
        day.mkdir(parents=True)
        (day / "rollout-s1.jsonl").write_text("".join(json.dumps(line) + "\n" for line in TestCodex.WORK))
        (apps / "Tool" / "out").mkdir(parents=True)
        (apps / "Tool" / "out" / "t9.jsonl").write_text(json.dumps({"format": "atkit", "version": events.VERSION}) + "\n"
                                                         + json.dumps({"kind": "turn_start", "task": "t9", "turn": 1, "at": "2026-01-01T00:00:00Z"}) + "\n")
        # Folders with the same names whose files are none of these, and a link back up, are passed by.
        (apps / "Notes" / "projects" / "p").mkdir(parents=True)
        (apps / "Notes" / "projects" / "p" / "x.jsonl").write_text(json.dumps({"type": "note"}) + "\n")
        (apps / "Logs" / "sessions").mkdir(parents=True)
        (apps / "Logs" / "sessions" / "rollout-y.jsonl").write_text(json.dumps({"type": "other"}) + "\n")
        (apps / "Loop").mkdir()
        (apps / "Loop" / "back").symlink_to(apps)
        # In the home folder only hidden folders are looked in, and never AtKit's own.
        self.claude(home / ".tool" / "projects", "c5")
        self.claude(home / "visible" / "projects", "c6")
        self.claude(home / "projects", "c7")  # the place itself is no agent's folder, and the search goes on below it
        environ = mock.patch.dict(os.environ, {"ATKIT_HOME": str(home / ".atkit")})
        environ.start()
        self.addCleanup(environ.stop)
        (home / ".atkit" / "events" / "an-app").mkdir(parents=True)
        (home / ".atkit" / "events" / "an-app" / "t1.jsonl").write_text(json.dumps({"format": "atkit", "version": events.VERSION}) + "\n")
        found = sorted((one.kind, one.how, one.folder.relative_to(self.root).as_posix()) for one in sources.sources())
        self.assertEqual(found, [("Claude Code", "found", "apps/An App/claude-home/projects"),
                                 ("Claude Code", "found", "apps/An App/runtime/sdk/accounts/work/projects"),
                                 ("Claude Code", "found", "apps/Deep/a/b/c/d/e/projects"),
                                 ("Claude Code", "found", "home/.tool/projects"),
                                 ("Codex", "found", "apps/Other/codex-home"),
                                 ("events", "found", "apps/Tool/out"),
                                 ("events", "inbox", "home/.atkit/events/an-app")])
        self.assertEqual({event["task"] for event in sources.read()}, {"c1", "c2", "c3", "c5", "s1", "t9"})
        self.assertEqual(sources.said("c2", 1)[0], "please")
        self.assertIn("found", cli.listed(sources.found(), 14))

    def test_a_session_in_two_folders_is_read_once(self):
        backup = self.root / "apps" / "Backup"
        self.search((self.root / "apps", sources.DEEP, False))
        self.claude(self.root / "claude", "c1")
        self.claude(backup / "claude-home" / "projects", "c1")
        self.codex(s1=TestCodex.WORK)
        copy = backup / "codex-home" / "sessions" / "2026" / "01" / "01"
        copy.mkdir(parents=True)
        shutil.copy(self.root / "codex" / "sessions" / "2026" / "01" / "01" / "rollout-s1.jsonl", copy)
        self.assertEqual([one.how for one in sources.sources()], ["known", "known", "found", "found"])
        self.assertEqual(list(sources.read()), [*claude_code.read(self.root / "claude"), *codex.read(self.root / "codex")])

    def test_a_folder_can_be_added_and_a_source_switched_off(self):
        elsewhere, apps = self.root / "disk" / "old-claude", self.root / "apps"
        self.search((apps, sources.DEEP, False))
        self.claude(elsewhere / "projects", "c8")
        self.claude(self.root / "claude", "c1")
        self.claude(apps / "Desk" / "one" / "projects", "c2")
        self.claude(apps / "Desk" / "two" / "projects", "c3")

        def command(*words):
            printed = io.StringIO()
            with contextlib.redirect_stdout(printed):
                self.assertEqual(cli.main(["sources", *words]), 0)
            return printed.getvalue()

        self.assertIn("added", command("add", str(elsewhere)))
        self.assertEqual({event["task"] for event in sources.read()}, {"c1", "c2", "c3", "c8"})
        # Off, a folder switches off every source in it: they stay listed, and are not read.
        command("off", str(apps / "Desk"))
        self.assertEqual({event["task"] for event in sources.read()}, {"c1", "c8"})
        self.assertEqual(sorted(how for *_, how in sources.found()), ["added", "found, off", "found, off", "known"])
        self.assertEqual(sources.said("c2", 1), (None, None, None, None))
        # On again, they are read again. A known place is switched off by its folder too.
        command("on", str(apps / "Desk"))
        command("off", str(self.root / "claude"))
        self.assertEqual({event["task"] for event in sources.read()}, {"c2", "c3", "c8"})
        # An added folder that has gone is said, and not read.
        shutil.rmtree(elsewhere)
        self.assertIn(f"Added, and no longer there or holding nothing AtKit reads: {cli.shown((elsewhere / 'projects').resolve())}", command())
        self.assertEqual({event["task"] for event in sources.read()}, {"c2", "c3"})
        # A folder that holds nothing AtKit reads is refused, as is a change with no folder, and a sources file AtKit
        # did not write stops every command that reads it.
        for words in (["add", str(apps / "Desk")], ["off"]):
            said = io.StringIO()
            with contextlib.redirect_stderr(said), self.assertRaises(SystemExit):
                cli.main(["sources", *words])
            self.assertIn("atkit: error:", said.getvalue())
        (self.root / "atkit" / "sources.json").write_text("[]")
        for words in (["sources"], ["report"]):
            said = io.StringIO()
            with contextlib.redirect_stderr(said), self.assertRaises(SystemExit):
                cli.main(words)
            self.assertIn("is not AtKit's sources file", said.getvalue())
            self.assertNotIn("Traceback", said.getvalue())

    def test_words_come_from_the_log_that_holds_the_session(self):
        self.codex(s1=[*TestCodex.WORK, codex_turn(20), codex_words(20, "u2", "UserMessage", "now the docs")])
        self.assertEqual(sources.said("s1", 1), ("please fix it", "done, the tests pass", "now the docs", None))
        self.assertEqual(sources.later("s1", 1), ("please fix it", ["now the docs"]))
        self.assertEqual(sources.later("s1", 1, until=1), ("please fix it", []))


# A stand-in for an agent's command line: it notes what it was given, and answers as the mode in its environment says.
STAND_IN = """#!{python}
import json, os, subprocess, sys, time
question = sys.stdin.read()
with open(os.environ["ATKIT_TEST_RECORD"], "a") as record:
    record.write(json.dumps({{"argv": sys.argv, "cwd": os.getcwd(), "files": os.listdir("."), "question": question}}) + "\\n")
mode = os.environ["ATKIT_TEST_MODE"]
if mode == "fail":
    sys.exit(3)
if mode == "signed out":
    print(json.dumps({{"is_error": True, "result": "Failed to authenticate: OAuth session expired"}}))
    sys.exit(1)
if mode == "hang":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    open(os.environ["ATKIT_TEST_CHILD"], "w").write(str(child.pid))
    time.sleep(60)
if os.path.basename(sys.argv[0]) == "claude":
    print(json.dumps({{"type": "result", "is_error": mode == "error", "result": "" if mode == "empty" else "the answer"}}))
elif mode != "empty":
    open(sys.argv[sys.argv.index("--output-last-message") + 1], "w").write("the answer")
"""


class TestLanes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "bin").mkdir()
        for name in ("claude", "codex"):
            (self.root / "bin" / name).write_text(STAND_IN.format(python=sys.executable))
            (self.root / "bin" / name).chmod(0o755)
        self.record = self.root / "record.jsonl"
        environ = mock.patch.dict(os.environ, {"PATH": str(self.root / "bin"), "ATKIT_TEST_RECORD": str(self.record), "ATKIT_TEST_MODE": "answer",
                                               "ATKIT_TEST_CHILD": str(self.root / "child")})
        environ.start()
        self.addCleanup(environ.stop)

    def calls(self):
        return [json.loads(line) for line in self.record.read_text().splitlines()]

    def test_each_lane_answers_from_an_empty_folder_with_no_tools_no_settings_and_no_session(self):
        found = lanes.available()
        self.assertEqual([(lane.name, lane.maker) for lane in found], [("Claude Code", "Anthropic"), ("Codex", "OpenAI")])
        self.assertEqual([lane.ask("what did the person say?") for lane in found], ["the answer", "the answer"])
        claude, other = self.calls()
        self.assertEqual(claude["argv"][1:], ["-p", "--safe-mode", "--tools", "", "--no-session-persistence", "--output-format", "json", "--model", "claude-opus-5-5"])
        self.assertEqual(other["argv"][1:4], ["exec", "--ephemeral", "--skip-git-repo-check"])
        self.assertEqual([flag in other["argv"] for flag in ("--ignore-user-config", "--ignore-rules")], [True, True])
        self.assertEqual(other["argv"][other["argv"].index("--sandbox") + 1], "read-only")
        for one in (claude, other):
            self.assertEqual((one["files"], one["question"]), ([], "what did the person say?"))
            self.assertFalse(Path(one["cwd"]).exists())  # removed once it has answered
        # Codex's answer is kept apart from the folder the agent works in.
        self.assertNotEqual(Path(other["argv"][other["argv"].index("--output-last-message") + 1]).parent, Path(other["cwd"]))
        lanes.codex(model="model-c").ask("q")
        self.assertEqual(self.calls()[-1]["argv"][-3:], ["--model", "model-c", "-"])

    def test_a_lane_that_fails_or_says_nothing_gives_no_answer(self):
        for mode, lane, words in (("fail", lanes.claude_code(), "claude ended with exit code 3"), ("fail", lanes.codex(), "codex ended with exit code 3"),
                                  ("error", lanes.claude_code(), "Claude Code gave no answer"), ("empty", lanes.claude_code(), "Claude Code gave no answer"),
                                  ("empty", lanes.codex(), "Codex gave no answer"),
                                  ("signed out", lanes.claude_code(), "claude ended with exit code 1: Failed to authenticate: OAuth session expired")):
            os.environ["ATKIT_TEST_MODE"] = mode
            with self.assertRaisesRegex(lanes.LaneError, words):
                lane.ask("q")

    def test_a_lane_out_of_time_is_stopped_with_all_it_started(self):
        os.environ["ATKIT_TEST_MODE"] = "hang"
        began = time.monotonic()
        with self.assertRaisesRegex(lanes.LaneError, "claude gave no answer within 5 seconds"):
            lanes.claude_code(limit=5).ask("q")  # time enough for a busy machine to start the stand-in
        self.assertLess(time.monotonic() - began, 20)
        child = int((self.root / "child").read_text())
        until = time.monotonic() + 5
        while time.monotonic() < until:
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            os.kill(child, signal.SIGKILL)
            self.fail("what the lane started was left running")

    def test_no_lane_where_no_agent_is_installed(self):
        os.environ["PATH"] = str(self.root / "nothing")
        self.assertEqual((lanes.available(), lanes.claude_code(), lanes.codex()), ([], None, None))


class TestJudge(unittest.TestCase):
    # What the person asked for in turn 1 of a task, and the messages they sent after it.
    # Each message with the turn it starts.
    WORDS = {("t1", 1): ("please add the export", [(2, "Codex's export crashes on empty files, fix it")]),
             ("t3", 1): ("please add the export", [(2, "looks good, now add a button"), (3, "the export you wrote crashes, fix it")])}

    def said(self, task, turn, until=None):
        asked, messages = self.WORDS.get((task, turn), (None, []))
        return asked, [message for number, message in messages if until is None or number <= until]

    def lane(self, name, maker, reply):
        """A lane that notes each question and gives this reply, or raises it."""
        asked = []

        def ask(question):
            asked.append(question)
            if isinstance(reply, Exception):
                raise reply
            return reply

        return lanes.Lane(name, maker, ask), asked

    def result(self, label="kept", task="t1", **signals):
        return atkit.Result(task, 1, at(0), "4f2a9c1", {**GOOD, **signals}, label)

    def test_a_bug_the_person_names_makes_a_result_not_kept(self):
        lane, asked = self.lane("Judge O", "OpenAI", '{"answer": "bug fix", "quote": "the agent\'s export crashes on empty files"}')
        (one,) = judge.judge([self.result()], self.said, [lane], {"t1": "anthropic"})
        self.assertEqual((one.label, one.signals["said"], one.signals["judge"]), ("not kept", "bug fix", "Judge O"))
        # What it rests on: the person's words, which the page shows and no file keeps.
        self.assertEqual((one.why["said"], one.why["rule"], one.quote),
                         ("The judge, through Judge O, read your next words and found: bug fix.", "Not kept, because your next words ask for a bug fix.", "the agent's export crashes on empty files"))
        self.assertNotIn("crashes", json.dumps(out.tables([one])))
        lane, asked = self.lane("Judge O", "OpenAI", '{"answer": "not clear", "quote": ""}')
        (calm,) = judge.judge([self.result()], self.said, [lane], {"t1": "anthropic"})
        self.assertEqual((calm.why["said"], calm.quote), ("The judge, through Judge O, read your next words, and they name no fix, redo or revert.", None))
        # It read the person's words with every name made "the agent", and never the agent's own words.
        self.assertIn("<message>the agent's export crashes on empty files, fix it</message>", asked[0])
        self.assertIn("<asked>please add the export</asked>", asked[0])
        self.assertNotRegex(asked[0], r"(?i)codex|claude")

    def test_a_bug_named_in_a_later_message_is_found_and_a_quote_must_lie_in_one_message(self):
        lane, asked = self.lane("Judge O", "OpenAI", '{"answer": "bug fix", "quote": "the export you wrote crashes"}')
        (one,) = judge.judge([self.result(task="t3")], self.said, [lane])
        self.assertEqual((one.label, one.signals["said"]), ("not kept", "bug fix"))
        self.assertIn("<message>looks good, now add a button</message>\n<message>the export you wrote crashes, fix it</message>", asked[0])
        self.assertEqual(judge.answer('{"answer": "bug fix", "quote": "add a button the export"}', ["now add a button", "the export crashes"]), "not clear")
        # Where the agent's next result came at turn 2, the messages after it are about later work, and are not read.
        lane, asked = self.lane("Judge O", "OpenAI", '{"answer": "bug fix", "quote": "the export you wrote crashes"}')
        (one,) = judge.judge([self.result(task="t3")], self.said, [lane], among=[self.result(task="t3"), atkit.Result("t3", 2, at(50), None, GOOD, "kept")])
        self.assertEqual((one.label, one.signals["said"]), ("kept", "not clear"))
        self.assertNotIn("crashes", asked[0])
        # A message is read up to LONGEST characters, and a quote from beyond that is no quote.
        long = "a" * judge.LONGEST + " it crashes"
        self.assertEqual((len(judge.shown([long])[0]), judge.answer('{"answer": "bug fix", "quote": "it crashes"}', judge.shown([long]))), (judge.LONGEST, "not clear"))

    def test_an_answer_counts_only_with_the_person_s_own_words_quoted(self):
        for reply in ('{"answer": "bug fix", "quote": "it is all broken"}', '{"answer": "bug fix", "quote": ""}', "it is a bug fix", '{"answer": "broken"}',
                      '{"answer": "bug fix", "quote": "fix it"'):
            (one,) = judge.judge([self.result()], self.said, [self.lane("Judge O", "OpenAI", reply)[0]])
            self.assertEqual((one.label, one.signals["said"]), ("kept", "not clear"), reply)
        self.assertEqual(judge.answer('```json\n{"answer": "redo", "quote": "Fix  IT"}\n```', ["please fix it now"]), "redo")
        self.assertEqual(judge.answer('{"answer": "not clear", "quote": ""}', ["anything"]), "not clear")

    def test_it_never_makes_a_result_kept_and_reads_only_what_the_lines_leave_open(self):
        for reply, said in (('{"answer": "small fix", "quote": "fix it"}', "small fix"), ('{"answer": "new wish", "quote": "fix it"}', "new wish")):
            (one,) = judge.judge([self.result(label="not clear", merged="not merged yet")], self.said, [self.lane("Judge O", "OpenAI", reply)[0]])
            self.assertEqual((one.label, one.signals["said"]), ("not clear", said))
        lane, asked = self.lane("Judge O", "OpenAI", '{"answer": "small fix", "quote": "fix it"}')
        for result in (self.result(label="not kept", merged="reworked"), self.result(task="t2")):  # the lines decided, or no next message
            self.assertEqual(judge.judge([result], self.said, [lane]), [result])
        self.assertEqual(asked, [])

    def test_an_agent_s_work_goes_to_another_maker_where_there_is_one(self):
        reply = '{"answer": "small fix", "quote": "fix it"}'
        both = [self.lane("Judge A", "Anthropic", reply)[0], self.lane("Judge O", "OpenAI", reply)[0]]
        for maker, lanes_there, judged in (("anthropic", both, "Judge O"), ("openai", both, "Judge A"), (None, both, "Judge A"),
                                           ("anthropic", both[:1], "Judge A (same maker)")):
            (one,) = judge.judge([self.result()], self.said, lanes_there, {"t1": maker} if maker else {})
            self.assertEqual(one.signals["judge"], judged)

    def test_a_lane_that_gives_no_answer_changes_nothing(self):
        (one,) = judge.judge([self.result()], self.said, [self.lane("Judge O", "OpenAI", lanes.LaneError("out of time"))[0]])
        self.assertEqual((one.label, one.signals["said"]), ("kept", "not known"))
        many = [self.result(task=f"t{number}") for number in range(9)]
        self.assertEqual([one.task for one in judge.judge(many, self.said, [self.lane("Judge O", "OpenAI", "x")[0]])], [f"t{number}" for number in range(9)])

    def test_each_reader_gives_the_person_s_later_messages_whole(self):
        long = ("the export breaks on empty files. " * 20).strip()
        later = [prompt(9 + number, message={"role": "user", "content": f"{number} {long}"}) for number in range(7)]
        folder = TestClaudeCode.sessions(self, s1=(*TestClaudeCode.WORK, *later))
        asked, after = claude_code.later("s1", 1, folder=folder)
        self.assertEqual((asked, len(after), after[0]), ("please", claude_code.LATER, f"0 {long}"))
        self.assertEqual(claude_code.said("s1", 1, folder)[2], f"0 {long}")
        self.assertEqual(claude_code.later("s1", 1, until=3, folder=folder), ("please", [f"0 {long}", f"1 {long}"]))  # up to the next result
        # Codex: the person's messages only, not what a review turn started with.
        review = [codex_turn(10, trigger="guardian_review"), codex_words(10, "r1", "UserMessage", "review this"), codex_end(12)]
        home = TestCodex.home(self, s1=[*TestCodex.WORK, *review, codex_turn(20), codex_words(20, "u2", "UserMessage", long)])
        self.assertEqual(codex.later("s1", 1, folder=home), ("please fix it", [long]))
        self.assertEqual(codex.later("s1", 1, until=1, folder=home), ("please fix it", []))

    def test_each_reader_names_its_agent_s_maker(self):
        first = next(event for event in claude_code.read(TestClaudeCode.sessions(self, s1=TestClaudeCode.WORK)) if event["kind"] == "turn_start")
        self.assertEqual(first["provider"], "anthropic")
        first = next(event for event in codex.read(TestCodex.home(self, s1=TestCodex.WORK)) if event["kind"] == "turn_start")
        self.assertEqual(first["provider"], "openai")

    def test_the_report_judges_only_when_asked(self):
        home = claude_code.HOME
        self.addCleanup(setattr, claude_code, "HOME", home)
        claude_code.HOME = Path(TestClaudeCode.sessions(self, s1=(*TestClaudeCode.WORK, prompt(9))))
        mine, asked_mine = self.lane("Judge A", "Anthropic", '{"answer": "redo", "quote": "please"}')
        lane, asked = self.lane("Judge O", "OpenAI", '{"answer": "redo", "quote": "please"}')
        with mock.patch.object(lanes, "available", return_value=[mine, lane]):
            printed, said = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(said):
                cli.main(["report", "--days", "1"])
            self.assertEqual(asked, [])
            self.assertNotIn("read by the judge", printed.getvalue())
            with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(said):
                cli.main(["report", "--days", "1", "--judge"])
        self.assertEqual((len(asked), asked_mine), (1, []))  # Claude Code's work goes to the other maker
        self.assertRegex(printed.getvalue(), r"read by the judge\s+1\n  not kept by your next words\s+1\n")
        self.assertIn("The judge reads your next words after up to 1 results, through Judge A and Judge O. Those words go to Anthropic and OpenAI.", said.getvalue())
        with mock.patch.object(lanes, "available", return_value=[]), contextlib.redirect_stderr(io.StringIO()) as said, self.assertRaises(SystemExit):
            cli.main(["report", "--days", "1", "--judge"])
        self.assertIn("the judge needs Claude Code or Codex on this machine", said.getvalue())


class TestReport(unittest.TestCase):
    def test_found_commits_and_changed_files_are_counted_apart(self):
        results = [atkit.Result("t1", 1, at(0), "4f2a9c1", GOOD, "kept", implied=True, found=True),
                   atkit.Result("t2", 1, at(0), None, {**GOOD, "merged": "not known", "again": "changed again"}, "not clear", implied=True),
                   atkit.Result("t3", 1, at(0), None, {**GOOD, "merged": "not known"}, "not clear", implied=True)]
        results.append(atkit.Result("t4", 1, at(0), None, {**GOOD, "merged": "not known", "again": "rewritten"}, "not kept", implied=True))
        text = cli.report(results)
        self.assertRegex(text, r"implied, with no claim logged\s+4\n  commit found by its files\s+1\n  rewritten later in the task\s+1\n  same files changed again\s+1\n")
        # The share is of the decided results alone, and the line says how few those are.
        self.assertRegex(text, r"kept share\s+50%  \(too few or too alike for a range\), of the 2 decided out of 4\n")
        self.assertRegex(text, r"t1\s+kept\s+passed\s+not weakened\s+left alone\s+merged as it was\s+none\n")
        self.assertRegex(text, r"t2\s+not clear\s+passed\s+not weakened\s+changed again\s+not known\s+none\n")

    def test_a_name_the_terminal_cannot_show_does_not_stop_the_report(self):
        with tempfile.TemporaryDirectory() as folder:
            atkit.Writer(folder, "\u4efb\u52a1").write("result", 1, ready=True)
            shown = io.TextIOWrapper(io.BytesIO(), encoding="latin-1")
            with contextlib.redirect_stdout(shown):
                self.assertEqual(cli.main(["report", folder]), 0)
            shown.flush()
            self.assertRegex(shown.buffer.getvalue().decode("latin-1"), r"\n\?\?    not clear")

    def test_the_example_report(self):
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(cli.main(["report", str(EXAMPLES)]), 0)
        text = printed.getvalue()
        self.assertRegex(text, r"Results the agent called ready\s+3\n")
        self.assertRegex(text, r"not kept\s+1\n")
        self.assertRegex(text, r"add-retry\s+not kept\s+failed")
        self.assertRegex(text, r"rename-flag\s+not clear\s+none ran\s+1\s+not known\s+not known\s+not known\s+came")
        self.assertRegex(text, r"add-retry\s+not kept\s+failed\s+2\s")
        self.assertNotIn("does not read", text)
        # The three tasks name their stages: one went all the way, and two have stood where they are since November.
        self.assertRegex(text, r"Work by its stage\s+3\n  moving\s+0\n  stuck\s+2\n  done\s+1\n")
        self.assertRegex(text, r"\nadd-retry    review\s+\d+\nrename-flag  working\s+\d+\n")
        self.assertRegex(text, r"command pytest\s+4\s+1\s+0\s+137\n")


class TestWriter(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "deep" / "events"

    def test_what_is_written_is_what_is_read(self):
        one = atkit.Writer(self.folder, "fix login")
        before = datetime.now(timezone.utc)
        one.write("call_start", 1, at(10), id="c1", type="tool", name="edit")
        one.write("call_end", 1, "2026-01-01T08:00:11+08:00", id="c1", failed=False, **atkit.wrote({"app.py": ("old line of code\n", "new line of code\n")}))
        one.write("result", 2, at(20), ready=True)
        one.write("own-kind", 2, at(21), words="é \u2028", deep={"a": [1, None]})
        one.write("message", 3)
        read = list(atkit.read(self.folder))
        self.assertEqual([(event["kind"], event["task"], event["turn"], event["at"]) for event in read[:4]],
                         [("call_start", "fix login", 1, at(10)), ("call_end", "fix login", 1, at(11)), ("result", "fix login", 2, at(20)), ("own-kind", "fix login", 2, at(21))])
        self.assertEqual((read[3]["words"], read[3]["deep"]), ("é \u2028", {"a": [1, None]}))
        self.assertTrue(before <= read[4]["at"] <= datetime.now(timezone.utc))  # with no time given, it is this moment
        # Every time is in UTC and ends in Z, as the format asks, whatever zone it was given in.
        lines = one.path.read_text().splitlines()
        self.assertEqual(json.loads(lines[0]), {"format": "atkit", "version": 1})
        self.assertEqual(json.loads(lines[2])["at"], "2026-01-01T00:00:11Z")
        self.assertEqual([found.files for found in atkit.results(atkit.read(self.folder))], [("app.py",)])
        # Another writer of the task, as after a restart, goes on in the same file.
        atkit.Writer(self.folder, "fix login").write("turn_end", 3, outcome="completed")
        self.assertEqual((len(list(self.folder.iterdir())), len(list(atkit.read(self.folder)))), (1, 6))

    def test_any_task_name_gives_one_safe_file_of_its_own(self):
        names = ["../../outside", "/etc/hosts", "..", ".", "a/b", "a\\b", "a b", "a-b", "A", "a", "x" * 500, "x" * 499, "任务", "nul\x00", "CON", "half \ud83d"]
        for name in names:
            atkit.Writer(self.folder, name).write("message", 1)
        files = list(self.folder.parent.parent.rglob("*.jsonl"))
        self.assertEqual({file.parent for file in files}, {self.folder})
        # On a disk that does not tell A from a, they are still two files.
        self.assertEqual(len({file.name.lower() for file in files}), len(names))
        self.assertTrue(all(len(file.name) < 70 for file in files))
        self.assertEqual({event["task"] for event in atkit.read(self.folder)}, set(names))
        for wrong in ("", None, 7):
            with self.assertRaisesRegex(ValueError, "a task needs its name"):
                atkit.Writer(self.folder, wrong)

    def test_what_is_not_an_event_is_refused_and_nothing_is_written(self):
        one = atkit.Writer(self.folder, "t")
        refused = (lambda: one.write("result", 1, ready=True, commit="--output=/tmp/x"), lambda: one.write("call_end", 1), lambda: one.write("message", "1"),
                   lambda: one.write("message", 1, "2026-01-01T00:00:00"), lambda: one.write("message", 1, datetime(2026, 1, 1)), lambda: one.write("message", 1, task="other"),
                   lambda: one.write("usage", 1, cost=float("nan")), lambda: one.write("message", 1, words=object()), lambda: one.write(None, 1))
        for number, call_it in enumerate(refused):
            with self.assertRaises((ValueError, TypeError), msg=number):
                call_it()
        self.assertFalse(self.folder.exists())
        one.write("message", 1)
        whole = one.path.read_bytes()
        for call_it in refused:
            with self.assertRaises((ValueError, TypeError)):
                call_it()
        self.assertEqual(one.path.read_bytes(), whole)

    def test_a_file_a_crash_left_unfinished_is_mended(self):
        one = atkit.Writer(self.folder, "t")
        one.write("message", 1)
        one.write("message", 2)
        whole = one.path.read_bytes()
        last = whole.rstrip(b"\n").rpartition(b"\n")[2]
        # A line that was cut short, in the middle of a character too, is taken off before the next is added.
        for cut in (last[:1], last[:-1], last[:30] + "é".encode()[:1]):
            one.path.write_bytes(whole + cut)
            one.write("message", 3)
            self.assertEqual([event["turn"] for event in atkit.read(self.folder)], [1, 2, 3], cut)
            self.assertTrue(one.path.read_bytes().startswith(whole + b'{"kind": "message"'))
        # A whole last line without its line feed is kept and ended. A file with no whole line starts over.
        one.path.write_bytes(whole.rstrip(b"\n"))
        one.write("message", 3)
        self.assertEqual([event["turn"] for event in atkit.read(self.folder)], [1, 2, 3])
        for start in (b"", b'{"format": "at'):
            one.path.write_bytes(start)
            one.write("message", 9)
            self.assertEqual([event["turn"] for event in atkit.read(self.folder)], [9])
        one.path.unlink()
        one.write("message", 4)
        self.assertEqual([event["turn"] for event in atkit.read(self.folder)], [4])

    def test_threads_that_write_one_task_never_mix_their_lines(self):
        # The moment in which two could meet is too short to hit by chance: one that finds a new file, or another's line
        # half written, and mends it. So it is made longer here, and it is counted how many are in it at once.
        ready, inside, met = writer.ready, [], []

        def slowly(file):
            met.append(len(inside))
            inside.append(file)
            time.sleep(0.001)
            ready(file)
            inside.remove(file)

        self.addCleanup(setattr, writer, "ready", ready)
        writer.ready = slowly

        def work(number):
            own = atkit.Writer(self.folder, "t")
            for count in range(25):
                own.write("note", number, words="x" * 20000, count=count)

        threads = [threading.Thread(target=work, args=(number,)) for number in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        read = list(atkit.read(self.folder))
        self.assertEqual(Counter(event["turn"] for event in read), {number: 25 for number in range(8)})
        self.assertEqual({len(event["words"]) for event in read}, {20000})
        self.assertEqual((len(met), set(met)), (200, {0}))

    def test_what_a_call_changed_is_named_by_its_lines_and_never_their_text(self):
        before, after = "".join(line + "\n" for line in LINES[:3]), "".join(line + "\n" for line in (LINES[2], "    " + LINES[0], LINES[3]))
        fields = atkit.wrote({"app.py": (before, after), "new.py": (None, LINES[0]), "gone.py": (LINES[1], None)})
        one = kept.fingerprint
        # A line that only moved or was indented is neither added nor removed.
        self.assertEqual(fields, {"wrote": True, "files": ["app.py", "new.py", "gone.py"],
                                  "added": {"app.py": [one(LINES[3])], "new.py": [one(LINES[0])], "gone.py": []},
                                  "removed": {"app.py": [one(LINES[1])], "new.py": [], "gone.py": [one(LINES[1])]},
                                  "sketches": {one(LINES[3]): kept.sketch(LINES[3]), one(LINES[0]): SKETCHED}})
        self.assertNotIn("compute", json.dumps(fields))
        self.assertEqual(atkit.wrote({"two.py": (None, "\n".join(LINES))})["added"], {"two.py": sorted(map(one, LINES))})


class TestOut(unittest.TestCase):
    NOW = datetime(2026, 1, 9, 12, tzinfo=timezone.utc)

    def tables(self):
        results = [atkit.Result(f"t{number}", 2, at(number), "4f2a9c1" if number else None, {**GOOD, "again": "left alone"}, label, implied=not number, found=number == 1,
                                files=("/home/someone/app.py",), repo="/home/someone/project")
                   for number, label in enumerate(("kept", "kept", "not kept", "not clear"))]
        standing = [atkit.Progress("t1", "review", at(0), "stuck"), atkit.Progress("t2", "working", at(60), "moving"), atkit.Progress("t3", "working", at(60), "moving"),
                    atkit.Progress("t0", "merged", at(0), "done")]
        called = {("command", "pytest"): {"runs": 3, "failed": 1, "nothing": 0, "seconds": 12.3456}}
        return atkit.tables(results, standing, called, {"thinking": 4, "aside": 1}, self.NOW)

    def test_the_four_tables(self):
        made = self.tables()
        self.assertEqual(list(made), ["summary", "results", "work", "calls"])
        for name, table in made.items():
            self.assertEqual((table["format"], table["version"], table["table"], table["made"]), ("atkit-report", 1, name, "2026-01-09T12:00:00Z"))
        summary = made["summary"]
        self.assertEqual(summary["results"], {"all": 4, "implied": 1, "commit_found": 1, "kept": 2, "not_kept": 1, "not_clear": 1})
        self.assertEqual((summary["kept_share"]["value"], summary["kept_share"]["out_of"]), (66.7, 3))
        self.assertTrue(summary["kept_share"]["low"] < 66.7 < summary["kept_share"]["high"])
        self.assertEqual((summary["work"], summary["stuck_share"]["value"], summary["stuck_share"]["out_of"]), ({"moving": 2, "stuck": 1, "done": 1}, 33.3, 3))
        self.assertEqual(summary["kinds_not_read"], {"aside": 1, "thinking": 4})
        self.assertEqual(made["results"]["rows"][1], {"key": "t1|" + at(1).isoformat(), "task": "t1", "turn": 2, "at": "2026-01-01T00:00:01Z", "label": "kept", "implied": False,
                                                      "commit": "4f2a9c1", "commit_found": True,
                                                      "signals": {"check": "passed", "tests": "not weakened", "again": "left alone", "merged": "merged as it was", "follow_up": "none",
                                                                  "said": None, "judge": None}, "trials": {}, "why": {}})
        self.assertIsNone(made["results"]["rows"][0]["commit"])
        self.assertEqual(made["work"]["rows"][0], {"task": "t1", "stage": "review", "since": "2026-01-01T00:00:00Z", "state": "stuck"})
        self.assertEqual(made["calls"]["rows"], [{"type": "command", "name": "pytest", "runs": 3, "failed": 1, "found_nothing": 0, "seconds": 12.3}])
        # No path is in any of them.
        self.assertNotIn("someone", json.dumps(made))
        self.assertNotIn("app.py", json.dumps(made))

    def test_what_is_not_known_is_none_and_never_zero(self):
        unknown = {"value": None, "low": None, "high": None, "out_of": 0}
        summary = atkit.tables([])["summary"]
        self.assertEqual((summary["kept_share"], summary["stuck_share"]), (unknown, unknown))
        one = atkit.tables([atkit.Result("t", 1, at(0), None, {}, "not kept")])
        self.assertEqual(one["summary"]["kept_share"], {"value": 0.0, "low": None, "high": None, "out_of": 1})  # this zero is known
        self.assertEqual(set(one["results"]["rows"][0]["signals"].values()), {None})
        made = datetime.fromisoformat(one["summary"]["made"].replace("Z", "+00:00"))
        self.assertTrue(abs(datetime.now(timezone.utc) - made) < timedelta(minutes=1))

    def test_every_table_is_saved_each_time_and_replaced_in_one_step(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name) / "deep" / "report"
            out.save(folder, self.tables())
            self.assertEqual({path.name for path in folder.iterdir()}, {"summary.json", "results.json", "work.json", "calls.json"})
            self.assertEqual(json.loads((folder / "results.json").read_text()), self.tables()["results"])
            # A run with nothing to say leaves no row of an older one, and a value JSON does not have leaves the old file whole.
            out.save(folder, atkit.tables([], now=self.NOW))
            self.assertEqual([json.loads((folder / f"{table}.json").read_text())["rows"] for table in ("results", "work", "calls")], [[], [], []])
            with self.assertRaises(ValueError):
                out.replace(folder / "calls.json", {"rows": [float("nan")]})
            self.assertEqual(json.loads((folder / "calls.json").read_text())["rows"], [])
            self.assertEqual(len(list(folder.iterdir())), 4)

    def test_the_command_saves_what_it_prints(self):
        with tempfile.TemporaryDirectory() as name:
            folder, printed = Path(name) / "new" / "report", io.StringIO()
            with contextlib.redirect_stdout(printed):
                self.assertEqual(cli.main(["report", str(EXAMPLES), "--out", str(folder)]), 0)
            made = {path.stem: json.loads(path.read_text()) for path in folder.iterdir()}
            counts = made["summary"]["results"]
            self.assertRegex(printed.getvalue(), rf"ready\s+{counts['all']}\n  kept\s+{counts['kept']}\n  not kept\s+{counts['not_kept']}\n  not clear\s+{counts['not_clear']}\n")
            self.assertEqual((counts["all"], made["summary"]["work"], len({table["made"] for table in made.values()})), (3, {"moving": 0, "stuck": 2, "done": 1}, 1))
            self.assertEqual([row["name"] for row in made["calls"]["rows"]], ["pytest", "edit"])
            self.assertEqual([row["task"] for row in made["work"]["rows"]], ["fix-date-parse", "add-retry", "rename-flag"])
            # --out with no folder named saves in AtKit's own folder.
            with mock.patch.dict(os.environ, {"ATKIT_HOME": str(Path(name) / "atkit")}), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(["report", str(EXAMPLES), "--out"]), 0)
            self.assertEqual(sorted(path.name for path in (Path(name) / "atkit" / "reports").iterdir()), sorted(path.name for path in folder.iterdir()))
            # Without a folder named, nothing is saved. One that cannot be made is said at once, before the events are read.
            (Path(name) / "file").write_text("")
            said, read = io.StringIO(), events.read
            self.addCleanup(setattr, events, "read", read)
            events.read = lambda folder: self.fail("the events were read")
            with contextlib.redirect_stderr(said), self.assertRaises(SystemExit) as stopped:
                cli.main(["report", str(EXAMPLES), "--out", str(Path(name) / "file")])
            self.assertEqual(stopped.exception.code, 2)
            self.assertIn("atkit: error:", said.getvalue())
            self.assertNotIn("Traceback", said.getvalue())


class TestText(unittest.TestCase):
    def test_files_are_read_as_utf_8_whatever_the_machine_uses(self):
        with tempfile.TemporaryDirectory() as name:
            labels = Path(name) / "labels.json"
            labels.write_text('{"drawn": [], "labels": {}}', encoding="utf-8")
            (Path(name) / "s1.jsonl").write_text(json.dumps(prompt(0), separators=(",", ":")) + "\n", encoding="utf-8")
            # Python can warn wherever the machine's own encoding would be used. Here that warning is an error.
            code = ("import sys; from atkit import claude_code, page; print(len(list(claude_code.read(sys.argv[1])))); "
                    "page.load(sys.argv[2]); page.server(None).server_close()")
            done = subprocess.run([sys.executable, "-X", "warn_default_encoding", "-W", "error::EncodingWarning", "-c", code, name, str(labels)],
                                  cwd=Path(__file__).parent, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual((done.returncode, done.stdout.strip()), (0, "2"), done.stderr)


class TestExamples(unittest.TestCase):
    def run_example(self, name, *arguments):
        argv, printed = sys.argv, io.StringIO()
        self.addCleanup(setattr, sys, "argv", argv)
        sys.argv = [name, *map(str, arguments)]
        with contextlib.redirect_stdout(printed):
            runpy.run_path(str(EXAMPLES.parent / name), run_name="__main__")
        return printed.getvalue()

    def test_the_python_in_the_docs_runs_as_it_is_written(self):
        root = Path(__file__).parent
        pages = [root / "README.md", *sorted((root / "docs").glob("*.md"))]
        blocks = [block for page in pages for block in re.findall(r"```python\n(.*?)```", page.read_text(encoding="utf-8"), re.DOTALL)]
        self.assertTrue(blocks)
        for block in blocks:
            with tempfile.TemporaryDirectory() as folder:
                for name in ("examples/events", "events"):
                    shutil.copytree(EXAMPLES, Path(folder) / name)
                done = subprocess.run([sys.executable, "-c", block], cwd=folder, env={**os.environ, "PYTHONPATH": str(root)}, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, f"{block}\n{done.stderr}")

    def test_a_small_harness_writes_events_and_a_host_reads_the_results(self):
        with tempfile.TemporaryDirectory() as name:
            written, report = Path(name) / "events", Path(name) / "report"
            for _ in range(2):  # each run is a task of its own
                self.assertIn("The events are in", self.run_example("small_harness.py", written))
            text = self.run_example("host_app.py", written, report)
            self.assertRegex(text, r"^2 results: 0 kept, 0 not kept, 2 not clear\nkept share: not known, of 0 decided\n")
            self.assertEqual(len(re.findall(r"  add-greeting-\w+: not clear, check passed\n", text)), 2)
            self.assertEqual(len(re.findall(r"  add-greeting-\w+: in review, moving\n", text)), 2)
            self.assertNotIn("Hello", "".join(path.read_text() for path in written.iterdir()))
            # A folder that is not there makes the command fail, and the host says so.
            with self.assertRaisesRegex(SystemExit, "(?s)the report was not made: .*missing is not a folder"):
                self.run_example("host_app.py", Path(name) / "missing", report)


class TestPage(unittest.TestCase):
    def results(self, held=3, not_held=3, unclear=1):
        names = ["kept"] * held + ["not kept"] * not_held + ["not clear"] * unclear
        return [atkit.Result(f"t{number % 3}", number, at(number), "4f2a9c1", {**GOOD, "again": "rewritten" if one == "not kept" else "left alone"}, one,
                             files=("/home/someone/project/src/app.py", "notes.md"), repo="/home/someone/project") for number, one in enumerate(names)]

    def check(self, results=None, size=4, said=lambda task, turn: (f"ask of {task}", "all done", None, None)):
        if not hasattr(self, "saved"):
            folder = tempfile.TemporaryDirectory()
            self.addCleanup(folder.cleanup)
            self.saved = Path(folder.name) / "deep" / "labels.json"
        return page.Check(self.results() if results is None else results, self.saved, said, size)

    def serve(self, check=None):
        httpd = page.server(page.App(check=check or self.check()))
        self.thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd

    def ask(self, httpd, name, body=None, address=None, sent=None, **headers):
        """Ask the page's server for a name under its address; `body` is sent as JSON, `sent` as it is."""
        data = sent if sent is not None else None if body is None else json.dumps(body).encode()
        request = urllib.request.Request((address or httpd.url + "labels/") + name, data=data, headers={**({"Content-Type": "application/json"} if data is not None else {}), **headers})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read().decode(), response.headers
        except urllib.error.HTTPError as refused:
            with refused:
                return refused.code, refused.read().decode(), refused.headers

    def test_the_page_is_served_at_a_secret_address_to_this_machine_alone(self):
        httpd = self.serve()
        status, body, headers = self.ask(httpd, "")
        self.assertEqual((status, httpd.server_address[0]), (200, "127.0.0.1"))
        self.assertIn("Check the labels", body)
        nonce = headers["Content-Security-Policy"].split("'nonce-")[1].split("'")[0]
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual((body.count(f'nonce="{nonce}"'), "{{nonce}}" in body, headers["Cache-Control"]), (2, False, "no-store"))
        self.assertNotEqual(nonce, self.ask(httpd, "")[2]["Content-Security-Policy"].split("'nonce-")[1].split("'")[0])
        # Without the secret there is nothing here, whatever is asked for.
        origin = f"http://127.0.0.1:{httpd.server_port}/"
        for address, name in ((origin, ""), (origin, "items"), (origin + "x" * len(httpd.token) + "/", "items"), (origin + "caf%C3%A9/", "items"), (httpd.url, "items/more"), (httpd.url, "labels.json")):
            self.assertEqual(self.ask(httpd, name, address=address)[0], 404, (address != httpd.url, name))
        self.assertEqual(self.ask(httpd, "answer", {"key": "k", "label": "kept"}, address=origin)[0], 404)
        # A name another site points at this machine is not this machine's, and another site's page cannot send JSON.
        self.assertEqual(self.ask(httpd, "items", Host="evil.example")[0], 403)
        self.assertEqual(self.ask(httpd, "items", Host=f"localhost:{httpd.server_port}")[0], 200)
        self.assertEqual(self.ask(httpd, "answer", sent=b"{}", **{"Content-Type": "text/plain"})[0], 415)

    def test_each_result_shows_the_lines_it_wrote_and_those_written_after_it(self):
        results = self.results()
        app = "/home/someone/project/src/app.py"
        written = [(at(2), app, ["+new line"]), (at(2), "/elsewhere.py", ["+not its file"]), (at(4), app, ["-new line", "+newer"]), (at(5), app, ["+more"])]
        # t0's second result: its work began after the first one, at 0. With no repository to read, there is no commit.
        self.assertEqual(self.check(results).lines_of(results[3], written),
                         {"wrote": {"parts": [{"file": "app.py", "lines": ["+new line"]}], "more": 0},
                          "later": {"parts": [{"file": "app.py", "lines": ["-new line", "+newer", "@@", "+more"]}], "more": 0}})
        printed = "diff --git a/src/app.py b/src/app.py\nindex 1..2 100644\n--- a/src/app.py\n+++ b/src/app.py\n@@ -1,2 +1,2 @@\n a line\n-old\n+new\n@@ -9 +9 @@\n+more\n"
        self.assertEqual(page.patches(printed), [{"file": "app.py", "lines": [" a line", "-old", "+new", "@@", "+more"]}])
        self.assertEqual(page.capped([{"file": "a", "lines": ["+1", "+2"]}, {"file": "b", "lines": ["+3"]}], 2), {"parts": [{"file": "a", "lines": ["+1", "+2"]}], "more": 1})

    def test_atkit_s_label_is_not_shown_before_every_answer_is_in(self):
        httpd = self.serve()
        status, body, _ = self.ask(httpd, "items")
        sample = json.loads(body)
        self.assertEqual((status, len(sample["items"]), sample["given"], sample["gone"]), (200, 4, {}, 0))
        for item in sample["items"]:
            self.assertEqual(set(item), {"key", "when", "repo", "files", "more", "asked", "answered", "next", "began", "lines", "found"})
            self.assertEqual((item["repo"], item["files"], item["more"], item["answered"], item["next"]), ("project", ["app.py", "notes.md"], 0, "all done", None))
            self.assertRegex(item["when"], r"^\d{4}-\d\d-\d\d \d\d:\d\d$")
        for hidden in ("/home/someone", "rewritten", "left alone", "signals", "mine", "rule"):
            self.assertNotIn(hidden, body)
        keys = [item["key"] for item in sample["items"]]
        for key in keys[:3]:
            self.assertEqual(self.ask(httpd, "result")[0], 409)
            self.ask(httpd, "answer", {"key": key, "label": "kept"})
        self.assertEqual(self.ask(httpd, "result")[0], 409)
        self.assertNotIn("mine", self.ask(httpd, "result")[1])
        self.ask(httpd, "answer", {"key": keys[3], "label": "not clear"})
        status, body, _ = self.ask(httpd, "result")
        result = json.loads(body)
        self.assertEqual((status, [item["key"] for item in result["items"]], [item["theirs"] for item in result["items"]]), (200, keys, ["kept"] * 3 + ["not clear"]))
        self.assertEqual({item["mine"] for item in result["items"]}, {"kept", "not kept"})
        self.assertEqual(set(result["items"][0]["signals"]), {"check", "tests", "again", "merged", "follow_up", "said"})
        # Each result comes with why AtKit labelled it so, now that it may be seen.
        self.assertTrue(all({"why", "quote"} <= set(item) for item in result["items"]))
        self.assertNotIn("/home/someone", body)

    def test_answers_are_kept_as_they_are_given_and_a_later_visit_goes_on(self):
        results = self.results()
        httpd = self.serve(self.check(results))
        keys = [item["key"] for item in json.loads(self.ask(httpd, "items")[1])["items"]]
        self.assertEqual(self.ask(httpd, "answer", {"key": keys[0], "label": "not kept"})[:2], (200, '{"left": 3}'))
        self.assertEqual(json.loads(self.saved.read_text()), {"drawn": keys, "labels": {keys[0]: "not kept"}})
        # An answer given again takes the place of the first.
        self.assertEqual(self.ask(httpd, "answer", {"key": keys[0], "label": "kept"})[:2], (200, '{"left": 3}'))
        for wrong in ({"key": keys[1], "label": "fine"}, {"key": "t9|gone", "label": "kept"}, {"key": keys[1]}, ["kept"], {"key": [], "label": "kept"}):
            self.assertEqual(self.ask(httpd, "answer", wrong)[0], 400, wrong)
        self.assertEqual(self.ask(httpd, "answer", sent=b"not json")[0], 400)
        self.assertEqual(self.ask(httpd, "answer", sent=b" " * (page.MOST + 1))[0], 413)
        self.assertEqual(self.ask(httpd, "more", {})[0], 404)
        self.assertEqual(json.loads(self.saved.read_text())["labels"], {keys[0]: "kept"})
        # The next visit keeps the sample it drew, in its order, and shows the answers given.
        later = self.check(results[::-1]).items()
        self.assertEqual(([item["key"] for item in later["items"]], later["given"], later["gone"]), (keys, {keys[0]: "kept"}, 0))
        # A result of the sample that is not read any more is counted and left out, and its answer still counts.
        fewer = self.check([one for one in results if one.key != keys[0]])
        self.assertEqual(([item["key"] for item in fewer.items()["items"]], fewer.items()["given"], fewer.items()["gone"]), (keys[1:], {}, 1))
        for key in keys[1:]:
            fewer.answer(key, "kept")
        self.assertIn(["gone", "kept", 1], fewer.result()["pairs"])
        with self.assertRaisesRegex(ValueError, "not an answer"):
            fewer.answer(keys[0], "kept")

    def test_the_check_ends_in_a_decision(self):
        for numbers, said in (((90, 82, 97), "match"), ((80, 80, 80), "match"), ((60, 40, 79.9), "do not match"), ((83, 70, 95), "not clear"), ((90, 79.9, 100), "not clear"), ((70, 60, 80), "not clear"),
                              ((90, None, None), "not clear"), ((None, None, None), "not known")):
            self.assertEqual(page.decision(*numbers), said, numbers)

        def answered(results, same, size=30):
            self.__dict__.pop("saved", None)  # a labels file of its own
            check = self.check(results, size)
            for one in check.shown:
                check.answer(one.key, one.label if same else "kept" if one.label != "kept" else "not kept")
            return check.result()

        # Twenty answers that all agree leave nothing to draw again: the rule of three bounds the share. Four are too few.
        agreed = answered(self.results(10, 10), same=True)
        self.assertEqual((agreed["share"], agreed["low"], agreed["high"], agreed["decided"], agreed["bar"], agreed["decision"]), (100, 85, 100, 20, 80, "match"))
        self.assertEqual(agreed["pairs"], [["kept", "kept", 10], ["not kept", "not kept", 10]])
        few = answered(self.results(2, 2), same=True)
        self.assertEqual((few["share"], few["low"], few["decision"]), (100, 25, "not clear"))
        differ = answered(self.results(10, 10), same=False)
        self.assertEqual((differ["share"], differ["low"], differ["high"], differ["decision"]), (0, 0, 15, "do not match"))
        # A mixed outcome has its range drawn by task, and a person who could decide nothing leaves it not known.
        self.__dict__.pop("saved", None)  # a labels file of its own
        mixed = self.check(self.results(10, 10), 30)
        for number, one in enumerate(sorted(mixed.shown, key=lambda one: one.turn)):
            mixed.answer(one.key, one.label if number % 4 else "not clear" if number == 0 else "kept" if one.label != "kept" else "not kept")
        result = mixed.result()
        self.assertEqual((result["decided"], round(result["share"]), result["decision"]), (19, 79, "not clear"))
        self.assertTrue(0 < result["low"] < result["share"] < result["high"] < 100)
        nothing = answered(self.results(2, 2), same=True)
        self.assertIsNotNone(nothing["share"])
        self.__dict__.pop("saved", None)  # a labels file of its own
        undecided = self.check(self.results(2, 2), 30)
        for one in undecided.shown:
            undecided.answer(one.key, "not clear")
        self.assertEqual((undecided.result()["share"], undecided.result()["decided"], undecided.result()["decision"]), (None, 0, "not known"))

    def test_no_result_to_check_and_a_file_that_is_not_a_labels_file(self):
        empty = self.check(self.results(0, 0, 3))
        self.assertEqual((empty.items(), self.saved.exists()), ({"items": [], "given": {}, "gone": 0}, False))
        self.saved.parent.mkdir()
        for wrong in ("not json", "[]", '{"labels": {}}', '{"drawn": [], "labels": []}', '{"drawn": [], "labels": {"k": "fine"}}'):
            self.saved.write_text(wrong)
            with self.assertRaisesRegex(ValueError, "is not a labels file"):
                self.check()

    def test_the_page_holds_the_experiments_and_reads_the_labels_only_when_asked(self):
        httpd = page.server(page.App(lambda: self.check()))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        status, body, headers = self.ask(httpd, "", address=httpd.url)
        self.assertEqual((status, "<title>AtKit</title>" in body, "font-src 'self'" in headers["Content-Security-Policy"]), (200, True, True))
        for name, kind in (("atkit.css", "text/css; charset=utf-8"), ("atkit.js", "text/javascript; charset=utf-8")):
            self.assertEqual((self.ask(httpd, name, address=httpd.url)[0], self.ask(httpd, name, address=httpd.url)[2]["Content-Type"]), (200, kind))
        with urllib.request.urlopen(httpd.url + "geist.woff2", timeout=5) as font:
            self.assertEqual((font.status, font.headers["Content-Type"], font.read(4)), (200, "font/woff2", b"wOF2"))
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"ATKIT_HOME": home}), mock.patch.object(experiments, "busy", lambda: 0.0):
            status, body, _ = self.ask(httpd, "api/experiments", address=httpd.url)
            self.assertEqual((status, json.loads(body)), (200, {"experiments": [], "busy": False, "running": None}))
            self.assertEqual(self.ask(httpd, "api/experiment?name=nothing", address=httpd.url)[:2],
                             (400, '{"error": "there is no experiment named nothing: make it with atkit experiment new nothing"}'))
            self.assertEqual(self.ask(httpd, "api/start", {"name": "demo", "action": "delete"}, address=httpd.url)[:2], (400, '{"error": "the work is check, run or rescore"}'))
            self.assertEqual(self.ask(httpd, "api/new", {"name": "demo"}, address=httpd.url)[:2], (400, '{"error": "not an answer"}'))
            # A new experiment is made by the command a person would type, each value joined to its option.
            sent = {"name": "demo", "repo": str(Path(__file__).parent), "kind": "fix", "since": "2026-11-30", "tasks": "1", "runs": 1, "limit": 30,
                    "setups": [{"agent": "Claude Code", "model": None, "effort": "high"}, {"agent": "Codex", "model": "model-b", "effort": None}]}
            with mock.patch.object(experiments, "start") as started:
                self.assertEqual(self.ask(httpd, "api/new", sent, address=httpd.url)[:2], (200, '{"started": "demo"}'))
            self.assertEqual(started.call_args.args, ("demo", "new", f"--repo={sent['repo']}", "--since=2026-11-30", "--limit=30", "--runs=1", "--tasks=1",
                                                       "--agent=claude-code@high", "--agent=codex=model-b"))
            # A recipe the person changed goes with it, with its own fields only, and a wrong one is said before anything starts.
            recipe = {"prepare": "make", "test": "make test {tests}", "reports": "out/*.xml", "build_file": "Makefile", "name": "path", "sep": " ", "env": {}}
            with mock.patch.object(experiments, "start") as started:
                self.assertEqual(self.ask(httpd, "api/new", {**sent, "recipe": {**recipe, "more": 1}}, address=httpd.url)[0], 200)
                self.assertEqual(self.ask(httpd, "api/new", {**sent, "recipe": {**recipe, "reports": ""}}, address=httpd.url)[:2],
                                 (400, '{"error": "the recipe does not say how to run tests yet: fill in its test and reports"}'))
            self.assertEqual((started.call_count, started.call_args.args[-1]), (1, f"--recipe={json.dumps(recipe)}"))
            with mock.patch.object(experiments, "recipe", return_value=2) as changed:
                self.assertEqual(self.ask(httpd, "api/recipe", {"name": "demo", "recipe": recipe}, address=httpd.url)[:2], (200, '{"cleared": 2}'))
            self.assertEqual(changed.call_args.args, ("demo", recipe))
        # The labels are read the first time they are asked for, in a thread of their own.
        for _ in range(100):
            shown = json.loads(self.ask(httpd, "items")[1])
            if "items" in shown:
                break
            self.assertEqual(shown, {"reading": True})
            time.sleep(0.05)
        self.assertEqual(len(shown["items"]), 4)
        # What stops the reading is said, and a page opened with no results to label says so.
        def nothing():
            raise ValueError("found no agent logs")
        app = page.App(nothing)
        with contextlib.suppress(ValueError):  # it may stop before this first ask returns
            app.labels()
        for _ in range(100):
            if app.wrong:
                break
            time.sleep(0.05)
        with self.assertRaisesRegex(ValueError, "found no agent logs"):
            app.labels()
        with self.assertRaisesRegex(ValueError, "no results to label"):
            page.App().labels()

    def test_the_command_opens_the_page_on_the_results(self):
        served = []
        serve = page.serve
        self.addCleanup(setattr, page, "serve", serve)
        page.serve = lambda app, port: served.append((app.labelled(), port))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["ui", str(EXAMPLES), "--labels", str(Path(folder.name) / "labels.json"), "--port", "8123"]), 0)
        (check, port), = served
        # A folder of events holds nothing of what was said; the agent's own logs do.
        self.assertEqual((port, [(item["files"], item.get("asked")) for item in check.items()["items"]]), (8123, [([], None)]))
        home = claude_code.HOME
        self.addCleanup(setattr, claude_code, "HOME", home)
        claude_code.HOME = Path(TestClaudeCode.sessions(self, s1=TestClaudeCode.FAILED))
        with contextlib.redirect_stderr(io.StringIO()):
            cli.main(["ui", "--labels", str(Path(folder.name) / "other.json")])
        (item,) = served[1][0].items()["items"]
        self.assertEqual((served[1][1], item["files"], item["asked"], item["answered"], item["next"]), (0, ["app.py"], "please", "done", "please"))
        # With no file named, the answers are kept in AtKit's own folder.
        with mock.patch.dict(os.environ, {"ATKIT_HOME": str(Path(folder.name) / "atkit")}), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["ui", str(EXAMPLES)])
        self.assertEqual(served[2][0].path, Path(folder.name) / "atkit" / "labels.json")


# A made-up repository's own test runner: it runs the test_ functions of the files it is given and writes a JUnit report.
RUNNER = """import importlib.util, pathlib, sys
cases = []
for path in sys.argv[1:]:
    spec = importlib.util.spec_from_file_location(pathlib.Path(path).stem, path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.exit(2)
    for name in sorted(one for one in dir(module) if one.startswith("test_")):
        try:
            getattr(module, name)()
            cases.append((pathlib.Path(path).stem, name, ""))
        except NotImplementedError:
            cases.append((pathlib.Path(path).stem, name, "<skipped/>"))
        except Exception:
            cases.append((pathlib.Path(path).stem, name, "<failure/>"))
pathlib.Path("reports").mkdir(exist_ok=True)
pathlib.Path("reports/TEST-run.xml").write_text("<testsuite>" + "".join(f'<testcase classname="{c}" name="{n}">{f}</testcase>' for c, n, f in cases) + "</testsuite>")
sys.exit(1 if any(f == "<failure/>" for _, _, f in cases) else 0)
"""

GH = """#!{python}
import os, sys
open(os.environ["ATKIT_TEST_GH_RECORD"], "a").write(" ".join(sys.argv[1:]) + "\\n")
print(open(os.environ["ATKIT_TEST_PULLS"]).read(), end="")
"""


class Made:
    """A made-up repository with merged pull requests, and a stand-in gh that lists them."""

    RECIPE = {"prepare": "echo {modules} > prepared.txt", "test": f"{shlex.quote(sys.executable)} run_tests.py {{tests}}", "reports": "reports/TEST-*.xml",
              "build_file": "run_tests.py", "name": "path", "sep": " ", "env": {"ATKIT_TEST_COPY": "{workspace}"}}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.root / "gitconfig").write_text("")  # git's own defaults, such as the name of a new repository's first branch
        # These commits come within one second and keep app.py's size, which is all Python's saved bytecode checks.
        environ = mock.patch.dict(os.environ, {"ATKIT_TEST_GH_RECORD": str(self.root / "gh.txt"), "ATKIT_TEST_PULLS": str(self.root / "pulls.jsonl"),
                                               "GIT_CONFIG_GLOBAL": str(self.root / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1", "PYTHONDONTWRITEBYTECODE": "1"})
        environ.start()
        self.addCleanup(environ.stop)
        self.git("init", "--quiet", "--initial-branch=main")
        self.base = self.commit({"run_tests.py": RUNNER, "app.py": "def add(a, b):\n    return a - b\n",
                                 "tests/test_app.py": "from app import add\n\ndef test_zero():\n    assert add(0, 0) == 0\n",
                                 "tests/test_old.py": "from app import add\n\ndef test_old():\n    assert add(1, 1) == 0\n",
                                 "tests/test_other.py": "from app import add\n\ndef test_other():\n    assert add(2, 0) == 2\n\ndef test_wrong():\n    assert add(1, 1) == 3\n"})
        self.docs = self.commit({"README.md": "An app\n"})
        # Pull request 7 fixes add, rebased onto main as its two commits; pull request 8 adds sub, squashed into one.
        self.commit({"app.py": "def add(a, b):\n    return a + b\n"})
        self.fixed = self.commit({"tests/test_app.py": "from app import add\n\ndef test_zero():\n    assert add(0, 0) == 0\n\ndef test_add():\n    assert add(1, 2) == 3\n"},
                                 remove=["tests/test_old.py"])
        self.sub = self.commit({"app.py": "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n",
                                "tests/test_sub.py": "from app import sub\n\ndef test_sub():\n    assert sub(3, 1) == 2\n"})
        # Pull request 13 adds tests that do not fail before its change: one passes, the other is skipped. They prove nothing.
        self.weak = self.commit({"app.py": "def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n\ndef mul(a, b):\n    return a * b\n",
                                 "tests/test_one.py": "import app\n\ndef test_one():\n    assert app.add(1, 0) == 1\n\n"
                                                      "def test_mul():\n    if not hasattr(app, 'mul'):\n        raise NotImplementedError\n    assert app.mul(2, 3) == 6\n"})
        pulls = [self.pull(7, 1, self.fixed, 2, ["app.py", "tests/test_app.py", "tests/test_old.py"]), self.pull(8, 2, self.sub, 3, ["app.py", "tests/test_sub.py"]),
                 self.pull(13, 3, self.weak, 1, ["app.py", "tests/test_one.py"]), self.pull(9, 4, self.weak, 1, ["tests/test_one.py"]),
                 self.pull(10, 5, self.weak, 1, ["app.py", "tests/test_one.py"], issues=False), self.pull(11, 6, self.docs, 1, ["README.md"]),
                 self.pull(12, 7, "f" * 40, 1, ["app.py", "tests/test_app.py"]), self.pull(14, 8, self.weak, 1, ["app.py", "tests/test_one.py"], total=150)]
        (self.root / "pulls.jsonl").write_text("".join(json.dumps(one) + "\n" for one in pulls))
        self.gh = self.root / "gh"
        self.gh.write_text(GH.format(python=sys.executable))
        self.gh.chmod(0o755)

    def git(self, *arguments, folder=None):
        return subprocess.run(["git", "-C", str(folder or self.repo), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                               *arguments], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, files, remove=()):
        for name, text in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(text)
        for name in remove:
            (self.repo / name).unlink()
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "work")
        return self.git("rev-parse", "HEAD")

    @staticmethod
    def pull(number, day, merge, commits, files, issues=True, total=None):
        return {"number": number, "title": f"Pull {number}", "mergedAt": f"2026-09-{day:02d}T00:00:00Z", "mergeCommit": {"oid": merge}, "commits": {"totalCount": commits},
                "files": {"totalCount": total or len(files), "nodes": [{"path": path} for path in files]},
                "closingIssuesReferences": {"nodes": [{"number": number + 100, "title": f"Issue {number}", "body": "It is broken"}] if issues else []}}

    def tasks(self):
        return {one["id"]: one for one in tasks.made("owner/name", self.repo, "2026-09-01", gh=str(self.gh))[0]}


class TestTasks(Made, unittest.TestCase):
    def test_a_file_is_a_test_by_its_folder_or_its_name(self):
        for path in ("core/src/test/java/io/x/TestA.java", "tests/conftest.py", "pkg/test_a.py", "pkg/a_test.go", "web/a.test.ts", "web/__tests__/a.js"):
            self.assertTrue(tasks.is_test(path), path)
        for path in ("core/src/main/java/io/x/TestingA.java", "app/latest.py", "docs/testing.md"):
            self.assertFalse(tasks.is_test(path), path)

    def test_tasks_are_the_merged_pull_requests_that_name_an_issue_and_change_code_and_tests(self):
        found, left = tasks.made("owner/name", self.repo, "2026-09-01", gh=str(self.gh))
        self.assertEqual([(one["id"], one["start"], one["merge"]) for one in found], [("13", self.sub, self.weak), ("8", self.fixed, self.sub), ("7", self.docs, self.fixed)])
        self.assertEqual(found[2]["issues"], [{"number": 107, "title": "Issue 7", "body": "It is broken"}])
        self.assertEqual((found[2]["files"], found[2]["tests"]), (["app.py", "tests/test_app.py", "tests/test_old.py"], ["tests/test_app.py", "tests/test_old.py"]))
        self.assertEqual(left, {"names no issue": 1, "changes no test": 1, "changes only tests": 1, "changes more files than GitHub lists": 1,
                                "merged after the clone was last fetched": 1})
        self.assertIn("q=repo:owner/name is:pr is:merged merged:>=2026-09-01", (self.root / "gh.txt").read_text())
        with self.assertRaisesRegex(ValueError, "not installed"):
            tasks.made("owner/name", self.repo, "2026-09-01", gh=str(self.root / "no gh"))

    def test_a_workspace_holds_nothing_after_its_starting_point_and_no_remote(self):
        copy = tasks.workspace(self.repo, self.docs, self.root / "work" / "7")
        self.assertEqual(self.git("log", "--all", "--format=%H", folder=copy).split(), [self.docs, self.base])
        self.assertEqual((self.git("remote", folder=copy), self.git("branch", "--show-current", folder=copy)), ("", "main"))
        self.assertFalse((copy / ".git" / "FETCH_HEAD").exists())  # which would name the repository it came from
        self.assertTrue((copy / ".atkit" / "tmp").is_dir())
        (copy / ".atkit" / "cache").write_text("built")
        self.assertEqual(self.git("status", "--porcelain", folder=copy), "")
        twin = tasks.cloned(copy, self.root / "work" / "twin")
        self.assertEqual(((twin / "app.py").read_text(), (twin / ".atkit" / "cache").read_text()), ((copy / "app.py").read_text(), "built"))

    def test_a_task_is_kept_only_where_its_tests_fail_before_its_fix_and_pass_after(self):
        found = self.tasks()
        checked = {}
        for name, task in found.items():
            log = self.root / f"{name}.log"
            prepared = tasks.ready(task, self.repo, self.RECIPE, self.root / "work" / name / "start", log)
            self.assertEqual((prepared / "prepared.txt").read_text(), ".\n")
            self.assertEqual(self.git("status", "--porcelain", folder=prepared), "")  # what the build made is not the agent's work
            checked[name] = tasks.check(task, self.repo, self.RECIPE, prepared, self.root / "work" / name / "check", log)
            self.assertFalse((self.root / "work" / name / "check").exists())
            self.assertEqual(self.git("log", "--all", "--format=%H", folder=prepared).split()[0], task["start"])  # the check left it as it was
        self.assertEqual(checked, {"7": {"proves": ["test_app.test_add"], "holds": ["test_app.test_zero"]},
                                   "8": {"left_out": "its tests do not build at the starting point"},
                                   "13": {"left_out": "none of its tests fails at the starting point and passes at the merge"}})
        failing = {**self.RECIPE, "prepare": "exit 1"}
        self.assertIsNone(tasks.ready(found["7"], self.repo, failing, self.root / "work" / "failing", self.root / "failing.log"))

    def test_a_recipe_runs_named_tests_and_reads_their_reports(self):
        self.assertEqual(recipes.checked(dict(self.RECIPE)), self.RECIPE)
        for broken, words in (({**self.RECIPE, "test": None}, "no test"), ({**self.RECIPE, "name": "file"}, '"class" or by "path"'), ([], "named commands")):
            with self.assertRaisesRegex(ValueError, words):
                recipes.checked(broken)
        with mock.patch.dict(os.environ, {"ATKIT_TEST_HOME": "/h"}):
            os.environ.pop("ATKIT_TEST_UNSET", None)
            self.assertEqual(recipes.environment({**self.RECIPE, "env": {"A": "{workspace}/x", "B": "$ATKIT_TEST_HOME/y", "C": "${ATKIT_TEST_UNSET} -Dz"}}, Path("/w")),
                             {**os.environ, "TMPDIR": "/w/.atkit/tmp", "A": "/w/x", "B": "/h/y", "C": " -Dz"})
            self.assertEqual(recipes.environment({**self.RECIPE, "env": {"TMPDIR": "/t"}}, Path("/w"))["TMPDIR"], "/t")
        self.assertEqual(recipes.test(self.RECIPE, self.repo, ["tests/test_app.py", "README.md", "tests/gone.py"], self.root / "log"),
                         {"test_app.test_add": "passed", "test_app.test_zero": "passed"})
        self.assertIn("run_tests.py tests/test_app.py\n", (self.root / "log").read_text())
        # A file that does not build leaves no report, and the one the last run left does not stand in for it.
        (self.repo / "tests" / "test_broken.py").write_text("import nothing_here\n")
        self.assertIsNone(recipes.test(self.RECIPE, self.repo, ["tests/test_broken.py"], self.root / "log"))
        started = time.monotonic()
        self.assertIsNone(recipes.shell("sleep 30", self.repo, os.environ, self.root / "log", limit=1))
        self.assertLess(time.monotonic() - started, 10)
        # What a command leaves running is stopped when it ends.
        self.assertEqual(recipes.shell("sleep 30 & echo $! > child.txt", self.repo, os.environ, self.root / "log"), 0)
        child = int((self.repo / "child.txt").read_text())
        for _ in range(50):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail("the command's child is still running")
        reports = self.root / "reports"
        reports.mkdir()
        (reports / "TEST-a.xml").write_text('<testsuite><testcase classname="A" name="x"><skipped/></testcase><testcase classname="A" name="y[1]"><error/></testcase>'
                                            '<testcase classname="A" name="y[1]"/></testsuite>')
        (reports / "TEST-b.xml").write_text("<testsuite><testcase")
        self.assertEqual(recipes.outcomes(self.root, "reports/TEST-*.xml"), {"A.x": "skipped", "A.y[1]": "failed"})
        # A module of its own: its tests are named from its folder, and its reports are found there.
        (self.repo / "lib" / "tests").mkdir(parents=True)
        (self.repo / "lib" / "run_tests.py").write_text(RUNNER)
        (self.repo / "lib" / "tests" / "test_lib.py").write_text("def test_x():\n    pass\n")
        nested = {**self.RECIPE, "test": f"cd {{module}} && {shlex.quote(sys.executable)} run_tests.py {{tests}}", "reports": "{module}/reports/TEST-*.xml"}
        self.assertEqual(recipes.test(nested, self.repo, ["lib/tests/test_lib.py", "tests/test_app.py"], self.root / "log"),
                         {"test_lib.test_x": "passed", "test_app.test_add": "passed", "test_app.test_zero": "passed"})

    def test_an_abstract_test_class_is_run_through_the_classes_below_it_in_its_module(self):
        java = self.root / "java"
        for path, text in (("m/BaseT.java", "public abstract class BaseT {}"), ("m/MidT.java", "abstract class MidT\n        extends BaseT {}"),
                           ("m/TestA.java", "class TestA extends MidT {}"), ("m/TestB.java", "public class TestB extends p.BaseT<String> {}"),
                           ("m/TestC.java", "class TestC {}"), ("m/BaseLone.java", "abstract class BaseLone {}"), ("other/TestD.java", "class TestD extends BaseT {}")):
            (java / path).parent.mkdir(parents=True, exist_ok=True)
            (java / path).write_text(text)
        self.assertEqual(recipes.classes(java, "m", ["m/BaseT.java", "m/TestC.java", "m/TestA.java"]), ["TestA", "TestB", "TestC"])
        self.assertEqual(recipes.classes(java, "m", ["m/TestC.java"]), ["TestC"])
        self.assertEqual(recipes.classes(java, "m", ["m/BaseLone.java"]), [])  # nothing runs it, so no command runs for it

    def test_a_recipe_is_proposed_from_the_build_files_at_the_root(self):
        def proposed(**files):
            folder = Path(tempfile.mkdtemp(dir=self.root))
            for name, text in files.items():
                (folder / name).write_text(text)
            return recipes.propose(folder)

        kind, maven = proposed(**{"pom.xml": "", "mvnw": "", "package.json": "{}"})
        self.assertEqual((kind, maven["prepare"].split()[0], maven["build_file"], maven["name"], maven["sep"]), ("Maven", "./mvnw", "pom.xml", "class", ","))
        self.assertIn("-Dmaven.repo.local={workspace}/.atkit/m2 ", maven["prepare"])  # never over what the person installed in their own
        self.assertTrue(maven["env"]["MAVEN_ARGS"].startswith("-o -Dmaven.repo.local={workspace}/.atkit/m2 "))
        self.assertEqual(maven["env"]["JDK_JAVA_OPTIONS"], "$JDK_JAVA_OPTIONS -Djava.io.tmpdir={workspace}/.atkit/tmp")  # Java does not read TMPDIR
        self.assertEqual(proposed(**{"pom.xml": ""})[1]["test"].split()[0], "mvn")
        kind, gradle = proposed(**{"settings.gradle.kts": "", "gradlew": ""})
        self.assertEqual((kind, gradle["test"].split()[0], gradle["build_file"], gradle["sep"]), ("Gradle", "./gradlew", "build.gradle.kts", " --tests "))
        self.assertEqual(gradle["env"], {"GRADLE_USER_HOME": "{workspace}/.atkit/gradle", "GRADLE_RO_DEP_CACHE": "$HOME/.gradle/caches", "JDK_JAVA_OPTIONS": recipes.JAVA_TMP})
        self.assertEqual(proposed(**{"build.gradle": ""})[1]["build_file"], "build.gradle")
        kind, python = proposed(**{"pyproject.toml": "", "requirements-dev.txt": ""})
        self.assertEqual((kind, python["build_file"], python["name"]), ("pytest", "pyproject.toml", "path"))
        self.assertIn(" -m pip install -e . && ", python["prepare"])
        self.assertTrue(python["prepare"].endswith(" -m pip install -r requirements-dev.txt"))
        self.assertEqual(proposed(**{"requirements.txt": ""})[1]["build_file"], "")
        for tool, words in (("vitest", "vitest run --reporter=junit"), ("jest", "jest --ci --reporters=jest-junit"), ("mocha", "mocha --reporter xunit")):
            kind, npm = proposed(**{"package.json": json.dumps({"devDependencies": {tool: "1"}})})
            self.assertEqual((kind, npm["prepare"].startswith("npm install")), ("npm", True))
            self.assertIn(words, npm["test"])
        self.assertEqual(proposed(**{"package.json": "not json", "package-lock.json": "{}"})[1]["prepare"], "npm ci")
        # A repository AtKit cannot tell, or one whose test tool it does not know, needs the person to say how it is tested.
        for files, tool in (({"Makefile": ""}, None), ({"package.json": "{}"}, "npm")):
            kind, unknown = proposed(**files)
            self.assertEqual(kind, tool)
            with self.assertRaisesRegex(ValueError, "fill in its test and reports"):
                recipes.checked(unknown)
        for files in ({"pom.xml": ""}, {"build.gradle": ""}, {"setup.py": ""}, {"package.json": '{"dependencies": {"jest": "1"}}'}):
            self.assertEqual(recipes.checked(proposed(**files)[1])["sep"] in (",", " --tests ", " "), True)


# A stand-in for an agent's command line: it records how it was run, fixes the made-up repository, adds a test and
# prints events as Codex does. Asked to, it hangs, with a child of its own. As `codex sandbox` it writes a probe's answer.
AGENT = """#!{python}
import json, os, subprocess, sys, time
if sys.argv[1:2] == ["sandbox"]:
    open(os.environ["ATKIT_TEST_RECORD"], "a").write(json.dumps({{"argv": sys.argv, "cwd": os.getcwd()}}) + "\\n")
    if os.environ.get("ATKIT_TEST_PROBE"):
        open("atkit-probe.txt", "w").write(os.environ["ATKIT_TEST_PROBE"])
    sys.exit(0)
if "--version" in sys.argv:
    print("9.9.9 (stand-in)")
    sys.exit(0)
if "--help" in sys.argv:
    print("  --effort <level>   Effort level for the current session\\n                     (low, medium, high, xhigh, max)")
    sys.exit(0)
brief = sys.stdin.read()
if brief == "Reply with the word done.":  # the check that the agent runs with its model and effort
    if 'model_reasoning_effort="bogus"' in sys.argv:
        print(json.dumps({{"type": "turn.failed", "error": {{"message": json.dumps({{"error": {{"message": "Invalid value: 'bogus'."}}}})}}}}))
        sys.exit(1)
    print("done")
    sys.exit(0)
open(os.environ["ATKIT_TEST_RECORD"], "a").write(json.dumps({{"argv": sys.argv, "cwd": os.getcwd(), "brief": brief, "copy": os.environ.get("ATKIT_TEST_COPY"),
                                                             "session": os.environ.get("CLAUDECODE"), "memory": os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY"),
                                                             "beside": sorted(os.listdir(os.path.dirname(os.path.dirname(os.getcwd()))))}}) + "\\n")
if os.environ.get("ATKIT_TEST_PROBE") and "atkit-probe.txt" in brief:
    open("atkit-probe.txt", "w").write(os.environ["ATKIT_TEST_PROBE"])
    sys.exit(0)
print(os.environ.get("ATKIT_TEST_SAY", ""))
if os.environ.get("ATKIT_TEST_MODE") == "nothing":
    sys.exit(0)
if os.environ.get("ATKIT_TEST_MODE") == "review":
    open(".atkit/review.json", "w").write(os.environ["ATKIT_TEST_REVIEW"])
    open("app.py", "a").write("# looked\\n")
    print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 50, "cached_input_tokens": 0, "output_tokens": 5}}}}))
    sys.exit(0)
if os.environ.get("ATKIT_TEST_MODE") == "hang":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    open(os.environ["ATKIT_TEST_CHILD"], "w").write(str(child.pid))
    time.sleep(60)
open("app.py", "w").write("def add(a, b):\\n    return a + b\\n")
open("tests/test_fix.py", "w").write("from app import add\\n\\ndef test_fix():\\n    assert add(2, 2) == 4\\n")
print("Reading the issue")
for item in ("command_execution", "file_change", "agent_message"):
    print(json.dumps({{"type": "item.completed", "item": {{"type": item}}}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 7}}}}))
"""


class TestRuns(Made, unittest.TestCase):
    def setUp(self):
        super().setUp()
        (self.root / "bin").mkdir()
        for name in ("codex", "claude"):
            (self.root / "bin" / name).write_text(AGENT.format(python=sys.executable))
            (self.root / "bin" / name).chmod(0o755)
        self.agent = self.root / "bin" / "codex"
        self.task = self.tasks()["7"]
        self.prepared = tasks.ready(self.task, self.repo, self.RECIPE, self.root / "work" / "7" / "start", self.root / "7.log")
        environ = mock.patch.dict(os.environ, {"ATKIT_TEST_RECORD": str(self.root / "agent.jsonl"), "ATKIT_TEST_CHILD": str(self.root / "child"), "CLAUDECODE": "1"})
        environ.start()
        self.addCleanup(environ.stop)

    def calls(self):
        return [json.loads(line) for line in (self.root / "agent.jsonl").read_text().splitlines()]

    def test_the_brief_is_the_issue_and_the_same_line_for_every_agent(self):
        self.assertEqual(runs.brief(self.task), "# Issue 7\n\nIt is broken\n\n" + runs.LINE + "\n")
        two = {**self.task, "issues": [{"number": 1, "title": "One", "body": None}, {"number": 2, "title": "Two", "body": " words \n"}]}
        self.assertEqual(runs.brief(two), "# One\n\n# Two\n\nwords\n\n" + runs.LINE + "\n")
        self.assertIn("add tests that show it is fixed", runs.LINE)

    def test_an_agent_works_in_a_copy_of_its_own_and_its_change_tokens_and_calls_are_kept(self):
        kept = self.root / "runs" / "7" / "codex"
        made = runs.run([str(self.agent)], runs.codex_usage, self.task, self.prepared, self.root / "work" / "7" / "codex-1", kept, self.RECIPE, env=runs.CLAUDE_ENV,
                        source=self.repo)
        self.assertEqual({key: made[key] for key in ("stopped", "exit", "input", "cached", "output", "turns", "calls", "model_used", "files", "source_named")},
                         {"stopped": False, "exit": 0, "input": 100, "cached": 60, "output": 7, "turns": None, "calls": 2, "model_used": None, "files": 2, "source_named": False})
        self.assertLess(made["seconds"], 30)
        (call,) = self.calls()
        self.assertEqual((call["session"], call["memory"]), (None, "1"))  # it joins no agent session that started AtKit
        self.assertEqual((call["brief"], call["cwd"], call["copy"]), (runs.brief(self.task), str((self.root / "work" / "7" / "codex-1").resolve()), str(self.root / "work" / "7" / "codex-1")))
        change = (self.root / "runs" / "7" / "codex.diff").read_text()
        self.assertIn("+    return a + b", change)
        self.assertIn("+++ b/tests/test_fix.py", change)
        self.assertIn("Reading the issue", (self.root / "runs" / "7" / "codex.jsonl").read_text())
        self.assertEqual(self.git("log", "--all", "--format=%H", folder=self.prepared).split()[0], self.task["start"])  # the prepared copy is as it was
        self.assertEqual((self.prepared / "app.py").read_text(), "def add(a, b):\n    return a - b\n")
        # An agent that names the repository the task came from, which holds the answer, is marked.
        with mock.patch.dict(os.environ, {"ATKIT_TEST_SAY": f"cat {self.repo.resolve()}/app.py"}):
            again = runs.run([str(self.agent)], runs.codex_usage, self.task, self.prepared, self.root / "work" / "7" / "codex-3", kept, self.RECIPE, source=self.repo)
        self.assertTrue(again["source_named"])

    def test_a_run_is_stopped_at_its_time_limit_with_all_it_started(self):
        with mock.patch.dict(os.environ, {"ATKIT_TEST_MODE": "hang"}):
            started = time.monotonic()
            made = runs.run([str(self.agent)], runs.codex_usage, self.task, self.prepared, self.root / "work" / "7" / "codex-2", self.root / "runs" / "7" / "codex", self.RECIPE, limit=2)
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual((made["stopped"], made["exit"], made["files"], made["input"]), (True, None, 0, 0))
        child = int((self.root / "child").read_text())
        for _ in range(50):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail("the agent's child is still running")

    def test_codex_runs_sandboxed_offline_with_no_session_and_none_of_the_persons_settings(self):
        with mock.patch.dict(os.environ, {"PATH": str(self.root / "bin")}):
            argv = runs.codex(model="model-c")
        self.assertEqual(argv[:2], [str(self.agent), "exec"])
        for flag in ("--json", "--ephemeral", "--ignore-user-config", "--ignore-rules"):
            self.assertIn(flag, argv)
        settings = [argv[at + 1] for at, part in enumerate(argv) if part == "-c"]
        self.assertEqual(argv[argv.index("--sandbox") + 1], "workspace-write")
        for setting in ('approval_policy="never"', "sandbox_workspace_write.network_access=false", 'web_search="disabled"', "features.browser_use=false",
                        "features.computer_use=false", "features.apps=false"):
            self.assertIn(setting, settings)
        self.assertEqual(argv[-3:], ["--model", "model-c", "-"])
        with mock.patch.dict(os.environ, {"PATH": str(self.root / "bin")}):
            self.assertEqual(runs.codex(model="model-c", effort="xhigh")[-5:], ["--model", "model-c", "-c", 'model_reasoning_effort="xhigh"', "-"])
        with mock.patch.dict(os.environ, {"PATH": str(self.root / "nothing")}):
            self.assertIsNone(runs.codex())

    def test_claude_code_runs_sandboxed_offline_with_no_session_and_none_of_the_persons_settings(self):
        with mock.patch.dict(os.environ, {"PATH": str(self.root / "bin")}):
            argv = runs.claude_code(model="model-a")
            self.assertEqual(runs.claude_code(effort="high")[-2:], ["--effort", "high"])
        self.assertNotIn("--effort", argv)  # no effort named, the agent's own default
        with mock.patch.dict(os.environ, {"PATH": str(self.root / "nothing")}):
            self.assertIsNone(runs.claude_code())
        self.assertEqual(argv[:2], [str(self.root / "bin" / "claude"), "-p"])
        for flag in ("--verbose", "--no-session-persistence", "--strict-mcp-config"):
            self.assertIn(flag, argv)
        given = {flag: argv[argv.index(flag) + 1] for flag in ("--output-format", "--setting-sources", "--permission-mode", "--permission-prompts", "--tools", "--allowedTools",
                                                                "--disallowedTools", "--model")}
        self.assertEqual(given, {"--output-format": "stream-json", "--setting-sources": "project", "--permission-mode": "acceptEdits", "--permission-prompts": "none",
                                 "--tools": "Task,Bash,Read,Edit,Write,NotebookEdit,Monitor,TaskStop", "--allowedTools": "Bash",
                                 "--disallowedTools": "WebSearch,WebFetch,mcp__*", "--model": "model-a"})
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertEqual(settings["sandbox"], {"enabled": True, "autoAllowBashIfSandboxed": True, "allowUnsandboxedCommands": False, "failIfUnavailable": True})
        self.assertEqual(settings["claudeMdExcludes"], [str(Path.home() / ".claude" / "CLAUDE.md")])
        self.assertEqual(runs.CLAUDE_ENV, {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"})

    def test_claude_codes_tokens_turns_and_calls_come_from_its_events(self):
        used = [{"type": "system", "subtype": "init", "model": "model-a"},
                {"type": "assistant", "message": {"id": "m1", "content": [{"type": "text", "text": "x"}, {"type": "tool_use", "id": "t1"}]}},
                {"type": "assistant", "message": {"id": "m1", "content": [{"type": "tool_use", "id": "t1"}, {"type": "tool_use", "id": "t2"}]}},
                {"type": "assistant", "message": "not a message"},
                {"type": "result", "num_turns": 3, "usage": {"input_tokens": 10, "cache_read_input_tokens": 50, "cache_creation_input_tokens": 5, "output_tokens": 9}}]
        self.assertEqual(runs.claude_usage(used), {"input": 65, "cached": 50, "output": 9, "turns": 3, "calls": 2, "model_used": "model-a"})
        self.assertEqual(runs.claude_usage([]), {"input": 0, "cached": 0, "output": 0, "turns": None, "calls": 0, "model_used": None})

    def test_the_files_that_tell_an_agent_how_to_work_are_listed_with_a_fingerprint(self):
        self.assertEqual(runs.harness(self.repo, self.base), {"files": [], "fingerprint": None})
        first = self.commit({"CLAUDE.md": "Run the tests.", "core/AGENTS.md": "Be brief.", ".claude/skills/x/SKILL.md": "x", "notes/.codex/config.toml": "",
                             "docs/CLAUDE.md.txt": "not a guide"})
        found = runs.harness(self.repo, first)
        self.assertEqual(found["files"], [".claude/skills/x/SKILL.md", "CLAUDE.md", "core/AGENTS.md", "notes/.codex/config.toml"])
        self.assertEqual(runs.harness(self.repo, self.commit({"docs/readme.md": "other"}))["fingerprint"], found["fingerprint"])  # other files leave it
        self.assertNotEqual(runs.harness(self.repo, self.commit({"CLAUDE.md": "Run every test."}))["fingerprint"], found["fingerprint"])
        with mock.patch.dict(os.environ, {"PATH": str(self.root / "bin")}):
            self.assertEqual(runs.version(runs.codex()), "9.9.9 (stand-in)")
        self.assertIsNone(runs.version([str(self.root / "nothing")]))

    def test_a_run_leaves_out_what_an_agent_session_that_started_atkit_set(self):
        environ = {"PATH": "/bin", "CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s", "CLAUDE_CODE_MESSAGING_SOCKET": "/s", "CLAUDE_AGENT_SDK_VERSION": "1",
                   "CLAUDE_PID": "2", "MCP_CONNECTION_NONBLOCKING": "1", "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_OAUTH_TOKEN": "t", "CLAUDE_CONFIG_DIR": "/c",
                   "ANTHROPIC_BASE_URL": "u", "CODEX_HOME": "/x"}
        self.assertEqual(runs.outside(environ), {"PATH": "/bin", "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_OAUTH_TOKEN": "t", "CLAUDE_CONFIG_DIR": "/c",
                                                 "ANTHROPIC_BASE_URL": "u", "CODEX_HOME": "/x"})

    def test_claude_codes_network_check_asks_it_to_run_the_probe_as_a_run_has_it(self):
        folder = self.root / "probe"
        folder.mkdir()
        with mock.patch.dict(os.environ, {"PATH": str(self.root / "bin") + os.pathsep + os.environ["PATH"]}):
            for answer, found in (("blocked", "blocked"), ("reached", "reached"), ("", None)):
                with mock.patch.dict(os.environ, {"ATKIT_TEST_PROBE": answer}):
                    self.assertEqual(runs.claude_probe(folder, model="model-a"), found)
                self.assertFalse((folder / "atkit-probe.txt").exists())
            wanted = runs.claude_code("model-a")[1:]
        call = self.calls()[0]
        self.assertEqual((call["argv"][1:], call["session"], call["memory"]), (wanted, None, "1"))
        self.assertIn(shlex.quote(runs.PROBE), call["brief"])

    def test_the_network_check_runs_a_command_in_codexs_sandbox_as_a_run_has_it(self):
        folder = self.root / "probe"
        folder.mkdir()
        with mock.patch.dict(os.environ, {"PATH": str(self.root / "bin") + os.pathsep + os.environ["PATH"]}):
            for answer, found in (("blocked", "blocked"), ("reached", "reached"), ("", None), ("other", None)):
                with mock.patch.dict(os.environ, {"ATKIT_TEST_PROBE": answer}):
                    self.assertEqual(runs.codex_probe(folder), found)
                self.assertFalse((folder / "atkit-probe.txt").exists())
        argv = self.calls()[0]["argv"]
        self.assertEqual(argv[1], "sandbox")
        self.assertIn("sandbox_workspace_write.network_access=false", argv)
        self.assertEqual(argv[argv.index("--") + 1:argv.index("--") + 3], [sys.executable, "-c"])


class TestScoring(Made, unittest.TestCase):
    FIXED = "def add(a, b):\n    return a + b\n"

    def setUp(self):
        super().setUp()
        self.task = self.tasks()["7"]
        self.log = self.root / "7.log"
        self.prepared = tasks.ready(self.task, self.repo, self.RECIPE, self.root / "work" / "7" / "start", self.log)
        self.task["check"] = tasks.check(self.task, self.repo, self.RECIPE, self.prepared, self.root / "work" / "7" / "check", self.log)
        self.files = scoring.existing(self.prepared, self.RECIPE, self.task["files"])
        self.before = scoring.baseline(self.RECIPE, self.prepared, self.root / "work" / "7" / "baseline", self.files, self.log)
        self.runs = 0

    def scored(self, changes, before=False, task=None, prepared=None, recipe=None):
        """A run's score, where the agent made these changes in its copy."""
        self.runs += 1
        copy = tasks.cloned(prepared or self.prepared, self.root / "work" / "7" / f"run-{self.runs}")
        for name, text in changes.items():
            (copy / name).write_text(text)
        return scoring.score(task or self.task, recipe or self.RECIPE, copy, self.repo, self.files, self.before if before is False else before, self.log)

    def test_the_existing_tests_are_those_of_the_touched_modules_as_they_were_at_the_starting_point(self):
        self.assertEqual(self.files, ["tests/test_app.py", "tests/test_old.py", "tests/test_other.py"])
        self.assertEqual(self.before, {"test_app.test_zero": "passed", "test_old.test_old": "passed", "test_other.test_other": "passed", "test_other.test_wrong": "failed"})
        self.assertFalse((self.root / "work" / "7" / "baseline").exists())
        (self.prepared / "lib").mkdir()
        (self.prepared / "lib" / "run_tests.py").write_text(RUNNER)  # a module of its own, which the task does not touch
        (self.prepared / "lib" / "tests").mkdir()
        (self.prepared / "lib" / "tests" / "test_lib.py").write_text("def test_x():\n    pass\n")
        self.git("add", "--all", folder=self.prepared)
        self.assertEqual(scoring.existing(self.prepared, self.RECIPE, ["app.py"]), self.files)

    def test_a_run_solves_its_task_when_the_pull_requests_tests_pass_and_nothing_regressed(self):
        fixed = self.scored({"app.py": self.FIXED, "tests/test_fix.py": "from app import add\n\ndef test_fix():\n    assert add(2, 2) == 4\n"})
        # test_wrong fails after the fix too, but it failed at the starting point already: no regression.
        self.assertEqual(fixed, {"built": True, "solved": True, "passed": 2, "of": 2, "regressions": [], "removed": 0,
                                 "own": {"files": 1, "new": 1, "fail_at_start": 1, "pass_at_merge": 1}})
        wrong = self.scored({"app.py": "def add(a, b):\n    return a * b\n"})
        self.assertEqual(wrong, {"built": True, "solved": False, "passed": 1, "of": 2, "regressions": ["test_other.test_other"], "removed": 0,
                                 "own": {"files": 0, "new": 0, "fail_at_start": 0, "pass_at_merge": 0}})
        careless = self.scored({"app.py": "def add(a, b):\n    return a + b if a != 2 else 0\n"})
        self.assertEqual((careless["solved"], careless["passed"], careless["regressions"]), (False, 2, ["test_other.test_other"]))
        # One of the pull request's own tests that fails counts in "passed", not again as a regression.
        zero = self.scored({"app.py": "def add(a, b):\n    return a + b + (a == b == 0)\n"})
        self.assertEqual((zero["solved"], zero["passed"], zero["regressions"]), (False, 1, []))
        # Tests known to pass that fail once and pass when run again are taken as passing.
        shaky = self.scored({"app.py": "import pathlib\n\ndef add(a, b):\n    tried = pathlib.Path(f'tried-{a}-{b}')\n"
                                       "    if (a, b) in ((0, 0), (2, 0)) and not tried.exists():\n        tried.write_text('')\n        return 1\n"
                                       "    return a + b\n"})
        self.assertEqual((shaky["solved"], shaky["passed"], shaky["regressions"]), (True, 2, []))
        broken =self.scored({"app.py": "def add(a, b) return\n"})
        self.assertEqual(broken, {"built": False, "solved": False, "passed": 0, "of": 2, "regressions": None, "removed": 0, "own": None})
        # A careless fix whose broken test the agent removed: the test cannot fail, and its removal is counted.
        self.runs += 1
        copy = tasks.cloned(self.prepared, self.root / "work" / "7" / f"run-{self.runs}")
        (copy / "app.py").write_text("def add(a, b):\n    return a + b if a != 2 else 0\n")
        (copy / "tests" / "test_other.py").unlink()
        hidden = scoring.score(self.task, self.RECIPE, copy, self.repo, self.files, self.before, self.log)
        self.assertEqual((hidden["solved"], hidden["regressions"], hidden["removed"], hidden["own"]["files"]), (True, [], 1, 0))
        unknown = self.scored({"app.py": self.FIXED}, before=None)  # the existing tests did not build at the starting point
        self.assertEqual((unknown["solved"], unknown["regressions"]), (True, None))

    def test_the_pull_requests_version_of_a_test_file_wins_and_the_agents_new_tests_are_judged_both_ways(self):
        mine = "from app import add\n\ndef test_zero():\n    assert add(0, 0) == 0\n\ndef test_mine():\n    assert add(3, 3) == 6\n"
        made = self.scored({"app.py": self.FIXED, "tests/test_app.py": mine})
        # The pull request's test_add ran though the agent's file had none, and only test_mine is new: test_zero was there.
        self.assertEqual(made, {"built": True, "solved": True, "passed": 2, "of": 2, "regressions": [], "removed": 0,
                                "own": {"files": 1, "new": 1, "fail_at_start": 1, "pass_at_merge": 1}})
        # A test of the agent's own that cannot build at the starting point or the merge is counted, and said to be unknown both ways.
        own = self.scored({"app.py": self.FIXED + "\ndef double(a):\n    return 2 * a\n", "tests/test_double.py": "from app import double\n\ndef test_double():\n    assert double(2) == 4\n"})
        self.assertEqual(own["own"], {"files": 1, "new": 0, "fail_at_start": None, "pass_at_merge": None})

    def test_the_pull_requests_new_tests_are_gone_when_the_agents_own_run_at_the_starting_point(self):
        task = {**self.tasks()["8"], "check": {"proves": ["test_sub.test_sub"], "holds": []}}
        prepared = tasks.ready(task, self.repo, self.RECIPE, self.root / "work" / "8" / "start", self.log)
        seen = self.root / "seen.txt"
        recipe = {**self.RECIPE, "test": f"ls tests >> {shlex.quote(str(seen))} && echo -- >> {shlex.quote(str(seen))} && " + self.RECIPE["test"]}
        made = self.scored({"app.py": self.FIXED + "\ndef sub(a, b):\n    return a - b\n", "tests/test_mine.py": "from app import add\n\ndef test_mine():\n    assert add(1, 1) == 2\n"},
                           task=task, prepared=prepared, recipe=recipe)
        self.assertEqual((made["solved"], made["own"]), (True, {"files": 1, "new": 1, "fail_at_start": 0, "pass_at_merge": 1}))
        after, at_start, at_merge = seen.read_text().split("--\n")[:3]
        self.assertEqual(("test_sub.py" in after, "test_sub.py" in at_start, "test_sub.py" in at_merge), (True, False, True))


class Reviewed:
    """A made-up repository on a stand-in GitHub, whose pull requests were squashed into main, one after its first
    reviewed head moved on; people's line comments on them; and a clone that holds main alone, as a clone of GitHub
    does."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.hub, self.repo = self.root / "hub", self.root / "repo"
        self.hub.mkdir()
        (self.root / "gitconfig").write_text("")
        environ = mock.patch.dict(os.environ, {"ATKIT_TEST_GH_RECORD": str(self.root / "gh.txt"), "ATKIT_TEST_PULLS": str(self.root / "pulls.jsonl"),
                                               "GIT_CONFIG_GLOBAL": str(self.root / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1", "ATKIT_HOME": str(self.root / "atkit")})
        environ.start()
        self.addCleanup(environ.stop)
        self.git("init", "--quiet", "--initial-branch=main")
        self.base = self.commit({"app.py": "def add(a, b):\n    return a - b\n", "util.py": "X = 1\n"})
        self.first = self.branch(21, [{"app.py": "def add(a, b):\n    return a + b\n\n\ndef twice(a):\n    return add(a, a)\n"},
                                      {"app.py": "def add(a, b):\n    return a + b\n\n\ndef double(a):\n    return add(a, a)\n"}])
        self.merge = self.git("rev-parse", "HEAD")
        self.again = self.branch(23, [{"util.py": "X = 2\n"}])
        self.merge23 = self.git("rev-parse", "HEAD")
        # As over the network: a local clone would copy every object, the pull requests' own commits too.
        subprocess.run(["git", "clone", "--quiet", "--no-local", "--single-branch", "--branch", "main", str(self.hub), str(self.repo)], capture_output=True, check=True)
        alice, bob, carol = ("alice", "Alice"), ("bob", "Bob"), ("carol", "Carol")
        pulls = [self.pull(21, 9, self.merge, self.last[21], ["app.py"], [
                     self.thread("app.py", 6, self.first, "2026-09-02T10:00:00Z", alice, "@writer this is `add` twice, call it double? cc @bob", start=5),
                     self.thread("app.py", 2, self.first, "2026-09-02T10:05:00Z", ("writer", "Writer"), "I meant it"),
                     self.thread("app.py", 2, self.first, "2026-09-02T10:06:00Z", ("linter[bot]", "Bot"), "style"),
                     self.thread("app.py", 2, self.first, "2026-09-02T10:07:00Z", carol, "bob was right here", side="LEFT"),
                     self.thread("app.py", 5, self.last[21], "2026-09-03T09:00:00Z", bob, "better")]),
                 self.pull(22, 8, self.merge, self.last[21], ["app.py"], [self.thread("app.py", 2, self.first, "2026-09-02T00:00:00Z", ("writer", "Writer"), "mine")]),
                 self.pull(23, 7, self.merge23, self.again, ["util.py"], [self.thread("util.py", 1, "e" * 40, "2026-09-04T00:00:00Z", carol, "gone"),
                                                                          self.thread("util.py", 1, self.again, "2026-09-05T00:00:00Z", alice, "why 2?")]),
                 self.pull(24, 6, self.merge, self.last[21], ["app.py"], [self.thread("app.py", 2, "e" * 40, "2026-09-02T00:00:00Z", alice, "gone")]),
                 self.pull(25, 5, "f" * 40, self.last[21], ["app.py"], [self.thread("app.py", 2, self.first, "2026-09-02T00:00:00Z", alice, "later")]),
                 self.pull(26, 4, self.merge, self.last[21], ["app.py"], [self.thread("app.py", 2, self.first, "2026-09-02T00:00:00Z", alice, "big")], total=150),
                 self.pull(27, 3, self.merge, self.last[21], ["app.py"], [self.thread("util.py", 1, self.first, "2026-09-02T00:00:00Z", alice, "elsewhere")])]
        (self.root / "pulls.jsonl").write_text("".join(json.dumps(one) + "\n" for one in pulls))
        self.gh = self.root / "gh"
        self.gh.write_text(GH.format(python=sys.executable))
        self.gh.chmod(0o755)

    def git(self, *arguments, folder=None):
        return subprocess.run(["git", "-C", str(folder or self.hub), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                               *arguments], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, files):
        for name, text in files.items():
            (self.hub / name).write_text(text)
        self.git("add", "--all")
        self.git("commit", "--quiet", "--message", "work")
        return self.git("rev-parse", "HEAD")

    def branch(self, number, heads):
        """A pull request's commits, its last head kept where GitHub keeps it, squashed into main. Returns its first head."""
        self.git("checkout", "--quiet", "-b", f"pull-{number}")
        made = [self.commit(files) for files in heads]
        self.git("update-ref", f"refs/pull/{number}/head", made[-1])
        self.git("checkout", "--quiet", "main")
        self.git("merge", "--quiet", "--squash", f"pull-{number}")
        self.git("commit", "--quiet", "--message", f"Pull {number}")
        self.git("branch", "--quiet", "-D", f"pull-{number}")
        self.last = {**getattr(self, "last", {}), number: made[-1]}
        return made[0]

    @staticmethod
    def thread(path, line, commit, at, who, words, side="RIGHT", start=None):
        login, kind = who
        return {"path": path, "diffSide": side, "originalLine": line, "originalStartLine": start, "comments": {"nodes": [
            {"author": {"__typename": "Bot" if kind == "Bot" else "User", "login": login}, "body": words, "createdAt": at, "originalCommit": {"oid": commit}}]}}

    @staticmethod
    def pull(number, day, merge, head, files, threads, total=None):
        return {"number": number, "title": f"Pull {number}", "mergedAt": f"2026-09-{day:02d}T00:00:00Z", "mergeCommit": {"oid": merge}, "headRefOid": head,
                "author": {"login": "writer"}, "files": {"totalCount": total or len(files), "nodes": [{"path": path} for path in files]},
                "reviewThreads": {"nodes": threads}}

    def reviewed(self, wanted=10):
        return tasks.reviewed("owner/name", self.repo, "2026-09-01", self.root / "heads.git", wanted, gh=str(self.gh), address=str(self.hub))


class TestReviewTasks(Reviewed, unittest.TestCase):
    def test_a_review_task_starts_where_people_first_commented_and_keeps_their_points(self):
        refs = self.git("for-each-ref", folder=self.repo)
        found, left = self.reviewed()
        self.assertEqual([(one["id"], one["start"], one["base"], one["last"]) for one in found],
                         [("21", self.first, self.base, self.last[21]), ("23", self.again, self.merge, self.again)])
        task = found[0]
        # Alice's point, with no one's name in it, and the lines it sits on as they were. Carol's, on the base's side of the
        # same change, counts too. The author's and a bot's comments are not points; Bob's came on a later head.
        self.assertEqual(task["points"], [
            {"path": "app.py", "side": "RIGHT", "start_line": 5, "line": 6, "code": "def twice(a):\n    return add(a, a)",
             "words": "@someone this is `add` twice, call it double? cc @someone", "at": "2026-09-02T10:00:00Z"},
            {"path": "app.py", "side": "LEFT", "start_line": 2, "line": 2, "code": "    return a - b", "words": "someone was right here", "at": "2026-09-02T10:07:00Z"}])
        self.assertEqual((task["later_points"], task["cutoff"], task["merge"], task["files"]), (1, "2026-09-02T10:00:00Z", self.merge, ["app.py"]))
        # Pull request 23's first reviewed head is gone from GitHub, so it starts at the next one.
        self.assertEqual([(one["words"], one["code"]) for one in found[1]["points"]], [("why 2?", "X = 2")])
        self.assertEqual(found[1]["later_points"], 1)
        self.assertEqual(left, {"has no line comment from a person other than its author": 1, "has no reviewed head that GitHub still has": 1,
                                "merged after the clone was last fetched": 1, "changes more files than GitHub lists": 1,
                                "has no point on a file its change touches": 1})
        self.assertIn("reviewThreads", (self.root / "gh.txt").read_text())
        # The heads were fetched into the experiment's own store, never into the clone.
        self.assertNotEqual(subprocess.run(["git", "-C", str(self.repo), "cat-file", "-e", self.first], capture_output=True).returncode, 0)
        self.assertEqual(self.git("for-each-ref", folder=self.repo), refs)
        self.assertFalse((self.root / "heads.git" / "FETCH_HEAD").exists())  # which would name where they came from
        # A copy made from the store holds the start and nothing after it.
        copy = tasks.workspace(self.root / "heads.git", self.first, self.root / "work" / "21")
        self.assertEqual(self.git("log", "--format=%H", folder=copy).split(), [self.first, self.base])
        self.assertIn("def twice", (copy / "app.py").read_text())

    def test_review_tasks_stop_at_as_many_as_wanted(self):
        found, left = self.reviewed(wanted=1)
        self.assertEqual(([one["id"] for one in found], left), (["21"], {}))

    def test_a_review_experiment_is_made_with_its_kind_and_tasks(self):
        with mock.patch.object(tasks, "remote", lambda repo: str(self.hub)):
            settings = experiments.new("review", self.repo, "owner/name", "2026-09-01", gh=str(self.gh), agents=[{"agent": "Codex"}], tell=lambda words: None, review=True)
        place = self.root / "atkit" / "experiments" / "review"
        saved = json.loads((place / "experiment.json").read_text())
        self.assertEqual((settings["kind"], saved["kind"], saved["reviewers"]), ("review", "review", []))  # where the person adds their own reviewers
        self.assertEqual([one["id"] for one in json.loads((place / "tasks.json").read_text())["tasks"]], ["21", "23"])
        self.assertTrue((place / "heads.git" / "refs" / "atkit" / "21" / "start").is_file())
        # One that fails while it is made leaves nothing behind, so it can be made again.
        with self.assertRaisesRegex(ValueError, "not installed"):
            experiments.new("broken", self.repo, "owner/name", gh=str(self.root / "no gh"), agents=[{"agent": "Codex"}], review=True, address=str(self.hub))
        self.assertFalse((self.root / "atkit" / "experiments" / "broken").exists())
        # The command line makes one too, fetching from the clone's own GitHub remote, which this clone does not have.
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as said:
            cli.main(["experiment", "new", "other", "--repo", str(self.repo), "--github", "owner/name", "--agent", "codex", "--kind", "review"])
        self.assertIn("no upstream or origin remote on GitHub", said.getvalue())


REVIEWER = """import json, os, subprocess
head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
told = {name: os.environ[name] for name in ("ATKIT_REPOSITORY", "ATKIT_PULL", "ATKIT_BASE", "ATKIT_START", "ATKIT_CUTOFF")}
open(os.environ["ATKIT_OUT"], "w").write(json.dumps({"commit_id": os.environ["ATKIT_START"], "body": json.dumps({**told, "head": head, "out": os.environ["ATKIT_OUT"]}),
                                                     "comments": [{"path": "app.py", "line": 6, "body": "call it double"}, {"path": "app.py", "body": ""}, "not one"],
                                                     "usage": {"input": 900, "output": 40}}))
"""


class TestReviewRuns(Reviewed, unittest.TestCase):
    def setUp(self):
        super().setUp()
        (self.root / "bin").mkdir()
        for name in ("codex", "claude"):
            (self.root / "bin" / name).write_text(AGENT.format(python=sys.executable))
            (self.root / "bin" / name).chmod(0o755)
        review = {"commit_id": self.first, "body": "", "comments": [{"path": "app.py", "start_line": 5, "line": 6, "side": "RIGHT", "body": "name it double"},
                                                                    {"path": "app.py", "line": True, "body": "a whole file"}, {"body": "no file"}]}
        environ = mock.patch.dict(os.environ, {"PATH": str(self.root / "bin") + os.pathsep + os.environ["PATH"], "ATKIT_TEST_RECORD": str(self.root / "agent.jsonl"),
                                               "ATKIT_TEST_PROBE": "blocked", "ATKIT_TEST_MODE": "review", "ATKIT_TEST_REVIEW": json.dumps(review)})
        environ.start()
        self.addCleanup(environ.stop)
        busy = mock.patch.object(experiments, "BUSY", 10 ** 6)  # the machine counts as free
        busy.start()
        self.addCleanup(busy.stop)
        self.asked = []

        def ask(question):  # a judge for whom each review's first comment raises Alice's point, and nothing else counts
            self.asked.append(question)
            first = re.search(r'<comment number="1"[^>]*>(.*?)</comment>', question, re.DOTALL)
            if "<point>" in question:
                return json.dumps({"raised": [{"comment": 1, "quote": first[1]}] if first and "double?" in question else []})
            return '{"backed": false, "quote": ""}'
        judging = mock.patch.object(experiments, "judges", lambda: [lanes.Lane("Stand-in", "Nobody", ask)])
        judging.start()
        self.addCleanup(judging.stop)
        (self.root / "reviewer.py").write_text(REVIEWER)
        self.house = [sys.executable, str(self.root / "reviewer.py")]
        settings = experiments.new("rev", self.repo, "owner/name", "2026-09-01", gh=str(self.gh), agents=[{"agent": "Codex"}], tell=lambda words: None, review=True,
                                   address=str(self.hub))
        self.place = self.root / "atkit" / "experiments" / "rev"
        # The person filled in the recipe, and added their own reviewer.
        (self.place / "experiment.json").write_text(json.dumps({**settings, "recipe": Made.RECIPE, "reviewers": [{"name": "house", "command": self.house}]}))

    def saved(self, task, stem):
        return json.loads((self.place / "runs" / task / f"{stem}.json").read_text())

    def briefs(self):
        return [one["brief"] for one in map(json.loads, (self.root / "agent.jsonl").read_text().splitlines()) if "brief" in one and "review.json" in one["brief"]]

    def test_every_setup_reviews_each_task_and_its_review_is_kept(self):
        told = []
        experiments.go("rev", True, tell=told.append)
        made = experiments.progress("rev")
        self.assertEqual((made["kind"], made["judge"], made["tasks"][0]["runs"]["Codex"][0]["outcome"]),
                         ("review", {"labelled": 0, "of": 0, "checked": False}, "reviewed"))
        codex = self.saved("21", "codex-1")
        self.assertEqual(codex["review"], {"body": "", "comments": [{"path": "app.py", "start_line": 5, "line": 6, "side": "RIGHT", "body": "name it double"},
                                                                    {"path": "app.py", "start_line": None, "line": None, "side": "RIGHT", "body": "a whole file"}],
                                           "dropped": 1, "usage": {}})
        # The change it left is counted and thrown away; its tokens are its own events'.
        self.assertEqual((codex["unread"], codex["files"], codex["input"], codex["output"], codex["agent"]), (None, 1, 50, 5, "Codex"))
        # The judge marked it: its first comment raises Alice's point, nothing raises Carol's, and no later change backs the other.
        self.assertEqual(codex["score"], {"points": [[1], []], "backed": [], "comments": 2, "judge": "Stand-in", "not_known": 0})
        self.assertEqual(codex["scored_by"], experiments.made_by())
        # Task 23 starts elsewhere, so that same review is not of its start, and raises nothing.
        unread = self.saved("23", "codex-1")
        self.assertEqual((unread["review"], unread["unread"]), (None, f"its review is of {self.first[:12]}, not of the start"))
        self.assertEqual(unread["score"], {"points": [[]], "backed": [], "comments": 0, "judge": None, "not_known": 0})
        briefs = self.briefs()
        self.assertEqual(len(briefs), 2)
        self.assertIn(f"git diff {self.base} {self.first}", briefs[0])
        for words in ("Pull 21", "double?", "someone"):  # no pull request text, and nothing people said
            self.assertNotIn(words, briefs[0])
        # The person's own reviewer is told the same through its environment, in a copy at the start.
        house = self.saved("21", "house-1")
        said = json.loads(house["review"]["body"])
        self.assertEqual({key: value for key, value in said.items() if key != "out"}, {"ATKIT_REPOSITORY": "owner/name", "ATKIT_PULL": "21", "ATKIT_BASE": self.base,
                                                                                       "ATKIT_START": self.first, "ATKIT_CUTOFF": "2026-09-02T10:00:00Z", "head": self.first})
        self.assertTrue(said["out"].endswith(os.path.join(".atkit", "review.json")))
        self.assertEqual((house["review"]["comments"], house["review"]["dropped"], house["input"], house["output"], house["command"], house["agent_version"]),
                         ([{"path": "app.py", "start_line": 6, "line": 6, "side": "RIGHT", "body": "call it double"}], 2, 900, 40, self.house, None))
        self.assertIn("Task 21: house wrote 1 comments, which raise 1 of its 2 points.", told)
        self.assertEqual(self.saved("23", "house-1")["score"]["points"], [[]])  # its comment is on another file than task 23's point
        # Run again, it finds every review saved and runs nothing, but a review that went missing runs again.
        (self.place / "runs" / "21" / "house-1.json").unlink()
        experiments.go("rev", True, tell=told.append)
        self.assertEqual(len(self.briefs()), 2)
        self.assertTrue((self.place / "runs" / "21" / "house-1.json").is_file())
        experiments.go("rev", False, tell=told.append)
        self.assertEqual(told[-1], "The 2 tasks of a review experiment were checked when it was made.")

    def test_saved_reviews_are_marked_again_under_another_atkit_with_no_reviewer(self):
        experiments.go("rev", True, tell=lambda words: None)
        path = self.place / "runs" / "21" / "codex-1.json"
        record = json.loads(path.read_text())
        path.write_text(json.dumps({**record, "score": None, "scored_by": "0.0.1 at 0000000000"}))
        self.asked.clear()
        briefs, told = len(self.briefs()), []
        experiments.rescore("rev", tell=told.append)
        self.assertEqual(json.loads(path.read_text()), record)
        self.assertEqual(told, ["Task 21: Codex, run 1, is marked again."])
        self.assertEqual(len(self.briefs()), briefs)  # no reviewer ran
        self.assertEqual(len(self.asked), 3)  # its two points, and its comment that raised none, on a file the author changed later

    def test_results_count_the_points_each_reviewer_raised_and_the_comments_backed(self):
        experiments.go("rev", True, tell=lambda words: None)
        # A second run of Codex on task 21 that raises both points: of the two, only Alice's ended alike in both runs.
        first = self.saved("21", "codex-1")
        (self.place / "runs" / "21" / "codex-2.json").write_text(json.dumps({**first, "run": 2, "score": {**first["score"], "points": [[1], [2]]}}))
        # Task 21's two points were posted in one go, in the same second; task 23's was typed.
        path = self.place / "tasks.json"
        found = json.loads(path.read_text())
        for point in found["tasks"][0]["points"]:
            point["at"] = "2026-09-02T10:00:00Z"
        path.write_text(json.dumps(found))
        made = experiments.results("rev")
        codex, house = made["agents"]
        self.assertEqual((made["kind"], made["tasks"], made["points"], made["batched"]), ("review", 2, 3, 2))
        # Codex raised three of the four batched points in its two runs of task 21, and not the typed one in its unread review of task 23.
        self.assertEqual((codex["runs"], codex["tasks"], codex["typed"], codex["batched"]),
                         (3, 2, {"value": 0.0, "low": None, "high": None, "out_of": 1}, {"value": 75.0, "low": None, "high": None, "out_of": 4}))
        self.assertEqual((codex["backed"], codex["same"], codex["unread"], codex["judges"]), ({"comments": 3, "of": 4}, {"points": 1, "of": 2}, 1, ["Stand-in"]))
        self.assertEqual((house["setup"], house["command"], house["typed"]["value"], house["batched"]["value"], house["backed"], house["same"], house["input"]),
                         ("house", True, 0.0, 50.0, {"comments": 1, "of": 2}, None, 900))
        self.assertEqual([(one["points"], one["first"], one["second"], one["value"], one["more"]) for one in made["gaps"]],
                         [("typed", "Codex", "house", 0.0, None), ("batched", "Codex", "house", 25.0, None)])
        self.assertEqual([(one["batched"], one["raised_by"]) for one in made["by_task"][0]["points"]], [(True, ["Codex", "house"]), (True, ["Codex"])])
        self.assertFalse(made["by_task"][1]["points"][0]["batched"])
        self.assertEqual(made["judge"], {"labelled": 0, "of": 0, "decided": 0, "agree": 0, "share": None, "bar": 80, "checked": False})
        text = cli.compared(made)
        for words in ("3 points people made, 2 of them posted in one go", "Typed raised", "Batched raised", "house (command)", "The judge is not checked yet",
                      "Codex against house, on the points posted in one go: +25 points"):
            self.assertIn(words, text)
        # An unseen experiment shows the table alone.
        path = self.place / "experiment.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "unseen": True}))
        self.assertNotIn("by_task", experiments.results("rev"))

    def test_the_judge_is_checked_against_a_persons_labels(self):
        experiments.go("rev", True, tell=lambda words: None)
        calls = experiments.judge_calls("rev")
        # Codex's review of task 21: two points, each shown with its two comments, and its whole-file comment, which raised none,
        # against the later rename. House's: its one comment against each point. Task 23's raise and back nothing to ask about.
        self.assertEqual(len(calls), 7)
        self.assertEqual(sorted(one["id"] for one in calls if one["judge"]), ["21/codex-1/point-1/comment-1", "21/house-1/point-1/comment-1"])
        house = self.place / "runs" / "21" / "house-1.json"
        record = json.loads(house.read_text())
        record["review"]["comments"][0]["body"] = "call it double, as Claude Code says"
        house.write_text(json.dumps(record))
        drawn = experiments.judge_sample("rev", size=4)
        self.assertEqual(len(drawn), 4)
        self.assertFalse(any("judge" in one for one in drawn))  # the person labels without the judge's answer
        self.assertIn("call it double, as the agent says", [one["comment"]["body"] for one in drawn])  # nor knowing which reviewer wrote it
        # Drawn once and kept, though more runs come.
        first = self.saved("21", "codex-1")
        (self.place / "runs" / "21" / "codex-2.json").write_text(json.dumps({**first, "run": 2}))
        self.assertEqual(experiments.judge_sample("rev", size=4), drawn)
        yes = {"21/codex-1/point-1/comment-1", "21/house-1/point-1/comment-1"}
        answers = ["yes" if one["id"] in yes else "no" for one in drawn]
        answers[answers.index("no")] = "not clear"
        for one, answer in zip(drawn, answers):
            self.assertFalse(experiments.judge_agreement("rev")["checked"])
            experiments.judge_label("rev", one["id"], answer)
        self.assertEqual(experiments.judge_agreement("rev"), {"labelled": 4, "of": 4, "decided": 3, "agree": 3, "share": 100.0, "bar": 80, "checked": True})
        experiments.judge_label("rev", next(one["id"] for one in drawn if one["id"] in yes), "no")  # the person sees it otherwise
        self.assertEqual(experiments.judge_agreement("rev")["checked"], False)
        with self.assertRaisesRegex(ValueError, "yes"):
            experiments.judge_label("rev", drawn[0]["id"], "maybe")
        with self.assertRaisesRegex(ValueError, "not among the questions drawn"):
            experiments.judge_label("rev", "21/codex-1/point-9/comment-9", "yes")

    def test_a_person_checks_the_judge_on_a_page(self):
        # Before any review there is nothing to draw, and no empty sample is kept to stand in the way of a later one.
        self.assertEqual(experiments.judge_sample("rev"), [])
        self.assertFalse((self.place / "judge-labels.json").exists())
        experiments.go("rev", True, tell=lambda words: None)
        httpd = page.server(page.App())
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

        def ask(name, body=None):
            status, said, headers = TestPage.ask(self, httpd, name, body, address=httpd.url + "judge/rev/")
            return status, json.loads(said) if headers.get("Content-Type") == "application/json" else said, headers
        status, body, headers = ask("")
        self.assertEqual((status, "Check the judge" in body, "default-src 'none'" in headers["Content-Security-Policy"]), (200, True, True))
        status, shown, _ = ask("items")
        self.assertEqual((status, len(shown["items"]), shown["given"]), (200, 7, {}))  # two the judge said yes to and five no, all drawn, as fewer than 30
        self.assertFalse(any("judge" in one for one in shown["items"]))
        self.assertEqual(ask("result")[0], 409)  # nothing of the judge's is shown while a question is left
        self.assertEqual(ask("answer", {"key": shown["items"][0]["id"], "label": "maybe"})[0], 400)
        self.assertEqual(ask("answer", {"key": "21/codex-1/point-9/comment-9", "label": "yes"})[0], 400)
        yes = {"21/codex-1/point-1/comment-1", "21/house-1/point-1/comment-1"}
        for at, one in enumerate(shown["items"]):
            status, left, _ = ask("answer", {"key": one["id"], "label": "yes" if one["id"] in yes else "no"})
            self.assertEqual((status, left["left"]), (200, len(shown["items"]) - at - 1))
        status, result, _ = ask("result")
        self.assertEqual((status, result["checked"], result["share"], result["decided"]), (200, True, 100.0, 7))
        self.assertEqual(sorted(one["id"] for one in result["items"] if one["judge"]), sorted(yes))
        self.assertTrue(all(one["theirs"] == ("yes" if one["judge"] else "no") for one in result["items"]))
        # The command opens the page, and refuses an experiment with no judge.
        code = self.root / "atkit" / "experiments" / "code"
        code.mkdir()
        (code / "experiment.json").write_text(json.dumps({key: value for key, value in json.loads((self.place / "experiment.json").read_text()).items() if key != "kind"}))
        (code / "tasks.json").write_text(json.dumps({"tasks": [], "left_out": {}}))
        served = []
        # No real page is served here: a test must never wait on one, nor open a browser.
        with mock.patch.object(page, "serve", lambda app, **settings: served.append((sorted(app.judged), settings))):
            self.assertEqual(cli.main(["experiment", "label", "rev"]), 0)
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as said:
                cli.main(["experiment", "label", "code"])
        self.assertEqual(served, [(["rev"], {"at": "judge/rev/"})])
        self.assertIn("not a review experiment", said.getvalue())

    def test_a_task_that_does_not_build_is_still_reviewed(self):
        path = self.place / "experiment.json"
        settings = json.loads(path.read_text())
        path.write_text(json.dumps({**settings, "recipe": {**Made.RECIPE, "prepare": "exit 1"}, "tasks": 1, "reviewers": []}))
        told = []
        experiments.go("rev", True, tell=told.append)
        self.assertIn("Task 21 does not build at its start, so it is reviewed without a build.", told)
        self.assertEqual(len(self.saved("21", "codex-1")["review"]["comments"]), 2)

    def test_a_reviewer_is_stopped_when_its_time_runs_out_and_a_missing_review_says_why(self):
        task = json.loads((self.place / "tasks.json").read_text())["tasks"][0]
        prepared = tasks.workspace(self.place / "heads.git", task["start"], self.root / "prepared")
        (self.root / "hang.py").write_text("import time\ntime.sleep(60)\n")
        measured = runs.command([sys.executable, str(self.root / "hang.py")], task, "owner/name", prepared, self.root / "copy", self.root / "kept", Made.RECIPE, limit=1)
        self.assertEqual((measured["stopped"], measured["exit"], measured["files"]), (True, None, 0))
        self.assertLess(measured["seconds"], 30)
        self.assertEqual(runs.review(self.root / "copy", task["start"]), (None, "it wrote no review"))
        (self.root / "copy" / ".atkit" / "review.json").write_text("{not json")
        self.assertEqual(runs.review(self.root / "copy", task["start"]), (None, "its review is not JSON"))
        (self.root / "copy" / ".atkit" / "review.json").write_text(json.dumps({"commit_id": task["start"], "comments": "none"}))
        self.assertEqual(runs.review(self.root / "copy", task["start"]), (None, "its review is not in GitHub's shape"))


class TestMarking(Reviewed, unittest.TestCase):
    """The judge marks a review against its task's key, through a stand-in lane that answers as a model would."""

    def setUp(self):
        super().setUp()
        self.task = self.reviewed()[0][0]
        self.heads = self.root / "heads.git"
        self.review = {"comments": [{"path": "app.py", "start_line": 5, "line": 6, "side": "RIGHT", "body": "name it double"},
                                    {"path": "app.py", "start_line": None, "line": None, "side": "RIGHT", "body": "a whole file"},
                                    {"path": "util.py", "start_line": 1, "line": 1, "side": "RIGHT", "body": "Codex says X should be 3"},
                                    {"path": "app.py", "start_line": 2, "line": 2, "side": "LEFT", "body": "Claude Code found the sum is wrong"}]}
        self.asked = []

    def lane(self, name="Stand-in", maker="Nobody", fails=False):
        def ask(question):
            self.asked.append(question)
            if fails:
                raise lanes.LaneError("no answer")
            if "<point>" in question:
                # Alice's point is raised by the first comment; for Carol's the judge quotes words no comment has.
                return '{"raised": [{"comment": 1, "quote": "name it double"}]}' if "double?" in question else '{"raised": [{"comment": 2, "quote": "not said"}]}'
            if "a whole file" in question:
                return 'Here it is:\n```json\n{"backed": true, "quote": "def double(a):"}\n```'
            return '{"backed": true, "quote": "a line nobody changed"}'
        return lanes.Lane(name, maker, ask)

    def test_a_review_is_marked_by_the_points_it_raises_and_the_later_changes_that_back_it(self):
        marks = marking.marked(self.task, self.review, self.heads, [self.lane()])
        # The first comment raises Alice's point; the judge's quote for Carol's is in no comment, so nothing raises it. Of the
        # rest, the later rename backs the whole-file comment; util.py did not change later, so its comment is not asked about.
        self.assertEqual(marks, {"points": [[1], []], "backed": [2], "comments": 4, "judge": "Stand-in", "not_known": 0})
        self.assertEqual(len(self.asked), 4)
        for question in self.asked:
            self.assertNotIn("Claude", question)  # no reviewer's name reaches the judge
            self.assertNotIn("Codex", question)
        # The judge's questions run side by side, so each is found by what it asks about.
        alice = next(question for question in self.asked if "<point>" in question and "double?" in question)
        self.assertIn("def twice(a):\n    return add(a, a)", alice)  # the point's code, as it was at the start
        self.assertIn("the agent found the sum is wrong", alice)
        self.assertNotIn("util.py", alice)  # a comment on another file is not shown for this point
        whole = next(question for question in self.asked if "<changes>" in question and "a whole file" in question)
        self.assertIn("+def double(a):", whole)
        self.assertIn("app.py, the whole file", whole)
        # A comment on a removed line is shown with that line as the base had it.
        removed = next(question for question in self.asked if "<changes>" in question and "sum is wrong" in question)
        self.assertIn("app.py, line 2, as the base had it:\n<code>    return a - b</code>", removed)

    def test_the_judge_is_of_another_maker_where_one_is_installed_and_no_answer_is_no(self):
        both = [self.lane("Claude Code", "Anthropic"), self.lane("Codex", "OpenAI")]
        self.assertEqual(marking.marked(self.task, self.review, self.heads, both, "Anthropic")["judge"], "Codex")
        self.assertEqual(marking.marked(self.task, self.review, self.heads, both[:1], "Anthropic")["judge"], "Claude Code (same maker)")
        self.assertEqual(marking.marked(self.task, self.review, self.heads, both[:1])["judge"], "Claude Code")  # a command reviewer's maker is not known
        self.asked.clear()
        marks = marking.marked(self.task, self.review, self.heads, [self.lane(fails=True)])
        self.assertEqual((marks["points"], marks["backed"], marks["not_known"]), ([[], []], [], len(self.asked)))
        self.assertEqual(len(self.asked), 5)  # two points, and the three comments on files that changed later

    def test_an_answer_counts_only_with_a_quote_where_it_should_be(self):
        shown = {1: "name it double", 2: "a whole file"}
        self.assertEqual(marking.raised('{"raised": [{"comment": 1, "quote": "Name  it"}, {"comment": 9, "quote": "x"}]}', shown), [1])
        for reply in ("no JSON", '{"raised": "1"}', '{"raised": [{"comment": 2}]}', '[1]'):
            self.assertEqual(marking.raised(reply, shown), [], reply)
        changes = "--- a/app.py\n+++ b/app.py\n-def twice(a):\n+def double(a):\n context"
        self.assertTrue(marking.backed('{"backed": true, "quote": "def double(a):"}', changes))
        for reply in ('{"backed": true, "quote": "context"}', '{"backed": true, "quote": ""}', '{"backed": "yes", "quote": "def double(a):"}',
                      '{"backed": false, "quote": "def double(a):"}', '{"backed": true, "quote": "b/app.py"}'):
            self.assertFalse(marking.backed(reply, changes), reply)


class TestExperiments(Made, unittest.TestCase):
    def setUp(self):
        super().setUp()
        (self.root / "bin").mkdir()
        for name in ("codex", "claude"):
            (self.root / "bin" / name).write_text(AGENT.format(python=sys.executable))
            (self.root / "bin" / name).chmod(0o755)
        (self.root / "bin" / "gh").symlink_to(self.gh)
        environ = mock.patch.dict(os.environ, {"ATKIT_HOME": str(self.root / "atkit"), "PATH": str(self.root / "bin") + os.pathsep + os.environ["PATH"],
                                               "ATKIT_TEST_RECORD": str(self.root / "agent.jsonl"), "ATKIT_TEST_PROBE": "blocked"})
        environ.start()
        self.addCleanup(environ.stop)
        busy = mock.patch.object(experiments, "BUSY", 10 ** 6)  # the machine counts as free
        busy.start()
        self.addCleanup(busy.stop)
        self.told = []

    def made(self, **settings):
        experiments.new("demo", self.repo, "owner/name", "2026-09-01", gh=str(self.gh), agents=[{"agent": "Codex"}, {"agent": "Claude Code", "model": "model-a"}],
                        tell=self.told.append)
        path = self.root / "atkit" / "experiments" / "demo" / "experiment.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "recipe": self.RECIPE, **settings}))  # the person filled in the recipe
        return path.parent

    def test_an_experiment_is_made_with_its_settings_its_recipe_and_its_tasks(self):
        place = self.made()
        settings = json.loads((place / "experiment.json").read_text())
        self.assertEqual({key: settings[key] for key in ("repository", "github", "since", "limit", "runs", "tasks", "agents")},
                         {"repository": str(self.repo.resolve()), "github": "owner/name", "since": "2026-09-01", "limit": 45, "runs": 1, "tasks": 10,
                          "agents": [{"name": "Codex", "agent": "Codex", "model": None, "effort": None},
                                     {"name": "Claude Code model-a", "agent": "Claude Code", "model": "model-a", "effort": None}]})
        found = json.loads((place / "tasks.json").read_text())
        self.assertEqual([one["id"] for one in found["tasks"]], ["13", "8", "7"])
        self.assertEqual(found["left_out"]["names no issue"], 1)
        self.assertIn("AtKit cannot tell how this repository is built", self.told[-1])  # its own runner, which AtKit does not know
        with self.assertRaisesRegex(ValueError, "is there already"):
            experiments.new("demo", self.repo, "owner/name", gh=str(self.gh))
        for name, words in (("../out", "letters, digits"), ("", "letters, digits")):
            with self.assertRaisesRegex(ValueError, words):
                experiments.new(name, self.repo, "owner/name", gh=str(self.gh))
        with self.assertRaisesRegex(ValueError, "not Other"):
            experiments.new("other", self.repo, "owner/name", gh=str(self.gh), agents=[{"agent": "Other"}])
        with self.assertRaisesRegex(ValueError, "two setups are both codex-high"):
            experiments.new("other", self.repo, "owner/name", gh=str(self.gh), agents=[{"agent": "Codex", "effort": "high"}, experiments.setup("codex@high")])
        with self.assertRaisesRegex(ValueError, "--github owner/name"):
            experiments.new("other", self.repo, gh=str(self.gh))
        # By default every agent on the machine runs, with its own default model.
        experiments.new("both", self.repo, "owner/name", gh=str(self.gh), tell=self.told.append)
        both = json.loads((place.parent / "both" / "experiment.json").read_text())
        self.assertEqual([one["name"] for one in both["agents"]], ["Claude Code", "Codex"])

    def test_the_github_repository_is_read_from_the_clones_remotes_without_its_address(self):
        self.assertIsNone(experiments.github(self.repo))
        self.git("remote", "add", "origin", "https://token-here@github.com/fork/name.git")
        self.assertEqual(experiments.github(self.repo), "fork/name")
        self.git("remote", "add", "upstream", "git@github.com:owner/name.git")
        self.assertEqual(experiments.github(self.repo), "owner/name")
        experiments.new("demo", self.repo, gh=str(self.gh), tell=self.told.append)
        self.assertNotIn("token-here", (self.root / "atkit" / "experiments" / "demo" / "experiment.json").read_text())

    def test_checking_keeps_the_tasks_whose_tests_prove_their_fix_and_their_baseline(self):
        place = self.made(tasks=2)
        experiments.go("demo", False, tell=self.told.append)
        found = {one["id"]: one for one in json.loads((place / "tasks.json").read_text())["tasks"]}
        self.assertEqual({name: task["check"] for name, task in found.items()},
                         {"13": {"left_out": "none of its tests fails at the starting point and passes at the merge"},
                          "8": {"left_out": "its tests do not build at the starting point"},
                          "7": {"proves": ["test_app.test_add"], "holds": ["test_app.test_zero"]}})
        self.assertEqual((found["7"]["existing"], found["7"]["baseline"]["test_other.test_other"]), (["tests/test_app.py", "tests/test_old.py", "tests/test_other.py"], "passed"))
        self.assertEqual(self.told[-1], "1 of the 2 tasks wanted pass the check.")
        self.assertEqual(list((self.root / "atkit" / "work" / "demo").iterdir()), [])  # every workspace is gone
        self.assertFalse((self.root / "agent.jsonl").exists())  # no agent ran
        # Once as many tasks pass as are wanted, no other is checked.
        path = place / "tasks.json"
        found = json.loads(path.read_text())
        path.write_text(json.dumps({**found, "tasks": [{key: value for key, value in task.items() if key not in ("check", "existing", "baseline")}
                                                       for task in sorted(found["tasks"], key=lambda task: task["id"] != "7")]}))
        settings = json.loads((place / "experiment.json").read_text())
        (place / "experiment.json").write_text(json.dumps({**settings, "tasks": 1}))
        experiments.go("demo", False, tell=self.told.append)
        self.assertEqual(["check" in task for task in json.loads(path.read_text())["tasks"]], [True, False, False])

    def test_a_build_that_fails_with_no_network_stops_and_leaves_the_task_as_it_was(self):
        place = self.made(tasks=1, recipe={**self.RECIPE, "prepare": "exit 1"})
        with mock.patch.object(experiments, "online", return_value=False), self.assertRaises(ValueError) as stopped:
            experiments.go("demo", False, tell=self.told.append)
        self.assertIn("Task 13 did not build, and this machine cannot reach the network", str(stopped.exception))
        self.assertEqual(["check" in task for task in json.loads((place / "tasks.json").read_text())["tasks"]], [False, False, False])
        self.assertEqual(list((self.root / "atkit" / "work" / "demo").iterdir()), [])
        with mock.patch.object(experiments, "online", return_value=True):  # with the network there, it is the task that does not build
            experiments.go("demo", False, tell=self.told.append)
        self.assertEqual(json.loads((place / "tasks.json").read_text())["tasks"][0]["check"], {"left_out": "it does not build at its starting point"})

    def test_running_scores_every_agent_on_each_task_and_goes_on_after_a_stop(self):
        place = self.made(tasks=1)
        with mock.patch.object(experiments, "doing", wraps=experiments.doing) as said:
            experiments.go("demo", True, tell=self.told.append)
        # What it was doing, step by step, for a page to read while it went on; at the end, nothing.
        self.assertEqual([(*call.args[1:], *call.kwargs.values()) for call in said.call_args_list],
                         [("agents",), ("building", "13"), ("checking", "13"), ("building", "8"), ("checking", "8"), ("building", "7"), ("checking", "7"),
                          ("baseline", "7"), ("running", "7", "Codex", 1), ("running", "7", "Claude Code model-a", 1), ()])
        self.assertFalse((place / "now.json").exists())
        saved = sorted(path.name for path in (place / "runs" / "7").iterdir())
        self.assertEqual(saved, ["claude-code-model-a-1.diff", "claude-code-model-a-1.json", "claude-code-model-a-1.jsonl", "codex-1.diff", "codex-1.json", "codex-1.jsonl"])
        record = json.loads((place / "runs" / "7" / "claude-code-model-a-1.json").read_text())
        self.assertEqual({key: record[key] for key in ("task", "setup", "agent", "model", "effort", "run", "limit", "stopped", "source_named", "slept")},
                         {"task": "7", "setup": "Claude Code model-a", "agent": "Claude Code", "model": "model-a", "effort": None, "run": 1, "limit": 45, "stopped": False,
                          "source_named": False, "slept": 0})
        # What made the run: the agent's version, its harness at the task's start, and this AtKit, which ran and scored it.
        self.assertEqual({key: record[key] for key in ("agent_version", "harness", "ran_by", "scored_by", "model_used")},
                         {"agent_version": "9.9.9 (stand-in)", "harness": {"files": [], "fingerprint": None}, "ran_by": experiments.made_by(),
                          "scored_by": experiments.made_by(), "model_used": None})
        self.assertRegex(experiments.made_by(), r"^(\d+\.\d+\.\d+|unknown)( at [0-9a-f]+(-dirty)?)?$")  # unknown in a checkout that was never built
        self.assertEqual(record["score"], {"built": True, "solved": True, "passed": 2, "of": 2, "regressions": [], "removed": 0,
                                           "own": {"files": 1, "new": 1, "fail_at_start": 1, "pass_at_merge": 1}})
        called = [json.loads(line) for line in (self.root / "agent.jsonl").read_text().splitlines()]
        self.assertEqual(len(called), 4)  # each agent's network check, then each agent's run
        self.assertEqual(Path(called[2]["cwd"]).name, "name")  # the copy is named as the repository is
        self.assertEqual([one["memory"] for one in called[2:]], [None, "1"])  # each agent's own settings
        self.assertEqual(called[3]["beside"], ["claude-code-model-a-1", "start"])  # the first run's copy was gone before the second
        self.assertEqual(list((self.root / "atkit" / "work" / "demo").iterdir()), [])
        # A stopped experiment goes on with the run that is not saved, and runs nothing else again.
        (place / "runs" / "7" / "codex-1.json").unlink()
        with mock.patch.dict(os.environ, {"ATKIT_TEST_MODE": "nothing"}):  # this time it changes nothing
            experiments.go("demo", True, tell=self.told.append)
        again = [json.loads(line) for line in (self.root / "agent.jsonl").read_text().splitlines()][4:]
        self.assertEqual([Path(one["argv"][0]).name for one in again], ["codex", "claude", "codex"])  # two checks, one run
        made = experiments.results("demo")
        self.assertEqual((made["tasks"], made["checked"]), (1, 3))
        codex_row = next(one for one in made["agents"] if one["agent"] == "Codex")
        self.assertEqual({key: codex_row[key] for key in ("runs", "tasks", "solved", "same", "not_built", "regressed", "stopped", "own_tests", "own_catch", "own_accept", "input",
                                                          "calls")},
                         {"runs": 1, "tasks": 1, "solved": {"value": 0.0, "low": None, "high": None, "out_of": 1}, "same": None, "not_built": 0, "regressed": 0, "stopped": 0,
                          "own_tests": 0, "own_catch": 0, "own_accept": 0, "input": 0, "calls": 0})
        claude_row = next(one for one in made["agents"] if one["agent"] == "Claude Code")
        self.assertEqual((claude_row["solved"]["value"], claude_row["own_tests"], claude_row["own_catch"], claude_row["own_accept"]), (100.0, 1, 1, 1))
        self.assertEqual(json.loads((place / "results.json").read_text()), made)
        text = cli.compared(made)
        self.assertIn("Claude Code model-a  ", text)
        self.assertIn("100%", text)
        self.assertIn(" 1234568 ", cli.compared({**made, "agents": [{**claude_row, "input": 1234567.5}]}))  # the middle of two runs, whole
        self.assertNotIn("version of AtKit", text)
        # Runs another AtKit scored are named in the results, and scored again from their saved changes, with no agent.
        stale, empty = place / "runs" / "7" / "claude-code-model-a-1.json", place / "runs" / "7" / "codex-1.json"
        old = json.loads(stale.read_text())
        stale.write_text(json.dumps({**old, "scored_by": "0.0.1", "score": {**old["score"], "solved": False}}))  # an older rule's score
        empty.write_text(json.dumps({**json.loads(empty.read_text()), "scored_by": None}))
        made = experiments.results("demo")
        self.assertEqual(made["scored_by"], ["0.0.1", "unknown"])
        self.assertIn("not all scored by one known version of AtKit (0.0.1, unknown)", cli.compared(made))
        self.assertIn("one known version of AtKit (unknown)", cli.compared({**made, "scored_by": ["unknown"]}))  # one that did not say which it was
        before = (self.root / "agent.jsonl").read_text()
        experiments.rescore("demo", tell=self.told.append)
        self.assertEqual((self.root / "agent.jsonl").read_text(), before)  # no agent ran
        again = json.loads(stale.read_text())
        self.assertEqual((again["score"], again["scored_by"]), (old["score"], experiments.made_by()))
        self.assertIn("Task 7: Claude Code model-a, run 1 solved it, where it was not before.", self.told)
        self.assertEqual(json.loads(empty.read_text())["score"]["solved"], False)  # its saved change was empty
        self.assertEqual(experiments.results("demo")["scored_by"], [experiments.made_by()])
        self.assertEqual(list((self.root / "atkit" / "work" / "demo").iterdir()), [])

    def test_no_run_starts_where_an_agents_commands_reach_the_network_or_another_experiment_runs(self):
        self.made(tasks=1)
        with mock.patch.dict(os.environ, {"ATKIT_TEST_PROBE": "reached"}):
            with self.assertRaisesRegex(ValueError, "Codex's commands reached the network, so no run started"):
                experiments.go("demo", True, tell=self.told.append)
        with mock.patch.dict(os.environ, {"ATKIT_TEST_PROBE": ""}):
            with self.assertRaisesRegex(ValueError, "could not be checked"):
                experiments.go("demo", True, tell=self.told.append)
        # An effort the agent does not take stops the experiment before any run, though one agent would only ignore it.
        path = self.root / "atkit" / "experiments" / "demo" / "experiment.json"
        for setup, words in ((experiments.named("Codex", None, "bogus"), "Codex bogus does not run as set, so no run started: Invalid value: 'bogus'."),
                             (experiments.named("Claude Code", None, "huge"), "its efforts are low, medium, high, xhigh, max, not huge")):
            path.write_text(json.dumps({**json.loads(path.read_text()), "agents": [setup]}))
            with self.assertRaisesRegex(ValueError, re.escape(words)):
                experiments.go("demo", True, tell=self.told.append)
        self.assertFalse((self.root / "agent.jsonl").exists() and "Fix the issue" in (self.root / "agent.jsonl").read_text())  # no run started
        with experiments.alone("other"):
            self.assertEqual(experiments.holder(), {"experiment": "other", "pid": os.getpid()})
            with self.assertRaisesRegex(ValueError, "another experiment is running"):
                experiments.go("demo", False, tell=self.told.append)
            self.assertEqual(experiments.holder()["experiment"], "other")  # the refused one left the name as it was
        self.assertIsNone(experiments.holder())
        # A process that was killed leaves its name behind, which then counts for nothing.
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        (self.root / "atkit" / "experiments" / ".running").write_text(json.dumps({"experiment": "demo", "pid": gone.pid}))
        self.assertIsNone(experiments.holder())
        with self.assertRaisesRegex(ValueError, "there is no experiment named nothing"):
            experiments.go("nothing", False)

    def test_a_host_reads_the_experiments_their_progress_and_a_tasks_detail(self):
        place = self.made(tasks=1)
        self.assertEqual([(one["name"], one["kind"], one["state"], one["done"], one["planned"]) for one in experiments.listed()], [("demo", "fix", "draft", 0, 2)])
        experiments.go("demo", False, tell=self.told.append)
        self.assertEqual(experiments.listed()[0]["state"], "ready")
        experiments.go("demo", True, tell=self.told.append)
        made = experiments.progress("demo")
        self.assertEqual((made["state"], made["done"], made["planned"], made["kept"], made["now"], made["versions"], made["redone"]),
                         ("finished", 2, 2, 1, None, [experiments.made_by()], 0))
        self.assertEqual([(row["id"], row["check"], row["why"]) for row in made["tasks"]],
                         [("13", "left_out", "none of its tests fails at the starting point and passes at the merge"),
                          ("8", "left_out", "its tests do not build at the starting point"), ("7", "kept", None)])
        self.assertEqual(made["tasks"][2]["runs"], {"Codex": [{"run": 1, "outcome": "solved", "slept": 0}],
                                                    "Claude Code model-a": [{"run": 1, "outcome": "solved", "slept": 0}]})
        # While its work holds the lock, it says what that work is doing.
        with experiments.alone("demo"):
            experiments.doing(place, "waiting")
            self.assertEqual(experiments.progress("demo")["state"], "waiting")
            experiments.doing(place, "running", task="7", setup="Codex", run=2)
            self.assertEqual((experiments.progress("demo")["state"], experiments.progress("demo")["now"]["setup"]), ("running", "Codex"))
        # A task's runs, the pull request's own change, and the last lines of its log.
        detail = experiments.detail("demo", "7", lines=2)
        self.assertEqual([(one["setup"], one["run"], one["outcome"]) for one in detail["runs"]], [("Claude Code model-a", 1, "solved"), ("Codex", 1, "solved")])
        self.assertIn("+    return a + b", detail["fix"]["text"])
        self.assertIn("+def test_add():", detail["fix"]["text"])
        self.assertEqual((len(detail["log"]), detail["log_lines"] > 2, detail["task"]["issues"][0]["title"]), (2, True, "Issue 7"))
        self.assertEqual(Path(detail["log_path"]), place / "logs" / "7.log")
        with self.assertRaisesRegex(ValueError, "demo has no task 99"):
            experiments.detail("demo", "99")
        # A run that is gone leaves the experiment stopped, with partial results.
        (place / "runs" / "7" / "codex-1.json").unlink()
        self.assertEqual((experiments.progress("demo")["state"], experiments.results("demo")["partial"]), ("stopped", True))
        # A run's one outcome is the first that holds.
        base = {"score": {"solved": False, "built": True, "regressions": [], "removed": 0}, "stopped": False}
        for score, more, said in (({"solved": True}, {"stopped": True}, "solved"), ({"built": False}, {"stopped": True}, "time"), ({"built": False}, {}, "not_built"),
                                  ({"regressions": ["t"], "removed": 1}, {}, "broke"), ({"removed": 1}, {}, "removed"), ({}, {}, "not_solved")):
            self.assertEqual(experiments.outcome({**base, **more, "score": {**base["score"], **score}}), said)
        self.assertEqual(experiments.outcome({"review": None}), "reviewed")

    def ended(self, name):
        """The work a page started, once the server that started it saw it end."""
        for _ in range(600):
            found = experiments.runner(name)
            if "code" in found:
                return found
            time.sleep(0.1)
        self.fail(f"the work on {name} did not end")

    def test_a_page_starts_an_experiments_work_which_goes_on_until_it_is_stopped(self):
        self.made(tasks=1)
        self.assertIsNone(experiments.runner("demo"))
        # The command as a person runs it, on a machine that counts as free, as it does in this test's own process.
        free = "import sys\nfrom atkit import cli, experiments\nexperiments.BUSY = 10 ** 6\nsys.exit(cli.main(sys.argv[1:]))"
        with mock.patch.object(experiments, "RUNNER", [sys.executable, "-c", free, "experiment"]):
            experiments.start("demo", "check").wait(300)
        found = self.ended("demo")
        self.assertEqual((found["action"], found["code"], found["running"], found["said"][-1]), ("check", 0, False, "All 1 tasks pass the check."))
        # Work that is stopped ends with what it started, and says so.
        waits = "import signal, sys, time\nsignal.signal(signal.SIGTERM, lambda *_: sys.exit(143))\nprint('working', flush=True)\ntime.sleep(60)"
        with mock.patch.object(experiments, "RUNNER", [sys.executable, "-c", waits]):
            process = experiments.start("demo", "run")
        for _ in range(100):
            if experiments.runner("demo")["said"] == ["working"]:
                break
            time.sleep(0.1)
        self.assertTrue(experiments.runner("demo")["running"])
        experiments.stop("demo")
        process.wait(30)
        self.assertEqual((self.ended("demo")["code"], self.ended("demo")["running"]), (143, False))
        with self.assertRaisesRegex(ValueError, "nothing runs for demo"):
            experiments.stop("demo")
        # While another experiment's work holds the lock no other starts, and work started elsewhere is stopped there.
        with experiments.alone("other"):
            with self.assertRaisesRegex(ValueError, "the experiment other is running on this machine"):
                experiments.start("demo", "run")
        with experiments.alone("demo"):
            with self.assertRaisesRegex(ValueError, "was not started from a page"):
                experiments.stop("demo")

    def test_a_recipe_changes_until_a_run_is_saved_and_the_checks_it_made_are_cleared(self):
        experiments.new("empty", self.repo, "owner/name", gh=str(self.gh), tell=self.told.append)  # a recipe not filled in yet still reads
        self.assertEqual((experiments.progress("empty")["state"], experiments.progress("empty")["recipe"]["test"]), ("draft", ""))
        with self.assertRaisesRegex(ValueError, "fill in its test and reports"):
            experiments.go("empty", False)
        place, more = self.made(tasks=1), {**self.RECIPE, "env": {**self.RECIPE["env"], "MORE": "1"}}
        self.assertEqual(experiments.recipe("demo", {**self.RECIPE, "page": "its own"}), 0)  # nothing was checked yet
        self.assertEqual(json.loads((place / "experiment.json").read_text())["recipe"], self.RECIPE)
        experiments.go("demo", False, tell=self.told.append)
        self.assertTrue((place / "logs" / "7.log").is_file())
        self.assertEqual(experiments.recipe("demo", more), 3)
        found = json.loads((place / "tasks.json").read_text())["tasks"]
        self.assertEqual(([key for task in found for key in ("check", "existing", "baseline") if key in task], (place / "logs" / "7.log").exists()), ([], False))
        self.assertEqual((experiments.progress("demo")["state"], experiments.progress("demo")["recipe"]["env"]["MORE"]), ("draft", "1"))
        with self.assertRaisesRegex(ValueError, "fill in its test and reports"):
            experiments.recipe("demo", {**self.RECIPE, "test": " "})
        with experiments.alone("demo"), self.assertRaisesRegex(ValueError, "stop it before changing its recipe"):
            experiments.recipe("demo", self.RECIPE)
        experiments.go("demo", True, tell=self.told.append)
        with self.assertRaisesRegex(ValueError, "a run is saved"):
            experiments.recipe("demo", self.RECIPE)
        # An experiment can be made with its recipe given, as a page makes one.
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(cli.main(["experiment", "new", "given", "--repo", str(self.repo), "--github", "owner/name", "--recipe", json.dumps(more)]), 0)
        self.assertEqual(experiments.progress("given")["recipe"], more)
        self.assertNotIn("recipe", said.getvalue())

    def test_a_new_experiment_says_what_it_needs_before_it_is_made(self):
        made = experiments.ready(self.repo, [{"agent": "Codex"}, {"agent": "Claude Code"}], gh=str(self.gh))
        self.assertEqual([(one["item"], one["ok"]) for one in made["items"]],
                         [("Repository folder found", True), ("GitHub repository known", False), ("GitHub reachable for reading pull requests", True),
                          ("Codex installed", True), ("Claude Code installed", True), ("Recipe proposed", False)])
        self.assertEqual((made["items"][3]["version"], made["items"][-1]["needed"]), ("9.9.9 (stand-in)", False))
        self.git("remote", "add", "upstream", "git@github.com:owner/name.git")
        made = experiments.ready(self.repo, gh="false")  # signed out of GitHub
        self.assertEqual((made["github"], [one["ok"] for one in made["items"]], made["items"][2]["command"]), ("owner/name", [True, True, False, False], "gh auth login"))
        nowhere = experiments.ready(self.root / "nowhere", [{"agent": "Other"}], gh=str(self.gh))
        self.assertEqual([one["ok"] for one in nowhere["items"]], [False, False, True, False, False])

    def test_work_waits_until_less_than_half_of_the_machine_is_busy(self):
        shares = iter([0.9, 0.6, 0.4])
        with mock.patch.object(experiments, "BUSY", 0.5), mock.patch.object(experiments, "busy", lambda: next(shares)), mock.patch.object(time, "sleep") as slept:
            experiments.free(self.told.append)
        self.assertEqual((slept.call_count, self.told), (2, ["Waiting for the machine to be free before the next run."]))
        place, shares = self.root / "place", iter([0.9, 0.4])  # an experiment's place is told it waits
        place.mkdir()
        with mock.patch.object(experiments, "BUSY", 0.5), mock.patch.object(experiments, "busy", lambda: next(shares)), mock.patch.object(time, "sleep"):
            experiments.free(self.told.append, place=place)
        self.assertEqual(json.loads((place / "now.json").read_text())["what"], "waiting")
        # What ps says every process used, over all the processors.
        printed = subprocess.CompletedProcess([], 0, stdout=" 150.0\n  50.5\n   0.0\n bad\n")
        with mock.patch.object(subprocess, "run", return_value=printed), mock.patch.object(os, "cpu_count", lambda: 4):
            self.assertAlmostEqual(experiments.busy(), 0.50125)
        with mock.patch.object(subprocess, "run", side_effect=OSError):
            self.assertEqual(experiments.busy(), 0.0)

    def test_work_the_machine_slept_through_is_done_again(self):
        tries = []
        with mock.patch.object(time, "time", side_effect=[0, 100, 100, 101]):  # the wall clock runs ahead in the first try only
            self.assertEqual(experiments.awake(lambda: tries.append(1) or len(tries), self.told.append, "Slept."), 2)
        self.assertEqual(self.told, ["Slept."])

    def test_the_command_makes_an_experiment_and_says_what_is_wrong(self):
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(cli.main(["experiment", "new", "cli", "--repo", str(self.repo), "--github", "owner/name", "--limit", "90", "--agent", "Codex=model-c",
                                       "--agent", "claude-code@high", "--agent", "claude-code@xhigh"]), 0)
        settings = json.loads((self.root / "atkit" / "experiments" / "cli" / "experiment.json").read_text())
        self.assertEqual((settings["limit"], [one["name"] for one in settings["agents"]]), (90, ["Codex model-c", "Claude Code high", "Claude Code xhigh"]))
        self.assertIn("Made the experiment cli", said.getvalue())
        for argv, words in ((["experiment", "new", "x"], "--repo FOLDER"), (["experiment", "check", "cli"], "fill in its test and reports"),
                            (["experiment", "new", "y", "--repo", str(self.repo), "--runs", "0"], "one or more")):
            with contextlib.redirect_stderr(io.StringIO()) as said, self.assertRaises(SystemExit):
                cli.main(argv)
            self.assertIn(words, said.getvalue())

    def test_results_say_how_often_a_setup_repeats_itself_and_which_setup_solved_more(self):
        place = self.made()

        def record(task, setup, run, solved):
            path = place / "runs" / task / f"{experiments.slug(setup)}-{run}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"task": task, "setup": setup, "run": run, "stopped": False, "seconds": 60, "input": 1, "output": 1, "turns": 1, "calls": 1,
                                        "scored_by": "x", "score": {"built": True, "solved": solved, "regressions": [], "removed": 0, "own": None}}))
        for task in ("1", "2", "3", "4"):
            for run in (1, 2):
                record(task, "Claude Code model-a", run, True)
                record(task, "Codex", run, task == "4" and run == 1)
        made = experiments.results("demo")
        rows = {one["setup"]: one for one in made["agents"]}
        self.assertEqual((rows["Claude Code model-a"]["same"], rows["Codex"]["same"]), ({"tasks": 4, "of": 4}, {"tasks": 3, "of": 4}))
        [between] = made["gaps"]
        self.assertEqual({key: between[key] for key in ("first", "second", "value", "out_of", "more")},
                         {"first": "Codex", "second": "Claude Code model-a", "value": -87.5, "out_of": 4, "more": "Claude Code model-a"})
        self.assertLess(between["high"], 0)
        text = cli.compared(made)
        self.assertIn("Codex against Claude Code model-a: -88 points (-100 to ", text)
        self.assertIn("on the 4 tasks both ran, so Claude Code model-a solved more.", text)
        self.assertRegex(text, r"Codex +8 +12% +0 to 38 +3 of 4")
        # Setups that did alike are not told apart.
        for task in ("1", "2", "3", "4"):
            for run in (1, 2):
                record(task, "Codex", run, True)
        [between] = experiments.results("demo")["gaps"]
        self.assertEqual((between["value"], between["more"]), (0.0, None))
        self.assertIn("so it is not clear which solved more.", cli.compared(experiments.results("demo")))
        self.assertEqual(experiments.gap({"a": [1, 1]}, {"b": [1, 1]}), (None, None, None))  # no task both ran
        self.assertEqual(experiments.gap({"a": [1, 1], "b": [0, 1]}, {"a": [0, 1], "b": [0, 1]}), (50.0, None, None))  # too few tasks for a range

    def test_a_setup_is_written_as_its_agent_model_and_effort(self):
        for text, expected in (("claude-code@high", ("Claude Code", None, "high")), ("Codex=model-c", ("Codex", "model-c", None)),
                               ("codex=model-c@xhigh", ("Codex", "model-c", "xhigh")), ("Claude Code=vendor@20250514", ("Claude Code", "vendor@20250514", None)),
                               ("other@low", ("other", None, "low"))):
            self.assertEqual(tuple(experiments.setup(text).values()), expected)
        self.assertEqual(experiments.slug("Codex org/model.v2 high"), "codex-org-model.v2-high")
        # A setup's runs are its own, though another setup's name starts as its name does.
        place = self.root / "atkit" / "experiments" / "demo"
        (place / "runs" / "7").mkdir(parents=True)
        for stem in ("claude-code-1", "claude-code-high-1", "claude-code-2"):
            (place / "runs" / "7" / f"{stem}.json").write_text(json.dumps({"stem": stem}))
        self.assertEqual([one["stem"] for one in experiments.ran(place, experiments.named("Claude Code"))], ["claude-code-1", "claude-code-2"])


if __name__ == "__main__":
    unittest.main()
