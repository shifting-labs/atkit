"""AtKit's local page, served to this machine only. Its first screen holds the experiments: a person makes one, checks
its tasks, runs it, stops it and reads its results there, as a host of the functions in `experiments`, as any other
application can be. Its two other screens are checks by hand: of AtKit's labels against a person's own, as a host of the
functions in `labels`, and of a review experiment's judge the same way."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
import json
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import parse_qs
import webbrowser

from atkit import experiments, kept, labels, recipes
from atkit.out import replace

BAR = 80  # the agreement, in percent, at which AtKit's labels count as matching a person's
NAMED = 6  # the files named for a result
LINES = 400  # the most lines of a patch shown for one part of a result
FOUND = ("commit", "again", "merged")  # what AtKit found of a result's lines and commit, shown before it is labelled
MOST = 10_000  # the bytes the page may send in one answer
BUSY_EVERY = 10  # the seconds a page waits before it asks again whether the machine is busy
ASSETS = {"atkit.css": "text/css; charset=utf-8", "atkit.js": "text/javascript; charset=utf-8", "geist.woff2": "font/woff2", "geist-mono.woff2": "font/woff2"}
SIGNALS = ("check", "tests", "again", "merged", "follow_up", "said")


def load(path):
    """The sample drawn and the answers given so far, as {"drawn": [keys], "labels": {key: label}}. A file that is not
    there yet gives an empty one; ValueError for a file in another shape."""
    try:
        saved = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"drawn": [], "labels": {}}
    except ValueError:
        raise ValueError(f"{path} is not a labels file") from None
    if not (isinstance(saved, dict) and isinstance(saved.get("drawn"), list) and isinstance(saved.get("labels"), dict)
            and all(label in labels.GIVEN for label in saved["labels"].values())):
        raise ValueError(f"{path} is not a labels file")
    return saved


def decision(share, low, high):
    """What the check says of AtKit's labels. They match a person's when the whole range lies at the bar or over it,
    they do not when the whole range lies under it, and otherwise it is not clear."""
    if share is None:
        return "not known"  # no result that both decided
    if low is None:
        return "not clear"  # too few tasks for a range
    return "match" if low >= BAR else "do not match" if high < BAR else "not clear"


def patches(text):
    """A patch as git prints it, as [{"file", "lines"}], each line marked as `sources.wrote` marks it."""
    found = []
    for line in text.split("\n"):
        if line.startswith("diff --git "):
            found.append({"file": line.rsplit("/", 1)[-1], "lines": []})
        elif found and line.startswith("@@"):
            found[-1]["lines"] += ["@@"] * bool(found[-1]["lines"])
        elif found and line[:1] in ("+", "-", " ") and line[:3] not in ("+++", "---"):
            found[-1]["lines"].append(line)
    return found


def capped(parts, most=LINES):
    """Parts of a patch, up to `most` lines in all, and how many lines are left out."""
    shown, room = [], most
    for one in parts:
        if room > 0:
            shown.append({**one, "lines": one["lines"][:room]})
        room -= len(one["lines"])
    return {"parts": shown, "more": max(0, -room)}


class Check:
    """The check of AtKit's labels by hand. The sample is drawn once and saved in a file with the person's answers, so the
    person can stop and go on later, and a rule can change and be scored again without labelling again. The file holds
    each result's task, its time and the answer: no path and no text."""

    def __init__(self, results, path, said=None, size=labels.SIZE, wrote=None):
        self.results, self.path, self.lock = list(results), Path(path), threading.Lock()
        self.saved = load(self.path)
        if not self.saved["drawn"]:
            self.saved["drawn"] = [one.key for one in labels.sample(self.results, size)]
            if self.saved["drawn"]:
                replace(self.path, self.saved)
        by_key = {one.key: one for one in self.results}
        # A result of the sample that is not among those read now cannot be shown: it is counted, and left out.
        self.shown = [by_key[key] for key in self.saved["drawn"] if key in by_key]
        # What was said around a result is read once, from the agent's log, and saved in memory alone.
        self.said = {one.key: tuple(said(one.task, one.turn)) if said else () for one in self.shown}
        # So is what each wrote, from the log, and what became of it, from the log and the repository.
        written = {task: list(wrote(task)) if wrote else [] for task in {one.task for one in self.shown}}
        self.lines = {one.key: self.lines_of(one, written[one.task]) for one in self.shown}

    def lines_of(self, one, written):
        """The lines a result wrote, those later calls of its task wrote in its files up to its commit, and its commit's
        own change to them, each as {"parts": [{"file", "lines"}], "more": lines left out}. `written` is what each call
        of its task wrote, as `sources.wrote` gives it."""
        since = max((other.at for other in self.results if other.task == one.task and other.at < one.at), default=None)
        until = kept.committed(one.repo, one.commit) if one.repo and one.commit else None
        files = set(one.files)

        def part(start, end):
            parts = []
            for at, path, lines in written:
                if path in files and (start is None or at > start) and (end is None or at <= end):
                    if parts and parts[-1]["file"] == Path(path).name:
                        parts[-1]["lines"] += ["@@", *lines]
                    else:
                        parts.append({"file": Path(path).name, "lines": list(lines)})
            return capped(parts)
        found = {"wrote": part(since, one.at), "later": part(one.at, until)}
        if until:
            names = [name for name in (kept.inside(one.repo, path) for path in files) if name]
            found["commit"] = {"name": one.commit[:10], "subject": kept.git(one.repo, "log", "-1", "--format=%s", one.commit)[1].strip(),
                               **capped(patches(kept.git(one.repo, "show", "--format=", "--unified=1", one.commit, "--", *names)[1] if names else ""))}
        return found

    def told(self, one):
        """What a person is told of a result whoever made what of it: when it was, where, and the names of its files."""
        names = sorted({Path(name).name for name in one.files})
        return {"key": one.key, "when": f"{one.at.astimezone():%Y-%m-%d %H:%M}", "repo": Path(one.repo).name if one.repo else None,
                "files": names[:NAMED], "more": max(0, len(names) - NAMED)}

    def items(self):
        """The results to label and the answers given so far, each with the lines it wrote and what became of them, as
        AtKit found it. Its label is not here, nor the step of the rule that gave it."""
        asked = [{**self.told(one), **dict(zip(("asked", "answered", "next", "began"), self.said[one.key])), "lines": self.lines[one.key],
                  "found": {name: one.why[name] for name in FOUND if name in one.why}} for one in self.shown]
        given = {one.key: self.saved["labels"][one.key] for one in self.shown if one.key in self.saved["labels"]}
        return {"items": asked, "given": given, "gone": len(self.saved["drawn"]) - len(self.shown)}

    def answer(self, key, label):
        """Keep one answer, and say how many results are left. ValueError for a result that is not shown or a label
        that is none of the three."""
        if label not in labels.GIVEN or key not in self.said:
            raise ValueError("not an answer to a result of this sample")
        with self.lock:
            self.saved["labels"][key] = label
            replace(self.path, self.saved)
            return sum(one.key not in self.saved["labels"] for one in self.shown)

    def result(self):
        """How the person's labels compare with AtKit's. None while a result shown has no answer, so that nothing AtKit
        made of a result is seen while there is still one to label."""
        given = self.saved["labels"]
        if any(one.key not in given for one in self.shown):
            return None
        share, low, high, pairs = labels.agreement(self.results, given)
        decided = sum(count for (mine, theirs), count in pairs.items() if mine in labels.DECIDED and theirs in labels.DECIDED)
        if share in (0, 100) and low is None and decided:
            # Answers that all agree, or all differ, leave nothing to draw again. The rule of three bounds such a
            # share: with n alike, the other kind is under 3 in n. ponytail: it counts results and not tasks.
            edge = min(100, 300 / decided)
            low, high = (100 - edge, 100) if share == 100 else (0, edge)
        return {"share": share, "low": low, "high": high, "decided": decided, "bar": BAR, "decision": decision(share, low, high),
                "pairs": [[mine, theirs, count] for (mine, theirs), count in sorted(pairs.items())],
                "items": [{**self.told(one), "mine": one.label, "theirs": given[one.key], "signals": {name: one.signals.get(name) for name in SIGNALS},
                           "why": one.why, "quote": one.quote} for one in self.shown]}


class Judged:
    """The check of a review experiment's judge by hand: a sample of its answers, shown without them, and the person's
    own, kept with the experiment so the person can stop and go on later. The judge's answers are shown only once every
    question has the person's."""

    def __init__(self, name):
        self.name, self.lock = name, threading.Lock()
        self.drawn = experiments.judge_sample(name)

    def items(self):
        """The questions to answer, each without the judge's answer, and the answers given so far."""
        return {"items": self.drawn, "given": experiments.judge_answers(self.name), "gone": 0}

    def answer(self, key, label):
        """Keep one answer, and say how many questions are left. ValueError for a question that is not drawn or an
        answer that is none of the three."""
        with self.lock:
            experiments.judge_label(self.name, key, label)
            given = experiments.judge_answers(self.name)
            return sum(one["id"] not in given for one in self.drawn)

    def result(self):
        """How the person's answers compare with the judge's, as the judge's answers stand now. None while a question has
        no answer."""
        given = experiments.judge_answers(self.name)
        if not self.drawn or any(one["id"] not in given for one in self.drawn):
            return None
        judged = {one["id"]: one["judge"] for one in experiments.judge_calls(self.name)}
        return {**experiments.judge_agreement(self.name),
                "items": [{"id": one["id"], "asks": one["asks"], "theirs": given[one["id"]], "judge": judged.get(one["id"])} for one in self.drawn]}


class App:
    """AtKit's page on this machine: its experiments, and the two checks by hand, of AtKit's labels and of each review
    experiment's judge. AtKit's labels are read from the agents' logs only when their check is first asked for, since
    that can take minutes; `labelled` reads them and gives the check."""

    def __init__(self, labelled=None, check=None):
        self.labelled, self.check, self.wrong, self.reading = labelled, check, None, False
        self.judged, self.lock, self.machine = {}, threading.Lock(), (0.0, False)

    def labels(self):
        """The check of AtKit's labels, or None while it is read, which the first ask starts. ValueError for what
        stopped the reading, or where there is nothing to read."""
        with self.lock:
            if self.check is None and self.wrong is None and not self.reading:
                if not self.labelled:
                    raise ValueError("this page was opened with no results to label")
                self.reading = True
                threading.Thread(target=self.read, daemon=True).start()
        if self.wrong:
            raise ValueError(self.wrong)
        return self.check

    def read(self):
        try:
            self.check = self.labelled()
        except (ValueError, OSError) as wrong:
            self.wrong = str(wrong)
        finally:
            self.reading = False

    def judge(self, name):
        """The check of a review experiment's judge, drawn once while the page is open."""
        with self.lock:
            if name not in self.judged:
                self.judged[name] = Judged(name)
            return self.judged[name]

    def busy(self):
        """Whether the machine is too busy for an experiment's next run, asked at most every BUSY_EVERY seconds: a page
        that asks often must not load the machine it watches."""
        at, busy = self.machine
        if time.monotonic() - at > BUSY_EVERY:
            self.machine = time.monotonic(), experiments.busy() > experiments.BUSY
        return self.machine[1]


def made(sent):
    """Start making an experiment from what a page sent, as `atkit experiment new` would be told it. What needs no
    GitHub is checked first, so that a wrong name or folder is said at once."""
    name = sent["name"]
    if (experiments.folder(name) / "experiment.json").exists():
        raise ValueError(f"an experiment named {name} is there already")
    if not kept.toplevel(str(Path(sent["repo"]).expanduser().resolve())):
        raise ValueError(f"{sent['repo']} is not a git repository")
    numbers = {key: int(sent[key]) for key in ("limit", "runs", "tasks")}
    if min(numbers.values()) < 1 or not sent.get("setups"):
        raise ValueError("an experiment needs a setup, and one or more minutes, runs and tasks")
    # Each value is joined to its option, so that one that starts with a dash is not read as another option.
    arguments = [f"--repo={sent['repo']}", f"--since={sent['since']}", *(f"--{key}={value}" for key, value in numbers.items())]
    arguments += [f"--github={sent.get('github')}"] * bool(sent.get("github")) + ["--kind=review"] * (sent.get("kind") == "review")
    arguments += [f"--agent={experiments.slug(one['agent'])}{'=' + one['model'] if one.get('model') else ''}{'@' + one['effort'] if one.get('effort') else ''}"
                  for one in sent["setups"]]
    if sent.get("recipe"):
        arguments.append(f"--recipe={json.dumps(recipes.checked(sent['recipe']))}")
    experiments.start(name, "new", *arguments)
    return {"started": name}


def answer(app, parts, query):
    """What the page asks for by name, as JSON; None for a name it does not know. ValueError for a wrong ask."""
    one = query.get("name", [None])[0]
    if parts == ["api", "experiments"]:
        return {"experiments": experiments.listed(), "busy": app.busy(), "running": experiments.holder()}
    if parts == ["api", "experiment"]:
        return {**experiments.progress(one), "runner": experiments.runner(one), "busy": app.busy()}
    if parts == ["api", "runner"]:  # the work making an experiment, before it has a folder to read
        return {"runner": experiments.runner(one)}
    if parts == ["api", "results"]:
        return experiments.results(one)
    if parts == ["api", "detail"]:
        return experiments.detail(one, query.get("task", [""])[0], experiments.LONG if query.get("all") else 40)
    if parts == ["api", "ready"]:
        return experiments.ready(query.get("repo", [""])[0], [{"agent": agent} for agent in query.get("agent", [])])
    if parts == ["labels", "items"]:
        check = app.labels()
        return check.items() if check else {"reading": True}
    if len(parts) == 3 and parts[0] == "judge" and parts[2] == "items":
        return app.judge(parts[1]).items()
    return None


def told(app, parts, sent):
    """What the page sends, kept or done, with the answer; None for a name it does not know."""
    if parts == ["api", "new"]:
        return made(sent)
    if parts == ["api", "start"]:
        if sent["action"] not in ("check", "run", "rescore"):
            raise ValueError("the work is check, run or rescore")
        experiments.start(sent["name"], sent["action"])
        return {"started": sent["name"]}
    if parts == ["api", "stop"]:
        experiments.stop(sent["name"])
        return {"stopped": sent["name"]}
    if parts == ["api", "recipe"]:
        return {"cleared": experiments.recipe(sent["name"], sent["recipe"])}
    if parts == ["labels", "answer"]:
        check = app.labels()
        if not check:
            raise ValueError("the results are still being read")
        return {"left": check.answer(sent["key"], sent["label"])}
    if len(parts) == 3 and parts[0] == "judge" and parts[2] == "answer":
        return {"left": app.judge(parts[1]).answer(sent["key"], sent["label"])}
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "AtKit"

    def log_message(self, *arguments):
        """Nothing is logged: the address asked for holds the page's secret."""

    def reply(self, status, body=None, kind="application/json", **headers):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for name, value in {"Content-Type": kind, "Content-Length": len(body), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                            "Referrer-Policy": "no-referrer", **headers}.items():
            self.send_header(name, str(value))
        self.end_headers()
        self.wfile.write(body)

    def asked(self):
        """The parts of the path asked for under the page's secret address, and its query, after refusing anything else.
        Another site open in the browser can reach this port: it does not know the secret, and a name it points here is
        not this machine's."""
        if self.headers.get("Host") not in self.server.hosts:
            return self.reply(403, {"error": "this page is served to this machine only"}), None
        path, _, query = self.path.partition("?")
        parts = path.split("/")
        if len(parts) < 3 or parts[0] or not secrets.compare_digest(parts[1].encode(), self.server.token.encode()):
            return self.reply(404, {"error": "not found"}), None
        return parts[2:], parse_qs(query)

    def page(self, name):
        nonce = secrets.token_urlsafe(16)
        policy = (f"default-src 'none'; script-src 'self' 'nonce-{nonce}'; style-src 'self' 'nonce-{nonce}'; font-src 'self'; img-src 'self' data:; "
                  "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        html = resources.files("atkit").joinpath(name).read_text(encoding="utf-8")
        self.reply(200, html.replace("{{nonce}}", nonce).encode(), "text/html; charset=utf-8", **{"Content-Security-Policy": policy})

    def do_GET(self):
        parts, query = self.asked()
        if parts is None:
            return
        if parts == [""]:
            return self.page("experiments.html")
        if parts == ["labels", ""]:
            return self.page("label.html")
        if len(parts) == 3 and parts[0] == "judge" and parts[2] == "":
            return self.page("judge.html") if experiments.NAME.fullmatch(parts[1]) else self.reply(404, {"error": "not found"})
        if len(parts) == 1 and parts[0] in ASSETS and resources.files("atkit").joinpath(parts[0]).is_file():
            return self.reply(200, resources.files("atkit").joinpath(parts[0]).read_bytes(), ASSETS[parts[0]])
        if parts == ["labels", "result"] or (len(parts) == 3 and parts[0] == "judge" and parts[2] == "result"):
            try:
                check = self.server.app.labels() if parts[0] == "labels" else self.server.app.judge(parts[1])
                result = check.result() if check else None
            except ValueError as wrong:
                return self.reply(400, {"error": str(wrong)})
            return self.reply(200 if result else 409, result or {"error": "there are results left to label"})
        self.answered(answer, parts, query)

    def do_POST(self):
        parts, _ = self.asked()
        if parts is None:
            return
        # A page of another site cannot send this kind of body here without the browser asking this server first.
        if self.headers.get("Content-Type") != "application/json":
            return self.reply(415, {"error": "send JSON"})
        size = int(self.headers.get("Content-Length") or 0) if (self.headers.get("Content-Length") or "0").isdigit() else MOST + 1
        if size > MOST:
            return self.reply(413, {"error": "too long"})
        try:
            sent = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            return self.reply(400, {"error": "not JSON"})
        if not isinstance(sent, dict):
            return self.reply(400, {"error": "not JSON"})
        self.answered(told, parts, sent)

    def answered(self, how, parts, given):
        """Reply with what `how` makes of the ask: 404 for a name it does not know, 400 with the reason for a wrong ask."""
        try:
            made_now = how(self.server.app, parts, given)
        except (ValueError, KeyError, TypeError, OSError) as wrong:
            return self.reply(400, {"error": str(wrong) if isinstance(wrong, (ValueError, OSError)) else "not an answer"})
        self.reply(200, made_now) if made_now is not None else self.reply(404, {"error": "not found"})


def server(app, port=0):
    """A server of AtKit's page on this machine alone, at an address that holds a secret; its `url` is where it is."""
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    httpd.app, httpd.token = app, secrets.token_urlsafe(16)
    httpd.hosts = {f"{name}:{httpd.server_port}" for name in ("127.0.0.1", "localhost")}
    httpd.url = f"http://127.0.0.1:{httpd.server_port}/{httpd.token}/"
    return httpd


def serve(app, port=0, browser=True, at=""):
    """Serve AtKit's page and open it, at a place in it, until Ctrl-C is pressed."""
    httpd = server(app, port)
    print(f"AtKit's page is open at {httpd.url}{at}\nIt is served to this machine only, and stops when you press Ctrl-C here.", flush=True)
    if browser:
        webbrowser.open(httpd.url + at)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
