"""A reader for Claude Code's own session logs: it turns each session into AtKit's events, one session at a time.

Claude Code logs no "ready" claim. So the work a person asked for counts as one result, marked `implied`, where the
agent last stopped by itself before the person wrote again or the session ended. A turn the harness starts by itself
goes on with the same work. Work that changed no file gives no result, nor does work the agent was still doing when the
person wrote. A command sent to the background ends where the harness's notice says how it went. Names, times,
outcomes, command lines and the paths of written files are taken, and lines only as fingerprints: no prompt and no
file content goes into an event, except a commit's name read from the line `git commit` prints. `said` alone reads what
was said, to show it back to the person who said it and keep it nowhere."""

from datetime import datetime
import glob
import heapq
import json
import os
from pathlib import Path
import re
import shlex
import time

from atkit.events import checked
from atkit.kept import fingerprint, sketch

# Claude Code keeps its logs in its own folder, which CLAUDE_CONFIG_DIR can move.
HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
WRITERS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
QUESTIONS = frozenset({"AskUserQuestion", "ExitPlanMode"})  # the person answers them, and is not asked to allow anything
READERS = frozenset({"Read", "Grep", "Glob", "LS", "ToolSearch", "WebFetch", "WebSearch", "TodoWrite"})
# ponytail: a build or a test is found by the words of its command line. Add a tool's words here when it is missed.
CHECK = re.compile(r"\b(pytest|unittest|tox|nox|mvnw?|gradlew?|jest|vitest|ctest|tsc)\b|\b(npm|pnpm|yarn)\s+(run\s+)?(test|build|lint)\b"
                   r"|\b(cargo|go|dotnet|bazel)\s+(test|build|check|vet)\b|\bmake\b")
# The text a here-document hands a program, from the line after its mark to its end mark alone on a line: what the
# program reads, not commands. The rest of the mark's own line is still the command line.
# ponytail: a shell given such a text, as `bash <<EOF`, runs it; that is rare, and its checks are missed.
HEREDOC = re.compile(r"(<<-?[ \t]*(['\"]?)(\w+)\2)([^\n]*)\n(?:[^\n]*\n)*?[ \t]*\3[ \t]*(?=\n|\Z)")
COMMITTED = re.compile(r"^\[[^\]\n]* ([0-9a-f]{7,40})\]", re.MULTILINE)  # what `git commit` prints: [branch 4f2a9c1] subject
WRAPPERS = frozenset({"env", "time", "command", "sudo", "nice"})
# What can stand before the first command: `cd X &&`, `cd X;` or `cd X` on a line of its own, and a line of comment.
BEFORE = re.compile(r"^\s*(cd\s+[^;&|\n]+(&&|;|\n)|#[^\n]*\n)\s*")
SETTING = re.compile(r"[A-Za-z_]\w*\+?=")  # a variable being set
# A whole word that is a program, with its folders or without. The whole word is looked at, because the end of one that
# is not, such as a redirection, can be the name of a file.
PROGRAM = re.compile(r"(?:[^\s<>|&;()`/]*/)*(\w[\w.+-]*)", re.ASCII)
AGENTS = frozenset({"Agent", "Task", "Workflow"})  # they start agents whose own calls are not in this log
# What a command line can run and still change no file of the work: programs that only read, and what git shows, records
# or sends.
# ponytail: the usual ones, and no thought for a git hook that edits files. A line with any other program may have
# written. Add one only when none of its options writes or runs another program, or refuse those options too.
READING = frozenset("[ cat cd cmp cut diff echo egrep fgrep grep head ls nl printf pwd rg stat tail test tr true type wc which".split())
GIT = frozenset("add blame cat-file commit describe diff grep log ls-files ls-tree merge-base push rev-list rev-parse shortlog show status".split())
# What writes a file or runs a program. Git also takes the start of a long option's name, and -O in a row of short ones.
WRITING = ("--output", "--exec", "--ext-diff", "--open-files-in-pager", "--receive-pack")
# A test, a lint or a type check writes no file of the work unless an option tells it to. What changes while one runs,
# often for minutes, is another's doing: a person's, or another agent's at work in the same folder.
# ponytail: the usual runners, alone or after npx, npm, pnpm, yarn, uv run or python -m, and Maven's own phases. A
# package's script is taken by its name. Add one when its runs are read as writing.
TESTERS = frozenset("eslint jest mypy pytest tsc vitest".split())
SCRIPTS = frozenset("lint test typecheck".split())
PHASES = frozenset("clean compile install package test test-compile validate verify".split())
VALUED = frozenset("-T --threads -pl --projects -rf --resume-from -f --file -P --activate-profiles -s --settings".split())  # Maven's, with a word after
REWRITES = re.compile(r"--fix|--write|--update|-u$")
LEADS = frozenset("mvn mvnw npm npx pnpm yarn bunx uv python python3".split()) | TESTERS
# The next piece of a command line: a word with its quotes, or what stands between two words. A mark inside quotes or
# after a backslash is a part of its word. In $'...' a backslash means something else, so that is no piece.
PIECE = re.compile(r"""[ \t]*(?:(?P<mark>[();<>|&\n]+)|(?P<word>(?:[^\s();<>|&'"\\$]|\$(?!')|\\[^\r\n]|'[^']*'|"(?:[^"\\]|\\.)*")+))""", re.DOTALL)
# A quoted or escaped part of a command line. Each is read from its start, so a quote inside one never opens another.
# The first kind is a text given as "$(cat <<'EOF' ... EOF)", as a commit's message often is. The shell reads nothing in
# it, up to the first line that is its end mark alone, and only the closing bracket may follow that line. It must be a
# word of its own and no option.
# ponytail: bash 3.2, which macOS still has, can end such a text at a ) inside it and run what follows a quote after
# that. Newer shells do not, so the text is read as they read it.
PART = re.compile(r"""(?<!\S)["]\$\(cat <<'(?P<end>\w+)'\n(?!-)(?:(?!(?P=end)\n)[^\n]*\n)*(?P=end)\n\s*\)"(?![^\s;&|])|\\.|'[^']*'|"(?:[^"\\]|\\.)*["]""", re.DOTALL)
# What the shell runs or works out, in quotes too, unless it is only a variable's value.
WORKED_OUT = re.compile(r"`|\$[(\[]|\$\{(?!\w+\})")
# A word that the shell can turn into an option, or into more than one word.
UNCLEAR = re.compile(r"\$|-.*\$|.*\{.*(?:,|\.\.)", re.DOTALL)
LATER = 5  # how many of a person's messages after a result the judge reads
# The notice the harness sends when a command it ran in the background is over. The call's id and the status come first
# and are the harness's own; the summary after them quotes words the agent wrote, so the exit code is read at its end.
NOTICE = re.compile(r"<task-notification>.*?<tool-use-id>([^<]+)</tool-use-id>.*?<status>([^<]+)</status>(.*?)</task-notification>", re.DOTALL)
# What the harness puts around a person's own words in a message: reminders of its own, and marks of a reply.
ASIDE = re.compile(r"<system-reminder>.*?</system-reminder>|<!--.*?-->", re.DOTALL)
EXIT = re.compile(r"\(exit code (-?\d+)\)\s*</summary>")


def program(command):
    """The program a command line runs, by plain name, after what can stand before it and any variable settings. It is
    "unnamed" wherever that is not plain: a name is saved and shown, so it must never be another piece of the line."""
    while BEFORE.match(command):
        command = BEFORE.sub("", command, count=1)
    # The words are read one at a time, so a quote left open further on, as in a text the line holds, does no harm.
    words = shlex.shlex(command, posix=True)
    words.whitespace_split, words.commenters = True, ""
    try:
        for word in words:
            if word in WRAPPERS:
                continue
            if not SETTING.match(word):
                found = PROGRAM.fullmatch(word.rstrip(";"))
                return found[1] if found else "unnamed"
            if word.count("(") != word.count(")") or word.count("{") != word.count("}") or word.count("`") % 2:
                break  # the value runs a command or is a list, and goes on: the next word is a part of it
    except ValueError:  # a quote left open before the program
        pass
    return "unnamed"


def checks(command):
    """Whether a command line runs a build or a test, by its words outside the texts it hands a program."""
    return bool(CHECK.search(HEREDOC.sub(r"\1\4", command)))


def own(path):
    """Whether a file lies in Claude Code's own folder, with its sessions, memory, plans and settings: the agent's own
    notes, and no part of any work."""
    return Path(path).is_absolute() and Path(path).is_relative_to(HOME.parent)


def changes_nothing(command, checking=False):
    """Whether a command line plainly changes no file of the work. It may have written wherever that is not plain: with
    a program that is not listed, a command inside another, a function, a loop, a setting, or output to a file. With
    `checking`, a test, a lint or a type check changes nothing too."""
    command = PART.sub(lambda part: "text" if part["end"] else part[0], command).strip(" \t")
    # A here-document whose end mark is quoted is only text: the shell works nothing out in it. Any other is read on.
    command = HEREDOC.sub(lambda text: text[1] + text[4] if text[2] else text[0], command)
    if WORKED_OUT.search(command):
        return False
    lines, line, at = [], [], 0
    redirect = None  # what stands before the word that says where a program reads or writes
    here = None  # the folder a line of its own went to with cd, where a file named without its folder lies
    while at < len(command):
        piece = PIECE.match(command, at)
        if not piece:
            return False  # a quote left open, or a character that one shell reads in another way than the next
        mark, word, at = piece["mark"], piece["word"], piece.end()
        if redirect:
            # Nothing is kept of what goes to /dev/null, and 2>&1 only joins two outputs. A here-document's mark only
            # says where its text ends, and the agent's own folder holds its notes and no work.
            target = Path(os.path.expanduser(shlex.split(word)[0])) if word else None
            noted = target is not None and redirect in (">", ">>") and own(target if target.is_absolute() or not here else Path(here) / target)
            if not (word and redirect in ("<", "<<") or word == "/dev/null" and redirect in (">", ">>", "&>", "&>>") or word in ("1", "2") and redirect == ">&" or noted):
                return False
            redirect = None
        elif word:
            # A comment can hold a quote, which would hide the line after it.
            if word.startswith("#") or not line and word not in READING | {"git", "sed"} and not (checking and Path(word).name in LEADS):
                return False
            line += shlex.split(word)
        elif set(mark) & set("()<>"):
            redirect = mark
        else:
            if len(line) == 2 and line[0] == "cd":
                here = os.path.expanduser(line[1])
            lines.append(line)
            line = []
    lines = [one for one in [*lines, line] if one]
    return bool(lines) and not redirect and all(tests_only(one) if Path(one[0]).name in LEADS else harmless(one) for one in lines)


def tests_only(words):
    """Whether one command runs a test, a lint or a type check that writes no file of the work."""
    name, *rest = words
    name = Path(name).name
    if any(REWRITES.match(one) or UNCLEAR.match(one) for one in rest):
        return False
    if name in ("mvn", "mvnw"):
        # A number alone is a count of threads, or the 2 of 2>&1.
        goals = [one for at, one in enumerate(rest) if not one.startswith("-") and not one.isdigit() and not (at and rest[at - 1] in VALUED)]
        return bool(goals) and set(goals) <= PHASES
    if name in ("npx", "bunx"):
        name, *rest = rest or [""]
    elif name in ("npm", "pnpm", "yarn"):
        rest = rest[1:] if rest[:1] in (["run"], ["exec"]) else rest
        if rest[:1] and rest[0] in SCRIPTS:
            return True
        name, *rest = rest if rest and name != "npm" else [""]
    elif name == "uv" and rest[:1] == ["run"] or name.startswith("python") and rest[:1] == ["-m"]:
        name, *rest = rest[1:] or [""]
    return name in TESTERS and (name != "tsc" or "--noEmit" in rest)


def harmless(words):
    """Whether one listed command changes no file: none of its options writes one or runs another program."""
    name, *rest = words
    if name == "sed":  # only to print lines by their numbers
        return len(rest) > 1 and rest[0] == "-n" and bool(re.fullmatch(r"[\d$,;p]+", rest[1])) and not any(one.startswith("-") or UNCLEAR.match(one) for one in rest[2:])
    if name == "printf":  # -v sets a variable, such as the one that says where programs are
        return not rest or not (rest[0].startswith("-v") or UNCLEAR.match(rest[0]))
    if name not in ("git", "rg"):
        return True
    if any(map(UNCLEAR.match, rest)):
        return False
    options = [one.split("=")[0] for one in rest]
    if name == "rg":
        return not {"--pre", "--hostname-bin"} & set(options)
    while rest and rest[0] in ("--no-pager", "-P", "-C"):
        rest = rest[2 if rest[0] == "-C" else 1:]
    return bool(rest) and rest[0] in GIT and not any(re.match("-[^-]*O", one) or len(one) > 2 and any(writing.startswith(one) for writing in WRITING) for one in options)


def edited(outcome):
    """The lines an edit added and removed, as two sets of fingerprints, and the sketches of those it added, from what
    the log says of the edit. A file that was created has no patch: all of its lines were added."""
    added, removed = [], set()
    for hunk in outcome.get("structuredPatch") or ():
        for line in (hunk.get("lines") or ()) if isinstance(hunk, dict) else ():
            if isinstance(line, str) and line[:1] == "+":
                added.append(line[1:])
            elif isinstance(line, str) and line[:1] == "-":
                removed.add(fingerprint(line[1:]))
    if not added and not removed and isinstance(outcome.get("content"), str):
        added = outcome["content"].split("\n")
    sketches = {fingerprint(line): sketch(line) for line in added if fingerprint(line)}
    return set(sketches), removed - {None}, sketches


def touched(tool, target, outcome):
    """The files a call wrote, {path: what the log says of its edit}. A writing tool names its one file. For a command the
    harness lists the files that changed while it ran, and gives the patch of each it has room for."""
    if tool in WRITERS:
        return {target: outcome} if target else {}
    record = outcome.get("bashEditDiff")
    if not isinstance(record, dict):
        return {}
    found = {path: {} for name in ("changedFiles", "createdFiles", "deletedFiles") for path in record.get(name) or () if isinstance(path, str)}
    found.update({one["filePath"]: {"structuredPatch": one.get("hunks")} for one in record.get("files") or ()
                  if isinstance(one, dict) and isinstance(one.get("filePath"), str)})
    return found


def patched(outcome):
    """The text of an edit, as the lines of a patch: each marked "+", "-" or " ", and "@@" between two places in the file.
    A file that was created has no patch: all of its lines were added."""
    lines = []
    for hunk in outcome.get("structuredPatch") or ():
        if isinstance(hunk, dict):
            lines += ["@@"] * bool(lines) + [line for line in hunk.get("lines") or () if isinstance(line, str)]
    if not lines and isinstance(outcome.get("content"), str):
        lines = ["+" + line for line in outcome["content"].split("\n")]
    return lines


def changes(files):
    """A call's files and the lines it added and removed in them, as a call_end gives them. Fingerprints and sketches
    only: enough to tell whether a line is still there, or was edited a little, and not enough to read it."""
    if not files:
        return {}
    added, removed, sketches = {}, {}, {}
    for path, outcome in files.items():
        plus, minus, drawn = edited(outcome)
        if plus:
            added[path] = sorted(plus)
        if minus:
            removed[path] = sorted(minus)
        sketches.update(drawn)
    return {"files": sorted(files), **({"added": added, "sketches": sketches} if added else {}), **({"removed": removed} if removed else {})}


def read(*folders, days=None):
    """AtKit's events for every session file under projects folders, Claude Code's own by default. A session in two
    folders, such as a backup, is read once: each of its lines counts once. With `days`, only the sessions changed in
    the last that many days. ValueError when a folder is not there."""
    folders = [Path(folder) for folder in folders] or [HOME]
    for folder in folders:
        if not folder.is_dir():
            raise ValueError(f"{folder} is not a folder")
    return stream(folders, time.time() - days * 86400 if days else 0)


def stream(folders, since):
    sessions = {}
    for path in sorted(path for folder in folders for path in folder.rglob("*.jsonl")):
        sessions.setdefault(path.stem, []).append(path)
    for task, paths in sessions.items():
        if max(path.stat().st_mtime for path in paths) >= since:
            yield from session(task, paths)


def once(paths):
    """The lines of a session, from all its files, each once and in the order of their times. A session that moves to
    another folder can save its lines again, in the same file or in one in that folder, each with the name it had."""
    seen = set()
    for entry in heapq.merge(*map(entries, paths), key=lambda entry: str(entry["timestamp"])):
        name = entry.get("uuid")
        if name is None or name not in seen:
            seen.add(name)
            yield entry


def entries(path):
    """The lines of a session file that belong to the main conversation, parsed."""
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            # A session file holds many other kinds of line, some very large. Only these two are worth parsing.
            if '"type":"user"' not in line and '"type":"assistant"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue  # a line cut off by a crash
            if isinstance(entry, dict) and not entry.get("isSidechain") and isinstance(entry.get("message"), dict) and entry.get("timestamp"):
                yield entry


def copied(entry, task):
    """Whether a line of this session's files was copied there from another session. A session that is continued or
    forked starts a new file with the old one's lines in it, each still naming the session that logged it. Reading
    those as this session's would give the same work twice, so a line counts in its own session's files alone.
    ponytail: a copy whose own file is gone from the disk is not counted at all."""
    return entry.get("sessionId") not in (None, task)


def words(entry):
    """The text of a line's message, or None when it holds none."""
    content = entry["message"].get("content")
    if isinstance(content, str):
        return content
    texts = [str(block.get("text") or "") for block in content if isinstance(block, dict) and block.get("type") == "text"] if isinstance(content, list) else []
    return "\n".join(texts) if texts else None


def opening(entry):
    """The words of a line that starts a turn, or None for any other line. A turn starts with a line from the user's
    side that brings no tool's result back and is not a note the harness wrote for itself."""
    content = entry["message"].get("content")
    returned = isinstance(content, list) and any(isinstance(block, dict) and block.get("type") == "tool_result" for block in content)
    return None if entry.get("type") != "user" or entry.get("isMeta") or returned else words(entry)


def asked(entry):
    """Whether the person was asked to allow a call, from the line that ends it: "allowed" or "denied" where they were
    asked, False where a rule, the mode, a classifier or a hook decided alone, and None where the log does not say."""
    decision = entry.get("permissionDecision")
    if entry.get("toolDenialKind") == "user-rejected" or (isinstance(decision, dict) and decision.get("source") == "user_reject"):
        return "denied"
    if not isinstance(decision, dict):
        return None
    return "allowed" if str(decision.get("source")).startswith("user_") else False


def outcomes(text):
    """What a notice says of commands that ran in the background, as (the call's id, whether it failed). A command that
    was stopped has no outcome: it did not fail, and it did not pass."""
    for call, status, rest in NOTICE.findall(text):
        codes = EXIT.findall(rest)  # the last one is the harness's own, after any the agent's words speak of
        if status in ("completed", "failed"):
            yield call, int(codes[-1]) != 0 if codes else status == "failed"


def by_person(entry):
    """Whether a line that starts a turn is a new ask from a person, and not the harness going on by itself: with a
    notice that a background job has finished, a reminder, a monitor's event or a summary it wrote. A line that names
    its origin is believed. One that names none is a person's unless another mark says otherwise, as older logs name
    none."""
    origin = entry.get("origin")
    if isinstance(origin, dict) and origin.get("kind"):
        return origin["kind"] == "human"
    # A host that runs the agent through its SDK marks what it sends as "sdk": the words its person typed. What the host
    # makes up by itself it marks as its own, "host_synthetic".
    return not entry.get("isCompactSummary") and entry.get("promptSource") != "system" and entry.get("turnOrigin") in (None, "human", "sdk")


def spoken(task, folder=None):
    """What was said in a session, in order, as (turn, who, words): "person" for a message a person sent that starts a
    turn, "start" for what else starts one, and "agent" for the agent's own words. It is read only to show a person their
    own words, or for the judge when the person switches it on, and kept nowhere."""
    turns = 0
    for entry in once(sorted(Path(folder or HOME).rglob(glob.escape(task) + ".jsonl"))):
        start, old = opening(entry), copied(entry, task)
        if start is None:
            if entry.get("type") == "assistant" and not old and words(entry):
                yield turns, "agent", words(entry)
            continue
        # The lines copied from an earlier session start no turn of this one. They still say what was asked before it.
        turns += not old
        own = ASIDE.sub(" ", start).strip()  # the person's own words, without what the harness put around them
        # A reminder alone, or the harness going on by itself, is no person's message.
        yield turns, "person" if own and by_person(entry) else "start", own


def heard(spoken, turn):
    """What was said around a turn, each whole, as (asked, answered, next, began): the last message a person sent
    at or before the turn, the agent's closing words in it, the person's first message after it, and, where no person
    had asked, the words the task began with, as when another session starts one. Each is None where none was said."""
    asked = answered = after = began = None
    for number, who, said in spoken:
        if who == "agent":
            if number == turn:
                answered = said  # the last of them closes the turn
            continue
        if number <= turn:
            began = began or said or None
        if who != "person":
            continue
        if number > turn:
            after = said
            break
        asked = said
    return tuple(one.strip() if one is not None else None for one in (asked, answered, after, None if asked else began))


def followed(spoken, turn, until=None, most=LATER):
    """What a person asked for at or before a turn, and the messages they sent after it, the first `most` of them, all
    whole: what the judge reads. With `until`, the turn of the agent's next result, only the messages up to it: those
    after it are about later work."""
    asked, after = None, []
    for number, who, said in spoken:
        if who != "person":
            continue
        if number <= turn:
            asked = said
            continue
        if until is not None and number > until:
            break
        after.append(said)
        if len(after) == most:
            break
    return asked, after


def said(task, turn, folder=None):
    """What was said around a turn, as `heard` gives it, from the session's own log: to show a person their own words
    when they label a result by hand. All are None when the session is not found."""
    return heard(spoken(task, folder), turn)


def later(task, turn, until=None, folder=None):
    """What the person asked for, and their messages after a turn, whole, as `followed` gives them: for the judge."""
    return followed(spoken(task, folder), turn, until)


def wrote(task, folder=None):
    """What each call of a session wrote, in order, as (time, path, the lines of its patch): to show a person the lines a
    result wrote and what became of them. It is read only when they are shown, and kept nowhere."""
    calls = {}
    for entry in once(sorted(Path(folder or HOME).rglob(glob.escape(task) + ".jsonl"))):
        content = entry["message"].get("content")
        for block in content if isinstance(content, list) and not copied(entry, task) else ():
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and isinstance(block.get("input"), dict):
                target, command = block["input"].get("file_path"), str(block["input"].get("command") or "")
                # What changed while a command that writes nothing ran, something else wrote.
                calls[block.get("id")] = (block.get("name"), target if isinstance(target, str) else None,
                                          block.get("name") == "Bash" and changes_nothing(command, checking=True))
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
                tool, target, unchanged = calls.pop(block["tool_use_id"])
                outcome = entry.get("toolUseResult") if isinstance(entry.get("toolUseResult"), dict) else {}
                for path, done in ({} if block.get("is_error") or unchanged else touched(tool, target, outcome)).items():
                    lines = patched(done)
                    if lines:
                        yield datetime.fromisoformat(str(entry["timestamp"])), path, lines


def session(task, paths):
    """The events of one session, from all its files. Their name is the task, so they hold one task whatever their
    lines say."""
    turn, repo = 0, None
    wrote, commit, counted, calls = False, None, set(), {}
    running = set()  # the commands in the background whose outcome has not come yet
    began, decided = {}, {}  # when each call started, and whether the person was asked to allow it
    ended = None  # when, in which turn and where the agent last stopped by itself; None while it is at work

    def event(kind, at, **fields):
        return checked({"kind": kind, "task": task, "turn": turn, "at": at, **fields})

    def result():
        """What the agent did since the person's last message, as one result: it changed files and stopped by itself."""
        if wrote and ended:
            at, last, where = ended
            yield event("result", at, turn=last, ready=True, implied=True, **({"repo": where} if where else {}), **({"commit": commit} if commit else {}))

    for entry in once(paths):
        if copied(entry, task):
            continue
        at, message = entry["timestamp"], entry["message"]
        repo = entry.get("cwd") or repo
        content = message.get("content")
        blocks = [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []
        if entry.get("type") == "user":
            outcome = entry.get("toolUseResult") if isinstance(entry.get("toolUseResult"), dict) else {}
            for block in blocks:
                if block.get("type") != "tool_result" or block.get("tool_use_id") not in calls:
                    continue
                tool, committing, target, background, unchanged = calls.pop(block["tool_use_id"])
                failed = bool(block.get("is_error"))
                said = decided[block["tool_use_id"]] = False if tool in QUESTIONS else asked(entry)
                if said:
                    what = "command" if tool == "Bash" else "file" if tool in WRITERS else "other"
                    yield event("ask", began.get(block["tool_use_id"], at), id=block["tool_use_id"], what=what)
                    yield event("answer", at, id=block["tool_use_id"], outcome=said)
                if not failed and (background or outcome.get("backgroundTaskId")):
                    # The command went to the background, by the agent's wish or after waiting too long. This line only
                    # says that it started; the call ends where a notice says how it went.
                    running.add(block["tool_use_id"])
                    continue
                # The harness also records the files that changed while a command ran. Where the command plainly changes
                # nothing, as `git diff` or a test run does, something else changed them.
                # A call that wrote only the agent's own notes wrote no work.
                named = touched(tool, target, outcome)
                work = {path: done for path, done in named.items() if not own(path)}
                noted = bool(named) and not work
                changed = not noted and ((tool in WRITERS and not failed) or bool(outcome.get("bashEditDiff")) and not unchanged)
                wrote = wrote or changed
                if committing and COMMITTED.search(str(outcome.get("stdout") or "")):
                    commit = COMMITTED.search(str(outcome["stdout"])).group(1)
                # A search that found nothing ends with exit code 1. The tally counts that on its own, by the code.
                nothing = outcome.get("returnCodeInterpretation") == "No matches found"
                lines = changes(work) if changed else {}
                yield event("call_end", at, id=block["tool_use_id"], failed=failed, wrote=True if changed else False if unchanged or noted else None,
                            **({"exit": 1} if nothing else {}), **lines, **({} if said is None else {"asked": bool(said)}))
            if opening(entry) is not None:
                person = by_person(entry)
                if person:
                    # The person is back. A turn the harness starts by itself does not end the work: it goes on with it.
                    yield from result()
                    wrote, commit, ended = False, None, None
                turn += 1
                yield event("turn_start", at, provider="anthropic", started_by="person" if person else "automation",
                            harness_version=entry.get("version") if isinstance(entry.get("version"), str) else None)
                for call, failed in () if person else outcomes(opening(entry)):
                    if call in running:
                        running.discard(call)
                        said = decided.get(call)
                        yield event("call_end", at, id=call, failed=failed, wrote=None, **({} if said is None else {"asked": bool(said)}))
                if person:
                    yield event("message", at, mode="start")
        elif entry.get("type") == "assistant":
            for block in blocks:
                if block.get("type") != "tool_use" or not isinstance(block.get("id"), str) or block["id"] in calls:
                    continue
                began[block["id"]] = at
                inputs = block["input"] if isinstance(block.get("input"), dict) else {}
                command = str(inputs.get("command") or "")
                if block.get("name") == "Bash":
                    name, harmless_line = program(command), changes_nothing(command)
                    calls[block["id"]] = ("Bash", name == "git" and " commit" in command, None, bool(inputs.get("run_in_background")),
                                          harmless_line or changes_nothing(command, checking=True))
                    # Such a line can name a test tool, as a search or a commit's message does, and runs no test.
                    yield event("call_start", at, id=block["id"], type="command", name=name, line=command, check=checks(command) and not harmless_line)
                else:
                    # The path a writing tool was given stays in the events on this machine; no report copies it.
                    name = block.get("name")
                    calls[block["id"]] = (name, False, inputs.get("file_path") if isinstance(inputs.get("file_path"), str) else None, False, name in READERS)
                    yield event("call_start", at, id=block["id"], type="subagent" if name in AGENTS else "tool", name=str(name).split("__")[-1])
            usage = message.get("usage")
            if isinstance(usage, dict) and message.get("id") not in counted:  # one message can span several lines
                counted.add(message.get("id"))
                yield event("usage", at, model=message.get("model"), input=usage.get("input_tokens"), cached_input=usage.get("cache_read_input_tokens"),
                            output=usage.get("output_tokens"))
            stopped = message.get("stop_reason") == "end_turn"
            if stopped:
                yield event("turn_end", at, outcome="completed")
            # Every line of a message that ends a turn says so. Any other line means the agent is at work again.
            ended = (at, turn, repo) if stopped else None
    yield from result()
