// What the window knows and has no screen for: the API, files, countries, and what is
// wrong with a profile.

// The token rides in the URL fragment, which is never sent to the server; drop it from
// the address bar once read. sessionStorage keeps it across a reload of this window only.
const TOKEN = (() => {
  const fromHash = new URLSearchParams(location.hash.slice(1)).get("token");
  try {
    if (fromHash) sessionStorage.setItem("token", fromHash);
    return fromHash || sessionStorage.getItem("token") || "";
  } catch {
    return fromHash || "";
  }
})();
history.replaceState(null, "", location.pathname);

export async function api(method, path, body) {
  let res;
  try {
    res = await fetch(`/api/v1/${path}`, {
      method,
      headers: Object.assign(
        { Authorization: `Bearer ${TOKEN}` },
        body ? { "Content-Type": "application/json" } : {}
      ),
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new Error("The app does not answer. Close it and open it again.");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.error || `HTTP ${res.status}`), { same: data.same });
  return data;
}

// Starts and checks take long, and a browser opens 6 connections to one address at most:
// some have to stay free for everything else.
const LIMIT = 4;
let active = 0;
const waiting = [];

export async function queued(id, work) {
  if (active >= LIMIT) await new Promise((go, stop) => waiting.push({ id, go, stop }));
  else active++;
  try {
    return await work();
  } finally {
    if (waiting.length) waiting.shift().go();
    else active--;
  }
}

/** Take out what waits for its turn under `id`. Its promise fails with no message. */
export function unqueue(id) {
  const at = waiting.findIndex((w) => w.id === id);
  if (at >= 0) waiting.splice(at, 1)[0].stop(new Error(""));
}

/** An element. Children are nodes or text, never HTML: names and errors come from outside. */
export function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "value") node.value = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  node.append(...children.flat().filter((c) => c != null && c !== false));
  if (tag === "select" && attrs && attrs.value != null) node.value = attrs.value;
  return node;
}

const CODES = (
  "ad ae af ag ai al am ao ar at au aw az ba bb bd be bf bg bh bi bj bm bn bo br bs bt bw by bz " +
  "ca cd cf cg ch ci cl cm cn co cr cu cv cw cy cz de dj dk dm do dz ec ee eg es et fi fj fr " +
  "ga gb gd ge gf gh gi gm gn gp gq gr gt gu gw gy hk hn hr ht hu id ie il in iq ir is it jm jo jp " +
  "ke kg kh km kn kr kw ky kz la lb lc lk lr ls lt lu lv ly ma mc md me mg mk ml mm mn mo mq mr mt mu " +
  "mv mw mx my mz na nc ne ng ni nl no np nz om pa pe pf pg ph pk pl pr ps pt py qa re ro rs ru rw " +
  "sa sc sd se sg si sk sl sm sn so sr ss st sv sx sy sz tc td tg th tj tl tm tn tr tt tw tz ua ug " +
  "us uy uz vc ve vg vi vn vu ws xk ye yt za zm zw"
).split(" ");
const NAMES = new Intl.DisplayNames(["en"], { type: "region" });

export function country(code) {
  if (!code) return "Any country";
  try {
    return NAMES.of(code.toUpperCase());
  } catch {
    return code.toUpperCase();
  }
}

/** A city or region by the proxy's code for it: new_york_city is New York City. */
export const placeName = (code) => code.replace(/_/g, " ").replace(/(^|[ (])(\p{L})/gu, (m) => m.toUpperCase());

/** Whether two names are of one place, however they are written: sao_paulo, São Paulo. */
export const samePlace = (a, b) => {
  const [one, other] = [a, b].map((s) => s.normalize("NFKD").toLowerCase().replace(/[^\p{L}\p{N}]/gu, ""));
  return one === other;
};

export const COUNTRIES = CODES.map((c) => [c, country(c)]).sort((a, b) =>
  a[1].localeCompare(b[1])
);

export const BROWSERS = {
  patchright: "Chromium",
  chrome: "Google Chrome on this computer",
  camoufox: "Firefox (Camoufox)",
};

/** The systems a site can see at the exit, by the names the app's API gives them. */
export const SYSTEMS = { windows: "Windows", linux: "Android or Linux" };
export const systemName = (s) => ({ ...SYSTEMS, apple: "Apple", other: "another system" })[s];

/** The system the exit has to run, "" for any. */
export const wantedOs = (p) => (p.proxy_kind === "nodemaven" ? p.exit_os : "");

export const isSocks = (p) => p.proxy_kind === "custom" && p.proxy_url.startsWith("socks5:");

/** Whether the profile's proxy can be asked for another IP. */
export const canChangeIp = (p) =>
  p.proxy_kind === "nodemaven" || (p.proxy_kind === "custom" && p.proxy_url.includes("{session}"));

export function proxyName(p) {
  if (p.proxy_kind === "nodemaven") return "NodeMaven";
  if (p.proxy_kind === "none") return "No proxy";
  try {
    return new URL(p.proxy_url).host;
  } catch {
    return "Your own proxy";
  }
}

export function ago(seconds) {
  if (!seconds) return "Never";
  const then = new Date(seconds * 1000);
  const now = new Date();
  const time = then.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  if (then.toDateString() === now.toDateString()) return `Today, ${time}`;
  if (then.toDateString() === new Date(now - 864e5).toDateString()) return `Yesterday, ${time}`;
  const year = then.getFullYear() === now.getFullYear() ? {} : { year: "numeric" };
  return then.toLocaleDateString("en-GB", { day: "numeric", month: "short", ...year });
}

// An exit can change at any moment, so an old answer says little about the next start.
const FRESH = 3600;

/** The profile's last check, unless it is too old to count. */
export const freshCheck = (p) =>
  p.check && Date.now() / 1000 - p.check.at < FRESH ? p.check : null;

/** Where the exit has to be, as the app itself has it: "" for any country. */
export const expected = (p) => p.pinned_country || (p.proxy_kind === "nodemaven" ? p.country : "");

/** Where the profile's exit was last seen: running now, or in a check that still counts. */
export function seen(p) {
  const s = p.status;
  if (checkedOpen(p)?.ok) return p.check;
  if (s.state === "running") return s.exit_country ? { country: s.exit_country, city: s.exit_city, ip: s.ip } : null;
  const c = freshCheck(p);
  return c && c.ok ? c : null;
}

/** The last check, if it was made while the profile's present browser was open. */
export const checkedOpen = (p) =>
  p.status.state === "running" && p.check && p.check.at > p.status.started ? p.check : null;

/** Whether the exit was seen within the hour, and as it has to be. */
export function sure(p) {
  const s = p.status;
  const check = s.state === "running" ? checkedOpen(p) : p.check;
  if (check) return check === freshCheck(p) && check.ok && !check.warning;
  return s.state === "running" && !!s.ip && Date.now() / 1000 - s.started < FRESH;
}

/** The IP a start would go out through, as far as it is known. */
export const presentIp = (p) => (p.status.reason === "shared" ? p.status.ip : seen(p)?.ip) || "";

/**
 * What stands between the person and a safe start, or null. `at` is the failed check: 0 the
 * proxy, 1 the location, 2 the system, 3 that the IP is its own, 4 what the browser says of
 * itself, null none. With 4 the profile may start all the same. `other` is a
 * second way out. `fix` names what helps: "ip" another IP, "keep" accept the country,
 * "login" the NodeMaven login, "edit" the profile, "check" ask again, "retry" start again.
 */
export function problem(p, loginSaved) {
  const s = p.status;
  if (s.state !== "stopped") return null;
  if (p.proxy_kind === "nodemaven" && !loginSaved) {
    return { at: 0, text: "No NodeMaven login saved", fix: "login" };
  }
  const check = freshCheck(p);
  const own = expected(p);
  const elsewhere = s.reason === "moved" ? s.country : check && check.ok && check.country;
  if (elsewhere && own && elsewhere !== own) {
    const opened = p.pinned_country && p.last_used;
    return {
      at: 1,
      text: opened ? `Location moved from ${country(own)} to ${country(elsewhere)}` : `The IP is in ${country(elsewhere)}, not in ${country(own)}`,
      why: opened ? `The account was always opened from ${country(own)}.` : "The profile does not open there.",
      to: elsewhere,
      fix: canChangeIp(p) ? "ip" : "keep",
    };
  }
  if (check && !check.ok && !isSocks(p)) {
    if (check.proxy_failed !== false) return proxyProblem(p, check.error);
    return { at: 0, text: "Could not find out where it exits", why: check.error, fix: "check" };
  }
  if (check && check.ok && wantedOs(p) && check.os && check.os !== wantedOs(p)) {
    return {
      at: 2,
      text: `The exit runs ${systemName(check.os)}, not ${systemName(wantedOs(p))}`,
      why: "A site can see that.",
      fix: "ip",
    };
  }
  if (s.reason === "system" && wantedOs(p)) {
    return { at: 2, text: `No ${systemName(wantedOs(p))} IP yet`, why: s.error, fix: "ip" };
  }
  if (p.shared && !p.shared.kept && presentIp(p)) {
    return {
      at: 3,
      text: `Same IP as ${p.shared.name}`,
      why: `That account was opened from it: ${ago(p.shared.at)}. ${p.site} could connect the two.${p.shared.banned ? " It is marked as banned." : ""}`,
      fix: canChangeIp(p) ? "ip" : "edit",
    };
  }
  if (p.timezone && check && check.ok && sameClock(p.timezone, check.timezone) === false) {
    return {
      at: 4,
      text: "The time zone does not fit the IP",
      why: `The time zone set by hand is ${p.timezone}, but the IP is in ${check.timezone}. A site sees both.`,
      fix: "edit",
    };
  }
  if (s.reason === "failed") {
    if (/\b(407|402|406)\b/.test(s.error)) return proxyProblem(p, s.error);
    return { at: null, text: "Did not start", why: s.error, fix: "retry" };
  }
  return null;
}

/** Whether two time zones show one time, in winter and in summer. Null when one is unknown. */
export function sameClock(one, other) {
  const shown = (zone) => [0, 6].map((month) =>
    new Intl.DateTimeFormat("en", { timeZone: zone, timeZoneName: "longOffset" })
      .formatToParts(new Date(new Date().getFullYear(), month, 15))
      .find((part) => part.type === "timeZoneName").value).join();
  try {
    return one && other ? shown(one) === shown(other) : null;
  } catch {
    return null;
  }
}

function proxyProblem(p, error) {
  error = error.charAt(0).toUpperCase() + error.slice(1);
  const mine = p.proxy_kind === "custom";
  if (/\b407\b/.test(error)) {
    return { at: 0, text: "The proxy refused the login", why: error, fix: mine ? "edit" : "login" };
  }
  if (/\b402\b/.test(error)) {
    return { at: 0, text: "No traffic left on the proxy", why: error, fix: "check" };
  }
  if (/\b406\b/.test(error) && !mine) {
    const place = p.city ? placeName(p.city) : p.region ? placeName(p.region) : country(p.country);
    return { at: 0, text: `No IP in ${place} now`, why: "Choose another place, or try again later.", fix: "edit" };
  }
  return { at: 0, text: "Proxy does not answer", why: error, fix: "check", other: canChangeIp(p) ? "ip" : null };
}

// A profile list: a header row with any of name, site, folder, tags, country, exit_os,
// region, city, proxy, engine, timezone, locale, notes. Excel separates columns with ";" in many countries: the header
// tells. Tags are separated by ";" inside a cell.
export function parseCsv(text) {
  text = text.replace(/^\ufeff/, "");
  const rows = [];
  const comma = text.split(/\r?\n/, 1)[0].includes(";") ? ";" : ",";
  let row = [], cell = "", inQuotes = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (inQuotes) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; }
      else if (c === '"') inQuotes = false;
      else cell += c;
    } else if (c === '"') inQuotes = true;
    else if (c === comma) { row.push(cell); cell = ""; }
    else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i + 1] === "\n") i++;
      row.push(cell); rows.push(row); row = []; cell = "";
    } else cell += c;
  }
  if (cell || row.length) { row.push(cell); rows.push(row); }
  return rows.filter((r) => r.some((c) => c.trim()));
}

// The names people see, and the ones profiles are saved with.
const ENGINES = { chromium: "patchright", chrome: "chrome", firefox: "camoufox" };

/** Profiles described by a file's text, each with what looks wrong about it. */
export function readProfiles(text, existing) {
  const rows = parseCsv(text);
  if (rows.length < 2) throw new Error("The file needs a header row and at least one profile");
  const head = rows[0].map((h) => h.trim().toLowerCase());
  if (!head.includes("name")) throw new Error('The header row needs a "name" column');
  const names = new Set(existing.map((p) => p.name));
  const proxies = new Map();
  return rows.slice(1).map((r) => {
    const v = Object.fromEntries(head.map((h, i) => [h, (r[i] || "").trim()]));
    const body = { name: v.name, folder: v.folder || "", notes: v.notes || "" };
    if (v.site) body.site = v.site;
    if (v.timezone) body.timezone = v.timezone;
    if (v.locale) body.locale = v.locale;
    if (v.tags) body.tags = v.tags.split(";").map((t) => t.trim()).filter(Boolean);
    if (v.engine) body.engine = ENGINES[v.engine.toLowerCase()] || v.engine;
    if (v.exit_os && !v.proxy) body.exit_os = v.exit_os.toLowerCase();
    if (v.proxy) { body.proxy_kind = "custom"; body.proxy_url = v.proxy; }
    else if (v.country) { body.proxy_kind = "nodemaven"; body.country = v.country.toLowerCase(); }
    const placed = v.region || v.city;
    if (placed && !v.proxy) Object.assign(body, { region: v.region || "", city: v.city || "" });
    const notes = [];
    let skip = false;
    if (!v.name) { notes.push("No name"); skip = true; }
    else if (names.has(v.name)) { notes.push("This name is taken"); skip = true; }
    names.add(v.name);
    if (v.proxy && v.exit_os) notes.push("exit_os works with NodeMaven only, left out");
    if (placed && !v.proxy && !(v.country && v.region)) { notes.push(v.city ? "A city needs its country and region" : "A region needs its country"); skip = true; }
    if (placed && v.proxy) notes.push(`${v.city ? "city" : "region"} works with NodeMaven only, left out`);
    if (v.proxy && !v.proxy.includes("{session}")) {
      if (proxies.has(v.proxy)) notes.push(`Same proxy as ${proxies.get(v.proxy)}`);
      else proxies.set(v.proxy, v.name);
    }
    return { body, notes, skip };
  });
}
