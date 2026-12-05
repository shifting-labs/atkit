"""Recipes: how AtKit builds and tests a repository it knows nothing of. A recipe is a few shell commands, which the
person confirms once for an experiment, and AtKit fills in the modules and the tests to name:

- "prepare" downloads what the build needs and builds the modules a task touches, `{modules}`, once at the task's
  starting point, with the network;
- "test" runs named tests, `{tests}`, of one module, `{module}`, with no network, and leaves JUnit XML reports where
  "reports" says, from the module's folder;
- "build_file" marks a module's folder: a file belongs to the nearest folder above it that holds one;
- "name" says how a test is named to "test": "class", its file's name without the extension, or "path", its path from
  the repository's root; "sep" joins the names, and the modules;
- "env" is what lets the agent's own builds and the tests work without the network.

`{workspace}` in any of them is the folder of the copy they run in. Every command runs in that folder."""

import os
from pathlib import Path, PurePosixPath
import shlex
import subprocess
from xml.etree import ElementTree

from atkit import lanes

LIMIT = 4 * 3600  # ponytail: one limit for any build or test command; the experiment's own once a repository needs more
FIELDS = {"prepare": str, "test": str, "reports": str, "build_file": str, "name": str, "sep": str, "env": dict}
CODE = {".java", ".kt", ".scala", ".groovy", ".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".rb", ".cs"}


def checked(recipe):
    """A recipe as the person left it, or ValueError saying what is wrong with it."""
    if not isinstance(recipe, dict):
        raise ValueError("the recipe is not a set of named commands")
    for field, kind in FIELDS.items():
        if not isinstance(recipe.get(field), kind):
            raise ValueError(f"the recipe has no {field}")
    if recipe["name"] not in ("class", "path"):
        raise ValueError('the recipe names tests by "class" or by "path"')
    if not all(isinstance(value, str) for value in recipe["env"].values()):
        raise ValueError("the recipe's env holds only text")
    return recipe


def filled(command, workspace, **values):
    """A command with its blanks filled in. The values come quoted for the shell already."""
    for name, value in {"workspace": shlex.quote(str(workspace)), **values}.items():
        command = command.replace("{" + name + "}", value)
    return command


def environment(recipe, workspace):
    """The environment the agent's builds and the tests run in: this machine's, and the recipe's settings."""
    return {**os.environ, **{name: value.replace("{workspace}", str(workspace)) for name, value in recipe["env"].items()}}


def shell(command, workspace, env, log, limit=LIMIT):
    """Run a command in a copy's folder, adding what it prints to a log, and return its exit code, or None where it ran
    out of time. Everything it started is stopped once it ends."""
    with open(log, "ab") as written:
        written.write(f"$ {command}\n".encode())
        written.flush()
        one = subprocess.Popen(command, shell=True, cwd=workspace, env=env, stdin=subprocess.DEVNULL, stdout=written, stderr=subprocess.STDOUT,
                               start_new_session=True)
        try:
            return one.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            return None
        finally:
            lanes.stop(one.pid)
            one.wait()


def module(workspace, path, build_file):
    """The module a file belongs to, as a folder from the repository's root: the nearest one above it that holds a build
    file, and "." for the root."""
    for folder in PurePosixPath(path).parents:
        if (Path(workspace) / folder / build_file).is_file():
            return str(folder)
    return "."


def outcomes(folder, pattern):
    """Every test case in the JUnit XML reports in a folder, as {test: "passed", "failed" or "skipped"}. A test that ran
    twice, as one with parameters does, failed if it failed once."""
    found = {}
    for path in sorted(Path(folder).glob(pattern)):
        try:
            cases = ElementTree.parse(path).getroot().iter("testcase")
        except (ElementTree.ParseError, OSError):
            continue  # a report a stopped test left half written
        for case in cases:
            name = ".".join(filter(None, (case.get("classname"), case.get("name"))))
            state = ("failed" if case.find("failure") is not None or case.find("error") is not None
                     else "skipped" if case.find("skipped") is not None else "passed")
            if found.get(name) != "failed":
                found[name] = state
    return found


def prepare(recipe, workspace, files, log, limit=LIMIT):
    """Build the modules these files belong to, with the network. Whether it worked."""
    modules = sorted({module(workspace, path, recipe["build_file"]) for path in files})
    return shell(filled(recipe["prepare"], workspace, modules=recipe["sep"].join(map(shlex.quote, modules))), workspace, os.environ, log, limit) == 0


def test(recipe, workspace, files, log, limit=LIMIT):
    """Run the tests in these files, module by module, as {test: "passed", "failed" or "skipped"}. None where the build
    failed before any test ran, or a command ran out of time. A file that is not there, or holds no code, is left out."""
    workspace, modules = Path(workspace), {}
    for path in files:
        if PurePosixPath(path).suffix in CODE and (workspace / path).is_file():
            modules.setdefault(module(workspace, path, recipe["build_file"]), []).append(path)
    found = {}
    for folder, paths in sorted(modules.items()):
        names = [PurePosixPath(path).stem if recipe["name"] == "class" else path for path in paths]
        for old in (workspace / folder).glob(recipe["reports"]):
            old.unlink()  # a report from an earlier run would read as this one's
        command = filled(recipe["test"], workspace, module=shlex.quote(folder), tests=recipe["sep"].join(map(shlex.quote, names)))
        code = shell(command, workspace, environment(recipe, workspace), log, limit)
        ran = outcomes(workspace / folder, recipe["reports"])
        if code is None or (code and not ran):
            return None
        found.update(ran)
    return found
