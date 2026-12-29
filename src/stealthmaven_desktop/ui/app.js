import {
  api, queued, unqueue, expected, el, country, COUNTRIES, BROWSERS, isSocks, canChangeIp, proxyName, ago,
  freshCheck, seen, problem, readProfiles, SYSTEMS, systemName, wantedOs, presentIp,
} from "./lib.js";

const $ = (sel) => document.querySelector(sel);
const PAGE = 50;
const START_LIMIT = 10; // each browser takes several hundred MB
const EMPTY = {
  id: "", name: "", site: "", country: "", exit_os: "", proxy_kind: "nodemaven", proxy_url: "", folder: "",
  engine: "patchright", tags: "", timezone: "", locale: "", notes: "", cookies: "",
};

let profiles = [];
let shown = ""; // what the last drawing was made of
let loginSaved = true;
let engines = {};
let view = ""; // first | list | form | settings; empty until the first answer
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
const marked = new Set();
const busy = new Map(); // profile id -> what is being done with it
let form = { ...EMPTY };
let trouble = null; // {field, text} of the form
let advanced = false;
let fromFile = false;
let file = null; // {name, rows}
let saving = false; // the form is being sent
let importing = false; // profiles from a file are being made

// Drawing. `draw` rebuilds the screen from the variables above; elements with `data-k`
// get their focus and cursor back, so a redraw does not disturb the person.

function draw() {
  const had = document.activeElement;
  const key = had && had.dataset ? had.dataset.k : null;
  const cursor = key && had.tagName === "INPUT" && had.type !== "checkbox" ? had.selectionStart : null;
  const current = profiles.some((p) => p.id === selected);
  if (!current) { selected = ""; open = menu = false; }
  if (folder && !profiles.some((p) => p.folder === folder)) folder = "";
  $("#app").classList.toggle("wide", view !== "list" || !selected);
  $("#app").classList.toggle("open", open);
  $("#nav").replaceChildren(...sections());
  $("#main").replaceChildren(...{ first, list, form: formView, settings }[view]());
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
    button("Settings", go("settings"), { "data-k": "settings", "aria-current": view === "settings" ? "true" : null }),
  ];
}

// The list

const wrongWith = (p) => (busy.has(p.id) ? null : problem(p, loginSaved));
const isStopped = (p) => p.status.state === "stopped" && !busy.has(p.id) && !p.search;
/** Whether all that the profile asks of its exit was seen in the last check. */
const isKnown = (p) => freshCheck(p)?.ok === true && (!wantedOs(p) || !!freshCheck(p).os);
const isReady = (p) => isStopped(p) && !wrongWith(p) && isKnown(p);
const isUnchecked = (p) => isStopped(p) && !wrongWith(p) && !isKnown(p) && !isSocks(p);
const KINDS = {
  all: ["All", () => true],
  need: ["Need you", (p) => wrongWith(p) !== null],
  run: ["Running", (p) => p.status.state === "running"],
  ready: ["Ready", isReady],
};

/**
 * The checks as good, bad or unknown: proxy, location, the system where one is asked for,
 * and for an account of a site that no other one there has its IP. Null for a check the
 * profile has not. Good only for what was really checked.
 */
function marks(p) {
  const running = p.status.state === "running";
  const wrong = wrongWith(p);
  const at = wrong ? wrong.at : null;
  const known = seen(p) ? "good" : "unknown";
  const two = at === 0 ? ["bad", "unknown"] : at === 1 ? ["good", "bad"] : [known, known];
  const same = seen(p) && p.check?.os === wantedOs(p);
  const system = at === 2 ? "bad" : same ? "good" : "unknown";
  const own = at === 3 || (running && p.shared && !p.shared.kept) ? "bad" : seen(p)?.ip && !p.shared ? "good" : "unknown";
  return [...two, wantedOs(p) ? system : null, p.site ? own : null];
}

const chain = (p) =>
  p.proxy_kind === "none"
    ? null
    : el("span", { class: "chain", "aria-hidden": "true" }, marks(p).filter(Boolean).map((m) => el("i", { class: m })));

function state(p) {
  const say = (text, how) => el("span", { class: `state ${how || ""}` }, text);
  const s = p.status;
  if (s.state === "installing") return say("Downloading the browser, once per computer", "wait");
  if (p.search && p.search.tried === null) return say("Checking the exit", "wait");
  if (p.search && wantedOs(p)) return say(`Looking for ${a(systemName(wantedOs(p)))} IP, ${p.search.tried} tried`, "wait");
  if (busy.has(p.id)) return say(busy.get(p.id).what, "wait");
  if (s.state === "running") return el("span", { class: "badge" }, "Running");
  if (s.state !== "stopped") return say("Starting", "wait");
  const wrong = wrongWith(p);
  if (wrong) return say(wrong.text, "bad");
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
  if (s !== "stopped") {
    return button(s === "running" ? "Stop" : "Cancel", () => stop(p), { ...k, disabled: busy.get(p.id)?.what === "Stopping" });
  }
  if (busy.get(p.id)?.waits) return button("Cancel", () => unqueue(p.id), k);
  if (p.search) return button("Cancel", () => stop(p), k);
  if (busy.has(p.id)) return button(busy.get(p.id).what, null, { ...k, disabled: true });
  const wrong = wrongWith(p);
  if (!wrong) return button("Start", () => start(p), k);
  if (wrong.fix === "retry") return button("See why", () => choose(p), k);
  return button(fixName(p, wrong), fix(p, wrong), k);
}

function choose(p) {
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
  const all = here.map((p) => [p, wrongWith(p)]).filter(([, wrong]) => wrong);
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
      Object.entries(KINDS).map(([k, [name, test]]) =>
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
    button("Start", () => startMany(chosen.filter((p) => isStopped(p) && !wrongWith(p)), chosen.length), { "data-k": "bulk-start" }),
    button("Check", () => chosen.filter((p) => isStopped(p) && !isSocks(p)).forEach((p) => check(p, true)), { "data-k": "bulk-check" }),
    button("Move to group", () => askGroup(chosen), { "data-k": "bulk-group" }),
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

// The selected profile

function side(p) {
  const wrong = wrongWith(p);
  const running = p.status.state !== "stopped";
  const free = isStopped(p);
  const buttons = [];
  if (!free) buttons.push(action(p, "side"));
  else if (!wrong) buttons.push(button("Start", () => start(p), { class: "main", "data-k": `side:${p.id}` }));
  else {
    buttons.push(button(fixName(p, wrong), fix(p, wrong), { class: "main", "data-k": `side:${p.id}` }));
    // Safe: a start asks the proxy itself, and opens nothing without its answer.
    if (wrong.at === 0) buttons.push(button("Start", () => start(p), { "data-k": "try" }));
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
              item("Change IP", () => askNewIp(p), !canChangeIp(p) || busy.has(p.id), "This proxy has one IP only"),
              p.pinned_country && !p.country ? item("Forget the country", () => askForget(p)) : null,
              item("Delete", () => askDelete([p]), running, "Stop the profile first"))
          : null)),
    wrong && wrong.at === null ? alert("The browser did not start", wrong.why) : null,
    p.status.state === "running" && p.status.error ? alert("Not all cookies were taken", p.status.error) : null,
    el("h3", {}, "Checks"), ...checks(p, wrong, at),
    el("h3", {}, "Details"),
    el("div", { class: "pick", role: "group", "aria-label": "Details shown" },
      [["Simple", false], ["All", true]].map(([name, value]) =>
        button(name, () => { allDetails = value; draw(); }, { "data-k": `details:${value}`, "aria-pressed": String(allDetails === value) }))),
    el("dl", {},
      detail("Site", p.site),
      detail("Proxy", proxyName(p)),
      p.proxy_kind === "nodemaven" ? detail("Country", country(p.country)) : [],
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
  proxy_url: "proxy", country: "country", exit_os: "system at the exit", timezone: "time zone", locale: "language",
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

const alert = (title, text, role) => el("div", { class: "alert", role }, el("b", {}, title), el("p", {}, text));

const SAME = "Graphics, fonts and hardware are this computer's own, the same in every profile.";

function checks(p, wrong, at) {
  if (p.proxy_kind === "none") {
    return [wrong && wrong.at === 3 ? alert(wrong.text, wrong.why) : null, el("p", { class: "sub" }, `No proxy. Sites see this computer's own IP: fine for one account, not for several. ${SAME}`)];
  }
  const check = freshCheck(p);
  const running = p.status.state === "running";
  const later = isSocks(p) ? "A SOCKS5 proxy cannot be checked" : "Not checked yet";
  const [proxy, place, system, own] = marks(p);
  const os = at && p.check?.os;
  const where = at && [at.city, country(at.country)].filter(Boolean).join(", ");
  const follows = p.timezone || p.locale ? "Time zone or language is set by hand" : "Time zone and language follow it";
  const row = (mark, name, text) => el("li", { class: mark }, el("b", {}, mark === "bad" ? `${name}: fix this` : name), text);
  return [
    el("span", { class: "sub", style: "margin: -6px 0 10px" },
      isSocks(p) ? "Never checked: the browser opens with whatever IP the proxy gives" : running ? "Checked when it opened" : check ? `Checked: ${ago(check.at)}. Again at every start` : "Checked at every start"),
    el("ol", { class: "route" },
      row(proxy, "Proxy", proxy === "bad" ? `${wrong.text}. ${wrong.why || ""}`
        : proxy === "good" ? (check && check.ms && !running ? `Answers in ${(check.ms / 1000).toFixed(1)} s` : "Answers") : later),
      row(place, "Location", place === "bad" ? `${wrong.text}. ${wrong.why}`
        : place === "good" ? `${where}. ${follows}` : proxy === "bad" ? "Checked once the proxy answers" : later),
      system
        ? row(system, "System at the exit", system === "bad" ? `${wrong.text}. ${wrong.why}`
          : os ? systemName(os) : at ? "Could not be read" : proxy === "bad" ? "Checked once the proxy answers" : later)
        : null,
      row("unknown", "Fingerprint", SAME),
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
  if (asked) toast(`Starting ${list.length} of ${asked}` + (list.length < asked ? ". The others run already or need you" : ""));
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
  input.addEventListener("change", async () => {
    try {
      const r = await api("POST", `profiles/${p.id}/cookies`, { text: await input.files[0].text() });
      toast(`${p.name}: ${r.queued} cookies, in use ${r.applies}`);
    } catch (e) {
      toast(e.message);
    }
  });
  input.click();
}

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
  form = { ...EMPTY, folder };
  trouble = null;
  advanced = fromFile = false;
  file = null;
  go("form")();
  focusOn("name");
}

function edit(p) {
  form = Object.fromEntries(Object.keys(EMPTY).map((k) => [k, p[k] ?? ""]));
  form.tags = p.tags.join(", ");
  trouble = null;
  fromFile = false;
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

function formView() {
  const known = COUNTRIES.some(([c]) => c === form.country) || !form.country;
  const countries = [["", "Any country"], ...(known ? [] : [[form.country, country(form.country)]]), ...COUNTRIES];
  const socks = form.proxy_url.trim().startsWith("socks5:");
  const tab = (name, value) => button(name, () => { fromFile = value; draw(); }, { "data-k": `tab:${value}`, "aria-pressed": String(fromFile === value) });
  const head = [
    button("Back to profiles", go("list"), { class: "link", style: "margin-bottom: 12px" }),
    el("div", { class: "top", style: "max-width: 720px" }, title(form.id ? "Edit profile" : "New profile"),
      form.id ? null : el("div", { class: "pick", role: "group", "aria-label": "How" }, tab("One", false), tab("From a file", true))),
  ];
  if (fromFile) return [...head, importView()];
  return [...head, el("form", { class: "panel", novalidate: true, onsubmit: (e) => { e.preventDefault(); save(!form.id && e.submitter?.value !== "only"); } },
    field("name", "Name", input({ maxlength: "100" })),
    field("site", "Site", input({ placeholder: "facebook.com", autocomplete: "off", spellcheck: "false" }),
      "Opens at start. Also used to warn you when two accounts of one site have the same IP."),
    field("proxy_kind", "Proxy", choice([["nodemaven", "NodeMaven"], ["custom", "My own proxy"], ["none", "No proxy"]], true),
      { nodemaven: "Home IP. It can change now and then, as at home. In another country the profile does not open.",
        custom: "The password goes to the system's password store, never to a file.",
        none: "Sites will see this computer's own IP. Fine for one account, not for several." }[form.proxy_kind]),
    form.proxy_kind === "nodemaven"
      ? field("country", "Country", choice(countries), "Where the account's owner lives. Time zone and language follow it.")
      : null,
    form.proxy_kind === "nodemaven"
      ? field("exit_os", "System at the exit", choice([["", "Any"], ...Object.entries(SYSTEMS)]),
          `Sites can see which system the device behind the IP runs. ${HOST ? `Your browser says ${HOST}. ` : ""}Finding such an IP can take a minute.`)
      : null,
    form.proxy_kind === "custom"
      ? field("proxy_url", "Proxy address", input({ placeholder: "host:port:login:password", autocomplete: "off", spellcheck: "false" }),
          form.id ? "The saved password stays while the address is the same." : "Also http://login:password@host:port. SOCKS5 works without a login only.")
      : null,
    field("folder", "Group", input({ list: "groups" })), groups(),
    el("details", { open: advanced || (form.proxy_kind === "custom" && socks), ontoggle: (e) => { advanced = e.target.open; } },
      el("summary", {}, "All settings"),
      field("engine", "Browser", choice(Object.entries(BROWSERS).map(([k, name]) =>
        engines[k] === false ? [k, `${name}, not included here`, true] : [k, name])), SAME),
      field("timezone", "Time zone", input({ placeholder: "From the location", list: "zones" })),
      el("datalist", { id: "zones" }, Intl.supportedValuesOf("timeZone").map((z) => el("option", { value: z }))),
      field("locale", "Language", input({ placeholder: "From the location" }), "For example en-US."),
      field("tags", "Tags", input(), "Separate with commas."),
      form.id ? null : field("cookies", "Cookies", area, "Paste JSON or cookies.txt."),
      field("notes", "Notes", area)),
    trouble && !trouble.field ? alert("Not saved", trouble.text, "alert") : null,
    el("div", { class: "buttons" },
      el("button", { class: "main", disabled: saving, "data-k": "save" }, form.id ? "Save" : "Create and open"),
      form.id ? null : el("button", { value: "only", disabled: saving, "data-k": "only" }, "Only create"),
      button("Cancel", go("list"), { class: "plain" })))];
}

/** Which field an error of the API is about. */
function blamed(text) {
  const [, head, rest] = /^([a-z ]+): (.*)$/s.exec(text) || [];
  const name = { name: "name", site: "site", country: "country", "exit system": "exit_os", engine: "engine", "custom proxy": "proxy_url" }[head];
  if (name) return { field: name, text: rest[0].toUpperCase() + rest.slice(1) };
  if (text.startsWith("a profile named")) return { field: "name", text: "Another profile has this name" };
  return { field: "", text };
}

async function save(openIt) {
  if (saving) return;
  const mine = form;
  const name = form.name.trim();
  if (!name) {
    trouble = { field: "name", text: "Give it a name, for example the shop or the account" };
    draw();
    return focusOn("name");
  }
  const { id, cookies, ...body } = form;
  for (const k of ["folder", "site", "timezone", "locale"]) body[k] = body[k].trim();
  body.name = name;
  body.tags = form.tags.split(",").map((t) => t.trim()).filter(Boolean);
  if (body.proxy_kind !== "nodemaven") body.country = body.exit_os = "";
  body.proxy_url = body.proxy_kind === "custom" ? body.proxy_url.trim() : "";
  saving = true;
  draw();
  try {
    let made = null;
    if (id) await api("PATCH", `profiles/${id}`, body);
    else {
      made = await api("POST", "profiles", body);
      if (cookies.trim()) {
        try {
          await api("POST", `profiles/${made.id}/cookies`, { text: cookies });
        } catch (e) {
          advanced = true;
          try {
            await api("DELETE", `profiles/${made.id}`); // made a moment ago, holds nothing
          } catch {
            e.message += `. ${name} was created without them: delete it, or add the cookies there`;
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
    if (form !== mine || view !== "form") return toast(`${name} is not saved: ${e.message}`);
    trouble = e.field ? { field: e.field, text: e.message } : blamed(e.message);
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
    const place = r.body.country ? country(r.body.country) : "NodeMaven, any country";
    return r.body.exit_os ? `${place}, ${SYSTEMS[r.body.exit_os] || r.body.exit_os}` : place;
  };
  return el("div", { class: "panel" },
    el("div", { class: "field" }, el("label", { for: "f-file" }, "File"),
      el("input", { id: "f-file", type: "file", accept: ".csv,text/csv", "data-k": "file", onchange: readFile, disabled: importing }),
      el("small", {}, "CSV with a header row: name, and any of site, country, exit_os (windows or linux), proxy, folder, tags, engine, timezone, locale, notes.")),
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
      button("Import from a file", () => { newProfile(); fromFile = true; draw(); }, { class: "plain" }))),
];

const settings = () => [
  el("div", { class: "top" }, title("Settings")),
  el("form", { class: "panel", onsubmit: (e) => { e.preventDefault(); saveLogin(draw); } },
    el("h2", {}, "NodeMaven proxies"),
    el("p", {}, loginSaved ? "A login is saved. Fill this in to replace it." : "No login is saved. Profiles with a NodeMaven proxy cannot open."),
    loginFields(),
    el("div", { class: "buttons" }, el("button", { class: "main" }, "Save"))),
  el("div", { class: "panel" }, el("h2", {}, "Always on"),
    el("p", { style: "margin-bottom: 0" }, "A profile does not open when its proxy does not answer, or when it exits in another country. Otherwise the site would see a sudden move. SOCKS5 proxies are the exception: they cannot be checked.")),
  el("div", { class: "panel" }, el("h2", {}, "What is asked outside"),
    el("p", { style: "margin-bottom: 0" }, "The location of an IP comes from ipinfo.io, and its system from tls.peet.ws, for profiles that ask for one. Both are asked through the profile's proxy.")),
  el("div", { class: "panel" }, el("h2", {}, "Automation"),
    el("p", { style: "margin-bottom: 0" }, "While the app is open, your scripts and AI assistants on this computer can open profiles through its local API. The README describes it.")),
];

// Keeping up with the app

/** Redraws the list, and leaves a form the person is filling in alone. */
function drawList() {
  if (view === "list") draw();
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
  } catch (e) {
    toast(e.message);
  }
  poll();
})();
