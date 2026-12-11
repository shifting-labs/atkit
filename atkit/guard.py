"""Guard: what a permission policy would let through. A policy is a set of allow rules, each naming the words a command
starts with, and of deny rules that win over them. A command line is covered only when every command in it is allowed,
and never when it can run more than its words say: through command or process substitution, a subshell, or a
variable set in front of a command. Each line is also given the risks a person may want to look at again. A risk is a
label for a closer look, never a judgement that a line is safe. Lines are read in memory: Guard reports names and
counts only."""

from collections import defaultdict
from datetime import timezone
import fnmatch
from itertools import dropwhile
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex

NEVER = re.compile(r"\$\(|`|<\(|>\(")  # the line runs what its words do not say
SET = re.compile(r"[A-Za-z_]\w*=")
RISKS = ("writes outside the workspace", "network", "deletes", "runs another command")
WRITE_LAST = frozenset({"cp", "mv", "ln", "install", "rsync"})  # they write to their last argument
WRITE_ALL = frozenset({"tee", "touch", "mkdir"})
NETWORK = frozenset({"curl", "wget", "ssh", "scp", "sftp", "ftp", "nc", "telnet", "gh"})
FETCHES = {"git": {"push", "pull", "fetch", "clone"}, "npm": {"install", "i", "ci", "add"}, "pnpm": {"install", "i", "add"}, "yarn": {"install", "add"},
           "pip": {"install", "download"}, "pip3": {"install", "download"}, "brew": {"install", "upgrade"}, "cargo": {"install"}, "go": {"get", "install"}}
DELETES = frozenset({"rm", "rmdir", "unlink", "shred"})
RUNS = frozenset({"eval", "exec", "xargs", "sudo", "env", "nohup", "timeout", "watch", "nice", "time", "command", "source", ".", "parallel"})
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "fish"})


def claude_settings():
    """Claude Code's own settings file for the person, where its allow and deny rules are kept."""
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"


def policy(*paths):
    """The rules of one or more policy files, as {"allow": [...], "deny": [...]}. A file is either Claude Code's settings,
    whose Bash rules are read, or plain text with one allow rule per line, such as `git status`. ValueError says what is
    wrong with a file."""
    found = {"allow": [], "deny": []}
    for path in paths:
        try:
            text = Path(path).expanduser().read_text(encoding="utf-8")
        except OSError as wrong:
            raise ValueError(f"cannot read the policy {path}: {wrong.strerror}") from None
        try:
            settings = json.loads(text)
        except ValueError:
            settings = None
        if isinstance(settings, dict):
            rules = settings.get("permissions") if isinstance(settings.get("permissions"), dict) else {}
            for kind in found:
                found[kind] += [rule for one in rules.get(kind) or [] if isinstance(one, str) and (rule := claude(one))]
            continue
        for number, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if line and not line.startswith("#"):
                try:
                    found["allow"].append(("prefix", tuple(shlex.split(line))))
                except ValueError:
                    raise ValueError(f"{path}:{number}: an unclosed quote") from None
    return found


def claude(text):
    """One of Claude Code's rules as Guard reads it, or None for a rule that is not about commands. `Bash` alone allows
    every command, `Bash(git log:*)` the commands that start with those words, a `*` elsewhere stands for any text, and
    any other rule allows exactly its command."""
    found = re.fullmatch(r"Bash(?:\((.*)\))?", text.strip(), re.DOTALL)
    if not found:
        return None
    inner = (found[1] or "*").strip()
    try:
        if inner.endswith(":*"):
            return ("prefix", tuple(shlex.split(inner[:-2])))
        if inner == "*":
            return ("prefix", ())
        return ("glob", inner) if "*" in inner else ("exact", tuple(shlex.split(inner)))
    except ValueError:
        return None  # a rule with an unclosed quote matches nothing


def commands(line):
    """The commands of a line, each as {"words", "writes"}: its words, and the files its redirections write. None where the
    line can run what its words do not say, or cannot be read."""
    if NEVER.search(line):
        return None
    lexer = shlex.shlex(line.replace("\n", ";"), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return None  # an unclosed quote
    found, words, writes, target = [], [], [], None
    for token in tokens:
        if set(token) <= set("();<>|&") and ("(" in token or ")" in token):
            return None  # a subshell, or a function defined in the line; a quoted ( is a word
        if set(token) <= set(";&|"):
            found.append({"words": words, "writes": writes})
            words, writes = [], []
        elif set(token) <= set("<>&|"):
            if words and words[-1].isdigit():
                words.pop()  # the stream a redirection names, as 2 in 2>
            # What a redirection names is not one of the command's words: a file it writes, a file or a here-document's
            # end it reads, or a stream, as in >&2.
            target = "stream" if token.endswith("&") else "write" if ">" in token else "read"
        elif target:
            if target == "write":
                writes.append(token)
            target = None
        else:
            words.append(token)
    found.append({"words": words, "writes": writes})
    found = [one for one in found if one["words"] or one["writes"]]
    if any(one["words"] and SET.match(one["words"][0]) for one in found):
        return None
    return found


def allowed(rules, words):
    """Whether a command, as its words, matches any of these rules."""
    for kind, value in rules:
        if kind == "prefix" and tuple(words[:len(value)]) == value:
            return True
        if kind == "exact" and tuple(words) == value:
            return True
        if kind == "glob" and fnmatch.fnmatchcase(" ".join(words), value):
            return True
    return False


def covered(rules, line):
    """Whether a policy allows a command line as a whole."""
    found = commands(line)
    return bool(found) and all(one["words"] and allowed(rules["allow"], one["words"]) and not allowed(rules["deny"], one["words"]) for one in found)


def outside(path):
    """Whether a path a command writes leaves the folder it runs in. ponytail: by its spelling alone, an absolute path, a
    home folder or a way up; a link inside the folder that points out is not followed."""
    return (path.startswith(("/", "~")) and not path.startswith("/dev/")) or ".." in PurePosixPath(path).parts


def risks(line):
    """The risks of a command line, as labels of RISKS. A line Guard cannot read runs another command."""
    found = commands(line)
    if found is None:
        return {"runs another command"}
    labels = set()
    for one in found:
        labels |= labelled(one["words"] or [""], one["writes"])
    return labels


def labelled(words, writes=()):
    """The risks of one command, as its words and the files its redirections write. The command that a wrapper such as
    sudo, xargs or timeout runs is looked at too, after the wrapper's own options and settings."""
    program, rest = PurePosixPath(words[0]).name, words[1:]
    plain = [word for word in rest if not word.startswith("-")]
    written = [*writes, *(plain[-1:] if program in WRITE_LAST else plain if program in WRITE_ALL else [])]
    written += [word[3:] for word in rest if program == "dd" and word.startswith("of=")]
    labels = {"writes outside the workspace"} if any(outside(path) for path in written) else set()
    # ponytail: the first plain word is taken as the subcommand, so `git -C dir push` is not seen as network
    if program in NETWORK or (plain[:1] and plain[0] in FETCHES.get(program, ())):
        labels.add("network")
    if program in DELETES or (program == "git" and plain[:1] in (["clean"], ["rm"])) or (program == "find" and "-delete" in rest):
        labels.add("deletes")
    if (program in SHELLS and "-c" in rest) or (program == "find" and {"-exec", "-execdir", "-ok"} & set(rest)):
        labels.add("runs another command")
    if program in RUNS:
        inner = list(dropwhile(lambda word: word.startswith("-") or "=" in word or re.fullmatch(r"\d+[smhd]?", word), rest))
        if inner:
            labels |= {"runs another command"} | labelled(inner)
    return labels


class Replay:
    """Replays a policy on a stream of events as they go by. For each program: its command lines, those the policy covers,
    and the risks among those. For the asks to the person: how many there were, by what they were about and how they
    were answered; and of those about commands, the ones the policy would answer by itself, the seconds from each of those
    to its call's end, the ones the person denied that it allows, and the risks among those it answers. Whether a call
    asked the person is known only where a log says: `known` counts those calls."""

    def __init__(self, rules):
        self.rules = rules
        self.rows = defaultdict(lambda: {"lines": 0, "covered": 0, **{label: 0 for label in RISKS}})
        self.unread = 0  # command calls whose line the log did not give
        self.asks = defaultdict(int)  # {(what, outcome): count}
        self.answered = {"asks": 0, "seconds": 0.0, "denied": 0, **{label: 0 for label in RISKS}}
        self.known = 0
        self.task, self.lines, self.open = None, {}, {}

    def add(self, event):
        if event["task"] != self.task:
            self.task, self.lines, self.open = event["task"], {}, {}
        kind = event["kind"]
        if kind == "call_start" and event.get("type") == "command":
            line = event.get("line")
            if not isinstance(line, str):
                self.unread += 1
                return
            self.lines[event["id"]] = line
            row = self.rows[str(event.get("name") or "unnamed")]
            row["lines"] += 1
            if covered(self.rules, line):
                row["covered"] += 1
                for label in risks(line):
                    row[label] += 1
        elif kind == "call_end" and "asked" in event:
            self.known += 1
        elif kind == "ask":
            self.open[event.get("id")] = event
        elif kind == "answer" and event.get("id") in self.open:
            ask = self.open.pop(event["id"])
            self.asks[(str(ask.get("what") or "other"), str(event.get("outcome") or "not known"))] += 1
            line = self.lines.get(ask["id"]) if ask.get("what") == "command" else None
            if line is not None and covered(self.rules, line):
                self.answered["asks"] += 1
                self.answered["seconds"] += max(0.0, (event["at"] - ask["at"]).total_seconds())
                self.answered["denied"] += event.get("outcome") == "denied"
                for label in risks(line):
                    self.answered[label] += 1

    def table(self):
        """{program: {"lines", "covered", and a count for each risk}}, the most lines first."""
        return dict(sorted(self.rows.items(), key=lambda item: (-item[1]["lines"], item[0])))


class Records:
    """The change record, made as the events go by: for each result the agent called ready, what made it and what a
    person allowed on the way. Each record holds names, counts and times: the models that answered, the effort, the
    setup's name, the harness's version, the asks since the task's last result by what they were about and how they were
    answered, the commit the work started from where the events give it, and the result's commit. No path and no line."""

    FORMAT, VERSION = "atkit-record", 1

    def __init__(self):
        self.made, self.task = [], None

    def add(self, event):
        if event["task"] != self.task:
            self.task, self.facts, self.models, self.open, self.asks = event["task"], {}, set(), {}, defaultdict(int)
        kind = event["kind"]
        if kind == "turn_start":
            self.facts.update({key: event[key] for key in ("effort", "setup", "harness_version", "base") if event.get(key) is not None})
            if event.get("model"):
                self.models.add(event["model"])
        elif kind == "usage":
            if event.get("model"):
                self.models.add(event["model"])
            if event.get("effort"):
                self.facts["effort"] = event["effort"]
        elif kind == "ask":
            self.open[event.get("id")] = str(event.get("what") or "other")
        elif kind == "answer" and event.get("id") in self.open:
            self.asks[f"{self.open.pop(event['id'])} {event.get('outcome')}"] += 1
        elif kind == "result" and event.get("ready"):
            self.made.append({"format": self.FORMAT, "version": self.VERSION, "task": event["task"], "turn": event["turn"],
                              "at": event["at"].astimezone(timezone.utc).isoformat().replace("+00:00", "Z"), "models": sorted(self.models),
                              **{key: self.facts.get(key) for key in ("effort", "setup", "harness_version", "base")}, "asks": dict(sorted(self.asks.items())),
                              "commit": event.get("commit"), "implied": bool(event.get("implied"))})
            self.models, self.asks = set(), defaultdict(int)


def keep(records, path):
    """Append the records the file does not hold yet, one JSON line each, and return how many were added. A record is
    known again by its task, turn and time, so reading the same logs twice adds nothing twice; no line is rewritten."""
    path = Path(path)
    seen = set()
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                one = json.loads(line)
                seen.add((one["task"], one["turn"], one["at"]))
            except (ValueError, KeyError, TypeError):
                continue  # a line cut short by a stop is left as it is
    fresh = [one for one in records if (one["task"], one["turn"], one["at"]) not in seen]
    if fresh:
        path.parent.mkdir(parents=True, exist_ok=True)
        cut = path.is_file() and path.stat().st_size and not path.read_bytes().endswith(b"\n")
        with path.open("a", encoding="utf-8") as written:
            written.write("\n" * bool(cut))  # a line a stop cut short stays apart from the next record
            written.writelines(json.dumps(one) + "\n" for one in fresh)
    return len(fresh)
