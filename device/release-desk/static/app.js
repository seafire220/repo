// The release desk's page (desk.py serves it and does the work). Text from GitHub (release notes, names) is only
// ever set as text, never as HTML.
"use strict";

const KINDS = ["pi", "tvbox"];
const $ = (selector) => document.querySelector(selector);

// ----- the key in the address the launcher opened (kept for this tab only)
let deskKey = "";
(function takeKey() {
  const found = /key=([A-Za-z0-9_-]+)/.exec(location.hash);
  if (found) {
    deskKey = found[1];
    try { sessionStorage.setItem("release-desk-key", deskKey); } catch (e) { /* private window: keep it in memory */ }
    history.replaceState(null, "", location.pathname);
  } else {
    try { deskKey = sessionStorage.getItem("release-desk-key") || ""; } catch (e) { deskKey = ""; }
  }
})();

async function api(path, options = {}) {
  const init = { method: options.method || "GET", headers: { "X-Desk-Key": deskKey } };
  if (options.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch (e) {
    throw new Error("The desk is not answering. Is its window still open?");
  }
  let data = {};
  try { data = await response.json(); } catch (e) { data = {}; }
  if (!response.ok) throw new Error(data.error || `The desk answered ${response.status}.`);
  return data;
}

// ----- small helpers
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (name === "class") node.className = value;
    else if (name === "text") node.textContent = value;
    else if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function when(iso) {
  if (!iso) return "";
  const date = new Date(iso);
  const now = new Date();
  const seconds = (now - date) / 1000;
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  const time = date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (date.toDateString() === now.toDateString()) return `today ${time}`;
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (date.toDateString() === yesterday.toDateString()) return `yesterday ${time}`;
  const options = { day: "numeric", month: "short" };
  if (date.getFullYear() !== now.getFullYear()) options.year = "numeric";
  return date.toLocaleDateString([], options);
}

function minutes(fromIso, toIso) {
  const span = Math.max(0, (new Date(toIso || Date.now()) - new Date(fromIso)) / 60000);
  return span < 1 ? "under a minute" : `${Math.round(span)} min`;
}

function size(bytes) {
  if (!bytes) return "";
  const mb = bytes / 1e6;
  return `${mb >= 100 ? Math.round(mb) : mb.toFixed(1)} MB`;
}

function kindChip(system) {
  return system ? el("span", { class: "chip system", text: "Whole system" })
    : el("span", { class: "chip ordinary", text: "Ordinary update" });
}

function say(target, text, tone) {
  const node = typeof target === "string" ? $(target) : target;
  node.textContent = text || "";
  node.className = `message${tone ? " " + tone : ""}`;
}

// ----- the state of everything, from the desk
let state = null;
let loading = false;
let timer = null;
let fastUntil = 0;
let versionTouched = { update: false, system: false };
let following = null;

async function load(fresh) {
  if (!deskKey) {
    $("#no-key").hidden = false;
    return;
  }
  if (loading) return;
  loading = true;
  document.body.classList.add("busy");
  try {
    state = await api(`/api/state${fresh ? "?fresh=1" : ""}`);
    render();
  } catch (error) {
    renderNotices([{ tone: "bad", title: "Something is in the way", text: error.message }]);
  } finally {
    loading = false;
    document.body.classList.remove("busy");
    schedule();
  }
}

function schedule() {
  clearTimeout(timer);
  const busy = state && (state.builds.some((b) => b.status !== "completed") || (state.job && state.job.state === "running"));
  timer = setTimeout(() => load(false), busy || Date.now() < fastUntil ? 15000 : 60000);
}

function render() {
  renderNotices(noticesFor(state));
  renderKinds();
  renderForms();
  renderBuilds();
  renderFoot();
  if (state.job && state.job.state === "running" && !state.job.auto && !following) follow(state.job.id);
}

// ----- what needs attention before anything else
function noticesFor(s) {
  const out = [];
  const checks = s.checks || {};
  if (!checks.gh) {
    out.push({ tone: "bad", title: "GitHub's command-line tool is not installed",
      text: "The desk uses it to reach GitHub. In Terminal: brew install gh (on a Mac), then gh auth login. Then press Refresh." });
  } else if (!checks.login) {
    out.push({ tone: "bad", title: "Not signed in to GitHub",
      text: "In Terminal: gh auth login (choose GitHub.com, HTTPS, and log in with a browser). Then press Refresh." });
  }
  const key = checks.key || {};
  if (key.problem) {
    out.push({ tone: "bad", title: "Your signing key was not found", text: key.problem, keyForm: key.path });
  } else if (key.fingerprint && !key.matches) {
    out.push({ tone: "bad", title: "This is not the project's signing key",
      text: `This key's fingerprint is ${key.fingerprint}; the project's is ${key.project_fingerprint}. Devices would refuse updates it signs.`,
      keyForm: key.path });
  }
  if (!checks.project) {
    out.push({ tone: "warn", title: "This folder is not a copy of the project from GitHub",
      text: "The desk needs the project's own folder, downloaded with git, to know where to build." });
  }
  const copy = s.copy || {};
  if (copy.git && copy.behind > 0) {
    if (copy.changed && copy.changed.length || copy.ahead || copy.branch !== "main") {
      out.push({ tone: "warn", title: `This copy of the project is ${copy.behind} change${copy.behind === 1 ? "" : "s"} behind GitHub`,
        text: "It has changes of its own, so the desk leaves it as it is. Builds always use the project on GitHub, so this only matters for the desk itself." });
    } else {
      out.push({ tone: "info", title: `A newer version of the desk and the release tool is on GitHub (${copy.behind} change${copy.behind === 1 ? "" : "s"})`,
        text: "Builds always use the project on GitHub; this brings this computer's copy up to date too.", pull: true });
    }
  }
  for (const problem of s.problems || []) out.push({ tone: "warn", title: "GitHub did not answer everything", text: problem });
  const job = s.job;
  if (job && job.auto && (job.state === "running" || job.ago < 900)) {
    const r = job.result || {};
    if (job.state === "running") {
      const step = job.steps.findIndex((st) => st.state === "running");
      out.unshift({ tone: "info", title: `Publishing by itself: ${job.title}`, show: job.id,
        text: `Its build is done, so the desk is ${step >= 0 ? job.steps[step].name.toLowerCase() : "working on it"} (step ${step + 1} of ${job.steps.length}).` });
    } else if (job.state === "done") {
      out.unshift({ tone: "good", title: r.draft ? `A draft of ${r.version} for ${r.label} was made by itself` : `${r.version} was published to ${r.label} by itself`,
        text: r.draft ? "Devices do not see it yet: try it on your own device, then publish it from its card below." : "Devices find it within half a day.", show: job.id });
    } else {
      out.unshift({ tone: "bad", title: `${job.title} could not be published by itself`, text: job.error || "", show: job.id });
    }
  }
  return out;
}

function renderNotices(list) {
  const box = $("#notices");
  box.replaceChildren(...list.map((n) => {
    const node = el("div", { class: `notice ${n.tone}` }, el("strong", { text: n.title }), n.text);
    if (n.keyForm !== undefined) {
      const field = el("input", { value: n.keyForm, "aria-label": "Where your private key is" });
      const message = el("span", { class: "hint" });
      node.append(el("div", { class: "row" },
        el("div", { class: "inline-field" }, field),
        el("button", { class: "small", type: "button", onclick: async () => {
          try {
            const found = await api("/api/key", { method: "POST", body: { path: field.value } });
            if (found.problem) message.textContent = found.problem;
            else load(false);
          } catch (error) { message.textContent = error.message; }
        } }, "Use this key"), message));
    }
    if (n.show) {
      node.append(el("div", { class: "row" }, el("button", { class: "small quiet", type: "button", onclick: () => follow(n.show) }, "Show")));
    }
    if (n.pull) {
      const message = el("span", { class: "hint" });
      const button = el("button", { class: "small", type: "button", onclick: async () => {
        button.disabled = true;
        message.textContent = "Getting it…";
        try {
          const done = await api("/api/pull", { method: "POST", body: {} });
          message.textContent = done.restart
            ? "Done. Close the desk and open it again to use the new version."
            : `Done (${done.files} file${done.files === 1 ? "" : "s"} changed).`;
          if (!done.restart) load(true);
        } catch (error) { message.textContent = error.message; button.disabled = false; }
      } }, "Get the latest");
      node.append(el("div", { class: "row" }, button, message));
    }
    return node;
  }));
}

// ----- what each kind of device is offered
function renderKinds() {
  const box = $("#kinds");
  box.replaceChildren(...KINDS.map((kind) => {
    const entry = state.kinds[kind];
    const label = (state.labels || {})[kind] || kind;
    const card = el("div", { class: "card device" });
    if (!entry) {
      card.append(el("h2", { text: label }), el("p", { class: "muted", text: "Waiting for GitHub (see above)." }));
      return card;
    }
    card.append(el("div", { class: "top" }, el("h2", { text: label }),
      entry.repository ? el("a", { href: `https://github.com/${entry.repository}/releases`, target: "_blank", rel: "noopener", text: entry.repository }) : null));
    const offered = entry.offered;
    if (offered) {
      card.append(el("div", { class: "offered" },
        el("div", { class: "label", text: "Devices are offered" }),
        el("div", {}, el("span", { class: "version", text: offered.version }), kindChip(offered.system)),
        el("div", { class: "muted small", text: `Released ${when(offered.date)}` }),
        offered.notes ? el("div", { class: "notes", text: offered.notes }) : null));
    } else {
      card.append(el("div", { class: "offered" },
        el("div", { class: "label", text: "Devices are offered" }),
        el("div", { class: "notes", text: "Nothing yet. Until the first release, devices count themselves up to date." })));
    }
    if (entry.drafts.length) {
      card.append(el("h3", { text: "Drafts (devices do not see these)" }),
        el("ul", { class: "list" }, entry.drafts.map((draft) => draftRow(kind, draft))));
    }
    const earlier = entry.history.filter((item) => !offered || item.id !== offered.id);
    if (earlier.length) {
      card.append(el("details", {}, el("summary", { text: `Earlier releases (${earlier.length})` }),
        el("ul", { class: "list" }, earlier.map((item) => el("li", {},
          el("div", { class: "what" }, el("strong", { text: item.version }), " ", kindChip(item.system),
            el("div", { class: "muted small", text: `${when(item.date)}${item.notes ? " · " + item.notes : ""}` })),
          el("a", { href: item.url, target: "_blank", rel: "noopener", class: "small", text: "GitHub" }))))));
    }
    return card;
  }));
}

function draftRow(kind, draft) {
  const message = el("div", { class: "hint" });
  const act = async (action, button) => {
    if (action === "delete" && !confirm(`Delete the draft of ${draft.version}? Devices never saw it.`)) return;
    button.disabled = true;
    try {
      await api("/api/release", { method: "POST", body: { kind, id: draft.id, action } });
      fastUntil = Date.now() + 120000;
      load(true);
    } catch (error) {
      message.textContent = error.message;
      button.disabled = false;
    }
  };
  const publish = draft.test_from || draft.older ? null
    : el("button", { class: "small", type: "button", onclick: () => act("publish", publish) }, "Publish to the devices");
  const remove = el("button", { class: "small danger", type: "button", onclick: () => act("delete", remove) }, "Delete");
  return el("li", {},
    el("div", { class: "what" }, el("strong", { text: draft.version }), " ", el("span", { class: "chip draft", text: "Draft" }), " ",
      draft.system ? kindChip(true) : null,
      draft.test_from ? el("span", { class: "chip test", text: `Test build from ${draft.test_from}` }) : null,
      draft.older && !draft.test_from ? el("span", { class: "chip plain", text: "Older than what devices have" }) : null,
      el("div", { class: "muted small", text: `Made ${when(draft.date)}${draft.notes ? " · " + draft.notes : ""}` }), message),
    el("div", { class: "actions" }, publish,
      draft.local ? el("button", { class: "small quiet", type: "button", onclick: () => reveal(draft.local, message) }, "Show the file") : null,
      el("a", { class: "button small secondary", href: draft.url, target: "_blank", rel: "noopener" }, "GitHub"), remove));
}

async function reveal(path, message) {
  try {
    await api("/api/reveal", { method: "POST", body: { path } });
  } catch (error) {
    if (message) message.textContent = error.message;
  }
}

// ----- the forms: suggested versions, the images packages are worked out against
function renderBranches() {
  const select = $("#update-branch");
  const chosen = select.value || "main";
  const branches = (state.branches && state.branches.length) ? state.branches : ["main"];
  select.replaceChildren(...branches.map((name) => el("option", { value: name,
    text: name === "main" ? "main, for the devices" : `${name}, a test build for your own device` })));
  select.value = branches.includes(chosen) ? chosen : "main";
  branchChosen();
}

function branchChosen() {
  const test = $("#update-branch").value !== "main";
  const release = $("#update-form input[name=when][value=release]");
  release.disabled = test;
  if (test && release.checked) $("#update-form input[name=when][value=draft]").checked = true;
  $("#update-form .hint#branch-hint").textContent = test
    ? "A test build: once built it becomes a draft, marked as a test build, for trying on your own device. The desk never publishes it to devices; merge the branch into main, then build from main."
    : "main is what devices get. Another branch makes a test build: a draft for trying on your own device, which the desk never publishes to devices.";
}

function renderForms() {
  renderBranches();
  if (!versionTouched.update) $("#update-version").value = state.suggested || "";
  if (!versionTouched.system) $("#system-version").value = state.suggested || "";
  const box = $("#os-images");
  const chosen = {};
  box.querySelectorAll("select").forEach((s) => { chosen[s.name] = s.value; });
  box.replaceChildren(...KINDS.map((kind) => {
    const images = (state.images || {})[kind] || [];
    const select = el("select", { name: kind },
      images.length ? null : el("option", { value: "", text: "No card images released yet" }),
      images.map((image) => el("option", { value: image.draft ? "" : image.tag, disabled: image.draft || null,
        text: `${image.version}${image.draft ? " (a draft: publish it on GitHub first)" : ""}` })));
    if (chosen[kind] && images.some((i) => i.tag === chosen[kind])) select.value = chosen[kind];
    else {
      const first = images.find((i) => !i.draft);
      if (first) select.value = first.tag;
    }
    return el("label", { "data-kind": kind }, `${state.labels[kind]} were made from the card image`, select);
  }));
}

// ----- the builds on GitHub
function afterBuild(when, several) {
  const them = several ? "them" : "it";
  if (when === "draft") return `When ${several ? "they are" : "it is"} built, the desk makes ${several ? "drafts of them" : "a draft of it"} by itself, while it is open.`;
  if (when === "release") return `When ${several ? "they are" : "it is"} built, the desk publishes ${them} to the devices by itself, while it is open.`;
  return `When ${several ? "they are" : "it is"} built, publish ${them} from Builds.`;
}

function planFor(kind, version, system) {
  return (state.plans || []).find((p) => p.kind === kind && p.version === version && !!p.system === !!system);
}

function planChip(plan, kind) {
  const message = el("span", { class: "hint" });
  const text = plan.job ? "Being published now" : plan.action === "draft" ? "Makes a draft when built" : "Publishes when built";
  const cancel = plan.job ? null : el("button", { class: "link small", type: "button", onclick: async () => {
    try {
      await api("/api/plan", { method: "POST", body: { kind, version: plan.version, system: !!plan.system } });
      load(false);
    } catch (error) { message.textContent = error.message; }
  } }, "Cancel");
  return el("span", { class: "row" }, el("span", { class: `chip ${plan.action === "draft" ? "draft" : "run"}`, text }), cancel, message);
}

function renderBuilds() {
  const list = $("#builds");
  const shown = new Set(state.builds.map((b) => `${b.kind}|${b.version}|${b.what === "system"}`));
  const waiting = (state.plans || []).filter((p) => !shown.has(`${p.kind}|${p.version}|${!!p.system}`)).map((plan) =>
    el("li", { class: "build" }, el("span", { class: "icon run" }, el("span", { class: "spinner", "aria-hidden": "true" })),
      el("div", {}, el("div", { class: "title", text: `${plan.system ? "Whole-system update" : "Update"} ${plan.version} for ${state.labels[plan.kind]}` }),
        el("div", { class: "meta", text: "Waiting for GitHub to start the build" })),
      el("div", { class: "links" }, planChip(plan, plan.kind))));
  if (!state.builds.length && !waiting.length) {
    list.replaceChildren(el("li", { class: "empty", text: state.checks && state.checks.login
      ? "No builds yet. Make an update above, and it appears here." : "Builds show here once GitHub can be reached." }));
    return;
  }
  list.replaceChildren(...waiting, ...state.builds.map((build) => {
    let icon, chip, meta;
    if (build.status !== "completed") {
      icon = el("span", { class: "icon run" }, el("span", { class: "spinner", "aria-hidden": "true" }));
      const step = build.step && build.step.name ? `: ${build.step.name} (step ${Math.min(build.step.done + 1, build.step.of)} of ${build.step.of})` : "";
      chip = el("span", { class: "chip run", text: build.status === "queued" || build.status === "waiting" ? "Waiting to start" : "Building" });
      meta = `Started ${when(build.created)}${step}`;
    } else if (build.conclusion === "success") {
      icon = el("span", { class: "icon ok", text: "✓" });
      chip = el("span", { class: "chip ok", text: "Built" });
      meta = `Finished ${when(build.updated)}, in ${minutes(build.created, build.updated)}`;
    } else {
      icon = el("span", { class: "icon bad", text: "✕" });
      chip = el("span", { class: "chip bad", text: build.conclusion === "cancelled" ? "Cancelled" : "Failed" });
      meta = build.conclusion === "cancelled" ? `Stopped ${when(build.updated)}` : `Stopped ${when(build.updated)}. GitHub shows which step failed and why.`;
    }
    const updates = build.updates.map((update) => {
      const what = `${update.system ? "Whole-system update" : "Update"} ${update.version} for ${state.labels[update.kind]}`;
      let action;
      if (update.published === "released") action = el("span", { class: "chip ok", text: "Released" });
      else if (update.published === "draft") action = el("span", { class: "chip draft", text: "Draft made" });
      else if (update.older) action = el("span", { class: "chip plain", text: "Older than what devices have" });
      else if (planFor(update.kind, update.version, update.system)) action = planChip(planFor(update.kind, update.version, update.system), update.kind);
      else action = el("button", { class: "small", type: "button", onclick: () => openPublish({ run: build.id, artifact: update.artifact,
        kind: update.kind, version: update.version, system: update.system, size: update.size, what,
        test: build.branch && build.branch !== "main" ? build.branch : "" }) }, build.branch && build.branch !== "main" ? "Make a test draft…" : "Publish…");
      return el("div", { class: "update-row" },
        el("div", {}, el("strong", { text: what }), el("div", { class: "muted small",
          text: `${size(update.size)}${update.expires ? ` · kept on GitHub until ${new Date(update.expires).toLocaleDateString([], { day: "numeric", month: "short" })}` : ""}` })),
        action);
    });
    const imageNote = build.what === "system" && build.conclusion === "success" && !build.updates.length
      ? el("div", { class: "muted small", text: "A card image only (its whole-system update was not asked for, or its 30 days have passed)." }) : null;
    const plan = build.status !== "completed" ? planFor(build.kind, build.version, build.what === "system") : null;
    const branch = build.branch && build.branch !== "main"
      ? el("span", { class: "chip test", text: `Test build from ${build.branch}` }) : null;
    return el("li", { class: "build" }, icon,
      el("div", {}, el("div", { class: "title" }, build.title, " ", chip, " ", branch), el("div", { class: "meta", text: meta }),
        plan ? planChip(plan, build.kind) : null),
      el("div", { class: "links" }, el("a", { href: build.url, target: "_blank", rel: "noopener", text: "On GitHub" })),
      updates.length || imageNote ? el("div", { class: "updates" }, updates, imageNote) : null);
  }));
}

function renderFoot() {
  const checks = state.checks || {};
  const key = checks.key || {};
  const copy = state.copy || {};
  const parts = [];
  if (key.fingerprint) parts.push(`Signing key ${key.fingerprint}${key.matches ? " (the project's)" : " (not the project's)"}`);
  if (checks.login) parts.push(`GitHub: ${checks.login}`);
  if (checks.project) parts.push(`Project: ${checks.project}`);
  if (copy.git) parts.push(`This copy: ${copy.commit}${copy.behind ? `, ${copy.behind} behind` : ", up to date"}`);
  parts.push("The same can be done in Terminal: docs/32-updates.md");
  $("#foot").replaceChildren(...parts.map((p) => el("span", { text: p })));
}

// ----- making
$("#update-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const kinds = [...form.querySelectorAll("input[name=kind]:checked")].map((i) => i.value);
  const os = form.querySelector("input[name=os]:checked").value;
  const body = { kinds, version: form.version.value.trim(), notes: form.notes.value.trim(),
    when_built: form.querySelector("input[name=when]:checked").value, branch: $("#update-branch").value };
  if (!kinds.length) return say("#update-message", "Choose which devices the update is for.", "bad");
  if (os) {
    body.os_packages = os === "upgrade" ? "upgrade" : $("#os-names").value.trim();
    if (!body.os_packages) return say("#update-message", "Name the packages, or choose None.", "bad");
    body.os_image = {};
    for (const kind of kinds) body.os_image[kind] = form.querySelector(`#os-images select[name=${kind}]`).value;
  }
  const button = $("#update-go");
  button.disabled = true;
  say("#update-message", "Starting the build on GitHub…");
  try {
    const started = await api("/api/update", { method: "POST", body });
    say("#update-message", `Building ${started.version}${started.branch && started.branch !== "main" ? ` (a test build from ${started.branch})` : ""} for ${started.started.map((k) => state.labels[k]).join(" and ")}. ` +
      `It shows under Builds in a few seconds and takes about 15 minutes. ${afterBuild(started.when_built, started.started.length > 1)}`, "good");
    versionTouched.update = false;
    form.notes.value = "";
    fastUntil = Date.now() + 180000;
    setTimeout(() => load(true), 4000);
  } catch (error) {
    say("#update-message", error.message, "bad");
  } finally {
    button.disabled = false;
  }
});

$("#update-version").addEventListener("input", () => { versionTouched.update = true; });
$("#update-branch").addEventListener("change", branchChosen);
$("#system-version").addEventListener("input", () => { versionTouched.system = true; });
document.querySelectorAll("#update-form input[name=os]").forEach((radio) => radio.addEventListener("change", () => {
  const chosen = document.querySelector("#update-form input[name=os]:checked").value;
  $("#os-names").disabled = chosen !== "names";
  $("#os-images").hidden = !chosen;
}));
$("#os-images").hidden = true;

$("#system-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const kind = form.querySelector("input[name=kind]:checked").value;
  const button = form.querySelector("button[type=submit]");
  button.disabled = true;
  say("#system-message", "Starting the build on GitHub…");
  try {
    const started = await api("/api/system", { method: "POST", body: { kind, version: form.version.value.trim(),
      when_built: form.querySelector("input[name=when]:checked").value } });
    say("#system-message", `Building a card image and the whole-system update ${started.version} for ${state.labels[kind]} ` +
      `(about 25 minutes). It shows under Builds. ${afterBuild(started.when_built, false)}`, "good");
    versionTouched.system = false;
    fastUntil = Date.now() + 180000;
    setTimeout(() => load(true), 4000);
  } catch (error) {
    say("#system-message", error.message, "bad");
  } finally {
    button.disabled = false;
  }
});

// ----- by hand: a file from this computer
$("#hand-file").addEventListener("change", (event) => {
  const file = event.target.files[0];
  if (!file) return;
  if (!/\.update$/.test(file.name)) return say("#hand-message", "That is not an update file (its name ends in .update).", "bad");
  const bar = $("#hand-progress");
  bar.hidden = false;
  bar.value = 0;
  say("#hand-message", `Reading ${file.name}…`);
  const request = new XMLHttpRequest();
  request.open("PUT", `/api/upload?name=${encodeURIComponent(file.name)}`);
  request.setRequestHeader("X-Desk-Key", deskKey);
  request.upload.onprogress = (e) => { if (e.lengthComputable) bar.value = e.loaded / e.total; };
  request.onload = () => {
    bar.hidden = true;
    event.target.value = "";
    let data = {};
    try { data = JSON.parse(request.responseText); } catch (e) { data = {}; }
    if (request.status !== 200) return say("#hand-message", data.error || "The file could not be read.", "bad");
    say("#hand-message", "");
    openPublish({ upload: data.upload, what: file.name, size: data.size });
  };
  request.onerror = () => { bar.hidden = true; say("#hand-message", "The desk is not answering. Is its window still open?", "bad"); };
  request.send(file);
});

// ----- publishing, and following it
let publishing = null;

function openPublish(source) {
  publishing = source;
  const dialog = $("#publish-dialog");
  $("#pd-title").textContent = source.upload ? "Publish an update file" : `Publish ${source.version}`;
  $("#pd-what").textContent = `${source.what}${source.size ? " · " + size(source.size) : ""}`;
  $("#pd-notes").value = "";
  const devices = source.kind ? state.labels[source.kind] : "the devices it is for";
  $("#pd-explain").textContent = source.system
    ? `Publishing sends this whole-system update to ${devices}: each finds it within half a day, then replaces its system at night (several minutes and a few restarts), keeping its own data and settings. A draft lets you try it on your own device first.`
    : `Publishing sends it to ${devices}: they find it within half a day and install it at night, or straight away from Install on their settings page. A draft lets you try it on your own device first.`;
  if (source.test) {
    $("#pd-title").textContent = `Test draft of ${source.version}`;
    $("#pd-explain").textContent = `A test build from the branch ${source.test}: it becomes a draft, for trying on your own device (Show the file, then choose it on the device's settings page). Devices never see it, and the desk will not publish it; merge the branch into main and build from main to release it.`;
  }
  $("#pd-live").hidden = !!source.test;
  $("#pd-draft").textContent = source.test ? "Make the test draft" : "Make a draft to try first";
  $("#pd-ask").hidden = false;
  $("#pd-follow").hidden = true;
  $("#pd-live").disabled = $("#pd-draft").disabled = false;
  if (!dialog.open) dialog.showModal();
}

async function startPublish(draft) {
  $("#pd-live").disabled = $("#pd-draft").disabled = true;
  const body = { draft, notes: $("#pd-notes").value.trim() };
  if (publishing.upload) body.upload = publishing.upload;
  else Object.assign(body, { run: publishing.run, artifact: publishing.artifact });
  try {
    const job = await api("/api/publish", { method: "POST", body });
    follow(job.id, job);
  } catch (error) {
    $("#pd-live").disabled = $("#pd-draft").disabled = false;
    $("#pd-explain").textContent = error.message;
  }
}

async function follow(id, first) {
  following = id;
  const dialog = $("#publish-dialog");
  $("#pd-ask").hidden = true;
  $("#pd-follow").hidden = false;
  if (!dialog.open) dialog.showModal();
  let job = first;
  while (following === id) {
    if (!job) {
      try { job = await api(`/api/job/${id}`); } catch (error) { renderResult({ state: "failed", error: error.message }); break; }
    }
    renderJob(job);
    if (job.state !== "running") break;
    await new Promise((resolve) => setTimeout(resolve, 1500));
    job = null;
  }
  following = null;
  load(true);
}

function renderJob(job) {
  $("#pd-title").textContent = job.title;
  const took = job.seconds < 60 ? `${job.seconds} s` : `${Math.floor(job.seconds / 60)} min ${job.seconds % 60} s`;
  $("#pd-what").textContent = job.state === "running" ? `Working on it: ${took} so far. You can close this; it carries on.`
    : job.state === "done" ? `Finished in ${took}.` : `Stopped after ${took}.`;
  const marks = { waiting: "○", running: "", done: "✓", failed: "✕" };
  $("#pd-steps").replaceChildren(...job.steps.map((step) => el("li", { class: step.state },
    el("span", { class: "mark" }, step.state === "running" ? el("span", { class: "spinner", "aria-hidden": "true" }) : marks[step.state]),
    step.name)));
  $("#pd-said").textContent = job.lines.join("\n");
  renderResult(job);
}

function renderResult(job) {
  const box = $("#pd-result");
  if (job.state === "running") return box.replaceChildren();
  if (job.state === "failed") {
    box.replaceChildren(el("div", { class: "result bad" }, el("p", {}, el("strong", { text: "It was not published." })),
      el("p", { text: job.error || "Something went wrong." }),
      el("p", { class: "small", text: "Nothing reached the devices. What the release tool said is below." })));
    $("#pd-said-box").open = true;
    return;
  }
  const r = job.result;
  const devices = r.label;
  const parts = [el("p", {}, el("strong", { text: r.draft ? `A draft of ${r.version} is ready.` : `${r.version} is released.` }))];
  if (r.test_from) {
    parts.push(el("p", { text: `A test build from the branch ${r.test_from}. To try it on your own device: open its settings page, choose Device → Software → choose an update file, and pick the signed file (Show the file). It is never published to devices: when the branch is right, merge it into main and build from main.` }));
  } else if (r.draft) {
    parts.push(el("p", { text: `Devices do not see drafts. To try it on your own device: open its settings page, choose Device → Software → choose an update file, and pick the signed file (Show the file). When you are happy with it, publish it from "On the devices now".` }));
  } else {
    parts.push(el("p", { text: `${devices} find it within half a day and install it at night (or straight away from Install on their settings page).` }));
  }
  const message = el("span", { class: "hint" });
  parts.push(el("div", { class: "row" },
    el("a", { class: "button small secondary", href: r.url, target: "_blank", rel: "noopener" }, "See it on GitHub"),
    el("button", { class: "small quiet", type: "button", onclick: () => reveal(r.file, message) }, "Show the file"), message));
  box.replaceChildren(el("div", { class: "result good" }, parts));
}

$("#pd-live").addEventListener("click", () => startPublish(false));
$("#pd-draft").addEventListener("click", () => startPublish(true));
$("#pd-cancel").addEventListener("click", () => $("#publish-dialog").close());
$("#pd-close").addEventListener("click", () => $("#publish-dialog").close());
$("#publish-dialog").addEventListener("cancel", (event) => { if (following) event.preventDefault(); });

// ----- the header
$("#refresh").addEventListener("click", () => load(true));
$("#quit").addEventListener("click", async () => {
  try { await api("/api/quit", { method: "POST", body: {} }); } catch (e) { /* closed already */ }
  clearTimeout(timer);
  document.body.replaceChildren(el("div", { class: "closed" }, el("h1", { text: "The release desk is closed" }),
    el("p", { class: "muted", text: "You can close this tab. To open it again, double-click Release desk on your Desktop (or start-mac.command in device/release-desk)." })));
});

load(false);
