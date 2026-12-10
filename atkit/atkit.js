"use strict";
// AtKit's page: one hash route per screen, each drawn from the local server's answers. Every value the server sends
// is put in the page as text, never as markup.

const NS = "http://www.w3.org/2000/svg";
const AGENTS = ["Claude Code", "Codex"];
const EFFORTS = ["low", "medium", "high"];
const NAME = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;
const KINDS = {
  fix: ["wrench", "Fix: each task is an issue to fix"],
  review: ["eye", "Review: each task is a pull request to review"],
};
const STATES = {
  draft: ["wait", "", "Draft"],
  checking: ["checking", "t-run", "Checking"],
  ready: ["play", "", "Ready to run"],
  running: ["run", "t-run", "Running"],
  waiting: ["machine", "t-wait", "Waiting for the machine"],
  rescoring: ["refresh", "t-run", "Rescoring"],
  stopped: ["pause", "", "Stopped"],
  finished: ["flag", "t-done", "Finished"],
};

const $ = (selector) => document.querySelector(selector);
const count = (n) => n.toLocaleString("en-US");
const plural = (n, word) => `${count(n)} ${word}${n === 1 ? "" : "s"}`;
const and = (words) => new Intl.ListFormat("en", { type: "conjunction" }).format(words);

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value == null || value === false) continue;
    if (key === "class") el.className = value;
    else if (key === "tip") tip(el, ...[value].flat());
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? "" : value);
  }
  el.append(...kids.flat(Infinity).filter((kid) => kid != null && kid !== false));
  return el;
}

function icon(id, cls) {
  const svg = document.createElementNS(NS, "svg"), use = document.createElementNS(NS, "use");
  svg.setAttribute("aria-hidden", "true");
  if (cls) svg.setAttribute("class", cls);
  use.setAttribute("href", `#${id}`);
  svg.append(use);
  return svg;
}

const tile = (id, cls = "", props = {}) => h("span", { class: `tile ${cls}`, ...props }, icon(id));

// Replace what a part of the screen shows, keeping keyboard focus on the element with the same data-key.
function swap(parent, ...kids) {
  const focused = parent.contains(document.activeElement) && document.activeElement.dataset.key;
  if (tipAt && parent.contains(tipAt)) hideTip();
  parent.replaceChildren(...kids.flat(Infinity).filter((kid) => kid != null && kid !== false));
  if (focused) parent.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
}

// A part of the screen redrawn only when what it shows changed, so polling neither flickers nor moves focus.
function drawer(parent) {
  let seen;
  return (key, make) => {
    if (key !== seen) {
      seen = key;
      swap(parent, make());
    }
  };
}

const problem = (words, lines) => h("div", { class: "notice warn", role: "alert" }, tile("alert", "t-wait"),
  h("div", {}, h("span", { class: "wrap" }, words), lines?.length ? h("pre", { class: "code" }, lines.join("\n")) : null));

// Tooltips: one box for the page, shown 300 ms after the mouse rests on an element with data-tip, or at once when
// the keyboard focuses it. Esc hides it.
const tipBox = $("#tip");
let tipAt = null, tipTimer = 0;

function tip(el, text, label = text) {
  el.dataset.tip = text;
  if (!/^(A|BUTTON|INPUT|SELECT|TEXTAREA|SUMMARY)$/.test(el.tagName)) {
    el.tabIndex = 0;
    el.setAttribute("role", "img");
    el.setAttribute("aria-label", label);
  }
}

function showTip(el) {
  clearTimeout(tipTimer);
  tipAt = el;
  tipBox.textContent = el.dataset.tip;
  tipBox.hidden = false;
  const box = el.getBoundingClientRect(), room = document.documentElement.clientWidth - tipBox.offsetWidth - 8;
  tipBox.style.top = `${box.bottom + scrollY + 6}px`;
  tipBox.style.left = `${Math.max(8, Math.min(box.left, room)) + scrollX}px`;
}

function hideTip() {
  clearTimeout(tipTimer);
  tipAt = null;
  tipBox.hidden = true;
}

document.addEventListener("mouseover", (event) => {
  const el = event.target.closest("[data-tip]");
  if (el === tipAt || (!el && tipAt === document.activeElement)) return;
  hideTip();
  if (el) {
    tipAt = el;
    tipTimer = setTimeout(() => showTip(el), 300);
  }
});
document.addEventListener("focusin", (event) => {
  const el = event.target.closest("[data-tip]");
  hideTip();
  if (el?.matches(":focus-visible")) showTip(el);
});
document.addEventListener("focusout", hideTip);
addEventListener("resize", hideTip);
document.addEventListener("keydown", (event) => event.key === "Escape" && hideTip());

function say(words) {
  const box = $("#said");
  box.textContent = "";
  setTimeout(() => (box.textContent = words), 100); // a fresh change, so the same words are read again
}

const dark = matchMedia("(prefers-color-scheme: dark)");
const theme = () => (document.documentElement.dataset.theme = dark.matches ? "dark" : "light");
dark.addEventListener("change", theme);
theme();

async function api(path, body) {
  let reply;
  try {
    reply = await fetch(path, body && { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch {
    throw new Error("AtKit's server does not answer. Run atkit ui to open the page again.");
  }
  const data = await reply.json().catch(() => ({}));
  if (!reply.ok) throw new Error(data.error || `AtKit's server answered ${reply.status}.`);
  return data;
}

function machine(busy) {
  const chip = $("#chip"), word = busy ? "Machine busy" : "Machine free";
  if (chip.textContent === word) return;
  const text = busy ? "Another program is using the machine. AtKit waits before each run until it is free." : "Nothing else is using the machine.";
  tip(chip, text, `${word}. ${text}`);
  chip.replaceChildren(tile(busy ? "machine" : "cpu", busy ? "sm t-wait" : "sm t-ok"), word);
  chip.hidden = false;
}

// Routing and polling. A screen asks the server through `live`, which stops when the screen is left and pauses while
// the page is hidden; `leave` holds what to undo when the route changes.
let leave = [];

function live(every, ask, fail) {
  let timer = 0, on = true, asking = false;
  const tick = async () => {
    clearTimeout(timer);
    if (!on || asking || document.hidden) return;
    asking = true;
    try {
      await ask();
    } catch (error) {
      if (on) fail(error);
    } finally {
      asking = false;
    }
    if (on && !document.hidden) timer = setTimeout(tick, every);
  };
  const stop = () => {
    on = false;
    clearTimeout(timer);
    document.removeEventListener("visibilitychange", tick);
  };
  document.addEventListener("visibilitychange", tick);
  leave.push(stop);
  tick();
  return { stop, now: tick };
}

const routes = [
  [/^#\/new$/, newExperiment],
  [/^#\/experiment\/([A-Za-z0-9._-]+)(?:\/(tasks|running|results)|\/task\/([^/]+))?$/, experiment],
  [/^/, experiments],
];

function route() {
  leave.forEach((undo) => undo());
  leave = [];
  hideTip();
  const main = $("#app");
  main.replaceChildren();
  for (const [pattern, screen] of routes) {
    const found = location.hash.match(pattern);
    if (found) return screen(main, ...found.slice(1));
  }
}

// 1 · Experiments

function experiments(main) {
  document.title = "AtKit: Experiments";
  const intro = h("p", { class: "muted" }, "Compare coding agents on a repository's merged pull requests.");
  const make = h("a", { class: "btn btn-primary", href: "#/new" }, icon("plus"), "New experiment");
  const foot = h("p", { class: "cap muted" }, "One experiment runs at a time on this machine.");
  const body = h("div"), draw = drawer(body);
  main.append(h("div", { class: "page" }, h("div", { class: "head" }, h("div", {}, h("h1", { tabindex: "-1" }, "Experiments"), intro), make), body, foot));
  live(3000, async () => {
    const answer = await api("api/experiments");
    machine(answer.busy);
    draw(JSON.stringify([answer.experiments, answer.running]), () => {
      const none = !answer.experiments.length;
      intro.hidden = make.hidden = foot.hidden = none;
      return none ? empty() : h("div", { class: "card", role: "list", "aria-label": "Experiments" }, answer.experiments.map((one) => row(one, answer.running)));
    });
  }, (error) => draw(error.message, () => problem(error.message)));
}

function row(one, running) {
  const [kind, kindWords] = KINDS[one.kind] || KINDS.fix;
  const names = one.setups.map((setup) => [setup.agent, setup.model, setup.effort].filter(Boolean).join(" · "));
  return h("div", { class: "row", role: "listitem" },
    h("div", { class: "who" },
      tile(kind, "lg", { tip: kindWords, "data-key": `kind ${one.name}` }),
      h("div", { class: "wrap" }, h("a", { class: "name", href: `#/experiment/${one.name}`, "data-key": `name ${one.name}` }, one.name),
        h("div", { class: "mono cap muted wrap" }, one.github))),
    h("div", { class: "facts" },
      names.length
        ? h("span", { class: "cnt", tip: `${plural(names.length, "setup")}: ${names.join(", ")}`, "data-key": `setups ${one.name}` }, icon("layers", "muted"), names.length)
        : h("span", { class: "cnt" }),
      progress(one),
      state(one, running)));
}

function progress(one) {
  const runs = one.done > 0 || !["draft", "ready", "checking"].includes(one.state);
  const share = runs && one.planned ? Math.floor((100 * one.done) / one.planned) : 0;
  const bar = h("i");
  bar.style.width = `${share}%`;
  return h("div", { class: "progress" },
    h("div", { class: "cap num" },
      h("span", {}, runs ? `${count(one.done)} of ${count(one.planned)} runs` : `${count(one.kept)} of ${count(one.wanted)} tasks kept`),
      h("span", { class: "muted" }, runs ? `${share}%` : "0 runs")),
    h("div", { class: "prog" }, bar));
}

function state(one, running) {
  const [id, cls, word] = STATES[one.state] || ["wait", "", one.state];
  const other = one.state === "ready" && running && running.experiment !== one.name ? running.experiment : null;
  const judge = one.judge;
  return h("div", { class: "st" },
    tile(id, cls),
    other ? h("span", { tip: `${other} is running now. One experiment runs at a time.`, "data-key": `state ${one.name}` }, word) : word,
    one.versions.length > 1 &&
      tile("alert", "sm t-wait", { tip: `Scored by AtKit ${and(one.versions)}. Rescore before you compare setups.`, "data-key": `versions ${one.name}` }),
    judge && !judge.checked && one.done > 0 &&
      tile("sparkles", "sm t-ai", { tip: judged(judge), "data-key": `judge ${one.name}` }));
}

function judged(judge) {
  if (judge.of && judge.labelled >= judge.of) return "Your labels and the judge's answers agree too little to trust its counts.";
  const left = judge.of ? `${count(judge.of - judge.labelled)}${judge.labelled ? " more" : ""}` : "a sample";
  return `The judge isn't checked yet. Label ${left} of its answers to check it.`;
}

const empty = () => h("div", { class: "card empty" },
  tile("flask", "lg"),
  h("div", {}, h("h2", {}, "No experiments yet"),
    h("p", { class: "muted" }, "An experiment runs two or more coding agents on your repository's merged pull requests and compares how they did.")),
  h("div", { class: "cnts muted" },
    h("span", { class: "cnt", tip: "A repository cloned on this machine" }, icon("folder"), "A cloned repository"),
    h("span", { class: "cnt", tip: "One agent + model + effort is a setup" }, icon("layers"), "2 or more setups")),
  h("a", { class: "btn btn-primary", href: "#/new" }, icon("plus"), "New experiment"));

// 2 · New experiment

function newExperiment(main) {
  document.title = "AtKit: New experiment";
  const setups = [{ agent: "Claude Code", model: "", effort: "" }, { agent: "Codex", model: "", effort: "" }];
  let ready = null, checking = false, making = false, asked = 0, later = 0;

  const field = (label, input, ...below) => h("div", { class: "field" }, h("label", { class: "lbl", for: input.id }, label), input, below);
  const text = (id, cls, placeholder, more) =>
    h("input", { id, class: cls, placeholder, autocomplete: "off", spellcheck: "false", oninput: update, ...more });
  const number = (id, value) => h("input", { id, class: "in num", type: "number", min: "1", step: "1", value, oninput: update });
  const fix = h("input", { type: "radio", name: "kind", value: "fix", checked: true, onchange: update });
  const review = h("input", { type: "radio", name: "kind", value: "review", onchange: update });
  const kindHelp = h("p", { class: "help" });
  const name = text("name", "in", "config-loader", { "aria-describedby": "name-help" });
  const nameHelp = h("p", { id: "name-help", class: "help bad", hidden: true }, "Use letters, digits, dots, dashes and underscores, starting with a letter or digit.");
  const repo = text("repo", "in mono", "~/code/repo", { "aria-describedby": "repo-help", oninput: () => (soon(), update()) });
  const repoHelp = h("p", { id: "repo-help", class: "help wrap" });
  const since = h("input", { id: "since", class: "in num", type: "date", value: "2026-09-01", oninput: update });
  const tasks = number("tasks", "10"), runs = number("runs", "1"), minutes = number("minutes", "45");
  const grid = h("div", { class: "sgrid" });
  const alike = h("p", { class: "help bad", hidden: true }, "Two setups are alike. Change the agent, model or effort of one.");
  const add = h("button", { type: "button", class: "btn btn-outline btn-sm", onclick: addSetup }, icon("plus"), "Add setup");
  const badge = h("span", { class: "badge muted", hidden: true }, "proposed");
  const summary = h("summary", {}, icon("chev", "chev muted"), h("span", { class: "lbl" }, "Recipe"), badge);
  const recipe = h("div");
  const longest = h("p", { class: "big longest num" }), sum = h("p", { class: "cap muted num" });
  const readiness = h("section", { class: "card", "aria-labelledby": "ready" }), drawReady = drawer(readiness);
  const missing = h("span", { class: "cap muted" });
  const create = h("button", { type: "button", class: "btn btn-primary", disabled: true, onclick: make }, "Create");
  const status = h("div"), drawStatus = drawer(status);

  main.append(h("div", { class: "page tight" },
    h("div", {}, h("a", { class: "cap muted", href: "#/" }, "Experiments"), h("h1", { class: "crumb", tabindex: "-1" }, "New experiment")),
    h("div", { class: "cols" },
      h("div", { class: "card form" },
        h("div", { class: "field" }, h("span", { class: "lbl", id: "kind" }, "Kind"),
          h("div", { class: "seg", role: "radiogroup", "aria-labelledby": "kind" },
            h("label", {}, fix, h("span", {}, icon("wrench"), "Fix")),
            h("label", {}, review, h("span", {}, icon("eye"), "Review"))),
          kindHelp),
        field("Name", name, nameHelp),
        field("Repository folder", repo, repoHelp),
        h("div", { class: "nums" }, field("Merged since", since), field("Tasks wanted", tasks), field("Runs per task", runs), field("Minutes per run", minutes)),
        h("fieldset", { class: "setups" }, h("legend", { class: "lbl" }, "Setups"), grid, alike, h("div", {}, add)),
        h("details", { class: "recipe" }, summary, recipe)),
      h("aside", { class: "side" },
        h("section", { class: "card", "aria-labelledby": "longest" },
          h("div", { class: "title" }, icon("timer", "muted"), h("h3", { id: "longest" }, "Longest it can take")), longest, sum),
        readiness,
        h("div", { class: "actions" }, missing, h("a", { class: "btn btn-ghost", href: "#/" }, "Cancel"), create),
        status))));

  function drawSetups() {
    swap(grid, ["Agent", "Model", "Effort", ""].map((words) => h("span", { class: "cap muted" }, words)), setups.map((one, i) => {
      const n = i + 1;
      const agent = h("select", { class: "in", "aria-label": `Agent, setup ${n}`, "data-key": `agent ${i}` },
        AGENTS.map((each) => h("option", { selected: each === one.agent }, each)));
      const model = h("input", { class: "in mono", "aria-label": `Model, setup ${n}`, placeholder: "default", value: one.model, autocomplete: "off", spellcheck: "false" });
      const effort = h("select", { class: "in", "aria-label": `Effort, setup ${n}` },
        h("option", { value: "" }, "default"), EFFORTS.map((each) => h("option", { selected: each === one.effort }, each)));
      agent.onchange = () => ((one.agent = agent.value), soon(), update());
      model.oninput = () => ((one.model = model.value), update());
      effort.onchange = () => ((one.effort = effort.value), update());
      const remove = h("button", { type: "button", class: "btn btn-ghost btn-icon", "aria-label": `Remove setup ${n}`, disabled: setups.length <= 2 }, icon("trash"));
      remove.onclick = () => {
        setups.splice(i, 1);
        drawSetups();
        add.focus();
        soon();
        update();
      };
      return [agent, model, effort, remove];
    }));
  }

  function addSetup() {
    const key = (one) => [one.agent, one.model.trim(), one.effort].join("\n");
    const taken = new Set(setups.map(key));
    setups.push(AGENTS.flatMap((agent) => ["", ...EFFORTS].map((effort) => ({ agent, model: "", effort }))).find((one) => !taken.has(key(one)))
      || { agent: AGENTS[0], model: "", effort: "" });
    drawSetups();
    grid.querySelector(`[data-key="agent ${setups.length - 1}"]`).focus();
    soon();
    update();
  }

  function soon() {
    clearTimeout(later);
    later = setTimeout(check, 600);
  }

  async function check() {
    clearTimeout(later);
    const mine = ++asked, query = new URLSearchParams({ repo: repo.value.trim() });
    new Set(setups.map((one) => one.agent)).forEach((agent) => query.append("agent", agent));
    checking = true;
    update();
    let answer;
    try {
      answer = await api(`api/ready?${query}`);
    } catch (error) {
      answer = { error: error.message };
    }
    if (mine !== asked) return;
    ready = answer;
    checking = false;
    drawReady(JSON.stringify(ready), () => readyParts(ready));
    update();
  }

  function readyParts(answer) {
    const items = answer?.items || [];
    const agents = items.filter((one) => "version" in one), here = items.filter((one) => one.needed && !("version" in one));
    const ok = [...agents, ...here].filter((one) => one.ok).length, bad = agents.length + here.length - ok;
    return [
      h("div", { class: "title" }, h("h3", { id: "ready" }, "Readiness"),
        ok > 0 && h("span", { class: "cnt cap", tip: `${ok} of ${ok + bad} checks pass`, "data-key": "ok" }, tile("check", "sm t-ok"), ok),
        bad > 0 && h("span", { class: "cnt cap", tip: bad === 1 ? "1 check needs you" : `${bad} checks need you`, "data-key": "bad" }, tile("x", "sm t-bad"), bad),
        h("button", { type: "button", class: "btn btn-ghost btn-icon", "aria-label": "Check again", tip: "Check again", "data-key": "again", onclick: check }, icon("refresh"))),
      !answer ? h("p", { class: "chk muted" }, "Checking…")
        : answer.error ? problem(answer.error)
        : [agents.map((one) => [h("div", { class: "grp" }, one.item.replace(/ installed$/, "")), item(one, "Installed")]),
          agents.length > 0 && h("p", { class: "chk cap muted" }, "Signing in and the sandbox's network block are checked when a run starts."),
          h("div", { class: "grp" }, "This machine"),
          here.map((one) => item(one, one.item))],
    ];
  }

  function drawRecipe(isFix) {
    const answer = ready && !ready.error ? ready : null;
    const found = answer?.items.find((one) => one.item === "Repository folder found")?.ok;
    badge.hidden = !answer?.build;
    if (answer?.build) summary.dataset.tip = "AtKit read the repository and proposes this. It can't be edited here.";
    else delete summary.dataset.tip;
    if (!found) return recipe.replaceChildren(h("p", { class: "muted" }, "AtKit proposes a recipe once it finds the repository folder."));
    if (!answer.build) return recipe.replaceChildren(h("p", { class: "muted" }, answer.items.find((one) => !one.needed)?.step || ""));
    const lines = [["Built with", answer.build], ["Build", answer.recipe?.prepare, true], ["Test", answer.recipe?.test, true],
      isFix && ["Starts from", "the commit before the fix"], ["Network", "blocked inside the sandbox"]];
    recipe.replaceChildren(h("div", { class: "kv" }, lines.filter((line) => line && line[1])
      .map(([key, value, code]) => [h("span", { class: "muted" }, key), h(code ? "pre" : "span", { class: code ? "code" : "wrap" }, value)])));
  }

  function update() {
    kindHelp.textContent = fix.checked
      ? "Each task is a merged pull request that names the issue it fixed."
      : "Each task is a merged pull request for the agents to review.";
    const wrongName = name.value !== "" && !NAME.test(name.value);
    nameHelp.hidden = !wrongName;
    name.setAttribute("aria-invalid", wrongName);
    since.setAttribute("aria-invalid", !since.value);
    const numbers = [tasks, runs, minutes].map((input) => {
      const n = Number(input.value), good = input.value !== "" && Number.isInteger(n) && n >= 1;
      input.setAttribute("aria-invalid", !good);
      return good ? n : 0;
    });
    const keys = setups.map((one) => [one.agent, one.model.trim(), one.effort].join("\n"));
    const twins = new Set(keys).size < keys.length;
    alike.hidden = !twins;

    const [t, r, m] = numbers;
    if (t && r && m) {
      const total = t * setups.length * r * m;
      longest.textContent = total < 60 ? `${count(total)} min` : `${(total / 60).toLocaleString("en-US", { maximumFractionDigits: 1 })} h`;
      sum.textContent = `${plural(t, "task")} × ${plural(setups.length, "setup")} × ${plural(r, "run")} × ${count(m)} min`;
      const why = `If every run uses all of its ${plural(m, "minute")}. Most runs end sooner.`;
      tip(longest, why, `${longest.textContent}. ${why}`);
    } else {
      longest.textContent = "–";
      sum.textContent = "Give tasks, runs and minutes as whole numbers from 1.";
      tip(longest, sum.textContent);
    }

    repoHelp.textContent = ready?.github || "A clone of the repository on this machine.";
    repoHelp.classList.toggle("mono", Boolean(ready?.github));
    const lacking = ready && !ready.error ? ready.items.filter((one) => one.needed && !one.ok).length : 0;
    const wrong = !NAME.test(name.value) + !(t && r && m) + !since.value + twins;
    missing.textContent = checking || !ready ? "Checking…" : lacking + wrong ? `${plural(lacking + wrong, "item")} missing` : "";
    create.disabled = making || !ready || Boolean(ready.error) || lacking + wrong > 0;
    drawRecipe(fix.checked);
  }

  async function make() {
    const sent = {
      name: name.value, repo: repo.value.trim(), kind: fix.checked ? "fix" : "review", since: since.value,
      tasks: Number(tasks.value), runs: Number(runs.value), limit: Number(minutes.value),
      setups: setups.map((one) => ({ agent: one.agent, model: one.model.trim() || null, effort: one.effort || null })),
    };
    const going = (line = "") => drawStatus(`making ${line}`, () => h("div", { class: "notice" }, tile("run", "t-run"),
      h("div", {}, h("span", { class: "wrap" }, `Making ${sent.name}. Reading GitHub can take minutes.`), line && h("span", { class: "cap muted wrap" }, line))));
    const failed = (words, lines) => {
      making = false;
      update();
      drawStatus(JSON.stringify([words, lines]), () => problem(words, lines));
    };
    making = true;
    update();
    going();
    try {
      await api("api/new", sent);
    } catch (error) {
      return failed(error.message);
    }
    say(`Making ${sent.name}`);
    const poll = live(2000, async () => {
      const { runner } = await api(`api/runner?${new URLSearchParams({ name: sent.name })}`);
      if (!runner || runner.running) return going(runner?.said?.at(-1));
      poll.stop();
      if (runner.code === 0) location.hash = `#/experiment/${sent.name}`;
      else failed(`${sent.name} was not made.`, runner.said);
    }, (error) => drawStatus(`error ${error.message}`, () => problem(error.message)));
  }

  addEventListener("focus", check);
  leave.push(() => {
    removeEventListener("focus", check);
    clearTimeout(later);
  });
  live(3000, async () => machine((await api("api/experiments")).busy), () => {});
  drawSetups();
  drawReady("", () => readyParts(null));
  update();
  check();
}

function item(one, label) {
  const command = !one.ok && one.command && h("pre", { class: "code" }, one.command);
  return h("div", { class: "chk" },
    tile(one.ok ? "check" : "x", one.ok ? "sm t-ok" : "sm t-bad", { role: "img", "aria-label": one.ok ? "Done" : "Missing" }),
    h("div", {},
      h("span", {}, label, one.ok && one.version && h("span", { class: "muted" }, ` · ${one.version}`)),
      !one.ok && h("span", { class: "cap muted" }, one.step),
      command && h("div", { class: "cmd" }, command, copy(command))));
}

function copy(pre) {
  const button = h("button", { type: "button", class: "btn btn-outline btn-sm", "aria-label": "Copy command" }, icon("copy"), "Copy");
  button.onclick = async () => {
    try {
      await navigator.clipboard.writeText(pre.textContent);
    } catch {
      getSelection().selectAllChildren(pre);
      return say("Copying did not work. The command is selected.");
    }
    button.replaceChildren(icon("check"), "Copied");
    say("Copied");
    setTimeout(() => button.replaceChildren(icon("copy"), "Copy"), 2000);
  };
  return button;
}

// 3 · Tasks and 4 · Running: one screen per experiment. The route names its view; without one the state picks it.

const RUNS = {
  solved: ["check", "t-ok", "Solved"],
  not_solved: ["unsolved", "t-bad", "Not solved"],
  not_built: ["build", "t-bad", "Did not build"],
  broke: ["broke", "t-bad", "Broke a test"],
  removed: ["removed", "t-bad", "Removed tests"],
  time: ["time", "t-time", "Time ran out"],
  failed: ["x", "t-bad", "Not solved, did not build, broke a test, removed tests or ran out of time"],
  reviewed: ["reviewed", "t-done", "Reviewed"],
  running: ["run", "t-run", "Running"],
  waiting: ["wait", "", "Waiting"],
  undone: ["wait", "", "Not done"],
};
const SAVED = ["solved", "not_solved", "not_built", "broke", "removed", "time", "reviewed"];
const CHECKS = { kept: ["check", "t-ok", "Kept"], checking: ["run", "t-run", "Checking"], left_out: ["out", "", "Left out"], waiting: ["wait", "", "Waiting"] };
const DOING = { building: "Building at the starting point", baseline: "Running the existing tests", checking: "Running its tests before and after the fix" };
const WORK = { new: "Making the experiment", check: "Checking tasks", run: "Running", rescore: "Rescoring" };
const cache = new Map(); // the last answer for each experiment, so switching its views draws at once

const sentence = (words) => words[0].toUpperCase() + words.slice(1);
const letter = (i) => String.fromCharCode(65 + i);
const named = (setup) => [setup.agent, setup.model, setup.effort].filter(Boolean).join(" · ");
const minutes = (since) => Math.max(0, Math.round((Date.now() / 1000 - since) / 60));
const clock = (epoch) => new Date(epoch * 1000).toLocaleTimeString("en-US", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const when = (epoch) => new Date(epoch * 1000).toLocaleString("en-US", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const compact = (n) => new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 }).format(n).replace(/(\d)([KMBT])$/, "$1 $2");

function day(iso) {
  const at = new Date(iso);
  return at.toLocaleDateString("en-US", { month: "short", day: "numeric", year: at.getFullYear() === new Date().getFullYear() ? undefined : "numeric" });
}

function took(seconds) {
  const h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60);
  return h ? `${count(h)} h ${String(m).padStart(2, "0")} m` : `${m} m`;
}

function some(items, one, many) {
  const shown = items.slice(0, 8).join(", ");
  return `${count(items.length)} ${items.length === 1 ? one : many}: ${shown}${items.length > 8 ? `, and ${count(items.length - 8)} more` : ""}`;
}

// Icon counts in a fixed order, zeros left out.
function counts(tally, key) {
  return Object.keys(RUNS).filter((outcome) => tally[outcome]).map((outcome) => {
    const [id, cls, word] = RUNS[outcome];
    return h("span", { class: "cnt", tip: `${plural(tally[outcome], "run")}: ${word}`, "data-key": `${key} ${outcome}` }, tile(id, `sm ${cls}`), count(tally[outcome]));
  });
}

function runTile(run) {
  const [id, cls, word] = RUNS[run.outcome];
  const words = `Run ${run.run}: ${word}${run.slept > 0 ? ". Done again: the machine slept through it." : ""}`;
  // Dense grids show the tile alone: its words are on hover and for screen readers, not a tab stop per run.
  const el = tile(id, `sm ${cls}${run.slept > 0 ? " redo" : ""}`, { role: "img", "aria-label": words });
  el.dataset.tip = words;
  return el;
}

function experiment(main, name, view, task) {
  if (task) {
    view = "task";
    try {
      task = decodeURIComponent(task);
    } catch {} // a hand-typed address that is not valid percent-encoding names no task
  }
  const ui = { confirm: false, posting: false, error: "", failed: "", reason: "", more: false, shown: 20, filter: "all", find: "" };
  const kind = h("span"), github = h("p", { class: "mono cap muted crumb wrap" });
  const acts = h("div", { class: "acts" }), steps = h("nav", { class: "tabs steps", "aria-label": "Steps" });
  const notes = h("div", { class: "notes" }), body = h("div", { class: "view" });
  const [drawKind, drawActs, drawSteps, drawNotes] = [kind, acts, steps, notes].map(drawer);
  main.append(h("div", { class: "page tight exp" },
    h("div", { class: "top" },
      h("div", {}, h("a", { class: "cap muted", href: "#/" }, "Experiments"), h("div", { class: "titled" }, kind, h("h1", { class: "wrap", tabindex: "-1" }, name)), github),
      acts),
    steps, notes, body));
  let one = cache.get(name), shown = null, drawView = null;
  const poll = live(3000, async () => {
    one = await api(`api/experiment?${new URLSearchParams({ name })}`);
    cache.set(name, one);
    ui.failed = "";
    machine(one.busy);
    render();
  }, (error) => {
    ui.failed = error.message;
    render();
  });
  if (one) render();

  function render() {
    document.title = `AtKit: ${name}`;
    if (!one) return drawNotes(ui.failed, () => problem(ui.failed));
    const pick = view || (one.done === 0 && !["running", "waiting"].includes(one.state) ? "tasks" : "running");
    const [id, words] = KINDS[one.kind] || KINDS.fix;
    drawKind(one.kind, () => tile(id, "lg", { tip: words, "data-key": "kind" }));
    github.textContent = one.github;
    drawActs(JSON.stringify([one.state, one.kept >= one.wanted, one.runner?.running, ui.confirm]), actions);
    drawSteps(pick, () => [["tasks", "Tasks"], ["running", "Running"], ["results", "Results"]].map(([to, label]) =>
      h("a", { href: `#/experiment/${name}/${to}`, "aria-current": to === pick ? "page" : null, "data-key": to }, label)));
    const note = notice();
    drawNotes(JSON.stringify([ui.error, ui.failed, note?.key]), () => [ui.error && problem(ui.error), ui.failed && problem(ui.failed), note?.make()]);
    if (pick !== shown) {
      shown = pick;
      drawView = { tasks: tasksView, running: runningView }[pick]?.() || placeholder(pick);
    }
    drawView();
  }

  function actions() {
    const working = one.runner?.running || ["checking", "running", "waiting", "rescoring"].includes(one.state);
    const results = (cls, label) => h("a", { class: `btn ${cls}`, href: `#/experiment/${name}/results`, "data-key": "results" }, label);
    const start = (action, cls, id, label, off) =>
      h("button", { type: "button", class: `btn ${cls}`, disabled: off, "data-key": action, onclick: () => post("start", { name, action }) }, icon(id), label);
    if (working) {
      const checking = one.state === "checking";
      return [h("button", { type: "button", class: "btn btn-danger", "aria-expanded": String(ui.confirm), "data-key": "stop", onclick: () => ask(!ui.confirm) },
        icon("stop"), checking ? "Stop checking" : "Stop"),
      ui.confirm && h("div", { class: "card confirm", role: "dialog", "aria-label": `Stop ${name}?`, onkeydown: (event) => event.key === "Escape" && ask(false) },
        h("h3", { class: "wrap" }, `Stop ${name}?`),
        h("p", { class: "muted" }, checking ? "Tasks checked so far are kept." : "Finished runs are kept. The run in progress is thrown away."),
        h("div", {},
          h("button", { type: "button", class: "btn btn-ghost btn-sm", "data-key": "keep", onclick: () => ask(false) }, checking ? "Keep checking" : "Keep running"),
          h("button", { type: "button", class: "btn btn-outline btn-sm danger", "data-key": "yes", onclick: () => post("stop", { name }) }, "Yes, stop")))];
    }
    if (one.state === "stopped") return [results("btn-outline", "Results so far"), start("run", "btn-primary", "play", "Continue")];
    if (one.state === "finished") return results("btn-primary", "Results");
    const run = start("run", one.state === "draft" ? "btn-outline" : "btn-primary", "play", "Run all", one.kept < one.wanted);
    return one.state === "draft" && one.kind === "fix" ? [start("check", "btn-primary", "checking", "Check tasks"), run] : run;
  }

  function ask(open) {
    ui.confirm = open;
    render();
    acts.querySelector(`[data-key="${open ? "yes" : "stop"}"]`)?.focus();
  }

  async function post(path, sent) {
    if (ui.posting) return;
    ui.posting = true;
    ui.confirm = false;
    ui.error = "";
    try {
      await api(`api/${path}`, sent);
    } catch (error) {
      ui.error = error.message;
    }
    ui.posting = false;
    render();
    poll.now();
  }

  // At most one notice about the experiment itself: its work ended badly, it waits for the machine, or it stopped.
  function notice() {
    const runner = one.runner;
    if (runner && !runner.running && runner.code != null && runner.code !== 0 && runner.code !== 143) {
      const words = `${WORK[runner.action] || "Its work"} ended with an error.`;
      return { key: JSON.stringify(runner), make: () => problem(words, runner.said) };
    }
    if (one.state === "waiting") {
      const since = one.now?.since;
      return { key: `waiting ${since && minutes(since)}`, make: () => h("div", { class: "notice warn" }, tile("machine", "t-wait"),
        h("div", {}, h("b", {}, "Waiting for the machine"), h("span", { class: "muted" }, "Another program is using most of the processor. The next run starts when it is free.")),
        since && h("span", { class: "cap muted num", tip: `Waiting since ${clock(since)}`, "data-key": "since" }, `${minutes(since)} min`)) };
    }
    if (one.state === "stopped") {
      return { key: `stopped ${one.done} ${runner?.ended}`, make: () => h("div", { class: "notice" }, tile("pause"),
        h("div", {}, h("b", {}, `Stopped at ${count(one.done)} of ${plural(one.planned, "run")}`),
          h("span", { class: "muted" }, `Finished runs are kept. Continue does the other ${count(one.planned - one.done)}.`)),
        runner?.ended && h("span", { class: "cap muted num" }, when(runner.ended))) };
    }
    return null;
  }

  // 3 · Tasks: what checking kept and left out, newest first.
  function tasksView() {
    const [sum, reasons, list, foot] = [h("div"), h("div"), h("div"), h("div", { class: "notes" })];
    body.replaceChildren(sum, reasons, list, foot);
    const [drawSum, drawReasons, drawList, drawFoot] = [sum, reasons, list, foot].map(drawer);
    return () => {
      const by = (check) => one.tasks.filter((each) => each.check === check).length;
      const [kept, out, checking, waiting] = ["kept", "left_out", "checking", "waiting"].map(by);
      const cnt = (n, id, cls, words, key) => n > 0 && h("span", { class: "cnt", tip: words, "data-key": key }, tile(id, cls), count(n));
      drawSum(JSON.stringify([kept, out, checking, waiting, one.wanted, one.state, one.versions, one.judge]), () => {
        const bar = h("i");
        bar.style.width = `${Math.min(100, Math.floor((100 * kept) / (one.wanted || 1)))}%`;
        return h("section", { class: "card sum" },
          h("div", {}, h("div", { class: "kept" }, h("span", { class: "big num" }, count(kept)), h("span", { class: "muted" }, `of ${count(one.wanted)} wanted kept`)),
            h("div", { class: "prog" }, bar)),
          h("div", { class: "cnts" },
            cnt(kept, "check", "t-ok", one.kind === "fix" ? `${plural(kept, "task")} kept: their tests fail before the fix and pass after it` : `${plural(kept, "task")} kept`, "kept"),
            cnt(out, "out", "", `${plural(out, "task")} left out`, "out"),
            cnt(checking, "run", "t-run", `${plural(checking, "task")} checking now`, "checking"),
            cnt(waiting, "wait", "", `${plural(waiting, "task")} not checked yet; checking stops once ${count(one.wanted)} are kept`, "waiting")),
          state(one, null));
      });

      const why = new Map();
      one.tasks.forEach((each) => each.why && why.set(each.why, (why.get(each.why) || 0) + 1));
      const ranked = [...why].sort((a, b) => b[1] - a[1]);
      if (ui.reason && !why.has(ui.reason)) ui.reason = "";
      drawReasons(JSON.stringify([ranked, ui.reason]), () => ranked.length > 0 && h("section", { class: "reasons", "aria-labelledby": "why" },
        h("h3", { id: "why" }, "Left out, by reason"),
        h("div", {}, ranked.map(([words, n]) => h("button", { type: "button", class: "fbtn", "aria-pressed": String(ui.reason === words), "data-key": `why ${words}`,
          onclick: () => ((ui.reason = ui.reason === words ? "" : words), (ui.more = false), render()) }, sentence(words), h("span", { class: "badge num" }, count(n)))))));

      const checked = one.tasks.filter((each) => each.check !== "waiting");
      const rows = (checked.length ? checked : one.tasks).filter((each) => !ui.reason || each.why === ui.reason);
      const visible = ui.more ? rows : rows.slice(0, 12);
      drawList(JSON.stringify([visible, rows.length, one.now]), () => h("section", { class: "card", "aria-label": "Tasks, newest first" },
        h("div", { class: "trow head cap muted" }, h("span"), h("span", {}, "Pull request · newest first"), h("span", {}, "Merged"),
          h("span", {}, "Files"), h("span", {}, "Tests"), h("span", {}, "State")),
        visible.map(taskRow),
        rows.length > visible.length && h("div", { class: "more" },
          h("button", { type: "button", class: "btn btn-ghost btn-sm", "data-key": "more", onclick: () => more(visible.length) },
            icon("chev", "chev"), `Show ${count(rows.length - visible.length)} more${checked.length ? " checked" : ""}`))));

      const notTaken = Object.entries(one.left_out || {}).map(([words, n]) => `${count(n)} ${n === 1 ? words : words.replace(/^(\w+?)s\b/, "$1")}`);
      drawFoot(JSON.stringify([checked.length, waiting, notTaken]), () => [
        checked.length > 0 && waiting > 0 && h("p", { class: "cap muted" }, kept >= one.wanted
          ? `${count(waiting)} more pull requests were not checked: ${count(one.wanted)} are kept.`
          : `${count(waiting)} more pull requests wait. Checking stops when ${count(one.wanted)} are kept.`),
        // ponytail: the reason's first word loses its s for many ("names" → "name"); a reason starting with "has" would need its own words
        notTaken.length > 0 && h("p", { class: "cap muted" }, `Not taken when made: ${notTaken.join(", ")}`)]);
    };

    function more(from) {
      ui.more = true;
      render();
      list.querySelectorAll(".trow:not(.head) a")[from]?.focus();
    }
  }

  function taskRow(each) {
    const [id, cls, word] = CHECKS[each.check] || CHECKS.waiting;
    const doing = each.check === "checking" && one.now?.task === each.id ? DOING[one.now.what] : null;
    return h("div", { class: "trow" },
      tile(id, cls),
      h("div", { class: "wrap" }, taskLink(each)),
      h("span", { class: "num muted" }, day(each.merged)),
      each.files.length ? h("span", { class: "cnt muted", tip: some(each.files.map((path) => path.split("/").pop()), "file changed", "files changed"), "data-key": `files ${each.id}` },
        icon("file"), each.files.length) : h("span"),
      each.tests.length ? h("span", { class: "cnt muted", tip: some(each.tests, "deciding test", "deciding tests"), "data-key": `tests ${each.id}` },
        icon("flask"), each.tests.length) : h("span"),
      h("div", { class: "wrap" }, h("b", {}, word), (each.why || doing) && h("div", { class: "cap muted" }, each.why ? sentence(each.why) : doing)));
  }

  function taskLink(each) {
    return h("a", { class: "task", href: `#/experiment/${name}/task/${encodeURIComponent(each.id)}`, "data-key": `task ${each.id}` },
      h("span", { class: "muted num" }, `#${each.pull}`), ` ${each.title}`);
  }

  // 4 · Running: a row per kept task, a column per setup, a tile per run.
  function runningView() {
    const [stats, key, grid, foot] = [h("div"), h("div"), h("div"), h("div")];
    const filter = h("select", { class: "in", "aria-label": "Show tasks", onchange: () => ((ui.filter = filter.value), (ui.shown = 20), render()) });
    const find = h("input", { class: "in", type: "search", placeholder: "Find a task", "aria-label": "Find a task", autocomplete: "off",
      oninput: () => ((ui.find = find.value.trim().toLowerCase()), (ui.shown = 20), render()) });
    const filters = h("div", { class: "filters" }, filter, h("div", { class: "find" }, icon("search", "muted"), find));
    body.replaceChildren(stats, key, filters, grid, foot);
    const [drawStats, drawKey, drawGrid, drawFoot] = [stats, key, grid, foot].map(drawer);
    let options = "";
    return () => {
      const going = one.runner?.running || ["running", "waiting", "rescoring", "checking"].includes(one.state);
      const at = one.now && ["running", "reviewing"].includes(one.now.what) ? one.now : null;
      const rows = one.tasks.filter((each) => each.check === "kept").slice(0, one.wanted).map((each) => ({
        task: each,
        cells: one.setups.map((setup) => Array.from({ length: one.runs }, (_, i) => {
          const run = i + 1;
          return (each.runs[setup.name] || []).find((saved) => saved.run === run)
            || { run, outcome: at && at.task === each.id && at.setup === setup.name && at.run === run ? "running" : going ? "waiting" : "undone" };
        })),
      }));
      const n = one.setups.length, lump = n > 4;
      const total = {}, per = one.setups.map(() => ({})), lumped = one.setups.map(() => ({}));
      rows.forEach((row) => row.cells.forEach((cell, s) => cell.forEach((run) => {
        total[run.outcome] = (total[run.outcome] || 0) + 1;
        if (SAVED.includes(run.outcome)) {
          per[s][run.outcome] = (per[s][run.outcome] || 0) + 1;
          const side = ["solved", "reviewed"].includes(run.outcome) ? run.outcome : "failed";
          lumped[s][side] = (lumped[s][side] || 0) + 1;
        }
      })));

      drawStats(JSON.stringify([one.state, one.runner?.running && minutes(one.runner.started), one.seconds, one.tokens, one.done, one.planned, one.redone, one.versions, one.judge]), () => {
        const live = one.runner?.running;
        const bar = h("i");
        bar.style.width = `${one.planned ? Math.floor((100 * one.done) / one.planned) : 0}%`;
        const stat = (label, id, value, more, words, key) => h("div", { class: "stat" }, h("span", { class: "cap muted" }, id && icon(id), label),
          h("b", words ? { tip: [words, `${value}: ${words}`], "data-key": key } : {}, value), more);
        return h("section", { class: "card stats" },
          h("div", { class: "stat" }, h("span", { class: "cap muted" }, "State"), state(one, null)),
          stat(live ? "Time so far" : "Run time", "timer", took(live ? Date.now() / 1000 - one.runner.started : one.seconds)),
          stat("Tokens", "coins", compact(one.tokens), null, `${count(one.tokens)} tokens, in and out`, "tokens"),
          stat("Runs", null, `${count(one.done)} of ${count(one.planned)}`, h("div", { class: "prog" }, bar)),
          one.redone > 0 && stat("Done again", "moon", count(one.redone), h("span", { class: "cap muted" }, "after sleep"),
            `${plural(one.redone, "run")} done again because the machine slept through ${one.redone === 1 ? "it" : "them"}`, "redone"));
      });

      drawKey(JSON.stringify([one.setups, per]), () => h("section", { class: `card key${n > 3 ? "" : " few"}`, "aria-labelledby": "setups" },
        h("h3", { id: "setups" }, "Setups"),
        h("div", {}, one.setups.map((setup, s) => h("div", {}, h("span", { class: "letter" }, letter(s)), h("span", { class: "wrap" }, named(setup)),
          h("span", { class: "cnts cap" }, counts(per[s], `key ${s}`)))))));

      const tasksWith = (outcome) => rows.filter((row) => row.cells.some((cell) => cell.some((run) => run.outcome === outcome))).length;
      const choices = [["all", `All tasks · ${count(rows.length)}`],
        ...[...SAVED, going ? "waiting" : "undone"].filter((outcome) => total[outcome]).map((outcome) => [outcome, `${RUNS[outcome][2]} · ${count(tasksWith(outcome))}`])];
      if (!choices.some(([value]) => value === ui.filter)) ui.filter = "all";
      if (JSON.stringify(choices) !== options) {
        options = JSON.stringify(choices);
        filter.replaceChildren(...choices.map(([value, label]) => h("option", { value }, label)));
      }
      filter.value = ui.filter;
      filters.hidden = rows.length <= 20;

      const matched = rows.filter((row) => (ui.filter === "all" || row.cells.some((cell) => cell.some((run) => run.outcome === ui.filter)))
        && (!ui.find || `#${row.task.pull} ${row.task.title}`.toLowerCase().includes(ui.find)));
      const visible = matched.slice(0, ui.shown);
      drawGrid(JSON.stringify([visible.map((row) => [row.task.id, row.cells]), matched.length, n]), () => {
        const section = h("section", { class: "card", "aria-label": "Runs by task and setup" },
          h("div", { class: "g head" }, h("div", {}, h("h3", {}, "Tasks"), h("div", { class: "cnts cap" }, counts(total, "total"))),
            one.setups.map((setup, s) => h("div", { class: "wrap" },
              n > 3 ? h("span", { class: "letter", tip: [named(setup), `${letter(s)}: ${named(setup)}`], "data-key": `head ${s}` }, letter(s))
                : h("div", { class: "cap clamp", tip: named(setup), "data-key": `head ${s}` }, named(setup)),
              h("div", { class: "cnts cap" }, counts(lump ? lumped[s] : per[s], `head ${s}`))))),
          visible.map((row) => h("div", { class: "g" }, taskLink(row.task),
            row.cells.map((cell, s) => h("div", { class: "cell" }, h("span", { class: "letter sm", "aria-hidden": "true" }, letter(s)),
              h("div", { class: "runs", role: "group", "aria-label": named(one.setups[s]) }, cell.map(runTile)))))),
          !visible.length && h("p", { class: "more muted" }, "No task matches."),
          matched.length > visible.length && h("div", { class: "more" },
            h("button", { type: "button", class: "btn btn-ghost btn-sm", "data-key": "more", onclick: () => more(visible.length) },
              icon("chev", "chev"), `Show ${count(matched.length - visible.length)} more tasks`),
            h("span", { class: "cap muted" }, "Opens 20 at a time.")));
        section.style.setProperty("--n", n);
        section.style.setProperty("--w", n > 4 ? "92px" : "150px");
        section.style.setProperty("--m", Math.min(n, 4));
        return section;
      });
      drawFoot(going, () => going && h("p", { class: "cap muted" }, "You can close this page. AtKit keeps running and this page catches up when you come back."));
    };

    function more(from) {
      ui.shown += 20;
      render();
      grid.querySelectorAll(".g:not(.head) > a")[from]?.focus();
    }
  }

  // Results and a task's own screen come in the next step.
  function placeholder(pick) {
    const each = pick === "task" ? one.tasks.find((candidate) => candidate.id === task) : null;
    swap(body, each && h("h2", { class: "wrap" }, `#${each.pull} ${each.title}`),
      h("p", { class: "muted" }, pick === "task" ? "This task's runs are not shown here yet." : "Results are not shown here yet."));
    return () => {};
  }
}

addEventListener("hashchange", () => {
  route();
  $("#app h1")?.focus();
});
route();
