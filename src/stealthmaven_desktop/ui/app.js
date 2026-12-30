import {
  api, queued, unqueue, expected, el, country, COUNTRIES, BROWSERS, isSocks, canChangeIp, proxyName, ago,
  placeName, samePlace, freshCheck, checkedOpen, seen, sure, problem, readProfiles, SYSTEMS, systemName, wantedOs, presentIp,
} from "./lib.js";

const $ = (sel) => document.querySelector(sel);
const PAGE = 50;
const START_LIMIT = 10; // each browser takes several hundred MB
const EMPTY = {
  id: "", name: "", site: "", country: "", region: "", city: "", exit_os: "", proxy_kind: "nodemaven", proxy_url: "", folder: "",
  engine: "patchright", tags: "", timezone: "", locale: "", notes: "", cookies: "",
  count: "", proxies: "", // for several at once
  fixed: null, // the static IP a new profile gets
};

let profiles = [];
let shown = ""; // what the last drawing was made of
let loginSaved = true;
let engines = {};
let defaults = { country: "", engine: "patchright", all: false }; // what the form of a new profile starts with
let defaultsError = "";
let view = ""; // first | list | connections | proxies | form | settings; empty until the first answer
let folder = "";
let query = "";
let kind = "all";
let byLast = false;
let page = 0;
let selected = "";
let open = false; // the panel, where it covers the list
let menu = false;
let allNeeds = false;
let allDetails = false;
let past = {}; // {id, at, events, more, error}: the history of the selected profile, as of its event `at`
let allPast = false;
let prior = {}; // {id, key, events, before, error}: what came before the ban of the selected profile
let copying = null; // {when, size, full}: the settings of copies, once they are read
let onlyWrong = null; // whether Connections shows problems only; null until it is chosen
let lanes = PAGE; // how many of its IPs are drawn
let account = {}; // {key, left, frozen, same, at, error}: what the NodeMaven dashboard says
let accountAt = 0; // counts the changes of the key: an answer about the one before is dropped
let cityAsk = 0; // the timer or request for the cities, while there is one
let fixedIps = null; // {ips, error}: the account's static IPs, once they are asked for
const cities = new Map(); // country -> {list, error}: its cities, once they are asked for
const marked = new Set();
const busy = new Map(); // profile id -> what is being done with it
let form = { ...EMPTY };
let trouble = null; // {field, text} of the form
let advanced = false;
let how = "one"; // one | many | file: what the form makes
let file = null; // {name, rows}
let saving = false; // the form is being sent
let importing = false; // profiles from a file are being made

// Drawing. `draw` rebuilds the screen from the variables above; elements with `data-k`
// get their focus and cursor back, so a redraw does not disturb the person.

function draw() {
  if (!view) return; // the profiles are not here yet
  const had = document.activeElement;
  const key = had && had.dataset ? had.dataset.k : null;
  const cursor = key && had.tagName === "INPUT" && had.type !== "checkbox" ? had.selectionStart : null;
  const current = profiles.some((p) => p.id === selected);
  if (!current) { selected = ""; open = menu = false; }
  if (folder && !profiles.some((p) => p.folder === folder)) folder = "";
  $("#app").classList.toggle("wide", view !== "list" || !selected);
  $("#app").classList.toggle("open", open);
  $("#nav").replaceChildren(...sections());
  $("#main").replaceChildren(...{ first, list, connections, proxies, form: formView, settings }[view]());
  $("#side").replaceChildren(...(view === "list" && selected ? side(byId(selected)) : []));
  if (!key || document.activeElement === had) return;
  const now = document.querySelector(`[data-k="${CSS.escape(key)}"]`);
  if (!now) return;
  now.focus({ preventScroll: true });
  if (cursor != null && now.setSelectionRange) now.setSelectionRange(cursor, cursor);
}

function toast(text) {
  $("#toast").textContent = text;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => ($("#toast").textContent = ""), 6000);
}

const byId = (id) => profiles.find((p) => p.id === id);
const button = (text, onclick, attrs) => el("button", { type: "button", onclick, "data-k": `b:${text}`, ...attrs }, text);

const go = (to) => () => {
  view = to;
  open = menu = false;
  if (to !== "form") form = { ...EMPTY };
  if (to === "settings") {
    copying = null;
    defaultsError = "";
  }
  if (to === "proxies") { fixedIps = null; loadAccount(); }
  if (to === "connections") { onlyWrong = null; lanes = PAGE; }
  scrollTo(0, 0);
  draw();
  if (document.activeElement === document.body) focusOn("title");
};
const focusOn = (key) => document.querySelector(`[data-k="${CSS.escape(key)}"]`)?.focus();
const title = (text) => el("h1", { tabindex: "-1", "data-k": "title" }, text);

function sections() {
  if (view === "first") return [];
  const folders = [...new Set(profiles.map((p) => p.folder).filter(Boolean))].sort();
  const item = (name, value) =>
    el("button", {
      type: "button", "data-k": `folder:${value}`, "aria-current": view === "list" && folder === value ? "true" : null,
      onclick: () => { folder = value; page = 0; marked.clear(); go("list")(); },
    }, el("span", {}, name), el("span", {}, String(profiles.filter((p) => !value || p.folder === value).length)));
  return [
    item("All profiles", ""), ...folders.map((f) => item(f, f)), el("hr"),
    button("Connections", go("connections"), { "data-k": "connections", "aria-current": view === "connections" ? "true" : null }),
    button("Proxies", go("proxies"), { "data-k": "proxies", "aria-current": view === "proxies" ? "true" : null }),
    button("Settings", go("settings"), { "data-k": "settings", "aria-current": view === "settings" ? "true" : null }),
    account.key ? el("div", { class: "traffic" }, traffic()) : null,
  ].filter(Boolean);
}

// The list

const wrongWith = (p) => (busy.has(p.id) ? null : problem(p, loginSaved));
const isStopped = (p) => p.status.state === "stopped" && !busy.has(p.id) && !p.search;
/** Whether all that the profile asks of its exit was seen in the last check. */
const isKnown = (p) => freshCheck(p)?.ok === true && (!wantedOs(p) || !!freshCheck(p).os);
/** Whether something stands in the way of an account that is still in use. */
const needsYou = (p) => !p.banned && wrongWith(p) !== null;
const canStart = (p) => isStopped(p) && !p.banned && (!wrongWith(p) || wrongWith(p).at === 4);
const isReady = (p) => canStart(p) && fingerprintMark(p, wrongWith(p)) !== "bad" && isKnown(p);
const isUnchecked = (p) => canStart(p) && !isKnown(p) && !isSocks(p);
const KINDS = {
  all: ["All", () => true],
  need: ["Need you", needsYou],
  run: ["Running", (p) => p.status.state === "running"],
  ready: ["Ready", isReady],
  banned: ["Banned", (p) => !!p.banned],
};

/**
 * The checks as good, bad or unknown: proxy, location, the system where one is asked for,
 * what the browser says of itself, and for an account of a site that no other one there has
 * its IP. Null for a check the profile has not. Good only for what was really checked.
 */
function marks(p) {
  const running = p.status.state === "running";
  const wrong = wrongWith(p);
  const at = wrong ? wrong.at : null;
  const later = checkedOpen(p); // what it says of an open browser goes before its start
  const known = seen(p) && later?.ok !== false ? "good" : "unknown";
  const two = at === 0 ? ["bad", "unknown"] : at === 1 || later?.warning ? ["good", "bad"] : [known, known];
  const same = seen(p) && p.check?.os === wantedOs(p);
  const system = at === 2 ? "bad" : same ? "good" : "unknown";
  const own = at === 3 || (running && p.shared && !p.shared.kept) ? "bad" : seen(p)?.ip && !p.shared ? "good" : "unknown";
  return [...two, wantedOs(p) ? system : null, fingerprintMark(p, wrong), p.site ? own : null];
}

const fingerprintMark = (p, wrong) =>
  (wrong && wrong.at === 4) || p.fingerprint?.clashes.length ? "bad" : p.fingerprint ? "good" : "unknown";

const chain = (p) =>
  p.proxy_kind === "none" || p.banned
    ? null
    : el("span", { class: "chain", "aria-hidden": "true" }, marks(p).filter(Boolean).map((m) => el("i", { class: m })));

function state(p) {
  const say = (text, how) => el("span", { class: `state ${how || ""}` }, text);
  const s = p.status;
  if (s.state === "installing") return say("Downloading the browser, once per computer", "wait");
  if (p.search && p.search.tried === null) return say("Checking the exit", "wait");
  if (p.search && wantedOs(p)) return say(`Looking for ${a(systemName(wantedOs(p)))} IP, ${p.search.tried} tried`, "wait");
  if (busy.has(p.id)) return say(busy.get(p.id).what, "wait");
  const banned = p.banned && say(`Banned, ${dayOf(p.banned)}`, "bad");
  if (s.state === "running") return el("span", {}, el("span", { class: "badge" }, "Running"), banned);
  if (s.state === "saving") return say("Making a copy", "wait");
  if (s.state !== "stopped") return say("Starting", "wait");
  if (banned) return banned;
  const wrong = wrongWith(p);
  if (wrong) return say(wrong.text, "bad");
  if (p.fingerprint?.clashes.length) return say("What its browser says does not agree", "bad");
  if (p.proxy_kind === "none") return say("No proxy: sites see this computer's IP", "wait");
  if (isSocks(p)) return say("SOCKS5: not checked before a start", "wait");
  if (isReady(p)) return say("Ready");
  return say(freshCheck(p) ? "The exit's system could not be read" : "Not checked yet", "wait");
}

const a = (word) => `${/^[aeiou]/i.test(word) ? "an" : "a"} ${word}`;

function fixName(p, wrong) {
  if (wrong.at === 2) return `Find ${a(systemName(wantedOs(p)))} IP`;
  if (wrong.at === 3) return wrong.fix === "ip" ? "Give it its own IP" : "Give it another proxy";
  if (wrong.fix === "ip") {
    return wrong.at === 1 && p.country ? `Get an IP in ${country(p.country)}` : "Get a new IP";
  }
  if (wrong.fix === "keep") return `Keep ${country(wrong.to)}`;
  return { login: "Add the login", edit: "Edit profile", check: "Check again", retry: "Start again" }[wrong.fix];
}

function fix(p, wrong) {
  const does = { ip: () => askNewIp(p), keep: () => askKeep(p, wrong), login: go("settings"), edit: () => edit(p), check: () => check(p), retry: () => start(p) };
  return does[wrong.fix];
}

function action(p, where) {
  const k = { "data-k": `${where}:${p.id}` };
  const s = p.status.state;
  if (s === "saving") return button("Wait", null, { ...k, disabled: true });
  if (s !== "stopped") {
    return button(s === "running" ? "Stop" : "Cancel", () => stop(p), { ...k, disabled: busy.get(p.id)?.what === "Stopping" });
  }
  if (busy.get(p.id)?.waits) return button("Cancel", () => unqueue(p.id), k);
  if (p.search) return button("Cancel", () => stop(p), k);
  if (busy.has(p.id)) return button(busy.get(p.id).what, null, { ...k, disabled: true });
  if (p.banned) return button("What changed", () => choose(p), k);
  const wrong = wrongWith(p);
  if (!wrong) return button("Start", () => start(p), k);
  if (wrong.fix === "retry") return button("See why", () => choose(p), k);
  return button(fixName(p, wrong), fix(p, wrong), k);
}

function choose(p) {
  if (view !== "list") { // Connections may show one that a search or a group hides
    folder = query = "";
    kind = "all";
    view = "list";
    scrollTo(0, 0);
  }
  selected = p.id;
  open = true;
  menu = false;
  draw();
}

const nameButton = (p, where) => button(p.name, () => choose(p), { class: "name", "data-k": `${where}:${p.id}` });

function list() {
  const words = query.trim().toLowerCase();
  const here = profiles.filter((p) => !folder || p.folder === folder).filter((p) =>
    !words || [p.name, p.site, p.notes, p.folder, country(p.country), ...p.tags].join("\n").toLowerCase().includes(words));
  const found = here.filter(KINDS[kind][1]);
  if (byLast) found.sort((a, b) => b.last_used - a.last_used);
  const pages = Math.max(1, Math.ceil(found.length / PAGE));
  page = Math.min(page, pages - 1);
  const rows = found.slice(page * PAGE, page * PAGE + PAGE);
  for (const id of marked) if (!found.some((p) => p.id === id)) marked.delete(id);
  return [
    el("div", { class: "top" },
      title(folder || "All profiles"),
      el("input", {
        type: "search", "data-k": "search", "aria-label": "Search profiles", placeholder: "Search name, site, country",
        value: query, oninput: (e) => { query = e.target.value; page = 0; draw(); },
      }),
      button("New profile", newProfile, { "data-k": "new" })),
    kind === "all" ? needs(here) : null,
    marked.size ? bulkBar() : filterBar(here),
    rows.length ? table(rows, found) : nothing(words),
    pages > 1
      ? el("div", { class: "bar", style: "margin-top: 12px" },
          `${page * PAGE + 1} to ${page * PAGE + rows.length} of ${found.length}`,
          button("Back", () => { page--; draw(); }, { "data-k": "back", disabled: page === 0 }),
          button("Next", () => { page++; draw(); }, { "data-k": "next", disabled: page === pages - 1 }))
      : null,
  ].filter(Boolean);
}

function nothing(words) {
  if (words) {
    return el("div", { class: "empty" }, el("p", {}, `No profile matches "${query.trim()}".`),
      button("Clear search", () => { query = ""; draw(); }));
  }
  if (profiles.length) return el("div", { class: "empty" }, "No profiles here now.");
  return el("div", { class: "empty" }, el("p", {}, "No profiles yet. One profile is one account."),
    button("Create a profile", newProfile, { class: "main" }));
}

function needs(here) {
  const all = here.filter(needsYou).map((p) => [p, wrongWith(p)]);
  const noLogin = all.filter(([, wrong]) => wrong.fix === "login" && !loginSaved);
  const rows = all.filter((row) => !noLogin.includes(row));
  if (!all.length) return null;
  const top = allNeeds ? rows : rows.slice(0, 3);
  return el("section", { class: "needs", "aria-label": "Needs you" },
    el("h2", {}, "Needs you"),
    el("ul", {},
      noLogin.length
        ? el("li", {}, el("span", {}, el("b", {}, "NodeMaven login is not saved"),
            el("span", { class: "state bad" }, `${noLogin.length} ${noLogin.length === 1 ? "profile" : "profiles"} cannot open`)),
            button("Add the login", go("settings"), { "data-k": "add-login" }))
        : null,
      top.map(([p, wrong]) =>
        el("li", {}, el("span", {}, nameButton(p, "need-name"), el("span", { class: "state bad" }, wrong.text)), action(p, "need")))),
    rows.length > 3
      ? button(allNeeds ? "Show fewer" : `Show ${rows.length - 3} more`, () => { allNeeds = !allNeeds; draw(); }, { class: "plain", "data-k": "all-needs" })
      : null);
}

function filterBar(here) {
  const ready = here.filter(isReady);
  const unchecked = here.filter(isUnchecked);
  const checking = here.filter((p) => busy.get(p.id)?.checks).length;
  return el("div", { class: "bar" },
    el("div", { class: "pick", role: "group", "aria-label": "Show" },
      Object.entries(KINDS).filter(([k, [, test]]) => k !== "banned" || kind === k || here.some(test)).map(([k, [name, test]]) =>
        button(`${name} ${here.filter(test).length}`, () => { kind = k; page = 0; draw(); }, { "data-k": `kind:${k}`, "aria-pressed": String(kind === k) }))),
    el("span", { class: "gap" }),
    checking ? el("span", {}, `Checking, ${checking} left`) : null,
    unchecked.length
      ? button(`Check ${unchecked.length}`, () => unchecked.forEach((p) => check(p, true)), { "data-k": "check-all", title: "Ask each proxy where it exits" })
      : null,
    ready.length ? button(`Start ${ready.length} ready`, () => startMany(ready), { "data-k": "start-all" }) : null);
}

function bulkBar() {
  const chosen = profiles.filter((p) => marked.has(p.id));
  return el("div", { class: "bar" }, el("b", {}, `${marked.size} selected`),
    button("Start", () => startMany(chosen.filter(canStart), chosen.length), { "data-k": "bulk-start" }),
    button("Check", () => chosen.filter((p) => isStopped(p) && !isSocks(p)).forEach((p) => check(p, true)), { "data-k": "bulk-check" }),
    button("Move to group", () => askGroup(chosen), { "data-k": "bulk-group" }),
    chosen.every((p) => p.banned) ? null : button("Mark as banned", () => askBan(chosen.filter((p) => !p.banned)), { "data-k": "bulk-ban" }),
    button("Delete", () => askDelete(chosen), { "data-k": "bulk-delete" }),
    button("Clear", () => { marked.clear(); draw(); }, { class: "plain", "data-k": "bulk-clear" }));
}

function table(rows, found) {
  const sort = (name, last) =>
    el("th", { class: last ? "when-head" : null, "aria-sort": byLast === last ? (last ? "descending" : "ascending") : null },
      button(name, () => { byLast = last; page = 0; draw(); }, { "data-k": `sort:${last}` }));
  const all = rows.every((p) => marked.has(p.id));
  return el("table", {},
    el("thead", {}, el("tr", {},
      el("th", {}, el("input", {
        type: "checkbox", "data-k": "mark-all", "aria-label": found.length > rows.length ? "Select this page" : "Select all", checked: all,
        onchange: () => { rows.forEach((p) => (all ? marked.delete(p.id) : marked.add(p.id))); draw(); },
      })),
      sort("Profile", false), el("th", {}, "Location"), el("th", {}, "State"), sort("Last opened", true),
      el("th", {}, el("span", { class: "hidden-text" }, "Action")))),
    el("tbody", {}, rows.map((p) => {
      const at = seen(p);
      const place = p.proxy_kind === "none" ? "This computer" : country((at && at.country) || p.pinned_country || p.country);
      return el("tr", {
        "data-row": p.id, class: p.id === selected ? "selected" : null,
        onclick: (e) => { if (!e.target.closest("button, input")) choose(p); },
      },
        el("td", {}, el("input", {
          type: "checkbox", "data-k": `mark:${p.id}`, "aria-label": `Select ${p.name}`, checked: marked.has(p.id),
          onchange: () => { marked.has(p.id) ? marked.delete(p.id) : marked.add(p.id); draw(); },
        })),
        el("td", {}, nameButton(p, "name"), p.site || p.tags.length ? el("span", { class: "sub" }, [p.site, ...p.tags].filter(Boolean).join(", ")) : null),
        el("td", {}, (at && at.city) || place, at && at.city ? el("span", { class: "sub" }, place) : null),
        el("td", {}, chain(p), state(p)),
        el("td", { class: "when" }, ago(p.last_used)),
        el("td", { class: "act" }, action(p, "act")));
    })));
}

// Which account goes out through which IP

/** Whether the person let one of the two share this IP with the other. */
const allowed = (a, b) => a.shares.includes(`${b.id} ${a.exit.net}`) || b.shares.includes(`${a.id} ${b.exit.net}`);

/**
 * The accounts of one site among those on one IP: { site, ps, wrong }, or null when each is
 * of another site. `wrong` says that one still in use is there with one it may not share with.
 */
function meeting(ps) {
  let found = null;
  for (const site of new Set(ps.map((p) => p.exit?.site).filter(Boolean))) {
    const own = ps.filter((p) => p.exit.site === site);
    if (own.length < 2) continue;
    const wrong = own.some((a, i) => own.slice(i + 1).some((b) => !(a.banned && b.banned) && !allowed(a, b)));
    if (!found || wrong) found = { site, ps: own, wrong };
    if (wrong) break;
  }
  return found;
}

/** One whose present IP had an account of its site before, which may be elsewhere by now. */
const follower = (ps) => ps.find((p) => !p.banned && p.shared && !p.shared.kept);
const laneWrong = (ps) => ps.some(needsYou) || !!meeting(ps)?.wrong || !!follower(ps);
/** Whether each account's exit was just seen, and no other one of its site is or was there. */
const laneGood = (ps) => ps.every((p) => p.site && !p.banned && sure(p) && !p.shared) && !meeting(ps);

/** What the accounts on one IP mean to each other: [text, whether it is wrong], or null. */
function together(ps) {
  const met = meeting(ps);
  if (met?.wrong) return [`${met.ps.length} accounts of ${met.site} on one IP. The site could connect them. Checked again at start.`, true];
  const late = follower(ps);
  if (late) return [`${late.shared.name}, of the same site as ${late.name}, was on this IP: ${ago(late.shared.at)}.`, true];
  if (ps.length < 2) return null;
  if (met) return [met.ps.every((p) => p.banned) ? `Accounts of ${met.site}, all marked as banned.` : `Accounts of ${met.site}, as you allowed.`];
  return [ps.some((p) => !p.site) ? `${ps.length} accounts. Add their sites to be told when two are of one site.` : `${ps.length} accounts, each of another site.`];
}

function lane(ps, name, more, note) {
  const how = laneWrong(ps) ? "bad" : laneGood(ps) ? "good" : "";
  return el("section", { class: `lane ${how}`, "aria-label": name },
    el("div", { class: "exit" }, el("b", {}, name), more.filter(Boolean).map((text) => el("span", { class: "sub" }, text)),
      note ? el("span", { class: note[1] ? "state bad" : "sub" }, note[0]) : null),
    el("ul", {}, ps.map((p) => el("li", {},
      el("span", {}, nameButton(p, "lane-name"), p.site ? el("span", { class: "sub" }, p.site) : null),
      el("span", {}, state(p)), action(p, "lane")))));
}

function connections() {
  const byNet = new Map();
  const unknown = [];
  for (const p of profiles) {
    if (!p.exit) unknown.push(p);
    else byNet.set(p.exit.net, [...(byNet.get(p.exit.net) || []), p]);
  }
  const wrong = [...byNet.values()].filter(laneWrong);
  const bad = new Set(wrong);
  const all = [...byNet.values()].sort((a, b) => bad.has(b) - bad.has(a) || b.length - a.length);
  const lost = unknown.filter(needsYou);
  const quiet = unknown.filter((p) => !needsYou(p));
  const many = profiles.length > PAGE && wrong.length + lost.length > 0;
  const only = onlyWrong ?? many;
  const found = only ? wrong : all;
  const groups = [lost, only ? [] : quiet].filter((ps) => ps.length);
  const most = Math.max(found.length, ...groups.map((ps) => ps.length));
  const show = (name, value) => button(name, () => { onlyWrong = value; lanes = PAGE; draw(); }, { "data-k": `lanes:${value}`, "aria-pressed": String(only === value) });
  return [
    el("div", { class: "top" }, title("Connections")),
    el("p", { class: "note" }, "Which account goes out through which IP, as last seen. One account per IP is the safe picture. Red: two accounts of one site, or a profile that needs you. Green: seen within the hour, and no other account of its site is there."),
    el("div", { class: "bar" }, el("div", { class: "pick", role: "group", "aria-label": "Show" },
      show("All", false), show(`Problems ${wrong.length + lost.length}`, true))),
    ...found.slice(0, lanes).map((ps) => {
      const last = ps.reduce((a, b) => (b.exit.at > a.exit.at ? b : a)).exit;
      const place = last.city || (last.country ? country(last.country) : "Place not known");
      return lane(ps, place, [last.city && last.country && country(last.country), last.ip, `Seen: ${ago(last.at)}`], together(ps));
    }),
    ...groups.map((ps) => lane(ps.slice(0, lanes), "IP not known",
      [ps === lost ? "Each says what is wrong" : "Not opened or checked yet, or a SOCKS5 proxy", ps.length > lanes && `${lanes} of ${ps.length} are shown`])),
    most > lanes ? button(`Show ${Math.min(PAGE, most - lanes)} more`, () => { lanes += PAGE; draw(); }, { "data-k": "more-lanes" }) : null,
    most ? null : el("div", { class: "empty" }, only ? "No problems found." : "No profiles yet."),
  ].filter(Boolean);
}

// The selected profile

function side(p) {
  const wrong = wrongWith(p);
  const running = p.status.state !== "stopped";
  const free = isStopped(p);
  const buttons = [];
  if (!free) buttons.push(action(p, "side"));
  else if (!wrong) buttons.push(button("Start", () => start(p), { class: p.banned ? null : "main", "data-k": `side:${p.id}` }));
  else {
    buttons.push(button(fixName(p, wrong), fix(p, wrong), { class: "main", "data-k": `side:${p.id}` }));
    // Safe: a start asks the proxy itself, and opens nothing without its answer.
    if (wrong.at === 0 || wrong.at === 4) buttons.push(button("Start", () => start(p), { "data-k": "try" }));
    if (wrong.at === 1 && wrong.fix === "ip") buttons.push(button(`Keep ${country(wrong.to)}`, () => askKeep(p, wrong)));
    if (wrong.at === 2) buttons.push(button("Allow any system", () => askAnySystem(p)));
    if (wrong.at === 3) buttons.push(button("Share this IP", () => askShare(p)));
    if (wrong.other === "ip") buttons.push(button("Get a new IP", () => askNewIp(p)));
  }
  const item = (text, does, off, why) => button(text, () => { menu = false; draw(); does(); }, { disabled: off, title: off ? why : null });
  const detail = (name, value) => (value ? [el("dt", {}, name), el("dd", {}, value)] : []);
  const at = seen(p);
  return [
    button("Close", () => { open = menu = false; draw(); }, { class: "close", "data-k": "close" }),
    el("h2", {}, p.name),
    el("span", { class: "sub" }, p.last_used ? `Last opened: ${ago(p.last_used)}` : "Never opened"),
    el("div", { class: "go" }, buttons),
    el("div", { class: "go" },
      button("Edit", () => edit(p), { "data-k": "edit", disabled: running, title: running ? "Stop the profile first" : null }),
      el("div", { class: "menu" },
        button("More", () => { menu = !menu; draw(); }, { "data-k": "more", "aria-expanded": String(menu) }),
        menu
          ? el("div", {},
              item("Check the proxy", () => check(p), busy.has(p.id) || isSocks(p), isSocks(p) ? "A SOCKS5 proxy cannot be checked" : "Wait a moment"),
              item("Import cookies", () => importCookies(p)),
              item("Export cookies", () => exportCookies(p), p.status.state !== "running" || busy.has(p.id), "Start the profile first: only its browser can read them"),
              item("Change IP", () => askNewIp(p), !canChangeIp(p) || busy.has(p.id), "This proxy has one IP only"),
              p.pinned_country && !p.country ? item("Forget the country", () => askForget(p)) : null,
              item("Duplicate", () => duplicate(p)),
              item("Go back to a copy", () => askCopy(p), running, "Stop the profile first"),
              p.banned
                ? item("Remove the ban mark", () => during(p, { what: "Saving" }, () => api("PATCH", `profiles/${p.id}`, { banned: "" })))
                : item("Mark as banned", () => askBan([p])),
              item("Delete", () => askDelete([p]), running, "Stop the profile first"))
          : null)),
    wrong && wrong.at === null ? alert("The browser did not start", wrong.why) : null,
    p.status.state === "running" && p.status.error ? alert("Not all cookies were taken", p.status.error) : null,
    ...(p.banned ? beforeBan(p) : []),
    el("h3", {}, "Checks"), ...checks(p, wrong, at),
    el("h3", {}, "Details"),
    el("div", { class: "pick", role: "group", "aria-label": "Details shown" },
      [["Simple", false], ["All", true]].map(([name, value]) =>
        button(name, () => { allDetails = value; draw(); }, { "data-k": `details:${value}`, "aria-pressed": String(allDetails === value) }))),
    el("dl", {},
      detail("Site", p.site),
      detail("Proxy", proxyName(p)),
      p.proxy_kind === "nodemaven" ? detail("Country", country(p.country)) : [],
      p.proxy_kind === "nodemaven" ? detail("City", cityOf(p)) : [],
      detail("Opens only in", expected(p) && country(expected(p))),
      detail("System at the exit", systemName(wantedOs(p))),
      detail("Group", p.folder), detail("Tags", p.tags.join(", ")), detail("Notes", p.notes),
      allDetails
        ? [
            detail("IP", at && at.ip),
            detail("Time zone", p.timezone || (p.pinned_timezone ? `${p.pinned_timezone}, from the location` : "From the location")),
            detail("Language", p.locale || (p.pinned_locale ? `${p.pinned_locale}, from the location` : "From the location")),
            detail("Browser", BROWSERS[p.engine]),
            detail("Created", ago(p.created)),
          ].flat()
        : []),
    el("h3", {}, "History"), ...historyOf(p),
  ].filter(Boolean);
}

// What happened to the profile

const FIELDS = {
  name: "name", site: "site", folder: "group", tags: "tags", notes: "notes", engine: "browser", proxy_kind: "proxy",
  proxy_url: "proxy", country: "country", region: "region", city: "city", exit_os: "system at the exit", timezone: "time zone", locale: "language",
};

function lasted(e) {
  if (!e.until) return "";
  const minutes = Math.round((e.until - e.at) / 60);
  return minutes < 1 ? "under a minute" : minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

const place = (e) => [e.city, e.country && country(e.country)].filter(Boolean).join(", ");

/** An event in words: what happened, and a second line. `before` is the opening before it. */
function told(e, before, now) {
  const how = now === "running" ? "open now" : lasted(e);
  if (e.kind === "ip") return [place(e) ? `New IP while open, ${place(e)}` : "New IP while open", [e.ip, how].filter(Boolean).join(", ")];
  if (e.kind === "opened") {
    if (!e.up) return [now === "stopped" ? "Did not open" : "Opening", e.ip];
    const moved = before && before.ip && e.ip && before.ip !== e.ip;
    return [place(e) ? `Opened from ${place(e)}` : "Opened", [e.ip, moved && "another IP than before", how].filter(Boolean).join(", ")];
  }
  if (e.kind === "changed") return ["Settings changed", [...new Set(e.fields.map((f) => FIELDS[f] || f))].join(", ")];
  if (e.kind === "moved") return ["Not opened: another country", [country(e.country), e.ip].join(", ")];
  if (e.kind === "shared") return [`Not opened: same IP as ${e.other || "a deleted profile"}`, e.ip];
  if (e.kind === "new-ip") return ["Asked for a new IP"];
  if (e.kind === "kept") return ["Allowed to share an IP", e.ip];
  if (e.kind === "cookies") return ["Cookies imported", String(e.count)];
  if (e.kind === "same-cookies") return [`Given the same cookies as ${e.other || "a deleted profile"}`, e.domain];
  if (e.kind === "cookies-saved") return ["Cookies saved to a file", String(e.count)];
  if (e.kind === "no-copy") return ["No copy made at close", e.why];
  if (e.kind === "restored") return ["Went back to a copy", `made: ${ago(e.copied)}` + (e.unread ? `; files of before that could not be read and kept: ${e.unread}` : "")];
  if (e.kind === "banned") return e.day ? ["Marked as banned", `on ${dayOf(e.day)}`] : ["Ban mark removed"];
  if (e.kind === "country") return e.country ? [`${country(e.country)} accepted`] : ["Country forgotten"];
  return [e.kind];
}

function historyOf(p) {
  if (past.id !== p.id || past.at !== p.last_event) loadPast(p);
  const events = past.id === p.id ? past.events : null;
  const failed = past.id === p.id && past.error
    ? el("p", { class: "sub" }, `The history could not be read: ${past.error} `, button("Try again", () => loadPast(p), { class: "plain", "data-k": "retry-past" }))
    : null;
  if (!events) return [failed || el("p", { class: "sub" }, "Loading")];
  if (!events.length) return [el("p", { class: "sub" }, "Nothing yet. Every opening and its IP will be here.")];
  const rows = allPast ? events : events.slice(0, 5);
  return [
    failed,
    el("ul", { class: "past" }, rows.map((e) => {
      const before = events.find((other) => other.id < e.id && (other.kind === "opened" || other.kind === "ip") && other.up);
      const last = e === events.find((other) => other.kind === "opened" || other.kind === "ip");
      const [what, more] = told(e, before, last ? p.status.state : "stopped");
      return el("li", {}, el("span", {}, what), el("span", { class: "sub" }, [ago(e.at), more].filter(Boolean).join(" · ")));
    })),
    events.length > 5
      ? button(allPast ? "Show fewer" : `Show ${events.length - 5} more`, () => { allPast = !allPast; draw(); }, { class: "plain", "data-k": "all-past" })
      : null,
    allPast && past.more ? button("Show older", () => loadPast(p, events.at(-1).id), { class: "plain", "data-k": "older-past" }) : null,
  ];
}

/** Read the newest events of the profile, or with `before` the page of those older than it. */
async function loadPast(p, before) {
  const { events, more } = past.id === p.id ? past : {}; // what is here stays until the rest comes
  const mine = (past = { id: p.id, at: p.last_event, events, more });
  try {
    const got = await api("GET", `profiles/${p.id}/history${before ? `?before=${before}` : ""}`);
    if (before) mine.events = [...events, ...got.events];
    else {
      const older = got.more && events ? events.filter((e) => e.id < got.events.at(-1).id) : [];
      mine.events = [...got.events, ...older];
      if (older.length) got.more = more;
    }
    mine.more = got.more;
  } catch (e) {
    mine.error = e.message;
  }
  if (past === mine) drawList();
}

// What came before a ban

const DAYS_BEFORE = 7;
const dayOf = (day) => new Date(`${day}T12:00`).toLocaleDateString("en-GB",
  { day: "numeric", month: "short", ...(day.startsWith(`${new Date().getFullYear()}-`) ? {} : { year: "numeric" }) });

/** The start of the day so many days from that one, in seconds. */
function daysFrom(day, days) {
  const at = new Date(`${day}T00:00`);
  at.setDate(at.getDate() + days);
  return Math.floor(at / 1000);
}

/** The settings of a profile that a site can notice. */
const NOTICED = ["site", "engine", "proxy_kind", "proxy_url", "country", "region", "city", "exit_os", "timezone", "locale"];

/** What a site could see change, the newest first: {at, text}. An opening counts when it
 * differs from the one before it, and a start that did not open does not count. Imported
 * cookies and a copy gone back to are another session to the site, and an IP shared by
 * permission is two accounts in one place. */
function changesIn({ events, before }) {
  const rows = [];
  let last = before;
  for (const e of [...events].reverse()) {
    const say = (...text) => rows.unshift({ at: e.at, text: text.filter(Boolean).join(", ") });
    if (e.kind === "opened" || e.kind === "ip") {
      if (!e.up) continue;
      if (!last) say("First opening in the history");
      else {
        const [was, is] = [last.browser, e.browser].map((v) => parseInt(v, 10));
        if (last.country && e.country && last.country !== e.country) say(`Location moved from ${country(last.country)} to ${country(e.country)}`);
        else if (last.city && e.city && last.city !== e.city) say(`City changed from ${last.city} to ${e.city}`);
        else if (last.ip && e.ip && last.ip !== e.ip) say("New IP, same place");
        if (was && is && was !== is) say(`Browser changed from version ${was} to ${is}`);
      }
      last = { ...last, ...Object.fromEntries(Object.entries(e).filter(([, v]) => v)) };
    } else if (e.kind === "changed") {
      const seen = e.fields.filter((f) => NOTICED.includes(f));
      if (seen.length) say(...told({ ...e, fields: seen }));
    } else if (["kept", "country", "cookies", "same-cookies", "restored"].includes(e.kind)) say(...told(e));
  }
  return rows;
}

function beforeBan(p) {
  const key = `${p.banned} ${p.last_event}`;
  if (prior.id !== p.id || prior.key !== key) loadPrior(p, key);
  const head = el("h3", {}, `In the ${DAYS_BEFORE} days before the ban`);
  if (prior.error) {
    return [head, el("p", { class: "sub" }, `The history could not be read: ${prior.error} `, button("Try again", () => { prior = {}; draw(); }, { class: "plain", "data-k": "retry-prior" }))];
  }
  if (!prior.events) return [head, el("p", { class: "sub" }, "Loading")];
  // What was done after the account was marked is no part of what led to it.
  const mark = prior.events.find((e) => e.kind === "banned" && e.day === p.banned);
  const events = prior.events.filter((e) => !mark || e.id < mark.id);
  const rows = changesIn({ events, before: prior.before });
  const openings = events.filter((e) => (e.kind === "opened" || e.kind === "ip") && e.up);
  const opened = openings.length || prior.before?.until >= daysFrom(p.banned, -DAYS_BEFORE);
  const compared = [prior.before, ...openings].filter(Boolean);
  const unknown = [compared.every((e) => e.ip) ? "" : "IP and place", compared.every((e) => e.browser) ? "" : "browser version"].filter(Boolean);
  return [head,
    rows.length
      ? el("ul", { class: "past" }, rows.map((r) => el("li", {}, el("span", {}, r.text), el("span", { class: "sub" }, ago(r.at)))))
      : null,
    el("p", { class: "sub" }, rows.length ? "These are changes, not proof of the cause."
      : opened ? "The app noticed no change." : "The profile was not opened then."),
    opened && unknown.length ? el("p", { class: "sub" }, `Not known for every opening: ${unknown.join(", ")}.`) : null].filter(Boolean);
}

async function loadPrior(p, key) {
  const mine = (prior = { ...(prior.id === p.id ? prior : {}), id: p.id, key, error: null });
  try {
    Object.assign(mine, await api("GET", `profiles/${p.id}/history?from=${daysFrom(p.banned, -DAYS_BEFORE)}&to=${daysFrom(p.banned, 1)}`));
  } catch (e) {
    mine.error = e.message;
  }
  if (prior === mine) drawList();
}

const alert = (title, text, role) => el("div", { class: "alert", role }, el("b", {}, title), el("p", {}, text));

const SAME = "Graphics, fonts and hardware are this computer's own, the same in every profile.";

/** What was seen of the browser, in words. Agreement is said only of what was looked at. */
function fingerprintText(p, wrong) {
  const look = p.fingerprint;
  if (wrong && wrong.at === 4) return `${wrong.text}. ${wrong.why}`;
  if (!look) return `${isSocks(p) ? "Cannot be checked with a SOCKS5 proxy" : p.status.state === "running" ? "Could not be checked" : "Checked each time the browser opens"}. ${SAME}`;
  const when = p.status.state === "running" ? "" : ` Seen at the last opening: ${ago(look.at)}.`;
  if (look.clashes.length) return `${look.clashes.map((c) => c.text).join(". ")}. A site can see that.${when}`;
  return `What the browser says of itself agrees${look.place ? ", and its time fits the IP" : ". Its time could not be compared with the IP"}.${when} ${SAME}`;
}

function checks(p, wrong, at) {
  const row = (mark, name, text) => el("li", { class: mark }, el("b", {}, mark === "bad" ? `${name}: fix this` : name), text);
  const fingerprint = row(fingerprintMark(p, wrong), "Fingerprint", fingerprintText(p, wrong));
  if (p.proxy_kind === "none") {
    return [wrong && wrong.at === 3 ? alert(wrong.text, wrong.why) : null,
      el("p", { class: "sub" }, "No proxy. Sites see this computer's own IP: fine for one account, not for several."),
      el("ol", { class: "route" }, fingerprint)];
  }
  const check = freshCheck(p);
  const running = p.status.state === "running";
  const later = isSocks(p) ? "A SOCKS5 proxy cannot be checked" : "Not checked yet";
  const [proxy, place, system, , own] = marks(p);
  const os = at && p.check?.os;
  const where = at && [at.city, country(at.country)].filter(Boolean).join(", ");
  const near = at && at.city && p.proxy_kind === "nodemaven" && p.city && !samePlace(p.city, at.city)
    ? ` You asked for ${placeName(p.city)}. Most often it is a town near it, or the city of the IP is not known exactly.` : "";
  const follows = p.timezone || p.locale ? "Time zone or language is set by hand" : "Time zone and language follow it";
  return [
    el("span", { class: "sub", style: "margin: -6px 0 10px" },
      isSocks(p) ? "Never checked: the browser opens with whatever IP the proxy gives" : running ? "Checked when it opened" : check ? `Checked: ${ago(check.at)}. Again at every start` : "Checked at every start"),
    el("ol", { class: "route" },
      row(proxy, "Proxy", proxy === "bad" ? `${wrong.text}. ${wrong.why || ""}`
        : proxy === "good" ? (check && check.ms && !running ? `Answers in ${(check.ms / 1000).toFixed(1)} s` : "Answers") : later),
      row(place, "Location", place === "bad" ? `${wrong.text}. ${wrong.why}`
        : place === "good" ? `${where}.${near} ${follows}` : proxy === "bad" ? "Checked once the proxy answers" : later),
      system
        ? row(system, "System at the exit", system === "bad" ? `${wrong.text}. ${wrong.why}`
          : os ? systemName(os) : at ? "Could not be read" : proxy === "bad" ? "Checked once the proxy answers" : later)
        : null,
      fingerprint,
      row(own || "unknown", "Not shared", own === "bad" ? `Same IP as ${p.shared.name}. ${p.site} could connect the two`
        : !own ? "Add a site to see whether another account there was opened from the same IP"
          : p.shared ? (p.shared.kept ? `Shares its IP with ${p.shared.name}, as you allowed` : `At the last check it had the same IP as ${p.shared.name}. Checked again at start`)
            : own === "good" ? `No other ${p.site} profile was opened from this IP in the last 30 days`
              : proxy === "bad" ? "Checked once the proxy answers" : later)),
  ];
}

// What the buttons do

async function during(p, now, work) {
  if (busy.has(p.id)) return;
  busy.set(p.id, now);
  drawList();
  try {
    await work();
  } catch (e) {
    if (e.message && !e.message.endsWith("was cancelled")) toast(`${p.name}: ${e.message}`);
  } finally {
    if (busy.get(p.id) === now) busy.delete(p.id); // a stop may have taken over
    await refresh(true);
  }
}

/** `work` in its turn; until then the profile is shown waiting and can be taken out. */
function inTurn(p, what, work, more) {
  const now = { what: "Waiting", waits: true, ...more };
  return during(p, now, () => queued(p.id, () => {
    Object.assign(now, { what, waits: false });
    drawList();
    return work();
  }));
}

const start = (p) => inTurn(p, "Starting", () => api("POST", `profiles/${p.id}/start`));

function startMany(list, asked) {
  if (list.length > START_LIMIT) {
    return toast(`${list.length} browsers at once need a lot of memory. Select up to ${START_LIMIT}.`);
  }
  if (asked) toast(`Starting ${list.length} of ${asked}` + (list.length < asked ? ". The others run already, need you or are banned" : ""));
  marked.clear();
  list.forEach(start);
}

async function stop(p) {
  busy.delete(p.id); // a start under way is cancelled
  await during(p, { what: "Stopping" }, () => api("POST", `profiles/${p.id}/stop`));
}

const check = (p, quiet) =>
  inTurn(p, "Checking", async () => {
    const r = await api("POST", `profiles/${p.id}/check`);
    if (!quiet) toast(r.ok ? `${p.name}: ${[r.city, country(r.country)].filter(Boolean).join(", ")}, ${r.ip}` : `${p.name}: ${r.error}`);
  }, { checks: true });

const newIp = (p) =>
  inTurn(p, "Changing the IP", async () => {
    if (p.status.state === "running") await api("POST", `profiles/${p.id}/stop`);
    const now = await api("POST", `profiles/${p.id}/new-exit`);
    const r = now.check || (await api("POST", `profiles/${p.id}/check`));
    if (!r.ok) return toast(`${p.name}: ${r.error}`);
    const place = [r.city, country(r.country)].filter(Boolean).join(", ");
    const wrong = p.proxy_kind === "nodemaven" && p.country && r.country !== p.country;
    toast(`${p.name}: new IP in ${place}` + (wrong ? `, not in ${country(p.country)}. Try once more` : ""));
  });

function importCookies(p) {
  const input = el("input", { type: "file", accept: ".json,.txt" });
  const send = async (text, anyway) => {
    try {
      const r = await api("POST", `profiles/${p.id}/cookies`, { text, anyway });
      toast(`${p.name}: ${r.queued} cookies, in use ${r.applies}`);
      await refresh(true);
    } catch (e) {
      if (e.same) askSame(p.name, e.same, () => send(text, true));
      else toast(e.message);
    }
  };
  input.addEventListener("change", async () => {
    let text;
    try {
      text = await input.files[0].text();
    } catch {
      return toast(`${input.files[0].name} could not be read`);
    }
    send(text, false);
  });
  input.click();
}

const haveSame = (same) => `${same.name} has the same cookies of ${same.domain}`;

const exportCookies = (p) =>
  during(p, { what: "Saving the cookies" }, async () => {
    const r = await api("POST", `profiles/${p.id}/export-cookies`);
    toast(`${count(r.count, "cookie")} saved: ${r.file}. Who has this file has the account's logins`);
  });

// Questions

function ask(question, body, yes, does, careful) {
  const box = $("#dialog");
  const from = document.activeElement?.dataset?.k;
  box.onclose = () => {
    const now = document.activeElement;
    if (now === document.body || box.contains(now)) focusOn(from || "more");
  };
  const send = () => { box.close(); does(); };
  box.replaceChildren(el("form", { onsubmit: (e) => { e.preventDefault(); send(); } },
    el("h2", { id: "question" }, question), body,
    el("div", { class: "buttons" }, el("button", { class: "main" }, yes), button("Cancel", () => box.close(), { autofocus: careful }))));
  box.showModal();
}

function askNewIp(p) {
  const at = seen(p);
  const now = at ? [[at.city, country(at.country)].filter(Boolean).join(", "), at.ip].filter(Boolean).join(", ")
    : p.pinned_country ? country(p.pinned_country) : "Not known yet";
  const kind = wantedOs(p) ? `${a(systemName(wantedOs(p)))} IP`.replace(/^a/, "A") : "A new IP";
  const after = p.proxy_kind === "nodemaven" && p.country ? `${kind} in ${country(p.country)}` : `${kind}, in whatever country the proxy gives`;
  const works = !problem(p, loginSaved);
  ask("Change the IP?", el("div", {},
    el("p", {}, p.name),
    el("div", { class: "swap" }, el("span", {}, "Now"), el("span", {}, now), el("span", {}, "After"), el("span", {}, after)),
    p.status.state === "running" ? el("p", {}, "The browser is open. It will be closed first.") : null,
    wantedOs(p) ? el("p", {}, "Looking for it can take a minute. The present IP stays when none is found.") : null,
    works ? el("p", {}, "A new IP can make the site ask for a login again.") : null),
  p.status.state === "running" ? "Close it and change" : "Change the IP", () => newIp(p));
}

function askKeep(p, wrong) {
  ask(`Keep ${country(wrong.to)}?`, el("p", {},
    p.pinned_country && p.last_used
      ? `${p.name} was always opened from ${country(p.pinned_country)}. The site will see it move, and may ask for a login or limit the account.`
      : `${p.name} will open only in ${country(wrong.to)}.`),
  `Keep ${country(wrong.to)}`, () => during(p, { what: "Saving" }, () => api("POST", `profiles/${p.id}/repin`, { country: wrong.to })));
}

function askForget(p) {
  ask("Forget the country?", el("p", {}, `${p.name} opens only in ${country(p.pinned_country)} now. The next start will take whatever country the proxy gives, and keep to that one.`),
    "Forget", () => during(p, { what: "Saving" }, () => api("POST", `profiles/${p.id}/repin`)));
}

function askShare(p) {
  ask("Share this IP?", el("p", {}, `${p.site} will see ${p.name} and ${p.shared.name} on ${presentIp(p)}. It can connect the two accounts, and a ban of one can reach the other.`),
    "Share this IP", () => during(p, { what: "Saving" }, () => api("POST", `profiles/${p.id}/keep-ip`, { ip: presentIp(p), with: p.shared.id })));
}

function askAnySystem(p) {
  ask("Allow any system?", el("p", {}, `${p.name} will open whatever system its exit runs. The IP stays as it is.`),
    "Allow any system", () => during(p, { what: "Saving" }, () => api("PATCH", `profiles/${p.id}`, { exit_os: "" })));
}

function askSame(name, same, does) {
  ask("Import the same cookies?", el("div", {},
    el("p", {}, `${same.name} has the same cookies of ${same.domain}. The site could take the two profiles for one browser, and a ban of one can reach the other.${same.banned ? ` ${same.name} is marked as banned.` : ""}`),
    el("p", {}, `If the account moves to ${name}, delete ${same.name} first.`)),
  "Import anyway", does, true);
}

function askDelete(chosen) {
  const free = chosen.filter(isStopped);
  if (!free.length) return toast("Stop the profiles first");
  const one = free.length === 1;
  ask(one ? `Delete ${free[0].name}?` : `Delete ${free.length} profiles?`,
    el("p", {}, `${one ? "Its" : "Their"} cookies, logins and history on this computer are deleted too. This cannot be undone.` +
      (free.length < chosen.length ? ` ${chosen.length - free.length} running are left out.` : "")),
    one ? "Delete" : `Delete ${free.length}`,
    async () => {
      const failed = await each(free, (p) => api("DELETE", `profiles/${p.id}`));
      toast(failed || (one ? `Deleted ${free[0].name}` : `Deleted ${free.length} profiles`));
    }, true);
}

function askBan(chosen) {
  const now = new Date();
  const today = [now.getFullYear(), now.getMonth() + 1, now.getDate()].map((n) => String(n).padStart(2, "0")).join("-");
  const day = el("input", { type: "date", id: "ban-day", value: today, max: today, required: true });
  const one = chosen.length === 1;
  ask(one ? `Mark ${chosen[0].name} as banned?` : `Mark ${chosen.length} profiles as banned?`,
    el("div", {},
      el("p", {}, `${one ? "The profile stays, and shows" : "The profiles stay, and each shows"} what changed in the ${DAYS_BEFORE} days before.`),
      el("label", { for: "ban-day" }, "Day of the ban"), " ", day),
    "Mark as banned",
    async () => {
      const failed = await each(chosen, (p) => api("PATCH", `profiles/${p.id}`, { banned: day.value }));
      toast(failed || (one ? `${chosen[0].name} is marked as banned` : `Marked ${chosen.length}`));
    });
}

const inMb = (bytes) => (bytes < 1e6 ? "under 1 MB" : bytes < 1e9 ? `${Math.round(bytes / 1e6)} MB` : `${(bytes / 1e9).toFixed(1)} GB`);

async function askCopy(p) {
  let found;
  try {
    found = (await api("GET", `profiles/${p.id}/copies`)).copies;
  } catch (e) {
    return toast(`${p.name}: ${e.message}`);
  }
  if (!found.length) return toast(`${p.name} has no copies yet. Settings say when they are made`);
  const chosen = el("select", { id: "copy", style: "width: 100%" }, found.map((c) =>
    el("option", { value: c.id }, `${ago(c.at)}, ${inMb(c.size)}${c.undo ? ", before you went back" : ""}`)));
  ask("Go back to a copy?", el("div", {},
    el("label", { for: "copy", style: "display: block; margin-bottom: 6px" }, `Copies of ${p.name}`), chosen,
    el("p", {}, "Cookies, logins, tabs and browsing history become what they were then. Settings and the IP stay. A site may ask for a login again."),
    el("p", {}, "What the profile holds now is kept as a copy for a week.")),
  "Go back", () => during(p, { what: "Going back" }, async () => {
    await api("POST", `profiles/${p.id}/copies`, { copy: chosen.value });
    toast(`${p.name} is back at that copy`);
  }));
}

function askGroup(chosen) {
  const input = el("input", { "aria-label": "Group", list: "groups", autofocus: true, style: "width: 100%" });
  ask("Move to group", el("div", {}, input, groups(), el("p", { class: "sub" }, "A new name makes a new group. Empty takes them out of their group.")), "Move",
    async () => {
      const failed = await each(chosen, (p) => api("PATCH", `profiles/${p.id}`, { folder: input.value.trim() }));
      toast(failed || `Moved ${chosen.length}`);
    });
}

const groups = () =>
  el("datalist", { id: "groups" }, [...new Set(profiles.map((p) => p.folder).filter(Boolean))].map((f) => el("option", { value: f })));

/** Does `work` with every profile; the first failure's text, or "" when all went well. */
async function each(list, work) {
  const failed = [];
  await Promise.all(list.map((p) => queued(p.id, () => work(p)).catch((e) => failed.push(`${p.name}: ${e.message}`))));
  marked.clear();
  await refresh(true);
  return failed.length > 1 ? `${failed[0]}. ${failed.length - 1} more failed` : failed[0] || "";
}

// New profile and edit

function newProfile() {
  form = { ...EMPTY, folder, country: defaults.country, engine: engines[defaults.engine] === false ? EMPTY.engine : defaults.engine };
  trouble = null;
  advanced = defaults.all;
  how = "one";
  file = null;
  go("form")();
  focusOn("name");
}

const formOf = (p) => ({ ...Object.fromEntries(Object.keys(EMPTY).map((k) => [k, p[k] ?? ""])), tags: p.tags.join(", ") });

/** A new profile with the settings of this one: its own IP, no cookies, no notes. */
function duplicate(p) {
  newProfile();
  form = { ...formOf(p), id: "", name: `${p.name.slice(0, 94)}, copy`, notes: "" };
  form.proxy_url = ""; // its password is not known here, and most have one IP, which is taken
  advanced ||= !!(p.timezone || p.locale || p.engine !== "patchright");
  draw();
  focusOn("name");
}

function edit(p) {
  form = formOf(p);
  trouble = null;
  how = "one";
  advanced = !!(p.timezone || p.locale || p.engine !== "patchright");
  go("form")();
  focusOn("name");
}

function field(name, label, make, ...hints) {
  const wrong = trouble && trouble.field === name;
  const control = make({
    id: `f-${name}`, "data-k": name, value: form[name],
    "aria-invalid": wrong ? "true" : null, "aria-describedby": wrong || hints.length ? `h-${name}` : null,
    oninput: (e) => { form[name] = e.target.value; },
  });
  return el("div", { class: "field" }, el("label", { for: `f-${name}` }, label), control,
    wrong || hints.length ? el("small", { id: `h-${name}`, class: wrong ? "error" : null }, wrong ? trouble.text : hints) : null);
}

const input = (more) => (attrs) => el("input", { ...attrs, ...more });
const area = (attrs) => el("textarea", { ...attrs, rows: "2" });
const choice = (options, redraw) => (attrs) =>
  el("select", { ...attrs, oninput: (e) => { attrs.oninput(e); if (redraw) draw(); } },
    options.map(([value, name, off]) => el("option", { value, disabled: off }, name)));

/** This computer's system, which is also what its browsers tell sites, if an exit can match it. */
const HOST = [["Windows", /Windows/], ["Linux", /Linux/]].find(([, is]) => is.test(navigator.userAgent))?.[0];

const countriesWith = (code) =>
  [["", "Any country"], ...(!code || COUNTRIES.some(([c]) => c === code) ? [] : [[code, country(code)]]), ...COUNTRIES];
const browsers = () => Object.entries(BROWSERS).map(([k, name]) =>
  engines[k] === false ? [k, `${name}, not included here`, true] : [k, name]);

function formView() {
  const anyCity = (make) => (attrs) => make({ ...attrs, oninput: (e) => { form.region = form.city = ""; attrs.oninput(e); } });
  const socks = form.proxy_url.trim().startsWith("socks5:");
  const many = how === "many";
  const tab = (name, value) => button(name, () => {
    how = value;
    trouble = null;
    if (value === "many" && ["none", "static"].includes(form.proxy_kind)) form.proxy_kind = "nodemaven"; // they would share one IP
    draw();
  }, { "data-k": `tab:${value}`, "aria-pressed": String(how === value) });
  const head = [
    button("Back to profiles", go("list"), { class: "link", style: "margin-bottom: 12px" }),
    el("div", { class: "top", style: "max-width: 720px" }, title(form.id ? "Edit profile" : "New profile"),
      form.id ? null : el("div", { class: "pick", role: "group", "aria-label": "How" }, tab("One", "one"), tab("Several", "many"), tab("From a file", "file"))),
  ];
  if (how === "file") return [...head, importView()];
  const submit = (e) => { e.preventDefault(); many ? saveSeveral() : save(!form.id && e.submitter?.value !== "only"); };
  const redrawn = (more) => (attrs) => el("input", { ...attrs, ...more, oninput: (e) => { attrs.oninput(e); draw(); } });
  const names = many ? severalNames(2) : [];
  return [...head, el("form", { class: "panel", novalidate: true, onsubmit: submit },
    many
      ? field("name", "Name", redrawn({ maxlength: "95" }), `Numbers are added: ${names.join(", ")}.`)
      : field("name", "Name", input({ maxlength: "100" })),
    many ? field("count", "How many", redrawn({ inputmode: "numeric", autocomplete: "off" }), "Each gets its own IP and cookies.") : null,
    field("site", "Site", input({ placeholder: "facebook.com", autocomplete: "off", spellcheck: "false" }),
      "Opens at start. Also used to warn you when two accounts of one site have the same IP."),
    field("proxy_kind", "Proxy", choice([["nodemaven", "NodeMaven"], ...(form.fixed && !many ? [["static", `NodeMaven, static IP ${form.fixed.ip}`]] : []), ["custom", "My own proxy"], ...(many ? [] : [["none", "No proxy"]])], true),
      { nodemaven: "Home IP. It can change now and then, as at home. In another country the profile does not open.",
        static: form.fixed && `Always this IP, in ${placeOf(form.fixed)}. For one account of each site.`,
        custom: "The password goes to the system's password store, never to a file.",
        none: "Sites will see this computer's own IP. Fine for one account, not for several." }[form.proxy_kind]),
    form.proxy_kind === "nodemaven"
      ? field("country", "Country", anyCity(choice(countriesWith(form.country), true)), "Where the account's owner lives. Time zone and language follow it.")
      : null,
    form.proxy_kind === "nodemaven" && form.country ? cityField() : null,
    form.proxy_kind === "nodemaven"
      ? field("exit_os", "System at the exit", choice([["", "Any"], ...Object.entries(SYSTEMS)]),
          `Sites can see which system the device behind the IP runs. ${HOST ? `Your browser says ${HOST}. ` : ""}Finding such an IP can take a minute.`)
      : null,
    form.proxy_kind === "custom" && many
      ? field("proxies", "Proxy addresses", (attrs) => el("textarea", { ...attrs, rows: "5", autocomplete: "off", spellcheck: "false", placeholder: "host:port:login:password" }),
          "One per line, one for each profile. A single address with {session} in it serves all of them.")
      : null,
    form.proxy_kind === "custom" && !many
      ? field("proxy_url", "Proxy address", input({ placeholder: "host:port:login:password", autocomplete: "off", spellcheck: "false" }),
          form.id ? "The saved password stays while the address is the same." : "Also http://login:password@host:port. SOCKS5 works without a login only.")
      : null,
    field("folder", "Group", input({ list: "groups" })), groups(),
    el("details", { open: advanced || (form.proxy_kind === "custom" && socks), ontoggle: (e) => { advanced = e.target.open; } },
      el("summary", {}, "All settings"),
      field("engine", "Browser", choice(browsers()), SAME),
      field("timezone", "Time zone", input({ placeholder: "From the location", list: "zones" })),
      el("datalist", { id: "zones" }, Intl.supportedValuesOf("timeZone").map((z) => el("option", { value: z }))),
      field("locale", "Language", input({ placeholder: "From the location" }), "For example en-US."),
      field("tags", "Tags", input(), "Separate with commas."),
      form.id || many ? null : field("cookies", "Cookies", area, "Paste JSON or cookies.txt."),
      field("notes", "Notes", area)),
    trouble && !trouble.field ? alert("Not saved", trouble.text, "alert") : null,
    el("div", { class: "buttons" },
      el("button", { class: "main", disabled: saving, "data-k": "save" },
        many ? (saving ? "Creating" : `Create ${howMany() ? count(howMany(), "profile") : "profiles"}`) : form.id ? "Save" : "Create and open"),
      form.id || many ? null : el("button", { value: "only", disabled: saving, "data-k": "only" }, "Only create"),
      button("Cancel", go("list"), { class: "plain" })))];
}

const cityOf = (p) => (p.city ? `${placeName(p.city)}, ${placeName(p.region)}` : p.region && `Any city in ${placeName(p.region)}`);
const placeOf = (ip) => [ip.city, ip.country && country(ip.country)].filter(Boolean).join(", ");

function cityField() {
  const known = cities.get(form.country);
  if (account.key && !known) wantCities();
  const list = known?.list || [];
  const listed = !form.region || list.some((c) => c.city === form.city && c.region === form.region);
  const option = (c) => el("option", { value: `${c.region}/${c.city}` }, `${c.name}, ${c.region_name}`);
  const group = (label, many) => {
    const these = list.filter((c) => c.many === many);
    return these.length ? el("optgroup", { label }, these.map(option)) : null;
  };
  const hint = !account.key ? "To choose one, add your dashboard key in Settings."
    : !known ? "Loading the cities"
      : known.error ? known.error
        : "The IP is usually in the city or near it. Another city does not stop the profile from opening.";
  return field("city", "City", (attrs) => el("select", {
    ...attrs, value: form.region ? `${form.region}/${form.city}` : "",
    oninput: (e) => {
      const [region, ...rest] = e.target.value.split("/");
      Object.assign(form, { region, city: rest.join("/") });
    },
  }, el("option", { value: "" }, "Any city"),
    listed ? null : el("option", { value: `${form.region}/${form.city}` }, cityOf(form)),
    group("Many IPs", true), group("Fewer IPs", false)), hint);
}

/** Only this field again: the person may be in another one of the form. */
function drawCity() {
  const old = $("#f-city");
  if (view !== "form" || !old) return;
  const focused = document.activeElement === old;
  old.closest(".field").replaceWith(cityField());
  if (focused) focusOn("city");
}

/** One request at a time, for the country that is chosen by then: a person who goes through
 * the list with the arrow keys passes many, and a slow answer to each would hold up the rest
 * of the window. */
function wantCities() {
  cityAsk ||= setTimeout(async () => {
    const of = form.country;
    const key = accountAt;
    if (view === "form" && of && !cities.has(of)) {
      let said;
      try {
        said = { list: (await api("GET", `cities?country=${of}`)).cities };
      } catch (e) {
        said = { error: e.message };
        setTimeout(() => { if (cities.get(of) === said) cities.delete(of); }, 10000); // then a redraw asks again
      }
      if (key === accountAt) cities.set(of, said);
    }
    cityAsk = 0;
    drawCity(); // asks for the country chosen meanwhile
  }, 300);
}

/** Which field an error of the API is about. */
function blamed(text) {
  const [, head, rest] = /^([a-z ]+): (.*)$/s.exec(text) || [];
  const name = { name: "name", site: "site", country: "country", region: "city", city: "city", "exit system": "exit_os", engine: "engine", "custom proxy": "proxy_url" }[head];
  if (name) return { field: name, text: rest[0].toUpperCase() + rest.slice(1) };
  if (text.startsWith("a profile named")) return { field: "name", text: "Another profile has this name" };
  return { field: "", text };
}

/** What the API takes, from what the form holds. */
function bodyOf({ id, cookies, count, proxies, fixed, ...body }) {
  for (const k of ["folder", "site", "timezone", "locale"]) body[k] = body[k].trim();
  body.tags = body.tags.split(",").map((t) => t.trim()).filter(Boolean);
  if (body.proxy_kind !== "nodemaven") body.country = body.region = body.city = body.exit_os = "";
  body.proxy_url = body.proxy_kind === "custom" ? body.proxy_url.trim() : "";
  if (body.proxy_kind === "static") {
    delete body.proxy_kind;
    delete body.proxy_url;
    body.static_ip = `${fixed.order}/${fixed.id}`;
  }
  return body;
}

// Several at once

const MANY = 500;
const count = (n, what) => `${n} ${what}${n === 1 ? "" : "s"}`;

/** How many the form asks for, 0 when that is no number to go by. */
function howMany() {
  const n = Number(form.count);
  return Number.isInteger(n) && n >= 1 && n <= MANY ? n : 0;
}

/** The next names nobody has: the form's name and a number. */
function severalNames(n) {
  const taken = new Set(profiles.map((p) => p.name));
  const names = [];
  for (let i = 1; names.length < n; i++) {
    const name = `${form.name.trim() || "Shop"} ${i}`;
    if (!taken.has(name)) names.push(name);
  }
  return names;
}

/** What is wrong with the proxies for `n` profiles, or "". Repeats no address: it may hold
 * a password. */
function wrongProxies(proxies, n) {
  if (proxies.length === 1 && proxies[0].includes("{session}")) return "";
  if (proxies.length !== n) return `${proxies.length} ${proxies.length === 1 ? "address" : "addresses"} for ${count(n, "profile")}`;
  const again = proxies.findIndex((p, i) => !p.includes("{session}") && proxies.indexOf(p) !== i);
  return again < 0 ? "" : `Line ${again + 1} repeats line ${proxies.indexOf(proxies[again]) + 1}: two profiles would have one IP`;
}

/** Creates them one by one and stops at the first that fails: the form then holds the rest. */
async function saveSeveral() {
  if (saving) return;
  const mine = form;
  const n = howMany();
  const custom = form.proxy_kind === "custom";
  const proxies = custom ? form.proxies.split("\n").map((line) => line.trim()).filter(Boolean) : [];
  const stopAt = (field, text) => { trouble = { field, text }; draw(); focusOn(field); };
  if (!form.name.trim()) return stopAt("name", "Give them a name, for example the shop");
  if (!n) return stopAt("count", `A number from 1 to ${MANY}`);
  if (custom && wrongProxies(proxies, n)) return stopAt("proxies", wrongProxies(proxies, n));
  const names = severalNames(n);
  const body = bodyOf(form);
  const one = proxies.length === 1;
  let made = 0;
  let failed = "";
  saving = true;
  trouble = null;
  draw();
  try {
    for (; made < n; made++) {
      await api("POST", "profiles", { ...body, name: names[made], proxy_url: custom ? proxies[one ? 0 : made] : "" });
    }
  } catch (e) {
    failed = e.message;
  }
  saving = false;
  toast(`Created ${made} of ${n}` + (failed ? `. ${names[made]}: ${failed}` : ""));
  if (form !== mine || view !== "form") return refresh(true);
  if (!failed) {
    if (folder && folder !== body.folder) folder = "";
    query = "";
    kind = "all";
    await refresh(true);
    return go("list")();
  }
  form.count = String(n - made);
  if (custom && !one) form.proxies = proxies.slice(made).join("\n");
  const about = blamed(failed);
  if (about.field === "proxy_url") about.field = "proxies";
  if (about.field === "engine") advanced = true;
  trouble = { ...about, text: `${made ? `${made} of ${n} created. ` : ""}${names[made]}: ${about.text}` };
  await refresh(true);
  draw();
  $("[aria-invalid=true]")?.focus();
}

async function save(openIt, anyway = false) {
  if (saving) return;
  const mine = form;
  const name = form.name.trim();
  if (!name) {
    trouble = { field: "name", text: "Give it a name, for example the shop or the account" };
    draw();
    return focusOn("name");
  }
  const { id, cookies } = form;
  const body = { ...bodyOf(form), name };
  saving = true;
  draw();
  try {
    let made = null;
    if (id) await api("PATCH", `profiles/${id}`, body);
    else {
      made = await api("POST", "profiles", body);
      if (cookies.trim()) {
        try {
          await api("POST", `profiles/${made.id}/cookies`, { text: cookies, anyway });
        } catch (e) {
          advanced = true;
          try {
            await api("DELETE", `profiles/${made.id}`); // made a moment ago, holds nothing
          } catch {
            const why = e.same ? haveSame(e.same) : e.message;
            e.message = `${why}. ${name} was created without them: delete it, or add the cookies there`;
            e.same = null; // there is nothing left to ask: the name is taken
          }
          throw Object.assign(e, { field: "cookies" });
        }
      }
    }
    saving = false;
    if (form !== mine) { // the person went on to something else
      toast(`Saved ${name}`);
      return refresh(true);
    }
    trouble = null;
    selected = id || made.id;
    query = "";
    kind = "all";
    if (folder && folder !== body.folder) folder = "";
    form = { ...EMPTY };
    view = "list";
    await refresh(true);
    if (openIt && byId(selected)) start(byId(selected));
  } catch (e) {
    saving = false;
    if (form !== mine || view !== "form") return toast(`${name} is not saved: ${e.same ? haveSame(e.same) : e.message}`);
    trouble = e.field ? { field: e.field, text: e.message } : blamed(e.message);
    if (e.same) {
      trouble = { field: "cookies", text: haveSame(e.same) };
      askSame(name, e.same, () => save(openIt, true));
    }
    if (["engine", "cookies"].includes(trouble.field)) advanced = true;
    draw();
    $("[aria-invalid=true]")?.focus();
  }
}

// Profiles from a file

/** A proxy without its login, for the screen. A form that cannot be read shows nothing. */
function withoutLogin(proxy) {
  const rest = proxy.replace(/^[a-z0-9]+:\/\//i, "").replace(/\/$/, "");
  const at = rest.lastIndexOf("@");
  const host = at < 0 ? rest.split(":").slice(0, 2).join(":") : rest.slice(at + 1);
  const swapped = at >= 0 && /^[^:@]*\.[^:@]*:\d+$/.test(rest.slice(0, at));
  return !swapped && /^(localhost|[\w-]+(\.[\w-]+)+):\d{1,5}$/.test(host) ? host : "Own proxy";
}

function importView() {
  const good = file ? file.rows.filter((r) => !r.skip) : [];
  const cell = (r) => {
    if (r.body.proxy_url) return withoutLogin(r.body.proxy_url);
    const place = r.body.country ? [r.body.city, r.body.region, country(r.body.country)].filter(Boolean).join(", ") : "NodeMaven, any country";
    return r.body.exit_os ? `${place}, ${SYSTEMS[r.body.exit_os] || r.body.exit_os}` : place;
  };
  return el("div", { class: "panel" },
    el("div", { class: "field" }, el("label", { for: "f-file" }, "File"),
      el("input", { id: "f-file", type: "file", accept: ".csv,text/csv", "data-k": "file", onchange: readFile, disabled: importing }),
      el("small", {}, "CSV with a header row: name, and any of site, country, region, city, exit_os (windows or linux), proxy, folder, tags, engine, timezone, locale, notes.")),
    el("p", {}, "Nothing is created until you have seen the list."),
    trouble ? alert("Not imported", trouble.text, "alert") : null,
    file
      ? [
          el("div", { class: "scroll" }, el("table", {},
            el("thead", {}, el("tr", {}, ["Name", "Country or proxy", "Group", ""].map((h) => el("th", {}, h)))),
            el("tbody", {}, file.rows.map((r) => el("tr", {},
              el("td", {}, r.body.name), el("td", {}, cell(r)), el("td", {}, r.body.folder),
              el("td", {}, el("span", { class: r.done ? "state" : "state bad" }, r.done ? "Created" : r.notes.join(". ")))))))),
          el("div", { class: "buttons" },
            button(importing ? "Creating" : `Create ${good.length} ${good.length === 1 ? "profile" : "profiles"}`, createAll, { class: "main", disabled: importing || !good.length, "data-k": "create-all" }),
            button("Back to profiles", go("list"), { class: "plain" })),
        ]
      : null);
}

async function readFile(event) {
  const chosen = event.target.files[0];
  trouble = file = null;
  try {
    if (chosen) file = { rows: readProfiles(await chosen.text(), profiles) };
  } catch (e) {
    trouble = { text: e.message };
  }
  draw();
}

async function createAll() {
  const mine = file;
  importing = true;
  draw();
  const rows = file.rows.filter((r) => !r.skip);
  let made = 0;
  for (const row of rows) {
    try {
      await api("POST", "profiles", row.body);
      Object.assign(row, { done: true, skip: true });
      made++;
    } catch (e) {
      row.notes = [e.message];
    }
  }
  importing = false;
  await refresh(true);
  toast(`Created ${made} of ${rows.length}`);
  if (file !== mine || view !== "form") return;
  if (made === rows.length) go("list")();
  else draw();
}

// First run and settings

const login = { login: "", password: "" };
let loginError = "";

function loginFields() {
  const part = (key, label, more, hint) =>
    el("div", { class: "field" }, el("label", { for: `l-${key}` }, label),
      el("input", { id: `l-${key}`, "data-k": `login-${key}`, autocomplete: "off", value: login[key], oninput: (e) => { login[key] = e.target.value; }, ...more }),
      el("small", {}, hint));
  return [
    part("login", "Proxy Username", {}, "From your NodeMaven dashboard. Not your e-mail."),
    part("password", "Proxy Password", { type: "password" }, "Kept in the system's password store, never in a file."),
    loginError ? alert("Not saved", loginError, "alert") : null,
  ];
}

async function saveLogin(then) {
  if (!login.login.trim() || !login.password.trim()) loginError = "Enter both the username and the password.";
  else {
    try {
      await api("POST", "settings/nodemaven", login);
      login.login = login.password = loginError = "";
      loginSaved = true;
      loadAccount();
      toast("Saved. Check a profile to see that it works");
      return then();
    } catch (e) {
      loginError = e.message;
    }
  }
  draw();
}

const first = () => [
  el("form", { class: "panel", style: "margin-top: 4vh", onsubmit: (e) => { e.preventDefault(); saveLogin(newProfile); } },
    title("Open your first profile"),
    el("p", {}, "A profile is a separate browser with its own IP and cookies. One profile for one account. Graphics and fonts are still this computer's own, the same in every profile."),
    loginFields(),
    el("div", { class: "buttons" }, el("button", { class: "main" }, "Save and create a profile"),
      button("Use my own proxy", () => { newProfile(); form.proxy_kind = "custom"; draw(); }, { class: "plain" }),
      button("Import from a file", () => { newProfile(); how = "file"; draw(); }, { class: "plain" }))),
];

// The NodeMaven account: its traffic, its static IPs, its key

const LOW = 5e8; // bytes; a day of browsing with a few profiles

function traffic() {
  const { left, frozen, same, at, error } = account;
  const line = (text, bad) => el("b", { class: bad ? "state bad" : null }, text);
  const more = (text) => el("small", { class: "sub" }, text);
  if (left == null && !error) return [more("Asking NodeMaven for the traffic left")];
  if (left == null) return [line("Traffic not known", true), more(error)];
  return [
    line(left ? `${inMb(left)} left` : "No traffic left", left < LOW),
    more(frozen ? "NodeMaven traffic, frozen: the subscription has ended" : "NodeMaven traffic"),
    same ? null : more("The key is of another login than the saved one: a sub-user's, or another account's."),
    error ? more(`Seen: ${ago(at)}. Now ${error}`) : null,
  ];
}

async function loadAccount() {
  const before = accountAt;
  try {
    const said = await api("GET", "account");
    if (before !== accountAt) return;
    account = said;
  } catch {
    return; // the app itself does not answer, and says so elsewhere
  }
  if (view === "form") drawCity();
  else draw();
}

async function loadFixedIps() {
  const mine = (fixedIps = {});
  try {
    Object.assign(mine, await api("GET", "static-ips"));
  } catch (e) {
    mine.error = e.message;
  }
  if (fixedIps === mine && view === "proxies") draw();
}

function withFixedIp(ip) {
  newProfile();
  Object.assign(form, { proxy_kind: "static", fixed: ip });
  draw();
  focusOn("name");
}

/** Profiles by name, the first few of them. */
const named = (ps) => [ps.slice(0, 3).map((p) => nameButton(p, "of")), ps.length > 3 ? ` and ${ps.length - 3} more` : null].flat();
const rowsOf = (heads, rows) => el("div", { class: "scroll" }, el("table", {},
  el("thead", {}, el("tr", {}, heads.map((h) => el("th", {}, h || el("span", { class: "hidden-text" }, "Action"))))),
  el("tbody", {}, rows)));

function fixedPanel() {
  if (account.key && !fixedIps) loadFixedIps();
  const { ips, unread, error } = fixedIps || {};
  const soon = (ip) => new Date(ip.expires) - Date.now() < 3 * 864e5;
  const until = (ip) => (ip.expires ? new Date(ip.expires).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "Not known");
  return el("div", { class: "panel" }, el("h2", {}, "Static IPs"),
    el("p", {}, "One address that stays the same for as long as you pay for it. They are bought in the NodeMaven dashboard."),
    error ? alert("Not read", error) : null,
    unread ? alert("Not all are here", `${count(unread, "order")} could not be read. Open this screen again to retry.`) : null,
    ips && !ips.length && !unread ? el("p", {}, "There are none on this account.") : null,
    account.key && !ips && !error ? el("p", {}, "Loading") : null,
    ips && ips.length
      ? rowsOf(["IP", "Paid until", "Profiles", ""], ips.map((ip) => el("tr", {},
          el("td", {}, ip.ip, el("span", { class: "sub" }, placeOf(ip))),
          el("td", {}, el("span", { class: soon(ip) ? "state bad" : null }, until(ip))),
          el("td", {}, ip.profiles.length ? named(ip.profiles.map(byId).filter(Boolean)) : "None"),
          el("td", { class: "act" }, ip.protocol === "http"
            ? button("New profile", () => withFixedIp(ip), { "data-k": `fixed:${ip.id}`, "aria-label": `New profile on ${ip.ip}` })
            : el("span", { class: "sub" }, ip.protocol ? "SOCKS5 with a login: browsers cannot use it" : "Not known to be an HTTP proxy")))))
      : null);
}

function ownPanel() {
  const fixed = new Set((fixedIps?.ips || []).flatMap((ip) => ip.profiles));
  const own = new Map();
  for (const p of profiles) {
    if (p.proxy_kind !== "custom" || fixed.has(p.id)) continue;
    own.set(proxyName(p), [...(own.get(proxyName(p)) || []), p]);
  }
  const wrong = (ps) => ps.map(wrongWith).find((w) => w && w.at === 0);
  return el("div", { class: "panel" }, el("h2", {}, "Your own proxies"),
    own.size
      ? rowsOf(["Address", "Profiles", "State"], [...own].slice(0, PAGE).map(([address, ps]) => el("tr", {},
          el("td", {}, address), el("td", {}, named(ps)),
          el("td", {}, wrong(ps) ? el("span", { class: "state bad" }, wrong(ps).text)
            : ps.some((p) => freshCheck(p)?.ok) ? el("span", { class: "state" }, "Answers")
              : el("span", { class: "state wait" }, ps.every(isSocks) ? "Cannot be checked" : "Not checked yet")))))
      : el("p", { style: "margin-bottom: 0" }, "None. To use one, choose My own proxy in a profile."),
    own.size > PAGE ? el("p", {}, `And ${own.size - PAGE} more.`) : null);
}

function proxies() {
  const users = profiles.filter((p) => p.proxy_kind === "nodemaven").length;
  return [
    el("div", { class: "top" }, title("Proxies")),
    el("div", { class: "panel" }, el("h2", {}, "NodeMaven"),
      account.key ? el("div", { class: "traffic" }, traffic()) : null,
      el("p", {}, users ? `${count(users, "profile")} ${users === 1 ? "goes" : "go"} out through home IPs.` : "No profile goes out through home IPs."),
      account.key ? null : el("p", {}, "With your dashboard key you see the traffic left, choose a city and use static IPs."),
      account.key ? null : button("Add the key", () => { go("settings")(); focusOn("key"); }, { class: "main" })),
    account.key ? fixedPanel() : null,
    ownPanel(),
  ].filter(Boolean);
}

const typed = { key: "", error: "", saving: false };

/** `forget`: drop the saved key. Not what an empty field means. */
async function saveKey(key, forget) {
  if (typed.saving) return;
  if (key === "" && !forget) typed.error = "Paste the key first.";
  else {
    typed.saving = true;
    draw();
    try {
      const said = await api("POST", "settings/account", { key });
      accountAt += 1;
      account = said;
      Object.assign(typed, { key: "", error: "" });
      cities.clear();
      fixedIps = null;
      toast(!forget ? "The key works and is saved" : account.key ? "Forgotten here. NODEMAVEN_APIKEY on this computer still has a key" : "The key is forgotten");
    } catch (e) {
      typed.error = e.message;
    }
    typed.saving = false;
  }
  if (view !== "form") draw();
}

function keyPanel() {
  return el("form", { class: "panel", onsubmit: (e) => { e.preventDefault(); saveKey(typed.key.trim()); } },
    el("h2", {}, "NodeMaven dashboard key"),
    el("p", {}, account.key ? "A key is saved. It shows the traffic left, the cities and your static IPs."
      : "Not needed to open profiles. It shows the traffic left, lets you choose a city and use your static IPs."),
    el("div", { class: "field" }, el("label", { for: "l-key" }, "Dashboard key"),
      el("input", { id: "l-key", "data-k": "key", type: "password", autocomplete: "off", value: typed.key, oninput: (e) => { typed.key = e.target.value; } }),
      el("small", {}, "From Profile in the dashboard. It gives access to the whole account, so it is kept in the system's password store, never in a file.")),
    typed.error ? alert("Not saved", typed.error, "alert") : null,
    el("div", { class: "buttons" },
      el("button", { class: "main", disabled: typed.saving, "data-k": "save-key" }, typed.saving ? "Asking the dashboard" : "Save the key"),
      account.key ? button("Forget the key", () => saveKey("", true), { class: "plain", disabled: typed.saving }) : null));
}

const COPY_WHEN = [["close", "Every time a profile closes"], ["day", "Once a day"], ["never", "Never"]];

let copyingAsked = Promise.resolve(); // one request after another: the last choice is the one that stays

function loadCopying(when) {
  const mine = (copying = copying || {});
  const asked = (copyingAsked = copyingAsked.then(async () => {
    try {
      Object.assign(mine, { error: "" }, await (when ? api("POST", "settings/copies", { when }) : api("GET", "settings/copies")));
      if (when && asked === copyingAsked) toast("Saved");
    } catch (e) {
      mine.error = e.message;
    }
    if (copying === mine && asked === copyingAsked && view === "settings") draw();
  }));
}

let defaultsAsked = Promise.resolve(); // one request after another, as with the copies

function saveDefault(change) {
  const asked = (defaultsAsked = defaultsAsked.then(async () => {
    try {
      defaults = await api("POST", "settings/new-profiles", change);
      defaultsError = "";
      if (asked === defaultsAsked) toast("Saved");
    } catch (e) {
      defaultsError = e.message;
    }
    if (asked === defaultsAsked && view === "settings") draw(); // back to what is saved
  }));
}

function defaultsPanel() {
  const pick = (name, label, options, hint) => el("div", { class: "field" }, el("label", { for: `new-${name}` }, label),
    el("select", { id: `new-${name}`, "data-k": `new-${name}`, value: String(defaults[name]),
      onchange: (e) => saveDefault({ [name]: name === "all" ? e.target.value === "true" : e.target.value }) },
      options.map(([value, text, off]) => el("option", { value, disabled: off }, text))),
    hint ? el("small", {}, hint) : null);
  return el("div", { class: "panel" }, el("h2", {}, "New profiles"),
    el("p", {}, "What the form starts with. You can change it for each profile."),
    pick("country", "Country", countriesWith(defaults.country), "For NodeMaven proxies. Profiles from a file have their own."),
    pick("engine", "Browser", browsers()),
    pick("all", "Settings shown", [["false", "Simple"], ["true", "All settings"]]),
    defaultsError ? alert("Not saved", defaultsError, "alert") : null);
}

function copiesPanel() {
  if (!copying) loadCopying();
  return el("div", { class: "panel" }, el("h2", {}, "Copies of your profiles"),
    el("p", {}, "Cookies, logins and tabs, kept on this computer for when a crash or an update damages a profile. The last two are kept, and the last one of each of three days. To go back, open the More menu of a profile."),
    copying.when
      ? el("div", { class: "field" }, el("label", { for: "copies-when" }, "Make a copy"),
          el("select", { id: "copies-when", "data-k": "copies-when", value: copying.when, onchange: (e) => loadCopying(e.target.value) },
            COPY_WHEN.map(([value, name]) => el("option", { value }, name))),
          el("small", {}, copying.size ? `They take ${inMb(copying.size)}.` : "There are none yet."))
      : null,
    copying.full ? alert("The disk is almost full", "No copies are made until there is more room.") : null,
    copying.error ? alert("Not read or saved", copying.error, "alert") : null);
}

const settings = () => [
  el("div", { class: "top" }, title("Settings")),
  el("form", { class: "panel", onsubmit: (e) => { e.preventDefault(); saveLogin(draw); } },
    el("h2", {}, "NodeMaven proxies"),
    el("p", {}, loginSaved ? "A login is saved. Fill this in to replace it." : "No login is saved. Profiles with a NodeMaven proxy cannot open."),
    loginFields(),
    el("div", { class: "buttons" }, el("button", { class: "main" }, "Save"))),
  keyPanel(),
  defaultsPanel(),
  copiesPanel(),
  el("div", { class: "panel" }, el("h2", {}, "Always on"),
    el("p", { style: "margin-bottom: 0" }, "A profile does not open when its proxy does not answer, or when it exits in another country. Otherwise the site would see a sudden move. SOCKS5 proxies are the exception: they cannot be checked.")),
  el("div", { class: "panel" }, el("h2", {}, "What is asked outside"),
    el("p", { style: "margin-bottom: 0" }, "The location of an IP comes from ipinfo.io, and its system from tls.peet.ws, for profiles that ask for one. Both are asked through the profile's proxy. With a dashboard key, the app also asks NodeMaven's dashboard, from this computer's own IP.")),
  el("div", { class: "panel" }, el("h2", {}, "Automation"),
    el("p", { style: "margin-bottom: 0" }, "While the app is open, your scripts and AI assistants on this computer can open profiles through its local API. The README describes it.")),
];

// Keeping up with the app

/** Redraws the list, and leaves a form the person is filling in alone. */
function drawList() {
  if (view === "list" || view === "connections") draw();
}

async function refresh(always) {
  try {
    profiles = (await api("GET", "profiles")).profiles;
  } catch (e) {
    return toast(e.message);
  }
  if (!view) view = profiles.length || loginSaved ? "list" : "first";
  // The minute, because "checked" grows old by itself.
  const now = JSON.stringify([profiles, Math.floor(Date.now() / 60000)]);
  if (now === shown && !always) return;
  const opening = !shown;
  shown = now;
  if (opening) draw();
  else drawList();
}

async function poll() {
  await refresh();
  setTimeout(poll, 3000);
}

document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.code === "KeyF" && view === "list") {
    e.preventDefault();
    $("[data-k=search]").focus();
  }
  if (e.key === "Escape" && view === "list" && !$("#dialog").open && (menu || open)) {
    if (menu) menu = false;
    else open = false;
    draw();
  }
});
document.addEventListener("click", (e) => {
  if (menu && e.target.isConnected && !e.target.closest(".menu")) { menu = false; draw(); }
});

(async () => {
  try {
    [loginSaved, engines] = await Promise.all([
      api("GET", "settings/nodemaven").then((r) => r.configured), api("GET", "engines")]);
    defaults = await api("GET", "settings/new-profiles");
    account = await api("GET", "account?ask=0"); // whether there is a key, before the dashboard answers
  } catch (e) {
    toast(e.message);
  }
  poll();
  loadAccount();
  setInterval(() => { if (account.key && !document.hidden) loadAccount(); }, 300000);
})();
