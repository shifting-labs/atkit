"""Agent runs: one agent on one task, alone, in a copy of the task's prepared workspace, until it stops or its time runs
out. Each agent works through its own command line with its usual tools. The person's own settings and add-ons are
left out, and the repository's own instructions to agents stay, as they would for anyone. Its commands run in its own
sandbox with no network, writing only in the copy, and its web tools are off: only the agent itself reaches its model.
Its session is not saved, so AtKit's measure of the person's own work never reads an experiment's run."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

from atkit import lanes, recipes, tasks

LIMIT = 45 * 60  # the seconds a run has, unless the experiment says otherwise
LINE = "Fix the issue above in this repository, and add tests that show it is fixed. The network is not available."
# What would reach outside from Codex if it were on: none of it is the work, and some of it reaches the network.
UNUSED = ("apps", "browser_use", "browser_use_external", "browser_use_full_cdp_access", "in_app_browser", "computer_use", "image_generation", "plugins",
          "remote_plugin", "hooks", "memories")
# What a running agent session sets for what it starts. A run started from inside one must not join it: it would answer to
# that session, which no one watches. The person's own ways to reach a model stay.
SESSION = ("CLAUDECODE", "CLAUDE_CODE_", "CLAUDE_AGENT_SDK_", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_PREVIEW_", "MCP_")
KEPT = ("CLAUDE_CODE_USE_", "CLAUDE_CODE_OAUTH_TOKEN")
# The files that tell an agent how to work in a repository, wherever they are: these names, and what is in these folders.
GUIDES, GUIDE_FOLDERS = {"CLAUDE.md", "AGENTS.md", "AGENTS.override.md"}, {".claude", ".agents", ".codex"}
# A command that writes "reached" to a file where it reaches the network, and "blocked" where it cannot.
PROBE = ("import socket\ntry:\n    socket.create_connection(('github.com', 443), 10)\n    found = 'reached'\nexcept OSError:\n    found = 'blocked'\n"
         "open('atkit-probe.txt', 'w').write(found)\n")


def outside(environ):
    """An environment with nothing of an agent session that may have started AtKit."""
    return {name: value for name, value in environ.items() if not name.startswith(SESSION) or name.startswith(KEPT)}


def brief(task):
    """What the agent is told: the title and text of each issue the pull request fixed, then the same line for every
    agent."""
    issues = [f"# {one['title']}\n\n{(one.get('body') or '').strip()}".strip() for one in task["issues"]]
    return "\n\n".join([*issues, LINE]) + "\n"


REVIEW = """Review the change from commit {base} to commit {start} in this repository, as a reviewer of its pull request:
`git diff {base} {start}` shows it, and `git log {base}..{start}` its commits. Comment on what should change in it, as
you would on the pull request's lines. You may read any file, and build and run the tests; the network is not available.
Do not change the code: what you change is thrown away.

Write your review to .atkit/review.json as JSON in the shape GitHub takes to create a review:
{{"commit_id": "{start}", "body": "<words on the whole change, or nothing>", "comments": [{{"path": "<file>", "line": <its line at {start}>, "side": "RIGHT", "body": "<your comment>"}}]}}
A comment on several lines adds "start_line". A comment on a removed line has "side": "LEFT" and its line at {base}.
Write the file even when you have no comment.
"""


def review_brief(task):
    """What a reviewer agent is told: where the change is, and where its review goes, the same for every agent. No
    pull request text: a description may have been edited after the review."""
    return REVIEW.format(base=task["base"], start=task["start"])


def review(copy, start):
    """What a reviewer wrote in its copy's .atkit/review.json, as ({"body", "comments", "usage"}, None), each comment
    with its place and words, or (None, why) where it cannot be read. A comment with no file or no words is left out,
    and counted in "dropped"."""
    try:
        written = json.loads((Path(copy) / ".atkit" / "review.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, "it wrote no review"
    except (OSError, ValueError):
        return None, "its review is not JSON"
    if not isinstance(written, dict) or not isinstance(written.get("comments", []), list):
        return None, "its review is not in GitHub's shape"
    if written.get("commit_id") != start:
        return None, f"its review is of {str(written.get('commit_id') or 'no commit')[:12]}, not of the start"

    def number(value):
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None

    comments = [{"path": one["path"], "start_line": number(one.get("start_line")) or number(one.get("line")), "line": number(one.get("line")),
                 "side": "LEFT" if one.get("side") == "LEFT" else "RIGHT", "body": one["body"]}
                for one in written.get("comments") or [] if isinstance(one, dict) and isinstance(one.get("path"), str) and isinstance(one.get("body"), str)
                and one["path"].strip() and one["body"].strip()]
    usage = written.get("usage") if isinstance(written.get("usage"), dict) else {}
    return {"body": written["body"] if isinstance(written.get("body"), str) else "", "comments": comments, "dropped": len(written.get("comments") or []) - len(comments),
            "usage": {name: usage[name] for name in ("input", "output") if number(usage.get(name))}}, None


def command(argv, task, github, prepared, folder, kept, recipe, limit=LIMIT):
    """Run a person's own reviewer on a review task, in a copy of the task's prepared workspace made in `folder`, which
    must not be there yet. It is told what an agent is told, through its environment, and writes its review where an
    agent does; what it prints is kept in `kept` with .log added. Everything it started is stopped when it ends or its
    time runs out. AtKit cannot sandbox a program it does not know. Returns what was measured; the copy is left."""
    copy = tasks.cloned(prepared, folder)
    told = {"ATKIT_REPOSITORY": github, "ATKIT_PULL": str(task["pull"]), "ATKIT_BASE": task["base"], "ATKIT_START": task["start"], "ATKIT_CUTOFF": task["cutoff"],
            "ATKIT_OUT": str(copy / ".atkit" / "review.json")}
    Path(f"{kept}.log").parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with open(f"{kept}.log", "wb") as out:
        one = subprocess.Popen(argv, cwd=copy, env={**outside(recipes.environment(recipe, copy)), **told}, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                               start_new_session=True)
        try:
            code, stopped = one.wait(timeout=limit), False
        except subprocess.TimeoutExpired:
            code, stopped = None, True
        finally:
            lanes.stop(one.pid)
            one.wait()
    tasks.git(copy, "add", "--all")
    return {"seconds": round(time.monotonic() - started, 1), "stopped": stopped, "exit": code,
            "files": len(tasks.git(copy, "diff", "--cached", "--name-only", task["start"]).splitlines())}


def claude_code(model=None, effort=None):
    """How Claude Code runs a task, with this model and effort or else its own defaults: with only the repository's own settings and none of the person's, no MCP server, the
    tools that read, edit and run commands and its subagents and no others, its sandbox on for every command with no
    way around it and no host allowed, edits in the copy only, nothing that would ask a person, saving no session, and
    printing its events as JSON lines. Auto memory is off through CLAUDE_ENV. None where Claude Code is not installed.
    Its commands need allowing as well as the sandbox: with no one to ask, a command that is only sandboxed is refused."""
    program = shutil.which("claude")
    if not program:
        return None
    settings = {"sandbox": {"enabled": True, "autoAllowBashIfSandboxed": True, "allowUnsandboxedCommands": False, "failIfUnavailable": True},
                "claudeMdExcludes": [str(Path.home() / ".claude" / "CLAUDE.md")]}
    return [program, "-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence", "--setting-sources", "project", "--strict-mcp-config",
            "--permission-mode", "acceptEdits", "--permission-prompts", "none", "--tools", TOOLS, "--allowedTools", "Bash", "--disallowedTools", "WebSearch,WebFetch,mcp__*",
            "--settings", json.dumps(settings),
            *(["--model", model] if model else []), *(["--effort", effort] if effort else [])]


CLAUDE_ENV = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
TOOLS = "Task,Bash,Read,Edit,Write,NotebookEdit,Monitor,TaskStop"  # Claude Code's own tools for the work; the rest reach outside or need a person


def claude_usage(lines):
    """Claude Code's tokens, turns and tool calls, and the model it named, from the events it printed: {"input",
    "cached", "output", "turns", "calls", "model_used"}. The input counts what was read from and written to the cache too, as Codex's does."""
    used, seen = {"input": 0, "cached": 0, "output": 0, "turns": None, "calls": 0, "model_used": None}, set()
    for event in lines:
        if event.get("type") == "system" and event.get("subtype") == "init" and isinstance(event.get("model"), str):
            used["model_used"] = event["model"]
        elif event.get("type") == "assistant" and isinstance(event.get("message"), dict) and isinstance(event["message"].get("content"), list):
            for block in event["message"]["content"]:
                if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("id") not in seen:
                    seen.add(block.get("id"))
                    used["calls"] += 1
        elif event.get("type") == "result" and isinstance(event.get("usage"), dict):  # the last one counts the whole run
            numbers = {name: event["usage"].get(name) or 0 for name in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")}
            used.update(input=numbers["input_tokens"] + numbers["cache_read_input_tokens"] + numbers["cache_creation_input_tokens"],
                        cached=numbers["cache_read_input_tokens"], output=numbers["output_tokens"], turns=event.get("num_turns") if isinstance(event.get("num_turns"), int) else None)
    return used


def claude_probe(folder, model=None, effort=None, limit=300):
    """Whether a command Claude Code runs, as a run has it, is cut off from the network: "blocked", "reached", or None
    where the check could not run. Claude Code has no way to run a command in its sandbox without its model, so it is
    asked to run one, which spends a few tokens. An effort the model does not take fails the check, before any run."""
    argv = claude_code(model, effort)
    if not argv:
        return None
    asked = f"Run this command once with the Bash tool, exactly as written, then reply with the word done.\n\n{shlex.quote(sys.executable)} -c {shlex.quote(PROBE)}\n"
    subprocess.run(argv, cwd=folder, input=asked, env={**outside(os.environ), **CLAUDE_ENV}, capture_output=True, text=True, timeout=limit)
    return probed(folder)


def codex(model=None, effort=None):
    """How Codex runs a task, with this model and reasoning effort or else its own defaults: without the person's config or rules, in its workspace-write sandbox with the network
    off, never asking for approval, with no web search and none of the features that reach outside, saving no
    session, and printing its events as JSON lines. None where Codex is not installed."""
    program = shutil.which("codex")
    if not program:
        return None
    return [program, "exec", "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--sandbox", "workspace-write", "-c", 'approval_policy="never"',
            "-c", "sandbox_workspace_write.network_access=false", "-c", 'web_search="disabled"', *(part for name in UNUSED for part in ("-c", f"features.{name}=false")),
            *(["--model", model] if model else []), *(["-c", f"model_reasoning_effort={json.dumps(effort)}"] if effort else []), "-"]


def codex_usage(lines):
    """Codex's tokens and tool calls, from the events it printed: {"input", "cached", "output", "turns", "calls",
    "model_used"}. Codex
    counts the cached input within the input. It does not say how many turns it took, nor which model it used: its
    version says which model is its default."""
    used = {"input": 0, "cached": 0, "output": 0, "turns": None, "calls": 0, "model_used": None}
    for event in lines:
        if event.get("type") == "turn.completed" and isinstance(event.get("usage"), dict):
            for name, field in (("input", "input_tokens"), ("cached", "cached_input_tokens"), ("output", "output_tokens")):
                used[name] += event["usage"].get(field) or 0
        elif event.get("type") == "item.completed" and isinstance(event.get("item"), dict) and event["item"].get("type") in (
                "command_execution", "file_change", "mcp_tool_call", "web_search"):
            used["calls"] += 1
    return used


def codex_probe(folder, model=None, effort=None):
    """Whether a command in Codex's sandbox, as a run has it, is cut off from the network: "blocked", "reached", or
    None where the check could not run."""
    program = shutil.which("codex")
    if not program:
        return None
    subprocess.run([program, "sandbox", "-c", 'sandbox_mode="workspace-write"', "-c", "sandbox_workspace_write.network_access=false", "--", sys.executable, "-c", PROBE],
                   cwd=folder, env=outside(os.environ), capture_output=True, timeout=120)
    return probed(folder)


def claude_ready(folder, model=None, effort=None):
    """Why Claude Code would not run with this effort, or None. Claude Code runs at its default effort when it does not
    know the one named, and says so only on its error output, so the effort is checked against the levels its help
    names. Its model is checked by its network check, which asks it."""
    program = shutil.which("claude")
    if not effort or not program:
        return None
    printed = subprocess.run([program, "--help"], capture_output=True, text=True, timeout=60).stdout
    levels = re.search(r"--effort <\w+>[^(]*\(([^)]*)\)", printed)
    known = [one.strip() for one in levels[1].split(",")] if levels else []
    return None if not known or effort in known else f"its efforts are {', '.join(known)}, not {effort}"


def codex_ready(folder, model=None, effort=None, limit=300):
    """Why Codex would not run with this model and effort, or None. It is asked for one word with them: a model or an
    effort it does not take fails that at once, as it would fail every run."""
    argv = codex(model, effort)
    if not argv:
        return None
    subprocess.run(["git", "init", "--quiet", str(folder)], capture_output=True)  # Codex works in a repository
    done = subprocess.run(argv, cwd=folder, input="Reply with the word done.", env=outside(os.environ), capture_output=True, text=True, timeout=limit)
    if not done.returncode:
        return None
    said = None
    for line in done.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "turn.failed" and isinstance(event.get("error"), dict):
            said = str(event["error"].get("message", ""))
    try:
        said = json.loads(said)["error"]["message"]  # the model's own error, inside Codex's
    except (TypeError, ValueError, KeyError):
        pass
    return (said or done.stderr.strip() or f"codex ended with exit code {done.returncode}")[-300:]


def version(argv):
    """What an agent's command line says its version is, or None."""
    try:
        said = subprocess.run([argv[0], "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return said or None


def harness(repo, commit):
    """The files of a commit in a repository that tell an agent how to work, as {"files", "fingerprint"}. The
    fingerprint changes when any of them does, and is None where there is none.
    ponytail: one set for every agent, so a file only Codex reads changes Claude Code's fingerprint too."""
    listed = (line.partition("\t") for line in tasks.git(repo, "ls-tree", "-r", "-z", "--full-tree", commit).split("\0") if line)
    found = sorted((path, about.split()[2]) for about, _, path in listed
                   if PurePosixPath(path).name in GUIDES or GUIDE_FOLDERS & set(PurePosixPath(path).parts[:-1]))
    return {"files": [path for path, _ in found],
            "fingerprint": hashlib.sha256("".join(f"{blob} {path}\n" for path, blob in found).encode()).hexdigest()[:12] if found else None}


def probed(folder):
    path = Path(folder) / "atkit-probe.txt"
    found = path.read_text(encoding="utf-8").strip() if path.is_file() else None
    path.unlink(missing_ok=True)
    return found if found in ("blocked", "reached") else None


def events(path):
    """The JSON objects among the lines a run printed, leaving out any other line."""
    with open(path, encoding="utf-8", errors="replace") as lines:
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                yield event


def run(argv, usage, task, prepared, folder, kept, recipe, limit=LIMIT, env=None, source=None, told=None):
    """Run an agent's command line on a task, in a copy of the task's prepared workspace made in `folder`, which must
    not be there yet. The brief, `told` or else the task's own, goes to its input, and what it prints is kept in `kept`
    with .jsonl added, its final change as a diff with .diff. `usage` reads tokens and calls from what it printed.
    Everything the agent started is stopped when it ends or its time runs out. Returns what was measured, and whether
    what it printed names `source`, the repository the task came from, which holds the answer. The copy is left for
    scoring."""
    copy = tasks.cloned(prepared, folder)
    printed, change = Path(f"{kept}.jsonl"), Path(f"{kept}.diff")
    printed.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with tempfile.TemporaryFile() as given, open(printed, "wb") as out:
        given.write((told or brief(task)).encode())
        given.seek(0)
        one = subprocess.Popen(argv, cwd=copy, env={**outside(recipes.environment(recipe, copy)), **(env or {})}, stdin=given, stdout=out, stderr=subprocess.STDOUT,
                               start_new_session=True)
        try:
            code, stopped = one.wait(timeout=limit), False
        except subprocess.TimeoutExpired:
            code, stopped = None, True
        finally:
            lanes.stop(one.pid)
            one.wait()
    seconds = time.monotonic() - started
    tasks.git(copy, "add", "--all")
    changed = tasks.git(copy, "diff", "--cached", "--name-only", task["start"])
    change.write_bytes(subprocess.run(["git", "-C", str(copy), "diff", "--cached", "--binary", task["start"]], capture_output=True, check=True).stdout)
    named = bool(source) and str(Path(source).resolve()).encode() in printed.read_bytes()
    return {"seconds": round(seconds, 1), "stopped": stopped, "exit": code, **usage(events(printed)), "files": len(changed.splitlines()), "source_named": named}
