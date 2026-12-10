"""Recipes: how AtKit builds and tests a repository it knows nothing of. A recipe is a few shell commands, which the
person confirms once for an experiment, and AtKit fills in the modules and the tests to name:

- "prepare" downloads what the build needs and builds the modules a task touches, `{modules}`, once at the task's
  starting point, with the network;
- "test" runs named tests, `{tests}`, of one module, `{module}`, with no network, and leaves JUnit XML reports where
  "reports" says, from the repository's root;
- "build_file" marks a module's folder: a file belongs to the nearest folder above it that holds one;
- "name" says how a test is named to "test": "class", its file's name without the extension, or "path", its path from
  its module's folder; "sep" joins the names, and the modules;
- "env" is what lets the agent's own builds and the tests work without the network, and keeps what they write in the
  copy: a setting may name others, as $HOME, and one that is not set reads as nothing. TMPDIR is the copy's own
  .atkit/tmp unless the recipe says otherwise, since an agent's sandbox may not let it write anywhere else.

`{workspace}` in any of them is the folder of the copy they run in, where every command starts, and `.atkit` in it is
AtKit's own, which git leaves out. AtKit proposes a recipe from the build files it sees, for Maven, Gradle, pytest and
npm, and the person may change any of it."""

import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
from xml.etree import ElementTree

from atkit import lanes

LIMIT = 4 * 3600  # ponytail: one limit for any build or test command; the experiment's own once a repository needs more
FIELDS = {"prepare": str, "test": str, "reports": str, "build_file": str, "name": str, "sep": str, "env": dict}
# Java takes its temporary folder from this setting alone, not from TMPDIR, and every java it starts reads it.
JAVA_TMP = "$JDK_JAVA_OPTIONS -Djava.io.tmpdir={workspace}/.atkit/tmp"
CODE = {".java", ".kt", ".scala", ".groovy", ".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".rb", ".cs"}


def checked(recipe):
    """A recipe's own fields as the person left them, or ValueError saying what is wrong with it."""
    if not isinstance(recipe, dict):
        raise ValueError("the recipe is not a set of named commands")
    for field, kind in FIELDS.items():
        if not isinstance(recipe.get(field), kind):
            raise ValueError(f"the recipe has no {field}")
    if not recipe["test"].strip() or not recipe["reports"].strip():
        raise ValueError("the recipe does not say how to run tests yet: fill in its test and reports")
    if recipe["name"] not in ("class", "path"):
        raise ValueError('the recipe names tests by "class" or by "path"')
    if not all(isinstance(value, str) for value in recipe["env"].values()):
        raise ValueError("the recipe's env holds only text")
    return {field: recipe[field] for field in FIELDS}


def filled(command, workspace, **values):
    """A command with its blanks filled in. The values come quoted for the shell already."""
    for name, value in {"workspace": shlex.quote(str(workspace)), **values}.items():
        command = command.replace("{" + name + "}", value)
    return command


def environment(recipe, workspace):
    """The environment the agent's builds and the tests run in: this machine's, the copy's own temporary folder, and the
    recipe's settings."""

    def expanded(value):
        return re.sub(r"\$(?:\{(\w+)\}|(\w+))", lambda found: os.environ.get(found[1] or found[2], ""), value.replace("{workspace}", str(workspace)))

    return {**os.environ, "TMPDIR": str(Path(workspace) / ".atkit" / "tmp"), **{name: expanded(value) for name, value in recipe["env"].items()}}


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


def abstract(name, text):
    return re.search(rf"\babstract\s+class\s+{name}\b", text)


def classes(workspace, folder, paths):
    """The test classes to name for these files of a module: each file's own class, and in place of an abstract one, the
    classes below it in the module that are not abstract, since a runner runs no abstract class by its name.
    ponytail: Java's `extends` alone; Kotlin's `: Base()`, tests in interfaces, and classes in other modules are not
    followed."""
    stems = [PurePosixPath(path).stem for path in paths]
    if not any(abstract(PurePosixPath(path).stem, (workspace / path).read_text(errors="replace")) for path in paths):
        return stems
    below, closed = {}, set()
    for path in (workspace / folder).rglob("*.java"):
        text = path.read_text(errors="replace")
        parent = re.search(rf"\bclass\s+{path.stem}\b[^{{]*?\bextends\s+([\w.]+)", text)
        if parent:
            below.setdefault(parent[1].rsplit(".", 1)[-1], []).append(path.stem)
        if abstract(path.stem, text):
            closed.add(path.stem)
    names, seen = [], set()

    def add(name):
        if name in seen:
            return
        seen.add(name)
        if name not in closed:
            names.append(name)
            return
        for child in sorted(below.get(name, [])):
            add(child)

    for stem in stems:
        add(stem)
    return names


def test(recipe, workspace, files, log, limit=LIMIT):
    """Run the tests in these files, module by module, as {test: "passed", "failed" or "skipped"}. None where the build
    failed before any test ran, or a command ran out of time. A file that is not there, or holds no code, is left out,
    and so is a module where no test is left to name."""
    workspace, modules = Path(workspace), {}
    for path in files:
        if PurePosixPath(path).suffix in CODE and (workspace / path).is_file():
            modules.setdefault(module(workspace, path, recipe["build_file"]), []).append(path)
    found = {}
    for folder, paths in sorted(modules.items()):
        names = classes(workspace, folder, paths) if recipe["name"] == "class" else [str(PurePosixPath(path).relative_to(folder)) for path in paths]
        if not names:
            continue
        reports = str(PurePosixPath(recipe["reports"].replace("{module}", folder)))
        for old in workspace.glob(reports):
            old.unlink()  # a report from an earlier run would read as this one's
        command = filled(recipe["test"], workspace, module=shlex.quote(folder), tests=recipe["sep"].join(map(shlex.quote, names)))
        code = shell(command, workspace, environment(recipe, workspace), log, limit)
        ran = outcomes(workspace, reports)
        if code is None or (code and not ran):
            return None
        found.update(ran)
    return found


def propose(folder):
    """A recipe for a repository from the build files at its root, as (the build tool it is for, the recipe). For one
    AtKit cannot tell, (None, a recipe with no commands), for the person to fill in. What a build writes outside the
    copy, such as the packages it downloads, is kept in the copy, so that the agent's own builds can write there."""
    root = Path(folder)

    def has(*names):
        return next((name for name in names if (root / name).is_file()), None)

    if has("pom.xml"):
        # Each copy has a Maven repository of its own, which reads the person's as it is, so that a build installs
        # nothing over what the person built themselves.
        mvn, local = "./mvnw" if has("mvnw") else "mvn", "-Dmaven.repo.local={workspace}/.atkit/m2 -Dmaven.repo.local.tail=$HOME/.m2/repository"
        return "Maven", {"prepare": f"{mvn} -B -ntp {local} install -DskipTests -pl {{modules}} -am",
                         # The modules the tested one needs are installed first and not tested with it, since a build
                         # may call a module that runs no test a failure, and no setting on the command line overrides that.
                         "test": f"{mvn} -B -ntp install -DskipTests -pl {{module}} -am && "
                                 f"{mvn} -B -ntp test -pl {{module}} -Dtest={{tests}} -Dsurefire.failIfNoSpecifiedTests=false -DfailIfNoTests=false",
                         "reports": "{module}/target/surefire-reports/TEST-*.xml", "build_file": "pom.xml", "name": "class", "sep": ",",
                         "env": {"MAVEN_ARGS": f"-o {local}", "JDK_JAVA_OPTIONS": JAVA_TMP}}
    if has("build.gradle.kts", "build.gradle", "settings.gradle.kts", "settings.gradle"):
        # Each copy has a Gradle home of its own, which reads the person's downloads as they are. Compiling the tests
        # downloads only what they compile against, so a small script also downloads what they run with.
        gradle, home = "./gradlew" if has("gradlew") else "gradle", "GRADLE_USER_HOME={workspace}/.atkit/gradle GRADLE_RO_DEP_CACHE=$HOME/.gradle/caches"
        script = "allprojects { tasks.register('atkitResolve') { doLast { project.configurations.matching { it.name == 'testRuntimeClasspath' }.each { it.files } } } }"
        return "Gradle", {"prepare": f'mkdir -p {{workspace}}/.atkit && echo "{script}" > {{workspace}}/.atkit/resolve.gradle && '
                                     f"{home} {gradle} --no-daemon --init-script {{workspace}}/.atkit/resolve.gradle testClasses atkitResolve", "test": f"{gradle} --no-daemon --offline -p {{module}} test --tests {{tests}}",
                          "reports": "{module}/build/test-results/test/TEST-*.xml",
                          "build_file": "build.gradle.kts" if has("build.gradle.kts", "settings.gradle.kts") else "build.gradle", "name": "class", "sep": " --tests ",
                          "env": {"GRADLE_USER_HOME": "{workspace}/.atkit/gradle", "GRADLE_RO_DEP_CACHE": "$HOME/.gradle/caches", "JDK_JAVA_OPTIONS": JAVA_TMP}}
    report = "--junitxml={workspace}/.atkit/junit.xml"
    if has("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini", "tox.ini", "requirements.txt"):
        python = "{workspace}/.atkit/venv/bin/python"
        installs = [f"python3 -m venv {{workspace}}/.atkit/venv", f"{python} -m pip install --upgrade pip pytest", *([f"{python} -m pip install -e ."] if has("pyproject.toml", "setup.py") else []),
                    *(f"{python} -m pip install -r {path.name}" for path in sorted(root.glob("requirements*.txt")))]
        return "pytest", {"prepare": " && ".join(installs), "test": f"cd {{module}} && {python} -m pytest -p no:cacheprovider {report} {{tests}}",
                          "reports": ".atkit/junit.xml", "build_file": has("pyproject.toml", "setup.py", "setup.cfg") or "", "name": "path", "sep": " ",
                          "env": {"VIRTUAL_ENV": "{workspace}/.atkit/venv", "PATH": "{workspace}/.atkit/venv/bin:$PATH", "PIP_CACHE_DIR": "{workspace}/.atkit/pip"}}
    if has("package.json"):
        try:
            package = json.loads((root / "package.json").read_text(encoding="utf-8"))
        except ValueError:
            package = {}
        tools = {name for part in ("dependencies", "devDependencies") if isinstance(package, dict) and isinstance(package.get(part), dict) for name in package[part]}
        install, output = "npm ci" if has("package-lock.json", "npm-shrinkwrap.json") else "npm install", "{workspace}/.atkit/junit.xml"
        test = (f"cd {{module}} && npx --no-install vitest run --reporter=junit --outputFile={output} {{tests}}" if "vitest" in tools
                else f"cd {{module}} && npx --no-install jest --ci --reporters=jest-junit {{tests}}" if "jest" in tools
                else f"cd {{module}} && npx --no-install mocha --reporter xunit --reporter-option output={output} {{tests}}" if "mocha" in tools else "")
        return "npm", {"prepare": install + (" && npm install --no-save jest-junit" if "jest" in tools and "vitest" not in tools else ""), "test": test,
                       "reports": ".atkit/junit.xml", "build_file": "package.json", "name": "path", "sep": " ",
                       "env": {"npm_config_cache": "{workspace}/.atkit/npm", "JEST_JUNIT_OUTPUT_FILE": "{workspace}/.atkit/junit.xml"}}
    return None, {"prepare": "", "test": "", "reports": "", "build_file": "", "name": "path", "sep": " ", "env": {}}
