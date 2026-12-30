// Console for Selfhosted VMware Backup. No framework and no build step: what you read is what runs.
// Everything from the server is placed with textContent, never as HTML.

const $ = (s, r = document) => r.querySelector(s);
function h(tag, props, ...kids) {
  const [name, ...cls] = tag.split(".");
  const e = document.createElement(name || "div");
  if (cls.length) e.className = cls.join(" ");
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "value" || k === "checked" || k === "disabled" || k === "selected") e[k] = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  e.append(...kids.flat(9).filter((x) => x != null && x !== false));
  return e;
}

const NS = "http://www.w3.org/2000/svg";
function svg(tag, attrs, ...kids) { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v); e.append(...kids.flat(9).filter(Boolean)); return e; }
const PATHS = {
  folder: "M3 6h6l2 2.5h10V19H3z",
  vms: "M4 5h16v10H4zM9 19h6M12 15v4", jobs: "M12 7v5l3.5 2M12 21a9 9 0 1 1 0-18 9 9 0 0 1 0 18z", activity: "M3 12h4l3-8 4 16 3-8h4", live: "M4 12a8 8 0 1 1 2.5 5.8M4 20v-4.5h4.5M10 9l5 3-5 3z",
  agents: "M7 7h10v10H7zM10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4", repos: "M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
  server: "M4 4h16v6.500H4zM4 13.500h16V20H4zM7.500 7.250h.01M7.500 16.750h.01M11 7.250h5.500M11 16.750h5.500",
  globe: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18", settings: "M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4", files: "M4 5h6l2 3h8v11H4z", play: "M7 4l12 8-12 8z", copy: "M8 8h12v12H8zM16 8V4H4v12h4", back: "M9 14L4 9l5-5M4 9h10a6 6 0 0 1 0 12h-3", disk: "M4 14h16v6H4zM6 14l2-9h8l2 9M16.5 17h.01",
  search: "M10.5 17a6.5 6.5 0 1 1 0-13 6.5 6.5 0 0 1 0 13zM15.3 15.3L20 20", user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4.5 20.5c.8-3.700 3.800-5.500 7.500-5.500s6.700 1.800 7.500 5.500",
  reports: "M6 3h9l4 4v14H6zM14.500 3v4.500H19M9.500 17v-3M12.500 17v-6M15.500 17v-4.500",
  goals: "M12 21a9 9 0 1 1 0-18 9 9 0 0 1 0 18zM12 16.500a4.500 4.500 0 1 1 0-9 4.500 4.500 0 0 1 0 9zM12 12h.01",
  bell: "M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15zM10 20.500h4", chat: "M4 5h16v11H10l-4 4v-4H4z", phone: "M8 3h8v18H8zM11 18h2", mail: "M3 6h18v12H3zM3 7l9 6 9-6", link: "M9 15l6-6M10.5 6.500l1.500-1.500a4 4 0 0 1 6 6l-1.500 1.500M13.500 17.500l-1.500 1.500a4 4 0 0 1-6-6l1.500-1.500", place: "M12 21s-7-6.500-7-11.500a7 7 0 0 1 14 0C19 14.500 12 21 12 21zM12 12a2.500 2.500 0 1 0 0-5 2.500 2.500 0 0 0 0 5z",
  check: "M5 12.5l4.5 4.5L19 7.5", warn: "M12 4L2.5 20h19zM12 10v5M12 17.5v.01", cross: "M6 6l12 12M18 6L6 18", lock: "M6 11h12v9H6zM9 11V8a3 3 0 0 1 6 0v3", shield: "M12 3l7.5 3v5.5c0 4.5-3 8-7.5 9.5-4.5-1.5-7.5-5-7.5-9.5V6z", trash: "M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13",
};
const icon = (n, cls = "") => svg("svg", { viewBox: "0 0 24 24", class: `ico ${cls}`, "aria-hidden": "true" }, svg("path", { d: PATHS[n] }));

let me = null, page = "vms", here = [], timer = 0, turn = 0, touched = Date.now();
for (const e of ["pointerdown", "pointermove", "keydown", "wheel", "touchmove"]) addEventListener(e, () => { touched = Date.now(); }, { capture: true, passive: true });
// Pages refresh by themselves. The server must know when nobody is there, or a forgotten window would stay signed in for ever.
const nobody = () => Date.now() - touched > 60e3;
const can = (p) => me?.can.includes(p);

async function api(method, path, body) {
  const r = await fetch(path, {
    method, credentials: "same-origin",
    headers: { "X-Requested-With": "vmbackup", ...(nobody() ? { "X-Unattended": "1" } : {}), ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    let text = data.error;
    if (!text && Array.isArray(data.detail)) text = data.detail.map((d) => `${d.loc.at(-1)}: ${d.msg}`).join(". ");
    const e = new Error(text || `The server answered ${r.status}`);
    e.code = data.code; e.status = r.status;
    if (r.status === 401 && me) {
      me = null; turn++; for (const d of document.querySelectorAll("dialog")) d.remove();
      start(Date.now() - touched > 25 * 60e3 ? "You were signed out because nothing happened here for 30 minutes." : "Your session has ended. Sign in to go on.");
    }
    if (["need_mfa", "must_change"].includes(e.code)) start();
    throw e;
  }
  return data;
}
const get = (p) => api("GET", p), post = (p, b = {}) => api("POST", p, b);

// ---------------------------------------------------------------- words and numbers
const fmt = (n) => { if (!n) return "0 MB"; const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0; while (n >= 1000 && i < 4) { n /= 1000; i++; } return `${n >= 100 || i < 2 ? Math.round(n) : n.toFixed(1)} ${u[i]}`; };
const when = (t) => t ? new Date(t * 1000).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "Never";
const ago = (t) => { if (!t) return "never"; const m = (Date.now() / 1000 - t) / 60; return m < 1 ? "just now" : m < 60 ? `${Math.round(m)} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : `${plural(Math.round(m / 1440), "day")} ago`; };
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
const STATE = { success: ["Succeeded", "good"], warning: ["Finished with warnings", "warn"], failed: ["Failed", "bad"], running: ["Running", ""], paused: ["Paused", "warn"], stopping: ["Cancelling", "quiet"], queued: ["Waiting", "quiet"], cancelled: ["Cancelled", "quiet"] };
const MARK = { good: "check", warn: "warn", bad: "cross" };
const mark = (cls, text) => h(`span.state.${cls}`, null, MARK[cls] && icon(MARK[cls]), text);
// What a run is doing, which is more than its status says.
const doing = (r) => r.status !== "running" && r.status !== "queued" ? r.status : r.stats?.stopping ? "stopping" : r.stats?.paused ? "paused" : r.status;
// Pause, Resume and Cancel, wherever a run is shown. "after" shows the result.
// What happens to the work when somebody cancels it.
const STOPPED = {
  backup: "VMs that are finished keep their new backup. The one being read now does not get one, and its snapshot is removed. Older backups stay as they are.",
  offsite: "What was sent already stays on the other NAS, and the next copy goes on from there. The backups here are not touched.",
  verify: "Nothing is changed. What was not checked yet stays unchecked.", maintenance: "No backup is lost. What was not cleaned up waits for the next time.",
  move: "The VM keeps running from the backup. You can move it again under Recovery.", files: "Files that are restored already stay.",
};
// The speed limit of an offsite copy can be overridden: for one copy, for some hours, or for good.
const PACES = [10, 25, 50, 75, 100, 150, 200, 300, 400, 500, 750, 1000, 0], paceOf = (n) => n ? `at most ${n} Mbit/s` : "full speed";
const overridden = (o) => o.free < 0 || o.free > Date.now() / 1000;
const overrideOf = (o) => `${paceOf(o.free_mbit)}, ${o.free === -2 ? "until this copy is finished" : o.free < 0 ? "until you turn the limit on again" : `until ${when(o.free)}`}`;
// Always there when a copy has a limit or hours, also at a time of day when nothing holds it back.
function limitButton(r, over, after) {
  const send = (body) => post(farUrl(r, "/limit"), body);
  if (over) return btn("Use the speed limit again", async () => { await send({ ignore: "no" }); toast("The speed limit counts again"); await after(); });
  return btn("Override the limit", async () => {
    const o = await get(farUrl(r)), going = o.last && !o.last.ended, only = o.from && o.outside !== "slow", left = !going && o.waiting > 0;
    const x = await ask({ title: "Override the limit", label: "Override", intro: `Now: ${paceOf(o.held)}.${o.from && !only ? ` From ${o.until} to ${o.from}${byServer()}: at most ${o.slow_mbit} Mbit/s.` : ""}${only ? ` Copies run only from ${o.from} to ${o.until}${byServer()}.` : ""}`, submit: (v) => send({ ignore: v.ignore, hours: v.hours || 4, mbit: PACES[v.pace], past: !!v.past, line: !!v.line }), fields: [
      { k: "ignore", label: "For how long", type: "select", value: "run", options: [["run", going || left ? "Until this copy is finished" : "Until the next copy is finished"], ["hours", "For some hours"], ...(can("admin") ? [["always", "Until I turn the limit on again"]] : [])] },
      { k: "hours", label: "Hours", type: "number", min: 1, max: 168, value: 4, show: (v) => v.ignore === "hours" },
      { k: "pace", label: "Speed until then", type: "range", min: 0, max: PACES.length - 1, step: 1, value: PACES.length - 1 },
      { k: "np", live: (v) => h("p", null, h("b", null, PACES[v.pace] ? `At most ${PACES[v.pace]} Mbit/s` : "Full speed"), PACES[v.pace] ? `, which is ${(PACES[v.pace] / 8).toFixed(PACES[v.pace] < 80 ? 1 : 0)} MB/s` : "") },
      ...(only ? [{ k: "past", label: `Also copy outside ${o.from} to ${o.until}`, type: "check", value: true }] : []),
      ...(["stop", "slow"].includes(o.line) ? [{ k: "line", label: "Also over a second internet line", type: "check", value: !!o.second, hint: o.second ? o.line_why : "If the internet fails over while this holds." }] : []),
      { k: "nr", show: (v) => v.ignore === "run", note: h("p.hint", null, "It also holds if the copy stops for the night or the connection drops, and carries on later.") }] });
    if (x) { toast("The limit is overridden"); await after(); }
  });
}
function runButtons(r, after) {
  const s = r.stats, act = (what) => async () => { await post(`/api/runs/${r.id}/${what}`); await after(); };
  if (!["running", "queued"].includes(r.status) || s.stopping || s.no_cancel || !can("run")) return [];
  const intro = r.status === "queued" ? "It has not started yet." : s.risky ? "The VM is being overwritten. If you stop now, it cannot start until you restore it once more." : r.kind === "restore" ? "What is being restored stays incomplete and cannot be used. The backup is not touched, so you can restore it again." : STOPPED[r.kind] || "The work stops as soon as it safely can.";
  return [r.status === "running" && s.can_pause && (s.paused ? btn("Resume", act("resume"), "main") : btn("Pause", act("pause"))), " ",
    ...(r.kind === "offsite" && s.on && s.rules ? [limitButton({ id: s.on, offsite: { n: s.copy } }, s.over, after), " "] : []),
    btn("Cancel", async () => { await ask({ title: `Cancel ${r.title}?`, intro, label: "Cancel it", back: "Keep it going", danger: true, submit: () => post(`/api/runs/${r.id}/cancel`) }); await after(); }, "danger")];
}
const state = (s) => mark(STATE[s]?.[1] || "x", STATE[s]?.[0] || s);
const CONSISTENT = { application: "Application-consistent", filesystem: "Filesystem-consistent", crash: "Crash-consistent" };
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function toast(text) { $(".toast")?.remove(); const t = h("div.toast", { role: "status" }, text); ([...document.querySelectorAll("dialog[open]")].pop() || document.body).append(t); setTimeout(() => t.remove(), 5000); }
const table = (heads, rows, empty) => rows.length
  ? h("div.sheet", null, h("table", null, h("thead", null, h("tr", null, heads.map((x) => h("th", { scope: "col" }, x)))), h("tbody", null, rows)))
  : h("div.sheet.pad", null, h("p", null, empty));
const td = (...k) => h("td", null, ...k);
const btn = (label, fn, cls = "") => h(cls ? `button.${cls}` : "button", {
  type: "button", onclick: async (ev) => { ev.stopPropagation(); const b = ev.currentTarget; b.disabled = true; try { await fn(); } catch (e) { toast(e.message); } finally { b.disabled = false; } },
}, label);

// ---------------------------------------------------------------- the server's time
const MY_ZONE = Intl.DateTimeFormat().resolvedOptions().timeZone, OCLOCK = { hour: "numeric", minute: "2-digit" };
// Pages show times as this computer has them, and schedules follow the server. Say so wherever the two differ.
const otherClock = () => !!me?.clock && me.clock.offset !== -new Date().getTimezoneOffset();
const serverNow = (c = me.clock) => new Date(Date.now() + c.offset * 60e3).toLocaleTimeString([], { ...OCLOCK, timeZone: "UTC" });
const placeName = (z) => z.replaceAll("_", " ");
const apart = (c = me.clock) => { const m = c.offset + new Date().getTimezoneOffset(), a = Math.abs(m); return `${[a >= 60 && plural(Math.floor(a / 60), "hour"), a % 60 && plural(a % 60, "minute")].filter(Boolean).join(" and ")} ${m > 0 ? "ahead of" : "behind"} this computer`; };
const byServer = () => otherClock() ? " on the server's clock" : "";
const clockNote = () => otherClock() && h("div.note.row", null, h("span", null, h("b", null, `It is ${serverNow()} on this server, ${apart()}. `), "Schedules follow the server's clock."), can("admin") && btn("Set the server time", () => editClock()));
async function editClock() {
  const c = await get("/api/clock"), mine = c.zones.includes(MY_ZONE), now = (z) => new Date().toLocaleTimeString([], { ...OCLOCK, weekday: "long", timeZone: z || c.machine }), says = h("p", { role: "status" });
  const tell = (z) => { let t = ""; try { t = `It is ${now(z)} there.`; } catch { } says.textContent = t; };
  const start = c.chosen || (mine && otherClock() ? MY_ZONE : "");
  tell(start);
  const x = await ask({ title: "Server time", label: "Save", proof: true, intro: "Jobs, copy hours, the daily clean-up and summaries all follow this.", submit: (v) => api("PUT", "/api/clock", v), fields: [
    { k: "zone", label: "Time zone", type: "select", value: start, change: (v) => tell(v.zone), options: [["", `The same as the machine, ${placeName(c.machine)}`], ...(mine ? [[MY_ZONE, `The same as this computer, ${placeName(MY_ZONE)}`]] : []), ...c.zones.filter((z) => z !== MY_ZONE).map((z) => [z, placeName(z)])] },
    { k: "nz", note: says },
    { k: "nk", note: h("p.hint", null, "Schedules keep their numbers: what starts at 01:00 now starts at 01:00 in the new time zone. Work that is running goes on.") }] });
  if (!x) return;
  me.clock = x; toast(`Schedules now follow ${placeName(x.zone)}`); go(page);
}

// ---------------------------------------------------------------- forms
// A field is {k, label, type, hint, options, value, show, opt}. show(values) hides fields that do not apply.
// Password managers go by the names and ids of fields, so the ones that matter to them have the usual names. "id" fixes the id too.
const FILLED = { username: "username", "current-password": "password", "new-password": "new-password", "one-time-code": "one-time-code" };
// Whose password it is, for them to see. It cannot be changed.
const whose = () => ({ k: "whose", note: h("div.f.whose", null, h("label", { for: "whose" }, "User name"), h("input", { id: "whose", name: "username", type: "text", autocomplete: "username", readonly: "", tabindex: "-1", value: me.name })) });
function form(fields, values = {}) {
  const inputs = {}, wraps = {};
  const box = h("div");
  let host = box;
  const read = () => Object.fromEntries(Object.entries(inputs).map(([k, f]) => [k, f.get()]));
  const refresh = () => { const v = read(); for (const f of fields) { if (f.show && wraps[f.k]) { wraps[f.k].hidden = !f.show(v); if (f.later && !wraps[f.k].hidden && !wraps[f.k].isConnected) box.append(wraps[f.k]); } if (f.live) wraps[f.k].replaceChildren(...[f.live(v)].flat().filter(Boolean)); } };
  for (let f of fields) {
    if (f.group) { host = f.fold ? h("details.fold", null, h("summary", null, f.group)) : h("fieldset", null, h("legend", null, f.group), f.hint && h("p.quiet.small", null, f.hint)); wraps[f.k] = host; box.append(host); continue; }
    if (f.live) { host.append(wraps[f.k] = h("div.sum", { role: "status" })); continue; }
    if (f.note) { host.append(wraps[f.k] = f.note); continue; }
    const id = f.id || `f-${f.k}-${Math.random().toString(36).slice(2, 7)}`, v = values[f.k] ?? f.value;
    let el, get;
    if (f.type === "check") {
      el = h("input", { type: "checkbox", id, checked: !!v }); get = () => el.checked;
      wraps[f.k] = h("div.chk", null, el, h("label", { for: id }, f.label, f.hint && h("span.hint", null, f.hint)));
    } else if (f.type === "many") {
      const set = new Set(v || []);
      const filter = f.options.length > 12 && h("input", { type: "search", placeholder: "Filter", "aria-label": `Filter ${f.label}`, oninput: (e) => { for (const c of list.children) c.hidden = !c.textContent.toLowerCase().includes(e.target.value.toLowerCase()); } });
      const list = h("div.list", { role: "group", "aria-label": f.label }, f.options.map(([val, text], i) => h("div.chk", null,
        h("input", { type: "checkbox", id: id + i, checked: set.has(val), onchange: (e) => { e.target.checked ? set.add(val) : set.delete(val); refresh(); } }), h("label", { for: id + i }, text))));
      get = () => [...set];
      wraps[f.k] = h("div.f", null, h("div.lab", null, f.label), filter, list, f.hint && h("p.hint", null, f.hint));
    } else {
      if (f.type === "select") {
        el = h("select", { id }, f.options.map(([val, text]) => h("option", { value: val ?? "" }, text)));
        el.value = v ?? ""; if (el.selectedIndex < 0) el.selectedIndex = 0;
        get = () => { const o = f.options[el.selectedIndex]; return o ? o[0] : null; };
      } else if (f.type === "area") {
        el = h("textarea", { id, rows: 3 }); el.value = Array.isArray(v) ? v.join("\n") : v ?? "";
        get = () => el.value.split("\n").map((s) => s.trim()).filter(Boolean);
      } else {
        el = h("input", { id, name: FILLED[f.auto], type: f.type || "text", autocomplete: f.auto || "off", min: f.min, max: f.max, step: f.step, inputmode: f.mode, placeholder: f.ph, spellcheck: "false" }); el.value = v ?? "";
        get = () => f.type === "number" ? Number(el.value) : f.type === "password" ? el.value : el.value.trim();
      }
      if (f.unit) el.setAttribute("aria-label", `${f.label}, in ${f.unit}`);
      // A time of day is the server's, which matters where that is not the time here.
      if ((f.type === "time" || f.max === 23) && otherClock()) f = { ...f, hint: `${f.hint ? `${f.hint} ` : ""}On the server's clock, where it is ${serverNow()} now.` };
      wraps[f.k] = f.unit ? h("div.f.say", null, h("label", { for: id }, f.label), el, h("span", null, f.unit), f.hint && h("p.hint", null, f.hint)) : h("div.f", null, h("label", { for: id }, f.label), el, f.hint && h("p.hint", null, f.hint));
    }
    el?.addEventListener("input", () => { f.change?.(read(), inputs); refresh(); });
    inputs[f.k] = { get, el };
    if (!f.later) host.append(wraps[f.k]); // a field that mostly stays away is not in the page at all until it is needed
  }
  refresh();
  return { box, read, inputs, refresh };
}
const PROOF = () => [
  { k: "proof", group: "Confirm it is you" },
  whose(), { k: "p_pw", label: "Your password", type: "password", auto: "current-password" },
  ...(me.mfa ? [{ k: "p_code", label: "Six-digit code", auto: "one-time-code", mode: "numeric", hint: "A code works once. If you just used one, wait for the next." }] : []),
];
const takeProof = (v) => { const proof = { password: v.p_pw, code: v.p_code || "" }; delete v.p_pw; delete v.p_code; return { ...v, proof }; };

function ask({ title, intro, fields = [], values, label = "Save", danger, proof, submit, extra, focus, back = "Cancel" }) {
  return new Promise((done) => {
    const f = form([...fields, ...(proof ? PROOF() : [])], values);
    const err = h("p.bad", { role: "alert" });
    const ok = h(danger ? "button.danger" : "button.main", { type: "submit" }, label);
    const d = h("dialog", { "aria-label": title }, h("form", {
      method: "post",
      onsubmit: async (e) => {
        e.preventDefault(); ok.disabled = true; err.textContent = "";
        const slow = setTimeout(() => { ok.textContent = "Working..."; }, 600);
        try { let v = f.read(); if (proof) v = takeProof(v); const r = await submit(v, f); d.close(); done(r ?? true); if (r?.waiting) toast(r.message); }
        catch (x) { err.textContent = x.message; } finally { clearTimeout(slow); ok.disabled = false; ok.textContent = label; }
      },
    }, h("header", null, h("h2", null, title), intro && h("p.quiet", null, intro)), h("div.body", null, f.box, typeof extra === "function" ? extra(f) : extra),
    h("footer", null, err, h("button", { type: "button", onclick: () => d.close() }, back), ok)));
    d.addEventListener("close", () => { d.remove(); done(null); });
    document.body.append(d); d.showModal();
    if (document.activeElement.readOnly) $("input:not([readonly])", d)?.focus();
    const at = f.inputs[focus]?.el; if (at) { at.focus(); at.closest(".f,.chk").classList.add("here"); at.scrollIntoView({ block: "center" }); }
  });
}
function show(title, ...kids) {
  const d = h("dialog", { "aria-label": title }, h("header", null, h("h2", null, title)), h("div.body", null, kids), h("footer", null, h("button.main", { type: "button", onclick: () => d.close() }, "Close")));
  d.addEventListener("close", () => d.remove()); document.body.append(d); d.showModal(); return d;
}

// ---------------------------------------------------------------- signing in
function gate(...kids) { clearTimeout(timer); $("#app").replaceChildren(h("div.gate", null, kids)); const at = () => $(".gate input:not([readonly])"), first = at(); first?.focus();
  // The extension of a password manager starts when the page is complete. It only offers something when a field gets the cursor after that.
  if (document.readyState !== "complete") addEventListener("load", () => setTimeout(() => { if (first === at() && document.activeElement === first && !first.value) { first.blur(); first.focus(); } }, 300), { once: true });
}
function gateForm(title, intro, fields, label, submit, extra) {
  const f = form(fields), err = h("p.bad", { role: "alert" });
  const el = h("form", { method: "post", onsubmit: async (e) => { e.preventDefault(); err.textContent = ""; try { await submit(f.read(), f); } catch (x) { err.textContent = x.message; } } },
    h("h1", null, title), intro && h("p.quiet", null, intro), f.box, err, h("button.main", { type: "submit" }, label), " ", extra);
  gate(el);
}
async function start(why = "") {
  const s = await get("/api/status");
  if (s.setup) return gateForm("Set up this server", "Create the first administrator. You need the one-time setup code from the server, which proves that you are its owner.", [
    { k: "token", label: "Setup code", hint: ["The installer prints it at the end. To see it again, sign in to the server over SSH and run:", h("code.cmd", null, "sudo cat /var/lib/vmbackup/setup-code")] }, { k: "name", id: "username", label: "User name", auto: "username" },
    { k: "password", id: "new-password", label: "Password", type: "password", auto: "new-password", hint: "At least 10 characters. A few random words work well." }],
  "Create administrator", async (v) => { await post("/api/setup", v); await post("/api/login", { name: v.name, password: v.password }); start(); });
  try { me = await get("/api/me"); } catch { me = null; }
  let askCode = false; // only people who turned it on see the code box
  if (!me) return gateForm("Sign in to VMware Backup", why, [
    { k: "name", id: "username", label: "User name", auto: "username" }, { k: "password", id: "password", label: "Password", type: "password", auto: "current-password" },
    { k: "code", id: "one-time-code", later: true, label: "Six-digit code", auto: "one-time-code", mode: "numeric", hint: "From your authenticator app. A recovery code works here too.", show: () => askCode }],
  "Sign in", async (v, f) => { try { await post("/api/login", { ...v, code: v.code || "" }); } catch (e) { if (e.code === "need_code") { askCode = true; f.refresh(); f.inputs.code.el.focus(); return; } throw e; } start(); });
  if (me.must_change) return gateForm("Choose your own password", "The one you were given works only once.", [whose(),
    { k: "old", label: "Current password", type: "password", auto: "current-password" }, { k: "new", label: "New password", type: "password", auto: "new-password", hint: "At least 10 characters." }],
  "Change password", async (v) => { await post("/api/me/password", v); start(); });
  if (me.need_mfa) return turnOnMfa("This server requires a six-digit code from your phone as well as your password.");
  frame();
}
function turnOnMfa(why, back) {
  const cancel = () => back && btn("Cancel", start);
  gateForm("Turn on two-factor sign-in", why, [whose(),
    { k: "password", label: "Your password", type: "password", auto: "current-password" }], "Continue", async (v) => {
    const m = await post("/api/me/mfa/begin", { proof: { password: v.password } });
    const f = form([{ k: "code", label: "Six-digit code", auto: "one-time-code", mode: "numeric" }]), err = h("p.bad", { role: "alert" });
    gate(h("form", { onsubmit: async (e) => { e.preventDefault(); try { const r = await post("/api/me/mfa/finish", f.read()); codes(r.recovery); } catch (x) { err.textContent = x.message; } } },
      h("h1", null, "Scan this code"), h("p.quiet", null, "Use any authenticator app, then enter the code it shows."), h("img.qr", { src: m.qr, alt: "QR code for your authenticator app" }),
      h("p.small", null, "Or type this key: ", h("code", null, m.secret)), f.box, err, h("button.main", { type: "submit" }, "Turn on"), " ", cancel()));
  }, cancel());
}
function codes(list) {
  gate(h("div.box", null, h("h1", null, "Save your recovery codes"), h("p", null, "Each one signs you in once if you lose your phone. They are not shown again."),
    h("div.codes", null, list.map((c) => h("div", null, c))), h("button.main", { type: "button", onclick: start }, "I have saved them")));
}

// ---------------------------------------------------------------- frame
const PAGES = [["vms", "Virtual machines"], ["jobs", "Jobs"], ["goals", "RPO and RTO"], ["activity", "Activity"], ["live", "Recovery"], ["agents", "Guest agents"], ["repos", "Repositories"], ["reports", "Reports"], ["server", "Server resources"], ["settings", "Settings", "admin"]];
function showUpdate() {
  const b = $('[data-page="settings"]'); $(".new", b || document)?.remove();
  if (b && me.update) b.append(h("span.new", { title: `Version ${me.update} is available` }, "Update"));
}
function frame() {
  $("#app").replaceChildren(h("div.shell", null, h("nav.rail", { "aria-label": "Main" }, h("div.brand", null, h("img", { src: "/static/icon.svg", alt: "", width: 30, height: 30 }), h("span", null, "VMware Backup")),
    h("button.find", { type: "button", onclick: openSearch, "aria-keyshortcuts": "Control+K /" }, icon("search"), "Search", h("kbd", null, "Ctrl K")),
    PAGES.filter((p) => !p[2] || can(p[2])).map(([id, label]) => h("button", { type: "button", "data-page": id, onclick: () => { if (id === "settings" && me.update) tab = "updates"; go(id); } }, icon(id), label)),
    h("div.who", null, h("span.face", { "aria-hidden": "true" }, me.name[0].toUpperCase()), h("span", null, h("b", null, me.name), h("br"), h("span.small", null, me.role)), h("span.links", null, btn("Account", () => go("account"), "link"), btn("Sign out", async () => { await post("/api/logout"); me = null; start(); }, "link")))), h("main", { id: "main", tabindex: "-1" })));
  for (const b of document.querySelectorAll(".who .link")) b.style.color = "inherit";
  showUpdate();
  go(location.hash.slice(1) || "vms");
  if (me.news) whatsNew();
}
const changeList = (x) => x.map((n) => [x.length > 1 && h("h3", null, `Version ${n.version}`), h("ul", null, n.changes.map((c) => h("li", null, c)))]);
// After an update everybody sees once what is different, in all versions since the one they saw last.
async function whatsNew(every) {
  const n = await get(`/api/news${every ? "?every=true" : ""}`); me.news = false;
  if (n.parts.length) show(every ? "What changed in each version" : `This server now runs version ${n.version}`, !every && h("p.quiet", null, "Here is what changed."), h("div.notes", null, changeList(n.parts)));
  if (!every) await post("/api/news/seen");
}
// How often each page looks for news, in seconds, while nothing on it is moving. A page with a running job asks for more.
const EVERY = { vms: 30, point: 30, jobs: 10, activity: 10, live: 30, agents: 15, repos: 30, goals: 30, server: 60, settings: 30, account: 60,
  reports: 86400 }; // a report stays as it was made
async function go(id, ...args) {
  if (id === "updates") { tab = id; id = "settings"; }
  if (!VIEWS[id]) id = "vms";
  page = id; here = args; clearTimeout(timer); timer = 0; const mine = ++turn;
  if (id !== "point") location.hash = id;
  for (const b of document.querySelectorAll("[data-page]")) b.dataset.page === id || (id === "point" && b.dataset.page === "vms") ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current");
  const m = $("#main");
  if (!m.childNodes.length) setTimeout(() => { if (mine === turn && !m.childNodes.length) m.append(h("p.quiet", { role: "status" }, "Reading your backups")); }, 400);
  try { const kids = await VIEWS[id](...args); if (mine === turn) m.replaceChildren(...[kids].flat(9).filter(Boolean)); }
  catch (e) { if (mine === turn && me) m.replaceChildren(h("div.note.bad", { role: "alert" }, e.message), btn("Try again", () => go(id, ...args))); }
  if (mine === turn && me && !timer) again(EVERY[id] * 1000);
}
// Brings the page up to date without disturbing whoever is reading it: what they typed, chose, opened or scrolled to stays.
async function refresh() {
  const mine = ++turn, m = $("#main"), drawn = m.childNodes; clearTimeout(timer); timer = 0;
  try {
    const next = h("div", null, [await VIEWS[page](...here)].flat(9).filter(Boolean));
    if (mine !== turn || !me) return;
    const mark = getSelection(), reading = !mark.isCollapsed && m.contains(mark.anchorNode);
    if (drawn === m.childNodes && !reading && !$("dialog[open]") && next.innerHTML !== m.innerHTML) swap(m, next);
  } catch (e) {
    if (mine !== turn || !me) return;
    $(".stale", m)?.remove();
    m.prepend(h("div.note.stale", { role: "status" }, h("b", null, "Not up to date. "), e.status ? e.message : "This server does not answer.", " Trying again."));
    timer = 0; again(5000);
  }
  if (!timer) again(EVERY[page] * 1000);
}
function swap(m, next) {
  const all = (r, s) => [...r.querySelectorAll(s)], can = "button,a[href],input,select,textarea,summary,[tabindex]", at = document.activeElement;
  const spot = all(m, can).indexOf(at), text = at?.textContent, caret = at?.type === "search" && [at.selectionStart, at.selectionEnd], y = scrollY;
  const typed = all(m, "input[type=search]").map((e) => e.value), open = all(m, "details").map((e) => e.open), side = all(m, ".sheet").map((e) => e.scrollLeft);
  m.replaceChildren(...next.childNodes);
  all(m, "input[type=search]").forEach((e, i) => { if (typed[i]) { e.value = typed[i]; e.dispatchEvent(new Event("input")); } });
  all(m, "details").forEach((e, i) => { if (open[i]) e.open = true; });
  all(m, ".sheet").forEach((e, i) => { if (side[i]) e.scrollLeft = side[i]; });
  const same = spot >= 0 && all(m, can)[spot];
  if (same && same.tagName === at.tagName && same.textContent === text) { same.focus({ preventScroll: true }); if (caret) same.setSelectionRange(...caret); }
  scrollTo(scrollX, y);
}
// Every minute, and when somebody comes back to this window: is the session still open, and is the server still the same version?
async function look() {
  if (!me || !$("#main")) return;
  let x; try { x = await get("/api/me"); } catch { return; }
  if (!me || $("dialog[open]")) return;
  if (x.version !== me.version) { location.reload(); return; }
  me.clock = x.clock;
  if (x.update !== me.update) { me.update = x.update; showUpdate(); }
}
setInterval(look, 60e3);
document.addEventListener("visibilitychange", () => { if (!document.hidden && me && $("#main")) look().then(() => { if (me && timer) { clearTimeout(timer); again(0); } }); });
// A click beside a window closes it. What was typed is not lost that way: then it takes Cancel or Escape.
const beside = (e) => { const d = e.target; if (d.tagName !== "DIALOG" || !d.open) return null; const b = d.getBoundingClientRect(); return e.clientX < b.left || e.clientX > b.right || e.clientY < b.top || e.clientY > b.bottom ? d : null; };
let pressed = null;
document.addEventListener("pointerdown", (e) => { pressed = beside(e); });
document.addEventListener("input", (e) => { const d = e.isTrusted && e.target.type !== "search" && e.target.closest("dialog"); if (d && $('button[type="submit"]', d)) d.dataset.typed = ""; });
document.addEventListener("click", (e) => { const d = beside(e); if (!d || d !== pressed) return; if ("typed" in d.dataset) toast("You have changes here. Save them, or press Cancel to drop them."); else d.close(); });
document.addEventListener("close", (e) => { if (e.target.tagName === "DIALOG" && me && timer) { clearTimeout(timer); again(400); } }, true);
const again = (ms) => { const t = turn; timer = setTimeout(() => { if (t !== turn || !me) return; if (document.hidden || $("dialog[open]") || $("#main button:disabled") || (document.activeElement.tagName === "SELECT" && Date.now() - touched < 15e3)) again(2000); else refresh(); }, ms); };
const top = (title, sub, ...acts) => h("div.top", null, h("div", null, h("h1", null, title), sub && h("p.quiet", null, sub)), h("div.row", null, acts));

// ---------------------------------------------------------------- reports
const PARTS = [["overview", "Overview: how many machines are safe, the success rate and what needs attention"], ["machines", "Virtual machines: state, newest backup and restore points of each"], ["backups", "Backups: every backup that ran, how long it took and its size"], ["problems", "What went wrong: failed runs and warnings, with the reason"], ["restores", "Restores and checks: who restored what, boot tests and verification"], ["storage", "Storage: free space, when it is full, and offsite copies"], ["audit", "Audit log: who did what in this console", "admin"]];
let reportWish = { parts: ["overview", "machines", "problems", "storage"], period: "7" }, reportMade = null;
const KIND_OF = { num: "num", size: "num", span: "num", time: "stay" };
function reportSheet(r) {
  return h("article.report", null, h("header", null, h("h2", null, r.title), h("p.quiet", null, r.period, r.name && `, machines with "${r.name}" in the name`), h("p.quiet.small", null, `Made ${r.made} by ${r.by} on ${r.server}. Times are the server's.`)),
    r.parts.map((p) => h("section", null, h("h3", null, p.title),
      p.facts.length > 0 && h("dl.route", null, p.facts.map(([k, v]) => h("div", null, h("dt", null, k), h("dd", null, h("b", null, v))))),
      p.lines.map((x) => x.startsWith("- ") ? h("p.dot", null, x.slice(2)) : h("p", null, x)),
      p.cols.length > 0 && (p.rows.length ? h("div.sheet", null, h("table", null, h("thead", null, h("tr", null, p.cols.map(([n, k]) => h(`th.${KIND_OF[k] || "txt"}`, { scope: "col" }, n)))),
        h("tbody", null, p.rows.map((row, i) => h("tr", null, row.map((v, c) => p.cols[c][1] === "state" ? td(mark(p.tones[i], v)) : h(`td.${KIND_OF[p.cols[c][1]] || "txt"}`, null, v))))))) : h("p.quiet", null, p.empty)),
      p.count > p.rows.length && h("p.quiet", null, `Showing ${p.rows.length} of ${p.count}. The files have all of them.`))));
}
function reportPage() {
  const parts = PARTS.filter((p) => !p[2] || can(p[2])).map((p) => p.slice(0, 2)), out = h("div", { "aria-live": "polite" });
  const f = form([{ k: "parts", label: "What to include", type: "many", options: parts },
    { k: "period", label: "Period", type: "select", options: [["1", "Today"], ["7", "Last 7 days"], ["30", "Last 30 days"], ["90", "Last 90 days"], ["month", "The month before this one"], ["dates", "Choose the days"]] },
    { k: "since", label: "First day", type: "date", show: (v) => v.period === "dates" }, { k: "until", label: "Last day", type: "date", show: (v) => v.period === "dates" },
    { k: "name", label: "Only machines with this in their name", ph: "All machines" }], reportWish);
  const draw = () => {
    if (!reportMade) return out.replaceChildren();
    const { r, ask: q } = reportMade, file = (form, label) => h("a.button", { href: `/api/report?${q}&form=${form}`, download: "" }, label);
    out.replaceChildren(h("div.row.takes", null, btn("Print or save as PDF", () => {
      const was = document.title; document.title = `Backup report ${r.made.slice(0, 10)}`;
      addEventListener("afterprint", () => { document.title = was; }, { once: true }); print();
    }), file("xlsx", "Excel"), file("csv", "CSV"), file("html", "Web page")), reportSheet(r));
  };
  draw();
  const make = btn("Generate report", async () => {
    const v = reportWish = f.read();
    if (!v.parts.length) throw new Error("Choose at least one part");
    const q = new URLSearchParams([...v.parts.map((p) => ["parts", p]), ["period", v.period], ["name", v.name], ...(v.period === "dates" ? [["since", v.since], ["until", v.until]] : [])]).toString();
    make.textContent = "Generating...";
    try { reportMade = { r: await get(`/api/report?${q}`), ask: q }; } finally { make.textContent = "Generate report"; }
    draw(); out.scrollIntoView({ behavior: "smooth", block: "start" });
  }, "main");
  return [top("Reports", "Choose what you want to see, then print it or take it along as a file."), h("div.sheet.pad.wish", null, f.box, make), out];
}

// ---------------------------------------------------------------- virtual machines
// "fn" is called with the day, counted from 30 days ago, that somebody clicked.
function strip(points, fn) {
  const day = 86400e3, today = new Date().setHours(0, 0, 0, 0), slots = Array(30).fill(null), n = Array(30).fill(0);
  for (const p of points) { const i = 29 - Math.round((today - new Date(p.created * 1000).setHours(0, 0, 0, 0)) / day); if (i >= 0 && i < 30) { n[i]++; if (slots[i] !== "on") slots[i] = p.consistency === "crash" ? "crash" : "on"; } }
  const have = n.filter(Boolean).length;
  return h("div.strip", { role: "img", "aria-label": `Restore points on ${have} of the last 30 days` }, slots.map((s, i) =>
    h(`i${s ? "." + s : ""}${i === 29 ? ".now" : ""}`, { ...pickDay(fn, i), title: `${new Date(today - (29 - i) * day).toLocaleDateString([], { month: "short", day: "numeric" })}: ${n[i] ? plural(n[i], "restore point") : "none"}` })));
}
const VIEWS = {};
VIEWS.account = async () => {
  me = await get("/api/me");
  const forced = me.mfa_required, password = () => ask({ title: "Change your password", label: "Change password", fields: [whose(),
    { k: "old", label: "Current password", type: "password", auto: "current-password" },
    { k: "new", label: "New password", type: "password", auto: "new-password", hint: "At least 10 characters. Your other sessions are signed out." },
    ...(me.mfa ? [{ k: "code", label: "Six-digit code", auto: "one-time-code", mode: "numeric" }] : [])], submit: async (v) => { await post("/api/me/password", v); toast("Password changed"); } });
  const off = async () => { if (await ask({ title: "Turn off two-factor sign-in?", intro: "Your password alone will then open this server and all its backups.", label: "Turn off", danger: true, proof: true, submit: (v) => post("/api/me/mfa/off", v) })) { toast("Two-factor sign-in is off"); go("account"); } };
  return [top("Account", `Signed in as ${me.name}, ${me.role}.`),
    h("div.sheet.pad", null, h("h2", null, "Password"), me.source === "ldap" ? h("p", null, "You sign in with the password of your directory. Change it there.") : btn("Change password", password)),
    h("div.sheet.pad", null, h("h2", null, `Two-factor sign-in is ${me.mfa ? "on" : "off"}`),
      h("p", null, me.mfa ? "You sign in with your password and a code from your phone." : "Optional. It asks for a code from your phone as well, so a stolen password is not enough to delete your backups."),
      me.mfa ? forced ? h("p.quiet", null, "An administrator requires it for everyone.") : btn("Turn off", off) : btn("Turn on", () => turnOnMfa("You need an authenticator app on your phone.", true)))];
};
const pickDay = (fn, i) => fn ? { "data-go": "", onclick: (e) => { e.stopPropagation(); Promise.resolve(fn(i)).catch((x) => toast(x.message)); } } : {};
const dayIndex = (t) => 29 - Math.round((new Date().setHours(0, 0, 0, 0) - new Date(t * 1000).setHours(0, 0, 0, 0)) / 86400e3);
const dayName = (i) => new Date(new Date().setHours(12, 0, 0, 0) - (29 - i) * 86400e3).toLocaleDateString([], { month: "short", day: "numeric" });
const axis = () => h("div.axis", { "aria-hidden": "true" }, [0, 8, 16, 29].map((i) => { const e = h("span", null, i === 29 ? "Today" : dayName(i)); e.style.gridColumn = i === 29 ? "25 / 31" : `${i + 1} / span 6`; return e; }));
// New data stored each day, on the same 30-day axis as every row below it.
function volume(points, fn) {
  const n = Array(30).fill(0);
  for (const p of points) { const i = dayIndex(p.created); if (i >= 0 && i < 30) n[i] += p.stored || 0; }
  const max = Math.max(...n, 1), total = n.reduce((a, b) => a + b, 0);
  return { total, max, el: h("div.volume", { role: "img", "aria-label": `${fmt(total)} of new data stored in 30 days, at most ${fmt(max)} in one day` }, n.map((v, i) => { const e = h("i", { ...pickDay(fn, i), title: `${dayName(i)}: ${fmt(v)} stored` }); e.style.height = `${v ? Math.max(4, 100 * v / max) : 0}%`; return e; })) };
}
// With "fn" the whole tile is a button that shows what is behind it.
const fact = (label, value, sub, fn) => h(fn ? "div.open" : "div", null, fn && h("button.cover", { type: "button", "aria-label": `${label}: show details`, onclick: async () => { try { await fn(); } catch (e) { toast(e.message); } } }), h("dt", null, label), h("dd", null, value, sub && h("div.small.quiet", null, sub)));
// What is left before the first backup. The next step carries the button.
function setupSteps(vcs, repos, jobs) {
  const steps = [["Connect vCenter", "Use the limited account that the setup script creates.", vcs.length, () => { tab = "vcenter"; go("settings"); }],
    ["Add a repository", "The folder where backups are stored, on storage that does not also hold your VMs.", repos.length, () => go("repos")],
    ["Create a job", "Choose the VMs, a time, and how long to keep them.", jobs.length, () => editJob()]];
  const next = steps.find((x) => !x[2]);
  return h("ol.steps", null, steps.map((x) => h("li", null, h("b", null, x[0]), x[2] ? mark("good", "Done") : "", h("p.quiet", null, x[1]), x === next && can("admin") && btn(x[0], x[3], "main"))));
}
VIEWS.vms = async () => {
  const [vms, points, vcs, jobs, repos, runs] = await Promise.all([get("/api/vms"), get("/api/points"), get("/api/vcenters"), get("/api/jobs"), get("/api/repos"), get("/api/runs?limit=60")]);
  if (!vcs.length) return [top("Three steps to your first backup"), setupSteps(vcs, repos, jobs)];
  const by = Map.groupBy(points, (p) => p.vm_key), now = Date.now() / 1000;
  const inScope = vms.filter((v) => !v.excluded), late = (v) => v.late;
  const open = inScope.filter((v) => !v.covered), stale = inScope.filter((v) => v.covered && late(v));
  const rank = (v) => v.excluded ? 3 : !v.covered ? 0 : late(v) ? 1 : 2;
  vms.sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
  const have = inScope.filter((v) => v.last), never = stale.filter((v) => !v.last), old = stale.length - never.length, everyone = (n) => n === inScope.length ? `All ${n}` : `${n} of ${inScope.length}`;
  const vol = volume(points, (i) => dayDetail(i, points));
  const gone = [...by.keys()].filter((k) => !vms.some((v) => v.key === k) && !k.startsWith("agent-"));
  const next = jobs.filter((j) => j.next_run).sort((a, b) => a.next_run - b.next_run)[0], last = runs.find((r) => r.kind === "backup" && r.ended);
  const failed = runs.filter((r) => r.status === "failed" && now - r.started < 86400).length;
  const room = repos.filter((r) => r.total).sort((a, b) => a.free / a.total - b.free / b.total)[0];
  const going = runs.filter((r) => r.status === "running"), live = going[0]; if (live) again(8000);
  const row = (v) => h("tr.pick", { tabindex: "0", "data-n": v.name.toLowerCase(), onclick: () => go("point", v.key, v), onkeydown: (e) => e.key === "Enter" && go("point", v.key, v) },
    td(h("b", null, v.name), h("div.small.quiet", null, [v.guest || "Unknown guest", v.size && fmt(v.size)].filter(Boolean).join(", "))), td(strip(by.get(v.key) || [], (i) => dayDetail(i, by.get(v.key) || [], v.name, v.jobs))),
    td(v.last ? ago(v.last) : "Never", v.last && h("div.small.quiet", null, CONSISTENT[v.consistency])), td(by.get(v.key)?.length ? plural(by.get(v.key).length, "point") : "None"),
    td(btn(howIs(v), () => vmDetail(v.key), "plain")));
  const body = h("tbody", null, vms.filter((v) => !v.excluded).map(row)), out = vms.filter((v) => v.excluded);
  return [
    top(open.length || stale.length ? `${everyone(have.length)} virtual machines have a backup` : `All ${inScope.length} virtual machines are protected`,
      [old && `${old === have.length && old > 1 ? "all" : old} out of date, the newest from ${ago(Math.max(...have.map((v) => v.last)))}`, never.length && `${never.length} not backed up yet`, open.length && `${open.length} not in any job`, vms.some((v) => v.away) && "as last seen, because a repository is not connected now", out.length && `${out.length} excluded: ${some(out.map((v) => v.name))}`].filter(Boolean).join(", ") || "Every VM has a recent enough backup.",
      h("input", { type: "search", placeholder: "Find a VM", "aria-label": "Find a VM", oninput: (e) => { for (const r of body.children) r.hidden = !r.dataset.n.includes(e.target.value.toLowerCase()); } })),
    h("dl.facts", null,
      live ? fact("Running now", btn(live.title, async () => watchRun(live.id), "link"), [mini(live.stats) || "Starting", h("div.row.tight", null, runButtons(live, () => go("vms"))), going.length > 1 && btn(`${going.length - 1} more running`, () => { sift = { text: "", kind: "", status: "running", days: 0, who: "" }; return go("activity"); }, "link")]) : fact("Last run", last ? state(last.status) : "Not yet", last && `${last.title}, ${ago(last.ended)}`, last && (() => watchRun(last.id))),
      fact("Next run", next ? when(next.next_run) : "Nothing scheduled", next?.name, next ? () => jobDetail(next.id) : () => go("jobs")),
      fact("Failures in 24 hours", failed ? mark("bad", String(failed)) : mark("good", "None"), failed ? "Show what went wrong" : null, () => failures(runs.filter((r) => r.status === "failed" && now - r.started < 86400))),
      fact("Tightest repository", room ? `${fmt(room.free)} free` : "None", room && `${room.name}, ${Math.round(100 * room.free / room.total)}% of ${fmt(room.total)}`, () => go("repos"))),
    h("div.sheet", null, h("table.timeline", null, h("thead", null, h("tr", null, ["Virtual machine", "Last 30 days", "Newest backup", "Kept", "Status"].map((x) => h("th", { scope: "col" }, x)))),
      h("tbody.sum", null, h("tr", null, td(h("b", null, "New data stored"), h("div.small.quiet", null, `${fmt(vol.total)} in 30 days`)), td(vol.el, axis()), h("td", { colspan: 3 }, h("div.small.quiet", null, `Busiest day: ${fmt(vol.max)}`)))), body)),
    h("div.legend", null, h("span", null, h("i.k1"), "Application- or filesystem-consistent"), h("span", null, h("i.k2"), "Crash-consistent"), h("span", null, h("i.k3"), "No restore point")),
    out.length > 0 && [h("h2", null, `Excluded VMs, which are not backed up (${out.length})`), h("p.quiet", null, "Left out on purpose, so they do not count above and cause no warnings."),
      table(["Virtual machine", "Why", "Newest backup", ""], out.map((v) => h("tr", null, td(btn(v.name, () => go("point", v.key, v), "link")), td(v.why), td(v.last ? ago(v.last) : "Never"),
        h("td.act", null, can("admin") && v.skip === "job" && btn("Change the job", () => editJob(jobs.find((j) => j.id === v.skip_job))), can("admin") && v.skip === "never" && btn("Change the setting", () => { tab = "general"; go("settings"); })))), "")],
    gone.length > 0 && [h("h2", null, "Deleted or missing VMs with backups"), h("p.quiet", null, "These are no longer in vCenter, but you can still restore them. Their backups stay until you delete them."),
      table(["Virtual machine", "Last 30 days", "Newest backup", ""], gone.map((k) => { const pts = by.get(k), p = pts[0], good = pts.find((x) => x.kind !== "damaged"), leaving = pts.filter((x) => x.leaving);
        return h("tr", null, td(btn(p.vm_name, () => go("point", k, null), "link")), td(strip(pts, (i) => dayDetail(i, pts, p.vm_name))), td(ago(p.created), h("div.small.quiet", null, plural(pts.length, "restore point")), leaving.length > 0 && h("div.small.warn", null, `Being deleted. The last one goes on ${day(Math.max(...leaving.map((x) => x.immutable_until || 0)))}`)),
          h("td.act", null, can("restore") && good && [btn("Restore", () => restoreMenu(good, pointRef(good), null), "main"), " ", btn("Files", () => openFiles(good, pointRef(good)))], " ", btn("Choose a date", () => go("point", k, null)),
            can("admin") && [" ", leaving.length ? btn("Keep them", async () => { await post("/api/points/keep-vm", { vm_key: k }); toast("They are kept"); go("vms"); }) : btn("Delete backups", () => forgetVM(p.vm_name, k, pts), "danger")])); }), "")],
  ];
};

// ---------------------------------------------------------------- one VM and its restore points
VIEWS.point = async (key, vm) => {
  const [all, jobs] = await Promise.all([get("/api/points"), get("/api/jobs")]), pts = all.filter((p) => p.vm_key === key);
  const mine = jobs.filter((j) => j.enabled && (j.select === "all" ? !j.vms.includes(key) : j.vms.includes(key))), next = mine.map((j) => j.next_run).filter(Boolean).sort()[0];
  const stored = pts.reduce((a, p) => a + (p.stored || 0), 0), locked = pts.filter((p) => p.immutable_until > Date.now() / 1000).length;
  const name = vm?.name || pts[0]?.vm_name || "Virtual machine";
  return [h("p", null, btn("All virtual machines", () => go("vms"), "link")),
    top(name, [vm && [vm.guest, vm.disks && plural(vm.disks, "disk"), vm.vcenter_name].filter(Boolean).join(", "), pts.length ? `${plural(pts.length, "restore point")}, back to ${when(pts.at(-1).created)}` : "No restore points yet", vm?.excluded && `Not backed up: ${vm.why[0].toLowerCase()}${vm.why.slice(1)}`].filter(Boolean).join(". "), btn("How its backups went", () => vmDetail(key, name)), vm && !vm.excluded && can("run") && btn("Back up now", () => backupNow(vm), pts.length ? "" : "main")),
    h("dl.facts", null, fact("Newest backup", pts.length ? ago(pts[0].created) : "Never", pts.length && CONSISTENT[pts[0].consistency]), fact("Next backup", next ? when(next) : "None scheduled", mine.map((j) => j.name).join(", ") || "Not in any job", mine.length === 1 ? () => jobDetail(mine[0].id) : null),
      fact("Space added", fmt(stored), "New data across all restore points"), fact("Locked against deletion", locked ? `${locked} of ${pts.length}` : "None", locked ? "Nobody can delete these yet" : "Set a lock period in the job")),
    pts.length > 0 && h("div.sheet.pad", null, h("h2", null, "Last 30 days"), h("div.big", null, volume(pts, (i) => dayDetail(i, pts, name, vm?.jobs)).el, strip(pts, (i) => dayDetail(i, pts, name, vm?.jobs)), axis())),
    table(["Taken", "Kind", "Contents", "New data", "Stored in", ""], pts.map((p) => h("tr", null,
      td(h("b", null, p.kind === "damaged" ? p.id : when(p.created)), p.immutable_until > Date.now() / 1000 && h("div.small.quiet", null, icon("lock"), `Locked until ${new Date(p.immutable_until * 1000).toLocaleDateString()}`), p.kept != null && h("div.small", null, icon("check"), p.kept ? `Kept: ${p.kept}` : "Kept until you let it go")),
      td(p.kind === "damaged" ? h("span.bad", null, p.error) : [CONSISTENT[p.consistency], h("div.small.quiet", null, p.incremental ? "Changed blocks only" : "Everything read")]),
      td(p.kind === "files" ? `${plural(p.files, "file")}, ${fmt(p.size)}` : `${plural(p.disks.length, p.kind === "volumes" ? "volume" : "disk")}, ${fmt(p.disks.reduce((a, d) => a + d.capacity, 0))}`),
      td(fmt(p.stored)), td(p.repo_name),
      h("td.act", null, can("restore") && p.kind !== "damaged" && btn("Restore", () => restoreMenu(p, pointRef(p), vm), "main"), " ", can("run") && btn("More", () => moreMenu(p, pointRef(p), vm))))),
    "Run a job that includes this VM to create its first restore point.")];
};
async function backupNow(vm) {
  const jobs = (await get("/api/jobs")).filter((j) => j.vcenter === vm.vcenter && (j.select === "all" ? !j.vms.includes(vm.key) : j.select === "tag" ? vm.covered : j.vms.includes(vm.key)));
  if (!jobs.length) throw new Error(`${vm.name} is not in any job yet. Add it to one under Jobs, then it can be backed up at any time.`);
  const id = jobs.length === 1 ? jobs[0].id : (await ask({ title: `Back up ${vm.name} now`, intro: "It is in more than one job. The job decides where the backup goes and how long it is kept.", label: "Back up now", fields: [{ k: "id", label: "Job", type: "select", options: jobs.map((j) => [j.id, j.name]) }], submit: async (x) => x }))?.id;
  if (id) watchRun((await post(`/api/jobs/${id}/run?vm=${encodeURIComponent(vm.key)}`)).run);
}
// ---------------------------------------------------------------- what is behind a mark, a job or a day
const closed = (fn) => async () => { for (const d of document.querySelectorAll("dialog[open]")) d.close(); await fn(); };
const howIs = (v) => v.excluded ? mark("quiet", "Excluded") : !v.covered ? mark("bad", "No job") : !v.last ? mark("warn", "No backup yet") : v.late ? mark("warn", "Out of date") : mark("good", "Protected");
const nothing = (text) => h("p.quiet", null, text);
// The runs, newest first, each with its result as a button. With a VM's name, what became of that VM.
const tries = (runs, name) => table(["When", name ? "Job" : "What", "Result", "Took", "New data"], runs.map((r) => { const i = name && r.stats.items.find((x) => x.name === name), why = i ? i.error : r.error || r.stats.items?.find((x) => x.error)?.error;
  return h("tr", null, h("td.stay", null, when(r.started), h("div.small.quiet", null, ago(r.started))), td(r.title), td(btn(state(i && r.ended ? i.status : doing(r)), closed(() => watchRun(r.id)), "plain"), why && h("div.small.quiet", null, why)), td(i?.seconds ? took(i.seconds) : r.status === "queued" ? "" : took(runTime(r))), td(i ? i.stored != null ? fmt(i.stored) : "" : r.stats.stored ? fmt(r.stats.stored) : "")); }), "");
async function vmDetail(key, name) {
  const [vms, jobs, runs, g] = await Promise.all([get("/api/vms").catch(() => []), get("/api/jobs"), get("/api/runs?limit=400"), get("/api/goals")]), v = vms.find((x) => x.key === key);
  name = v?.name || name; const its = jobs.filter((j) => v?.jobs.includes(j.id)), mine = runs.filter((r) => r.kind === "backup" && r.stats.items?.some((i) => i.name === name)).slice(0, 10), next = its.filter((j) => j.next_run).sort((a, b) => a.next_run - b.next_run)[0];
  const goal = v && (g.set ? `Its newest backup may be ${hoursText(v.rpo_hours)} old.` : "No goal is chosen, so a VM counts as out of date after two days."), latest = mine.find((r) => r.ended)?.stats.items.find((i) => i.name === name);
  const why = !v ? null : v.excluded ? `${v.why}.` : !v.covered ? "No job includes this VM, so it is not backed up." : !v.last ? `It is in ${its.map((j) => j.name).join(" and ")}, but no backup of it has finished yet.` : `The newest backup is from ${when(v.last)}, ${ago(v.last)}. ${goal}`;
  show(name, v && h("p", null, howIs(v)), why && h("p", null, why), v?.late && latest?.error && h("div.note", null, h("b", null, "Last try: "), latest.error, advice(latest.error) && h("div.small", null, advice(latest.error))),
    v?.covered && h("p", null, "Backed up by ", its.map((j, n) => [n ? ", " : "", btn(j.name, closed(() => jobDetail(j.id)), "link")]), next ? `. Next time: ${when(next.next_run)}.` : ". Nothing is scheduled."),
    h("h3", null, "Last backups"), mine.length ? tries(mine, name) : nothing("No run has included it yet."),
    h("div.row", null, btn("Its restore points", closed(() => go("point", key, v || null))), v && !v.excluded && can("run") && btn("Back up now", closed(() => backupNow(v))), v && !v.covered && !v.excluded && can("admin") && btn(jobs.length ? "Choose a job to add it to" : "New job", closed(() => jobs.length ? go("jobs") : editJob()), "main")));
}
async function jobDetail(id) {
  const [jobs, runs, vms, repos] = await Promise.all([get("/api/jobs"), get(`/api/runs?limit=60&job=${id}`), get("/api/vms").catch(() => []), get("/api/repos")]), j = jobs.find((x) => x.id === id);
  if (!j) return toast("This job is gone");
  const mine = runs.filter((r) => r.kind === "backup"), now = mine.find((r) => ["running", "queued"].includes(r.status)), done = mine.filter((r) => r.ended), ok = done.filter((r) => r.status === "success" || r.status === "warning"), last = done[0];
  show(j.name, h("dl.facts", null, fact("Last run", last ? state(last.status) : "Not yet", last && ago(last.ended), last && closed(() => watchRun(last.id))), fact("Next run", j.next_run ? when(j.next_run) : "None", j.enabled ? scheduleText(j.schedule) : "Schedule is off"),
      fact("Finished", done.length ? `${ok.length} of ${done.length}` : "None yet", done.length > ok.length ? `${done.length - ok.length} failed or cancelled` : ""), fact("Usually takes", ok.length ? took(ok.slice(0, 7).reduce((a, r) => a + runTime(r), 0) / Math.min(7, ok.length)) : "Not known", ok.length > 0 && `${fmt(ok.slice(0, 7).reduce((a, r) => a + (r.stats.stored || 0), 0) / Math.min(7, ok.length))} of new data`)),
    last && last.status !== "success" && troubles(last), h("h3", null, "What it does"),
    table(["Setting", "Value"], [["Stored in", repos.find((r) => r.id === j.repo)?.name || "A repository that is gone"], ["Kept", keepText(j.retention).replace(/^./, (c) => c.toUpperCase())], ["Locked against deletion", j.immutable_days ? plural(j.immutable_days, "day") : "No"], ["If a VM fails", j.retries ? `Tried ${plural(j.retries, "more time")}` : "Not tried again"]].map(([a, b]) => h("tr", null, td(a), td(b))), ""),
    vms.length > 0 && h("div.sum", null, whoIsLeftOut(vms, j, j.id, 60).filter(Boolean)),
    h("h3", null, "Last runs"), mine.length ? tries(mine.slice(0, 15)) : nothing("It has not run yet."),
    h("div.row", null, now ? btn("Show progress", closed(() => watchRun(now.id)), "main") : can("run") && btn("Run now", closed(async () => watchRun((await post(`/api/jobs/${id}/run`)).run)), "main"), can("admin") && btn("Edit", closed(() => editJob(j)))));
}
function failures(bad) {
  if (!bad.length) { sift = { text: "", kind: "", status: "", days: 1, who: "" }; return go("activity"); }
  if (bad.length === 1) return watchRun(bad[0].id);
  show(`${bad.length} failures in 24 hours`, bad.map((r) => [h("h3", null, btn(`${r.title}, ${when(r.started)}`, closed(() => watchRun(r.id)), "link")), troubles(r)]),
    h("div.row", null, btn("Show in Activity", closed(() => { sift = { text: "", kind: "", status: "failed", days: 1, who: "" }; return go("activity"); }))));
}
const misses = (title, list, why) => show(title, list.length ? table(["Virtual machine", "Why"], list.map((v) => h("tr", null, td(btn(v.name, closed(() => vmDetail(v.key, v.name)), "link")), td(why(v)))), "") : nothing("None. Every VM that is in a job is fine."));
// One day: the restore points made on it, and the runs, which say why there may be none.
async function dayDetail(i, points, name, jobs = []) {
  const from = new Date(new Date().setHours(0, 0, 0, 0)); from.setDate(from.getDate() - 29 + i); const to = new Date(from); to.setDate(to.getDate() + 1);
  // A run that failed before it looked at any VM counts for every VM of its job.
  const pts = points.filter((p) => dayIndex(p.created) === i), runs = (await get(`/api/runs?limit=300&since=${from / 1000}&until=${to / 1000}`)).filter((r) => r.kind === "backup" && (!name || r.stats.items?.some((x) => x.name === name) || (!r.stats.items?.length && jobs.includes(r.job))));
  const big = [...pts].sort((a, b) => name ? b.created - a.created : (b.stored || 0) - (a.stored || 0));
  show(`${name ? `${name}, ` : ""}${i === 29 ? "today" : dayName(i)}`, h("p", null, pts.length ? `${plural(pts.length, "restore point")}, ${fmt(pts.reduce((a, p) => a + (p.stored || 0), 0))} of new data.` : "No restore point was made on this day."),
    runs.length ? [h("h3", null, "Runs"), tries(runs, name)] : nothing("No backup ran on this day."),
    pts.length > 0 && [h("h3", null, name ? "Restore points" : "Most new data first"), table([name ? "Taken" : "Virtual machine", "Contents", "New data", ""], big.slice(0, 100).map((p) => h("tr", null, td(name ? when(p.created) : btn(p.vm_name, closed(() => vmDetail(p.vm_key, p.vm_name)), "link")), td(CONSISTENT[p.consistency] || ""), td(fmt(p.stored)), h("td.act", null, can("restore") && p.kind !== "damaged" && [btn("Restore", closed(() => restoreMenu(p, pointRef(p), null))), " ", btn("Files", closed(() => openFiles(p, pointRef(p))))]))), "")]);
}
const day = (t) => new Date(t * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
async function forgetVM(name, key, pts) {
  const now = Date.now() / 1000, kept = pts.filter((p) => p.kept != null), locked = pts.filter((p) => p.kept == null && p.immutable_until > now), free = pts.length - kept.length - locked.length;
  const r = await ask({ title: `Delete every backup of ${name}?`, label: "Delete backups", danger: true, proof: true, intro: "They cannot be brought back, and this VM can then no longer be restored from here.", submit: (v) => post("/api/points/delete-vm", { vm_key: key, ...v }),
    fields: [{ k: "n", note: h("div.kept", null, h("ul", null, free > 0 && h("li", null, `${plural(free, "restore point")} ${free === 1 ? "is" : "are"} deleted now.`), locked.length > 0 && h("li", null, locked.length === 1 ? `1 restore point is still locked against deletion. It goes by itself when its lock ends, on ${day(locked[0].immutable_until)}. Until then you can change your mind.` : `${locked.length} restore points are still locked against deletion. They go by themselves as each lock ends, the last on ${day(Math.max(...locked.map((p) => p.immutable_until)))}. Until then you can change your mind.`), kept.length > 0 && h("li", null, `${plural(kept.length, "restore point")} marked to be kept ${kept.length === 1 ? "stays" : "stay"}.`), h("li", null, "The space is free after the next daily clean-up. A copy on another NAS stays there for its own time."))) }] });
  if (r && !r.waiting) toast(r.deleted ? `${plural(r.deleted, "restore point")} deleted${r.locked ? `, ${r.locked} to follow` : ""}` : r.locked ? "They are deleted when their lock ends" : "Nothing was deleted");
  if (r) go("vms");
}
const pointRef = (p) => ({ repo: p.repo, vm_key: p.vm_key, point: p.id });
const choice = (label, text, fn, ic = "check") => h("button.choice", { type: "button", onclick: async () => { $("dialog")?.close(); try { await fn(); } catch (e) { toast(e.message); } } }, icon(ic), h("span", null, h("b", null, label), h("span.quiet.small", null, text)));
function restoreMenu(p, ref, vm) {
  const image = p.kind === "image";
  show(`Restore ${p.vm_name} from ${when(p.created)}`,
    choice("Files and folders", "Look inside the backup, view files and take out what you need. Also where SQL Server and Exchange restores start.", () => openFiles(p, ref), "files"),
    image && [choice("Start it now from the backup", "Runs the VM within a minute or so, straight from the repository, and moves it to real storage in the background.", () => instantVM(p, ref, vm), "play"),
      choice("Restore in place", vm ? "Puts this VM back the way it was, and keeps its settings: name, host, storage, network and identity." : "Brings the deleted VM back where it was, with its own name, host, storage, network and identity.", () => inPlace(p, ref), "back"),
      choice("Restore somewhere else", "Makes a separate VM. Starts from the original's settings, and you change what you like: name, host, storage, network, CPU, memory.", () => elsewhere(p, ref), "copy"),
      choice("One disk", "Adds a disk from the backup to a VM you choose.", () => oneDisk(p, ref, vm), "disk")],
    p.kind === "volumes" && h("p", null, "To write a whole volume back, run this on the machine: ", h("code", null, `vmbackup-agent restore -point ${p.id} -volume 0 -target D:`)));
}
function moreMenu(p, ref, vm) {
  show(`${p.vm_name}, ${when(p.created)}`, h("p.small.quiet", null, "Restore point ", h("code", null, p.id)),
    p.kind !== "damaged" && choice("Check every block", "Reads and decrypts the whole restore point to prove it is intact.", async () => { const r = await post("/api/points/verify", ref); watchRun(r.run); }, "shield"),
    p.kind !== "damaged" && (p.kept != null ? choice("Let it expire", "The job's rules decide again when it goes.", async () => { await post("/api/points/keep", { ...ref, keep: false }); toast("It expires with the others again"); go("point", p.vm_key, vm); })
      : choice("Keep this one", "It stays until you let it go, whatever the job's rules say. Good before an upgrade.", async () => { if (await ask({ title: "Keep this restore point?", label: "Keep it", fields: [{ k: "note", label: "Note", ph: "Before the upgrade to version 9" }], submit: (v) => post("/api/points/keep", { ...ref, keep: true, note: v.note }) })) { toast("Kept"); go("point", p.vm_key, vm); } }, "lock")),
    can("admin") && choice("Delete this restore point", "Other restore points keep working.", async () => { await ask({ title: "Delete this restore point?", intro: `${p.vm_name} from ${when(p.created)} cannot be brought back.`, label: "Delete restore point", danger: true, proof: true, submit: (v) => post("/api/points/delete", { ...ref, ...v }) }); go("vms"); }, "trash"));
}
async function places(vm) {
  const vcs = await get("/api/vcenters"); if (!vcs.length) throw new Error("Connect a vCenter first");
  let id = vm?.vcenter || vcs[0].id;
  if (vcs.length > 1) { const v = await ask({ title: "Which vCenter?", fields: [{ k: "id", label: "vCenter", type: "select", options: vcs.map((c) => [c.id, c.name]), value: id }], label: "Continue", submit: async (x) => x }); if (!v) return null; id = v.id; }
  return { id, ...(await get(`/api/vcenters/${id}/targets`)) };
}
const opt = (l) => l.map((x) => [x.id, x.free ? `${x.name}, ${fmt(x.free)} free` : x.name]);
const memory = (mb) => mb % 1024 ? `${mb} MB` : `${mb / 1024} GB`;
// The same question on every way of restoring a VM.
const unplugged = (value, why, show) => ({ k: "unplugged", label: "Leave the network card disconnected", type: "check", value, show, hint: `${why ? `${why} ` : ""}The card stays in the VM. Connect it later in vCenter, under Edit settings.` });
const CLASH = "Keep this ticked while the original is running, or both use the same address.";
async function elsewhere(p, ref) {
  let o = await post("/api/points/origin", ref);
  const vcs = await get("/api/vcenters");
  if (vcs.length > 1) {
    const v = await ask({ title: "Which vCenter?", fields: [{ k: "id", label: "vCenter", type: "select", options: vcs.map((c) => [c.id, c.name]), value: o.vcenter }], label: "Continue", submit: async (x) => x });
    if (!v) return;
    if (v.id !== o.vcenter) o = await post(`/api/points/origin?vcenter=${v.id}`, ref);
  }
  const t = await get(`/api/vcenters/${o.vcenter}/targets`), gone = !o.exists;
  const r = await ask({ title: `Restore ${p.vm_name} somewhere else`, label: "Restore VM", intro: `${gone ? "The original is no longer in vCenter." : "The original is left alone."} Everything below starts as the original has it. Change what you like.`, fields: [
    { k: "g1", group: "Where" }, { k: "name", label: "Name", value: gone ? p.vm_name : `${p.vm_name}-restored` },
    { k: "host", label: "Host", type: "select", options: opt(t.hosts), value: o.host }, { k: "datastore", label: "Datastore", type: "select", options: opt(t.datastores), value: o.datastore, hint: "All its disks go here." },
    { k: "folder", label: "Folder", type: "select", options: [[null, "Top level"], ...opt(t.folders.filter((f) => f.path))], value: o.folder },
    { k: "g2", group: "Network" },
    ...o.nics.map((n, i) => ({ k: `net${i}`, label: o.nics.length > 1 ? `Network for adapter ${i + 1}` : "Network", type: "select", options: [[null, "No network adapter"], ...opt(t.networks)], value: n.id, hint: `The original uses ${n.network || "no network"}, with MAC address ${n.mac}.` })),
    ...(o.nics.length ? [unplugged(!gone, gone ? "" : CLASH, (v) => o.nics.some((_, i) => v[`net${i}`]))] : []),
    { k: "keep_mac", label: "Keep the original MAC addresses", type: "check", value: gone, hint: gone ? null : "Two VMs with the same MAC address on one network disturb each other." },
    { k: "g3", group: "Hardware" }, { k: "cpus", label: "CPUs", type: "number", min: 1, max: 768, value: o.cpus }, { k: "gb", label: "Memory in GB", type: "number", min: 0.004, step: "any", value: o.memory_mb / 1024 },
    { k: "thin", label: "Thin-provision the disks", type: "check", value: true },
    ...(o.tpm ? [{ k: "new_tpm", label: "Add a new virtual TPM", type: "check", hint: "The original had one, and it cannot be copied. Have the BitLocker recovery key ready." }] : []),
    { k: "g4", group: "When finished" }, { k: "power_on", label: "Power on", type: "check" },
    ...(gone ? [{ k: "keep_uuid", label: "Keep the original VM's identity", type: "check", value: true, hint: "Licences, jobs and backup history then follow this VM." }] : [])],
  submit: ({ gb, unplugged: off, ...v }) => {
    const networks = {}; o.nics.forEach((n, i) => { networks[i] = v[`net${i}`]; delete v[`net${i}`]; });
    return post("/api/restore/vm", { ...ref, vcenter: o.vcenter, ...v, networks, connect_nics: off === false, memory_mb: Math.round(gb * 256) * 4 });
  } });
  if (r) watchRun(r.run);
}
const real = (l) => l.filter((d) => !d.name.startsWith("vmbackup-"));
async function instantVM(p, ref) {
  const o = await post("/api/points/origin", ref), t = await places({ vcenter: o.vcenter }); if (!t) return;
  const own = t.id === o.vcenter, gone = !o.exists, net = own ? o.nics.find((n) => n.id)?.id : null;
  const r = await ask({ title: `Start ${p.vm_name} from the backup`, label: "Start VM", fields: [
    { k: "name", label: "Name", value: gone ? p.vm_name : `${p.vm_name}-instant` }, { k: "host", label: "Host", type: "select", options: opt(t.hosts), value: own ? o.host : null },
    { k: "network", label: "Network", type: "select", options: [[null, "No network adapters"], ...opt(t.networks)], value: net },
    unplugged(!gone, gone ? "" : CLASH, (v) => v.network),
    { k: "g1", group: "Once it runs" },
    { k: "move", label: "Move it to storage in the background", type: "check", value: true, hint: "It starts right away and the VM keeps running meanwhile. Without this it depends on this server until you move it yourself. Turn it off if you only want a quick look." },
    { k: "move_to", label: "Datastore", type: "select", options: opt(real(t.datastores)), value: own ? o.datastore : null, show: (v) => v.move }, { k: "thin", label: "Thin-provision the disks", type: "check", value: true, show: (v) => v.move }],
  submit: ({ move, move_to, unplugged: off, ...v }) => post("/api/instant", { ...ref, vcenter: t.id, ...v, connect_nics: !off, move_to: move ? move_to : null }) });
  if (r) watchRun(r.run);
}
async function inPlace(p, ref) {
  const o = await post("/api/points/origin", ref);
  if (o.blocked) {
    const go2 = btn("Restore somewhere else", async () => { $("dialog")?.close(); await elsewhere(p, ref); }, "main");
    show(`${p.vm_name} cannot be restored in place`, h("p", null, o.blocked), h("p.quiet", null, "Or make a separate VM from this backup. That works either way."), h("p", null, go2)); return;
  }
  const t = o.need.length ? await get(`/api/vcenters/${o.vcenter}/targets`) : null;
  const kept = [["Name", o.name], ["Host", o.host_name], ["Datastore", o.datastore_name], ["Folder", o.folder_name || "Top level"], ["Network", o.nics.map((n) => `${n.network} (${n.mac})`).join(", ") || "None"], ["Hardware", `${plural(o.cpus, "CPU")}, ${memory(o.memory_mb)} memory`]].filter((x) => x[1]);
  const intro = o.exists ? `${o.name} ${o.power === "poweredOn" ? "shuts down and its" : "gets its"} disks go back to ${when(p.created)}. Everything written since then is lost.` : `${p.vm_name} is no longer in vCenter. It is made again the way it was on ${when(p.created)}.`;
  const r = await ask({ title: `Restore ${o.name} in place`, intro, label: "Restore in place", danger: o.exists, proof: true, fields: [
    { k: "n1", note: h("div.kept", null, h("h3", null, o.exists ? "These settings stay as they are" : "It comes back with these settings"), h("dl", null, kept.map(([a, b]) => h("div", null, h("dt", null, a), h("dd", null, b)))), o.lost.map((x) => h("p.warn", null, x)), !o.exists && h("p.quiet.small", null, "Tags, permissions and DRS rules are not in a backup. If a job picks VMs by tag, give it its tag again."), o.encrypted && !o.exists && h("p.warn", null, "It was encrypted, and comes back without encryption. Apply an encryption storage policy in vCenter afterwards.")) },
    ...(o.need.includes("host") ? [{ k: "host", label: "Host", type: "select", options: opt(t.hosts), hint: "This backup does not say, or the old one is gone." }] : []),
    ...(o.need.includes("datastore") ? [{ k: "datastore", label: "Datastore", type: "select", options: opt(t.datastores), hint: "This backup does not say, or the old one is gone." }] : []),
    ...(o.tpm && !o.exists ? [{ k: "new_tpm", label: "Add a new virtual TPM", type: "check", hint: "The original had one, and it cannot be copied. Have the BitLocker recovery key ready." }] : []),
    { k: "power_on", label: "Power on when finished", type: "check", value: true },
    ...(o.nics.length ? [unplugged(false, "To look at the VM first, for example after ransomware.")] : [])],
  submit: ({ unplugged: off, ...v }) => post("/api/restore/in-place", { ...ref, vcenter: o.vcenter, ...v, disconnect_nics: !!off }) });
  if (r) watchRun(r.run);
}
async function oneDisk(p, ref) {
  const vms = await get("/api/vms");
  const r = await ask({ title: "Restore one disk", label: "Add disk", fields: [{ k: "disk", label: "Disk", type: "select", options: p.disks.map((d, i) => [i, `${d.label}, ${fmt(d.capacity)}`]) },
    { k: "vm", label: "Add it to", type: "select", options: vms.map((v) => [v, `${v.name}${v.power === "poweredOff" ? "" : " (power it off first)"}`]) }],
  submit: (v) => post("/api/restore/disk", { ...ref, disk: v.disk, vcenter: v.vm.vcenter, vm: v.vm.moref }) });
  if (r) watchRun(r.run);
}

// ---------------------------------------------------------------- files
async function openFiles(p, ref) {
  const { id } = await post("/api/browse", ref);
  const body = h("div", null, h("p", null, "Opening the backup. Disk images take up to a minute."));
  const d = show(`Files in ${p.vm_name}, ${when(p.created)}`, body);
  d.addEventListener("close", () => { if (!keep) api("DELETE", `/api/browse/${id}`).catch(() => {}); });
  let keep = false, s;
  do {
    await new Promise((r) => setTimeout(r, 700)); s = await get(`/api/browse/${id}`);
    if (s.state === "opening") body.replaceChildren(meter(s.usual > 5 && s.seconds < s.usual ? 100 * s.seconds / s.usual : null, "Opening the backup"), h("p", { role: "status" }, `Opening the backup: ${Math.floor(s.seconds / 60)}:${String(s.seconds % 60).padStart(2, "0")}. `, s.usual > 5 ? (s.seconds < s.usual ? `Last time it took ${took(s.usual)}.` : `Longer than the ${took(s.usual)} of last time, but still going.`) : s.slow ? "This usually takes one to three minutes on this server." : "This usually takes a few seconds."),
      s.slow && h("p.quiet", null, "It takes seconds once this server's VM may use hardware virtualization. When no backup is running, shut the VM down, and in vCenter choose Edit Settings, CPU, and tick Expose hardware assisted virtualization to the guest OS."),
      h("p.quiet.small", null, "You can close this window. The backup stays ready for ten minutes."));
  } while (s.state === "opening" && d.isConnected);
  if (!d.isConnected) return;
  if (s.state === "failed") { body.replaceChildren(h("p.bad", null, s.error)); return; }
  if (!s.volumes.length) { body.replaceChildren(h("p", null, "No readable file system was found. ReFS, BitLocker and LUKS volumes cannot be opened this way.")); return; }
  let vol = s.volumes[0].id, path = "/"; const picked = new Set();
  const label = (v) => `${v.name}${v.label ? ` (${v.label})` : ""}${v.size ? `, ${fmt(v.size)}` : ""}`;
  const need = () => { if (!picked.size) throw new Error("Choose files or folders first"); return { volume: vol, paths: [...picked] }; };
  const acts = h("div.row", null, btn("Download", async () => { const r = await post(`/api/browse/${id}/archive`, need()); watchRun(r.run); }, "main"),
    btn("Copy into a VM", () => toGuest(id, need())), btn("Restore SQL database", () => sql(id, need())), btn("Restore mailbox", () => exchange(id, need())));
  const draw = async () => {
    const rows = await get(`/api/browse/${id}/ls?volume=${encodeURIComponent(vol)}&path=${encodeURIComponent(path)}`);
    const parts = path.split("/").filter(Boolean), open = (x) => { path = x; draw().catch((e) => toast(e.message)); };
    const files = h("tbody", null, rows.map((e) => {
      const full = (path === "/" ? "" : path) + "/" + e.p, at = `volume=${encodeURIComponent(vol)}&path=${encodeURIComponent(full)}`;
      return h("tr", { "data-n": e.p.toLowerCase() }, td(h("input", { type: "checkbox", "aria-label": `Choose ${e.p}`, checked: picked.has(full), onchange: (x) => { x.target.checked ? picked.add(full) : picked.delete(full); count(); } })),
        td(e.k === "d" ? btn(e.p + "/", async () => open(full), "link") : e.k === "o" ? e.p : btn(e.p, () => viewFile(id, at, e), "link")), td(e.t ? h("span.small.quiet", null, new Date(e.t / 1e6).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })) : ""), td(e.k === "f" ? h("span.small.quiet", null, e.s < 1000 ? `${e.s} B` : fmt(e.s)) : ""),
        h("td.act", null, e.k === "f" && h("a", { href: `/api/browse/${id}/file?${at}`, download: e.p, "aria-label": `Download ${e.p}` }, "Download")));
    }));
    body.replaceChildren(
      s.volumes.length > 1 && h("div.f", null, h("select", { "aria-label": "Volume", onchange: (e) => { vol = s.volumes[e.target.selectedIndex].id; path = "/"; picked.clear(); open("/"); } }, s.volumes.map((v) => h("option", { selected: v.id === vol }, label(v))))) || "",
      h("div.row.crumbs", null, btn("Top", async () => open("/"), "link"), parts.map((x, i) => ["/", btn(x, async () => open("/" + parts.slice(0, i + 1).join("/")), "link")])),
      rows.length > 12 && h("input", { type: "search", placeholder: "Find in this folder", "aria-label": "Find in this folder", oninput: (e) => { for (const r of files.children) r.hidden = !r.dataset.n.includes(e.target.value.toLowerCase()); } }) || "",
      rows.length ? h("div.files", null, h("table", null, h("thead", null, h("tr", null, h("th"), ["Name", "Changed", "Size", ""].map((x) => h("th", { scope: "col" }, x)))), files)) : h("p.quiet", null, "This folder is empty"), sel, acts); count();
  };
  const sel = h("p.quiet.small"), count = () => { sel.textContent = picked.size ? `${plural(picked.size, "item")} chosen` : "Nothing chosen yet"; };
  await draw();
}
// Shows a file from a backup. What is in it is untrusted: text is placed as text, and only plain picture formats are shown.
async function viewFile(id, at, e) {
  const body = h("div", null, h("p", null, "Reading the file...")), d = show(e.p, body);
  d.classList.add("wide");
  $("footer", d).prepend(h("a.button", { href: `/api/browse/${id}/file?${at}`, download: e.p }, "Download"));
  const load = async (tail) => {
    const v = await get(`/api/browse/${id}/view?${at}${tail ? "&tail=true" : ""}`), size = v.size < 1000 ? `${v.size} bytes` : fmt(v.size);
    if (v.kind === "image") { const img = h("img.preview", { src: `/api/browse/${id}/image?${at}`, alt: e.p, onerror: () => body.replaceChildren(h("p.bad", null, "This picture is damaged or cannot be shown here. Download it instead.")) }); body.replaceChildren(h("p.quiet.small", null, size), img); return; }
    if (v.kind === "large-image") { body.replaceChildren(h("p", null, `This picture is ${size}, too large to show here. Download it instead.`)); return; }
    if (!v.size) { body.replaceChildren(h("p", null, "This file is empty.")); return; }
    const part = v.shown < v.size, text = h("pre.log.view", { tabindex: "0", "aria-label": `Contents of ${e.p}` }, v.text);
    body.replaceChildren(h("div.row", null, h("p.quiet.small", null, v.kind === "binary" ? `Not a text file (${size}). ${part ? "The first part of its" : "Its"} raw contents:` : part ? `The ${v.tail ? "last" : "first"} ${fmt(v.shown)} of ${size}.` : size),
      v.kind === "text" && part && btn(v.tail ? "Show the start" : "Show the end", () => load(!v.tail), "link")), text);
    if (v.tail) text.scrollTop = text.scrollHeight;
  };
  try { await load(false); } catch (x) { body.replaceChildren(h("p.bad", null, x.message)); }
}
async function guestTarget() {
  const [vms, creds] = await Promise.all([get("/api/vms"), get("/api/creds")]);
  if (!creds.length) throw new Error("Add a guest credential in Settings first");
  return [{ k: "vm", label: "VM", type: "select", options: vms.filter((v) => v.power === "poweredOn").map((v) => [v, v.name]) }, { k: "creds", label: "Guest account", type: "select", options: creds.map((c) => [c.id, `${c.name} (${c.user})`]) }];
}
const guestIds = (v) => { const { vm, ...x } = v; return { ...x, vm: vm.moref, vcenter: vm.vcenter }; };
async function toGuest(id, files) {
  const r = await ask({ title: "Copy into a VM", intro: "Files travel through VMware Tools, so the VM needs no network connection to this server.", label: "Copy files", fields: [...(await guestTarget()), { k: "dest", label: "Destination folder", ph: "C:\\Restored or /tmp/restored" }, { k: "overwrite", label: "Replace files that already exist", type: "check" }],
    submit: (v) => post(`/api/browse/${id}/to-guest`, { ...files, ...guestIds(v), vm_name: v.vm.name }) });
  if (r) watchRun(r.run);
}
async function sql(id, files) {
  const r = await ask({ title: "Restore a SQL Server database", intro: "Choose the .mdf file and its .ldf file first. They are copied into the VM and attached under a new name, so nothing existing is replaced.", label: "Restore database", fields: [...(await guestTarget()),
    { k: "folder", label: "Put the files in", value: "C:\\SQLRestore" }, { k: "instance", label: "SQL Server instance", value: "localhost" }, { k: "database", label: "Name for the restored database" },
    { k: "tables", label: "Copy only these tables", type: "area", hint: "One per line, such as dbo.Orders. Leave empty to keep the whole database." }, { k: "target_database", label: "Copy the tables into", hint: "Each arrives with the ending _restored.", show: (v) => v.tables.length }, { k: "drop_after", label: "Remove the attached copy afterwards", type: "check", show: (v) => v.tables.length }],
  submit: (v) => post(`/api/browse/${id}/app/sql`, { ...files, ...guestIds(v) }) });
  if (r) watchRun(r.run);
}
async function exchange(id, files) {
  const r = await ask({ title: "Restore an Exchange mailbox", intro: "Choose the .edb file and its log folder first. Mail is copied into a new folder of the mailbox you name.", label: "Restore mailbox", fields: [...(await guestTarget()),
    { k: "folder", label: "Put the files in", value: "C:\\ExchangeRestore" }, { k: "mailbox", label: "Mailbox in the backup" }, { k: "target", label: "Copy into mailbox" }, { k: "mail_folders", label: "Only these folders", type: "area", hint: "One per line, such as Inbox/*. Leave empty for the whole mailbox." }],
  submit: (v) => post(`/api/browse/${id}/app/exchange`, { ...files, ...guestIds(v) }) });
  if (r) watchRun(r.run);
}

// ---------------------------------------------------------------- jobs
const scheduleText = (s) => s.type === "manual" ? "Only when started" : s.type === "interval" ? `Every ${plural(s.hours, "hour")}` : `${!s.days?.length || s.days.length === 7 ? "Every day" : s.days.map((d) => DAYS[d]).join(", ")} at ${s.time}${byServer()}`;
// Which VMs a job does not back up, and why. Said by name wherever a job is shown.
const some = (l, n = 6) => l.length > n + 1 ? `${l.slice(0, n).join(", ")} and ${l.length - n} more` : l.join(", ");
const FIXED = ["self", "replica", "temporary", "never"];
const wordHit = (name, words) => (words || []).some((w) => { const n = name.toLowerCase(), x = w.trim().toLowerCase(); return x && (/[*?]/.test(x) ? new RegExp(`^${x.replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*").replace(/\?/g, ".")}$`, "s").test(n) : n.includes(x)); });
const wordsOf = (text) => [...new Set((text || "").split(",").map((w) => w.trim()).filter(Boolean))];
// spec.tagged: which VMs have the tag, where that is known. Otherwise the server has worked it out for the job with this id.
function leftOut(vms, spec, id) {
  const here = vms.filter((v) => v.vcenter === spec.vcenter).sort((a, b) => a.name.localeCompare(b.name)), set = new Set(spec.vms), out = [];
  for (const v of here) {
    if (FIXED.includes(v.skip)) out.push([v, v.skip]);
    else if (spec.select === "tag" && spec.tagged && !spec.tagged.includes(v.key)) out.push([v, "here"]);
    else if (spec.select !== "list" && wordHit(v.name, spec.skip_words)) out.push([v, "word"]);
    else if (spec.select === "tag" && spec.tagged) continue;
    else if (spec.select === "all" ? set.has(v.key) : spec.select === "list" ? !set.has(v.key) : id && !v.jobs.includes(id)) out.push([v, "here"]);
  }
  return { all: here.length, out };
}
const HERE = { all: "Left out in this job", list: "Not chosen in this job", tag: "Without the tag" };
function whoIsLeftOut(vms, spec, id, n = 40) {
  const { all, out } = leftOut(vms, spec, id), pick = (k) => out.filter((x) => x[1] === k).map((x) => x[0]);
  const here = pick("here"), other = here.filter((v) => v.jobs.some((x) => x !== id)), none = here.filter((v) => !other.includes(v));
  const lines = [[`By a word in the name (${(spec.skip_words || []).join(", ")})`, pick("word"), "warn"], [HERE[spec.select], none, "warn"], [`${HERE[spec.select]}, but in another job`, other], ["Never backed up, by a general setting", pick("never"), "warn"], ["This backup server, which cannot back itself up", pick("self")], ["Replicas that this server keeps", pick("replica")], ["Running from a backup right now", pick("temporary")]].filter((l) => l[1].length);
  const known = spec.select !== "tag" || id || spec.tagged;
  const every = spec.select === "list" && all > 1 && !here.length;
  return [every && h("p", null, "You chose every VM, so new VMs in vCenter are added to this job by themselves."), h("p", null, h("b", null, known ? `Backs up ${all - out.length} of ${plural(all, "VM")}.` : "Backs up every VM that has this tag."), lines.length ? " Not backed up by this job:" : " None is left out."),
    lines.length > 0 && h("ul", null, lines.map(([why, l, cls]) => h("li", null, h(cls ? `span.${cls}` : "span", null, `${why}: `), some(l.map((v) => v.name), n))))];
}
VIEWS.jobs = async () => {
  const [jobs, vcs, repos, runs, vms] = await Promise.all([get("/api/jobs"), get("/api/vcenters"), get("/api/repos"), get("/api/runs?limit=40"), get("/api/vms").catch(() => [])]);
  if (!jobs.length && (!vcs.length || !repos.length)) return [top("Jobs", "A job says which VMs to back up, when, and how long to keep them. First:"), setupSteps(vcs, repos, jobs)];
  if (jobs.some((j) => ["running", "queued"].includes(j.last?.status))) again(4000);
  const run = (j) => runs.find((x) => x.id === j.last?.id), busy = (j) => ["running", "queued"].includes(run(j)?.status);
  const except = (j) => {
    const { all, out } = leftOut(vms, j, j.enabled || j.select !== "tag" ? j.id : null), names = out.filter((x) => ["here", "word", "never"].includes(x[1])).map((x) => x[0].name);
    return names.length > 0 && h("div.small", null, h("span.warn", null, j.select === "all" ? "Excluded: " : "Not in this job: "), `${some(names, 3)} `, btn("Show all", () => show(`What ${j.name} leaves out`, h("div.sum", null, whoIsLeftOut(vms, j, j.id, 999).filter(Boolean))), "link"));
  };
  return [top("Jobs", jobs.length ? null : "A job says which VMs to back up, when, and how long to keep them.", can("admin") && btn("New job", () => editJob(), "main")), clockNote(),
    table(["Job", "Backs up", "Schedule", "Last run", "Next run", ""], jobs.map((j) => h("tr", null, td(btn(h("b.whole", null, j.name), () => jobDetail(j.id), "plain"), !j.enabled && h("div.small.quiet", null, "Schedule is off")),
      td(j.select === "all" ? "Every VM" : j.select === "tag" ? `Tag ${j.tag}` : plural(j.vms.length, "VM"), h("div.small.quiet", null, j.type === "files" ? "Files and folders" : "Whole VMs"), except(j)), td(scheduleText(j.schedule)),
      td(j.last ? [btn(state(doing(run(j) || j.last)), async () => watchRun(j.last.id), "plain"), j.last.status === "running" && run(j) ? mini(run(j).stats) : h("div.small.quiet", null, ago(j.last.started))] : "Not yet"), td(j.next_run ? when(j.next_run) : "None"),
      h("td.act", null, busy(j) ? runButtons(run(j), () => go("jobs")) : can("run") && btn("Run now", async () => { const r = await post(`/api/jobs/${j.id}/run`); watchRun(r.run); }), " ", can("admin") && btn("Edit", () => editJob(j)), " ", can("admin") && !busy(j) && btn("Delete", async () => { await ask({ title: `Delete ${j.name}?`, intro: "Its restore points stay, but they no longer expire by themselves.", label: "Delete job", danger: true, proof: true, submit: (v) => post(`/api/jobs/${j.id}/delete`, v) }); go("jobs"); })))),
    can("admin") ? "No jobs yet. Create one to start protecting your VMs." : "No jobs yet.")];
};
async function editJob(j) {
  const [vcs, repos, vms, creds] = await Promise.all([get("/api/vcenters"), get("/api/repos"), get("/api/vms"), get("/api/creds")]);
  if (!vcs.length) throw new Error("Connect a vCenter first, under Settings, vCenter");
  if (!repos.length) { go("repos"); throw new Error("Add a repository first. That is the folder where backups are stored."); }
  const vid = j?.vcenter || (vcs.length > 1 ? (await ask({ title: "Which vCenter?", label: "Continue", fields: [{ k: "id", label: "vCenter", type: "select", options: vcs.map((v) => [v.id, v.name]) }], submit: async (x) => x }))?.id : vcs[0].id);
  if (!vid) return;
  const t = await get(`/api/vcenters/${vid}/targets`), tags = await get(`/api/vcenters/${vid}/tags`).catch(() => ({}));
  const aim = await get("/api/goals"), g = j?.guest || { mode: aim.guest_mode }, r = j?.retention || aim.retention, s = j?.schedule || planFor(aim.rpo_hours, aim.time);
  const set = (x, v) => { if (x.el) { if (x.el.type === "checkbox") x.el.checked = v; else x.el.value = v; } };
  const ownGoal = (l, own, all, name) => [[null, `${name(all)}, as for all jobs`], ...(own && !l.some((x) => x[0] === own) ? [[own, name(own)]] : []), ...l.map((x) => [x[0], name(x[0])])];
  const here = vms.filter((v) => v.vcenter === vid && !FIXED.includes(v.skip));
  const img = (v) => v.type === "image", own = (v) => v.keep_by === "own", mine = inDays(r.follow ? aim.retention : r, perDay({ s_type: s.type, s_hours: s.hours, s_days: s.days }));
  const res = await ask({ title: j ? `Edit ${j.name}` : "New job", label: j ? "Save job" : "Create job", values: j && { ...j, g_mode: g.mode, g_vss: g.vss, g_creds: g.creds, g_pre: g.pre, g_post: g.post, bt: !!j.boot_test, bt_host: j.boot_test?.host, bt_min: j.boot_test?.minutes, rp: !!j.replica, rp_host: j.replica?.host, rp_ds: j.replica?.datastore, rp_net: j.replica?.network }, fields: [
    { k: "name", label: "Name", value: "Nightly backup" }, { k: "enabled", label: "Run on schedule", type: "check", value: true },
    { k: "g1", group: "What to back up" },
    { k: "type", label: "Back up", type: "select", options: [["image", "Whole VMs"], ["files", "Only chosen files and folders"]] },
    { k: "paths", label: "Files and folders", type: "area", hint: "One per line, such as C:\\Data or /etc. Read from a snapshot, so open files are safe.", show: (v) => v.type === "files" },
    { k: "select", label: "Virtual machines", type: "select", options: [["list", "The ones I choose"], ["tag", "Every VM with a vSphere tag"], ["all", "Every VM, including new ones"]] },
    { k: "vms", label: "Choose VMs", type: "many", options: here.map((v) => [v.key, v.name]), show: (v) => v.select === "list" },
    { k: "omit", label: "Leave these out", type: "many", value: j?.select === "all" ? j.vms : [], options: here.map((v) => [v.key, v.name]), show: (v) => v.select === "all" },
    { k: "tag", label: "Tag", type: "select", options: Object.entries(tags).map(([x, n]) => [x, `${x} (${plural(n.length, "VM")})`]), show: (v) => v.select === "tag" },
    { k: "words", label: "Leave out VMs with these words in their name", ph: "test, old, template-*", value: (j?.skip_words || []).join(", "), show: (v) => v.select !== "list", hint: "Separate them with commas. New VMs with such a name are left out too. A * stands for anything." },
    { k: "who", live: (v) => whoIsLeftOut(vms, { vcenter: vid, select: v.select, vms: v.select === "all" ? v.omit : v.vms, skip_words: wordsOf(v.words), tagged: v.select === "tag" ? tags[v.tag] || [] : null }, j?.id) },
    { k: "g3", group: "When" },
    { k: "rpo_hours", label: "How much work may be lost at most? (RPO)", type: "select", options: ownGoal(RPOS, j?.rpo_hours, aim.rpo_hours, hoursText), change: (v, x) => { const p = planFor(v.rpo_hours || aim.rpo_hours, v.s_time || aim.time); set(x.s_type, p.type); set(x.s_hours, p.hours || 6); }, hint: "This sets the schedule below. You get a warning when a VM's newest backup is older than this." },
    { k: "s_type", label: "Schedule", type: "select", options: [["daily", "At a set time"], ["interval", "Every few hours"], ["manual", "Only when started"]], value: s.type },
    { k: "s_time", label: "Start time", type: "time", value: s.time, show: (v) => v.s_type === "daily" }, { k: "s_days", label: "Days", type: "many", options: DAYS.map((d, i) => [i, d]), value: s.days, hint: "Leave all unticked for every day.", show: (v) => v.s_type === "daily" },
    { k: "s_hours", label: "Hours between runs", type: "number", min: 1, value: s.hours || 6, show: (v) => v.s_type === "interval" },
    { k: "g4", group: "Where, and for how long" },
    { k: "repo", label: "Store them in", type: "select", options: repos.map((x) => [x.id, x.name]) },
    keepChoice(j && !r.follow), ...keepFields(mine, own), keepLive(aim, perDay), lockField(aim.immutable_days),
    { k: "g5", group: "Getting a VM back fast", show: img },
    { k: "rto_minutes", label: "How soon must a VM be back? (RTO)", type: "select", options: ownGoal(RTOS, j?.rto_minutes, aim.rto_minutes, minutesText), show: img, change: (v, x) => { const m = v.rto_minutes || aim.rto_minutes; if (m <= 60) set(x.bt, true); if (m <= 5) set(x.rp, true); }, hint: "A short time turns on what helps to reach it." },
    { k: "bt", label: "Boot each backup to prove it works", type: "check", value: !j && aim.boot_test, hint: "Starts it with no network, waits for VMware Tools, then removes it.", show: img }, { k: "bt_host", label: "Test on host", type: "select", options: opt(t.hosts), show: (v) => img(v) && v.bt }, { k: "bt_min", label: "Minutes to wait", type: "number", min: 1, value: 10, show: (v) => img(v) && v.bt },
    { k: "rp", label: "Keep a powered-off replica ready", type: "check", value: !j && aim.replica, hint: "The fastest way back. It takes as much space as the VM.", show: img }, { k: "rp_host", label: "Replica host", type: "select", options: opt(t.hosts), show: (v) => img(v) && v.rp }, { k: "rp_ds", label: "Replica datastore", type: "select", options: opt(t.datastores), show: (v) => img(v) && v.rp }, { k: "rp_net", label: "Replica network", type: "select", options: [[null, "None"], ...opt(t.networks)], show: (v) => img(v) && v.rp },
    { k: "g2", group: "Databases and scripts" },
    { k: "g_mode", label: "Application-aware processing", type: "select", options: [["prefer", "Use it, and carry on with a warning if it fails"], ["require", "Require it, and fail the VM otherwise"], ["off", "Off"]], hint: "Asks the VM to finish its writes just before the snapshot, so that databases come back clean. On Windows this is VSS, which SQL Server, Exchange and Active Directory take part in. On Linux the filesystems pause for a moment. It needs VMware Tools and no agent. For MySQL or PostgreSQL on Linux, add a script below." },
    { k: "g_vss", label: "VSS backup type", type: "select", options: [["copy", "Copy: leaves other backup tools undisturbed"], ["full", "Full: tells Exchange it may clear its logs"]], show: (v) => v.g_mode !== "off" },
    { k: "g_creds", label: "Guest account for scripts", type: "select", options: [[null, "No scripts"], ...creds.map((c) => [c.id, c.name])] },
    { k: "g_pre", label: "Script before the snapshot", ph: "C:\\Scripts\\before.ps1", show: (v) => v.g_creds }, { k: "g_post", label: "Script after the snapshot", show: (v) => v.g_creds },
    { k: "g6", group: "More settings, which rarely need a change", fold: true },
    keepLeast(mine, own), fullField(aim.full_every_days), ...retryFields(j ? 0 : aim.retries, aim.retry_minutes),
    { k: "copy_repo", label: "Second copy in another repository", type: "select", options: [[null, "None"], ...repos.map((x) => [x.id, x.name])], hint: "For another device at this site. To copy to a NAS elsewhere, use the offsite copy under Repositories." }],
  submit: (v) => { if (v.select === "list" && here.length > 1 && here.every((x) => v.vms.includes(x.key))) Object.assign(v, { select: "all", omit: [], words: "" });
    const body = { name: v.name, enabled: v.enabled, vcenter: vid, repo: v.repo, copy_repo: v.copy_repo, type: v.type, select: v.select, tag: v.tag || "", skip_words: v.select === "list" ? [] : wordsOf(v.words), vms: v.select === "list" ? v.vms : v.select === "all" ? v.omit : [], names: Object.fromEntries(vms.filter((x) => (v.select === "all" ? v.omit : v.vms).includes(x.key)).map((x) => [x.key, x.name])), paths: v.type === "files" ? v.paths : [],
    guest: { mode: v.g_mode, vss: v.g_vss, creds: v.g_creds, pre: v.g_creds ? v.g_pre : "", post: v.g_creds ? v.g_post : "" }, retention: { ...keepOf(v), follow: v.keep_by === "general" }, schedule: { type: v.s_type, time: v.s_time || "01:00", days: v.s_days.sort(), hours: v.s_hours || 24 }, immutable_days: v.immutable_days, full_every_days: v.full_every_days, retries: v.retries, retry_minutes: v.retry_minutes || 10, rpo_hours: v.rpo_hours, rto_minutes: v.rto_minutes, parallel: j?.parallel || 1, workers: j?.workers || 4,
    boot_test: v.bt && img(v) ? { host: v.bt_host, minutes: v.bt_min } : null, replica: v.rp && img(v) ? { host: v.rp_host, datastore: v.rp_ds, network: v.rp_net } : null }; return j ? api("PUT", `/api/jobs/${j.id}`, body) : post("/api/jobs", body); } });
  if (res) { toast(j ? "Job saved" : "Job created"); go("jobs"); }
}

// ---------------------------------------------------------------- goals
const RPOS = [[1, "every hour"], [2, "every 2 hours"], [4, "every 4 hours"], [6, "every 6 hours"], [8, "every 8 hours"], [12, "every 12 hours"], [24, "every night"], [168, "once a week"]];
const RTOS = [[5, "keep a replica ready"], [15, "start the VM from its backup"], [60, "start the VM from its backup"], [240, "start it from its backup, or restore it"], [480, "a full restore"], [1440, "a full restore"]];
const hoursText = (n) => n % 168 === 0 ? plural(n / 168, "week") : n % 24 === 0 ? plural(n / 24, "day") : plural(n, "hour");
const minutesText = (n) => n % 1440 === 0 ? plural(n / 1440, "day") : n % 60 === 0 ? plural(n / 60, "hour") : plural(n, "minute");
const planFor = (rpo, time) => rpo === 24 ? { type: "daily", time, days: [] } : rpo === 168 ? { type: "daily", time, days: [5] } : { type: "interval", time, days: [], hours: rpo };
const known = (l, n, name) => l.some((x) => x[0] === n) ? l : [...l, [n, ""]].sort((a, b) => a[0] - b[0]);
// How long backups are kept. One number says it for most people. The rest is for going back further with fewer of them.
const SPARSE = [["daily", "One a day for", "days", 1], ["weekly", "One a week for", "weeks", 7], ["monthly", "One a month for", "months", 30.4], ["yearly", "One a year for", "years", 365]];
const sparse = (r) => SPARSE.filter(([k, , , d]) => r[k] > 0 && r[k] * d > (r.days || 0));
const keepText = (r) => [r.days > 0 ? `every backup for ${plural(r.days, "day")}` : `the newest ${r.last}`, ...sparse(r).map(([k, l, u]) => `${l.toLowerCase()} ${plural(r[k], u.slice(0, -1))}`)].join(", then ");
const perDay = (v) => v.s_type === "interval" ? 24 / Math.max(1, v.s_hours || 24) : v.s_type === "manual" ? null : (v.s_days?.length || 7) / 7;
// Older jobs count backups instead of days. Show them as the days they come to, and never as fewer.
const inDays = (r, rate) => { if (r.days > 0) return r; const n = Math.max(1, Math.ceil((r.last || 1) / (rate || 1))), days = (rate || 1) <= 1 ? Math.max(n, r.daily || 0) : n; return { ...r, days, daily: r.daily > days ? r.daily : 0 }; };
// The same rules as on the server, tried on a calendar, to say what they come to.
function outcome(r, rate) {
  const gap = 1 / rate, now = Date.now(), kept = new Set(), end = Math.max(r.days, r.last * gap, ...SPARSE.map(([k, , , d]) => (r[k] || 0) * d)) + 1;
  for (let a = 0, n = 0; a <= Math.max(r.days, (r.last - 1) * gap) + 1e-9 && n < 50000; a = ++n * gap) if (a <= r.days || n < r.last) kept.add(Math.round(a * 1000));
  const bucket = { daily: (d) => d.toDateString(), weekly: (d) => Math.floor((d / 864e5 + 3) / 7), monthly: (d) => d.getFullYear() * 12 + d.getMonth(), yearly: (d) => d.getFullYear() };
  for (const [k] of SPARSE) { const seen = new Set(); for (let a = 0, n = 0; a <= end && seen.size < r[k]; a = ++n * Math.max(gap, 1)) { const b = bucket[k](new Date(now - a * 864e5)); if (!seen.has(b)) { seen.add(b); kept.add(Math.round(a * 1000)); } } }
  return { count: kept.size, oldest: new Date(now - Math.max(...kept) * 864e2) };
}
function keepSummary(r, rate) {
  const more = sparse(r), idle = SPARSE.filter(([k]) => r[k] > 0 && !more.some((m) => m[0] === k)), o = rate && outcome(r, rate);
  const far = o && o.oldest.toLocaleDateString(undefined, Date.now() - o.oldest > 60 * 864e5 ? { month: "long", year: "numeric" } : { day: "numeric", month: "long" });
  return [h("p", null, h("b", null, o ? `You can go back to about ${plural(o.count, "backup")} of each VM, the oldest from ${far}.` : "What you can go back to:")),
    h("ul", null, h("li", null, r.days > 0 ? `Last ${plural(r.days, "day")}: every backup` : `The newest ${r.last}`), more.map(([k, l, u]) => h("li", null, `Last ${plural(r[k], u.slice(0, -1))}: ${l.toLowerCase().replace(" for", "")}`))),
    idle.length > 0 && h("p.quiet.small", null, `${idle.map(([k, l, u]) => `“${l} ${plural(r[k], u.slice(0, -1))}”`).join(" and ")} ${idle.length === 1 ? "adds" : "add"} nothing, because every backup from that time is kept anyway.`)];
}
const keepOf = (v) => ({ days: v.r_days, last: Math.max(1, v.r_last), ...Object.fromEntries(SPARSE.map(([k]) => [k, v.r_more ? v[`r_${k}`] : 0])) });
const keepFields = (r, show = () => true, label = "Keep every backup for") => [
  { k: "r_days", label, unit: "days", type: "number", min: 1, max: 3650, value: r.days, show },
  { k: "r_more", label: "Also keep a few older ones, to go back further", type: "check", value: SPARSE.some(([k]) => r[k] > 0), show },
  ...SPARSE.map(([k, l, u]) => ({ k: `r_${k}`, label: l, unit: u, type: "number", min: 0, max: k === "yearly" ? 50 : 1000, value: r[k] || 0, show: (v) => show(v) && v.r_more }))];
const keepLeast = (r, show) => ({ k: "r_last", label: "Always keep at least the newest", unit: "backups", type: "number", min: 1, value: r.last, show, hint: "However old they are. This matters when a job has not run for a long time." });
const keepChoice = (own) => ({ k: "keep_by", label: "How long to keep backups", type: "select", options: [["general", "The usual time, the same for all jobs"], ["own", "A different time, just for this one"]], value: own ? "own" : "general", hint: "The usual time is set on the RPO and RTO page. When you change it there, it changes here too." });
const keepLive = (aim, rate) => ({ k: "r_sum", live: (v) => keepSummary(v.keep_by === "general" ? aim.retention : keepOf(v), rate(v)) });
const lockField = (value) => ({ k: "immutable_days", label: "Lock each backup for", unit: "days", type: "number", min: 0, max: 3650, value, hint: "Nobody can delete it on this server in that time, by mistake or on purpose. 0 turns this off." });
const fullField = (value) => ({ k: "full_every_days", label: "Read each VM completely every", unit: "days", type: "number", min: 0, max: 365, value, hint: "Other runs read only what vSphere says has changed. This finds anything it missed, and needs almost no extra space." });
const retryFields = (n, m) => [{ k: "retries", label: "If a VM fails, try again", unit: "times", type: "number", min: 0, max: 5, value: n }, { k: "retry_minutes", label: "Wait before each new try for", unit: "minutes", type: "number", min: 1, max: 120, value: m, show: (v) => v.retries > 0 }];
const goalField = async (k) => { const g = await get("/api/goals"); go("goals"); return editGoals(g, k); };
async function editGoals(g, focus) {
  const planned = (v) => { const p = planFor(v.rpo_hours, v.time); return { s_type: p.type, s_hours: p.hours }; };
  const put = (x, v) => { if (x.el.type === "checkbox") x.el.checked = v; else x.el.value = v; };
  const r = await ask({ title: "RPO and RTO", label: "Save", proof: true, focus, intro: "New jobs start from these settings. The jobs you have stay as they are until you change them.", values: { ...g, ...Object.fromEntries(Object.entries(g.retention).map(([k, v]) => [`r_${k}`, v])) }, fields: [
    { k: "g1", group: "Goals" },
    { k: "rpo_hours", label: "How much work may be lost at most? (RPO)", type: "select", options: known(RPOS, g.rpo_hours).map(([n, t]) => [n, `${hoursText(n)}${t && `: back up ${t}`}`]), hint: "The recovery point objective. After a failure you go back to the newest backup, so this is how old it may be." },
    { k: "rto_minutes", label: "How soon must a VM be back? (RTO)", type: "select", options: known(RTOS, g.rto_minutes).map(([n, t]) => [n, `${minutesText(n)}${t && `: ${t}`}`]), hint: "The recovery time objective.",
      change: (v, x) => { put(x.boot_test, v.rto_minutes <= 60); put(x.replica, v.rto_minutes <= 5); } },
    { k: "g3", group: "How long backups are kept", hint: "Changing these also changes every job and remote copy that follows the general default." },
    ...keepFields(g.retention, undefined, "Here, keep every backup for"),
    { k: "r_sum", live: (v) => keepSummary(keepOf(v), perDay(planned(v))) },
    { k: "remote_days", label: "On the remote copy, keep backups for", unit: "days", type: "number", min: 1, max: 3650, hint: "Counted from the day of the backup. Whatever is still kept here stays there too, so a longer time gives you extra history on the other NAS." },
    { k: "g2", group: "What a new job starts with", hint: "Some of these change along with the goals above. Adjust them as you like." },
    { k: "time", label: "Start time", type: "time", show: (v) => v.rpo_hours >= 24 },
    lockField(g.immutable_days),
    { k: "guest_mode", label: "Application-aware processing", type: "select", options: [["prefer", "Use it, and carry on with a warning if it fails"], ["require", "Require it, and fail the VM otherwise"], ["off", "Off"]] },
    { k: "boot_test", label: "Boot each backup to prove it works", type: "check", hint: "Worth it when you count on starting VMs from their backups." }, { k: "replica", label: "Keep a powered-off replica ready", type: "check", hint: "The fastest way back. It takes as much space as the VM." },
    { k: "g4", group: "More settings, which rarely need a change", fold: true }, keepLeast(g.retention), fullField(g.full_every_days), ...retryFields(g.retries, g.retry_minutes)],
  submit: (v) => { const retention = keepOf(v); for (const k of [...Object.keys(retention), "more"]) delete v[`r_${k}`]; return api("PUT", "/api/goals", { ...v, time: v.time || "01:17", retention }); } });
  if (!r) return;
  toast("Saved. New jobs start from these settings."); go("goals");
  const st = await get("/api/goals/status").catch(() => null);
  if (st?.jobs.some((j) => (j.enabled && !j.ok) || !j.follows)) fitJobs(st.jobs, Object.keys(g.retention).some((k) => r.retention[k] !== g.retention[k]) && st.jobs.some((j) => !j.follows));
}
async function fitJobs(jobs, keep) {
  const off = jobs.filter((j) => !j.ok), own = jobs.filter((j) => !j.follows), line = (j) => `${j.name}: ${j.ok ? `${scheduleText(j.schedule).toLowerCase()}, often enough` : `${scheduleText(j.schedule).toLowerCase()} becomes ${scheduleText(j.better).toLowerCase()}`}`;
  const r = await ask({ title: "Change existing jobs too?", label: "Change these jobs", intro: off.length ? `${plural(off.length, "job")} ${off.length === 1 ? "does" : "do"} not run often enough for the RPO.` : own.length ? `${plural(own.length, "job")} ${own.length === 1 ? "has its own numbers" : "have their own numbers"} for how long backups are kept, so the general default does not reach ${own.length === 1 ? "it" : "them"} yet.` : "Every job runs often enough. You can still give them the other defaults.", fields: [
    { k: "jobs", label: "Jobs", type: "many", options: jobs.map((j) => [j.id, line(j)]), value: (off.length ? off : own.length ? own : jobs).map((j) => j.id) },
    { k: "g1", group: "What to change" }, { k: "schedule", label: "The schedule, where a job runs too rarely", type: "check", value: true },
    { k: "keep", label: "How long backups are kept and locked", type: "check", value: keep || (!off.length && own.length > 0), hint: "From then on these jobs follow the general default. If that is shorter than now, older backups go after the next run." }, { k: "rest", label: "Application-aware processing and retries", type: "check" }],
  submit: (v) => { const parts = ["schedule", "keep", "rest"].filter((k) => v[k]); if (!v.jobs.length || !parts.length) throw new Error("Choose at least one job and one thing to change"); return post("/api/goals/apply", { jobs: v.jobs, parts }); } });
  if (r) { toast(r.changed.length ? `Changed: ${r.changed.join(", ")}` : "Nothing had to change"); go("goals"); }
}
VIEWS.goals = async () => {
  const [g, vcs] = await Promise.all([get("/api/goals"), get("/api/vcenters")]), admin = can("admin");
  const st = vcs.length ? await get("/api/goals/status").catch((e) => ({ error: e.message, vms: [], jobs: [], speeds: {} })) : { vms: [], jobs: [], speeds: {} };
  const inJobs = st.vms.filter((v) => v.covered), okP = inJobs.filter((v) => v.rpo_ok).length, okT = inJobs.filter((v) => v.rto_ok).length, off = st.jobs.filter((j) => j.enabled && !j.ok), all = inJobs.length;
  const score = (n) => all ? mark(n === all ? "good" : "warn", `${n} of ${all}`) : "No VMs yet";
  const rank = (v) => !v.covered ? 2 : v.rpo_ok && v.rto_ok ? 1 : 0;
  const behind = (v, cls, text) => btn(mark(cls, text), () => vmDetail(v.key, v.name), "plain");
  const HOW = { start: "By starting it from the backup", replica: "By starting its replica" };
  const row = (v) => h("tr", null, td(h("b", null, v.name), v.size > 0 && h("div.small.quiet", null, `${fmt(v.size)} in use`)),
    ...(v.covered ? [td(behind(v, v.rpo_ok ? "good" : "bad", v.last ? `${took(Date.now() / 1000 - v.last)} old` : "No backup yet"), h("div.small.quiet", null, `Goal: ${hoursText(v.rpo_hours)}`), v.too_rare && h("div.small.warn", null, v.gap ? `Its job runs only every ${hoursText(v.gap)}` : "Its job has no schedule")),
      td(v.seconds == null ? behind(v, "warn", v.last ? "Files only" : "No backup yet") : behind(v, v.rto_ok ? "good" : "bad", `About ${span(v.seconds)}`), h("div.small.quiet", null, `Goal: ${minutesText(v.rto_minutes)}`)), td(HOW[v.how] || "", v.full && h("div.small.quiet", null, `A full restore takes about ${span(v.full)}`))]
      : [h("td", { colspan: 3 }, behind(v, "bad", "Not in any job"))]));
  const own = st.jobs.filter((j) => !j.follows), copies = st.copies || [], apart = copies.filter((c) => !c.follows), more = sparse(g.retention).map(([k, l, u]) => `${l.toLowerCase()} ${plural(g.retention[k], u.slice(0, -1))}`).join(", then ");
  return [top("RPO and RTO", "How much work you can afford to lose, and how soon a VM must be back. Here you also set how long backups are kept, and what else new jobs start with.", admin && btn(g.set ? "Change" : "Choose your goals", () => editGoals(g), "main")),
    !g.set && h("div.note", null, h("b", null, "Not chosen yet. "), "Below is what counts until you do. A VM is overdue only after two days without a backup."), st.error && h("div.note.bad", null, st.error),
    h("dl.facts.six", null, fact("RPO: work that may be lost", hoursText(g.rpo_hours), "The newest backup may be this old"), fact("VMs within the RPO", score(okP), st.vms.length > all && `${plural(st.vms.length - all, "more VM")} in no job`, () => misses("VMs with a backup that is too old", st.vms.filter((v) => !v.covered || !v.rpo_ok), (v) => !v.covered ? "In no job" : v.last ? `${took(Date.now() / 1000 - v.last)} old, goal ${hoursText(v.rpo_hours)}` : "No backup yet")), fact("RTO: time to be back", minutesText(g.rto_minutes), "From the decision to a running VM"), fact("VMs within the RTO", score(okT), "Estimated", () => misses("VMs that would take too long to get back", inJobs.filter((v) => !v.rto_ok), (v) => v.seconds == null ? v.last ? "Only files are backed up" : "No backup yet" : `About ${span(v.seconds)}, goal ${minutesText(v.rto_minutes)}`)),
      fact("Backups are kept here for", g.retention.days ? plural(g.retention.days, "day") : `The newest ${g.retention.last}`, more && [more && `Then ${more}. `, own.length > 0 && h("span.warn", null, `${own.map((j) => j.name).join(", ")} ${own.length === 1 ? "has its own numbers" : "have their own numbers"}`)]),
      fact("On the remote copy for", plural(g.remote_days, "day"), !copies.length ? "No remote copy is set up yet" : apart.length ? h("span.warn", null, apart.map((c) => `${c.name} has its own: ${plural(c.keep, "day")}`).join(". ")) : `Used by ${copies.map((c) => c.name).join(", ")}`)),
    off.length > 0 && h("div.note", null, h("b", null, `${off.map((j) => j.name).join(", ")} ${off.length === 1 ? "does" : "do"} not run often enough. `), `The RPO is ${[...new Set(off.map((j) => hoursText(j.rpo_hours)))].join(" or ")}. `, admin && btn("Change these jobs", () => fitJobs(st.jobs), "link")),
    st.jobs.filter((j) => j.enabled && j.slow).map((j) => h("div.note", null, h("b", null, `${j.name} takes longer than its RPO. `), `The last run took ${took(j.took)}. Split it into several jobs, or let it work on more VMs at once.`)),
    h("h2", null, "Virtual machines"), table(["Virtual machine", "Newest backup", "Back within", "How"], [...st.vms].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name)).map(row), vcs.length ? "No VMs found." : "Connect a vCenter first, under Settings."),
    st.vms.length > 0 && h("p.small.quiet", null, `${st.speeds.start_measured ? `Starting from a backup took ${took(st.speeds.start)} here on average` : "Starting from a backup is assumed to take a minute, until it was done here once"}, and two minutes are added for the operating system. ${st.speeds.rate ? `Full restores are worked out from the ${fmt(st.speeds.rate)}/s of your last ${st.speeds.rate_from}.` : ""} Only a test shows the real time.`),
    st.jobs.length > 0 && [h("h2.next", null, "Jobs"), table(["Job", "Runs", "Enough for the RPO", ""], st.jobs.map((j) => h("tr", null, td(btn(h("b", null, j.name), () => jobDetail(j.id), "plain"), j.own && h("div.small.quiet", null, "Has its own goal")), td(scheduleText(j.schedule)), td(!j.enabled ? h("span.quiet", null, "Paused") : mark(j.ok ? "good" : "bad", j.ok ? `Yes, ${hoursText(j.rpo_hours)}` : `No, ${hoursText(j.rpo_hours)} needed`)), h("td.act", null, admin && btn("Edit job", async () => editJob((await get("/api/jobs")).find((x) => x.id === j.id)))))), ""), admin && h("p.row", null, btn("Give existing jobs these defaults", () => fitJobs(st.jobs)))],
    h("h2.next", null, "What a new job starts with"), table(["Setting", "Value"], [["Schedule", scheduleText(planFor(g.rpo_hours, g.time))], ["Backups kept here", keepText(g.retention).replace(/^./, (c) => c.toUpperCase())], ["Backups kept on the remote copy", plural(g.remote_days, "day")], ["Locked for", g.immutable_days ? plural(g.immutable_days, "day") : "Not locked"], ["Everything read again", g.full_every_days ? `Every ${plural(g.full_every_days, "day")}` : "Never"], ["Application-aware processing", { prefer: "Used, with a warning if it fails", require: "Required", off: "Off" }[g.guest_mode]], ["If a VM fails", g.retries ? `Tried ${plural(g.retries, "more time")}, ${g.retry_minutes} min apart` : "Not tried again"], ["Boot test", g.boot_test ? "On" : "Off"], ["Replica", g.replica ? "On" : "Off"]].map(([a, b]) => h("tr", null, td(a), td(b))), "")];
};

// ---------------------------------------------------------------- activity
const KIND = { backup: "Backup", restore: "Restore", files: "File restore", verify: "Check", maintenance: "Clean-up", offsite: "Offsite copy", move: "Move to storage", instant: "Run from backup", "boot test": "Boot test", replica: "Replica" };
const kindOf = (k) => KIND[k] || k[0].toUpperCase() + k.slice(1);
const SPANS = [[0, "Any time"], [1, "Last 24 hours"], [7, "Last 7 days"], [30, "Last 30 days"]];
let sift = { text: "", kind: "", status: "", days: 0, who: "" }, shown = 200;
const runTime = (r) => (r.ended || Date.now() / 1000) - r.started;
VIEWS.activity = async () => {
  const runs = await get(`/api/runs?limit=${shown}`);
  if (runs.some((r) => ["running", "queued"].includes(r.status))) again(3000);
  const body = h("tbody"), count = h("p.quiet.small", { role: "status" }), facts = h("dl.facts");
  const speed = (r) => r.stats.read && runTime(r) > 0 ? `${fmt(r.stats.read / Math.max(1, runTime(r)))}/s` : "";
  const row = (r) => {
    const items = r.stats.items || [], bad = items.filter((i) => i.status === "failed").length, why = r.error || items.find((i) => i.error)?.error, live = r.status === "running", s = r.stats;
    return h("tr.pick", { tabindex: "0", onclick: () => watchRun(r.id), onkeydown: (e) => e.key === "Enter" && watchRun(r.id) },
      td(h("b", null, r.title), h("div.small.quiet", null, `${kindOf(r.kind)}, ${r.user === "scheduler" ? "on schedule" : `by ${r.user}`}`)),
      td(state(doing(r)), why && r.status !== "success" && h("div.small.quiet.why", { title: why }, why), live && mini(s), h("div.row.tight", null, runButtons(r, () => go("activity")))),
      td(items.length ? [items.length === 1 ? items[0].name : plural(items.length, "VM"), bad > 0 && items.length > 1 && h("div.small.bad", null, `${bad} failed`)] : ""), td(when(r.started), h("div.small.quiet", null, ago(r.started))), td(r.status === "queued" ? "" : took(runTime(r))),
      td(s.read ? fmt(s.read) : "", speed(r) && h("div.small.quiet", null, speed(r))), td(s.stored ? fmt(s.stored) : "", s.stored > 0 && s.read > s.stored && h("div.small.quiet", null, `${Math.round(100 * (1 - s.stored / s.read))}% saved`)), td(r.repo || ""));
  };
  const draw = () => {
    const now = Date.now() / 1000, want = sift.text.toLowerCase().split(/\s+/).filter(Boolean);
    const hits = runs.filter((r) => (!sift.kind || r.kind === sift.kind) && (!sift.status || (sift.status === "bad" ? ["failed", "warning"].includes(r.status) : r.status === sift.status)) && (!sift.days || now - r.started < sift.days * 86400) && (!sift.who || (r.user === "scheduler") === (sift.who === "auto"))
      && (!want.length || (() => { const all = `${r.title} ${kindOf(r.kind)} ${r.user} ${r.repo} ${r.error || ""} ${(r.stats.items || []).map((i) => `${i.name} ${i.error || ""}`).join(" ")}`.toLowerCase(); return want.every((w) => all.includes(w)); })()));
    body.replaceChildren(...(hits.length ? hits.map(row) : [h("tr", null, h("td", { colspan: 8 }, runs.length ? "No activity matches these filters." : "Nothing has run yet."))]));
    const done = hits.filter((r) => r.ended), ok = done.filter((r) => r.status === "success").length, sum = (k) => hits.reduce((a, r) => a + (r.stats[k] || 0), 0), read = sum("read"), stored = sum("stored");
    facts.replaceChildren(fact("Runs", String(hits.length), hits.length < runs.length ? `of ${runs.length}` : ""), fact("Succeeded", done.length ? `${Math.round(100 * ok / done.length)}%` : "None yet", done.length - ok > 0 ? `${done.length - ok} did not` : "", done.length - ok > 0 ? () => { sift.status = "bad"; return go("activity"); } : null), fact("Read", fmt(read)), fact("New data stored", fmt(stored), read > stored && stored > 0 ? `${Math.round(100 * (1 - stored / read))}% saved` : ""));
    count.textContent = hits.length && runs.length >= shown ? `Looking at the last ${shown} runs.` : "";
    clear.hidden = !(sift.text || sift.kind || sift.status || sift.days || sift.who);
  };
  const pick = (k, label, options) => { const e = h("select", { "aria-label": label, onchange: () => { sift[k] = options[e.selectedIndex][0]; draw(); } }, options.map(([, t]) => h("option", null, t))); e.selectedIndex = Math.max(0, options.findIndex(([v]) => v === sift[k])); return e; };
  const find = h("input", { type: "search", placeholder: "Find a job, VM or error", "aria-label": "Find a job, VM or error", oninput: (e) => { sift.text = e.target.value; draw(); } }); find.value = sift.text;
  const clear = btn("Clear filters", () => { sift = { text: "", kind: "", status: "", days: 0, who: "" }; return go("activity"); }, "link");
  const kinds = [...new Set(runs.map((r) => r.kind))].sort();
  draw();
  return [top("Activity"), facts, h("div.sift", null, find, pick("kind", "Kind", [["", "Every kind"], ...kinds.map((k) => [k, kindOf(k)])]), pick("status", "Result", [["", "Any result"], ["bad", "Problems only"], ["failed", "Failed"], ["success", "Succeeded"], ["running", "Running"], ["cancelled", "Cancelled"]]), pick("days", "Period", SPANS), pick("who", "Started by", [["", "By anyone"], ["auto", "On schedule"], ["hand", "By a person"]]), clear),
    h("div.sheet", null, h("table", null, h("thead", null, h("tr", null, ["What", "Result", "VMs", "Started", "Took", "Read", "New data", "Repository"].map((x) => h("th", { scope: "col" }, x)))), body)),
    h("div.row", null, count, runs.length >= shown && shown < 5000 && btn("Show older", () => { shown = Math.min(5000, shown * 5); return go("activity"); }))];
};
const took = (s) => s < 90 ? `${Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`;
// Speed and time left. Early on, and while a snapshot is made, there is nothing honest to say yet.
const span = (x) => { const m = x / 60; return x < 60 ? "less than a minute" : m < 90 ? `${Math.round(m)} min` : `${(m / 60).toFixed(1)} h`; };
const percent = (d) => d.percent != null ? d.percent : d.total > 0 ? Math.min(100, 100 * (d.done || 0) / d.total) : null;
const at = (t) => clock(t - Date.now() / 1000);
const clock = (secs) => new Date(Date.now() + secs * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
function meter(p, label = "Progress") {
  if (p == null) return h("div.bar.busy", { role: "progressbar", "aria-label": label }, h("i"));
  const i = h("i"); i.style.width = `${p}%`;
  return h("div.meter", { role: "progressbar", "aria-valuemin": 0, "aria-valuemax": 100, "aria-valuenow": Math.round(p), "aria-label": label }, i);
}
// For a table: a small bar with the essentials under it.
// Terabytes with two decimals, or a long copy seems to stand still.
const amount = (n) => n >= 1e12 && n < 1e14 ? `${(n / 1e12).toFixed(2)} TB` : fmt(n);
function mini(d) {
  const p = percent(d); if (p == null && !d.done) return d.now ? h("div.small.quiet", null, d.now) : null;
  const known = p != null && d.done > 0 && d.total > 100; // a small total counts things, not bytes
  return h("div.mini", null, meter(p), known && h("div.small", null, d.more ? `${amount(d.done)} done so far` : `${amount(d.done)} done, ${amount(Math.max(0, d.total - d.done))} to go`), h("div.small.quiet", null, [p == null ? `${fmt(d.done)} so far` : `${Math.round(p)}%`, d.vms > 1 && `VM ${Math.min(d.vms, Math.max(1, d.items.length))} of ${d.vms}`, d.paused && !d.stopping && `continues by itself around ${at(d.paused.until)}`, d.speed != null && `${fmt(d.speed)}/s`, d.left != null && !(d.more && d.vms > 1) && `${d.left < 60 ? "" : "about "}${span(d.left)} left`].filter(Boolean).join(", ")));
}
// For a window about one run: everything that is known.
function gauge(r) {
  const s = r.stats, p = percent(s), items = s.items || [], over = items.filter((i) => i.status !== "running").length, bytes = s.total > 100 || !s.total;
  const facts = [
    p != null && ["Done", `${p < 10 ? p.toFixed(1) : Math.round(p)}%`, bytes && (s.more ? `${amount(s.done)} so far` : [`${amount(s.done)} of ${amount(s.total)}`, h("br"), `${amount(Math.max(0, s.total - s.done))} to go`])], p == null && s.done > 0 && ["Done", fmt(s.done), "so far"],
    s.speed != null && ["Speed", `${fmt(s.speed)}/s`, s.limit > 0 ? `${s.over ? "Override, held" : "Held"} to ${s.limit} Mbit/s` : s.over && s.held > 0 ? `Override, instead of ${s.held} Mbit/s` : s.elapsed > 30 && (s.work || 0) + s.done > 0 && `${fmt(((s.work || 0) + s.done) / s.elapsed)}/s on average`],
    s.left != null ? ["Time left", span(s.left), `Ready around ${clock(s.left)}${s.more ? ", for what has started so far" : ""}`] : p != null && !s.paused && !s.stopping && ["Time left", "Working it out", "Known after a few seconds"],
    s.elapsed != null && ["Running for", took(s.elapsed), s.step ? `Step ${s.step} of ${s.of}` : null],
    r.kind === "backup" && s.stored > 0 && ["Newly stored", fmt(s.stored), s.read > s.stored && `${Math.round(100 * (1 - s.stored / s.read))}% saved`],
    (s.vms || items.length) > 1 && ["Machines", `${over} of ${s.vms || items.length}`, "finished"], s.written > 0 && ["Written", fmt(s.written), "The rest was the same already"]].filter(Boolean);
  const hold = s.stopping ? r.kind === "backup" ? "Cancelling. It stops after the current step and removes the snapshot." : "Cancelling. It stops after the current step." : s.paused ? `Paused by ${s.paused.by}. It continues by itself around ${at(s.paused.until)}${{ backup: ", because the snapshot of the VM grows while it waits", maintenance: ", because backups wait until it is done" }[r.kind] || ""}.` : s.now;
  return h("div.gauge", null, hold && h("p", { role: "status" }, hold), meter(p), h("dl", null, facts.map(([a, b, c]) => h("div", null, h("dt", null, a), h("dd", null, b, c && h("div.small.quiet", null, c))))));
}
// What a message means and what helps, for the ones that come up most.
const ADVICE = [
  [/VMware Tools is not running/i, "Install or start VMware Tools in these VMs; on Linux that is the package open-vm-tools. The backup is complete, but as if the power had failed: fine for most systems, while a database may need to repair itself after a restore."],
  [/application-aware snapshot failed/i, "The guest could not pause its writes. The backup is complete, but as if the power had failed. In Windows, vssadmin list writers shows which writer has a problem. If a VM does not need this, turn it off in the job, under Databases and scripts."],
  [/script (exited|failed)/i, "The backup itself is fine. Look at the script in the job, under Databases and scripts."],
  [/boot test failed/i, "The backup was made, but the VM did not come up from it in time. Start it from the backup under Recovery and look at its console."],
  [/not found in vCenter/i, "The VM was deleted, or is in another vCenter now. Take it out of the job."],
  [/unusual change|possible ransomware|files are gone/i, "Look at this VM before you trust its newest backup. No older restore point of it was deleted this time."],
  [/does not answer|not available|not connected/i, "The storage was not there. See Repositories. Jobs wait for a NAS that is off, for the time set under Settings, General."],
  [/no space|not enough (free )?space|disk is full/i, "Make room, or keep backups for fewer days. See Repositories for how full each one is."],
];
const advice = (text) => ADVICE.find(([re]) => re.test(text))?.[1];
// The problems of a run, each once, with the VMs that have it.
function troubles(r, only) {
  const by = new Map();
  for (const i of r.stats.items || []) for (const t of i.error ? i.error.split(/; (?!this backup is)/) : []) { const k = t.trim(); if (k) by.set(k, [...(by.get(k) || []), i]); }
  if (!by.size && r.status === "failed" && r.error) by.set(r.error, []);
  if (!by.size) return [];
  return [h("div.sum", null, h("p", null, h("b", null, r.status === "failed" ? "Why it failed" : "What to look at")), h("ul", null, [...by].sort((a, b) => b[1].length - a[1].length).map(([text, who]) => h("li", null,
    h(who.some((i) => i.status === "failed") || !who.length ? "span.bad" : "span.warn", null, text.replace(/^./, (c) => c.toUpperCase())), advice(text) && h("div.small", null, advice(text)),
    who.length > 0 && h("div.small.quiet", null, who.slice(0, 12).map((i, n) => [n ? ", " : "", only ? btn(i.name, () => only(i.name), "link") : i.name]), who.length > 12 && ` and ${who.length - 12} more`)))))];
}
async function watchRun(id) {
  $("dialog")?.close();
  const body = h("div"), log = h("div.log", { tabindex: "0", "aria-label": "Log" });
  // The log only grows, so each look asks for what is new. What somebody searched or scrolled to stays as it is.
  const find = h("input", { type: "search", placeholder: "Find in the log, such as a VM's name", "aria-label": "Find in the log" }), level = h("select", { "aria-label": "How much to show" }, [["all", "Everything"], ["steps", "Main steps"], ["bad", "Only problems"]].map(([v, t]) => h("option", { value: v }, t)));
  const fits = (el) => { const l = el.dataset.l; el.hidden = !((level.value === "all" || (level.value === "steps" ? l !== "detail" : l === "warning" || l === "error")) && el.dataset.t.includes(find.value.trim().toLowerCase())); };
  const refit = () => { for (const el of log.children) fits(el); none.hidden = [...log.children].some((el) => !el.hidden); }, none = h("p.small.quiet", { hidden: true }, "Nothing in the log fits.");
  find.addEventListener("input", refit); level.addEventListener("change", refit);
  const logs = h("div", { hidden: true }, h("div.row.logbar", null, h("h3", null, "Log"), find, level, h("a", { href: `/api/runs/${id}/log`, download: "" }, "Download")), none, log);
  // One VM's lines in the log, for whoever clicks on that VM above it.
  const only = (name) => { find.value = find.value === name ? "" : name; level.value = "all"; refit(); logs.scrollIntoView({ block: "start", behavior: "smooth" }); };
  const d = show("Activity", h("div", null, body, logs)), foot = h("div.row");
  $("footer", d).prepend(foot);
  let last = 0;
  while (d.isConnected) {
    const r = await get(`/api/runs/${id}?after=${last}`), live = ["running", "queued"].includes(r.status), moved = (r.stats.work || 0) + (r.stats.done || 0);
    $("h2", d).textContent = r.title;
    const low = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
    for (const l of r.log) { last = l.n; const el = h("div", { "data-l": l.level, "data-t": l.msg.toLowerCase() }, h("span.quiet", null, new Date(l.ts * 1000).toLocaleTimeString()), h(`span${{ error: ".bad", warning: ".warn", detail: ".quiet" }[l.level] || ""}`, null, l.msg)); fits(el); log.append(el); }
    if (r.log.length) { logs.hidden = false; refit(); if (low) log.scrollTop = log.scrollHeight; }
    body.replaceChildren(h("p", null, state(doing(r)), r.error ? `: ${r.error}` : ""), ...(r.status === "running" ? [gauge(r)] : r.status === "queued" ? [h("p.quiet", null, "It starts when a running one has finished.")] : []),
      ...(!live && r.ended && moved > 1e8 ? [h("p.small.quiet", null, `${fmt(moved)} in ${took(r.ended - r.started)}, ${fmt(moved / Math.max(1, r.ended - r.started))}/s on average`)] : []),
      h("p.small.quiet", null, [kindOf(r.kind), r.user === "scheduler" ? "on schedule" : `by ${r.user}`, `started ${when(r.started)}`, r.ended && `took ${took(r.ended - r.started)}`, r.stats.repo && `to ${r.stats.repo}`].filter(Boolean).join(", ")),
      ...(r.stats.route ? [h("dl.route", null, [["What", r.stats.route.what], ["From", r.stats.route.from], ["To", r.stats.route.to]].map(([a, b]) => h("div", null, h("dt", null, a), h("dd", null, b))))] : []),
      ...(live ? [] : troubles(r, only)),
      ...(r.stats.items?.length ? [table(["VM", "Result", "Took", "Read", "New data"], r.stats.items.map((i) => h("tr", null, td(btn(h("b.whole", null, i.name), () => only(i.name), "plain"), i.size > 0 && h("div.small.quiet", null, fmt(i.size))), td(btn(state(i.status), () => only(i.name), "plain"), i.status === "running" && [mini(i), i.now && percent(i) != null && h("div.small.quiet", null, i.now)], i.error ? h("div.small", null, i.error) : i.consistency && h("div.small.quiet", null, `${CONSISTENT[i.consistency]}, ${i.incremental ? "changed blocks only" : "everything read"}`)), td(i.seconds ? took(i.seconds) : ""), td(i.read != null ? fmt(i.read) : ""), td(i.stored != null ? fmt(i.stored) : ""))), "")] : []));
    foot.replaceChildren(...[live && runButtons(r, () => {}), !live && r.stats.next && btn("Show the move to storage", async () => watchRun(r.stats.next), "main"), r.download && h("a", { href: `/api/runs/${id}/download`, download: "" }, "Download the files")].flat().filter(Boolean));
    if (!live) break;
    await new Promise((x) => setTimeout(x, 1200));
  }
  if (["jobs", "activity", "live"].includes(page)) go(page);
}

// ---------------------------------------------------------------- recovery: running from backup, and replicas
VIEWS.live = async () => {
  // Without vCenter you can still get files out, so its list of VMs may be missing here.
  const [run, reps, points, vms, repos, runs] = await Promise.all([get("/api/instant"), get("/api/replicas"), get("/api/points"), get("/api/vms").catch(() => null), get("/api/repos"), get("/api/runs?limit=60")]);
  if (run.some((x) => x.state !== "running")) again(3000); else if (run.length || runs.some((r) => ["running", "queued"].includes(r.status))) again(8000);
  const away = repos.filter((r) => r.error), latest = runs.find((r) => r.kind === "backup");
  const rows = [...Map.groupBy(points, (p) => p.vm_key)].map(([key, pts]) => { const vm = vms?.find((v) => v.key === key) || null; return { key, pts, vm, name: vm?.name || pts[0].vm_name, good: pts.find((p) => p.kind !== "damaged") }; }).sort((a, b) => a.name.localeCompare(b.name));
  const body = h("tbody", null, rows.map((r) => h("tr.pick", { tabindex: "0", "data-n": r.name.toLowerCase(), onclick: () => go("point", r.key, r.vm), onkeydown: (e) => e.key === "Enter" && e.target === e.currentTarget && go("point", r.key, r.vm) },
    td(h("b", null, r.name), h("div.small.quiet", null, r.key.startsWith("agent-") ? "Guest agent" : !vms ? "" : r.vm ? r.vm.guest : "No longer in vCenter")), td(when(r.pts[0].created), h("div.small.quiet", null, CONSISTENT[r.pts[0].consistency])), td(plural(r.pts.length, "restore point")), td([...new Set(r.pts.map((p) => p.repo_name))].join(", ")),
    h("td.act", null, can("restore") && r.good && [btn("Restore", () => restoreMenu(r.good, pointRef(r.good), r.vm), "main"), " ", btn("Files", () => openFiles(r.good, pointRef(r.good)))], " ", btn("Choose a date", () => go("point", r.key, r.vm))))));
  const why = latest?.status === "running" || latest?.status === "queued" ? ["The first backup is still running. Its VMs appear here when it finishes. ", btn("Show progress", async () => watchRun(latest.id), "link")]
    : latest?.status === "failed" || latest?.status === "cancelled" ? ["No backup has finished yet, so there is nothing to restore. ", btn(`Why ${latest.title} ${latest.status === "failed" ? "failed" : "stopped"}`, async () => watchRun(latest.id), "link")] : ["No backups yet. Run a job to create the first ones. ", btn("Go to Jobs", () => go("jobs"), "link")];
  return [top("Recovery", "Get back a VM, a disk or a single file.", rows.length > 8 && h("input", { type: "search", placeholder: "Find a VM", "aria-label": "Find a VM", oninput: (e) => { for (const r of body.children) r.hidden = !r.dataset.n.includes(e.target.value.toLowerCase()); } })),
    away.length > 0 && h("div.note.bad", null, h("b", null, "This list may be incomplete. "), away.map((r) => `${r.name}: ${r.error}`).join(" ")),
    !vms && h("div.note", null, "vCenter does not answer. You can still take files out of a backup. Restoring a whole VM needs a vCenter."),
    h("h2", null, "Restore from a backup"), h("p.quiet", null, "Files opens the newest backup to look inside. Restore uses it too. To go further back, choose a date."),
    rows.length ? h("div.sheet", null, h("table", null, h("thead", null, h("tr", null, ["Virtual machine", "Newest backup", "Kept", "Stored in", ""].map((x) => h("th", { scope: "col" }, x)))), body)) : !away.length && h("div.sheet.pad", null, h("p", null, why)),
    h("h2", null, "Running from a backup"), h("p.quiet", null, "To start one, choose Restore above, then Start it now from the backup. What it writes is kept on this server until it is moved to storage. The backup itself never changes."),
    table(["Virtual machine", "From", "State", "Started", ""], run.map((s) => h("tr", null, td(h("b", null, s.vm_name)), td(s.source), td(s.state === "running" ? ["Running", h("div.small.quiet", null, "Needs this server until you move it")] : s.state === "moving" ? ["Moving to storage", mini(runs.find((x) => x.id === s.run)?.stats || {})] : "Starting"), td(ago(s.started)), h("td.act", null, s.state === "moving" && s.run && [btn("Show progress", async () => watchRun(s.run)), " ", runButtons(runs.find((x) => x.id === s.run) || { stats: {} }, () => go("live")), " "], can("restore") && s.state === "running" && [btn("Move to storage", async () => {
      const t = await get(`/api/vcenters/${s.vcenter}/targets`); const r = await ask({ title: `Move ${s.vm_name} to permanent storage`, intro: "It keeps running while its disks are copied.", label: "Move VM", fields: [{ k: "datastore", label: "Datastore", type: "select", options: opt(real(t.datastores)), hint: s.need ? `It needs about ${fmt(s.need)}.` : null }, { k: "thin", label: "Thin-provision the disks", type: "check", value: true }], submit: (v) => post(`/api/instant/${s.name}/finalize`, v) }); if (r) watchRun(r.run); }, "main"), " ",
    btn("Discard", async () => { const r = await ask({ title: `Discard ${s.vm_name}?`, intro: "The temporary VM is deleted, with everything written since it started. The backup is not affected.", label: "Discard VM", danger: true, proof: true, submit: (v) => post(`/api/instant/${s.name}/discard`, v) }); if (r) watchRun(r.run); }, "danger")]))), "Nothing is running from a backup."),
    h("h2", null, "Replicas"), h("p.quiet", null, "Updated after each run of a job that keeps one."), table(["Replica", "Copy of", "Up to date as of", ""], reps.map((r) => h("tr", null, td(h("b", null, r.name)), td(r.source || ""), td(r.synced ? when(r.synced) : "First copy not finished"), h("td.act", null, can("restore") && r.synced && btn("Start replica", async () => {
      const x = await ask({ title: `Start ${r.name}?`, intro: "Do this when the original has failed. Replication pauses while the replica is powered on.", label: "Start replica", danger: true, proof: true, fields: [unplugged(false, "To try the replica while the original is running.")], submit: ({ unplugged: off, ...v }) => post(`/api/replicas/failover?key=${encodeURIComponent(r.key)}&connect=${!off}`, v) }); if (x) watchRun(x.run); })))), "No replicas yet. Turn one on under Extra protection in a job.")];
};

// ---------------------------------------------------------------- guest agents
VIEWS.agents = async () => {
  const [list, repos, pts] = await Promise.all([get("/api/agents"), get("/api/repos"), get("/api/points")]);
  return [top("Guest agents", "For what snapshots cannot capture: physical RDMs, independent disks and physical machines. Everything else needs no agent.", can("admin") && btn("Add agent", () => editAgent(null, repos), "main")),
    table(["Machine", "Volumes", "Last seen", "Newest backup", "Next run", ""], list.map((a) => { const p = pts.filter((x) => x.vm_key === `agent-${a.id}`); return h("tr", null, td(btn(h("b", null, a.name), () => vmDetail(`agent-${a.id}`, a.name), "plain"), h("div.small.quiet", null, a.info.os || "Not enrolled yet")), td(a.volumes.length ? a.volumes.map((v) => a.info.volumes?.find((x) => x.id === v)?.name || v).join(", ") : h("span.warn", null, "None chosen")), td(ago(a.seen)), td(p.length ? btn(ago(p[0].created), () => go("point", `agent-${a.id}`, null), "link") : "None"), td(a.next_run ? when(a.next_run) : "None"),
      h("td.act", null, can("run") && a.volumes.length > 0 && btn("Back up now", async () => { await post(`/api/agents/${a.id}/run`); toast("The agent will start within a minute"); }), " ", can("admin") && btn("Edit", () => editAgent(a, repos)), " ", can("admin") && btn("Remove", async () => { await ask({ title: `Remove ${a.name}?`, intro: "Its token stops working. Its restore points stay.", label: "Remove agent", danger: true, proof: true, submit: (v) => post(`/api/agents/${a.id}/delete`, v) }); go("agents"); }))); }), "No agents. Most VMs do not need one.")];
};
async function editAgent(a, repos) {
  if (!repos.length) { go("repos"); throw new Error("Add a repository first. That is the folder where backups are stored."); }
  const s = a?.schedule || { type: "daily", time: "02:23", days: [] }, aim = await get("/api/goals"), own = (v) => v.keep_by === "own", mine = inDays(a && !a.retention?.follow ? a.retention || { last: 14 } : aim.retention, perDay({ s_type: s.type, s_hours: s.hours, s_days: s.days }));
  const r = await ask({ title: a ? `Edit ${a.name}` : "Add a guest agent", label: a ? "Save agent" : "Add agent", values: a, fields: [{ k: "name", label: "Machine name" }, { k: "repo", label: "Repository", type: "select", options: repos.map((x) => [x.id, x.name]) }, ...(a ? [{ k: "volumes", label: "Volumes", type: "many", options: (a.info.volumes || []).map((v) => [v.id, `${v.name}, ${v.fs}, ${fmt(v.size)}`]), hint: "The list comes from the machine once it is enrolled." }] : []),
    { k: "s_type", label: "Schedule", type: "select", options: [["daily", "At a set time"], ["interval", "Every few hours"], ["manual", "Only when started"]], value: s.type }, { k: "s_time", label: "Start time", type: "time", value: s.time, show: (v) => v.s_type === "daily" }, { k: "s_hours", label: "Hours between runs", type: "number", min: 1, value: s.hours || 6, show: (v) => v.s_type === "interval" }, keepChoice(a && !a.retention?.follow), ...keepFields(mine, own), keepLive(aim, perDay), lockField(7), { k: "g1", group: "More settings, which rarely need a change", fold: true, show: own }, keepLeast(mine)],
  submit: (v) => { const b = { name: v.name, repo: v.repo, volumes: v.volumes || [], schedule: { type: v.s_type, time: v.s_time || "02:00", days: s.days || [], hours: v.s_hours || 24 }, retention: { ...keepOf(v), follow: v.keep_by === "general" }, immutable_days: v.immutable_days }; return a ? api("PUT", `/api/agents/${a.id}`, b) : post("/api/agents", b); } });
  if (r?.token) show("Enrol the machine", h("p", null, "On the machine, as an administrator, run this and paste the token when asked. The token is shown only now."), h("p.code", null, `vmbackup-agent enroll -server ${location.origin} -fingerprint ${r.fingerprint}`), h("p", null, "Token: ", h("code", null, r.token)), h("p", null, "Then come back here and choose its volumes."));
  if (r) go("agents");
}

// ---------------------------------------------------------------- repositories
// How the offsite copy is doing, in a few words.
const offsiteState = (o) => !o.enabled ? mark("warn", "None") : o.link && o.link.state !== "ready" ? mark(...LINK[o.link.state]) : o.last && !o.last.ended ? "Copying now" : o.last?.status === "failed" ? mark("bad", "Failed") : o.done ? mark("good", ago(o.done)) : "Not run yet";
const EVERY_FAR = [["all", "Every backup"], ["day", "One a day, the first of each day"], ["week", "One a week, the first of each week"], ["month", "One a month, the first of each month"]];
const whatGoes = (o, names) => { const vms = (o.vm_keys || []).map((k) => names.get(k) || "a VM that is gone"), every = { day: "One backup a day", week: "One backup a week", month: "One backup a month" }[o.every] || "Every backup";
  return `${every}${o.vms === "only" ? `, only of ${some(vms, 6)}` : ` of every VM${o.vms === "except" ? ` except ${some(vms, 6)}` : ""}`}`; };
const whenGoes = (o) => o.when === "manual" ? "Only when somebody starts it" : `${o.when === "daily" ? `${o.days?.length && o.days.length < 7 ? o.days.map((d) => DAYS[d]).join(", ") : "Every day"} at ${o.time}${byServer()}` : "As soon as each backup job finishes"}${o.from && o.outside !== "slow" ? `, only from ${o.from} to ${o.until}${byServer()}` : ""}${o.mbit ? `, at most ${o.mbit} Mbit/s` : ""}${o.from && o.outside === "slow" ? `, and at most ${o.slow_mbit} Mbit/s from ${o.until} to ${o.from}${byServer()}` : ""}${o.line === "stop" ? ". Not over a second internet line" : o.line === "slow" ? `. At most ${o.line_mbit} Mbit/s over a second internet line` : ""}`;
const whereIs = (r) => r.share ? `${r.share.host}${r.share.kind === "nfs" ? ":" : "/"}${r.share.share}/${r.share.folder}` : r.path;
const fullness = (free, total) => { const bar = h("i"), used = 100 * (1 - free / total); bar.style.width = `${used}%`; return h("div.meter", { role: "img", "aria-label": `${Math.round(used)}% full` }, bar); };
// How private the copy is while it travels: what the connection does, and what was done to the files before.
const onTheWay = (r, o) => o.kind === "link" ? ["Encrypted by WireGuard"] : o.kind === "ssh" ? ["Encrypted by SSH"] : r.nas ? [h("span.warn", null, "Not encrypted"), h("div.small.quiet", null, "Unless the network does it, such as a VPN")] : r.protected ? ["Encrypted files", h("div.small.quiet", null, "This server encrypts them before they leave")] : [h("span.warn", null, "Readable on the way"), h("div.small.quiet", null, "The key goes along, because there is no passphrase. A VPN protects it")];
// The copy on the other NAS is a repository too, so it has a card of its own: what is there, from where it comes, and when.
function copyCard(r, names, runs) {
  const o = r.offsite, run = o.last && !o.last.ended && runs.find((x) => x.id === o.last.id), able = !r.error, over = overridden(o);
  const line = (k, ...v) => h("div", null, h("dt", null, k), h("dd", null, v));
  return h("div.sheet.pad.copy", null, h("div.top", null, h("div", null, h("h2", null, `${r.name}, copy on ${o.machine}`), h("p.quiet.small.code", null, o.to)),
      h("div.row", null, able && btn("Browse the copy", () => browse(r, true), "main"), run ? [btn("Show progress", async () => watchRun(run.id)), " ", runButtons(run, () => go("repos"))] : can("run") && able && [btn("Copy now", async () => watchRun((await post(farUrl(r, "/copy"))).run)), " ", btn("Compare both sides", async () => watchRun((await post(farUrl(r, "/check"))).run)), " ", btn("Test the speed", async () => watchRun((await post(farUrl(r, "/speed"))).run))], can("restore") && able && btn("Bring backups back", () => bringBack(r)), !run && can("run") && o.rules && limitButton(r, over && !(o.line === "stop" && o.second && !o.free_line), () => go("repos")), can("admin") && btn("Change", () => offsiteMenu(r)))),
    over && h("p.warn", null, `The speed limit is overridden: ${overrideOf(o)}.`),
    o.last?.status === "failed" && o.last.error && h("p.bad", null, o.last.error), o.link && o.link.state !== "ready" && o.link.why && h("p.warn", null, o.link.why), o.link?.expires && o.link.expires < new Date(Date.now() + 60 * 86400e3).toISOString().slice(0, 10) && h("p.warn", null, `Tailscale signs it out on ${o.link.expires}`),
    o.second && !(over && o.free_line) && h("p.warn", null, o.line === "stop" ? o.line_why : `${o.line_why.split(" Copies wait")[0]} Copies go at most ${o.line_mbit} Mbit/s until the main one is back.`),
    !run && o.waiting > 0 && o.other_line && h("p.quiet", null, `The copy stopped for the second internet line, with ${fmt(o.waiting)} to go. It carries on when the main line is back.`),
    !run && o.waiting > 0 && o.nas && h("p.quiet", null, `The copy stopped for the NAS shutdown, with ${fmt(o.waiting)} to go. It carries on when the NAS is back.`),
    !run && o.waiting > 0 && !o.nas && !o.other_line && h("p.warn", null, `The hours were too short last time: ${fmt(o.waiting)} did not make it. It follows ${o.next ? when(o.next) : "with the next copy"}. More hours or a higher speed help.`),
    run && h("div.going", null, run.stats.route && h("p", null, `${run.stats.route.what} on the way`), run.stats.paused || run.stats.stopping ? h("p", null, state(doing(run))) : null, mini(run.stats)),
    o.space && fullness(...o.space),
    h("dl.facts.in", null, fact("Free", o.space ? fmt(o.space[0]) : "Not known", o.space ? `of ${fmt(o.space[1])}` : o.kind === "ssh" ? "SSH does not tell" : "Read at the next copy"), fact("Backups use", o.holds ? fmt(o.holds.size) : "Not known", !o.holds && (o.done ? "Counted at the next copy" : "Nothing copied yet")),
      fact("Restore points", o.holds ? String(o.holds.points) : "Not known", o.holds && `of ${plural(o.holds.vms, "VM")}`), fact("Last copy", run && doing(run) !== "running" ? state(doing(run)) : offsiteState(o), o.done && when(o.done), o.last ? () => watchRun(o.last.id) : null)),
    h("dl.route", null, line("Copied from", h("b", null, r.name), h("div.small.quiet.code", null, whereIs(r))), line("Copied to", h("b", null, o.machine), h("div.small.quiet", null, routeOf(o).short)),
      line("What", whatGoes(o, names), h("div.small.quiet", null, r.protected ? "With the settings of this server, encrypted" : "Without the settings of this server, because there is no passphrase")), line("When", whenGoes(o), o.when !== "manual" && o.next && h("div.small.quiet", null, `Next: ${when(o.next)}`)),
      o.speed && line("Speed", `${(o.speed.sends / 1e6).toFixed(0)} MB/s`, h("div.small.quiet", null, `${(o.speed.sends * 8 / 1e6).toFixed(0)} Mbit/s, tried ${ago(o.speed.at)}. ${o.speed.why}`)), line("On the way", ...onTheWay(r, o)),
      line("Kept there", plural(o.keep, "day"), h("div.small.quiet", null, "And for as long as a backup is kept here"))));
}
// The backups in a repository as folders: first the VMs, then the backups of one, then the files inside.
async function browse(r, far = false) {
  const box = h("div"), side = h("div.row.where", { role: "group", "aria-label": "Where to look" }), find = h("input", { type: "search", placeholder: "Find a VM", "aria-label": "Find a VM" }), sum = h("p.quiet.small", { role: "status" });
  show(`Backups in ${r.name}`, r.offsite.enabled && side, find, sum, box);
  const lists = {}; let now = null;
  const load = async () => lists[far] ||= far ? (await get(farUrl(r, "/there"))).map((p) => ({ ...p, id: p.point, repo: r.id })) : (await get("/api/points")).filter((p) => p.repo === r.id).map((p) => ({ ...p, here: true, size: (p.disks || []).reduce((a, d) => a + (d.capacity || 0), 0) }));
  const open = (p) => h("tr.pick", { tabindex: "0", onclick: (e) => e.target.closest("button") || files(p), onkeydown: (e) => e.key === "Enter" && e.target === e.currentTarget && files(p) }, td(h("span.item", null, icon("files"), h("b", null, when(p.created))), p.consistency && h("div.small.quiet", null, CONSISTENT[p.consistency])), td(p.size ? fmt(p.size) : ""), td(far ? p.here ? "Here and there" : "Only there" : p.stored != null ? fmt(p.stored) : ""),
    h("td.act", null, can("restore") && p.kind !== "damaged" && (p.here ? [btn("Files", () => files(p)), " ", btn("Restore", closed(() => restoreMenu(p, pointRef(p), null)))] : btn("Bring it back", closed(async () => watchRun((await post(farUrl(r, "/bring"), { points: [{ vm_key: p.vm_key, point: p.id }] })).run))))));
  const files = async (p) => { if (!can("restore")) return toast("Your role cannot open backups"); if (p.kind === "damaged") return toast("This backup is damaged"); if (!p.here) return toast("This backup is only on the other NAS. Bring it back to open it."); try { await openFiles(p, pointRef(p)); } catch (e) { toast(e.message); } };
  const draw = (all) => {
    const by = Map.groupBy(all, (p) => p.vm_key), pts = now && (by.get(now) || []);
    find.hidden = !!now || by.size < 9;
    if (!now) {
      sum.textContent = all.length ? `${plural(by.size, "VM")}, ${plural(all.length, "backup")}. Open a VM to see its backups.` : far ? "Nothing has been copied yet." : "There are no backups here yet.";
      const rows = [...by].map(([k, l]) => ({ k, l, name: l[0].vm_name })).sort((a, b) => a.name.localeCompare(b.name));
      const into = (x) => { now = x.k; draw(all); $("button.back", box)?.focus(); };
      box.replaceChildren(all.length ? table(["Virtual machine", "Newest", "Oldest", "Backups"], rows.map((x) => h("tr.pick", { tabindex: "0", "data-n": x.name.toLowerCase(), onclick: () => into(x), onkeydown: (e) => e.key === "Enter" && into(x) }, td(h("span.item", null, icon("folder"), h("b", null, x.name))), td(when(Math.max(...x.l.map((p) => p.created)))), td(day(Math.min(...x.l.map((p) => p.created)))), td(String(x.l.length)))), "") : ""); sift();
    } else {
      sum.textContent = "Open a backup to see the files inside it.";
      box.replaceChildren(h("div.row", null, btn("All VMs", async () => { now = null; draw(all); }, "back"), h("h3", null, pts[0]?.vm_name)), table(["Backup of", "Size of the VM", far ? "Where" : "New data", ""], [...pts].sort((a, b) => b.created - a.created).map(open), "No backups of this VM on this side."));
    }
  };
  const sift = () => { for (const x of box.querySelectorAll("tr[data-n]")) x.hidden = !x.dataset.n.includes(find.value.trim().toLowerCase()); };
  find.addEventListener("input", sift);
  const pick = async (where) => { far = where; now = null; [...side.children].forEach((b, i) => b.setAttribute("aria-pressed", String((i === 1) === far))); sum.textContent = far ? "Looking at the other NAS..." : "Looking..."; box.replaceChildren(); try { const all = await load(); if (where === far) draw(all); } catch (e) { if (where === far) sum.textContent = e.message; } };
  side.append(h("button", { type: "button", onclick: () => pick(false) }, "This repository"), h("button", { type: "button", onclick: () => pick(true) }, `Offsite copy on ${r.offsite.machine}`));
  await pick(far);
}
VIEWS.repos = async () => {
  const repos = await get("/api/repos"), names = new Map();
  const [vms, runs] = await Promise.all([repos.some((r) => r.copies.some((o) => o.vm_keys?.length)) ? get("/api/vms").catch(() => []) : [], get("/api/runs?limit=60")]);
  if (runs.some((r) => ["running", "queued"].includes(r.status))) again(4000);
  for (const v of vms) names.set(v.key, v.name);
  return [top("Repositories", repos.length ? null : "Where backups live. Use storage that is separate from the VMs it protects.", can("admin") && repos.length > 0 && btn("NAS shutdown", () => { tab = "nas"; go("settings"); }), can("admin") && btn("Add repository", addRepo, "main")), repos.some((r) => r.copies.length) && clockNote(),
    repos.map((r) => { return [h("div.sheet.pad", null, h("div.top", null, h("div", null, h("h2", null, r.name), h("p.quiet.small.code", null, whereIs(r))), h("div.row", null, !r.error && btn("Browse backups", () => browse({ ...r, offsite: r.copies[0] || {} }), "main"), can("run") && !r.error && btn("Verify newest backups", async () => watchRun((await post(`/api/repos/${r.id}/verify`)).run)), can("admin") && !r.error && btn("Clean up now", async () => watchRun((await post(`/api/repos/${r.id}/maintain`)).run)), r.share && !r.share.connected && can("run") && btn("Try now", async () => { await post(`/api/repos/${r.id}/reconnect`); go("repos"); }), r.share && can("admin") && btn("NAS settings", () => editShare(r)), !r.error && can("admin") && !r.copies.length && btn("Set up offsite copy", () => offsite(r)), can("admin") && !r.error && btn("Compression", () => whoShrinks(r)), can("admin") && btn("Remove", async () => { await ask({ title: `Remove ${r.name} from this server?`, intro: "The backup files stay where they are. You can add the folder again with its passphrase.", label: "Remove repository", danger: true, proof: true, submit: (v) => post(`/api/repos/${r.id}/delete`, v) }); go("repos"); }))),
      runs.filter((x) => x.status === "running" && x.kind !== "offsite" && x.stats.on === r.id).map((x) => h("div.going", null, h("p", null, btn(x.title, async () => watchRun(x.id), "link"), " ", state(doing(x))), mini(x.stats), h("div.row.tight", null, runButtons(x, () => go("repos"))))),
      r.off && h("div.note", null, h("b", null, "This NAS is switched off for now. "), "Jobs and copies that are due start when it is back."),
      r.error ? h(r.off ? "p.quiet" : "p.bad", null, r.error) : [r.nas && h("p.warn", null, "The NAS compresses these backups, so new ones are sent and stored without encryption."), !r.protected && h("p.quiet", null, "No passphrase. Anyone who can read this folder, or listens on the way to it, can read these backups. So this server's settings and passwords are not copied here."), r.protected && !r.nas && h("p.quiet", null, "Backups are encrypted before they leave this server."), r.system_disk && h("p.warn", null, "This folder is on the backup server's own system disk, not on a share or a separate disk. If this VM or its datastore is lost, so are the backups, and a full disk stops the server. Is the share mounted?"), fullness(r.free, r.total), h("dl.facts.in", null, fact("Free", fmt(r.free), [`of ${fmt(r.total)}`, r.days_left != null && h(r.days_left <= 30 ? "span.warn" : "span", null, `. Full in about ${plural(r.days_left, "day")} at this pace`)]), fact("Backups use", fmt(r.used), plural(r.packs, "file")), fact("Restore points", String(r.points)), fact("Offsite copy", r.copies.length > 1 ? plural(r.copies.length, "copy").replace("copys", "copies") : offsiteState(r.copies[0] || {}), r.copies.length ? `On ${r.copies.map((o) => o.machine).join(" and ")}` : can("admin") ? "Set one up" : "These backups are only here", r.copies.length ? () => browse({ ...r, offsite: r.copies[0] }, true) : can("admin") ? () => offsite(r) : null)), r.bad_packs.length > 0 && h("p.bad", null, `${plural(r.bad_packs.length, "file")} in this repository cannot be read. Verify your backups now.`)].filter(Boolean)), r.copies.map((o) => copyCard({ ...r, offsite: o }, names, runs))]; }), !repos.length && h("div.sheet.pad", null, h("p", null, "A repository is the place where backups are stored, usually a share on a NAS. Choose Add repository, and this server connects to the share for you."))];
};
const NAS_HELP = {
  nfs: () => [h("p", null, "Share a folder over NFS and let this server's address open it. Then map all users of the share to one account that owns the folder."), h("p", null, "In TrueNAS: Shares, Unix Shares (NFS), Add. Choose the dataset, add this server under Hosts, and under Advanced Options set Mapall User and Mapall Group. Turn on the NFS service.")],
  smb: () => [h("p", null, "Share a folder and make a user for this server that may write to it. Use a password that opens nothing else."), h("p", null, "In TrueNAS: Credentials, Users, Add a user with SMB access. Then Shares, Windows (SMB) Shares, Add, and give that user full control of the dataset.")],
};
// New backup folders carry the name of this site, so that several places can share one NAS. The folder's name follows
// the site's name until somebody types another one.
const folderFor = (base, site) => `${base}-${site.normalize("NFKD").replace(/[^A-Za-z0-9._-]+/g, "-").replace(/^[-.]+|[-.]+$/g, "")}`.replace(/-$/, "").slice(0, 64);
function siteFields(base, site, k, show) {
  let made = folderFor(base, site);
  return [{ k: "site", label: "Name of this site", value: site, show, ph: "Such as Main office", hint: "Where this server is. It goes into the folder's name, so that backups of several sites can be on one NAS." },
    { k, label: "Folder inside the share", value: made, show, hint: "Made for you if it is not there. For backups that are there already, enter the name of their folder." }].map((f) => f.k === "site" ? { ...f, change: (v, inputs) => { const box = inputs[k].el, next = folderFor(base, v.site); if (box.value === made || !box.value) box.value = next; made = next; } } : f);
}
// Where a repository is. Nothing is saved here: the last step tries the share out and reports what is in the folder.
async function shareForm({ title, label, values = {}, repo = null, fixed }) {
  const on = (k) => (v) => v.kind === k, nas = (v) => v.kind !== "folder", site = fixed ? "" : (await get("/api/settings")).site;
  const el = (k) => $(`dialog [id^=f-${k}-]`), out = h("div.found", { role: "status" });
  const now = () => ({ kind: el("kind").value, host: el("host").value.trim(), user: el("user").value.trim(), password: el("password").value, repo });
  const find = async () => {
    out.replaceChildren(h("p.quiet", null, "Looking..."));
    try {
      const { shares } = await post("/api/shares/find", now()), box = el("kind").value === "nfs" ? "share" : "smb";
      out.replaceChildren(h("p", null, shares.length ? "Choose one:" : "That NAS shares nothing with this server yet."), h("div.row", null, shares.map((x) => btn(x, () => { el(box).value = x; el(box).focus(); }))));
    } catch (e) { out.replaceChildren(h("p.bad", null, e.message)); }
  };
  const help = h("div"), kinds = { nfs: "nfs", smb: "smb" };
  const draw = () => { const k = kinds[el("kind")?.value]; finder.hidden = !k; help.replaceChildren(...(k ? [h("details", null, h("summary", null, "What to set up on the NAS first"), NAS_HELP[k]())] : [])); };
  const finder = h("p", null, btn("Find shares", find));
  const job = ask({ title, label, intro: "This server tries the share out before anything is saved.", values, extra: h("div", null, finder, out, help), fields: [
    { k: "kind", label: "Backups are stored on", type: "select", options: [["nfs", "A NAS, over NFS"], ["smb", "A NAS or Windows server, over SMB"], ...(fixed ? [] : [["folder", "A folder already on this server"]])] },
    { k: "host", label: "NAS address", ph: "10.20.0.10", show: nas },
    { k: "user", label: "User on the NAS", ph: "backup", show: on("smb") }, { k: "password", label: "Password", type: "password", auto: "new-password", show: on("smb"), hint: fixed ? "Leave empty to keep the current one." : null },
    { k: "share", label: "Shared folder", ph: "/mnt/tank/backup-store", show: on("nfs"), hint: "Its full path on the NAS." }, { k: "smb", label: "Share name", ph: "backup-store", show: on("smb") },
    ...(fixed ? [{ k: "folder", label: "Folder inside the share", hint: "Change it only if you renamed or moved the folder on the NAS." }] : siteFields("vmbackup", site, "folder", nas)),
    { k: "path", label: "Folder on this server", ph: "/mnt/backup-store/repo", show: on("folder"), hint: "Under /mnt or /srv, on a share or disk that this server already uses." }],
  submit: async (v) => {
    if (v.kind === "folder") { if (!v.path) throw new Error("Enter a folder"); return { path: v.path }; }
    const share = { kind: v.kind, host: v.host, share: v.kind === "nfs" ? v.share : v.smb, folder: v.folder, user: v.kind === "smb" ? v.user : "", password: v.kind === "smb" ? v.password : "" };
    if (!share.host || !share.share) throw new Error("Enter the NAS address and the share");
    if (fixed) return fixed(share);
    const r = await post("/api/shares/test", { ...share, repo });
    if (r.found === "other") throw new Error(`The folder ${v.folder} on that share already has other files in it. Choose another name for the folder.`);
    return { share, site: v.site, ...r };
  } });
  el("kind").addEventListener("change", () => { out.replaceChildren(); draw(); });
  draw();
  return job;
}
// Who makes the backups smaller. Data that is encrypted cannot be made smaller, so the NAS gets both or neither.
const nasField = (value) => ({ k: "nas", label: "Let the NAS deduplicate and compress", type: "check", value, hint: "Leave this off unless the NAS is set up for it. Backups are then stored uncompressed and not encrypted, also in the offsite copy." });
async function whoShrinks(r) {
  const v = await ask({ title: `Compression and encryption of ${r.name}`, label: "Save", values: { nas: r.nas }, proof: !r.nas,
    intro: r.nas ? "The NAS does it now. Untick the box to let this server deduplicate, compress and encrypt again." : "This server deduplicates, compresses and encrypts every backup. That is right for nearly every NAS.",
    fields: [nasField(r.nas), { k: "note", show: (x) => x.nas !== r.nas, note: h("div.kept", null, h("p", null, "This counts for data stored from now on. Older data stays as it is until clean-up rewrites it or removes it."), !r.nas && h("p.warn", null, "Whoever can read the share, its snapshots or the offsite copy can then read your VMs. Use an encrypted dataset."), !r.nas && h("p", null, "On TrueNAS, set the dataset's compression to LZ4 or ZSTD and its record size to 1M. Its deduplication is optional and needs a lot of memory.")) }],
    submit: async (x) => { if (x.nas !== r.nas) await api("PUT", `/api/repos/${r.id}/nas`, { on: x.nas, proof: x.proof }); return true; } });
  if (v) { toast("Saved"); go("repos"); }
}
// Storage that is near takes backups directly. Storage at another place gets a copy, so that no VM's snapshot has to wait for a slow line.
async function addRepo() {
  const repos = (await get("/api/repos")).filter((r) => !r.error), near = (kind) => () => addNear(kind);
  const far = (way) => () => {
    if (!repos.length) return show("First add storage near this server", h("p", null, "Backups go to a NAS near this server first, and are copied from there. Add that one first, over NFS or SMB. Then add this one."), h("div.row", null, btn("Add a NAS near this server", closed(() => addNear("nfs")), "main")));
    const go2 = (r) => offsiteForm({ ...r, offsite: { n: 0 } }, way);
    if (repos.length === 1) return go2(repos[0]);
    show("Copy which repository?", h("p.quiet", null, "New backups in it are copied to the other NAS by themselves."), repos.map((r) => choice(r.name, whereIs(r), () => go2(r), "repos")));
  };
  const ways = (ids) => ROUTES.filter((x) => ids.includes(x.id)).map((x) => choice(x.label, x.text, far(x), x.icon)), from = repos.length === 1 ? repos[0].name : "one of your repositories";
  show("Add a repository", h("h3", null, "Back up straight to it"), h("p.quiet", null, "For storage near this server, or behind a fast connection."),
    choice("A NAS, over NFS", "Such as TrueNAS or Synology. This server connects it for you.", near("nfs"), "repos"), choice("A NAS or Windows server, over SMB", "With a user name and password.", near("smb"), "repos"), choice("A folder already on this server", "A share or disk that you mounted yourself.", near("folder"), "files"),
    h("h3", null, "Keep a copy on it"), h("p.quiet", null, `For a NAS at another place. Backups are copied to it from ${from}, by themselves.`), ways(["here", "there", "tail"]), ways(["ssh", "share", "folder"]));
}
async function addNear(kind) {
  const at = await shareForm({ title: "Add a repository: where", label: "Test and continue", values: { kind } });
  if (!at) return;
  const found = at.found === "repository", asks = !at.share;
  const r = await ask({ title: found ? "Open the repository found there" : "Add a repository: name it", label: found ? "Open repository" : "Add repository",
    intro: at.share ? `Connected. ${fmt(at.free)} free of ${fmt(at.total)}.${found ? " This folder already holds a repository." : ""}` : null, values: { name: at.share ? at.share.host : "" }, fields: [
      ...(asks ? [{ k: "create", label: "This folder is", type: "select", options: [[true, "Empty: start a new repository"], [false, "Already a repository: open it"]] }] : []),
      { k: "name", label: "Name" },
      { k: "passphrase", label: "Passphrase", type: "password", auto: "new-password", show: () => !found || at.protected, hint: found ? "The one it was made with." : asks ? "Optional for a new repository, at least 14 characters. For one that has a passphrase, the one it was made with. Without a passphrase, anyone who can read this folder can read your backups." : "Optional, at least 14 characters. Without one, anyone who can read this share can read your backups. With one, nobody can read them without it, so store it outside this server." },
      ...(found ? [] : [{ k: "again", label: "Passphrase again", type: "password", auto: "new-password", show: (v) => v.passphrase && (!asks || v.create) }, { ...nasField(false), show: (v) => !asks || v.create }])],
    submit: ({ again: a, nas, ...v }) => { const create = asks ? v.create : !found; if (create && v.passphrase && a !== v.passphrase) throw new Error("The two passphrases are different"); return post("/api/repos", { name: v.name, passphrase: v.passphrase, create, nas: create && !!nas, ...(at.share ? { share: at.share, site: at.site } : { path: at.path }) }); } });
  if (r) { toast(found ? "Repository opened" : "Repository added"); go("repos"); }
}
async function editShare(r) {
  const s = r.share, nfs = s.kind === "nfs";
  const x = await shareForm({ title: `Where ${r.name} is`, label: "Test and save", repo: r.id, values: { ...s, share: nfs ? s.share : "", smb: nfs ? "" : s.share }, fixed: (v) => post(`/api/repos/${r.id}/share`, v) });
  if (x) { toast("The share is connected"); go("repos"); }
}
// Every way to reach another NAS. Each asks only what it needs.
const ROUTES = [
  { id: "here", short: "Private link, port open here", kind: "link", icon: "globe", label: "Open a port on the router here", text: "You control the router at this place. Nothing changes on the other one." },
  { id: "there", short: "Private link, port open there", kind: "link", icon: "globe", label: "Open a port on the router there", text: "You control the router at the other place." },
  { id: "tail", short: "Private link through Tailscale", kind: "link", icon: "globe", label: "No open port, with Tailscale", text: "Through a free Tailscale account. For Starlink, 5G, or a router you cannot change." },
  { id: "ssh", short: "Over SSH", kind: "ssh", icon: "lock", label: "SSH", text: "On this network or through a VPN you already have." },
  { id: "share", short: "On a share", kind: "share", icon: "repos", label: "An NFS or SMB share", text: "On this network or through a VPN. This server connects it for you." },
  { id: "folder", short: "In a folder of this server", kind: "folder", icon: "files", label: "A folder already on this server", text: "A share or disk that you mounted yourself." },
];
const routeOf = (o) => ROUTES.find((x) => x.kind === o.kind && (o.kind !== "link" || x.id === o.side)) || ROUTES[0];
function offsite(r) {
  if (r.offsite.enabled) return offsiteMenu(r);
  return offsiteRoutes(r);
}
function offsiteRoutes(r) {
  const group = (title, ids) => [h("h3", null, title), ROUTES.filter((x) => ids.includes(x.id)).map((x) => choice(x.label, x.text, () => offsiteForm(r, x), x.icon))];
  show(`Copy ${r.name} to another NAS`, h("p.quiet", null, "Keeps a second copy somewhere else by itself. How can this server reach the other NAS?"),
    group("Over the internet", ["here", "there", "tail"]), group("On your network, or through a VPN", ["ssh", "share", "folder"]));
}
function offsiteMenu(r) {
  const o = r.offsite, x = routeOf(o), up = o.link?.state;
  show(`Offsite copy of ${r.name}`, h("p", null, `From ${r.name} to ${o.to}.`),
    up && up !== "ready" && linkMark(o.link),
    can("admin") && x.kind === "link" && choice(up === "ready" ? "Show the text for the other NAS" : "Finish setting up the other NAS", "What to paste there, and whether it has made contact.", () => offsiteText(r), "copy"),
    can("admin") && choice("Change its settings", "Which VMs and backups it copies, when, how fast, and for how long they are kept there.", () => offsiteForm(r, x), "settings"),
    can("admin") && choice("Reach the other NAS another way", "The copy that is there now can go on being used.", () => offsiteRoutes(r), "globe"),
    can("admin") && choice("Turn it off", "What was copied stays where it is.", async () => { const y = await ask({ title: "Turn off the offsite copy?", intro: "New backups are then only kept here.", label: "Turn off", danger: true, proof: true, submit: (v) => api("PUT", farUrl(r), { ...v, enabled: false }) }); if (y) { toast(y.waiting ? y.message : "The offsite copy is off"); go("repos"); } }, "trash"));
}
// The address of a copy: a repository can have more than one.
const farUrl = (r, what = "") => `/api/repos/${r.id}/offsite${what}?n=${r.offsite.n ?? 1}`;
// Which internet line is in use. Asked only once somebody wants it, because this server has to ask others for its address.
function lineBox(more = "") {
  const el = h("div.sum", { role: "status" }), load = async () => {
    if (el.childNodes.length) return; el.append(h("p", null, "Looking which line is in use..."));
    try { const x = await get("/api/line?look=true"), now = x.ip && [h("b", null, x.now || x.ip), x.now !== x.ip && `, ${x.ip}`];
      el.replaceChildren(...[!x.now ? h("p.bad", null, "This server cannot find out its public address. Does the firewall let it reach 1.1.1.1 or api.ipify.org?") : !x.chosen ? h("p", null, "In use now: ", now, ". When you save, this becomes your main line. If that is not the main one, wait until it is back.") : x.second ? h("p", null, "In use now: ", now, `. Your main line is ${x.main}.`) : h("p", null, "In use now: ", now, ". That is your main line."),
        h("p.small.quiet", null, `This server asks Cloudflare for its public address now and then, and ipinfo.io which provider a new one belongs to. It sees only the line at its own site.${more}`)]);
    } catch (e) { el.replaceChildren(h("p.bad", null, e.message)); }
  };
  return { el, load };
}
const LINE_WAYS = { provider: ["Its provider", "Works with an address that changes. Both lines need different providers."], name: ["Its dynamic DNS name", "Works with an address that changes, also if both lines have the same provider. The name must follow the main line only: in pfSense, choose the interface of the main line, not a gateway group."], second: ["Everything except my second line", "For a main line that changes its provider, or that you have more than one of."], address: ["Its public address", "Only for an address that never changes."] };
const FAILOVER = [["any", "Copy as usual"], ["stop", "Stop until the main line is back"], ["slow", "Go on, but slower"]];
async function editLine() {
  const x = await get("/api/line"), { el, load } = lineBox(), key = (c) => `c${c.repo}x${c.n}`; load();
  const r = await ask({ title: "Internet line", label: "Save", proof: true, intro: "What offsite copies do when your router switches to a second line.", fields: [
    { k: "nnow", note: el },
    { k: "g1", group: "Your main line" },
    { k: "by", label: "Recognize it by", type: "select", value: x.set_by, options: Object.entries(LINE_WAYS).map(([k, v]) => [k, v[0]]) },
    { k: "nby", live: (v) => h("p", null, LINE_WAYS[v.by][1]) },
    { k: "host", label: "Dynamic DNS name of the main line", ph: "home.example.com", value: x.set_host, show: (v) => v.by === "name" },
    { k: "second", label: "The second line", ph: "AS21928", value: x.set_second, show: (v) => v.by === "second", hint: `The AS number of its provider, or any public address it had: this server looks up whose that is.${x.set_second_name ? ` Now: ${x.set_second_name}.` : ""}` },
    ...(x.chosen ? [{ k: "now_main", label: "The line in use now is my main line", type: "check", show: (v) => v.by === "provider" || v.by === "address", hint: `Now it is ${x.main_name || x.main_ip || "not known"}. Tick this after you changed your provider.` }] : []),
    { k: "g2", group: "Offsite copies when it fails over" },
    ...(x.copies.length ? x.copies.flatMap((c) => [{ k: key(c), label: c.name, type: "select", value: c.line, options: FAILOVER }, { k: `${key(c)}m`, label: "At most", unit: "Mbit/s", type: "number", min: 1, value: c.line_mbit, show: (v) => v[key(c)] === "slow" }]) : [{ k: "nc", note: h("p.quiet", null, "There is no offsite copy yet. Set one up under Repositories.") }]),
    { k: "alert", label: "Send an alert when the line changes, and when the main one is back", type: "check", value: x.alert },
    { k: "g3", group: "Checking the line", fold: true },
    { k: "busy", label: "Check every", unit: "seconds while a copy runs", type: "number", min: 10, max: 600, value: x.busy },
    { k: "idle", label: "Otherwise every", unit: "seconds", type: "number", min: 30, max: 3600, value: x.idle },
    { k: "steady", label: "Carry on when the main line has been back for", unit: "minutes", type: "number", min: 0, max: 120, value: Math.round(x.steady_for / 60) },
    { k: "lost", label: "If it cannot tell which line is in use", type: "select", value: x.set_lost || "stop", options: [["stop", "Treat it as the second line, to be safe"], ["go", "Go on as if it were the main line"]] },
    { k: "token", label: "ipinfo.io token", type: "password", auto: "off", hint: x.token ? "Stored. Leave empty to keep it." : "Not needed. ipinfo.io answers 1,000 questions a day without one, and this server asks only when your address changes. A free account gives you a token without that limit." },
    ...(x.token ? [{ k: "forget", label: "Remove the stored token", type: "check" }] : [])],
  submit: (v) => api("PUT", "/api/line", { by: v.by, host: v.host || "", second: v.second || "", now_main: !!v.now_main, busy: v.busy, idle: v.idle, steady: v.steady * 60, lost: v.lost, alert: v.alert, token: v.token || "", forget: !!v.forget, proof: v.proof, copies: x.copies.map((c) => ({ repo: c.repo, n: c.n, line: v[key(c)], line_mbit: v[`${key(c)}m`] || 10 })) }) });
  if (r) { toast(r.second ? `Saved. The second line is in use now, ${r.now}` : "Saved. The main line is in use now"); go("settings"); }
}
async function offsiteForm(r, way) {
  const [vms, points] = await Promise.all([get("/api/vms").catch(() => []), get("/api/points").catch(() => [])]), known = new Map([...points.filter((p) => p.repo === r.id).map((p) => [p.vm_key, p.vm_name]), ...vms.filter((v) => !v.excluded).map((v) => [v.key, v.name])]);
  const o = r.offsite, same = o.kind === way.kind && (o.kind !== "link" || o.side === way.id), was = same ? o : {}, aim = await get("/api/goals"), site = (await get("/api/settings")).site, key = way.id === "ssh" ? (await get("/api/offsite/key")).public_key : "";
  const box = (k) => $(`dialog [id^=f-${k}-]`), more = (v) => v.more, sh = was.share || {}, smb = (v) => v.s_kind === "smb", net = way.kind === "link";
  const seen = h("p.small", { role: "status" }, was.host_key ? "The NAS's key is confirmed. Read it again only if you replaced the NAS." : ""), found = h("div.found", { role: "status" });
  const find = btn("Find my address", async () => { box("host").value = (await post("/api/offsite/my-address")).address; });
  const find2 = btn("Find shares", async () => { const nfs = box("s_kind").value === "nfs"; found.replaceChildren(h("p.quiet", null, "Looking...")); try { const { shares } = await post("/api/shares/find", { kind: nfs ? "nfs" : "smb", host: box("s_host").value.trim(), user: box("s_user").value.trim(), password: box("s_pw").value }); found.replaceChildren(h("p", null, shares.length ? "Choose one:" : "That NAS shares nothing with this server yet."), h("div.row", null, shares.map((x) => btn(x, () => { box(nfs ? "s_nfs" : "s_smb").value = x; })))); } catch (e) { found.replaceChildren(h("p.bad", null, e.message)); } });
  const { el: lineNow, load: tellLine } = lineBox(" More choices are under Settings, Internet line.");
  if (o.line && o.line !== "any") tellLine();
  const farFolder = { k: "path", label: "Folder on the other NAS", ph: `/mnt/tank/${folderFor("offsite", site)}`, value: was.path, hint: "Its full path there. It must exist: on TrueNAS, make a dataset for it." };
  const FIELDS = {
    here: [{ k: "host", label: "This place's address on the internet", ph: "203.0.113.7 or home.example.net", value: was.host, hint: "If it changes now and then, use a dynamic DNS name." }, { k: "n1", note: h("p", null, find) }, farFolder],
    there: [{ k: "host", label: "The other place's address on the internet", ph: "203.0.113.7 or cabin.example.net", value: was.host, hint: "If it changes now and then, use a dynamic DNS name." }, farFolder],
    tail: [{ k: "n1", note: h("ol.steps", null, h("li", null, "Make a free account at tailscale.com."), h("li", null, "Open Settings, Keys and choose Generate auth key."), h("li", null, "Turn on Reusable, because two machines use the key, and paste it here.")) },
      { k: "tail_key", label: "Auth key", type: "password", auto: "off", ph: "tskey-auth-...", hint: was.kind ? "Leave empty to keep the one you gave before." : "The first time, this server installs Tailscale, which takes a minute." }, farFolder],
    ssh: [{ k: "host", label: "NAS address", ph: "10.20.0.10", value: was.host }, { k: "port", label: "SSH port", type: "number", value: was.port || 22 }, { k: "user", label: "SSH user on the NAS", ph: "backup-store", value: was.user }, { k: "path", label: "Folder on the NAS", ph: `/mnt/tank/${folderFor("offsite", site)}`, value: was.path, hint: "Its full path there. The user must be able to write to it." },
      { k: "n1", note: h("div.note", null, h("p", null, "Add this key to the NAS user's authorised keys. On TrueNAS it goes in the user's SSH public key box."), command(key).el) },
      { k: "host_key", label: "NAS SSH key", value: was.host_key, hint: "Filled in by the button below." }, { k: "n2", note: h("div", null, btn("Read the NAS's SSH key", async () => { const k = await post("/api/offsite/host-key", { host: box("host").value.trim(), port: Number(box("port").value) }); box("host_key").value = k.host_key; seen.textContent = `Fingerprint ${k.fingerprint}. Compare it with the NAS before you save: run ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub there.`; }), seen) }],
    share: [{ k: "s_kind", label: "Kind", type: "select", options: [["nfs", "NFS"], ["smb", "SMB, as on Windows"]], value: sh.kind }, { k: "s_host", label: "NAS address", ph: "10.20.0.10", value: sh.host }, { k: "s_user", label: "User on the NAS", ph: "backup", value: sh.user, show: smb }, { k: "s_pw", label: "Password", type: "password", auto: "new-password", show: smb, hint: sh.user ? "Leave empty to keep the current one." : null },
      { k: "n1", note: h("div", null, find2, found) }, { k: "s_nfs", label: "Shared folder", ph: "/mnt/tank/offsite", value: sh.kind === "nfs" ? sh.share : "", show: (v) => !smb(v), hint: "Its full path on the NAS." }, { k: "s_smb", label: "Share name", ph: "offsite", value: sh.kind === "smb" ? sh.share : "", show: smb }, ...(sh.folder ? [{ k: "s_folder", label: "Folder inside the share", value: sh.folder, hint: "Made for you if it is not there. With another folder, everything is copied again." }] : siteFields("vmbackup-offsite", site, "s_folder"))],
    folder: [{ k: "path", label: "Folder on this server", ph: `/mnt/offsite/${folderFor("backups", site)}`, value: was.path, hint: "Under a share or disk that is mounted already. A folder on this server's own disk is refused." }],
  }[way.id];
  const x = await ask({ title: `${way.label}`, intro: r.nas ? "This repository leaves encryption to the NAS, so whoever can read the copy can read the backups." : r.protected === false ? "This repository has no passphrase, so whoever can read the copy can read the backups." : "The files are already encrypted, so the other NAS never needs your passphrase.", label: net ? "Save and continue" : "Test and save", proof: true, fields: [
    { k: "g0", group: "To", hint: `From ${r.name}, to this place:` }, ...FIELDS,
    { k: "gw", group: "What to copy" },
    { k: "vms", label: "Virtual machines", type: "select", value: o.vms || "all", options: [["all", "Every VM in this repository, new ones too"], ["only", "Only the VMs I choose"], ["except", "Every VM except those I choose"]] },
    { k: "vm_keys", label: "VMs", type: "many", value: o.vm_keys || [], options: [...known].sort((a, b) => a[1].localeCompare(b[1])), show: (v) => v.vms !== "all" },
    { k: "every", label: "Backups of each VM", type: "select", value: o.every || "all", options: EVERY_FAR },
    { k: "n9", note: h("p.hint", null, "Every backup that is copied can be restored by itself. Copying fewer backups or VMs saves time and space there. What is there already stays until it expires.") },
    { k: "g1", group: "When" },
    { k: "when", label: "Copy", type: "select", options: [["after", "As soon as each backup job finishes"], ["daily", "At a set time"], ["manual", "Only when I start it"]], value: o.when }, { k: "time", label: "Start time", type: "time", value: o.time || "03:00", show: (v) => v.when === "daily" },
    { k: "days", label: "On these days", type: "many", options: DAYS.map((d, i) => [i, d]), value: o.days?.length ? o.days : [0, 1, 2, 3, 4, 5, 6], show: (v) => v.when === "daily" },
    { k: "hours", label: "Hours", type: "select", value: !o.from ? "any" : o.outside === "slow" ? "slow" : "only", options: [["any", "Copy at any hour"], ["only", "Copy only between two times"], ["slow", "Limit the speed between two times"]] },
    { k: "from", label: "From", type: "time", value: o.outside !== "slow" && o.from || "01:00", show: (v) => v.hours === "only", hint: "For when the internet is used the least." },
    { k: "until", label: "Until", type: "time", value: o.outside !== "slow" && o.until || "06:00", show: (v) => v.hours === "only" },
    // Kept as the hours with full speed, which are the rest of the day.
    { k: "slow_from", label: "Limit from", type: "time", value: o.outside === "slow" && o.until || "07:00", show: (v) => v.hours === "slow" },
    { k: "slow_until", label: "Limit until", type: "time", value: o.outside === "slow" && o.from || "23:00", show: (v) => v.hours === "slow" },
    { k: "nh", note: h("p.hint", null, "If a NAS switches off at night, choose a time a few minutes before that. The copy stops by itself then, keeps what it has sent, and goes on the next time. A copy that you start yourself runs at once."), show: (v) => v.hours === "only" },
    { k: "slow_mbit", label: "Speed limit", unit: "Mbit/s", type: "number", min: 1, value: o.slow_mbit || 50, show: (v) => v.hours === "slow" },
    { k: "nl", live: (v) => h("p", null, `At most ${v.slow_mbit || 50} Mbit/s from ${v.slow_from} to ${v.slow_until}. ${v.mbit ? `At most ${v.mbit} Mbit/s` : "Full speed"} from ${v.slow_until} to ${v.slow_from}. This holds for every copy, until you change it here or press Override the limit.`), show: (v) => v.hours === "slow" },
    { k: "line", label: "If the internet fails over to a second line", type: "select", value: o.line || "any", change: (v) => v.line !== "any" && tellLine(), options: [["any", "Copy as usual"], ["stop", "Stop, and carry on when the main line is back"], ["slow", "Go on, but slower"]] },
    { k: "line_mbit", label: "Speed on the second line", unit: "Mbit/s", type: "number", min: 1, value: o.line_mbit || 10, show: (v) => v.line === "slow" },
    { k: "nline", note: lineNow, show: (v) => v.line !== "any" },
    { k: "more", label: "Change the speed limit, or how long backups are kept there", type: "check", value: !!(o.mbit || o.keep_days || o.keep_deleted_days) && !!o.kind },
    ...(way.id === "here" || way.id === "there" ? [{ k: "port", label: "UDP port", type: "number", min: 1024, max: 65535, value: was.port || 51820, show: more, hint: "Change it only if this one is taken." }] : []),
    { k: "mbit", label: "Highest speed", unit: "Mbit/s", type: "number", min: 0, value: o.mbit || 0, show: more, hint: "0 means no limit. A little under your upload speed keeps other traffic going. A change also counts for a copy that is running." },
    { k: "check_days", label: "Compare the whole copy every", unit: "days", type: "number", min: 0, max: 365, value: o.check_days ?? 30, show: more, hint: "Reads every file on both sides and replaces what is damaged. 0 means only when you ask." },
    { k: "g2", group: "How long backups are kept there", show: more },
    { k: "keep_by", label: "Keep backups on the other NAS", type: "select", options: [["general", `As the general default says: ${plural(aim.remote_days, "day")}`], ["own", "For its own number of days"]], value: o.keep_days || o.keep_deleted_days ? "own" : "general", show: more, hint: "The general default is on the RPO and RTO page." },
    { k: "keep_days", label: "Keep backups there for", unit: "days", type: "number", min: 1, max: 3650, value: o.keep || aim.remote_days, show: (v) => v.more && v.keep_by === "own", hint: "Whatever is still kept here stays there too. What you delete here stays there for at least a week, or for this many days if that is less." }],
  submit: (v) => {
    if (v.vms !== "all" && !v.vm_keys.length) throw new Error("Choose at least one VM");
    const [from, until] = v.hours === "any" ? ["", ""] : v.hours === "slow" ? [v.slow_until, v.slow_from] : [v.from, v.until];
    if (v.hours !== "any" && (!from || !until || from === until)) throw new Error("Choose two different times, from and until");
    if (v.when === "daily" && !v.days.length) throw new Error("Choose at least one day");
    const body = { enabled: true, kind: way.kind, proof: v.proof, when: v.when, time: v.time || "03:00", days: v.when === "daily" && v.days.length < 7 ? v.days : [], vms: v.vms, vm_keys: v.vms === "all" ? [] : v.vm_keys, every: v.every, from, until, line: v.line, line_mbit: v.line_mbit || 10, outside: v.hours === "slow" ? "slow" : "wait", slow_mbit: v.slow_mbit || 50, mbit: v.mbit, check_days: v.check_days, keep_days: v.keep_by === "own" ? v.keep_days : null };
    if (net) Object.assign(body, { side: way.id, host: v.host || "", port: v.port || 51820, path: v.path, tail_key: v.tail_key || "" });
    if (way.id === "ssh") Object.assign(body, { host: v.host, port: v.port, user: v.user, path: v.path, host_key: v.host_key });
    if (way.id === "folder") body.path = v.path;
    if (way.id === "share" && v.site != null) body.site = v.site;
    if (way.id === "share") body.share = { kind: v.s_kind, host: v.s_host, share: smb(v) ? v.s_smb : v.s_nfs, folder: v.s_folder, user: smb(v) ? v.s_user : "", password: smb(v) ? v.s_pw : "" };
    return api("PUT", farUrl(r), body);
  } });
  if (!x) return;
  if (x.n) r = { ...r, offsite: { ...r.offsite, n: x.n } };
  go("repos");
  if (x.setup) linkSetup(r, x.setup); else toast(x.waiting ? x.message : "Offsite copy saved");
}
const LINK = { waiting: ["warn", "Waiting for the other NAS"], contact: ["warn", "The other NAS made contact. Trying its folder"], ready: ["good", "Connected"], lost: ["bad", "No contact with the other NAS"], broken: ["bad", "The link does not work"] };
const linkMark = (l) => h("p", null, mark(...LINK[l.state]), l.why && h("span.quiet", null, ` ${l.why}`));
async function offsiteText(r, fresh = false) {
  const x = await ask({ title: fresh ? "Make new keys?" : "Show the text for the other NAS", intro: fresh ? "The old text stops working at once. Copies go on when you have pasted the new one." : "It holds keys, so this server asks who you are.", label: fresh ? "Make new keys" : "Show it", danger: fresh, proof: true, submit: (v) => post(farUrl(r, "/setup") + (fresh ? "&fresh=true" : ""), v) });
  if (x?.setup) linkSetup(r, x.setup);
}
// The one thing to do on the other side, with a live answer to "does it work?".
async function linkSetup(r, setup) {
  const o = await get(farUrl(r)), c = command(setup.text), live = h("div", { role: "status" }), nas = h("div"), docker = h("div"), kind = h("div.row", { role: "group", "aria-label": "Kind of NAS" });
  c.el.classList.add("long");
  const place = { here: "the router at this place", there: "the router at the other place" }[o.side], since = Date.now();
  const pick = (truenas) => { nas.hidden = !truenas; docker.hidden = truenas; [...kind.children].forEach((b, i) => b.setAttribute("aria-pressed", String((i === 0) === truenas))); };
  kind.append(h("button", { type: "button", onclick: () => pick(true) }, "TrueNAS"), h("button", { type: "button", onclick: () => pick(false) }, "Something else with Docker"));
  nas.append(h("ol.steps", null, h("li", null, "Make a dataset at ", h("code", null, o.path), " if there is none."), h("li", null, "Open Apps, Discover Apps. In the menu with three dots beside Custom App, choose Install via YAML."), h("li", null, "Name it ", h("code", null, "offsite-backup"), ", paste the text and save.")));
  docker.append(h("p", null, "Make the folder ", h("code", null, o.path), " if there is none. Save the text as ", h("code", null, "compose.yaml"), " in a folder of its own, and run there: ", h("code", null, "docker compose up -d"), ". Synology, Unraid and Portainer have a page to paste it into."));
  const d = show("Set up the other NAS", h("ol.setup", null,
    place && h("li", null, h("h3", null, `Open a port on ${place}`), h("p", null, "Forward ", h("b", null, `UDP port ${o.port}`), o.side === "here" ? [" to this server, ", h("code", null, setup.lan || "at its own address"), "."] : " to the other NAS.", " It answers nobody but the other NAS, so a scan does not find it.")),
    h("li", null, h("h3", null, "Paste this on the other NAS"), kind, nas, docker, c.el, h("p.quiet.small", null, "It holds keys. Whoever has it can read and change that copy, so send it like a password. ", btn("Make new keys", () => { d.close(); return offsiteText(r, true); }, "link"))),
    h("li", null, h("h3", null, "Wait for contact"), live)));
  pick(true);
  const hint = () => o.side === "here" ? `Nothing has reached this server on UDP port ${o.port} yet. Check the port rule on the router here, that ${o.host} is this place's address, and the app's log on the other NAS.` : o.side === "there" ? `${o.host} does not answer on UDP port ${o.port} yet. Check the port rule on the other router, and that the app runs there.` : "The other NAS has not joined yet. Look in the log of its tailscale container. The auth key must be a reusable one.";
  const look = async () => {
    if (!d.open) return;
    const s = await get(farUrl(r)).catch(() => null), l = s?.link;
    if (l) live.replaceChildren(linkMark(l), ...(l.state === "ready" ? [h("p", null, s.last && !s.last.ended ? "The first copy has started. You can close this and follow it under Activity." : "Everything works. You can close this."), l.expires && expiry(l)].filter(Boolean) : l.state === "waiting" && Date.now() - since > 90e3 ? [h("p.quiet", null, hint())] : [h("p.quiet", null, "This page notices it by itself. You can also close it and come back later.")]));
    if (l?.state !== "ready") setTimeout(look, 4000); else go("repos");
  };
  look();
}
const expiry = (l) => h("p.warn", null, `Tailscale signs a machine out on ${new Date(`${l.expires}T12:00`).toLocaleDateString()}. In its Machines page, choose Disable key expiry for this server and for the other NAS.`);
async function bringBack(r) {
  toast("Looking at the other NAS...");
  const pts = await get(farUrl(r, "/points"));
  if (!pts.length) return show("Nothing to bring back", h("p", null, "Every backup on the other NAS is here as well."));
  const x = await ask({ title: "Bring backups back", label: "Bring them back", intro: `${plural(pts.length, "backup")} ${pts.length === 1 ? "is" : "are"} only on the other NAS any more. Only the data that is missing here gets fetched. They then stay here until you let them expire.`, fields: [{ k: "points", label: "Backups", type: "many", value: [], options: pts.map((p) => [p, `${p.vm_name}, ${when(p.created)}`]) }],
    submit: (v) => { if (!v.points.length) throw new Error("Choose at least one backup"); return post(farUrl(r, "/bring"), { points: v.points.map((p) => ({ vm_key: p.vm_key, point: p.point })) }); } });
  if (x) watchRun(x.run);
}

// ---------------------------------------------------------------- settings
let tab = "checkup";
const TABS = [["checkup", "Security check"], ["vcenter", "vCenter"], ["guest", "Guest accounts"], ["users", "Users"], ["alerts", "Alerts"], ["general", "General"], ["nas", "NAS shutdown"], ["line", "Internet line"], ["updates", "Updates"], ["approvals", "Approvals"], ["snapshots", "Old snapshots"], ["audit", "Audit log"]];
// ---------------------------------------------------------------- the server itself
let period = "live", cross = null;
const PERIODS = [["live", "10 minutes"], ["hour", "Hour"], ["day", "Day"], ["week", "Week"], ["month", "Month"]];
const ram = (n) => `${(n / 2 ** 30).toFixed(1).replace(".0", "")} GB`; // as vCenter counts it
const pace = (n) => `${fmt(n)}/s`, part = (n) => `${Math.round(n)}%`;
const clockAt = (t, x) => new Date(t * 1000).toLocaleString([], x.now - x.since > 2 * 86400 ? { month: "short", day: "numeric", ...(x.now - x.since > 8 * 86400 ? {} : { hour: "numeric" }) } : { hour: "numeric", minute: "2-digit" });
const ranAt = (x, t) => x.ran.filter(([, a, b]) => a <= t + x.step && (b ?? x.now) >= t).map((r) => r[0]);
// One chart. "lines" holds [name, key of the value]. All charts share the time that the pointer is on.
function chart(x, title, sub, lines, show, top) {
  const W = 1000, H = 200, long = x.now - x.since, at = (t) => Math.min(W, Math.max(0, (t - x.since) / long * W)), pts = x.points;
  const most = Math.max(1e6, ...pts.flatMap((p) => lines.map(([, k]) => p[k]))), unit = 10 ** Math.floor(Math.log10(most)), max = top || unit * [1, 2, 5, 10].find((n) => n * unit >= most), y = (v) => H - Math.min(1, v / max) * H;
  const runs = []; for (const p of pts) { const l = runs.at(-1); if (l && p.ts - l.at(-1).ts <= x.step * 2.5) l.push(p); else runs.push([p]); } // a gap is time in which this server was off
  const path = (l, k) => l.map((p, i) => `${i ? "L" : "M"}${at(p.ts).toFixed(1)} ${y(p[k]).toFixed(1)}`).join("");
  const hair = svg("line", { y1: 0, y2: H, class: "hair", "vector-effect": "non-scaling-stroke" }), tip = h("div.tip", { hidden: true }), last = pts.at(-1);
  const area = h("div.plot", { tabindex: "0", role: "img", "aria-label": `${title}. ${last ? lines.map(([n, k]) => `${n} ${show(last[k])}`).join(", ") : "Nothing measured yet"}. The numbers are in the table below.` },
    svg("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", "aria-hidden": "true" },
      x.ran.map(([, a, b]) => svg("rect", { x: at(a), y: 0, width: Math.max(1.5, at(b ?? x.now) - at(a)), height: H, class: "ran" })),
      [0, 0.5, 1].map((f) => svg("line", { x1: 0, x2: W, y1: H * f, y2: H * f, class: "grid", "vector-effect": "non-scaling-stroke" })),
      lines.map(([, k], i) => runs.map((l) => [lines.length < 2 && l.length > 1 && svg("path", { d: `${path(l, k)}L${at(l.at(-1).ts)} ${H}L${at(l[0].ts)} ${H}Z`, class: "wash" }), svg("path", { d: l.length > 1 ? path(l, k) : `${path(l, k)}h3`, class: `line s${i + 1}`, "vector-effect": "non-scaling-stroke" })])), hair), tip);
  const point = () => {
    const p = cross != null && pts.length ? pts.reduce((a, b) => Math.abs(b.ts - cross.t) < Math.abs(a.ts - cross.t) ? b : a) : null;
    hair.style.display = p ? "" : "none"; tip.hidden = !p || cross.on !== title; if (!p) return;
    const pos = at(p.ts); hair.setAttribute("x1", pos); hair.setAttribute("x2", pos); if (tip.hidden) return;
    const ran = [...new Set(ranAt(x, p.ts))];
    tip.replaceChildren(h("div.small.quiet", null, when(p.ts)), ...lines.map(([n, k], i) => h("div", null, h(`i.key.s${i + 1}`), h("b", null, show(p[k])), " ", h("span.quiet", null, n), k === "cpu" && period !== "live" && p.peak > p.cpu + 5 && h("span.quiet", null, `, up to ${part(p.peak)}`))), ...ran.slice(0, 3).map((r) => h("div.small", null, r)), ran.length > 3 ? h("div.small.quiet", null, `and ${ran.length - 3} more`) : "");
    tip.style.left = `${pos / 10}%`; tip.classList.toggle("left", pos > W / 2);
  };
  const all = () => document.querySelectorAll(".plot").forEach((e) => e.point?.());
  area.point = point; point();
  area.addEventListener("pointermove", (e) => { const b = area.getBoundingClientRect(); cross = { on: title, t: x.since + (e.clientX - b.left) / b.width * long }; all(); });
  for (const n of ["pointerleave", "blur"]) area.addEventListener(n, () => { cross = null; all(); });
  area.addEventListener("keydown", (e) => { const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (!d || !pts.length) return; e.preventDefault(); const i = cross ? pts.reduce((a, p, j) => Math.abs(p.ts - cross.t) < Math.abs(pts[a].ts - cross.t) ? j : a, 0) : pts.length; cross = { on: title, t: pts[Math.min(pts.length - 1, Math.max(0, i + d))].ts }; all(); });
  return h("section.sheet.pad.chart", null, h("h2", null, title), h("p.small.quiet", null, sub),
    lines.length > 1 && h("div.keys", null, lines.map(([n], i) => h("span", null, h(`i.key.s${i + 1}`), n))),
    h("div.frame", null, h("div.ys", { "aria-hidden": "true" }, [max, max / 2, 0].map((v) => h("span", null, show(v).replace(".0 ", " ")))), area, h("div.xs", { "aria-hidden": "true" }, [0, 1, 2, 3].map((i) => h("span", null, clockAt(x.since + long * i / 3, x))))));
}
VIEWS.reports = async () => reportPage();
VIEWS.server = async () => {
  const x = await get(`/api/server?span=${period}`), l = x.last, disk = x.disks[0];
  again(period === "live" ? 5000 : 60000);
  const at = PERIODS.find((s) => s[0] === period)[1].toLowerCase(), few = x.points.length < 2;
  return [
    top("Server resources", `${x.name}, the machine that this console and your backups run on`),
    h("dl.facts", null,
      fact("Processor", l ? part(l.cpu) : "Measuring", `${plural(x.cores, "vCPU")}${l ? `, ${part(l.own_cpu)} by the backup software` : ""}`),
      fact("Memory", l ? `${part(100 * l.mem / l.total)}` : "Measuring", l && `${ram(l.mem)} of ${ram(l.total)}, ${ram(l.own_mem)} by the backup software`),
      fact("Network", l ? `${pace(l.rx + l.tx)}` : "Measuring", l && `${pace(l.rx)} in, ${pace(l.tx)} out`),
      fact(disk ? disk.name : "Disk", disk ? `${fmt(disk.free)} free` : "Not known", disk && `of ${fmt(disk.total)}`)),
    x.advice.map((a) => h(`div.note${a.bad ? ".bad" : a.good ? ".good" : ""}`, null, h("b", null, a.what), " ", a.why)),
    h("div.row.spans", { role: "group", "aria-label": "Time to show" }, PERIODS.map(([id, n]) => h("button", { type: "button", "aria-pressed": String(id === period), onclick: () => { period = id; cross = null; go("server"); } }, n)), x.ran.length > 0 && h("span.small.quiet", null, h("i.key.ran"), "A backup, copy or other work was running")),
    few && h("p.quiet", null, period === "live" ? "The first measurements appear in a few seconds." : "Not enough has been measured yet. This server keeps one value for each minute, for a month."),
    h("div.charts", null,
      chart(x, "Processor", "Compressing, encrypting and checking backups", [["In use", "cpu"]], part, 100),
      chart(x, "Memory", "Without what Linux only borrows to speed up files", [["In use", "mem"]], ram, l?.total),
      chart(x, "Network", "Reading VMs, writing to a NAS over the network, and offsite copies", [["In", "rx"], ["Out", "tx"]], pace),
      chart(x, "Disks", "This VM's own disks, and VM disks that are attached during a backup", [["Read", "rd"], ["Written", "wr"]], pace)),
    h("details.fold", null, h("summary", null, `The numbers of the last ${at}`), h("div.sheet", null, table(["When", "Processor", "Memory", "In", "Out", "Read", "Written", "Running"], [...x.points].reverse().map((p) => h("tr", null, td(when(p.ts)), td(part(p.cpu)), td(ram(p.mem)), td(pace(p.rx)), td(pace(p.tx)), td(pace(p.rd)), td(pace(p.wr)), td([...new Set(ranAt(x, p.ts))].join(", ")))), "Nothing measured yet."))),
    h("h2.next", null, "This machine"),
    table(["What", "Value"], [["System", x.os], ["Running for", x.up ? took(x.now - x.up) : ""], ["Work waiting for the processor", `${x.load.toFixed(1)} on average in the last minute. Above ${x.cores}, work has to wait`], ["Hardware virtualization", x.kvm ? "On, so files in backups open in seconds" : "Off, so files in backups take a minute or more to open. In vCenter: Edit Settings, CPU, Expose hardware assisted virtualization"], ...x.disks.map((d) => [d.name, `${fmt(d.free)} of ${fmt(d.total)} free`]), ["Version", x.version]].filter((r) => r[1]).map(([a, b]) => h("tr", null, td(h("b", null, a)), td(b))), ""),
  ];
};

VIEWS.settings = async () => [top("Settings"), h("div.tabs", { role: "tablist" }, TABS.map(([id, l]) => h("button", { type: "button", role: "tab", "aria-selected": String(tab === id), onclick: () => { tab = id; go("settings"); } }, l))), await SET[tab]()];
// Where alerts can go: what each service is for, how to get what it needs, and its fields. Secret ones are never shown again.
const HOOK = (ph) => [{ k: "url", label: "Webhook address", ph, secret: true }];
const SERVICES = [
  { id: "discord", label: "Discord", icon: "chat", text: "A message in a channel", fields: HOOK("https://discord.com/api/webhooks/..."), ping: true,
    steps: ["In Discord, open the channel's settings with the gear next to its name.", "Choose Integrations, Webhooks, New Webhook.", "Choose Copy Webhook URL and paste it below."] },
  { id: "slack", label: "Slack", icon: "chat", text: "A message in a channel", fields: HOOK("https://hooks.slack.com/services/..."), ping: true,
    steps: ["Go to api.slack.com/apps and choose Create New App, From scratch.", "Open Incoming Webhooks and turn them on.", "Choose Add New Webhook, pick the channel, then copy the address."] },
  { id: "teams", label: "Microsoft Teams", icon: "chat", text: "A card in a channel or chat", fields: HOOK("https://..."),
    steps: ["In Teams, open the menu of the channel and choose Workflows.", "Pick the template that sends webhook alerts to a channel, and finish it.", "Copy the address it gives you. Addresses from the older Incoming Webhook connector stopped working in 2026."] },
  { id: "googlechat", label: "Google Chat", icon: "chat", text: "A card in a space", fields: HOOK("https://chat.googleapis.com/v1/spaces/..."),
    steps: ["In Google Chat on the web, open the space's menu and choose Apps & integrations.", "Choose Add webhooks, name it and save. This needs a Google Workspace account.", "Copy the address."] },
  { id: "mattermost", label: "Mattermost", icon: "chat", text: "A message in a channel", fields: HOOK("https://mattermost.example.com/hooks/..."),
    steps: ["Open the product menu and choose Integrations, Incoming Webhooks.", "Choose Add Incoming Webhook, pick the channel and save.", "Copy the address."] },
  { id: "matrix", label: "Matrix", icon: "chat", text: "A message in a room, for Element and others", fields: [{ k: "server", label: "Homeserver", ph: "https://matrix.example.com" }, { k: "room", label: "Internal room ID", ph: "!abcdef:example.com" }, { k: "token", label: "Access token", secret: true }],
    steps: ["Make an account for the backup server, invite it to the room, and accept.", "In Element, find the room ID under Room settings, Advanced.", "Signed in as that account, find the access token under Settings, Help & About. In an encrypted room these messages arrive unencrypted."] },
  { id: "telegram", label: "Telegram", icon: "phone", text: "A message from your own bot", fields: [{ k: "token", label: "Bot token", ph: "123456789:AA...", secret: true }, { k: "chat", label: "Chat ID", ph: "123456789" }],
    steps: ["In Telegram, write /newbot to @BotFather and follow it. It gives you a token.", "Write anything to your new bot, or add it to a group and write there.", "Paste the token below and choose Find my chats."] },
  { id: "ntfy", label: "ntfy", icon: "phone", text: "Push to a phone, free or on your own server", fields: [{ k: "server", label: "Server", value: "https://ntfy.sh" }, { k: "topic", label: "Topic", fresh: () => `backups-${[...crypto.getRandomValues(new Uint8Array(9))].map((x) => (x % 36).toString(36)).join("")}`, hint: "On ntfy.sh anyone who knows the topic can read it, so keep a name that cannot be guessed." }, { k: "token", label: "Access token", secret: true, optional: true, hint: "Only if your server asks for one." }],
    steps: ["Install the ntfy app on your phone.", "Subscribe to the topic below. If you run your own server, enter its address in both places."] },
  { id: "pushover", label: "Pushover", icon: "phone", text: "Push to a phone or watch", fields: [{ k: "user", label: "User key", secret: true }, { k: "token", label: "API token", secret: true }],
    steps: ["Sign in at pushover.net. Your user key is on the first page.", "Choose Create an Application/API Token there, and name it after this server."] },
  { id: "gotify", label: "Gotify", icon: "phone", text: "Push from your own server", fields: [{ k: "server", label: "Server", ph: "https://gotify.example.com" }, { k: "token", label: "App token", secret: true }],
    steps: ["In Gotify, open Apps and choose Create Application.", "Copy its token."] },
  { id: "pagerduty", label: "PagerDuty", icon: "bell", text: "An incident that closes when the backup works again", fields: [{ k: "key", label: "Integration key", secret: true }, { k: "region", label: "Your account is in", type: "select", options: [["us", "The US"], ["eu", "The EU"]] }],
    steps: ["In PagerDuty, open the service and its Integrations tab.", "Add the integration Events API V2 and copy its integration key."] },
  { id: "email", label: "Email", icon: "mail", text: "To one or more addresses", fields: [{ k: "to", label: "Send to", ph: "you@example.com", hint: "Put a comma between several addresses." }, { k: "from", label: "Send from", hint: "Leave empty to use the first address above." }, { k: "host", label: "Mail server", ph: "smtp.example.com" }, { k: "port", label: "Port", type: "number", min: 1, value: 587 }, { k: "tls", label: "Encrypt the connection", type: "check", value: true }, { k: "user", label: "User name" }, { k: "password", label: "Password", type: "password", secret: true, optional: true, hint: "Many providers, such as Gmail and Outlook, want an app password here." },
    { k: "look", group: "The email" },
    { k: "subject", label: "Subject", ph: "[VMware Backup] {title}", hint: "Leave empty for the usual one. {title} is what happened. You can also use {status}, {server}, {date} and {time}." },
    { k: "example", live: (v) => h("p.small", null, "For example: ", h("b", null, (v.x_subject.trim() || "[VMware Backup] {title}").replace(/\{(\w+)\}/g, (all, w) => ({ title: "Nightly failed", status: "Failed", server: me.server || "backup", date: new Date().toLocaleDateString("sv"), time: "02:14" })[w] ?? all))) },
    { k: "body", label: "What the email looks like", type: "select", options: [["html", "HTML, with colors and a table"], ["html_csv", "HTML, and the details as a CSV file"], ["csv", "Plain text, and the details as a CSV file"], ["text", "Plain text"], ["short", "Short, one line of text"]], value: "html", before: "text", hint: "The CSV file has a row for each VM and opens in a spreadsheet. Short suits a phone, a pager or an address that turns email into text messages." }],
    steps: null },
  { id: "webhook", label: "Something else", icon: "link", text: "Home Assistant, n8n, Rocket.Chat or anything that takes a webhook", fields: [...HOOK("http://homeassistant.lan:8123/api/webhook/..."), { k: "auth", label: "Authorization header", ph: "Bearer ...", secret: true, optional: true, hint: "Only if the other side asks for one." }],
    steps: ["It gets a POST with JSON: title, status (failed, warning, recovered, success, summary or test), text, and content, which is the text cut to 2000 characters."] },
];
const LEVEL = { problems: "Failures and warnings", failures: "Only failures", all: "Everything, also when it works" };
function addAlert() {
  const group = (title, icons) => [h("h3", null, title), h("div.kinds", null, SERVICES.filter((x) => icons.includes(x.icon)).map((x) => choice(x.label, x.text, () => editAlert(x), x.icon)))];
  show("Where should alerts go?", group("Chat", ["chat"]), group("Phone", ["phone"]), group("Other", ["bell", "mail", "link"]));
}
async function editAlert(kind, c) {
  const has = (k) => c?.has.includes(k), values = {};
  for (const f of kind.fields) values[`x_${f.k}`] = c ? c.fields[f.k] ?? f.before : f.fresh?.();
  const read = (f) => { const v = f.read(), fields = {}; for (const x of kind.fields) if (!x.group && !x.live) fields[x.k] = v[`x_${x.k}`]; return { id: c?.id ?? null, kind: kind.id, name: v.name || kind.label, enabled: v.enabled ?? true, level: v.level, summary: v.summary ?? false, brief: v.brief, mention: v.mention || "", fields }; };
  const out = h("div.tested", { role: "status" });
  const test = btn("Send a test", async () => {
    out.replaceChildren(h("p.quiet", null, "Sending..."));
    try { await post("/api/alerts/try", read(at)); out.replaceChildren(h("p", null, mark("good", "Sent. Has it arrived?"))); } catch (e) { out.replaceChildren(h("p.bad", null, e.message)); }
  });
  const chats = kind.id === "telegram" && btn("Find my chats", async () => {
    const l = await post("/api/alerts/telegram-chats", { token: at.inputs.x_token.el.value, id: c?.id ?? null });
    out.replaceChildren(l.length ? h("div", null, h("p", null, "Choose where the messages go:"), h("p.row", null, l.map((x) => btn(x.name, () => { at.inputs.x_chat.el.value = x.id; out.replaceChildren(); })))) : h("p", null, "Nobody wrote to this bot lately. Send it a message in Telegram, then try again."));
  });
  let at;
  const r = await ask({ title: c ? `Change ${c.name}` : `Alerts to ${kind.id === "webhook" ? "something else" : kind.label}`, label: "Save alert", proof: true, values: { ...values, ...(c || {}) }, fields: [
    ...(kind.steps ? [{ k: "n1", note: h("details.how", { open: !c }, h("summary", null, kind.id === "webhook" ? "What it sends" : "How to set it up"), kind.steps.length > 1 ? h("ol", null, kind.steps.map((x) => h("li", null, x))) : h("p", null, kind.steps[0])) }] : []),
    ...kind.fields.map(({ secret, optional, ...f }) => ({ ...f, k: `x_${f.k}`, auto: f.type === "password" ? "new-password" : "off", hint: secret && has(f.k) ? "Stored. Leave empty to keep it." : f.hint })),
    { k: "n2", note: h("div.tryout", null, h("p.row", null, chats, test), out) },
    { k: "g1", group: "What to send" },
    { k: "level", label: "Tell me about", type: "select", options: Object.entries(LEVEL).filter(([k]) => kind.id !== "pagerduty" || k !== "all"), value: "problems", hint: "Also when something that went wrong works again." },
    ...(kind.id === "pagerduty" ? [] : [{ k: "summary", label: "Send the summary here too", type: "check", value: true, hint: "Every day or week, if you turn it on under Alerts." }]),
    ...(kind.ping ? [{ k: "mention", label: "Notify on a failure", type: "select", options: [["", "Nobody in particular"], ["here", "Everyone who is online (@here)"], ["everyone", "The whole channel (@everyone)"]] }] : []),
    { k: "brief", label: "Leave out names and details", type: "check", hint: "Says only that something failed. For a service that should not know your machines' names." },
    { k: "name", label: "Name", value: kind.label, hint: "Only for you, to tell several apart." },
    ...(c ? [{ k: "enabled", label: "This alert is on", type: "check" }] : [])],
  extra: (f) => { at = f; return null; },
  submit: ({ proof }) => { const v = read(at); return c ? api("PUT", `/api/alerts/${c.id}`, { ...v, proof }) : post("/api/alerts", { ...v, proof }); } });
  if (r) { toast(c ? "Alert saved" : `Alerts now go to ${kind.label === "Something else" ? "that address" : kind.label}`); go("settings"); }
}
const summaryFields = () => [{ k: "report", label: "Send a summary", type: "select", options: [["off", "Never"], ["daily", "Every day"], ["weekly", "Every Monday"]], hint: "What is protected, what failed, which backups are late, and how much space is left." }, { k: "report_hour", label: "At this hour", type: "number", min: 0, max: 23, show: (v) => v.report !== "off" }];
// The server takes all settings at once, so each form sends the other one's unchanged.
const saveSettings = (s) => (v) => { const { monitor, ...rest } = s; return api("PUT", "/api/settings", { ...rest, ...v }); };
async function editSummary(s, focus) {
  if (await ask({ title: "Summary", label: "Save summary", proof: true, values: s, focus, fields: summaryFields(), submit: saveSettings(s) })) { toast("Summary saved"); go("settings"); }
}
async function testAlerts(id = "") {
  const r = await post(`/api/alerts/test?id=${id}`), bad = r.filter((x) => x.error), good = r.filter((x) => !x.error).map((x) => x.name).join(" and ");
  if (bad.length) show("Not every test was sent", bad.map((x) => h("p.bad", null, h("b", null, `${x.name}: `), x.error)), good && h("p", null, `Sent to ${good}.`)); else toast(`Sent to ${good}. Has it arrived?`);
  if (tab === "alerts" && page === "settings") go("settings");
}
const generalFields = (vms) => [{ k: "site", label: "Name of this site", ph: "Such as Main office", hint: "Where this server is. New backup folders and offsite copies get it in their name. Folders that exist keep theirs." }, { k: "require_mfa", label: "Require two-factor sign-in for everyone", type: "check", hint: "People who have not set it up must do so before they can go on." }, { k: "four_eyes", label: "Require a second administrator for deletions", type: "check", hint: "Turning this off later needs approval too." }, { k: "maintenance_hour", label: "Daily clean-up starts at this hour", type: "number", min: 0, max: 23, hint: "Pick a time when the repository's storage is powered on and no job is running." }, { k: "exclusions", label: "Never back up these VMs", hint: "Left out of every job, whatever the job says.", type: "many", options: vms.map((v) => [v.key, v.name]) }, { k: "nas_wait", label: "If the NAS is off when a job starts, wait up to", unit: "minutes", type: "number", min: 0, max: 1440, hint: "For a NAS that is switched off at night. The job starts as soon as the NAS is back. 0 lets it fail at once." }, { k: "nfs_address", label: "This server's address for ESXi", hint: "Used when a VM runs from a backup. Leave empty to choose automatically." },
  { k: "sp", group: "Speed limit", hint: "Holds all backups together to one reading speed. Restores always run at full speed." }, { k: "speed_mb", label: "MB per second, or 0 for no limit", type: "number", min: 0 },
  { k: "speed_from", label: "Only from this hour", type: "number", min: 0, max: 23, show: (v) => v.speed_mb > 0 }, { k: "speed_to", label: "Until this hour", type: "number", min: 0, max: 23, hint: "The same hour twice means all day.", show: (v) => v.speed_mb > 0 },
  { k: "l", group: "Send audit entries to syslog" }, { k: "syslog_host", label: "Syslog server" }, { k: "syslog_port", label: "Port", type: "number" }, { k: "syslog_proto", label: "Protocol", type: "select", options: [["udp", "UDP"], ["tcp", "TCP"]] }];
function monitorAddress(s) {
  const box = h("div"), draw = (t) => box.replaceChildren(...(t ? [h("p", null, "Add this address to Uptime Kuma or another monitor, as an HTTP(s) monitor that expects status 200:"), command(`${location.origin}/health/${t}`).el, h("p.quiet", null, "It answers 200 when all is well and 503 when a backup is late or failed, a repository is missing or filling up, or vCenter cannot be read. It names no machines. This server's certificate is its own, so tell the monitor to accept it.")]
    : [h("p", null, "A monitor can then ask this server whether backups are healthy, and tell you when they are not, or when the server itself is down.")]), btn(t ? "Make a new address" : "Create the address", async () => draw((await post("/api/settings/monitor")).token), t ? "" : "main"));
  draw(s.monitor); show("Connect an uptime monitor", box);
}
// A program that switches a NAS off at night, such as nas-power, asks first whether it is in use.
async function connectNasPower(places) {
  const made = await ask({ title: "Connect a NAS shutdown", label: "Make the code", proof: true, intro: "For nas-power, or another program that switches a NAS off at night.", submit: (v) => post("/api/nas-power", v), fields: [
    { k: "name", label: "Name", value: "nas-power" }, { k: "places", label: "Which storage does it switch off?", type: "many", options: places.map((p) => [p.id, p.label]), value: places.length === 1 ? [places[0].id] : [], hint: "If one NAS is listed under two addresses, tick both." }] });
  if (!made) return;
  go("settings");
  show("Paste this into nas-power", h("p", null, "In nas-power, open Settings, find Backup server and paste this code. It is shown only once."), command(`${location.origin}/nas-power#${made.key}.${made.pin}`).el, h("p.quiet", null, "With it, the program can ask what is running on that storage and say when it goes off and comes back. It cannot read, start or change anything else."));
}
async function editGeneral(s, vms, focus) {
  if (await ask({ title: "General settings", label: "Save settings", proof: true, values: s, focus, fields: [...generalFields(vms), ...(s.old_port == null ? [] : [{ k: "o", group: "Address" }, { k: "old_port", label: "Also answer on the old port 8443", type: "check", hint: "Guest agents, Windows apps, uptime monitors and bookmarks made before version 1.8 use it. Turn it off once they all have the address without a port." }])], submit: saveSettings(s) })) { toast("Settings saved"); go("settings"); }
}
const SET = {
  async line() {
    const x = await get("/api/line"), on = x.chosen, acts = x.copies.filter((c) => c.line !== "any").length;
    return [h("p", null, "If your router switches to a second internet line, such as mobile internet, offsite copies can stop or slow down until the main line is back. This server notices it by its public address."),
      h("div.row", null, btn(on ? "Change" : "Set up", editLine, "main"), on && btn("Check now", async () => { await get("/api/line?look=true"); go("settings"); })), h("p"),
      !on ? h("p.quiet", null, "Off. This server asks nobody for its address, and copies use whatever line there is.") : [
        h("dl.facts", null, fact("In use now", !x.used && !x.ip ? "Not checked yet" : x.lost ? mark("warn", "Cannot tell") : x.now, x.ip), fact("That is", !x.used && !x.ip ? "Not known" : x.steady ? mark("quiet", "The main line, just back") : x.lost ? "Not known" : x.second ? mark("warn", "The second line") : mark("good", "The main line")), fact("Main line", x.main, x.set_by === "provider" ? x.main_asn : x.main_ip), fact("Recognized by", LINE_WAYS[x.set_by][0])),
        !x.used && h("div.note", null, "Nothing uses this yet, so this server does not check. Press Change and choose what a copy does when the line changes."),
        h("h2.next", null, "Offsite copies"), table(["Copy", "When it fails over"], x.copies.map((c) => h("tr", null, td(h("b", null, c.name)), td(`${FAILOVER.find((f) => f[0] === c.line)[1]}${c.line === "slow" ? `, at most ${c.line_mbit} Mbit/s` : ""}`))), "There is no offsite copy yet."),
        h("h2.next", null, "Checking the line"), table(["What", "Value"], [["Checks", `Every ${x.busy} seconds while a copy runs, otherwise every ${x.idle} seconds`], ["Copies carry on", x.steady_for ? `When the main line has been back for ${took(x.steady_for)}` : "As soon as the main line is back"], ["If it cannot tell", x.set_lost === "go" ? "Goes on as if it were the main line" : "Treats it as the second line"], ["Alert when the line changes", x.alert ? "On" : "Off"], ["ipinfo.io", x.token ? "With your token" : "Without an account"]].map(([a, b]) => h("tr", null, td(h("b", null, a)), td(b))), "")]];
  },
  async checkup() { const c = await get("/api/checkup"), bad = c.filter((x) => !x.ok); return [h("h2", null, bad.length ? `${plural(bad.length, "thing")} to improve` : "Everything checks out"), h("p"), table(["Check", "Result", "What to do", ""], [...bad, ...c.filter((x) => x.ok)].map((x) => h("tr", null, td(x.name), td(mark(x.ok ? "good" : "warn", x.ok ? "Yes" : "Not yet")), td(x.advice), h("td.act", null, !x.ok && x.open && btn(`Open ${TABS.find((t) => t[0] === x.open)?.[1] || PAGES.find((p) => p[0] === x.open)?.[1] || "Account"}`, async () => { if (TABS.some((t) => t[0] === x.open)) { tab = x.open; go("settings"); } else go(x.open); })))), "")]; },
  async vcenter() { const v = await get("/api/vcenters"); return [h("p.row", null, btn("Add vCenter", () => editVC(), "main"), btn("What the account may do", () => accountGuide(v[0]))), table(["Name", "Address", "Account", "Certificate", ""], v.map((x) => h("tr", null, td(h("b", null, x.name)), td(`${x.host}:${x.port}`), td(x.user, accountState(x.account)), td(x.fingerprint ? "Pinned" : "Checked by a certificate authority"), h("td.act", null, btn("Test", async () => { const r = await post(`/api/vcenters/${x.id}/test`); show(`Test of ${x.name}`, testResult(r)); }), " ", btn("Set up the account", () => accountSetup(x)), " ", btn("Edit", () => editVC(x)), " ", btn("Remove", async () => { await ask({ title: `Remove ${x.name}?`, label: "Remove vCenter", intro: `The account ${x.user} stays in vCenter. Delete it there if nothing else uses it.`, danger: true, proof: true, submit: (p) => post(`/api/vcenters/${x.id}/delete`, p) }); go("settings"); })))), "No vCenter connected yet.")]; },
  async guest() { const c = await get("/api/creds"); return [h("p", null, "Accounts used inside guests, for scripts and for copying files back. Passwords are encrypted and never shown again."), h("p", null, btn("Add guest account", async () => { if (await ask({ title: "Add a guest account", label: "Add account", fields: [{ k: "name", label: "Name", hint: "Only for you, such as Domain backup account." }, { k: "user", label: "User name", ph: "DOMAIN\\svc-backup" }, { k: "password", label: "Password", type: "password", auto: "new-password" }], submit: (v) => post("/api/creds", v) })) go("settings"); }, "main")), table(["Name", "User name", ""], c.map((x) => h("tr", null, td(h("b", null, x.name)), td(x.user), h("td.act", null, btn("Remove", async () => { await api("DELETE", `/api/creds/${x.id}`); go("settings"); })))), "No guest accounts yet.")]; },
  async users() { const [u, l] = await Promise.all([get("/api/users"), get("/api/ldap")]), roles = [["viewer", "Viewer: can look"], ["operator", "Operator: can also run jobs"], ["restorer", "Restorer: can also restore"], ["admin", "Administrator: can change everything"]]; return [h("p.row", null, btn("Add user", async () => { if (await ask({ title: "Add a user", label: "Add user", proof: true, fields: [{ k: "name", label: "User name" }, { k: "role", label: "Role", type: "select", options: roles }, { k: "password", label: "Temporary password", type: "password", auto: "new-password", hint: "At least 10 characters. They must change it when they first sign in." }], submit: (v) => post("/api/users", v) })) go("settings"); }, "main"), !l.enabled && btn("Sign in with Active Directory or LDAP", () => editDirectory(l))),
    l.enabled && h("div.note.good", null, h("b", null, `${l.kind === "ad" ? "Active Directory" : "Directory"} sign-in is on. `), `People in ${Object.values(l.groups).map(groupName).join(", ")} sign in with their own password, checked by ${l.servers.join(" or ")}. They appear below after their first time. `, btn("Settings", () => editDirectory(l), "link"), " ", btn("Turn off", async () => { if (await ask({ title: "Turn off directory sign-in?", intro: "Everyone who signed in that way is signed out now. The accounts of this server keep working, and the settings are kept.", label: "Turn off", danger: true, proof: true, submit: (v) => api("PUT", "/api/ldap", { ...directoryBody(l), enabled: false, ...v }) })) go("settings"); }, "link")),
    table(["User", "Role", "Two-factor", "Status", ""], u.map((x) => h("tr", null, td(h("b", null, x.name), x.source === "ldap" && h("div.small.quiet", null, "From the directory")), td(x.role), td(x.mfa ? "On" : "Off"), td(x.disabled ? "Disabled" : "Active"), h("td.act", null, btn("Edit", async () => { if (await ask({ title: `Edit ${x.name}`, label: "Save user", proof: true, values: x, intro: x.source === "ldap" ? "The directory decides the password and the role. A disabled account stays out, whatever the directory says." : null, fields: [...(x.source === "ldap" ? [] : [{ k: "role", label: "Role", type: "select", options: roles }]), { k: "disabled", label: "Disable this account", type: "check" }, ...(x.source === "ldap" ? [] : [{ k: "password", label: "New temporary password", type: "password", auto: "new-password", hint: "Leave empty to keep the current one." }]), { k: "reset_mfa", label: "Reset two-factor sign-in", type: "check", hint: "For a lost phone. They can sign in with only their password until they turn it on again." }], submit: (v) => api("PATCH", `/api/users/${x.id}`, { ...v, disabled: !!v.disabled, password: v.password || null }) })) go("settings"); }), " ", x.name !== me.name && btn("Delete", async () => { await ask({ title: `Delete ${x.name}?`, label: "Delete user", danger: true, proof: true, submit: (v) => post(`/api/users/${x.id}/delete`, v) }); go("settings"); })))), "")]; },
  async alerts() {
    const [s, l, np] = await Promise.all([get("/api/settings"), get("/api/alerts"), get("/api/nas-power")]), on = l.filter((c) => c.enabled), kind = (c) => SERVICES.find((x) => x.id === c.kind);
    const last = (c) => c.error ? h("div", null, mark("bad", `Failed ${ago(c.bad)}`), h("div.small.quiet", null, c.error), c.ok && h("div.small.quiet", null, `Last worked ${ago(c.ok)}`)) : c.ok ? mark("good", `Sent ${ago(c.ok)}`) : h("span.quiet", null, "Nothing sent yet");
    return [h("h2", null, on.length ? "You are told when something goes wrong" : "Nobody is told when a backup fails"), h("p.quiet", null, on.length ? "Send a test now and then to be sure that it arrives." : "Send alerts to a chat, a phone or by email. You can add several."),
      h("p.row", null, btn("Add an alert", addAlert, "main"), on.length > 0 && btn(on.length > 1 ? "Test all" : "Send a test", () => testAlerts())),
      l.length > 0 && table(["Goes to", "Tells you about", "Last message", ""], l.map((c) => h("tr", null, td(h("div.goes", null, icon(kind(c).icon), h("div", null, h("b", null, c.name), h("div.small.quiet", null, [c.name !== kind(c).label && kind(c).label, c.to].filter(Boolean).join(", "))))),
        td(c.enabled ? LEVEL[c.level] : mark("quiet", "Off"), c.enabled && h("div.small.quiet", null, [c.summary && s.report !== "off" && "the summary too", c.brief && "without names"].filter(Boolean).join(", "))), td(last(c)),
        h("td.act", null, btn("Test", () => testAlerts(c.id)), " ", btn("Edit", () => editAlert(kind(c), c)), " ", btn("Remove", async () => { if (await ask({ title: `Remove ${c.name}?`, intro: "Nothing is sent there any more.", label: "Remove alert", danger: true, proof: true, submit: (v) => post(`/api/alerts/${c.id}/delete`, v) })) go("settings"); })))), ""),
      h("h2.next", null, "Also useful"),
      table(["What", "Now", ""], [h("tr", null, td(h("b", null, "Summary"), h("div.small.quiet", null, "What is protected, what failed, and how much space is left")), td(s.report === "off" ? "Off" : `${s.report === "daily" ? "Every day" : "Every Monday"} at ${String(s.report_hour).padStart(2, "0")}:00${on.length ? "" : ", once there is somewhere to send it"}`), h("td.act", null, btn(s.report === "off" ? "Turn on" : "Change", () => editSummary(s)))),
        h("tr", null, td(h("b", null, "Uptime monitor"), h("div.small.quiet", null, "Uptime Kuma or another monitor also notices when this server itself is down")), td(s.monitor ? "Address created" : "Off"), h("td.act", null, btn(s.monitor ? "Show address" : "Connect", () => monitorAddress(s)))),
        h("tr", null, td(h("b", null, "NAS shutdown"), h("div.small.quiet", null, "A program that switches your NAS off at night, such as nas-power, waits for backups first")), td(np.helpers.length ? np.helpers.map((p) => p.name).join(", ") : "Off"), h("td.act", null, btn("Open", () => { tab = "nas"; go("settings"); })))], "")];
  },
  async nas() {
    const x = await get("/api/nas-power"), label = (id) => x.places.find((p) => p.id === id)?.label || id.replace(/^host:/, "");
    return [h("h2", null, !x.helpers.length ? "Keep a NAS on while it is needed" : x.helpers.every((p) => p.seen) ? "Your NAS stays on while it is needed" : "Almost done: nas-power has not asked yet"),
      h("p", null, "If a program such as nas-power switches your NAS off at night, it can ask this server first."),
      h("ul.plainlist", null, h("li", null, "A running backup, restore or check keeps the NAS on until it is finished."), h("li", null, "An offsite copy stops and carries on in the morning. To keep the NAS on for copies too, turn on \"Wait for copies to another NAS too\" in nas-power."), h("li", null, "While the NAS is off, jobs and copies that are due wait until it is back.")),
      h("p.row", null, btn(x.helpers.length ? "Connect another" : "Connect nas-power", () => connectNasPower(x.places), "main")),
      table(["Program", "Switches off", "Now", ""], x.helpers.map((p) => h("tr", null, td(h("b", null, p.name)), td(p.places.map(label).join("; ")),
        td(p.off ? mark("quiet", "NAS is switched off") : mark("good", "NAS is on"), h("div.small.quiet", null, p.seen ? `It asked ${ago(p.seen)}` : "It has not asked yet. Paste the code into nas-power. If you no longer have it, disconnect and connect again.")),
        h("td.act", null, p.off && btn("It is back", async () => { await post(`/api/nas-power/${p.id}/on`); toast("Work that was waiting starts now"); go("settings"); }), " ", btn("Disconnect", async () => { if (await ask({ title: `Disconnect ${p.name}?`, intro: "It can no longer ask whether backups are running.", label: "Disconnect", danger: true, proof: true, submit: (v) => post(`/api/nas-power/${p.id}/delete`, v) })) go("settings"); })))),
      "Nothing is connected, so nothing asks this server before a NAS goes off.")];
  },
  async general() { const [s, vms, c] = await Promise.all([get("/api/settings"), get("/api/vms"), get("/api/clock")]), off = Math.round(c.now - Date.now() / 1000); me.clock = c;
    const auto = !c.kept ? "" : c.kept.ok ? "The machine keeps its clock right by itself." : c.kept.on ? "The machine is still looking for a time server. It needs the internet, or a time server on your network." : "The machine does not set its clock by itself.";
    return [h("h2", null, "Server time"), h("p.oclock", null, serverNow(c)), h("p", null, `${placeName(c.zone)}${c.chosen ? "" : ", as the machine has it"}${otherClock() ? `, ${apart(c)}` : ""}. ${auto}`),
      Math.abs(off) > 60 && h("div.note.bad", null, `The server's clock is ${plural(Math.round(Math.abs(off) / 60), "minute")} ${off > 0 ? "ahead of" : "behind"} this computer's. One of them is wrong. Schedules, locks on backups and sign-in codes depend on it.`),
      h("p.row", null, btn("Set the server time", () => editClock(), otherClock() ? "main" : ""), c.kept && !c.kept.on && btn("Set the clock automatically", async () => { await post("/api/clock/keep"); toast("The machine now keeps its clock right"); go(page); })),
      h("h2.next", null, "Everything else"), h("p", null, btn("Change settings", () => editGeneral(s, vms), "main")),
    table(["Setting", "Value"], [["Name of this site", s.site || "None"], ["Two-factor sign-in", s.require_mfa ? "Required" : "Optional"], ["Deletions", s.four_eyes ? "Need a second administrator" : "One administrator is enough"], ["Daily clean-up", `${String(s.maintenance_hour).padStart(2, "0")}:00`], ["Never backed up", s.exclusions.length ? some(s.exclusions.map((k) => vms.find((v) => v.key === k)?.name || "a VM that is gone"), 20) : "None"], ["If the NAS is off", s.nas_wait ? `Jobs wait up to ${plural(s.nas_wait, "minute")}` : "Jobs fail at once"], ["Speed limit", s.speed_mb ? `${s.speed_mb} MB/s${s.speed_from === s.speed_to ? "" : `, ${String(s.speed_from).padStart(2, "0")}:00 to ${String(s.speed_to).padStart(2, "0")}:00`}` : "None"], ["Syslog", s.syslog_host || "Off"], ...(s.old_port == null ? [] : [["Old port 8443", s.old_port ? "Still answers, beside 443" : "Off"]]), ["Server version", me.version], ["Certificate SHA-256", h("code", null, me.fingerprint)]].map(([a, b]) => h("tr", null, td(a), td(b))), "")]; },
  async updates() {
    const u = await get("/api/update"), a = u.available;
    if (u.state === "installing") { updating(u.version); return []; }
    const install = async () => { if (await ask({ title: `Update to version ${a.version}?`, intro: "The console goes away for about a minute. Your settings are saved first, and the old version comes back by itself if the new one does not start.", label: "Update now", proof: true, submit: (v) => post("/api/update/install", { ...v, version: a.version }) })) updating(a.version); };
    const app = await get("/api/app/windows");
    return [
      u.state === "failed" && u.error && h("div.note.bad", { role: "alert" }, h("b", null, `The update to ${u.version} did not work. `), u.error[0].toUpperCase() + u.error.slice(1), " ", u.log?.length > 0 && btn("Show details", () => show("What the installer said", h("pre.log", null, u.log.join("\n"))), "link")),
      u.state === "done" && u.finished > Date.now() / 1000 - 86400 && h("div.note.good", null, `Updated from ${u.previous} to ${u.current} ${ago(u.finished)}.`),
      !u.installed && h("div.note", null, "The updater is not installed on this server. Run deploy/install.sh once more to add it."),
      u.installed && u.checked && !u.ready && h("div.note", null, h("b", null, "One step left. "), "To let this server install what your GitHub repository publishes, sign in to it over SSH and run this once: ", h("code.cmd", null, "sudo vmbackup-update allow-unsigned"), "Anyone who gets into that GitHub account could then publish code for this server, so protect the account with a passkey. If you sign releases with your own key, docs/updates.md has the other command."),
      u.problem && h("div.note", null, u.problem), (u.refused || []).map((r) => h("div.note.bad", null, `Not offered: ${r}.`)),
      a ? h("div.sheet.pad.release", null, h("h2", null, `Version ${a.version} is available`), h("p.quiet", null, a.signed_by ? `Signed by ${a.signed_by}` : "Published by GitHub after every check passed."), changeList(a.notes),
        u.busy.length > 0 && h("p.warn", null, `Wait for this first: ${u.busy.join(", ")}`), btn(`Update to ${a.version}`, install, "main"))
        : h("div.sheet.pad", null, h("h2", null, `Version ${u.current}`), h("p", null, u.checked && !u.problem && u.ready ? "This is the newest version." : "No newer version is known."), btn("What changed", () => whatsNew(true))),
      h("p.row", null, btn("Check now", async () => { try { await post("/api/update/check"); } finally { me = await get("/api/me"); frame(); } }), h("span.quiet.small", null, u.checked ? `Last checked ${ago(u.checked)}. It also checks by itself every day.` : "It checks by itself every day.")),
      table(["Setting", "Value"], [["Installed version", u.current], ["Updates come from", u.repo || "Not set"], ["Accepts", u.signed ? "Only releases signed with your key" : "Every version your repository publishes"], ["Windows app", app.version ? h("a", { href: "/api/app/windows/file", download: "VMwareBackup.exe" }, `Download version ${app.version} (${fmt(app.size)})`) : "Not on this server yet. It arrives with the next check, if this version was published on GitHub."]].map(([k, v]) => h("tr", null, td(k), td(v))), ""),
    ];
  },
  async approvals() { const a = await get("/api/approvals"), act = (x, d) => btn(d === "approve" ? "Approve" : "Reject", async () => { if (await ask({ title: `${d === "approve" ? "Approve" : "Reject"} this request?`, intro: `${x.user} asked to ${x.action}: ${x.title}`, label: d === "approve" ? "Approve" : "Reject", danger: d === "approve", proof: true, submit: (v) => post(`/api/approvals/${x.id}/${d}`, v) })) go("settings"); }); return table(["Request", "Asked by", "When", "Status", ""], a.map((x) => h("tr", null, td(h("b", null, x.action), h("div.small.quiet", null, x.title)), td(x.user), td(when(x.ts)), td(x.status === "waiting" ? "Waiting" : `${x.status} by ${x.decided_by}`), h("td.act", null, x.status === "waiting" && [x.user !== me.name && act(x, "approve"), " ", act(x, "reject")]))), "No requests. When a second administrator is required, deletions wait here."); },
  async snapshots() { return [h("p", null, "Snapshots older than three days. They slow VMs down and can fill a datastore."), table(["Virtual machine", "Snapshot", "Age", "vCenter"], (await get("/api/snapshots")).map((s) => h("tr", null, td(h("b", null, s.vm)), td(s.name), td(plural(Math.round(s.days), "day")), td(s.vcenter))), "No old snapshots.")]; },
  async audit() { const a = await get("/api/audit"); return [h(`div.note.${a.check.ok ? "good" : "bad"}`, null, a.check.ok ? `The log is intact. ${plural(a.check.entries, "entry").replace("entrys", "entries")} checked.` : "Entries were changed or removed. Compare with your syslog server."), table(["When", "Who", "From", "What", "Details"], a.entries.map((e) => h("tr", null, td(when(e.ts)), td(e.user), td(e.ip), td(e.action), td(e.detail))), "")]; },
};
// The server restarts in the middle of this, so a request that fails here is expected.
function updating(version) {
  clearTimeout(timer); turn++;
  const step = h("p", { role: "status" }, "Starting"), since = Date.now(), time = h("p.quiet.small"), past = h("ul.tests"); let seen = 0;
  gate(h("div.box", null, h("h1", null, `Updating to ${version}`), h("p.quiet", null, "You can close this page. The update carries on without it."), h("div.bar.busy", null, h("i")), step, time, past));
  const tell = (text) => { if (step.textContent !== text) { if (seen++) past.append(h("li", null, mark("good", step.textContent))); step.textContent = text; } };
  const beat = setInterval(() => { if (!time.isConnected) return clearInterval(beat); const x = Math.round((Date.now() - since) / 1000); time.textContent = `${Math.floor(x / 60)}:${String(x % 60).padStart(2, "0")} so far. It usually takes one to three minutes.`; }, 1000);
  const look = async () => {
    try {
      const r = await fetch("/api/update", { credentials: "same-origin", headers: { "X-Requested-With": "vmbackup" } });
      if (r.status === 401) return location.reload();
      const u = await r.json();
      if (u.state === "installing") tell(u.step || "Starting");
      else if (Date.now() - since > 25000 || u.finished > since / 1000 - 5) { location.hash = "updates"; return location.reload(); }
    } catch { tell("The server is restarting"); }
    setTimeout(look, 2000);
  };
  setTimeout(look, 1500);
}
function testResult(r) {
  const bad = r.steps.filter((s) => !s.ok && !s.optional), skip = r.steps.filter((s) => !s.ok && s.optional);
  return h("div", null, h("p", null, h("b", null, bad.length ? `${plural(bad.length, "problem")} to fix.` : skip.length ? "Backups and restores will work. Some extras will not." : "Everything works.")),
    h("ul.tests", null, r.steps.map((s) => h("li", null, mark(s.ok ? "good" : s.optional ? "warn" : "bad", s.name), h("div.quiet.small", null, s.ok || !s.optional ? s.detail : `Only needed for this feature: ${s.detail}`)))));
}
function command(text) {
  const c = h("code", null, text), b = h("button", { type: "button", onclick: async () => {
    try { await navigator.clipboard.writeText(c.textContent); b.textContent = "Copied"; } catch { getSelection().selectAllChildren(c); b.textContent = "Press Ctrl+C"; }
    setTimeout(() => { b.textContent = "Copy"; }, 2500);
  } }, "Copy");
  return { el: h("div.command", null, c, b), set: (t) => { c.textContent = t; } };
}
async function accountGuide(v) {
  const role = await get("/api/vcenter-role");
  const go1 = (s) => `cd ~\\Downloads\nUnblock-File .\\create-vcenter-role.ps1\n.\\create-vcenter-role.ps1 -Server ${s}`;
  const go2 = (s) => `Install-Module VCF.PowerCLI -Scope CurrentUser -AllowClobber\nImport-Module VMware.VimAutomation.Core\nSet-PowerCLIConfiguration -InvalidCertificateAction Prompt -Scope User -Confirm:$false\nConnect-VIServer ${s} -Credential (Get-Credential administrator@vsphere.local)\ncd ~\\Downloads\n.\\create-vcenter-role.ps1\nGet-VIPermission -Principal 'VSPHERE.LOCAL\\svc-vmbackup'\nDisconnect-VIServer -Confirm:$false`;
  const start = v?.host || "vcenter.example.lan", a = command(go1(start)), b = command(go2(start));
  const box = h("input", { id: "guide-host", type: "text", value: v?.host || "", placeholder: "vcenter.example.lan", spellcheck: "false", oninput: (e) => { const s = e.target.value.trim().replace(/[^A-Za-z0-9.:-]/g, "") || "vcenter.example.lan"; a.set(go1(s)); b.set(go2(s)); } });
  show("The vCenter account",
    h("p", null, "The account has its own role with only what backups and restores need, which is much less than an administrator has. It can still read and delete VMs."),
    h("p", null, h("b", null, "The easy way: "), v ? "choose Set up the account in the list. " : "choose Add vCenter. ", "You sign in as a vCenter administrator once, and this server does the rest. On the server itself, this does the same:"), command("sudo vmbackup add-vcenter").el,
    h("details", null, h("summary", null, "With a PowerShell script, if you do not want to type an administrator's password here"), h("ol.walk", null,
      h("li", null, h("b", null, "Add the user. "), "In vCenter, open Administration > Single Sign On > Users and Groups, choose the domain vsphere.local, and add ", h("code", null, "svc-vmbackup"), " with a long password."),
      h("li", null, h("b", null, "Download the script "), "to your Windows PC. ", h("a", { href: "/static/create-vcenter-role.ps1", download: "create-vcenter-role.ps1" }, "create-vcenter-role.ps1")),
      h("li", null, h("b", null, "Run it in PowerShell. "), "It installs VMware's PowerShell module if this PC has none, then asks for a vCenter administrator, which it uses once and does not save.",
        h("div.f", null, h("label", { for: "guide-host" }, "Your vCenter's address"), box), a.el),
      h("li", null, h("b", null, "Come back here. "), "Choose Add vCenter, sign in as ", h("code", null, "svc-vmbackup@vsphere.local"), ", and use Test sign-in to check every permission."))),
    h("details", null, h("summary", null, "If PowerShell refuses to run the script"), h("p", null, "Run this first, then try again. It lasts until you close the window."), command("Set-ExecutionPolicy -Scope Process RemoteSigned").el),
    h("details", null, h("summary", null, "Run each step yourself"), h("p", null, "The same thing without the shortcuts. For vCenter 7, install VMware.PowerCLI instead of VCF.PowerCLI."), b.el),
    h("details", null, h("summary", null, "Make the role by hand"), h("p", null, "Under Administration > Roles, make a role with these. Then give it to the account at the top of the inventory, with Propagate to children ticked."),
      table(["In vCenter", "Tick these", "Needed for"], role.map((r) => h("tr", null, td(r.group), td(r.names.join(", ")), td(r.use, r.optional && h("div.quiet.small", null, "Optional")))), "")));
}
async function editVC(x) {
  const own = x ? "" : (await get("/api/self")).uuid, make = (v) => !x && v.how === "make", have = (v) => !make(v);
  const certificate = async (f) => { const v = f.read(); f.inputs.fingerprint.el.value = (await post("/api/vcenters/fingerprint", { host: v.host, port: v.port })).fingerprint; };
  const r = await ask({ title: x ? `Edit ${x.name}` : "Add vCenter", label: x ? "Save vCenter" : "Connect", values: x, fields: [{ k: "name", label: "Name", value: "vCenter" }, { k: "host", label: "Address", ph: "vcenter.example.lan" }, { k: "port", label: "Port", type: "number", value: 443 },
    !x && { k: "how", label: "The account for backups", type: "select", options: [["make", "Make it for me"], ["have", "I have one already"]], hint: "This server signs in to vCenter with an account of its own, which may do much less than an administrator." },
    !x && { k: "admin", label: "vCenter administrator", value: "administrator@vsphere.local", show: make }, !x && { k: "admin_password", label: "Administrator's password", type: "password", auto: "off", show: make, hint: "Used once, to make the account, its role and its permissions. It is not saved." },
    !x && { k: "account", label: "Name for the new account", value: "svc-vmbackup", show: make, hint: "It gets a long random password, which this server keeps encrypted and renews before it expires." },
    { k: "user", label: "Account", ph: "svc-vmbackup@vsphere.local", show: have, hint: "With its domain. Not administrator, except for a first try." }, { k: "password", label: "Password", type: "password", auto: "new-password", show: have, hint: x ? "Leave empty to keep the current one. After you type one here, renewing it is up to you." : null },
    { k: "fingerprint", label: "Certificate SHA-256", hint: "Needed for vCenter's own self-signed certificate. Compare it with the one your browser shows for vCenter before you trust it." }, { k: "proxy_uuid", label: "This server's VM UUID", value: own, hint: "Filled in for you when the server knows it." }].filter(Boolean),
  extra: (f) => {
    const out = h("div.tested", { role: "status" });
    const test = btn("Test sign-in", async () => {
      const { name, how, admin, admin_password, account, ...v } = f.read();
      out.replaceChildren(h("p.quiet", null, "Testing..."));
      try { out.replaceChildren(testResult(await post("/api/vcenters/test", { ...v, id: x?.id ?? null }))); } catch (e) { out.replaceChildren(); throw e; }
      out.scrollIntoView({ block: "nearest" });
    });
    const how = f.inputs.how?.el, only = () => { test.hidden = !have(f.read()); }; how?.addEventListener("input", only); only();
    return h("div", null, h("p.row", null, btn("Read the certificate from vCenter", () => certificate(f)), test), out);
  },
  submit: async (all, f) => {
    const { how, admin, admin_password, account, user, password, ...v } = all;
    try {
      if (x) return await api("PUT", `/api/vcenters/${x.id}`, { ...v, user, password });
      if (how === "have") return await post("/api/vcenters", { ...v, user, password });
      const body = { ...v, admin, admin_password, account }, first = await post("/api/vcenters/setup", body);
      if (!first.exists) return first;
      const again = await ask({ title: `${first.user} exists already`, label: "Give it a new password", back: "Leave it alone", danger: true, intro: "To use it, this server gives it a new password. Anything else that signs in with it, such as another backup server, stops working until it has the new one.", submit: () => post("/api/vcenters/setup", { ...body, reset: true }) });
      if (!again) throw new Error("Nothing was changed. Choose another name for the account, or choose \"I have one already\".");
      return again;
    } catch (e) {
      if (!v.fingerprint && /certificate is not trusted/.test(e.message)) { await certificate(f); throw new Error("vCenter uses a certificate of its own. It is filled in now: compare it with the one your browser shows for vCenter, then press the button again."); }
      throw e;
    }
  } });
  if (!r) return;
  go("settings"); toast(x ? "vCenter saved" : "vCenter connected");
  if (r.test) show(`Connected as ${r.user}`, h("p", null, r.days === 0 ? "The account, its role and its permissions are ready." : "The account, its role and its permissions are ready. This server gives it a new password in time, so that backups do not stop when the old one expires."), testResult(r.test));
}
async function accountSetup(x) {
  const r = await ask({ title: `Set up the account of ${x.name}`, label: "Set it up", intro: `Makes the role complete and gives it to ${x.user} on everything, so that all backups and restores are allowed. If the account has another role there, this one takes its place.`, fields: [
    { k: "admin", label: "vCenter administrator", value: "administrator@vsphere.local" }, { k: "admin_password", label: "Administrator's password", type: "password", auto: "off", hint: "Used once. It is not saved." },
    { k: "reset", label: "Also give the account a new password", type: "check", value: !!x.account?.error, hint: "Also for an account that is locked, or whose password has expired. This server keeps it encrypted and renews it from then on. Anything else that signs in with this account stops working." }],
  submit: (v) => post(`/api/vcenters/${x.id}/setup`, v) });
  if (!r) return;
  go("settings"); show(`${r.user} is set up`, testResult(r.test));
}
const accountState = (a) => !a ? null : a.error ? h("div", null, mark("warn", "Its password was not renewed"), h("div.small.quiet", null, a.error, a.ends && ` It runs out about ${day(a.ends)}.`)) : h("div.small.quiet", null, a.next ? `This server renews its password, next about ${day(a.next)}` : "Its password does not expire");

window.addEventListener("hashchange", () => { const id = location.hash.slice(1); if (me && id && id !== page && page !== "point") go(id); });
// ---------------------------------------------------------------- search
// Everything a person might look for, as {label, sub, type, icon, words, run}. "words" are matched but not shown.
const FIELD_WORDS = { require_mfa: "2fa mfa totp authenticator login", four_eyes: "approval second person delete", maintenance_hour: "schedule retention purge", exclusions: "skip exclude ignore", nfs_address: "ip instant recovery", speed_mb: "throttle bandwidth limit slow", report: "daily weekly report email digest", syslog_host: "log siem audit" };
const groupName = (dn) => /^cn=((?:\\.|[^,])+)/i.exec(dn)?.[1].replaceAll("\\", "") || dn;
const directoryBody = (l) => ({ kind: l.kind, servers: l.servers, security: l.security, ca: l.ca, fingerprints: l.fingerprints, base: l.base, attribute: l.attribute, user: l.user, groups: l.groups });
async function editDirectory(l) {
  let f; const ad = (v) => v.kind === "ad", said = h("p.small", { role: "status" }), seen = h("p.small", { role: "status" });
  const body = (v) => ({ kind: v.kind, servers: v.servers, security: v.security, ca: v.trust === "ca" ? v.ca.join("\n") : "", fingerprints: v.trust === "pin" ? v.pins.map((x) => x.replace(/[^0-9a-f]/gi, "").toLowerCase()) : [], base: v.base, attribute: v.attribute || "uid", user: v.user, password: v.password, groups: Object.fromEntries(["admin", "restorer", "operator", "viewer"].map((k) => [k, v[`g_${k}`]]).filter((x) => x[1])) });
  const test = async () => { said.className = "small"; said.textContent = "Asking the directory..."; const v = f.read(); try { const r = await post("/api/ldap/try", { ...body(v), try_name: v.try_name, try_password: v.try_password });
    const who = r.name && `${r.name} ${r.role ? `gets the role ${r.role}` : "is in none of these groups and could not sign in"}.${r.disabled ? " The account is disabled." : ""}${r.password === undefined ? "" : r.password ? " The password is right." : ` The password was refused: ${r.said}.`}`;
    said.className = r.name && (!r.role || r.disabled || r.password === false) ? "small warn" : "small good"; said.textContent = `${r.server} answered, and every group was found. ${who || ""}`; } catch (e) { said.className = "small bad"; said.textContent = e.message; } };
  const group = (role, label, hint) => ({ k: `g_${role}`, label, value: l.groups?.[role], hint });
  const x = await ask({ title: "Sign in with a directory", label: "Test and save", proof: true, values: { ...l, password: "" }, extra: (y) => { f = y; return null; }, intro: "People then use the password they already have, and their groups decide what they may do. The accounts of this server keep working beside it.", fields: [
    { k: "g1", group: "Directory" },
    { k: "kind", label: "Kind", type: "select", options: [["ad", "Active Directory, or Samba as a domain controller"], ["ldap", "Another LDAP directory, such as OpenLDAP or FreeIPA"]] },
    { k: "servers", label: "Servers", type: "area", ph: "dc1.example.lan\ndc2.example.lan", hint: "One per line. The next one is asked when the first does not answer. Use the name that is in its certificate, not an address." },
    { k: "security", label: "Encryption", type: "select", options: [["ldaps", "LDAPS, port 636"], ["starttls", "StartTLS, port 389"]], hint: "Passwords are never sent without encryption." },
    { k: "trust", label: "Trust its certificate because", type: "select", value: l.ca ? "ca" : l.fingerprints?.length || !l.servers ? "pin" : "system", options: [["pin", "I compared it, and it is this exact one"], ["ca", "My own certificate authority signed it"], ["system", "A public authority signed it"]] },
    { k: "ca", label: "Your authority's certificate", type: "area", ph: "-----BEGIN CERTIFICATE-----", value: (l.ca || "").split("\n"), show: (v) => v.trust === "ca", hint: "Best for domain controllers, which get a new certificate every year. Only the certificate, never its key." },
    { k: "pins", label: "SHA-256 of each server's certificate", type: "area", value: l.fingerprints, show: (v) => v.trust === "pin", hint: "When a server gets a new certificate, sign-in stops until you read it again." },
    { k: "n1", show: (v) => v.trust === "pin", note: h("div", null, btn("Read the certificates", async () => { const v = f.read(), got = await post("/api/ldap/certificates", { servers: v.servers, security: v.security }); f.inputs.pins.el.value = got.map((c) => c.fingerprint).join("\n"); seen.replaceChildren("Compare these with the servers before you save.", ...got.map((c) => h("span.block", null, `${c.server}: ${c.issuer ? `from ${c.issuer}, ` : ""}${c.until ? `valid until ${new Date(c.until * 1000).toLocaleDateString()}` : ""}`))); }), seen) },
    { k: "g2", group: "Finding people" },
    { k: "base", label: "Look under", ph: "DC=example,DC=lan", hint: "The whole domain, or just the part that holds the people and groups." },
    { k: "attribute", label: "Sign-in name is in", value: "uid", show: (v) => !ad(v) },
    { k: "user", label: "Lookup account", ph: "vmbackup-lookup@example.lan", hint: "Only reads the directory. An ordinary account with no extra rights is enough. OpenLDAP needs its full name, such as cn=lookup,dc=example,dc=lan." },
    { k: "password", label: "Its password", type: "password", auto: "off", hint: l.has_password ? "Leave empty to keep the stored one. Needed again when the servers, the account or the certificate change." : "Stored encrypted and never shown again." },
    { k: "g3", group: "Who may do what", hint: "Type a group's name. In Active Directory, groups inside the group count too, but Domain Users does not work. Whoever is in several gets the strongest role, and whoever is in none stays out." },
    group("admin", "Administrators", "Optional. Whoever manages the directory can then make administrators here, and an attacker who takes over the domain could delete backups. Leave it empty to keep administrators on this server only."), group("restorer", "Restorers, who can also restore"), group("operator", "Operators, who can also run jobs"), group("viewer", "Viewers, who can only look"),
    { k: "g4", group: "Try it with a person" }, { k: "try_name", label: "User name" }, { k: "try_password", label: "Password", type: "password", auto: "off", hint: "Optional, and not stored. Without it, only the role is looked up." }, { k: "n2", note: h("div", null, btn("Test", test), said) }],
  submit: ({ proof, ...v }) => api("PUT", "/api/ldap", { ...body(v), proof }) });
  if (x) { toast("Directory sign-in is on"); tab = "users"; go("settings"); }
}
const TAB_WORDS = { nas: "keep nas on awake truenas power off shut down night nas-power ipmi sleep energy wait", line: "failover wan second secondary backup lte 5g mobile starlink isp provider ipinfo public ip address dynamic dns ddns pfsense", checkup: "hardening best practice", vcenter: "esxi host vsphere powershell account permissions", guest: "credentials windows sql exchange", alerts: "notifications notify push message", users: "people roles admin operator viewer ldap active directory ad domain sso", updates: "version upgrade release changelog windows app download", approvals: "four eyes request", snapshots: "consolidate datastore", audit: "history log who" };
async function searchItems() {
  const some = (path, admin) => !admin || can("admin") ? get(path).catch(() => []) : [];
  const [vms, points, jobs, repos, agents, runs, vcs, users, creds, settings, alerts] = await Promise.all([some("/api/vms"), some("/api/points"), some("/api/jobs"), some("/api/repos"), some("/api/agents"), some("/api/runs?limit=60"), some("/api/vcenters", true), some("/api/users", true), some("/api/creds", true), some("/api/settings", true), some("/api/alerts", true)]);
  const by = Map.groupBy(points, (p) => p.vm_key), setting = (id) => () => { tab = id; go("settings"); }, admin = can("admin");
  const known = new Map(vms.map((v) => [v.key, v]));
  const machines = [...new Set([...known.keys(), ...by.keys()])].map((k) => ({ k, vm: known.get(k) || null, pts: by.get(k) || [], name: known.get(k)?.name || by.get(k)[0].vm_name }));
  return [
    ...machines.map((m) => ({ type: "VM", icon: "vms", label: m.name, sub: [m.vm?.guest || (!m.k.startsWith("agent-") && !m.vm && vms.length ? "No longer in vCenter" : ""), m.pts.length ? `${plural(m.pts.length, "restore point")}, newest ${ago(m.pts[0].created)}` : "No backup yet"].filter(Boolean).join(". "), words: `virtual machine ${m.vm?.path || ""} ${m.vm?.vcenter_name || ""}`, run: () => go("point", m.k, m.vm) })),
    ...(can("restore") ? machines : []).map((m) => ({ ...m, good: m.pts.find((p) => p.kind !== "damaged") })).filter((m) => m.good).map((m) => ({ type: "Action", icon: "back", label: `Restore ${m.name}`, sub: `From ${when(m.good.created)}`, words: "recover roll back files", late: true, run: () => restoreMenu(m.good, pointRef(m.good), m.vm) })),
    ...(can("restore") ? machines : []).map((m) => ({ ...m, good: m.pts.find((p) => p.kind !== "damaged") })).filter((m) => m.good).map((m) => ({ type: "Action", icon: "files", label: `Files in ${m.name}`, sub: `From ${when(m.good.created)}`, words: "browse view open folder download restore file", late: true, run: () => openFiles(m.good, pointRef(m.good)) })),
    ...(can("run") ? machines : []).filter((m) => m.vm && !m.vm.excluded).map((m) => ({ type: "Action", icon: "play", label: `Back up ${m.name} now`, words: "run start quick", late: true, run: () => backupNow(m.vm) })),
    ...PAGES.filter((p) => !p[2] || can(p[2])).map(([id, label]) => ({ type: "Page", icon: id, label, words: { live: "restore replica instant failover", activity: "runs history log failed", server: "resource monitor cpu processor memory ram network disk load performance usage", reports: "generate report pdf excel xlsx csv print export monthly summary success rate", goals: "recovery point time objective sla default defaults backup settings overdue", repos: "storage nas nfs smb share truenas", jobs: "schedule backup" }[id] || "", run: () => go(id) })),
    { type: "Page", icon: "user", label: "Account", sub: "Your password and two-factor sign-in", words: "2fa mfa change password profile", run: () => go("account") },
    ...jobs.map((j) => ({ type: "Job", icon: "jobs", label: j.name, sub: `${scheduleText(j.schedule)}${j.enabled ? "" : ", paused"}`, words: `backup ${j.vms.map((k) => known.get(k)?.name || "").join(" ")}`, run: () => admin ? go("jobs").then(() => editJob(j)) : go("jobs") })),
    ...repos.filter((r) => !r.error && (admin || r.offsite.enabled)).map((r) => ({ type: "Action", icon: "globe", label: r.offsite.enabled ? `Offsite copy of ${r.name}` : `Copy ${r.name} to another NAS`, words: "offsite remote wan internet wireguard tailscale vpn second site replicate bring back", run: async () => { await go("repos"); return offsite(r); } })),
    ...repos.map((r) => ({ type: "Repository", icon: "repos", label: r.name, sub: r.error ? "Not available" : `${fmt(r.free)} free`, words: `storage ${r.path} ${r.share ? `${r.share.host} ${r.share.share} ${r.share.kind} nas` : ""}`, run: () => go("repos") })),
    ...agents.map((a) => ({ type: "Agent", icon: "agents", label: a.name, sub: a.info.os || "Not enrolled yet", words: "guest physical", run: () => go("agents") })),
    ...(admin ? [["New job", "jobs", "create add backup schedule", () => editJob()], ["Add repository", "repos", "create new nas nfs smb share storage", () => addRepo()], ["Add vCenter", "settings", "connect esxi", () => { setting("vcenter")(); return editVC(); }], ["Check for updates", "settings", "upgrade version", setting("updates")], ["Connect an uptime monitor", "settings", "uptime kuma health check prometheus", async () => { setting("alerts")(); monitorAddress(settings); }], ["Change RPO and RTO", "goals", "recovery point time objective default defaults backup settings retention schedule", async () => { const g = await get("/api/goals"); go("goals"); return editGoals(g); }], ["How many days backups are kept here", "goals", "retention keep local global general default expire delete old", () => goalField("r_days")], ["How many days backups are kept on the remote copy", "goals", "retention keep offsite nas global general default expire delete old", () => goalField("remote_days")], ["Sign in with Active Directory or LDAP", "user", "directory domain ldaps openldap freeipa samba groups sso", async () => { setting("users")(); return editDirectory(await get("/api/ldap")); }], ["Send a test alert", "settings", "email webhook notification message", () => testAlerts()], ["Add an alert", "bell", "notification notify", () => { setting("alerts")(); addAlert(); }]] : []).map(([label, ic, words, run]) => ({ type: "Action", icon: ic, label, words, run })),
    ...(admin ? TABS.map(([id, label]) => ({ type: "Settings", icon: "settings", label, words: TAB_WORDS[id] || "", run: setting(id) })) : []),
    ...(admin && !Array.isArray(settings) ? (() => { let group = ""; return [...generalFields(vms).map((f) => ({ ...f, in: "general" })), { group: "Summary" }, ...summaryFields().map((f) => ({ ...f, in: "alerts" }))].flatMap((f) => { if (f.group) { group = f.group; return []; } return [{ type: "Setting", icon: "settings", label: f.label, sub: f.in === "alerts" ? "Alerts" : group || "General", words: `${FIELD_WORDS[f.k] || ""} ${f.hint || ""}`, run: async () => { setting(f.in)(); await (f.in === "alerts" ? editSummary(settings, f.k) : editGeneral(settings, vms, f.k)); } }]; }); })() : []),
    ...(admin ? [{ type: "Setting", icon: "settings", label: "Server time", sub: "General", words: "clock time zone timezone ntp hour utc date", run: () => { setting("general")(); return editClock(); } }] : []),
    ...(admin ? [["Restore points to keep", "retention days weekly monthly gfs"], ["Lock restore points against deletion", "immutable immutability ransomware worm"], ["When backups run", "schedule time daily interval"]].map(([label, words]) => ({ type: "Setting", icon: "jobs", label, sub: "Set in each job", words, run: () => go("jobs") })) : []),
    ...(admin ? SERVICES.filter((x) => x.id !== "webhook").map((x) => ({ type: "Setting", icon: x.icon, label: `Alerts to ${x.label}`, sub: x.text, words: "notification notify push webhook smtp message", run: () => { setting("alerts")(); return editAlert(x); } })) : []),
    ...alerts.map((c) => ({ type: "Alert", icon: SERVICES.find((x) => x.id === c.kind).icon, label: c.name, sub: c.enabled ? LEVEL[c.level] : "Off", words: `notification ${c.kind}`, run: () => { setting("alerts")(); return editAlert(SERVICES.find((x) => x.id === c.kind), c); } })),
    ...vcs.map((v) => ({ type: "vCenter", icon: "settings", label: v.name, sub: v.host, words: `vsphere ${v.user}`, run: setting("vcenter") })),
    ...users.map((u) => ({ type: "User", icon: "user", label: u.name, sub: u.role, words: "account person", run: setting("users") })),
    ...creds.map((c) => ({ type: "Guest account", icon: "user", label: c.name, sub: c.user, words: "credential", run: setting("guest") })),
    ...runs.map((r) => ({ type: "Activity", icon: "activity", label: r.title, sub: `${STATE[r.status]?.[0] || r.status}, ${ago(r.started)}`, words: `run ${r.kind} ${r.status}`, late: true, run: () => watchRun(r.id) })),
  ];
}
// Every word typed must appear. What starts with it comes first, then a word that starts with it, then hidden words.
function findItems(items, text) {
  const want = text.toLowerCase().split(/\s+/).filter(Boolean);
  const score = (x) => {
    const label = x.label.toLowerCase(), all = `${label} ${x.type} ${x.sub || ""} ${x.words || ""}`.toLowerCase();
    if (!want.every((w) => all.includes(w))) return 0;
    return (label.startsWith(want.join(" ")) ? 8 : 0) + (want.every((w) => label.split(/[^a-z0-9]+/).some((l) => l.startsWith(w))) ? 4 : 0) + (want.every((w) => label.includes(w)) ? 2 : 0) + (x.late ? 0 : 1) + 1;
  };
  return items.map((x, i) => [score(x), i, x]).filter((x) => x[0]).sort((a, b) => b[0] - a[0] || a[1] - b[1]).map((x) => x[2]);
}
function openSearch() {
  if (!me || $("dialog[open]") || !$("#main")) return;
  let items = null, found = [], at = 0;
  const list = h("div.found-list", { role: "listbox", id: "found", "aria-label": "Results" }), note = h("p.quiet.small", { role: "status" }, "Loading...");
  const move = (n) => { at = Math.max(0, Math.min(found.length - 1, n)); [...list.children].forEach((o, i) => o.setAttribute("aria-selected", String(i === at))); if (found.length) { list.children[at].scrollIntoView({ block: "nearest" }); box.setAttribute("aria-activedescendant", `hit-${at}`); } else box.removeAttribute("aria-activedescendant"); };
  const open = async (x) => { d.close(); try { await x.run(); } catch (e) { toast(e.message); } };
  const draw = () => {
    if (!items) return;
    const text = box.value.trim(), hits = text ? findItems(items, text) : items.filter((x) => x.type === "Page" || (x.type === "Action" && !x.late));
    found = hits.slice(0, 40);
    note.textContent = !found.length ? `Nothing matches "${text}".` : hits.length > 40 ? `The first 40 of ${hits.length}. Type more to narrow it down.` : text ? plural(hits.length, "result") : "Type a name, a setting or what you want to do.";
    list.replaceChildren(...found.map((x, i) => h("div.hit", { role: "option", id: `hit-${i}`, onclick: () => open(x), onmousemove: () => at !== i && move(i) }, icon(x.icon), h("span", null, h("b", null, x.label), x.sub && h("span.small.quiet", null, x.sub)), h("span.kind.small.quiet", null, x.type))));
    move(0);
  };
  const box = h("input", { type: "search", role: "combobox", "aria-expanded": "true", "aria-controls": "found", "aria-label": "Search", placeholder: "Search VMs, jobs, settings and more", autocomplete: "off", spellcheck: "false", oninput: draw, onkeydown: (e) => {
    const step = { ArrowDown: 1, ArrowUp: -1, PageDown: 8, PageUp: -8 }[e.key];
    if (step) { e.preventDefault(); move(at + step); } else if (e.key === "Enter") { e.preventDefault(); if (found[at]) open(found[at]); }
  } });
  const d = h("dialog.finder", { "aria-label": "Search", onclick: (e) => e.target === d && d.close() }, h("div.finder-in", null, box, note, list));
  d.addEventListener("close", () => d.remove()); document.body.append(d); d.showModal(); box.focus();
  searchItems().then((x) => { items = x; draw(); }, (e) => { note.textContent = e.message; });
}
document.addEventListener("keydown", (e) => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName);
  if (((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "k") || (e.key === "/" && !typing && !e.ctrlKey && !e.metaKey && !e.altKey)) { if (me && $("#main") && !$("dialog[open]")) { e.preventDefault(); openSearch(); } }
});

start().catch((e) => gate(h("div.box", null, h("h1", null, "Cannot reach the server"), h("p", null, e.message))));
