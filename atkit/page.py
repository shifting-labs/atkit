"""AtKit's local page, served to this machine only. Its first screen checks AtKit's labels against a person's own: it
shows a sample of results without AtKit's label, keeps the person's answers in a file, and ends in how often the two
agree. The page is one host of the two functions in `labels`, as any other application can be."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
import json
from pathlib import Path
import secrets
import threading
import webbrowser

from atkit import labels

FILE = Path.home() / ".atkit" / "labels.json"
BAR = 80  # the agreement, in percent, at which AtKit's labels count as matching a person's
NAMED = 6  # the files named for a result
MOST = 10_000  # the bytes the page may send in one answer
SIGNALS = ("check", "tests", "again", "merged")


def load(path):
    """The sample drawn and the answers given so far, as {"drawn": [keys], "labels": {key: label}}. A file that is not
    there yet gives an empty one; ValueError for a file in another shape."""
    try:
        saved = json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {"drawn": [], "labels": {}}
    except ValueError:
        raise ValueError(f"{path} is not a labels file") from None
    if not (isinstance(saved, dict) and isinstance(saved.get("drawn"), list) and isinstance(saved.get("labels"), dict)
            and all(label in labels.GIVEN for label in saved["labels"].values())):
        raise ValueError(f"{path} is not a labels file")
    return saved


def save(path, saved):
    """Keep the sample and the answers, replacing the file in one step so that a stop in the middle loses nothing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_name(path.name + ".new")
    fresh.write_text(json.dumps(saved, indent=2) + "\n")
    fresh.replace(path)


def decision(share, low, high):
    """What the check says of AtKit's labels. They match a person's when the whole range lies at the bar or over it,
    they do not when the whole range lies under it, and otherwise it is not clear."""
    if share is None:
        return "not known"  # no result that both decided
    if low is None:
        return "not clear"  # too few tasks for a range
    return "match" if low >= BAR else "do not match" if high < BAR else "not clear"


class Check:
    """The check of AtKit's labels by hand. The sample is drawn once and saved in a file with the person's answers, so the
    person can stop and go on later, and a rule can change and be scored again without labelling again. The file holds
    each result's task, its time and the answer: no path and no text."""

    def __init__(self, results, path=FILE, said=None, size=labels.SIZE):
        self.results, self.path, self.lock = list(results), Path(path), threading.Lock()
        self.saved = load(self.path)
        if not self.saved["drawn"]:
            self.saved["drawn"] = [one.key for one in labels.sample(self.results, size)]
            if self.saved["drawn"]:
                save(self.path, self.saved)
        by_key = {one.key: one for one in self.results}
        # A result of the sample that is not among those read now cannot be shown: it is counted, and left out.
        self.shown = [by_key[key] for key in self.saved["drawn"] if key in by_key]
        # What was said around a result is read once, from the agent's log, and saved in memory alone.
        self.said = {one.key: tuple(said(one.task, one.turn)) if said else () for one in self.shown}

    def told(self, one):
        """What a person is told of a result whoever made what of it: when it was, where, and the names of its files."""
        names = sorted({Path(name).name for name in one.files})
        return {"key": one.key, "when": f"{one.at.astimezone():%Y-%m-%d %H:%M}", "repo": Path(one.repo).name if one.repo else None,
                "files": names[:NAMED], "more": max(0, len(names) - NAMED)}

    def items(self):
        """The results to label and the answers given so far. Nothing AtKit made of a result is here: not its label,
        its signals or its commit."""
        asked = [{**self.told(one), **dict(zip(("asked", "answered", "next", "began"), self.said[one.key]))} for one in self.shown]
        given = {one.key: self.saved["labels"][one.key] for one in self.shown if one.key in self.saved["labels"]}
        return {"items": asked, "given": given, "gone": len(self.saved["drawn"]) - len(self.shown)}

    def answer(self, key, label):
        """Keep one answer, and say how many results are left. ValueError for a result that is not shown or a label
        that is none of the three."""
        if label not in labels.GIVEN or key not in self.said:
            raise ValueError("not an answer to a result of this sample")
        with self.lock:
            self.saved["labels"][key] = label
            save(self.path, self.saved)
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
                "items": [{**self.told(one), "mine": one.label, "theirs": given[one.key], "signals": {name: one.signals.get(name) for name in SIGNALS}} for one in self.shown]}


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
        """The name asked for under the page's secret address, after refusing anything else. Another site open in the
        browser can reach this port: it does not know the secret, and a name it points here is not this machine's."""
        if self.headers.get("Host") not in self.server.hosts:
            return self.reply(403, {"error": "this page is served to this machine only"})
        parts = self.path.partition("?")[0].split("/")
        if len(parts) != 3 or not secrets.compare_digest(parts[1].encode(), self.server.token.encode()):
            return self.reply(404, {"error": "not found"})
        return parts[2]

    def do_GET(self):
        name, check = self.asked(), self.server.check
        if name == "":
            nonce = secrets.token_urlsafe(16)
            policy = f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
            self.reply(200, self.server.html.replace("{{nonce}}", nonce).encode(), "text/html; charset=utf-8", **{"Content-Security-Policy": policy})
        elif name == "items":
            self.reply(200, check.items())
        elif name == "result":
            result = check.result()
            self.reply(200 if result else 409, result or {"error": "there are results left to label"})
        elif name is not None:
            self.reply(404, {"error": "not found"})

    def do_POST(self):
        name = self.asked()
        if name is None:
            return
        # A page of another site cannot send this kind of body here without the browser asking this server first.
        if self.headers.get("Content-Type") != "application/json":
            return self.reply(415, {"error": "send JSON"})
        size = int(self.headers.get("Content-Length") or 0) if (self.headers.get("Content-Length") or "0").isdigit() else MOST + 1
        if size > MOST:
            return self.reply(413, {"error": "too long"})
        try:
            sent = json.loads(self.rfile.read(size) or b"{}")
            if name == "answer":
                return self.reply(200, {"left": self.server.check.answer(sent["key"], sent["label"])})
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {"error": "not an answer"})
        if name == "stop":
            self.reply(200, {})
            # From another thread: this one is serving the request that asks for the stop.
            return threading.Thread(target=self.server.shutdown, daemon=True).start()
        self.reply(404, {"error": "not found"})


def server(check, port=0):
    """A server of the page on this machine alone, at an address that holds a secret; its `url` is where it is."""
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    httpd.check, httpd.token = check, secrets.token_urlsafe(16)
    httpd.html = resources.files("atkit").joinpath("label.html").read_text()
    httpd.hosts = {f"{name}:{httpd.server_port}" for name in ("127.0.0.1", "localhost")}
    httpd.url = f"http://127.0.0.1:{httpd.server_port}/{httpd.token}/"
    return httpd


def serve(check, port=0, browser=True):
    """Serve the page and open it, until the page says it is done or Ctrl-C is pressed."""
    httpd = server(check, port)
    print(f"AtKit's page is open at {httpd.url}\nIt is served to this machine only, and stops when you press Done on it or Ctrl-C here.", flush=True)
    if browser:
        webbrowser.open(httpd.url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
