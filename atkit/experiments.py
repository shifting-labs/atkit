"""Experiments: agents compared on a repository's own merged pull requests. An experiment is a folder in AtKit's own
folder, experiments/<name>, that holds its settings in experiment.json, its tasks in tasks.json, and its runs in runs/:
nothing of it goes anywhere else. Its workspaces are made in AtKit's work folder, one task at a time, and removed once
that task is done, since a large repository's copy takes gigabytes. Each result is saved as soon as it is made, so an
experiment that was stopped goes on from where it was."""

from collections import Counter
from contextlib import contextmanager
from functools import cache
from importlib import metadata
import json
import os
from pathlib import Path
import random
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import threading
import time

from atkit import judge, kept, lanes, marking, out, recipes, runs, scoring, sources, tasks

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SINCE, LIMIT, RUNS, TASKS = "2026-09-01", 45, 1, 10  # merged since, minutes for a run, runs of each agent on a task, tasks
# For each agent: its command line, how its tokens are read, what its environment adds, its network check, and its
# check that it runs with a setup's model and effort.
AGENTS = {"Claude Code": (runs.claude_code, runs.claude_usage, runs.CLAUDE_ENV, runs.claude_probe, runs.claude_ready),
          "Codex": (runs.codex, runs.codex_usage, {}, runs.codex_probe, runs.codex_ready)}
MAKERS = {"Claude Code": "Anthropic", "Codex": "OpenAI"}  # whose models each agent runs, so that another maker's lane judges its reviews
judges = lanes.available  # the lanes that mark review runs
LABELS = 30  # the judge's answers a person labels before its counts are trusted
BAR = 80  # the share, in percent, of those both decide on which the person and the judge must agree
WORD = re.compile(r"[a-z]+")  # an effort: a model's own name may hold an @, as in vendor@date, but not a plain word after it
BUSY = 0.5  # the share of the machine's processors in use above which a run waits
SLEPT = 60  # the seconds the wall clock may run ahead of the steady one before the machine counts as having slept
INSTALL = {"Claude Code": "npm install -g @anthropic-ai/claude-code", "Codex": "npm install -g @openai/codex"}  # each agent's own install command
CUT = 200_000  # the characters of a change a page is sent at most
LONG = 2000  # the lines of a task's log a page is sent at most; the rest stays in the file
RUNNER = [sys.executable, "-m", "atkit.cli", "experiment"]  # how a page starts an experiment's work: as a person would


def say(words):
    print(words, file=sys.stderr, flush=True)


def folder(name):
    """An experiment's folder."""
    if not NAME.fullmatch(name or ""):
        raise ValueError("an experiment's name is letters, digits, dots, dashes and underscores")
    return sources.home() / "experiments" / name


def load(name):
    """An experiment's settings and its tasks. Its recipe may not be filled in yet: work that builds checks it."""
    place = folder(name)
    if not (place / "experiment.json").is_file():
        raise ValueError(f"there is no experiment named {name}: make it with atkit experiment new {name}")
    settings = json.loads((place / "experiment.json").read_text(encoding="utf-8"))
    return settings, json.loads((place / "tasks.json").read_text(encoding="utf-8"))


def github(repo):
    """The GitHub repository a clone came from, as owner/name, from its upstream remote or else its origin. None where
    neither is on GitHub. Only the name is kept, never the address, which may hold a token."""
    for remote in ("upstream", "origin"):
        failed, address = kept.git(repo, "remote", "get-url", remote)
        found = None if failed else re.search(r"github\.com[:/]+([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", address.strip())
        if found:
            return f"{found[1]}/{found[2]}"
    return None


def new(name, repo, github_name=None, since=SINCE, limit=LIMIT, count=RUNS, wanted=TASKS, agents=None, gh="gh", tell=say, review=False, address=None,
        recipe=None):
    """Make an experiment: its settings, its recipe, by default the one AtKit proposes for the repository, and its tasks,
    read from GitHub once. `repo` is the repository's clone on this machine. A review experiment's tasks are pull requests people
    commented on, as many as wanted, with the heads they reviewed fetched into the experiment's folder from `address`,
    by default the clone's own GitHub remote. Returns the settings."""
    place = folder(name)
    if place.exists():
        raise ValueError(f"an experiment named {name} is there already")
    root = kept.toplevel(str(Path(repo).expanduser().resolve()))
    if not root:
        raise ValueError(f"{repo} is not a git repository")
    github_name = github_name or github(root)
    if not github_name:
        raise ValueError("name the GitHub repository the clone came from: --github owner/name")
    unknown = [one["agent"] for one in agents or () if one["agent"] not in AGENTS]
    if unknown:
        raise ValueError(f"AtKit runs {' and '.join(AGENTS)}, not {', '.join(unknown)}")
    picked = [named(one["agent"], one.get("model"), one.get("effort")) for one in agents or ()] or [
        named(one) for one, (argv, *_) in AGENTS.items() if argv()]
    if not picked:
        raise ValueError(f"an experiment needs {' or '.join(AGENTS)} on this machine")
    twice = [name for name, count in Counter(slug(one["name"]) for one in picked).items() if count > 1]
    if twice:
        raise ValueError(f"two setups are both {twice[0]}: give them different models or efforts")
    build, proposed = recipes.propose(root)
    recipe = recipes.checked(recipe) if recipe else proposed
    if review:
        try:
            found, left = tasks.reviewed(github_name, root, since, place / "heads.git", wanted, gh, address)
        except BaseException:
            shutil.rmtree(place, ignore_errors=True)  # half an experiment would stop it being made again
            raise
    else:
        found, left = tasks.made(github_name, root, since, gh)
    settings = {"repository": root, "github": github_name, **({"kind": "review", "reviewers": []} if review else {}), "since": since, "limit": limit, "runs": count,
                "tasks": wanted, "agents": picked, "recipe": recipe}
    out.replace(place / "experiment.json", settings)
    out.replace(place / "tasks.json", {"tasks": found, "left_out": left})
    tell(f"Made the experiment {name}: {len(found)} {'review ' if review else ''}tasks from {github_name}, of the pull requests merged since {since}.")
    if left:
        tell("Left out: " + ", ".join(f"{count} {why}" for why, count in sorted(left.items(), key=lambda pair: -pair[1])) + ".")
    if recipe is proposed:
        tell(f"The recipe is for {build}: see it, and change it where it is wrong, in {place / 'experiment.json'}." if build else
             f"AtKit cannot tell how this repository is built: fill in the recipe in {place / 'experiment.json'}.")
    return settings


def recipe(name, changed):
    """Change an experiment's recipe, until its first run is saved: runs built and scored under two recipes cannot be
    compared. Every task's check, existing tests, baseline and log are cleared, since the old recipe made them, and
    checking makes them again. Returns how many checks were cleared."""
    settings, found = load(name)
    place, held = folder(name), holder()
    if held and held["experiment"] == name:
        raise ValueError(f"the work on {name} is running: stop it before changing its recipe")
    if any((place / "runs").glob("*/*.json")):
        raise ValueError("a run is saved, so the recipe stays as it is: runs built and scored under two recipes cannot be compared")
    settings["recipe"] = recipes.checked(changed)
    cleared = 0
    for task in found["tasks"]:
        cleared += "check" in task
        for key in ("check", "existing", "baseline"):
            task.pop(key, None)
        (place / "logs" / f"{task['id']}.log").unlink(missing_ok=True)
    out.replace(place / "experiment.json", settings)
    out.replace(place / "tasks.json", found)
    return cleared


def named(agent, model=None, effort=None):
    """A setup: an agent with a model and an effort, None for its own default, and a name made of all three."""
    return {"name": " ".join(filter(None, (agent, model, effort))), "agent": agent, "model": model, "effort": effort}


def setup(text):
    """A setup as a person writes it, AGENT[=MODEL][@EFFORT], such as claude-code@high or Codex=model-c: {"agent",
    "model", "effort"}. The agent is named as AtKit names it or in lower case with dashes. The effort is the plain word
    after the last @, since a model's own name may hold an @; which efforts there are is the agent's and the model's
    to say."""
    agent, _, model = text.partition("=")
    head, at, tail = (model or agent).rpartition("@")
    effort = tail if at and WORD.fullmatch(tail) else None
    if effort:
        model, agent = (head, agent) if model else (model, head)
    known = {slug(name): name for name in AGENTS}
    return {"agent": known.get(slug(agent.strip()), agent.strip()), "model": model.strip() or None, "effort": effort}


def slug(name):
    """A setup's name as the start of a file name."""
    return re.sub(r"[^a-z0-9._]+", "-", name.lower()).strip("-")


def ran(place, setup):
    """A setup's saved runs, as their records. A setup whose name starts as this one's is another's."""
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted((place / "runs").glob(f"*/{slug(setup['name'])}-*.json"))
            if re.fullmatch(rf"{re.escape(slug(setup['name']))}-\d+", path.stem)]


def setups(settings):
    """Every setup of an experiment: its agents, then the person's own reviewers, which a review experiment may hold."""
    return settings["agents"] + settings.get("reviewers", [])


def done(place, task, settings):
    """Whether every run of a task is saved."""
    return all((place / "runs" / task["id"] / f"{slug(one['name'])}-{run}.json").is_file() for one in setups(settings) for run in range(1, settings["runs"] + 1))


@contextmanager
def alone(name):
    """Hold AtKit's experiment lock for an experiment's work, so that one experiment runs at a time on a machine. The
    lock names the experiment and the process holding it, for a page to read; when the work ends, so does what its
    now.json said."""
    import fcntl  # ponytail: not on Windows, where experiments are untested
    path = sources.home() / "experiments" / ".running"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as held:  # not "w": a refused second experiment would empty the name the first wrote
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("another experiment is running on this machine") from None
        held.truncate(0)
        held.write(json.dumps({"experiment": name, "pid": os.getpid()}))
        held.flush()
        try:
            yield
        finally:
            doing(folder(name))
            held.truncate(0)


def holder():
    """The experiment whose work holds the lock, as {"experiment", "pid"}, or None. A process that was killed leaves its
    name behind, so the name counts only while that process lives."""
    try:
        held = json.loads((sources.home() / "experiments" / ".running").read_text(encoding="utf-8"))
        os.kill(held["pid"], 0)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return held


def started(name):
    """Where the work a page started for an experiment is kept: its record, and what it said. Not in the experiment's
    own folder, which a new experiment's work makes."""
    folder(name)
    return sources.home() / "experiments" / ".runner" / f"{name}.json", sources.home() / "experiments" / ".runner" / f"{name}.txt"


def start(name, action, *arguments):
    """Start an experiment's work, an `atkit experiment` action with its arguments, as a process of its own, which goes
    on when the page and its server close; what it says is kept. Work other than making an experiment is refused at once
    while another experiment's work holds the lock."""
    record, said = started(name)
    held = holder()
    if action != "new" and held:
        raise ValueError(f"the experiment {held['experiment']} is running on this machine")
    record.parent.mkdir(parents=True, exist_ok=True)
    with open(said, "w", encoding="utf-8") as kept_words:
        process = subprocess.Popen([*RUNNER, action, name, *arguments], stdin=subprocess.DEVNULL, stdout=kept_words, stderr=subprocess.STDOUT,
                                   start_new_session=True)
    began = {"action": action, "pid": process.pid, "started": int(time.time())}
    out.replace(record, began)

    def ended():  # waiting also reaps it, so that it does not linger as the server's zombie
        code = process.wait()
        out.replace(record, {**began, "code": code, "ended": int(time.time())})
    threading.Thread(target=ended, daemon=True).start()
    return process


def runner(name, lines=20):
    """The work a page last started for an experiment, as {"action", "pid", "started"}, with whether it still runs, the
    last lines it said, and, where the server that started it saw it end, its exit "code" and when it "ended". None
    where a page started none."""
    record, said = started(name)
    try:
        found = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        os.kill(found["pid"], 0)
        running = "code" not in found
    except OSError:
        running = False
    words = said.read_text(encoding="utf-8", errors="replace").splitlines() if said.is_file() else []
    return {**found, "running": running, "said": words[-lines:]}


def stop(name):
    """Stop the work a page started for an experiment, and all it started, as Ctrl-C would: the runs it finished are
    kept, and running it again goes on from there."""
    found = runner(name)
    if not found or not found["running"]:
        held = holder()
        if held and held["experiment"] == name:
            raise ValueError(f"the work on {name} was not started from a page: stop it where it runs")
        raise ValueError(f"nothing runs for {name}")
    os.killpg(found["pid"], signal.SIGTERM)


def doing(place, what=None, **about):
    """Say in an experiment's now.json what its work is doing, such as "running" with its task, setup and run, for a page
    to read while it goes on; with nothing, that it does nothing."""
    path = place / "now.json"
    if what is None:
        path.unlink(missing_ok=True)
    else:
        out.replace(path, {"what": what, **about, "since": int(time.time())})


def busy():
    """The share of the machine's processors in use of late, from what ps says each process used. Not the load
    average, which on a Mac counts waiting threads too and stays high on an idle machine.
    ponytail: ps; on Linux it says a process's whole life, which understates a burst that began a moment ago."""
    try:
        printed = subprocess.run(["ps", "-A", "-o", "%cpu="], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return 0.0
    return sum(float(one) for one in printed.split() if one.replace(".", "", 1).isdigit()) / 100 / (os.cpu_count() or 1)


def free(tell, wait=60, place=None):
    """Wait until the machine is free: until less than half of its processors are busy. A build or a run that starts
    on a busy machine slows what else runs there, and is slowed by it. An experiment's place is told it waits."""
    told = False
    while busy() > BUSY:
        if not told:
            tell("Waiting for the machine to be free before the next run.")
            if place:
                doing(place, "waiting")
            told = True
        time.sleep(wait)


def awake(work, tell, said):
    """Do a piece of work again until the machine stays awake all through it, saying `said` each time it slept. The
    tests and agents that wait on a server across a sleep time out, so what they give then is no result. A sleep stops
    the steady clock and not the wall clock."""
    while True:
        wall, steady = time.time(), time.monotonic()
        done = work()
        if time.time() - wall - (time.monotonic() - steady) < SLEPT:
            return done
        tell(said)


@cache
def made_by():
    """This AtKit: its version, and where it runs from a source checkout, the commit, marked dirty where its files have
    changed since. Read once, as the code that runs was read once."""
    try:
        number = metadata.version("agent-test-kit")
    except metadata.PackageNotFoundError:
        number = "unknown"
    here = Path(__file__).resolve().parent.parent
    failed, top = kept.git(here, "rev-parse", "--show-toplevel")
    if not failed and Path(top.strip()).resolve() == here:
        failed, commit = kept.git(here, "describe", "--always", "--dirty", "--abbrev=10")
        if not failed:
            return f"{number} at {commit.strip()}"
    return number


def checked_network(agent, model, effort, place, tell):
    """Prove that an agent's commands cannot reach the network, as a run has them, and that it runs with this model and
    effort, or raise ValueError: an agent that ignores an effort, or fails on one, would make every run say nothing."""
    probe = place / "probe"
    shutil.rmtree(probe, ignore_errors=True)
    probe.mkdir(parents=True)
    tell(f"Checking that {agent}'s commands cannot reach the network." + (" This asks its model once." if agent == "Claude Code" else ""))
    found = AGENTS[agent][3](probe, model, effort)
    if found != "blocked":
        shutil.rmtree(probe, ignore_errors=True)
        raise ValueError(f"{agent}'s commands {'reached the network' if found == 'reached' else 'could not be checked'}, so no run started")
    why = AGENTS[agent][4](probe, model, effort)
    shutil.rmtree(probe, ignore_errors=True)
    if why:
        raise ValueError(f"{' '.join(filter(None, (agent, model, effort)))} does not run as set, so no run started: {why}")


def online():
    """Whether this machine reaches GitHub, as a sign that the network a build needs is there."""
    try:
        socket.create_connection(("github.com", 443), 10).close()
    except OSError:
        return False
    return True


def go(name, agents_too, tell=say):
    """Check an experiment's tasks, newest first, until as many pass as it wants; with `agents_too`, run every agent on
    each of them and score the runs too. A task's workspace is built once for all of it and removed after."""
    settings, found = load(name)
    recipes.checked(settings["recipe"])
    if settings.get("kind") == "review":
        return reviews(name, settings, found, agents_too, tell)
    place, work = folder(name), sources.home() / "work" / name
    repo, recipe = settings["repository"], settings["recipe"]
    made_by()  # before any work, while the files read are the code that runs
    with alone(name):
        if agents_too:
            doing(place, "agents")
            for agent, model, effort in dict.fromkeys((one["agent"], one["model"], one["effort"]) for one in settings["agents"]):
                checked_network(agent, model, effort, work, tell)
        passed = 0
        for task in found["tasks"]:
            if passed >= settings["tasks"]:
                break
            if task.get("check", {}).get("left_out"):
                continue
            if "baseline" in task and (not agents_too or done(place, task, settings)):
                passed += 1
                continue
            here, log = work / task["id"], place / "logs" / f"{task['id']}.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            shutil.rmtree(here, ignore_errors=True)
            free(tell, place=place)  # a large repository's build is heavy work too
            doing(place, "building", task=task["id"])
            tell(f"Task {task['id']}: building it at its starting point.")
            try:
                def built():
                    shutil.rmtree(here / "start", ignore_errors=True)
                    return tasks.ready(task, repo, recipe, here / "start", log)
                prepared = awake(built, tell, f"Task {task['id']}: the machine slept while it was built, so it is built again.")
                if not prepared:
                    # A build fetches what it needs: with the network gone, its failure says nothing of the task.
                    if not online():
                        raise ValueError(f"Task {task['id']} did not build, and this machine cannot reach the network its build needs, so the "
                                         "experiment stopped there and the task is as it was: run it again once the network is back")
                    task["check"] = {"left_out": "it does not build at its starting point"}
                elif "check" not in task:
                    doing(place, "checking", task=task["id"])
                    tell(f"Task {task['id']}: checking that its tests fail before its fix and pass after.")
                    task["check"] = awake(lambda: tasks.check(task, repo, recipe, prepared, here / "check", log), tell,
                                          f"Task {task['id']}: the machine slept during its check, so it is checked again.")
                if task["check"].get("left_out"):
                    tell(f"Task {task['id']} is left out: {task['check']['left_out']}.")
                    continue
                if "baseline" not in task:
                    doing(place, "baseline", task=task["id"])
                    tell(f"Task {task['id']}: running the existing tests at its starting point.")
                    task["existing"] = scoring.existing(prepared, recipe, task["files"])
                    task["baseline"] = awake(lambda: scoring.baseline(recipe, prepared, here / "baseline", task["existing"], log), tell,
                                             f"Task {task['id']}: the machine slept while its existing tests ran, so they run again.")
                passed += 1
                if agents_too:
                    for one in settings["agents"]:
                        for run in range(1, settings["runs"] + 1):
                            attempt(name, settings, task, prepared, one, run, here, log, tell)
            finally:
                out.replace(place / "tasks.json", found)
                shutil.rmtree(here, ignore_errors=True)
        tell(f"{passed} of the {settings['tasks']} tasks wanted pass the check." if passed < settings["tasks"] else f"All {passed} tasks pass the check.")


def rescore(name, tell=say):
    """Score an experiment's saved runs again under this AtKit, each from the change it saved, with no agent: the runs
    another AtKit scored. Each task is built again at its starting point for it. Its check, and how its existing tests
    fared at the start, are kept as they were."""
    settings, found = load(name)
    recipes.checked(settings["recipe"])
    if settings.get("kind") == "review":
        return rescore_reviews(name, settings, found, tell)
    place, work = folder(name), sources.home() / "work" / name
    repo, recipe, now = settings["repository"], settings["recipe"], made_by()
    with alone(name):
        for task in found["tasks"]:
            stale = [path for path in sorted((place / "runs" / task["id"]).glob("*.json")) if json.loads(path.read_text(encoding="utf-8")).get("scored_by") != now]
            if not stale or "baseline" not in task:
                continue
            here, log = work / task["id"], place / "logs" / f"{task['id']}.log"
            shutil.rmtree(here, ignore_errors=True)
            free(tell, place=place)
            doing(place, "building", task=task["id"])
            tell(f"Task {task['id']}: building it at its starting point, to score {len(stale)} saved runs again.")
            try:
                def built():
                    shutil.rmtree(here / "start", ignore_errors=True)
                    return tasks.ready(task, repo, recipe, here / "start", log)
                prepared = awake(built, tell, f"Task {task['id']}: the machine slept while it was built, so it is built again.")
                if not prepared:
                    tell(f"Task {task['id']}: it no longer builds at its starting point, so its runs keep their scores.")
                    continue
                for path in stale:
                    record = json.loads(path.read_text(encoding="utf-8"))
                    copy = here / path.stem / settings["github"].split("/")[1]

                    def once():
                        copy.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            tasks.cloned(prepared, copy)
                            if path.with_suffix(".diff").stat().st_size:  # an agent that changed nothing saved an empty change
                                tasks.git(copy, "apply", str(path.with_suffix(".diff")))
                            return scoring.score(task, recipe, copy, repo, task["existing"], task["baseline"], log)
                        finally:
                            shutil.rmtree(copy.parent, ignore_errors=True)
                    free(tell, place=place)
                    doing(place, "rescoring", task=task["id"], setup=record.get("setup", record["agent"]), run=record["run"])
                    who = f"{record.get('setup', record['agent'])}, run {record['run']}"
                    scored = awake(once, tell, f"Task {task['id']}: the machine slept while {who} was scored, so it is scored again.")
                    out.replace(path, {**record, "score": scored, "scored_by": now})
                    was = "" if scored["solved"] == record["score"]["solved"] else f", where it {'was not' if scored['solved'] else 'was'} before"
                    tell(f"Task {task['id']}: {who} {'solved it' if scored['solved'] else 'did not solve it'}{was}.")
            finally:
                shutil.rmtree(here, ignore_errors=True)


def attempt(name, settings, task, prepared, one, run, here, log, tell):
    """One setup's run on a task, scored and saved, unless it is saved already."""
    place = folder(name)
    saved = place / "runs" / task["id"] / f"{slug(one['name'])}-{run}.json"
    if saved.is_file():
        return
    argv_of, usage, env, *_ = AGENTS[one["agent"]]
    argv = argv_of(one["model"], one["effort"])
    if not argv:
        raise ValueError(f"{one['agent']} is not installed on this machine")
    free(tell, place=place)
    doing(place, "running", task=task["id"], setup=one["name"], run=run)
    made = {"agent_version": runs.version(argv), "harness": runs.harness(settings["repository"], task["start"]), "ran_by": made_by(), "scored_by": made_by()}
    tell(f"Task {task['id']}: {one['name']}, run {run}, for up to {settings['limit']} minutes.")
    copy, tries = here / f"{slug(one['name'])}-{run}" / settings["github"].split("/")[1], []

    def once():
        tries.append(1)
        copy.parent.mkdir(parents=True, exist_ok=True)
        try:
            measured = runs.run(argv, usage, task, prepared, copy, saved.with_suffix(""), settings["recipe"], settings["limit"] * 60, env, settings["repository"])
            return measured, scoring.score(task, settings["recipe"], copy, settings["repository"], task["existing"], task["baseline"], log)
        finally:
            shutil.rmtree(copy.parent, ignore_errors=True)
    measured, scored = awake(once, tell, f"Task {task['id']}: the machine slept during {one['name']}'s run or its scoring, so it runs again.")
    out.replace(saved, {"task": task["id"], "setup": one["name"], "agent": one["agent"], "model": one["model"], "effort": one["effort"], "run": run,
                        "limit": settings["limit"], **made, **measured, "slept": len(tries) - 1, "score": scored})
    tell(f"Task {task['id']}: {one['name']} {'solved it' if scored['solved'] else 'did not solve it'}.")


def reviews(name, settings, found, agents_too, tell):
    """Run every setup of a review experiment on its tasks, the newest first, as many as it wants, saving each review as
    it comes. Its tasks were checked when it was made, so a check has nothing more to do. A task that does not build at
    its start is still reviewed, without a build: a reviewer can read code it cannot run."""
    wanted = found["tasks"][:settings["tasks"]]
    if not agents_too:
        tell(f"The {len(wanted)} tasks of a review experiment were checked when it was made.")
        return
    place, work = folder(name), sources.home() / "work" / name
    heads, recipe = place / "heads.git", settings["recipe"]
    made_by()  # before any work, while the files read are the code that runs
    with alone(name):
        doing(place, "agents")
        for agent, model, effort in dict.fromkeys((one["agent"], one["model"], one["effort"]) for one in settings["agents"]):
            checked_network(agent, model, effort, work, tell)
        for task in wanted:
            if done(place, task, settings):
                continue
            here, log = work / task["id"], place / "logs" / f"{task['id']}.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            shutil.rmtree(here, ignore_errors=True)
            free(tell, place=place)
            doing(place, "building", task=task["id"])
            tell(f"Task {task['id']}: building it at the commit its reviewers first commented on.")
            try:
                def built():
                    shutil.rmtree(here / "start", ignore_errors=True)
                    ready = tasks.ready(task, heads, recipe, here / "start", log)
                    if ready:
                        return ready
                    shutil.rmtree(here / "start", ignore_errors=True)
                    tell(f"Task {task['id']} does not build at its start, so it is reviewed without a build.")
                    return tasks.workspace(heads, task["start"], here / "start")
                prepared = awake(built, tell, f"Task {task['id']}: the machine slept while it was built, so it is built again.")
                for one in setups(settings):
                    for run in range(1, settings["runs"] + 1):
                        review_attempt(name, settings, task, prepared, one, run, here, tell)
            finally:
                shutil.rmtree(here, ignore_errors=True)


def review_attempt(name, settings, task, prepared, one, run, here, tell):
    """One setup's review of a task, saved, unless it is saved already. An agent is given the review brief; the person's
    own reviewer, a command, gets the same through its environment and says its own tokens."""
    place = folder(name)
    saved = place / "runs" / task["id"] / f"{slug(one['name'])}-{run}.json"
    if saved.is_file():
        return
    if "command" in one:
        argv, usage, env, version = one["command"], None, None, None
    else:
        argv_of, usage, env, *_ = AGENTS[one["agent"]]
        argv = argv_of(one["model"], one["effort"])
        if not argv:
            raise ValueError(f"{one['agent']} is not installed on this machine")
        version = runs.version(argv)
    free(tell, place=place)
    doing(place, "reviewing", task=task["id"], setup=one["name"], run=run)
    made = {"agent_version": version, "harness": runs.harness(place / "heads.git", task["start"]), "ran_by": made_by()}
    tell(f"Task {task['id']}: {one['name']} reviews it, run {run}, for up to {settings['limit']} minutes.")
    copy, tries = here / f"{slug(one['name'])}-{run}" / settings["github"].split("/")[1], []

    def once():
        tries.append(1)
        copy.parent.mkdir(parents=True, exist_ok=True)
        try:
            if "command" in one:
                measured = runs.command(argv, task, settings["github"], prepared, copy, saved.with_suffix(""), settings["recipe"], settings["limit"] * 60)
            else:
                measured = runs.run(argv, usage, task, prepared, copy, saved.with_suffix(""), settings["recipe"], settings["limit"] * 60, env, settings["repository"],
                                    runs.review_brief(task))
            return measured, runs.review(copy, task["start"])
        finally:
            shutil.rmtree(copy.parent, ignore_errors=True)
    measured, (written, why) = awake(once, tell, f"Task {task['id']}: the machine slept during {one['name']}'s review, so it runs again.")
    if "command" in one and written:
        measured = {**measured, **written["usage"]}
    record = {"task": task["id"], "setup": one["name"], **{key: one.get(key) for key in ("agent", "model", "effort", "command")}, "run": run,
              "limit": settings["limit"], **made, **measured, "slept": len(tries) - 1, "review": written, "unread": why}
    marks = mark(place, task, record)
    out.replace(saved, {**record, "score": marks, "scored_by": made_by()})
    tell(f"Task {task['id']}: {one['name']} " + (f"wrote {len(written['comments'])} comments, which raise {sum(map(bool, marks['points']))} of its "
                                                  f"{len(task['points'])} points." if written else f"left no review: {why}."))


def mark(place, task, record):
    """A review run's marks from the judge, through a lane of another maker than its agent's where there is one. A run
    with no review raises no point and has no comment."""
    if not record["review"]:
        return {"points": [[] for _ in task["points"]], "backed": [], "comments": 0, "judge": None, "not_known": 0}
    found = judges()
    if not found:
        raise ValueError("a review is marked by a judge that asks Claude Code or Codex, and neither is on this machine")
    return marking.marked(task, record["review"], place / "heads.git", found, MAKERS.get(record.get("agent")))


def rescore_reviews(name, settings, found, tell):
    """Mark a review experiment's saved reviews again under this AtKit, the ones another AtKit marked: the judge reads
    each saved review again, and no reviewer runs."""
    place, now, by_id = folder(name), made_by(), {task["id"]: task for task in found["tasks"]}
    with alone(name):
        for path in sorted((place / "runs").glob("*/*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            if record.get("scored_by") == now or record["task"] not in by_id:
                continue
            doing(place, "rescoring", task=record["task"], setup=record["setup"], run=record["run"])
            out.replace(path, {**record, "score": mark(place, by_id[record["task"]], record), "scored_by": now})
            tell(f"Task {record['task']}: {record['setup']}, run {record['run']}, is marked again.")


def gap(first, second):
    """How many points more of their tasks the first setup solved than the second, on the tasks both ran, from each
    one's {task: [solved, runs]}, as (points, low, high). The range says where the gap could lie had other tasks come:
    whole tasks are drawn again with replacement, each task's two results together, since both setups met the same
    task. Fewer than three tasks give no range, and no task gives no gap."""
    both = sorted(set(first) & set(second))
    if not both:
        return None, None, None
    shares = [first[task][0] / first[task][1] - second[task][0] / second[task][1] for task in both]
    if len(shares) < 3:
        return 100 * statistics.fmean(shares), None, None
    rng = random.Random(kept.SEED)
    draws = sorted(100 * statistics.fmean(rng.choices(shares, k=len(shares))) for _ in range(kept.DRAWS))
    return 100 * statistics.fmean(shares), draws[int(0.025 * kept.DRAWS)], draws[int(0.975 * kept.DRAWS) - 1]


def middle(numbers):
    known = [number for number in numbers if number is not None]
    return statistics.median(known) if known else None


def results(name):
    """Each setup's results: its runs, the share it solved with its range, drawn by task, and beside it the runs whose
    change did not build, that broke an existing test, or that the time limit stopped, what its own tests did, and the
    middle of its minutes, tokens, turns and tool calls. Where a task has more than one run of a setup, how often they
    all ended alike. Then, for each pair of setups, the gap in their solved shares with its range, and which solved more:
    the one the whole range favours, or "not clear"."""
    settings, found = load(name)
    if settings.get("kind") == "review":
        return review_results(name, settings, found)
    place, rows, solved = folder(name), [], {}
    for one in settings["agents"]:
        records = ran(place, one)
        by_task = {}
        for record in records:
            pair = by_task.setdefault(record["task"], [0, 0])
            pair[0] += record["score"]["solved"]
            pair[1] += 1
        scores = [record["score"] for record in records]
        solved[one["name"]] = by_task
        repeated = [pair for pair in by_task.values() if pair[1] > 1]
        rows.append({"setup": one["name"], "agent": one["agent"], "model": one["model"], "effort": one["effort"], "runs": len(records), "tasks": len(by_task),
                     "solved": out.ranged(kept.ranged(list(by_task.values())), len(records)),
                     "same": {"tasks": sum(pair[0] in (0, pair[1]) for pair in repeated), "of": len(repeated)} if repeated else None,
                     "not_built": sum(not score["built"] for score in scores), "regressed": sum(bool(score["regressions"]) for score in scores),
                     "removed_tests": sum(score.get("removed", 0) > 0 for score in scores), "stopped": sum(record["stopped"] for record in records),
                     "own_tests": sum(bool(score["own"] and score["own"]["new"]) for score in scores),
                     "own_catch": sum(bool(score["own"] and score["own"]["new"] and score["own"]["fail_at_start"]) for score in scores),
                     "own_accept": sum(bool(score["own"] and score["own"]["new"] and score["own"]["pass_at_merge"] == score["own"]["new"]) for score in scores),
                     **{key: middle(record[field] for record in records) for key, field in (("minutes", "seconds"), ("input", "input"), ("output", "output"),
                                                                                              ("turns", "turns"), ("calls", "calls"))}})
        if rows[-1]["minutes"] is not None:
            rows[-1]["minutes"] = round(rows[-1]["minutes"] / 60, 1)
    checked = [task for task in found["tasks"] if "check" in task]
    # Runs scored by different AtKits may have been scored by different rules, and are not to be compared as they are.
    scorers = sorted({record.get("scored_by") or "unknown" for one in settings["agents"] for record in ran(place, one)})
    planned = settings["tasks"] * len(settings["agents"]) * settings["runs"]
    made = {"experiment": name, "github": settings["github"], "tasks": sum(not task["check"].get("left_out") for task in checked), "checked": len(checked),
            "scored_by": scorers, "planned": planned, "partial": sum(row["runs"] for row in rows) < planned, "agents": rows, "gaps": []}
    names = [one["name"] for one in settings["agents"]]
    for at, first in enumerate(names):
        for second in names[at + 1:]:
            points, low, high = gap(solved[first], solved[second])
            made["gaps"].append({"first": first, "second": second, **out.ranged((points, low, high), len(set(solved[first]) & set(solved[second]))),
                                 "more": first if low is not None and low > 0 else second if high is not None and high < 0 else None})
    out.replace(place / "results.json", made)
    return made


def outcome(record):
    """A saved run's one outcome, as a screen shows it: a review run was reviewed; a fix run solved its task, or else the
    first that holds of: the time limit stopped it, its change did not build, it broke an existing test, it removed
    tests, and its task's own tests still fail."""
    if "review" in record:
        return "reviewed"
    score = record["score"]
    for holds, said in ((score["solved"], "solved"), (record.get("stopped"), "time"), (not score["built"], "not_built"), (score["regressions"], "broke"),
                        (score.get("removed"), "removed")):
        if holds:
            return said
    return "not_solved"


def progress(name):
    """An experiment as its screens show it while it is made, checked and run: its settings, each task with its check and
    the outcome of each of its saved runs by setup, the runs done of all it plans, the tokens and minutes they took,
    the versions of AtKit that scored them, and what its work is doing now. Its state is the first that holds of:
    waiting for the machine, rescoring, checking (no run yet) and running while its work holds the lock; else finished,
    stopped, ready to run (enough tasks kept, or a review experiment's) and draft."""
    settings, found = load(name)
    place, review, held = folder(name), settings.get("kind") == "review", holder()
    working = bool(held) and held["experiment"] == name
    now = json.loads((place / "now.json").read_text(encoding="utf-8")) if working and (place / "now.json").is_file() else None
    records = [json.loads(path.read_text(encoding="utf-8")) for path in (place / "runs").glob("*/*.json")]
    cells = {}
    for record in sorted(records, key=lambda one: one["run"]):
        setup = record.get("setup") or named(record["agent"], record.get("model"), record.get("effort"))["name"]  # older records did not name it
        cells.setdefault(record["task"], {}).setdefault(setup, []).append({"run": record["run"], "outcome": outcome(record), "slept": record.get("slept", 0)})
    rows = []
    for task in found["tasks"]:
        check = task.get("check") or {}
        state = "kept" if review or (check and not check.get("left_out")) else "left_out" if check else \
            "checking" if now and now.get("task") == task["id"] and now["what"] in ("building", "checking", "baseline") else "waiting"
        rows.append({"id": task["id"], "title": task.get("title"), "pull": task.get("pull"), "merged": task.get("merged"), "files": task.get("files", []),
                     "tests": check.get("proves", []), "check": state, "why": check.get("left_out"), "runs": cells.get(task["id"], {})})
    planned, done, what = settings["tasks"] * len(setups(settings)) * settings["runs"], len(records), (now or {}).get("what")
    kept_tasks = sum(row["check"] == "kept" for row in rows)
    if working:
        state = {"waiting": "waiting", "rescoring": "rescoring"}.get(what) or ("checking" if not done and what in ("building", "checking", "baseline") else "running")
    else:
        state = "finished" if done >= planned else "stopped" if done else "ready" if review or kept_tasks >= settings["tasks"] else "draft"
    judged = None
    if review:
        labels = place / "judge-labels.json"
        held_labels = json.loads(labels.read_text(encoding="utf-8")) if labels.is_file() else {"drawn": [], "answers": {}}
        whole = bool(held_labels["drawn"]) and len(held_labels["answers"]) == len(held_labels["drawn"])
        judged = {"labelled": len(held_labels["answers"]), "of": len(held_labels["drawn"]), "checked": whole and judge_agreement(name)["checked"]}
    return {"name": name, "kind": "review" if review else "fix", "github": settings["github"], "repository": settings["repository"], "since": settings["since"],
            "limit": settings["limit"], "runs": settings["runs"], "wanted": settings["tasks"], "recipe": settings["recipe"],
            "setups": [{key: one.get(key) for key in ("name", "agent", "model", "effort")} for one in setups(settings)],
            "state": state, "now": now, "kept": kept_tasks, "done": done, "planned": planned,
            "tokens": sum((record.get("input") or 0) + (record.get("output") or 0) for record in records),
            "seconds": round(sum(record.get("seconds") or 0 for record in records)), "redone": sum(record.get("slept", 0) > 0 for record in records),
            "versions": sorted({record.get("scored_by") or "unknown" for record in records}), "judge": judged,
            "left_out": found.get("left_out") or {}, "tasks": rows}


def listed():
    """Every experiment on this machine, the newest made first, each as `progress` gives it without its tasks. A folder
    that does not read as an experiment is left out."""
    found = []
    for path in (sources.home() / "experiments").glob("*/experiment.json"):
        try:
            one = progress(path.parent.name)
        except (ValueError, OSError, KeyError, TypeError):
            continue
        found.append((path.stat().st_mtime, {key: value for key, value in one.items() if key != "tasks"}))
    return [one for _, one in sorted(found, key=lambda pair: -pair[0])]


def ready(repo, agents=(), gh="gh"):
    """What a new experiment needs on this machine, checked without asking any model, for a host to show before it is
    made: each item with whether it holds, whether the experiment needs it to be made, and the step and the command
    that make it hold; the repository's GitHub name; and the recipe AtKit proposes, with what it is for. Whether each
    agent is signed in and its sandbox blocks the network is checked when a run starts, since that asks its model."""
    root = kept.toplevel(str(Path(repo).expanduser().resolve())) if repo else None
    github_name = github(root) if root else None
    try:
        signed = subprocess.run([gh, "auth", "status"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        signed = False
    items = [{"item": "Repository folder found", "ok": bool(root), "needed": True, "step": "Clone the repository, then give the folder it is in."},
             {"item": "GitHub repository known", "ok": bool(github_name), "needed": True, "step": "Name the clone's GitHub repository as a remote of it.",
              "command": "git remote add upstream https://github.com/OWNER/NAME.git"},
             {"item": "GitHub reachable for reading pull requests", "ok": signed, "needed": True, "step": "Sign in to GitHub's command line tool.", "command": "gh auth login"}]
    for agent in dict.fromkeys(one["agent"] for one in agents):
        argv = AGENTS[agent][0]() if agent in AGENTS else None
        items.append({"item": f"{agent} installed", "ok": bool(argv), "needed": True, "version": runs.version(argv) if argv else None,
                      "step": f"Install {agent}." if agent in AGENTS else f"AtKit runs {' and '.join(AGENTS)}.", "command": INSTALL.get(agent)})
    build, recipe = recipes.propose(root) if root else (None, None)
    items.append({"item": "Recipe proposed", "ok": bool(build), "needed": False,
                  "step": "AtKit cannot tell how this repository is built: once the experiment is made, fill in the recipe in its experiment.json."})
    return {"items": items, "github": github_name, "build": build, "recipe": recipe}


def cut(text):
    """Text for a page, at most CUT characters of it, and whether there was more."""
    return {"text": text[:CUT], "cut": len(text) > CUT}


def detail(name, task_id, lines=40):
    """A fix task as its detail screen shows it: the task and its check; each saved run with its outcome, its numbers,
    its score and its change; the pull request's own change, read from the clone; and the last lines of the task's
    build and test log, with how many it has and where it is."""
    settings, found = load(name)
    task = next((one for one in found["tasks"] if one["id"] == task_id), None)
    if task is None:
        raise ValueError(f"{name} has no task {task_id}")
    place, saved = folder(name), []
    for path in sorted((place / "runs" / task_id).glob("*.json")):
        record, change = json.loads(path.read_text(encoding="utf-8")), path.with_suffix(".diff")
        saved.append({"setup": record.get("setup") or named(record["agent"], record.get("model"), record.get("effort"))["name"], "run": record["run"],
                      "outcome": outcome(record), "seconds": record.get("seconds"), "input": record.get("input"), "output": record.get("output"),
                      "slept": record.get("slept", 0), "score": record.get("score"),
                      "change": cut(change.read_text(encoding="utf-8", errors="replace")) if change.is_file() else None})
    failed, fix = kept.git(settings["repository"], "diff", task["start"], task["merge"]) if task.get("merge") else (True, "")
    log = place / "logs" / f"{task_id}.log"
    said = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
    return {"task": {key: task.get(key) for key in ("id", "title", "pull", "merged", "issues", "files", "tests")}, "check": task.get("check"),
            "runs": sorted(saved, key=lambda one: (one["setup"], one["run"])), "fix": None if failed else cut(fix),
            "log": said[-lines:], "log_lines": len(said), "log_path": str(log)}


def batched(task):
    """The numbers of a task's points that were posted in one go: written in the same second as another of its points,
    as a review tool posts a review's comments together, where a person types them one by one."""
    seconds = Counter(point["at"] for point in task["points"])
    return {number for number, point in enumerate(task["points"]) if seconds[point["at"]] > 1}


def review_results(name, settings, found):
    """A review experiment's results, for each reviewer: the share of the points people typed one by one that its
    comments raise, and apart from it the share of the points posted in one go, each with its range across tasks; the
    share of its comments that raise a point or that the author's later changes back; where it reviewed a task more
    than once, the points every run raised or no run did; and the middle of its comments, minutes and tokens. Then, for
    each pair of reviewers and each kind of point, the gap in points raised, and which raised more: the one the whole
    range favours, or "not clear". Unless the experiment is unseen, each task's points say which reviewers raised them.
    Every count rests on the judge, whose check is said beside them."""
    place, rows, raised_by = folder(name), [], {"typed": {}, "batched": {}}
    together = {task["id"]: batched(task) for task in found["tasks"]}
    marked = {one["name"]: [record for record in ran(place, one) if record.get("score")] for one in setups(settings)}
    for one in setups(settings):
        records, counts, marks, backed = marked[one["name"]], {"typed": {}, "batched": {}}, {}, 0
        for record in records:
            score, apart = record["score"], together.get(record["task"], set())
            for kind, posted in (("typed", False), ("batched", True)):
                points = [numbers for number, numbers in enumerate(score["points"]) if (number in apart) == posted]
                if points:
                    pair = counts[kind].setdefault(record["task"], [0, 0])
                    pair[0] += sum(map(bool, points))
                    pair[1] += len(points)
            marks.setdefault(record["task"], []).append([bool(numbers) for numbers in score["points"]])
            backed += len({number for numbers in score["points"] for number in numbers} | set(score["backed"]))
        repeated = [runs_marks for runs_marks in marks.values() if len(runs_marks) > 1]
        for kind, by_task in counts.items():
            raised_by[kind][one["name"]] = by_task
        rows.append({"setup": one["name"], "command": "command" in one, "runs": len(records), "tasks": len(marks),
                     **{kind: out.ranged(kept.ranged(list(by_task.values())), sum(pair[1] for pair in by_task.values())) for kind, by_task in counts.items()},
                     "backed": {"comments": backed, "of": sum(record["score"]["comments"] for record in records)},
                     "same": {"points": sum(len(set(point)) == 1 for runs_marks in repeated for point in zip(*runs_marks)),
                              "of": sum(len(runs_marks[0]) for runs_marks in repeated)} if repeated else None,
                     "unread": sum(not record["review"] for record in records), "stopped": sum(record["stopped"] for record in records),
                     "not_known": sum(record["score"]["not_known"] for record in records),
                     "judges": sorted({record["score"]["judge"] for record in records if record["score"]["judge"]}),
                     "comments": middle(record["score"]["comments"] for record in records),
                     **{key: middle(record.get(field) for record in records) for key, field in (("minutes", "seconds"), ("input", "input"), ("output", "output"))}})
        if rows[-1]["minutes"] is not None:
            rows[-1]["minutes"] = round(rows[-1]["minutes"] / 60, 1)
    scorers = sorted({record.get("scored_by") or "unknown" for one in setups(settings) for record in ran(place, one)})
    made = {"experiment": name, "github": settings["github"], "kind": "review", "tasks": len(found["tasks"]), "points": sum(len(task["points"]) for task in found["tasks"]),
            "batched": sum(map(len, together.values())), "scored_by": scorers, "agents": rows, "gaps": [], "judge": judge_agreement(name)}
    made["planned"] = settings["tasks"] * len(setups(settings)) * settings["runs"]
    made["partial"] = sum(row["runs"] for row in rows) < made["planned"]
    names = [one["name"] for one in setups(settings)]
    for kind, by_setup in raised_by.items():
        for at, first in enumerate(names):
            for second in names[at + 1:]:
                points, low, high = gap(by_setup[first], by_setup[second])
                made["gaps"].append({"points": kind, "first": first, "second": second,
                                     **out.ranged((points, low, high), len(set(by_setup[first]) & set(by_setup[second]))),
                                     "more": first if low is not None and low > 0 else second if high is not None and high < 0 else None})
    if not settings.get("unseen"):
        made["by_task"] = [{"task": task["id"], "title": task["title"], "points": [
            {"path": point["path"], "line": point["line"], "words": point["words"], "batched": at in together[task["id"]],
             "raised_by": sorted({setup for setup, records in marked.items() for record in records if record["task"] == task["id"] and record["score"]["points"][at]})}
            for at, point in enumerate(task["points"])]} for task in found["tasks"]]
    out.replace(place / "results.json", made)
    return made


def judge_calls(name):
    """Every question the judge answered on a review experiment's saved runs, with its answer as it stands: whether one
    comment raises one point it was shown with, or whether the author's later changes back one comment that raised
    none. Each has an id that stays the same when the runs are marked again."""
    settings, found = load(name)
    if settings.get("kind") != "review":
        raise ValueError(f"{name} is not a review experiment, so it has no judge to check")
    place, by_id = folder(name), {task["id"]: task for task in found["tasks"]}
    calls = []
    for one in setups(settings):
        for record in ran(place, one):
            task, score = by_id.get(record["task"]), record.get("score")
            if not task or not score or not record["review"]:
                continue
            run = f"{record['task']}/{slug(record['setup'])}-{record['run']}"
            comments = dict(enumerate(record["review"]["comments"], start=1))
            for at, point in enumerate(task["points"]):
                calls += [{"id": f"{run}/point-{at + 1}/comment-{number}", "asks": "raised", "point": point, "comment": comment, "judge": number in score["points"][at]}
                          for number, comment in comments.items() if comment["path"] == point["path"] or not comment["line"]]
            raised = {number for numbers in score["points"] for number in numbers}
            for number, comment in comments.items():
                changes = "" if number in raised else marking.later(place / "heads.git", task, comment["path"])
                if changes.strip():
                    calls.append({"id": f"{run}/comment-{number}", "asks": "backed", "comment": comment, "changes": changes, "judge": number in score["backed"]})
    return calls


def judge_sample(name, size=LABELS):
    """The judge's answers a person labels, drawn once with a fixed seed and kept: half that it said yes to and half no,
    as far as there are, in a mixed order. Each comes without the judge's answer and with no reviewer's name in its
    words, for a host to show: the point and the comment, or the comment and the later changes."""
    path = folder(name) / "judge-labels.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))["drawn"]
    calls, rng = judge_calls(name), random.Random(kept.SEED)
    yes, no = [one for one in calls if one["judge"]], [one for one in calls if not one["judge"]]
    drawn = rng.sample(yes, min(len(yes), size // 2))
    drawn += rng.sample(no, min(len(no), size - len(drawn)))
    rng.shuffle(drawn)
    drawn = [{**{key: value for key, value in one.items() if key != "judge"}, "comment": {**one["comment"], "body": judge.blind(one["comment"]["body"])}}
             for one in drawn]
    if drawn:  # one drawn before any review ran is not kept, so that the next draw finds the reviews there are then
        out.replace(path, {"drawn": drawn, "answers": {}})
    return drawn


def judge_answers(name):
    """The person's answers to the drawn questions so far, by question."""
    path = folder(name) / "judge-labels.json"
    return json.loads(path.read_text(encoding="utf-8"))["answers"] if path.is_file() else {}


def judge_label(name, call, answer):
    """Keep a person's answer to one drawn question: "yes", "no" or "not clear"."""
    if answer not in ("yes", "no", "not clear"):
        raise ValueError('an answer is "yes", "no" or "not clear"')
    path = folder(name) / "judge-labels.json"
    held = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"drawn": []}
    if call not in {one["id"] for one in held["drawn"]}:
        raise ValueError(f"{call} is not among the questions drawn for labels")
    out.replace(path, {**held, "answers": {**held["answers"], call: answer}})


def judge_agreement(name):
    """How often the person and the judge, as its answers stand now, agree on the drawn questions both decide. The
    judge is checked once every drawn question is labelled, at least LABELS where there are as many, and they agree
    on at least BAR percent."""
    path = folder(name) / "judge-labels.json"
    held = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"drawn": [], "answers": {}}
    now = {one["id"]: one["judge"] for one in judge_calls(name)} if held["answers"] else {}
    decided = [(answer == "yes", now[call]) for call, answer in held["answers"].items() if answer != "not clear" and call in now]
    agree = sum(person == judged for person, judged in decided)
    share = round(100 * agree / len(decided), 1) if decided else None
    return {"labelled": len(held["answers"]), "of": len(held["drawn"]), "decided": len(decided), "agree": agree, "share": share, "bar": BAR,
            "checked": bool(held["drawn"]) and len(held["answers"]) == len(held["drawn"]) and share is not None and share >= BAR}
