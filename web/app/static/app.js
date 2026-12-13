"use strict";

const REFRESH_MS = 20000;
const $ = (s) => document.querySelector(s);

function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) n.append(k instanceof Node ? k : String(k));
  return n;
}

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  let res, data;
  try {
    res = await fetch(path, opts);
  } catch {
    return { ok: false, message: "Can't reach the control page. Is Tailscale on?" };
  }
  try { data = await res.json(); } catch { data = {}; }
  if (!res.ok && data.ok === undefined) data.ok = false;
  if (!res.ok && !data.message) data.message = data.detail ? String(data.detail) : `Something went wrong (${res.status}).`;
  return data;
}

// Drawn icon instead of the ⏻ character, which many phone fonts lack.
function powerIcon() {
  const s = el("span", { class: "ico", "aria-hidden": "true" });
  s.innerHTML = '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" ' +
    'stroke-width="2.5" stroke-linecap="round"><path d="M12 3v8"/><path d="M6.3 6.3a8 8 0 1 0 11.4 0"/></svg>';
  return s;
}

let toastTimer;
function toast(msg, isErr = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "show" + (isErr ? " err" : "");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.className = ""), isErr ? 6000 : 3500);
}

function confirmBox(title, text, okLabel) {
  const d = $("#confirm");
  $("#confirm-title").textContent = title;
  $("#confirm-text").textContent = text;
  $("#confirm-ok").textContent = okLabel;
  d.returnValue = "";
  d.showModal();
  return new Promise((resolve) => d.addEventListener("close", () => resolve(d.returnValue === "ok"), { once: true }));
}

async function busy(btn, fn) {
  if (btn.disabled) return;
  btn.disabled = true;
  btn.classList.add("busy");
  try { return await fn(); } finally { btn.disabled = false; btn.classList.remove("busy"); }
}

function report(r, fallback) {
  toast(r.message || fallback, r.ok === false);
  return r.ok !== false;
}

function fmtUptime(s) {
  if (s == null) return "";
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
}

// ---------- one card per PC ----------

class PcCard {
  constructor(pc) {
    this.pc = pc;
    this.base = `/api/pcs/${encodeURIComponent(pc.id)}`;
    this.build();
  }

  build() {
    const { name } = this.pc;
    this.dot = el("span", { class: "dot" });
    this.sub = el("div", { class: "sub" }, "Checking…");
    this.chips = el("div", { class: "chips" });
    this.services = el("div", { class: "chips" });

    const offBtn = el("button", { class: "btn primary", onclick: (e) => this.display(e.currentTarget, "off") }, "🌙 Screens off");
    const onBtn = el("button", { class: "btn", onclick: (e) => this.display(e.currentTarget, "on") }, "☀️ Screens on");

    this.blockersBody = el("div");
    const whyBtn = el("button", { class: "btn wide", onclick: (e) => this.loadBlockers(e.currentTarget) },
      "🤔 Why won't my screen turn off?");

    this.rcBody = el("div", {}, el("p", { class: "muted small" }, "Loading folders…"));
    const rc = el("details", { class: "needs-online", ontoggle: (e) => e.currentTarget.open && this.loadRc() },
      el("summary", {}, "🤖 Claude Remote Control"), this.rcBody);

    const power = el("details", { class: "needs-online" },
      el("summary", {}, powerIcon(), " Restart / shut down"),
      el("div", { class: "row" },
        el("button", { class: "btn", onclick: (e) => this.power(e.currentTarget, "reboot") }, "Restart"),
        el("button", { class: "btn danger", onclick: (e) => this.power(e.currentTarget, "shutdown") }, "Shut down")));

    // Wake button: only for wired PCs with a MAC set, only shown while the PC is off.
    this.wakeRow = this.pc.can_wake ? el("div", { class: "wake-row" },
      el("button", { class: "btn wake wide", onclick: (e) => this.wake(e.currentTarget) }, "⏰ Wake up " + name)) : null;

    this.root = el("section", { class: "card offline" },
      el("div", { class: "card-head" }, this.dot, el("h2", {}, name)),
      this.sub, this.wakeRow, this.chips, this.services,
      el("div", { class: "row needs-online" }, offBtn, onBtn),
      el("div", { class: "needs-online" }, whyBtn, this.blockersBody),
      rc, power);
  }

  async refresh() {
    const r = await api(`${this.base}/overview`);
    const online = !!r.online;
    this.root.classList.toggle("offline", !online);
    this.dot.className = "dot " + (online ? "on" : "off");
    this.chips.replaceChildren();
    this.services.replaceChildren();
    if (!online) {
      this.sub.textContent = r.message || "Offline";
      return;
    }
    const s = r.status;
    if (!s) {
      this.sub.textContent = r.message || "Online, but status didn't load.";
      return;
    }
    this.sub.textContent = `Online · up ${fmtUptime(s.uptime_seconds)}`;
    const t = s.temps || {};
    const temp = (label, v) => v == null ? null :
      el("span", { class: "chip" + (v >= 80 ? " hot" : "") }, `${label} ${Math.round(v)}°`);
    this.chips.append(
      ...[temp("CPU", t.cpu_c), temp("GPU", t.gpu_c), temp("NVMe", t.nvme_c)].filter(Boolean),
      s.cpu_percent != null ? el("span", { class: "chip" }, `CPU ${Math.round(s.cpu_percent)}%`) : "",
      s.memory_percent != null ? el("span", { class: "chip" }, `RAM ${Math.round(s.memory_percent)}%`) : "");
    for (const svc of s.services || []) {
      const port = svc.port ? ` :${svc.port}` : "";
      const label = svc.running ? `${svc.name} running${port}` : `${svc.name} stopped`;
      this.services.append(el("span", { class: "chip " + (svc.running ? "run" : "stop") }, label));
    }
  }

  async wake(btn) {
    await busy(btn, async () => {
      const r = await api(`${this.base}/wake`, {});
      if (!report(r, "Wake signal sent.")) return;
      this.sub.textContent = "Waking up… (this can take a minute)";
      this.watchForWake();
    });
  }

  // Check every 5 s for up to 2 minutes so the card flips to online without waiting for the 20 s refresh.
  watchForWake() {
    clearInterval(this.wakeTimer);
    const until = Date.now() + 120000;
    this.wakeTimer = setInterval(async () => {
      await this.refresh();
      if (!this.root.classList.contains("offline")) {
        clearInterval(this.wakeTimer);
        toast(`${this.pc.name} is awake.`);
      } else if (Date.now() > until) {
        clearInterval(this.wakeTimer);
        toast(`${this.pc.name} hasn't answered after 2 minutes. It may still be starting, or wake-on-LAN isn't on.`, true);
      } else {
        this.sub.textContent = "Waking up… (this can take a minute)";
      }
    }, 5000);
  }

  async display(btn, state) {
    await busy(btn, async () => report(await api(`${this.base}/display`, { state }), "Done."));
  }

  async loadBlockers(btn) {
    await busy(btn, async () => {
      const r = await api(`${this.base}/blockers`);
      if (r.ok === false) return report(r);
      const items = r.items || [];
      const real = items.filter((i) => !i.harmless);
      const harmless = items.filter((i) => i.harmless);
      const row = (i) => el("div", { class: "item" + (i.harmless ? " harmless" : "") },
        el("b", {}, `${i.who}${i.why ? ` (${i.why})` : ""}`),
        el("span", { class: "small" }, i.what_plain || i.what || ""),
        i.source === "kde" ? el("span", { class: "small muted" }, " · KDE") : "");
      this.blockersBody.replaceChildren(el("div", { class: "panel" },
        el("p", { class: "verdict " + (r.screen_off_blocked ? "bad" : "good") },
          r.summary || (r.screen_off_blocked ? "Something is keeping the screen on." : "Nothing is blocking the screen from turning off.")),
        real.map(row),
        harmless.length ? el("details", {}, el("summary", { class: "small muted" }, `${harmless.length} harmless system item(s)`), harmless.map(row)) : "",
        (r.errors || []).length ? el("p", { class: "small muted" }, "Couldn't check everything: " + r.errors.join("; ")) : "",
        el("button", { class: "btn wide", onclick: () => this.blockersBody.replaceChildren() }, "Hide")));
    });
  }

  async loadRc() {
    const r = await api(`${this.base}/rc`);
    if (r.ok === false) {
      this.rcBody.replaceChildren(el("p", { class: "muted small" }, r.message));
      return;
    }
    const folders = r.folders || [];
    const select = el("select", { "aria-label": "Project folder" },
      folders.length ? folders.map((f) => el("option", { value: f.path }, f.name)) : el("option", { value: "" }, "No folders found"));
    const start = el("button", { class: "btn primary wide", disabled: !folders.length,
      onclick: (e) => this.startRc(e.currentTarget, select.value) }, "Start Remote Control here");
    this.rcResult = el("div");
    const live = (r.sessions || []).filter((s) => s.state !== "exited");
    this.rcBody.replaceChildren(
      el("p", { class: "muted small" }, "Pick a project folder, then open the link in the Claude app."),
      select, el("div", { class: "row" }, start), this.rcResult,
      live.length ? el("p", { class: "small muted" }, "Running now:") : "",
      ...live.map((s) => this.sessionBox(s)));
  }

  sessionBox(s) {
    const folder = (s.folder || "").split("/").filter(Boolean).pop() || s.id;
    return el("div", { class: "session" },
      el("b", {}, folder), el("span", { class: "small muted" }, ` · ${s.state}`),
      el("div", { class: "row" },
        s.url ? el("a", { class: "btn link", href: s.url, target: "_blank", rel: "noopener" }, "Open in Claude") : "",
        el("button", { class: "btn", onclick: (e) => this.stopRc(e.currentTarget, s.id) }, "Stop")),
      !s.url && (s.output_tail || []).length ? el("pre", { class: "tail" }, s.output_tail.slice(-6).join("\n")) : "");
  }

  async startRc(btn, folder) {
    if (!folder) return;
    this.rcResult.replaceChildren(el("p", { class: "small muted" }, "Starting Claude… this can take up to 30 seconds."));
    await busy(btn, async () => {
      const r = await api(`${this.base}/rc/start`, { folder });
      report(r, r.ok === false ? "Couldn't start." : "Started.");
      await this.loadRc();
      if (r.session && r.session.url) {
        this.rcResult.replaceChildren(el("div", { class: "panel" },
          el("p", { class: "verdict good" }, "Ready! Tap to open:"),
          el("a", { class: "btn link wide", href: r.session.url, target: "_blank", rel: "noopener" }, "Open in Claude"),
          el("button", { class: "btn wide", style: "margin-top:8px",
            onclick: () => navigator.clipboard?.writeText(r.session.url).then(() => toast("Link copied.")) }, "Copy link")));
      } else if (r.ok !== false) {
        this.rcResult.replaceChildren(el("p", { class: "small muted" }, "No link yet. Close and reopen this section in a few seconds."));
      }
    });
  }

  async stopRc(btn, id) {
    await busy(btn, async () => {
      report(await api(`${this.base}/rc/stop`, { session: id }), "Stopped.");
      await this.loadRc();
    });
  }

  async power(btn, action) {
    const name = this.pc.name;
    const words = action === "reboot"
      ? [`Restart ${name}?`, `${name} will restart in a few seconds. Unsaved work will be lost.`, "Restart"]
      : [`Shut down ${name}?`, this.pc.can_wake
          ? `${name} will turn off. You can turn it back on with the Wake button here.`
          : `${name} will turn off. You'll need to press its power button to turn it back on.`, "Shut down"];
    if (!(await confirmBox(...words))) return;
    await busy(btn, async () => report(await api(`${this.base}/power`, { action, confirm: true }), "Done."));
    setTimeout(() => this.refresh(), 8000);
  }
}

// ---------- page ----------

let cards = [];

async function refreshAll() {
  await Promise.all(cards.map((c) => c.refresh()));
}

async function init() {
  const r = await api("/api/pcs");
  const probs = $("#problems");
  probs.replaceChildren(...(r.problems || []).map((p) => el("div", { class: "problem" }, p)));
  if (r.ok === false) probs.append(el("div", { class: "problem" }, r.message));
  cards = (r.pcs || []).map((pc) => new PcCard(pc));
  $("#pcs").replaceChildren(...cards.map((c) => c.root));
  if (!cards.length && r.ok !== false) $("#pcs").append(el("p", { class: "muted center" }, "No PCs set up yet."));
  refreshAll();
}

$("#refresh").addEventListener("click", (e) => busy(e.currentTarget, refreshAll));
setInterval(() => { if (!document.hidden) refreshAll(); }, REFRESH_MS);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshAll(); });
init();
