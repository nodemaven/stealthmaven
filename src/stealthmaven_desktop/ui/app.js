"use strict";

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

const $ = (sel) => document.querySelector(sel);
let profiles = [];
let drawn = false; // the first answer is always drawn, an empty list included
let editing = null; // profile id being edited, or null for a new one
const busy = new Set();

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: Object.assign(
      { Authorization: `Bearer ${TOKEN}` },
      body ? { "Content-Type": "application/json" } : {}
    ),
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function toast(text) {
  const el = $("#toast");
  el.textContent = text;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (el.hidden = true), 4000);
}

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const child of children) {
    if (child == null) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

const ENGINES = { patchright: "Chromium", chrome: "Chrome", camoufox: "Firefox" };

function proxyText(p) {
  if (p.proxy_kind === "nodemaven") return `NodeMaven ${p.country ? p.country.toUpperCase() : "any"}`;
  if (p.proxy_kind === "custom") {
    try { return new URL(p.proxy_url).host; } catch { return "custom"; }
  }
  return "none";
}

function stateCell(p) {
  const s = p.status || { state: "stopped" };
  const state = busy.has(p.id) && s.state === "stopped" ? "starting" : s.state;
  const note = s.error || (state === "installing" ? "downloading the browser, once per computer" : null);
  return el("td", { class: `state ${state}` }, state, note ? el("small", {}, note) : null);
}

function matches(p, query) {
  if (!query) return true;
  const hay = [p.name, p.notes, p.folder, ...(p.tags || [])].join(" ").toLowerCase();
  return hay.includes(query);
}

function render() {
  const query = $("#search").value.trim().toLowerCase();
  const folder = $("#folder-filter").value;
  const rows = profiles.filter((p) => matches(p, query) && (!folder || p.folder === folder));
  const body = $("#profiles tbody");
  body.replaceChildren(
    ...rows.map((p) => {
      const running = p.status && p.status.state !== "stopped";  // or on its way
      const working = busy.has(p.id);
      return el(
        "tr",
        {},
        el("td", {}, p.name),
        el("td", {}, p.folder),
        el("td", {}, ...(p.tags || []).map((t) => el("span", { class: "tag" }, t))),
        el("td", {}, ENGINES[p.engine] || p.engine),
        el("td", {}, proxyText(p)),
        el("td", {}, p.pinned_country ? `${p.pinned_country.toUpperCase()}, ${p.pinned_timezone}` : "-"),
        stateCell(p),
        el(
          "td",
          { class: "actions" },
          running
            ? el("button", { onclick: () => stop(p) }, p.status.state === "running" ? "Stop" : "Cancel")
            : el("button", { class: "primary", onclick: () => start(p), ...(working ? { disabled: "" } : {}) }, "Start"),
          el("button", { class: "ghost", title: "Where the proxy exits, and how fast", onclick: () => checkProxy(p) }, "Check"),
          el("label", { class: "ghost file", title: "Import cookies (JSON or cookies.txt)" }, "Cookies",
            el("input", { type: "file", accept: ".json,.txt", onchange: (e) => importCookies(p, e) })),
          el("button", { class: "ghost", onclick: () => openEdit(p), ...(running ? { disabled: "" } : {}) }, "Edit"),
          p.pinned_country
            ? el("button", { class: "ghost", title: "Accept the country the exit is in now", onclick: () => repin(p) }, "Re-pin")
            : null,
          p.pinned_country && (p.proxy_kind === "nodemaven" || p.proxy_url.includes("{session}"))
            ? el("button", { class: "ghost", title: "Ask the proxy for another exit", onclick: () => newExit(p), ...(running ? { disabled: "" } : {}) }, "New exit")
            : null,
          el("button", { class: "ghost", onclick: () => remove(p), ...(running ? { disabled: "" } : {}) }, "Delete")
        )
      );
    })
  );
  $("#empty").hidden = profiles.length > 0;
  const folders = [...new Set(profiles.map((p) => p.folder).filter(Boolean))].sort();
  const current = $("#folder-filter").value;
  $("#folder-filter").replaceChildren(
    el("option", { value: "" }, "All folders"),
    ...folders.map((f) => el("option", { value: f }, f))
  );
  $("#folder-filter").value = folders.includes(current) ? current : "";
  $("#folders").replaceChildren(...folders.map((f) => el("option", { value: f })));
}

async function refresh() {
  try {
    const fresh = (await api("GET", "/api/v1/profiles")).profiles;
    // Redraw only on a change, so a click is not lost to a table rebuilt under the pointer.
    if (drawn && JSON.stringify(fresh) === JSON.stringify(profiles)) return;
    drawn = true;
    profiles = fresh;
    render();
  } catch (e) {
    toast(e.message);
  }
}

async function start(p) {
  busy.add(p.id);
  render();
  try {
    await api("POST", `/api/v1/profiles/${p.id}/start`);
  } catch (e) {
    toast(e.message);
  } finally {
    busy.delete(p.id);
    refresh();
  }
}

async function stop(p) {
  busy.add(p.id);
  try { await api("POST", `/api/v1/profiles/${p.id}/stop`); } catch (e) { toast(e.message); }
  busy.delete(p.id);
  refresh();
}

async function checkProxy(p) {
  toast(`Checking the proxy of ${p.name}...`);
  try {
    const r = await api("POST", `/api/v1/profiles/${p.id}/check`);
    if (!r.ok) return toast(r.error);
    toast(`${p.name}: ${r.ip}, ${r.country.toUpperCase()}${r.city ? " " + r.city : ""}, ` +
          `${r.timezone}, ${r.ms} ms` + (r.warning ? ` - ${r.warning}` : ""));
  } catch (e) {
    toast(e.message);
  }
}

async function importCookies(p, event) {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  try {
    const r = await api("POST", `/api/v1/profiles/${p.id}/cookies`, { text: await file.text() });
    toast(`${r.queued} cookies queued for ${p.name}; they apply ${r.applies}`);
  } catch (e) {
    toast(e.message);
  }
}

async function repin(p) {
  if (!confirm(`Forget the pinned exit of "${p.name}"? The next start pins the exit it gets.`)) return;
  try { await api("POST", `/api/v1/profiles/${p.id}/repin`); } catch (e) { toast(e.message); }
  refresh();
}

async function newExit(p) {
  if (!confirm(`Give "${p.name}" another exit address? The site will see it come from a new place.`)) return;
  try { await api("POST", `/api/v1/profiles/${p.id}/new-exit`); } catch (e) { toast(e.message); }
  refresh();
}

async function remove(p) {
  if (!confirm(`Delete "${p.name}" and its browser data (cookies, history)? This cannot be undone.`)) return;
  try { await api("DELETE", `/api/v1/profiles/${p.id}`); toast(`Deleted ${p.name}`); } catch (e) { toast(e.message); }
  refresh();
}

function showProxyFields() {
  const kind = $("#form-profile").proxy_kind.value;
  document.querySelectorAll("[data-for]").forEach((n) => (n.hidden = n.dataset.for !== kind));
}

function openEdit(p) {
  editing = p ? p.id : null;
  const f = $("#form-profile");
  f.reset();
  $("#dlg-title").textContent = p ? `Edit ${p.name}` : "New profile";
  $("#profile-error").hidden = true;
  if (p) {
    for (const key of ["name", "folder", "engine", "proxy_kind", "country", "proxy_url", "timezone", "locale", "notes"]) {
      f[key].value = p[key] || "";
    }
    f.tags.value = (p.tags || []).join(", ");
  }
  showProxyFields();
  $("#dlg-profile").showModal();
}

function formBody(f) {
  const body = {
    name: f.name.value.trim(),
    folder: f.folder.value.trim(),
    tags: f.tags.value.split(",").map((t) => t.trim()).filter(Boolean),
    engine: f.engine.value,
    proxy_kind: f.proxy_kind.value,
    country: f.proxy_kind.value === "nodemaven" ? f.country.value.trim().toLowerCase() : "",
    timezone: f.timezone.value.trim(),
    locale: f.locale.value.trim(),
    notes: f.notes.value,
  };
  // An unchanged URL keeps the saved password.
  body.proxy_url = f.proxy_kind.value === "custom" ? f.proxy_url.value.trim() : "";
  return body;
}

$("#form-profile").addEventListener("submit", async (event) => {
  if (event.submitter && event.submitter.value === "cancel") return;
  event.preventDefault();
  try {
    const body = formBody(event.target);
    if (editing) await api("PATCH", `/api/v1/profiles/${editing}`, body);
    else await api("POST", "/api/v1/profiles", body);
    $("#dlg-profile").close();
    refresh();
  } catch (e) {
    $("#profile-error").textContent = e.message;
    $("#profile-error").hidden = false;
  }
});

$("#form-settings").addEventListener("submit", async (event) => {
  if (event.submitter && event.submitter.value === "cancel") return;
  event.preventDefault();
  const f = event.target;
  try {
    await api("POST", "/api/v1/settings/nodemaven", { login: f.login.value, password: f.password.value });
    f.reset();
    $("#dlg-settings").close();
    settingsLabel();
  } catch (e) {
    $("#settings-error").textContent = e.message;
    $("#settings-error").hidden = false;
  }
});

async function settingsLabel() {
  try {
    const { configured } = await api("GET", "/api/v1/settings/nodemaven");
    $("#btn-settings").textContent = configured ? "NodeMaven login (set)" : "NodeMaven login (not set)";
  } catch (e) {
    toast(e.message);
  }
}

// The names people see, and the ones profiles are saved with.
const ENGINE_NAMES = { chromium: "patchright", chrome: "chrome", firefox: "camoufox" };

// CSV: a header row with any of name, folder, tags, country, proxy, engine, timezone,
// locale, notes. Excel separates columns with ";" in many countries: the header tells.
// Tags are separated by ";" inside a cell.
function parseCsv(text) {
  const rows = [];
  const comma = text.split(/\r?\n/, 1)[0].includes(";") ? ";" : ",";
  let row = [], cell = "", quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; }
      else if (c === '"') quoted = false;
      else cell += c;
    } else if (c === '"') quoted = true;
    else if (c === comma) { row.push(cell); cell = ""; }
    else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i + 1] === "\n") i++;
      row.push(cell); rows.push(row); row = []; cell = "";
    } else cell += c;
  }
  if (cell || row.length) { row.push(cell); rows.push(row); }
  return rows.filter((r) => r.some((c) => c.trim()));
}

$("#csv").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  const rows = parseCsv(await file.text());
  if (rows.length < 2) return toast("The CSV needs a header row and at least one profile");
  const head = rows[0].map((h) => h.trim().toLowerCase());
  if (!head.includes("name")) return toast('The CSV header needs a "name" column');
  let made = 0;
  const failed = [];
  for (const r of rows.slice(1)) {
    const v = Object.fromEntries(head.map((h, i) => [h, (r[i] || "").trim()]));
    const body = { name: v.name, folder: v.folder || "", notes: v.notes || "" };
    if (v.timezone) body.timezone = v.timezone;
    if (v.locale) body.locale = v.locale;
    if (v.tags) body.tags = v.tags.split(";").map((t) => t.trim()).filter(Boolean);
    if (v.engine) body.engine = ENGINE_NAMES[v.engine.toLowerCase()] || v.engine;
    if (v.proxy) { body.proxy_kind = "custom"; body.proxy_url = v.proxy; }
    else if (v.country) { body.proxy_kind = "nodemaven"; body.country = v.country.toLowerCase(); }
    try { await api("POST", "/api/v1/profiles", body); made++; }
    catch (e) { failed.push(`${v.name || "?"}: ${e.message}`); }
  }
  toast(`Imported ${made} of ${rows.length - 1}` + (failed.length ? `. Failed: ${failed.slice(0, 3).join("; ")}` : ""));
  refresh();
});

$("#btn-new").addEventListener("click", () => openEdit(null));
$("#btn-settings").addEventListener("click", () => {
  $("#settings-error").hidden = true;
  $("#dlg-settings").showModal();
});
$("#form-profile").proxy_kind.addEventListener("change", showProxyFields);
$("#search").addEventListener("input", render);
$("#folder-filter").addEventListener("change", render);

async function markEngines() {
  try {
    const available = await api("GET", "/api/v1/engines");
    for (const option of $("#form-profile").engine.options) {
      if (available[option.value]) continue;
      option.disabled = true;
      option.textContent += " - not included here";
    }
  } catch (e) {
    toast(e.message);
  }
}

refresh();
settingsLabel();
markEngines();
setInterval(refresh, 3000);
