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
  [/^#\/experiment\/([A-Za-z0-9._-]+)\/task\/([^/]+)$/, taskDetail],
  [/^#\/experiment\/([A-Za-z0-9._-]+)(?:\/(tasks|running|results))?$/, experiment],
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
  let ready = null, checking = false, making = false, asked = 0, later = 0, edited = false, proposal = "", others = [];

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
  const form = recipeForm(() => ((edited = true), update()), (from) => ((edited = true), form.set(from.recipe), update()));
  const recipeNote = h("p", { class: "muted" });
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
        h("details", { class: "recipe" }, summary, recipeNote, form.el)),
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

  // The proposal fills the editor until the person changes it; then it is theirs, whatever the folder.
  function drawRecipe() {
    const answer = ready && !ready.error ? ready : null;
    const found = answer?.items.find((one) => one.item === "Repository folder found")?.ok;
    badge.hidden = !answer?.build && !edited;
    badge.textContent = edited ? "changed" : "proposed";
    form.el.hidden = !found && !edited;
    recipeNote.textContent = !found && !edited ? "AtKit proposes a recipe once it finds the repository folder."
      : !edited && !answer?.build ? answer?.items.find((one) => !one.needed)?.step || ""
      : `How each task is built and tested.${edited ? "" : ` AtKit read the repository and proposes this for ${answer.build}.`} Change any part of it.`;
    if (found && !edited && JSON.stringify(answer.recipe) !== proposal) {
      proposal = JSON.stringify(answer.recipe);
      form.set(answer.recipe);
    }
    form.copies(others.filter((one) => one.github === answer?.github && one.recipe?.test));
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
    drawRecipe();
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
    if (edited) {
      try {
        sent.recipe = form.get();
      } catch (error) {
        return failed(error.message);
      }
    }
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
  live(3000, async () => {
    const all = await api("api/experiments");
    machine(all.busy);
    others = all.experiments;
    drawRecipe();
  }, () => {});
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

// A recipe as a form: one field per part, the blanks each fills in explained beside it, and Copy from another
// experiment's recipe. Settings are one NAME=value per line.
function recipeForm(edit, copied) {
  const area = (id, rows) => h("textarea", { id, class: "in mono", rows, spellcheck: "false", autocomplete: "off", oninput: edit });
  const line = (id) => h("input", { id, class: "in mono", spellcheck: "false", autocomplete: "off", oninput: edit });
  const parts = {
    prepare: area("r-prepare", 2), test: area("r-test", 3), reports: line("r-reports"), env: area("r-env", 3), build_file: line("r-build"),
    name: h("select", { id: "r-name", class: "in", onchange: edit }, h("option", { value: "class" }, "Class"), h("option", { value: "path" }, "Path")),
    sep: line("r-sep"),
  };
  const field = (label, input, help) => h("div", { class: "field" }, h("label", { class: "lbl", for: input.id }, label), input, h("p", { class: "help wrap" }, help));
  let others = [], seen = "";
  const pick = h("select", { id: "r-copy", class: "in", onchange: () => {
    const from = others.find((one) => one.name === pick.value);
    pick.value = "";
    if (from) copied(from);
  } });
  const copyRow = h("div", { class: "field", hidden: true }, h("label", { class: "lbl", for: "r-copy" }, "Copy from"), pick,
    h("p", { class: "help" }, "The recipe of another experiment on the same GitHub repository."));
  const el = h("div", { class: "rform" }, copyRow,
    field("Prepare", parts.prepare, "Builds the modules a task changes, {modules}, once at its start, with the network."),
    field("Test", parts.test, "Runs the named tests, {tests}, of one module, {module}, with no network."),
    field("Test reports", parts.reports, "Where the tests leave JUnit XML reports, from the repository's root. {module} is the module's folder."),
    field("Settings", parts.env, "One NAME=value per line, for the agent's builds and the tests. $HOME and other settings come from this machine."),
    h("details", { class: "rmore" }, h("summary", {}, icon("chev", "chev muted"), "More"),
      field("Build file", parts.build_file, "The file that marks a module's folder, such as pom.xml."),
      field("Tests named by", parts.name, "Their class, such as FooTest, or their path from the module's folder."),
      field("Separator", parts.sep, "What joins the test names, and the modules, spaces included.")),
    h("p", { class: "help wrap" }, "{workspace} is the task's own copy of the repository, where every command starts."));
  return {
    el,
    set(recipe) {
      for (const key of ["prepare", "test", "reports", "build_file", "name", "sep"]) parts[key].value = recipe?.[key] ?? "";
      parts.name.value ||= "path";
      parts.env.value = Object.entries(recipe?.env || {}).map(([key, value]) => `${key}=${value}`).join("\n");
    },
    get() {
      const env = {};
      for (const raw of parts.env.value.split("\n")) {
        const text = raw.trim(), at = text.indexOf("=");
        if (!text) continue;
        if (at < 1) throw new Error(`Write each setting as NAME=value, unlike "${text}".`);
        env[text.slice(0, at).trim()] = text.slice(at + 1);
      }
      const recipe = { env, name: parts.name.value, sep: parts.sep.value };
      for (const key of ["prepare", "test", "reports", "build_file"]) recipe[key] = parts[key].value.trim();
      return recipe;
    },
    copies(list) {
      const key = JSON.stringify(list.map((one) => one.name));
      if (key === seen) return;
      [seen, others] = [key, list];
      copyRow.hidden = !list.length;
      pick.replaceChildren(h("option", { value: "" }, "Pick an experiment"), ...list.map((one) => h("option", { value: one.name }, one.name)));
    },
  };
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

function experiment(main, name, view) {
  const ui = { confirm: false, posting: false, error: "", failed: "", reason: "", more: false, shown: 20, filter: "all", find: "" };
  const kind = h("span"), meta = h("div", { class: "cnts cap muted crumb" });
  const acts = h("div", { class: "acts" }), steps = h("nav", { class: "tabs steps", "aria-label": "Steps" });
  const notes = h("div", { class: "notes" }), body = h("div", { class: "view" });
  const [drawKind, drawMeta, drawActs, drawSteps, drawNotes] = [kind, meta, acts, steps, notes].map(drawer);
  main.append(h("div", { class: "page tight exp" },
    h("div", { class: "top" },
      h("div", {}, h("a", { class: "cap muted", href: "#/" }, "Experiments"), h("div", { class: "titled" }, kind, h("h1", { class: "wrap", tabindex: "-1" }, name)), meta),
      acts),
    steps, notes, body));
  let one = cache.get(name), shown = null, drawView = null, results = null;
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
    // Until a run is saved, a fix experiment's work is checking its tasks, even while it waits, unless an agent is at work.
    const atWork = ["agents", "running", "reviewing"].includes(one.now?.what);
    const pick = view || (one.kind === "fix" && one.done === 0 && !atWork ? "tasks" : "running");
    const [id, words] = KINDS[one.kind] || KINDS.fix;
    drawKind(one.kind, () => tile(id, "lg", { tip: words, "data-key": "kind" }));
    const judges = [...new Set((results?.agents || []).flatMap((row) => row.judges || []))];
    const [stateIcon, stateTint, stateWord] = STATES[one.state] || STATES.draft;
    drawMeta(JSON.stringify([one.github, pick === "results" && [one.state, one.setups.length, one.versions, judges]]), () => [
      h("span", { class: "mono wrap" }, one.github),
      pick === "results" && [
        h("span", { class: "st" }, tile(stateIcon, `sm ${stateTint}`), stateWord),
        h("span", { class: "num" }, `${plural(one.wanted, "task")} × ${plural(one.setups.length, "setup")} × ${plural(one.runs, "run")}`),
        one.versions.length > 0 && h("span", {}, `AtKit ${and(one.versions)}`),
        judges.length > 0 && h("span", {}, `${judges.length > 1 ? "Judges" : "Judge"}: ${and(judges)}`)]]);
    drawActs(JSON.stringify([one.state, one.kept >= one.wanted, one.runner?.running, ui.confirm, pick === "results"]), () => actions(pick));
    drawSteps(pick, () => [one.kind === "fix" && ["tasks", "Tasks"], ["running", "Running"], ["results", "Results"]].filter(Boolean).map(([to, label]) =>
      h("a", { href: `#/experiment/${name}/${to}`, "aria-current": to === pick ? "page" : null, "data-key": to }, label)));
    const note = notice(pick);
    drawNotes(JSON.stringify([ui.error, ui.failed, note?.key]), () => [ui.error && problem(ui.error), ui.failed && problem(ui.failed), note?.make()]);
    if (pick !== shown) {
      shown = pick;
      drawView = { tasks: tasksView, running: runningView, results: resultsView }[pick]();
    }
    drawView();
  }

  function actions(pick) {
    const working = one.runner?.running || ["checking", "running", "waiting", "rescoring"].includes(one.state);
    const link = (cls, label) => h("a", { class: `btn ${cls}`, href: `#/experiment/${name}/results`, "data-key": "results" }, label);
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
    if (one.state === "stopped") return [pick !== "results" && link("btn-outline", "Results so far"), start("run", "btn-primary", "play", "Continue")];
    if (one.state === "finished") return pick !== "results" && link("btn-primary", "Results");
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
  function notice(pick) {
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
    if (one.state === "stopped" && pick !== "results") { // results say "partial" themselves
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
    const box = h("details", { class: "card rbox", open: !one.recipe?.test }), drawBox = drawer(box);
    body.replaceChildren(sum, reasons, list, foot, box);
    const [drawSum, drawReasons, drawList, drawFoot] = [sum, reasons, list, foot].map(drawer);
    let others = [];
    api("api/experiments").then((all) => {
      others = all.experiments.filter((each) => each.name !== name && each.github === one.github && each.recipe?.test);
      render();
    }, () => {});
    return () => {
      const working = one.runner?.running || ["checking", "running", "waiting", "rescoring"].includes(one.state);
      drawBox(JSON.stringify([one.recipe, one.done > 0, working, others.map((each) => each.name)]), () => recipeBox(one.done > 0, working, others));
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
            cnt(waiting, "wait", "", `${plural(waiting, "task")} not checked yet; checking stops at ${count(one.wanted)} kept`, "waiting")),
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
          ? `Not checked: ${plural(waiting, "more pull request")}, since the tasks wanted are kept.`
          : `Waiting to be checked: ${plural(waiting, "more pull request")}. Checking stops at ${count(one.wanted)} kept.`),
        // ponytail: the reason's first word loses its s for many ("names" → "name"); a reason starting with "has" would need its own words
        notTaken.length > 0 && h("p", { class: "cap muted" }, `Not taken when made: ${notTaken.join(", ")}`)]);
    };

    function more(from) {
      ui.more = true;
      render();
      list.querySelectorAll(".trow:not(.head) a")[from]?.focus();
    }
  }

  // The recipe, changed here until a run is saved. A change clears the checks the old one made.
  function recipeBox(locked, working, others) {
    const form = recipeForm(() => {}, (from) => form.set(from.recipe));
    const said = h("p", { class: "help wrap", role: "status" }, ui.recipeSaid || "");
    const save = h("button", { type: "button", class: "btn btn-primary btn-sm", onclick: keep }, "Save recipe");
    form.set(one.recipe);
    form.copies(locked ? [] : others);
    async function keep() {
      said.classList.remove("bad");
      save.disabled = true;
      try {
        const { cleared } = await api("api/recipe", { name, recipe: form.get() });
        said.textContent = ui.recipeSaid = cleared ? `Saved. ${plural(cleared, "check")} cleared: Check tasks checks them again with this recipe.` : "Saved.";
        poll.now();
      } catch (error) {
        said.textContent = error.message;
        said.classList.add("bad");
      }
      save.disabled = false;
    }
    return [
      h("summary", {}, icon("chev", "chev muted"), h("h3", { class: "grow" }, "Recipe"), locked && h("span", { class: "badge" }, "Locked")),
      h("div", { class: "rbody" },
        h("p", { class: "muted wrap" }, locked ? "A run is saved, so the recipe stays as it is: runs built and scored with two recipes can't be compared."
          : working ? "The recipe can be changed once the work stops." : "How each task is built and tested. Saving a change clears the tasks' checks."),
        h("fieldset", { class: "bare", disabled: locked || working }, form.el),
        !locked && h("div", { class: "rsave" }, save, said))];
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
      h("div", { class: "wrap" }, h("b", {}, word), (each.why || doing) && h("div", { class: "cap muted" }, each.why ? sentence(each.why) : doing,
        /\bbuild\b/.test(each.why || "") && [" · ", h("a", { href: `#/experiment/${name}/task/${encodeURIComponent(each.id)}`, "data-key": `log ${each.id}` }, "See its log")])));
  }

  function taskLink(each) {
    return h("a", { class: "task", href: `#/experiment/${name}/task/${encodeURIComponent(each.id)}`, "data-key": `task ${each.id}` },
      h("span", { class: "muted num" }, `#${each.pull}`), ` ${each.title}`);
  }

  // The runs of the first `wanted` kept tasks: a cell per setup, a tile per run, and their counts.
  function model() {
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
    const total = {}, per = one.setups.map(() => ({})), lumped = one.setups.map(() => ({}));
    rows.forEach((row) => row.cells.forEach((cell, s) => cell.forEach((run) => {
      total[run.outcome] = (total[run.outcome] || 0) + 1;
      if (SAVED.includes(run.outcome)) {
        per[s][run.outcome] = (per[s][run.outcome] || 0) + 1;
        const side = ["solved", "reviewed"].includes(run.outcome) ? run.outcome : "failed";
        lumped[s][side] = (lumped[s][side] || 0) + 1;
      }
    })));
    return { going, rows, total, per, lumped };
  }

  // A grid of task rows, opened 20 at a time.
  function runGrid(host) {
    const draw = drawer(host);
    return (matched, { total, per, lumped }) => {
      const n = one.setups.length, visible = matched.slice(0, ui.shown);
      draw(JSON.stringify([visible.map((row) => [row.task.id, row.cells]), matched.length, n]), () => {
        const section = h("section", { class: "card", "aria-label": "Runs by task and setup" },
          h("div", { class: "g head" }, h("div", {}, h("h3", {}, "Tasks"), h("div", { class: "cnts cap" }, counts(total, "total"))),
            one.setups.map((setup, s) => h("div", { class: "wrap" },
              n > 3 ? h("span", { class: "letter", tip: [named(setup), `${letter(s)}: ${named(setup)}`], "data-key": `head ${s}` }, letter(s))
                : h("div", { class: "cap clamp", tip: named(setup), "data-key": `head ${s}` }, named(setup)),
              h("div", { class: "cnts cap" }, counts(n > 4 ? lumped[s] : per[s], `head ${s}`))))),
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
    };

    function more(from) {
      ui.shown += 20;
      render();
      host.querySelectorAll(".g:not(.head) > a")[from]?.focus();
    }
  }

  // 4 · Running: a row per kept task, a column per setup, a tile per run.
  function runningView() {
    const [stats, key, grid, foot] = [h("div"), h("div"), h("div"), h("div")];
    const filter = h("select", { class: "in", "aria-label": "Show tasks", onchange: () => ((ui.filter = filter.value), (ui.shown = 20), render()) });
    const find = h("input", { class: "in", type: "search", placeholder: "Find a task", "aria-label": "Find a task", autocomplete: "off",
      oninput: () => ((ui.find = find.value.trim().toLowerCase()), (ui.shown = 20), render()) });
    const filters = h("div", { class: "filters" }, filter, h("div", { class: "find" }, icon("search", "muted"), find));
    body.replaceChildren(stats, key, filters, grid, foot);
    const [drawStats, drawKey, drawFoot] = [stats, key, foot].map(drawer), drawGrid = runGrid(grid);
    let options = "";
    return () => {
      const m = model(), { going, rows, total, per } = m, n = one.setups.length;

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

      drawGrid(rows.filter((row) => (ui.filter === "all" || row.cells.some((cell) => cell.some((run) => run.outcome === ui.filter)))
        && (!ui.find || `#${row.task.pull} ${row.task.title}`.toLowerCase().includes(ui.find))), m);
      drawFoot(going, () => going && h("p", { class: "cap muted" }, "You can close this page. AtKit keeps running and this page catches up when you come back."));
    };
  }

  // 5 · Results: asked for again only when the runs behind them change.
  function resultsView() {
    const [top, heading, grid] = [h("div", { class: "view" }), h("h2", { hidden: true }, "Tasks"), h("div")];
    body.replaceChildren(top, h("section", { class: "sec" }, heading, grid));
    const drawTop = drawer(top), drawGrid = runGrid(grid);
    let asked = "";
    return () => {
      const key = JSON.stringify([one.state, one.done, one.versions]);
      if (key !== asked) {
        asked = key;
        api(`api/results?${new URLSearchParams({ name })}`)
          .then((answer) => (results = answer), (error) => (results = { error: error.message }))
          .then(() => asked === key && body.isConnected && render());
      }
      if (!results) return drawTop("", () => h("p", { class: "muted" }, "Reading the results…"));
      if (results.error) return drawTop(results.error, () => problem(results.error));
      drawTop(JSON.stringify([results, one.state, one.setups]), () => results.kind === "review" ? review() : fix());
      heading.hidden = results.kind === "review" || !results.agents.some((row) => row.runs);
      if (!heading.hidden) {
        const m = model();
        drawGrid(m.rows, m);
      }
    };
  }

  function versionsNotice() {
    if (results.scored_by.length < 2) return null;
    return h("div", { class: "notice warn" }, tile("alert", "t-wait"),
      h("div", {}, h("b", {}, `Scored by ${results.scored_by.length} AtKit versions`),
        h("span", { class: "muted" }, "Runs scored by different versions can't be compared. Rescore scores the saved runs again under the AtKit serving this page. No agent runs."),
        h("div", { class: "cnts" }, results.scored_by.map((version) => h("span", { class: "badge num" }, version)))),
      rescore("btn-primary"));
  }

  function rescore(cls) {
    if (one.state === "rescoring") return h("span", { class: "st" }, tile("refresh", "t-run"), "Rescoring");
    return h("button", { type: "button", class: `btn ${cls}`, "data-key": "rescore", onclick: () => post("start", { name, action: "rescore" }) }, icon("refresh"), "Rescore");
  }

  function partialNotice() {
    const done = results.agents.reduce((sum, row) => sum + row.runs, 0);
    return results.partial && done > 0 && h("div", { class: "notice" }, tile("pause"),
      h("div", {}, h("b", {}, "Partial results"), h("span", { class: "muted" }, `From ${count(done)} of ${plural(results.planned, "run")}. They change as the rest are run.`)));
  }

  function setupCell(row, s, warning) {
    const setup = one.setups.find((each) => each.name === row.setup);
    return h("div", { class: "setupname" }, h("span", { class: "letter" }, letter(s)),
      h("div", { class: "wrap" }, setup ? named(setup) : row.setup, warning && h("div", { class: "cap warnline" }, tile("alert", "sm t-time"), warning)));
  }

  function hiddenPairs() {
    return h("section", { class: "card empty", "aria-labelledby": "gaps" }, tile("pairs", "lg"),
      h("div", {}, h("h2", { id: "gaps" }, "Pairs are hidden"),
        h("p", { class: "muted" }, "Setups scored by different versions would be compared unfairly. Rescore to see them.")),
      rescore("btn-outline btn-sm"));
  }

  function fix() {
    const rows = results.agents.map((row, s) => ({ row, s })).sort((a, b) => (b.row.solved.value ?? -1) - (a.row.solved.value ?? -1));
    if (!results.agents.some((row) => row.runs)) return nothing("No results yet", "They show here once the first runs are saved.");
    if (results.scored_by.length > 1) {
      return [versionsNotice(), partialNotice(),
        section("solved", "Solved", table(["", "220px"], ["Setup", "Solved runs"], rows.map(({ row, s }) => [
          setupCell(row, s), h("span", { class: "line" }, h("span", { class: "fig" }, `${Math.round(row.solved.value ?? 0)}%`),
            h("span", { class: "muted num" }, `${count(solvedRuns(row.solved))} of ${count(row.solved.out_of)}`))])),
        h("p", { class: "cap muted" }, "Likely ranges, other outcomes, the agent's own tests and middle values come back after rescoring.")),
        hiddenPairs()];
    }
    const ranAll = (row) => row.runs > 0 && row.stopped === row.runs;
    const solvedTasks = (row) => one.tasks.filter((each) => (each.runs[row.setup] || []).some((run) => run.outcome === "solved")).length;
    return [partialNotice(),
      section("solved", "Solved", table(["", "300px", "96px", "96px", "200px"],
        ["Setup", "Solved runs, likely range", ["Tasks", "Tasks solved in at least one run, of those it ran"], ["Runs alike", `Tasks whose ${plural(one.runs, "run")} all ended the same way`], "Other outcomes"],
        rows.map(({ row, s }) => [
          setupCell(row, s, ranAll(row) && "Every run ran out of time"),
          shareCell(row.solved),
          h("span", { class: "num" }, row.tasks ? `${count(solvedTasks(row))} of ${count(row.tasks)}` : "—"),
          h("span", { class: "num" }, row.same ? `${count(row.same.tasks)} of ${count(row.same.of)}` : "—"),
          h("div", { class: "cnts" },
            outcome(row.not_built, "build", "t-bad", "did not build", `not_built ${s}`),
            outcome(row.regressed, "broke", "t-bad", "broke an existing test", `broke ${s}`),
            outcome(row.removed_tests, "removed", "t-bad", "removed tests", `removed ${s}`),
            outcome(row.stopped, "time", "t-time", ranAll(row) ? `ran out of time. ${one.limit} minutes may be too short for this setup` : "ran out of time", `time ${s}`))]))),
      section("gaps", "Pairs", pairs(results.gaps.map((gap) => [pairCell(gap), gap]), "solved more")),
      h("div", { class: "halves" },
        section("own", "The agent's own tests", table(["64px", "", "", ""],
          ["Setup", ["Wrote new", "Runs in which the agent wrote new tests"], ["Failed before the fix", "Of those, runs whose new tests failed at the starting point"],
            ["Passed on the real fix", "Of those, runs whose new tests passed on the real fix"]],
          results.agents.map((row, s) => [h("span", { class: "letter" }, letter(s)), `${count(row.own_tests)} of ${count(row.runs)}`,
            row.own_tests ? `${count(row.own_catch)} of ${count(row.own_tests)}` : "—", row.own_tests ? `${count(row.own_accept)} of ${count(row.own_tests)}` : "—"]), "num")),
        middles("Setup", ["Minutes", "Tokens in", "Tokens out", "Turns", "Tool calls"], (row) => [row.minutes, row.input, row.output, row.turns, row.calls]))];
  }

  function review() {
    const judge = results.judge, badge = !judge.checked && nc;
    if (!results.agents.some((row) => row.runs)) return nothing("No results yet", "They show here once the first reviews are saved.");
    const kinds = { typed: "Points typed one by one", batched: "Points posted in one go" };
    return [versionsNotice(), partialNotice(), judgeCard(judge),
      section("pts", "Points raised", table(["", "330px", "330px"],
        ["Reviewer", [kinds.typed, "Points people typed one comment at a time"], [kinds.batched, "Points people posted together in one review"]],
        results.agents.map((row, s) => [setupCell(row, s), shareCell(row.typed, badge, results.points > results.batched ? "No reviews yet" : "None in these tasks"),
          shareCell(row.batched, badge, results.batched ? "No reviews yet" : "None in these tasks")]))),
      section("cmt", "Comments", table(["", "100px", "360px", "150px"],
        ["Reviewer", ["Comments", "All its comments"], ["Raise a point or backed by a later change", "Comments that raise a point people made, or that the author's later changes back"], "Other outcomes"],
        results.agents.map((row, s) => [setupCell(row, s), h("span", { class: "num" }, count(row.backed.of)),
          row.backed.of ? h("span", { class: "line" }, h("span", { class: "fig" }, `${Math.round((100 * row.backed.comments) / row.backed.of)}%`),
            h("span", { class: "muted num" }, `${count(row.backed.comments)} of ${count(row.backed.of)}`), badge && badge()) : h("span", { class: "muted" }, "No comments"),
          h("div", { class: "cnts" },
            outcome(row.stopped, "time", "t-time", "ran out of time", `time ${s}`),
            outcome(row.unread, "alert", "t-bad", "left no review to read", `unread ${s}`),
            outcome(row.not_known, "sparkles", "t-ai", "had comments the judge could not decide on", `unknown ${s}`))]), "", ["", "r"])),
      h("div", { class: "halves" },
        section("rep", "Repeated runs", table(["72px", "", ""],
          ["Reviewer", ["Tasks", "Tasks it reviewed"], ["Points every run raised or none did", "Of the points of tasks it reviewed more than once"]],
          results.agents.map((row, s) => [h("span", { class: "letter" }, letter(s)), count(row.tasks), row.same ? [`${count(row.same.points)} of ${count(row.same.of)}`, badge && badge()] : "—"]), "num")),
        middles("Reviewer", ["Comments", "Minutes", "Tokens in", "Tokens out"], (row) => [row.comments, row.minutes, row.input, row.output])),
      results.scored_by.length > 1 ? hiddenPairs()
        : section("gaps", "Pairs", pairs(results.gaps.filter((gap) => gap.points === "batched" ? results.batched : results.points > results.batched)
          .map((gap) => [h("div", {}, pairCell(gap), h("div", { class: "cap muted" }, kinds[gap.points])), gap]), "raised more", badge, "200px")),
      results.by_task && section("bytask", "Points by task", byTask(badge))];
  }

  function judgeCard(judge) {
    if (judge.checked) return h("p", { class: "cap muted" }, `The judge is checked: it agreed with your labels on ${judge.share}% of the ${count(judge.decided)} answers you both decided.`);
    const all = judge.of > 0 && judge.labelled >= judge.of;
    const bar = h("i");
    bar.style.width = `${judge.of ? Math.floor((100 * judge.labelled) / judge.of) : 0}%`;
    return h("section", { class: "card judge", "aria-labelledby": "judge" }, tile("sparkles", "lg t-ai"),
      h("div", {}, h("h3", { id: "judge" }, "Judge check"),
        h("p", { class: "muted" }, all
          ? `It agreed with your labels on ${judge.share ?? 0}% of the ${count(judge.decided)} answers you both decided, under the ${judge.bar}% it needs. Its numbers are not to be trusted.`
          : "The judge matched each comment to the points people made. Label a sample of its answers to check it.")),
      judge.of > 0 && h("div", { class: "progress" }, h("div", { class: "cap num" }, h("span", {}, `Labelled ${count(judge.labelled)} of ${count(judge.of)}`),
        h("span", { class: "muted" }, `${Math.floor((100 * judge.labelled) / judge.of)}%`)), h("div", { class: "prog" }, bar)),
      h("a", { class: "btn btn-outline", href: `judge/${name}/`, "data-key": "label" }, "Label its answers", icon("arrow")));
  }

  function byTask(badge) {
    const pulls = Object.fromEntries(one.tasks.map((each) => [each.id, each.pull]));
    return h("div", { class: "card" }, results.by_task.map((each) => {
      const raised = each.points.filter((point) => point.raised_by.length).length;
      return h("details", { class: "fold" },
        h("summary", {}, icon("chev", "chev muted"), h("span", { class: "wrap grow" }, h("span", { class: "muted num" }, `#${pulls[each.task] ?? each.task}`), ` ${each.title}`),
          h("span", { class: "cap muted num" }, `${count(raised)} of ${plural(each.points.length, "point")} raised`)),
        h("div", { class: "points" }, each.points.map((point) => h("div", { class: "point" },
          h("div", { class: "cnts cap" }, h("span", { class: "mono muted wrap" }, `${point.path}:${point.line}`), point.batched && h("span", { class: "badge" }, "posted in one go")),
          h("p", { class: "wrap" }, point.words),
          h("div", { class: "cnts cap" }, point.raised_by.length
            ? [h("span", { class: "muted" }, "Raised by"), point.raised_by.map((setup) => h("span", { class: "letter sm" }, letterOf(setup)))]
            : h("span", { class: "muted" }, "No reviewer raised it"), badge && badge())))));
    }));
  }

  function middles(head, labels, values) {
    return section("mid", "Middle values per run",
      table(["72px", ...labels.map(() => "")], [head, ...labels], results.agents.map((row, s) => [h("span", { class: "letter" }, letter(s)),
        ...values(row).map((value, i) => value == null ? "—" : /^Tokens/.test(labels[i]) ? compact(value) : count(Math.round(value)))]), "num", ["", ...labels.map(() => "r")]));
  }

  function pairs(list, verb, badge, first = "140px") {
    return table([first, "250px", "", "180px"],
      ["Pair", "Gap", h("div", { class: "scale num" }, h("span", {}, "−100"), h("span", {}, "0"), h("span", {}, "+100")), `Which ${verb}`],
      list.map(([who, gap]) => [who,
        gap.value == null ? h("span", { class: "muted" }, "No tasks both ran") : h("span", { class: "line" }, h("span", { class: "fig" }, `${signed(gap.value)} ${Math.abs(Math.round(gap.value)) === 1 ? "point" : "points"}`),
          h("span", { class: "muted num" }, gap.low == null ? "no range yet" : `likely ${signed(gap.low)} to ${signed(gap.high)}`)),
        rangeBar(gap, true),
        gap.more ? h("span", { class: "pair" }, h("span", { class: "letter" }, letterOf(gap.more)), verb, badge && badge())
          : h("span", { class: "muted", tip: "The likely range includes zero, so these runs can't tell the two apart.", "data-key": `clear ${gap.first} ${gap.second} ${gap.points}` }, "Not clear")]),
      "", ["", "", "middle", ""]);
  }

  function letterOf(setup) {
    return letter(Math.max(0, results.agents.findIndex((row) => row.setup === setup)));
  }

  function pairCell(gap) {
    return h("span", { class: "pair" }, h("span", { class: "letter" }, letterOf(gap.first)), h("span", { class: "muted cap" }, "vs"), h("span", { class: "letter" }, letterOf(gap.second)));
  }

  function outcome(n, id, cls, words, key) {
    return n > 0 && h("span", { class: "cnt", tip: `${plural(n, "run")} ${words}`, "data-key": key }, tile(id, `sm ${cls}`), count(n));
  }

  function shareCell(part, badge, none = "No runs yet") {
    if (part.value == null) return h("span", { class: "muted" }, part.out_of ? "no range yet" : none);
    return [h("div", { class: "line" }, h("span", { class: "fig" }, `${Math.round(part.value)}%`),
      h("span", { class: "muted num" }, `${count(solvedRuns(part))} of ${count(part.out_of)} · ${part.low == null ? "no range yet" : `likely ${Math.round(part.low)}–${Math.round(part.high)}%`}`),
      badge && badge()), rangeBar(part)];
  }

  function section(id, title, content, extra) {
    return h("section", { class: "sec", "aria-labelledby": id }, h("h2", { id }, title), h("div", { class: "card" }, content), extra);
  }
}

const solvedRuns = (part) => Math.round(((part.value ?? 0) * part.out_of) / 100);
const signed = (n) => `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(Math.round(n))}`;
const nothing = (title, words) => h("div", { class: "card empty" }, tile("flask", "lg"), h("div", {}, h("h2", {}, title), h("p", { class: "muted" }, words)));

// A judge-based number carries this while the judge is not checked; its words are on hover only, as a tile's are.
function nc() {
  const el = h("span", { class: "nc" }, icon("sparkles"), "not checked");
  el.dataset.tip = "From the judge, which isn't checked yet";
  return el;
}

// A table with fixed column widths, set through the style object since the page's policy refuses them in markup.
function table(widths, heads, rows, bodyClass = "", align = []) {
  const cols = h("colgroup", {}, widths.map((width) => {
    const col = h("col");
    if (width) col.style.width = width;
    return col;
  }));
  return h("table", { class: "tbl" }, cols,
    h("thead", {}, h("tr", {}, heads.map((head, i) => {
      const [words, why] = typeof head === "string" ? [head] : head instanceof Node ? [head] : head;
      return h("th", { class: align[i] === "r" ? "r" : null }, why ? h("span", { tip: [why, `${words}: ${why}`] }, words) : words);
    }))),
    h("tbody", { class: bodyClass || null }, rows.map((cells) => h("tr", {}, cells.map((cell, i) => h("td", { class: align[i] === "r" ? "r" : align[i] === "middle" ? "middle" : null }, cell))))));
}

// A likely range on 0–100, or with `zero` on −100 to +100 points around a mark at zero.
function rangeBar(part, zero) {
  const at = (n) => Math.min(100, Math.max(0, zero ? (n + 100) / 2 : n));
  const bar = h("div", { class: `rng${zero ? " zero" : ""}`, "aria-hidden": "true" });
  if (part.low != null && part.high != null) {
    const band = h("b");
    band.style.left = `${at(part.low)}%`;
    band.style.width = `${at(part.high) - at(part.low)}%`;
    bar.append(band);
  }
  if (part.value != null) {
    const mark = h("i");
    mark.style.left = `${at(part.value)}%`;
    bar.append(mark);
  }
  return bar;
}

// 5c · Task detail: its own screen, asked for once, since a saved run does not change.

function taskDetail(main, name, id) {
  try {
    id = decodeURIComponent(id);
  } catch {} // a hand-typed address that is not valid percent-encoding names no task
  document.title = `AtKit: ${name}`;
  const title = h("h1", { class: "wrap crumb", tabindex: "-1" }, "Task"), meta = h("div", { class: "cnts cap muted crumb" });
  const body = h("div", { class: "view" });
  main.append(h("div", { class: "page tight exp" },
    h("div", {}, h("nav", { class: "crumbs cap muted", "aria-label": "Breadcrumb" }, h("a", { href: "#/" }, "Experiments"), h("span", {}, "/"),
      h("a", { class: "wrap", href: `#/experiment/${name}/results` }, name), h("span", {}, "/"), h("span", {}, "Task")), title, meta),
    body));
  let selected = null, detail = null, one = null;
  const query = (all) => `api/detail?${new URLSearchParams({ name, task: id, ...(all ? { all: 1 } : {}) })}`;
  Promise.all([api(query()), cache.get(name) || api(`api/experiment?${new URLSearchParams({ name })}`)]).then(([answer, experimentNow]) => {
    if (!main.contains(body)) return;
    [detail, one] = [answer, experimentNow];
    cache.set(name, one);
    machine(one.busy);
    draw();
  }, (error) => main.contains(body) && swap(body, problem(error.message)));

  function draw() {
    const { task, check, runs } = detail;
    const order = (setup) => one.setups.findIndex((each) => each.name === setup);
    runs.sort((a, b) => order(a.setup) - order(b.setup) || a.run - b.run);
    selected ??= runs[0] || null;
    document.title = `AtKit: #${task.pull} ${task.title}`;
    swap(title, h("span", { class: "muted light num" }, `#${task.pull}`), ` ${task.title}`);
    const proves = check?.proves || [];
    swap(meta,
      h("span", { class: "cnt plain" }, icon("cal"), `Merged ${day(task.merged)}`),
      h("span", { class: "cnt plain", tip: some(task.files.map((path) => path.split("/").pop()), "file changed by the real fix", "files changed by the real fix") }, icon("file"), count(task.files.length)),
      proves.length > 0 && h("span", { class: "cnt plain", tip: some(proves, "deciding test: it fails before the fix and passes after it", "deciding tests: they fail before the fix and pass after it") },
        icon("flask"), count(proves.length)));
    const side = h("aside", { class: "card", "aria-label": "Runs" }), view = h("section", { "aria-labelledby": "runh" });
    swap(body,
      h("div", { class: "card issue" },
        task.issues?.map((issue) => h("details", {}, h("summary", {}, icon("chev", "chev muted"), h("b", {}, `Issue #${issue.number}`), h("span", { class: "muted wrap" }, issue.title)),
          h("p", { class: "muted body" }, issue.body || "No text."))),
        check?.left_out && h("p", {}, h("b", {}, "Left out: "), sentence(check.left_out)),
        proves.length > 0 && h("div", { class: "cnts" }, h("span", { class: "cap muted" }, "Deciding tests"), proves.map((test) => h("span", { class: "chip mono wrap" }, test)))),
      runs.length ? h("div", { class: "split" }, side, view) : h("p", { class: "muted" }, "No run of this task is saved yet."),
      detail.log_lines > 0 && log());
    if (!runs.length) return;
    swap(side, one.setups.map((setup, s) => {
      const mine = runs.filter((run) => run.setup === setup.name);
      return mine.length > 0 && h("details", { class: "setup", open: mine.includes(selected) },
        h("summary", {}, icon("chev", "chev muted"), h("span", { class: "letter" }, letter(s)), h("span", { class: "wrap grow" }, named(setup)),
          h("span", { class: "runs" }, mine.map(runTile))),
        h("div", {}, mine.map((run) => h("button", { type: "button", class: "run", "aria-current": String(run === selected), onclick: (event) => pick(run, event.currentTarget) },
          tile(...RUNS[run.outcome].slice(0, 2)),
          h("span", {}, h("b", {}, `Run ${run.run}`), ` · ${RUNS[run.outcome][2]}`, run.score?.regressions?.[0] && h("span", { class: "test danger" }, run.score.regressions[0])),
          h("span", { class: "cap muted num" }, run.seconds == null ? "" : `${Math.round(run.seconds / 60)} min`)))));
    }));
    showRun(view);

    function pick(run, button) {
      selected = run;
      side.querySelectorAll(".run").forEach((each) => each.setAttribute("aria-current", String(each === button)));
      showRun(view);
    }
  }

  function showRun(view) {
    const run = selected, score = run.score || {}, s = one.setups.findIndex((each) => each.name === run.setup);
    const [icon_, cls, word] = RUNS[run.outcome];
    const own = score.own?.new ? score.own : null;
    const judged = one.judge && !one.judge.checked;
    swap(view,
      h("div", { class: "card runhead" },
        h("div", { class: "titled" }, tile(icon_, `lg ${cls}`), h("div", {}, h("h2", { id: "runh" }, `Run ${run.run} · ${word}`),
          h("div", { class: "cap muted wrap" }, `${letter(s)} · ${s < 0 ? run.setup : named(one.setups[s])}`))),
        h("div", { class: "cnts cap num" },
          run.seconds != null && h("span", {}, `${Math.round(run.seconds / 60)} min`),
          run.input != null && h("span", { tip: "Tokens in · out", "data-key": "tokens" }, `${compact(run.input)} · ${compact(run.output ?? 0)}`),
          run.slept > 0 && h("span", { class: "badge" }, "Done again after the machine slept"))),
      "built" in score && h("div", { class: "card box" }, h("h3", {}, "Tests"),
        !score.built && h("div", { class: "cnt plain" }, tile("build", "sm t-bad"), "Its change did not build."),
        (score.regressions || []).map((test) => h("div", { class: "cnt plain" }, tile("broke", "sm t-bad"), h("span", { class: "test" }, test), h("span", { class: "badge" }, "existing"))),
        score.removed > 0 && h("div", { class: "cnt plain" }, tile("removed", "sm t-bad"), `Removed ${plural(score.removed, "test")}`),
        run.outcome === "time" && h("div", { class: "cnt plain" }, tile("time", "sm t-time"), "The time limit stopped it."),
        score.built && score.of > 0 && h("div", { class: "cnt plain" }, tile(score.passed === score.of ? "check" : "unsolved", `sm ${score.passed === score.of ? "t-ok" : "t-bad"}`),
          `${count(score.passed)} of ${count(score.of)} tests passed: the deciding tests and the existing ones beside them`),
        own && h("div", { class: "cnt plain" }, tile("flask", "sm"),
          `Wrote ${plural(own.new, "new test")}: ${count(own.fail_at_start)} failed before the fix, ${count(own.pass_at_merge)} passed on the real fix`)),
      "points" in score && h("div", { class: "card box" }, h("h3", {}, "Review"),
        h("div", { class: "cnts" }, h("span", {}, `${plural(score.comments, "comment")}`),
          h("span", {}, `Raised ${count(score.points.filter((numbers) => numbers.length).length)} of ${plural(score.points.length, "point")}`, judged && nc()),
          score.not_known > 0 && h("span", { class: "muted" }, `${count(score.not_known)} the judge could not decide on`))),
      h("div", { class: "card change" },
        h("div", { class: "cardhead" }, h("h3", {}, "Change")),
        h("div", { class: run.change || "built" in score ? "two" : "one" },
          ("built" in score || run.change) && column("Agent's change", run.change), column(run.change || "built" in score ? "Real fix" : "The pull request's change", detail.fix))));
  }

  function column(label, change) {
    return h("div", {}, h("div", { class: "colhead cap muted" }, label, change?.cut && h("span", { class: "badge" }, "Shortened")),
      change?.text ? diff(change.text) : h("p", { class: "colhead muted" }, "No change."));
  }

  function log() {
    const lines = h("pre", { class: "code" }), above = h("p", { class: "cap muted pad" });
    const all = h("button", { type: "button", class: "btn btn-ghost btn-sm" }, "Show more");
    // The server sends a long log's last lines only; the rest stays in its file, which is named.
    const show = (got, last) => {
      const more = got.log_lines - got.log.length;
      lines.textContent = got.log.join("\n");
      above.textContent = more > 0 ? `… ${plural(more, "line")} above${last ? `, in ${got.log_path}` : ""}` : "";
      above.hidden = more <= 0;
      all.hidden = more <= 0 || last;
    };
    show(detail, false);
    all.onclick = async () => {
      all.disabled = true;
      try {
        show(await api(query(true)), true);
      } catch (error) {
        above.textContent = error.message;
        above.hidden = false;
        all.disabled = false;
      }
    };
    return h("details", { class: "card log", open: Boolean(detail.check?.left_out) },
      h("summary", {}, icon("chev", "chev muted"), icon("term", "muted"), h("h3", { class: "grow" }, "Log"), h("span", { class: "cap muted num" }, plural(detail.log_lines, "line"))),
      above, lines, h("div", { class: "pad" }, all));
  }
}

// A unified diff, line by line as text, marked by its first character; a file's own header lines are not changes.
// ponytail: a removed line that read "-- x" shows as a header; reading the hunk lengths would tell them apart.
function diff(text) {
  const kind = (line) => /^(diff --git |index |--- |\+\+\+ )/.test(line) ? "hunk" : { "+": "add", "-": "del", "@": "hunk" }[line[0]] || null;
  return h("div", { class: "diff" }, text.replace(/\n$/, "").split("\n").map((line) => h("div", { class: kind(line) }, line || " ")));
}

addEventListener("hashchange", () => {
  route();
  $("#app h1")?.focus();
});
route();
