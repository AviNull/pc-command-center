"use strict";

const REFRESH_MS = 20000;
const API_TIMEOUT_MS = 70000;
const $ = (s) => document.querySelector(s);

function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat())
    if (k !== null && k !== undefined && k !== false) n.append(k instanceof Node ? k : String(k));
  return n;
}

async function api(path, body) {
  const opts =
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        };
  // Never wait forever: the slowest real request (starting Claude or an app) takes under a minute.
  if (window.AbortSignal?.timeout) opts.signal = AbortSignal.timeout(API_TIMEOUT_MS);
  let res, data;
  try {
    res = await fetch(path, opts);
  } catch {
    pageReachable(false);
    return { ok: false, unreachable: true, message: "Can't reach the control page. Is Tailscale on?" };
  }
  pageReachable(true);
  try {
    data = await res.json();
  } catch {
    data = {};
  }
  if (!res.ok && data.ok === undefined) data.ok = false;
  if (!res.ok && !data.message)
    data.message = data.detail ? String(data.detail) : `Something went wrong (${res.status}).`;
  return data;
}

// Banner across the top while the phone can't reach the control page at all.
// The PC cards keep their last known state (greyed, with "last checked") instead of claiming the PCs are off.
let lastPageContact = null;
function pageReachable(ok) {
  const bar = $("#netbar");
  if (ok) {
    lastPageContact = new Date();
    bar.hidden = true;
    return;
  }
  bar.textContent = lastPageContact
    ? `Can't reach the control page (last contact ${fmtClock(lastPageContact)}). Is Tailscale on? Tap ↻ to try again.`
    : "Can't reach the control page. Is Tailscale on? Tap ↻ to try again.";
  bar.hidden = false;
}

function fmtClock(d) {
  return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

// Small line icons for the menu rows (drawn, because phone fonts lack symbols like ⏻).
const ICONS = {
  timer: '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2.5 2M9 2h6"/>',
  drive: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M7 15h.01M11 15h6"/>',
  claude: '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M7 9l3 2-3 2M12 13h4M9 21h6"/>',
  power: '<path d="M12 3v8"/><path d="M6.3 6.3a8 8 0 1 0 11.4 0"/>',
};
function icon(name) {
  const s = el("span", { class: "ico", "aria-hidden": "true" });
  s.innerHTML =
    '<svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" ' +
    `stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`;
  return s;
}

// Quiet list row used as a <summary>: icon, label, optional note on the right, chevron.
function menuSummary(iconName, label, right) {
  return el("summary", { class: "mrow" }, icon(iconName), el("span", { class: "l" }, label), right || "");
}

let toastTimer;
function toast(msg, isErr = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = `show${isErr ? " err" : ""}`;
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
  try {
    return await fn();
  } finally {
    btn.disabled = false;
    btn.classList.remove("busy");
  }
}

function report(r, fallback) {
  toast(r.message || fallback, r.ok === false);
  return r.ok !== false;
}

function fmtLeft(s) {
  s = Math.max(0, Math.round(s));
  const h = Math.floor(s / 3600),
    m = Math.floor((s % 3600) / 60),
    sec = s % 60;
  const mm = h ? String(m).padStart(2, "0") : String(m);
  return `${h ? `${h}:` : ""}${mm}:${String(sec).padStart(2, "0")}`;
}

const TIMER_PRESETS = [5, 10, 15, 30, 60];

function fmtGb(gb) {
  if (gb == null) return "?";
  if (gb >= 1000) return `${(gb / 1024).toFixed(gb >= 10240 ? 0 : 1)} TB`;
  return `${gb >= 100 ? Math.round(gb) : gb.toFixed(1).replace(/\.0$/, "")} GB`;
}

function fmtUptime(s) {
  if (s == null) return "";
  const d = Math.floor(s / 86400),
    h = Math.floor((s % 86400) / 3600),
    m = Math.floor((s % 3600) / 60);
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
    this.sub = el("span", { class: "sub" }, "Checking…");
    // 3×2 grid of numbers, filled by refresh().
    this.stats = el("div", { class: "stats needs-online", hidden: true });
    // GPU and disk watch: drive warnings, GPU meter, and a fold-out list of drives.
    this.driveWarn = el("div");
    this.gpuBox = el("div");
    this.drivesRight = el("span", { class: "r" });
    this.drivesBody = el("div", { class: "fold" });
    this.drivesBox = el(
      "details",
      { class: "mrow-wrap needs-online", hidden: true },
      menuSummary("drive", "Drives", this.drivesRight),
      this.drivesBody,
    );
    this.services = el("div", { class: "apps" });
    this.appMsg = el("div");

    // Screen state + the big quick button live on the PC's tile at the top of the page.
    this.tileState = el("span", { class: "tile-state" }, "Checking…");
    this.tileStats = el("span", { class: "tile-stats" });
    this.tileDot = el("span", { class: "dot" });
    this.tileOff = el(
      "button",
      { class: "btn big primary", hidden: true, onclick: (e) => this.display(e.currentTarget, "off") },
      "Screens off",
    );
    this.tileOn = el(
      "button",
      { class: "btn big", hidden: true, onclick: (e) => this.display(e.currentTarget, "on") },
      "Screens on",
    );
    this.tileWake = this.pc.can_wake
      ? el("button", { class: "btn big wake", hidden: true, onclick: (e) => this.wake(e.currentTarget) }, "Wake up")
      : "";
    this.tileTimer = el("span", { class: "tile-timer", hidden: true });
    this.tile = el(
      "div",
      {
        class: "tile offline",
        role: "button",
        tabindex: "0",
        "aria-label": `Show ${name} details`,
        onclick: (e) => !e.target.closest("button") && selectPc(this.pc.id),
        onkeydown: (e) => e.key === "Enter" && e.target === e.currentTarget && selectPc(this.pc.id),
      },
      el("div", { class: "tile-name" }, this.tileDot, el("b", {}, name)),
      this.tileState,
      this.tileStats,
      this.tileTimer,
      el("div", { class: "tile-btns" }, this.tileOff, this.tileOn, this.tileWake),
    );
    // Only used when screens are partly on or can't be read: names which screen is which.
    this.screenLine = el("div", { class: "needs-online" });
    // Timer: countdown + Cancel while running (in the card), presets in the menu row.
    this.timerRun = el("div", { class: "needs-online" });
    this.timerBox = el("div", { class: "fold" });
    this.timerDetails = el(
      "details",
      { class: "mrow-wrap needs-online", hidden: true },
      menuSummary("timer", "Screens off later"),
      this.timerBox,
    );

    this.blockersBody = el("div");
    const whyBtn = el(
      "button",
      { class: "linkish quiet needs-online", onclick: (e) => this.loadBlockers(e.currentTarget) },
      "Why won't the screen turn off?",
    );

    this.rcBody = el("div", { class: "fold" }, el("p", { class: "muted small" }, "Loading folders…"));
    const rc = el(
      "details",
      { class: "mrow-wrap needs-online", ontoggle: (e) => e.currentTarget.open && this.loadRc() },
      menuSummary("claude", "Claude Remote Control"),
      this.rcBody,
    );

    const power = el(
      "details",
      { class: "mrow-wrap needs-online" },
      menuSummary("power", "Restart or shut down"),
      el(
        "div",
        { class: "row fold" },
        el("button", { class: "btn", onclick: (e) => this.power(e.currentTarget, "reboot") }, "Restart"),
        el("button", { class: "btn danger", onclick: (e) => this.power(e.currentTarget, "shutdown") }, "Shut down"),
      ),
    );

    // Wake button: only for wired PCs with a MAC set, only shown while the PC is off.
    this.wakeRow = this.pc.can_wake
      ? el(
          "div",
          { class: "wake-row" },
          el("button", { class: "btn wake wide", onclick: (e) => this.wake(e.currentTarget) }, `Wake up ${name}`),
        )
      : null;

    this.root = el(
      "section",
      { class: "detail offline", "aria-label": name },
      el("div", { class: "detail-head" }, el("h2", {}, this.dot, name), this.sub, whyBtn),
      this.blockersBody,
      this.wakeRow,
      this.driveWarn,
      this.screenLine,
      this.timerRun,
      this.stats,
      this.gpuBox,
      this.services,
      this.appMsg,
      el("div", { class: "menu" }, this.timerDetails, this.drivesBox, rc, power),
    );
  }

  // The tile's quick button: the opposite of what the screens are doing now (both when unsure),
  // or Wake while the PC is off.
  setTile(cls, state, show) {
    this.tile.className = `tile ${cls}${this.tile.classList.contains("sel") ? " sel" : ""}`;
    this.tileState.textContent = state;
    this.tileOff.hidden = !(show === "off" || show === "both");
    this.tileOn.hidden = !(show === "on" || show === "both");
    if (this.tileWake) this.tileWake.hidden = show !== "wake";
    this.tile.classList.toggle("two", show === "both");
  }

  async refresh() {
    // Refreshes can overlap (timer, wake watch, ↻). Only the newest answer may draw the card.
    this.seq = (this.seq || 0) + 1;
    const seq = this.seq;
    const r = await api(`${this.base}/overview`);
    if (seq !== this.seq) return;
    if (r.unreachable) {
      // The phone lost the control page, not the PC: keep what we last saw, marked as old.
      this.root.classList.add("stale");
      this.tile.classList.add("stale");
      this.dot.className = this.tileDot.className = "dot";
      this.sub.textContent = this.lastSeen
        ? `Not updated since ${fmtClock(this.lastSeen)} (can't reach the control page)`
        : "Can't reach the control page.";
      this.tileState.textContent = this.lastSeen ? `Old: ${fmtClock(this.lastSeen)}` : "Can't reach";
      return;
    }
    this.root.classList.remove("stale");
    this.tile.classList.remove("stale");
    this.lastSeen = new Date();
    const online = !!r.online;
    this.root.classList.toggle("offline", !online);
    this.dot.className = this.tileDot.className = `dot ${online ? "on" : "off"}`;
    this.services.replaceChildren();
    if (!online || !r.status) {
      this.screenLine.replaceChildren();
      this.gpuBox.replaceChildren();
      this.driveWarn.replaceChildren();
      this.stats.hidden = true;
      this.tileStats.replaceChildren();
    }
    if (!online) {
      this.sub.textContent = r.message || "Offline";
      this.setTile("down", "Offline", this.pc.can_wake ? "wake" : null);
      return;
    }
    const s = r.status;
    if (!s) {
      this.sub.textContent = r.message || "Online, but status didn't load.";
      this.setTile("unknown", "Status didn't load", "both");
      return;
    }
    this.sub.textContent = `Online, up ${fmtUptime(s.uptime_seconds)}`;
    this.showScreens(s.screens);
    this.showTimer(s.screens ? s.screens.timer : undefined);
    const gpus = s.gpus || [];
    this.showStats(s, gpus[0]);
    this.showGpus(gpus);
    this.showDrives(s.drives);
    this.lastServices = s.services || [];
    this.showServices(this.lastServices);
  }

  // Six numbers in a fixed 3×2 grid so nothing wraps unevenly. Missing values show a dash.
  showStats(s, gpu) {
    const t = s.temps || {};
    const pct = (v) => (v == null ? "–" : `${Math.round(v)}%`);
    const deg = (v) => (v == null ? "–" : `${Math.round(v)}°`);
    const gpuTemp = gpu ? gpu.temp_c : t.gpu_c;
    const gpuHot = gpu ? Math.max(gpu.temp_c ?? 0, (gpu.hotspot_c ?? 0) - 15) >= 80 : (t.gpu_c ?? 0) >= 80;
    const cell = (label, value, hot) =>
      el("div", { class: `stat${hot ? " hot" : ""}` }, el("span", {}, label), el("b", {}, value));
    this.stats.replaceChildren(
      cell("CPU load", pct(s.cpu_percent)),
      cell("CPU temp", deg(t.cpu_c), (t.cpu_c ?? 0) >= 80),
      cell("RAM", pct(s.memory_percent)),
      cell("NVMe temp", deg(t.nvme_c), (t.nvme_c ?? 0) >= 80),
      cell("GPU temp", deg(gpuTemp), gpuHot),
      cell("GPU load", pct(gpu?.busy_percent)),
    );
    this.stats.hidden = false;
    // Two numbers on the tile at the top.
    const mini = (label, v) => (v === "–" ? "" : el("span", {}, `${label} `, el("b", {}, v)));
    this.tileStats.replaceChildren(
      mini("CPU", deg(t.cpu_c)),
      gpuTemp != null ? mini("GPU", deg(gpuTemp)) : mini("RAM", pct(s.memory_percent)),
    );
  }

  // Apps with Start/Stop. Apps that share the graphics card sit together in one box that says so once.
  showServices(list) {
    const shared = [];
    const solo = [];
    const chips = el("div", { class: "chips" });
    for (const svc of list) {
      if (!(svc.id && svc.controls)) {
        const port = svc.port ? ` :${svc.port}` : "";
        const label = svc.running ? `${svc.name} running${port}` : `${svc.name} stopped`;
        chips.append(el("span", { class: `chip ${svc.running ? "run" : "stop"}` }, label));
      } else if ((svc.conflicts || []).length) shared.push(this.appRow(svc));
      else solo.push(this.appRow(svc));
    }
    if (!shared.length && !solo.length && !chips.childElementCount) return;
    this.services.append(
      el("h3", {}, "Apps"),
      shared.length
        ? el(
            "div",
            { class: "shared" },
            el("p", { class: "shared-tag" }, "These share the graphics card, so only one runs at a time."),
            shared,
          )
        : "",
      ...solo,
      chips.childElementCount ? chips : "",
    );
  }

  // Radeon RX 9070 XT        hotspot 78° · 212 W
  // [=========       ]
  // VRAM 11.8 GB of 16 GB
  showGpus(gpus) {
    this.gpuBox.replaceChildren(
      ...gpus.map((g, i) => {
        const pct = g.vram_percent ?? 0;
        // Cards are sold as "16 GB" but report 15.9 GiB, so round the total.
        const vram = g.vram_total_gb ? `VRAM ${fmtGb(g.vram_used_gb)} of ${Math.round(g.vram_total_gb)} GB` : "VRAM ?";
        const hot = Math.max(g.temp_c ?? 0, (g.hotspot_c ?? 0) - 15) >= 80;
        const bits = [];
        // The first GPU's temp and load are in the grid above; extra GPUs show their own here.
        if (i && g.temp_c != null) bits.push(el("span", { class: hot ? "warn-text" : "" }, `${Math.round(g.temp_c)}°`));
        if (g.hotspot_c != null)
          bits.push(el("span", { class: hot ? "warn-text" : "" }, `hotspot ${Math.round(g.hotspot_c)}°`));
        if (i && g.busy_percent != null) bits.push(`${Math.round(g.busy_percent)}% busy`);
        if (g.power_w != null) bits.push(`${Math.round(g.power_w)} W`);
        const parts = bits.flatMap((b, j) => (j ? [" · ", b] : [b]));
        return el(
          "div",
          { class: "meter gpu" },
          el(
            "div",
            { class: "meter-head" },
            el("b", {}, g.name || "GPU"),
            el("span", { class: "small muted" }, ...parts),
          ),
          el("div", { class: `bar${pct >= 90 ? " full" : ""}` }, el("span", { style: `width:${Math.min(100, pct)}%` })),
          el("div", { class: "small muted" }, vram),
        );
      }),
    );
  }

  showDrives(drives) {
    if (!drives) {
      this.drivesBox.hidden = true;
      this.driveWarn.replaceChildren();
      return;
    }
    this.drivesBox.hidden = false;
    const bad = drives.filter((d) => d.level !== "ok");
    this.driveWarn.replaceChildren(
      ...bad.map((d) =>
        el(
          "div",
          { class: `drive-warn ${d.level}` },
          `${d.label} drive is ${Math.round(d.percent)}% full, ${fmtGb(d.free_gb)} left`,
        ),
      ),
    );
    this.drivesRight.classList.toggle("warn-text", bad.length > 0);
    this.drivesRight.textContent = bad.length
      ? `${bad.length} nearly full`
      : drives.length === 1
        ? "plenty of room"
        : `all ${drives.length} have room`;
    this.drivesBody.replaceChildren(
      ...drives.map((d) =>
        el(
          "div",
          { class: "meter" },
          el(
            "div",
            { class: "meter-head" },
            el("b", {}, d.label),
            el("span", { class: "small muted" }, `${fmtGb(d.free_gb)} free of ${fmtGb(d.total_gb)}`),
          ),
          el("div", { class: `bar ${d.level}` }, el("span", { style: `width:${Math.min(100, d.percent)}%` })),
          el("div", { class: "small muted" }, `${d.mount} · ${Math.round(d.percent)}% used`),
        ),
      ),
    );
  }

  // One line per app: ● ComfyUI  running :8188  [Stop]
  appRow(svc) {
    const pending = this.appPending?.[svc.id];
    let btn;
    if (svc.running) {
      btn = el("button", { class: "btn app-btn", onclick: (e) => this.stopApp(e.currentTarget, svc) }, "Stop");
    } else if (svc.can_start) {
      btn = el(
        "button",
        { class: "btn primary app-btn", onclick: (e) => this.startApp(e.currentTarget, svc) },
        "Start",
      );
    } else {
      btn = el("button", { class: "btn app-btn", onclick: () => this.showAppHelp(svc) }, "Set up");
    }
    if (pending) {
      btn.disabled = true;
      btn.classList.add("busy");
    }
    const starting = svc.state === "starting" || (!svc.running && pending === "start");
    const state = starting ? "starting…" : svc.running ? `running${svc.port ? ` :${svc.port}` : ""}` : "stopped";
    return el(
      "div",
      { class: "app-row" },
      el("span", { class: `dot inline ${starting ? "warm" : svc.running ? "on" : ""}` }),
      el("span", { class: "app-name" }, svc.name, el("span", { class: "small muted" }, ` ${state}`)),
      btn,
    );
  }

  setPending(id, what) {
    this.appPending = this.appPending || {};
    if (what) this.appPending[id] = what;
    else delete this.appPending[id];
  }

  async startApp(btn, svc) {
    const live = new Set((this.lastServices || []).filter((o) => o.running).map((o) => o.name));
    const bumped = (svc.conflicts || []).filter((n) => live.has(n));
    if (bumped.length) {
      const names = bumped.join(" and ");
      const ok = await confirmBox(
        `Switch to ${svc.name}?`,
        `${names} will be stopped first, because they share the graphics card. Anything ${names} is doing right now gets cut off.`,
        `Stop ${names}, start ${svc.name}`,
      );
      if (!ok) return;
    }
    this.appMsg.replaceChildren();
    this.setPending(svc.id, "start");
    await busy(btn, async () => {
      const r = await api(`${this.base}/apps/start`, { app: svc.id });
      report(r, `${svc.name} started.`);
      if (r.log?.length) {
        this.appMsg.replaceChildren(
          el(
            "div",
            { class: "panel" },
            el("p", { class: "verdict bad" }, `${svc.name} didn't stay running. Last lines it printed:`),
            el("pre", { class: "tail" }, r.log.join("\n")),
            el("button", { class: "btn wide", onclick: () => this.appMsg.replaceChildren() }, "Hide"),
          ),
        );
      }
    });
    this.setPending(svc.id, null);
    await this.refresh();
  }

  async stopApp(btn, svc) {
    const ok = await confirmBox(
      `Stop ${svc.name}?`,
      "Anything it's in the middle of (an image, a reply) gets cut off.",
      "Stop",
    );
    if (!ok) return;
    this.setPending(svc.id, "stop");
    await busy(btn, async () => report(await api(`${this.base}/apps/stop`, { app: svc.id }), `${svc.name} stopped.`));
    this.setPending(svc.id, null);
    await this.refresh();
  }

  showAppHelp(svc) {
    const kobold = /kobold/i.test(svc.name);
    this.appMsg.replaceChildren(
      el(
        "div",
        { class: "panel" },
        el("p", { class: "verdict bad" }, `${this.pc.name} doesn't know how to start ${svc.name} yet.`),
        el(
          "p",
          { class: "small" },
          kobold
            ? "On the PC, open Kobold, pick your model and settings, click Save Config (save it next to the koboldcpp file), then Launch. After that the Start button works."
            : `Start ${svc.name} once on the PC the way you normally do. The PC remembers how within a minute, and then this button turns into Start.`,
        ),
        el("button", { class: "btn wide", onclick: () => this.appMsg.replaceChildren() }, "Got it"),
      ),
    );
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
        toast(
          `${this.pc.name} hasn't answered after 2 minutes. It may still be starting, or wake-on-LAN isn't on.`,
          true,
        );
      } else {
        this.sub.textContent = "Waking up… (this can take a minute)";
      }
    }, 5000);
  }

  async display(btn, state) {
    await busy(btn, async () => report(await api(`${this.base}/display`, { state }), "Done."));
    // Monitors take a moment to change power state; check again so the status line catches up.
    setTimeout(() => this.refresh(), 2500);
  }

  showScreens(sc) {
    this.screenLine.replaceChildren();
    if (!sc) {
      // agent from before this feature
      this.setTile("unknown", "Screens: unknown", "both");
      this.screenLine.append(
        el("p", { class: "small muted note-line" }, "Screen state unknown. Update this PC's agent to see it."),
      );
      return;
    }
    const list = sc.screens || [];
    const onCount = list.filter((x) => x.on).length;
    const many = list.length > 1;
    if (sc.state === "on") this.setTile("lit", many ? `Screens on (all ${list.length})` : "Screen on", "off");
    else if (sc.state === "off") this.setTile("dark", many ? `Screens off (all ${list.length})` : "Screen off", "on");
    else if (sc.state === "some") this.setTile("lit", `${onCount} of ${list.length} screens on`, "both");
    else this.setTile("unknown", "Screens: can't tell", "both");
    // Partly on, or can't tell: say which screen is which (or why) in the details.
    const detail =
      sc.state === "some"
        ? list.map((x) => `${x.name} ${x.on ? "on" : "off"}`).join(", ")
        : sc.state === "unknown"
          ? sc.message || ""
          : "";
    if (detail) this.screenLine.append(el("p", { class: "small muted note-line" }, `Screens: ${detail}`));
  }

  showTimer(t) {
    clearInterval(this.tick);
    this.timerRun.replaceChildren();
    this.tileTimer.hidden = true;
    if (t === undefined) {
      this.timerDetails.hidden = true;
      return;
    }
    // While a timer runs, the countdown + Cancel replaces the presets.
    this.timerDetails.hidden = !!t?.active;
    if (t?.active) {
      const due = Date.now() + t.seconds_left * 1000;
      const left = el("b", {}, fmtLeft(t.seconds_left));
      this.tileTimer.textContent = `Off in ${fmtLeft(t.seconds_left)}`;
      this.tileTimer.hidden = false;
      this.tick = setInterval(() => {
        const s = (due - Date.now()) / 1000;
        left.textContent = fmtLeft(s);
        this.tileTimer.textContent = `Off in ${fmtLeft(s)}`;
        if (s <= 0) {
          clearInterval(this.tick);
          setTimeout(() => this.refresh(), 3000);
        }
      }, 1000);
      this.timerRun.replaceChildren(
        el(
          "div",
          { class: "timer-run" },
          el("span", {}, "Screens off in ", left),
          el("button", { class: "btn mini-wide", onclick: (e) => this.setTimer(e.currentTarget, null) }, "Cancel"),
        ),
      );
    }
    this.timerBox.replaceChildren(
      el(
        "div",
        { class: "presets" },
        TIMER_PRESETS.map((m) =>
          el(
            "button",
            { class: "btn", onclick: (e) => this.setTimer(e.currentTarget, m) },
            m >= 60 ? `${m / 60} hr` : `${m} min`,
          ),
        ),
      ),
    );
  }

  async setTimer(btn, minutes) {
    await busy(btn, async () => {
      const r = await api(`${this.base}/display/timer`, minutes ? { minutes } : { cancel: true });
      if (report(r, "Done.") && this.timerDetails) this.timerDetails.open = false;
      if (r.active !== undefined) this.showTimer(r);
    });
  }

  blockerRow(i) {
    const actions = [];
    if (!i.harmless) {
      if (i.can_pause)
        actions.push(
          el("button", { class: "btn", onclick: (e) => this.blockerAct(e.currentTarget, i, "pause") }, "Pause video"),
        );
      if (i.can_close)
        actions.push(
          el(
            "button",
            { class: "btn danger", onclick: (e) => this.blockerAct(e.currentTarget, i, "close") },
            i.close_label || "Close it",
          ),
        );
    }
    return el(
      "div",
      { class: `item${i.harmless ? " harmless" : ""}` },
      el("b", {}, `${i.who}${i.why ? ` (${i.why})` : ""}`),
      el("span", { class: "small" }, i.what_plain || i.what || ""),
      i.source === "kde" ? el("span", { class: "small muted" }, " · KDE") : "",
      actions.length ? el("div", { class: "row tight" }, actions) : "",
      !i.harmless && !i.can_close && i.close_note
        ? el("p", { class: "small muted note" }, `Can't close: ${i.close_note}`)
        : "",
    );
  }

  async blockerAct(btn, item, action) {
    if (action === "close") {
      const ok = await confirmBox(
        `${item.close_label || "Close it"}?`,
        item.close_warning || "Anything unsaved in it is lost.",
        item.close_label || "Close it",
      );
      if (!ok) return;
    }
    await busy(btn, async () => report(await api(`${this.base}/blockers/act`, { key: item.key, action }), "Done."));
    await this.loadBlockers(null);
  }

  async loadBlockers(btn) {
    const run = async () => {
      const r = await api(`${this.base}/blockers`);
      if (r.ok === false) return report(r);
      const items = r.items || [];
      const real = items.filter((i) => !i.harmless);
      const harmless = items.filter((i) => i.harmless);
      const row = (i) => this.blockerRow(i);
      this.blockersBody.replaceChildren(
        el(
          "div",
          { class: "panel" },
          el(
            "p",
            { class: `verdict ${r.screen_off_blocked ? "bad" : "good"}` },
            r.summary ||
              (r.screen_off_blocked
                ? "Something is keeping the screen on."
                : "Nothing is blocking the screen from turning off."),
          ),
          real.map(row),
          harmless.length
            ? el(
                "details",
                {},
                el("summary", { class: "small muted" }, `${harmless.length} harmless system item(s)`),
                harmless.map(row),
              )
            : "",
          (r.errors || []).length
            ? el("p", { class: "small muted" }, `Couldn't check everything: ${r.errors.join("; ")}`)
            : "",
          el("button", { class: "btn wide", onclick: () => this.blockersBody.replaceChildren() }, "Hide"),
        ),
      );
    };
    return btn ? busy(btn, run) : run();
  }

  async loadRc() {
    const r = await api(`${this.base}/rc`);
    if (r.ok === false) {
      this.rcBody.replaceChildren(el("p", { class: "muted small" }, r.message));
      return;
    }
    const folders = r.folders || [];
    const select = el(
      "select",
      { "aria-label": "Project folder" },
      folders.length
        ? folders.map((f) => el("option", { value: f.path }, f.name))
        : el("option", { value: "" }, "No folders found"),
    );
    const start = el(
      "button",
      {
        class: "btn primary wide",
        disabled: !folders.length,
        onclick: (e) => this.startRc(e.currentTarget, select.value),
      },
      "Start Remote Control here",
    );
    this.rcResult = el("div");
    const live = (r.sessions || []).filter((s) => s.state !== "exited");
    this.rcBody.replaceChildren(
      el("p", { class: "muted small" }, "Pick a project folder, then open the link in the Claude app."),
      select,
      el("div", { class: "row" }, start),
      this.rcResult,
      live.length ? el("p", { class: "small muted" }, "Running now:") : "",
      ...live.map((s) => this.sessionBox(s)),
    );
  }

  sessionBox(s) {
    const folder = (s.folder || "").split("/").filter(Boolean).pop() || s.id;
    return el(
      "div",
      { class: "session" },
      el("b", {}, folder),
      el("span", { class: "small muted" }, ` · ${s.state}`),
      el(
        "div",
        { class: "row" },
        s.url ? el("a", { class: "btn link", href: s.url, target: "_blank", rel: "noopener" }, "Open in Claude") : "",
        el("button", { class: "btn", onclick: (e) => this.stopRc(e.currentTarget, s.id) }, "Stop"),
      ),
      !s.url && (s.output_tail || []).length ? el("pre", { class: "tail" }, s.output_tail.slice(-6).join("\n")) : "",
    );
  }

  async startRc(btn, folder) {
    if (!folder) return;
    this.rcResult.replaceChildren(
      el("p", { class: "small muted" }, "Starting Claude… this can take up to 30 seconds."),
    );
    await busy(btn, async () => {
      const r = await api(`${this.base}/rc/start`, { folder });
      report(r, r.ok === false ? "Couldn't start." : "Started.");
      await this.loadRc();
      if (r.session?.url) {
        this.rcResult.replaceChildren(
          el(
            "div",
            { class: "panel" },
            el("p", { class: "verdict good" }, "Ready! Tap to open:"),
            el(
              "a",
              { class: "btn link wide", href: r.session.url, target: "_blank", rel: "noopener" },
              "Open in Claude",
            ),
            el(
              "button",
              {
                class: "btn wide",
                style: "margin-top:8px",
                onclick: () =>
                  navigator.clipboard
                    ? navigator.clipboard.writeText(r.session.url).then(
                        () => toast("Link copied."),
                        () => toast("Couldn't copy. Long-press Open in Claude instead.", true),
                      )
                    : toast("Couldn't copy. Long-press Open in Claude instead.", true),
              },
              "Copy link",
            ),
          ),
        );
      } else if (r.ok !== false) {
        this.rcResult.replaceChildren(
          el("p", { class: "small muted" }, "No link yet. Close and reopen this section in a few seconds."),
        );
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
    const words =
      action === "reboot"
        ? [`Restart ${name}?`, `${name} will restart in a few seconds. Unsaved work will be lost.`, "Restart"]
        : [
            `Shut down ${name}?`,
            this.pc.can_wake
              ? `${name} will turn off. You can turn it back on with the Wake button here.`
              : `${name} will turn off. You'll need to press its power button to turn it back on.`,
            "Shut down",
          ];
    if (!(await confirmBox(...words))) return;
    await busy(btn, async () => report(await api(`${this.base}/power`, { action, confirm: true }), "Done."));
    setTimeout(() => this.refresh(), 8000);
  }
}

// ---------- Generate (ComfyUI) ----------

const SIZES = [
  ["workflow", "Workflow's size"],
  ["1024x1024", "Square 1024×1024"],
  ["832x1216", "Portrait 832×1216"],
  ["1216x832", "Landscape 1216×832"],
  ["768x1344", "Tall 768×1344"],
  ["1344x768", "Wide 1344×768"],
  ["512x512", "Small square 512×512"],
  ["512x768", "Small portrait 512×768"],
  ["custom", "Custom…"],
];
const GEN_KEY = "pcc-generate";
const JOB_GIVE_UP_MS = 3 * 60000;
const CLAUDE_NEW = "__new__"; // Claude mode: "build me a new workflow"

function loadSaved() {
  try {
    return JSON.parse(localStorage.getItem(GEN_KEY)) || {};
  } catch {
    return {};
  }
}
function savePart(part) {
  localStorage.setItem(GEN_KEY, JSON.stringify({ ...loadSaved(), ...part }));
}

class GenerateCard {
  constructor(pcs) {
    this.pcs = pcs;
    const saved = loadSaved();
    const preferred = pcs.find((p) => p.id === saved.pc) || pcs.find((p) => /redline/i.test(p.name)) || pcs[0];
    this.pcId = preferred.id;
    this.workflows = [];
    this.pollTimer = null;
    this.claudeTimer = null;
    this.mode = saved.mode === "claude" ? "claude" : "manual";
    this.reachable = false; // the PC answered (Claude mode can run even with no saved workflows)
    this.manualReady = false; // there's at least one usable workflow
    this.build(saved);
  }

  get base() {
    return `/api/pcs/${encodeURIComponent(this.pcId)}/comfy`;
  }
  get pcName() {
    return this.pcs.find((p) => p.id === this.pcId)?.name || "PC";
  }

  build(saved) {
    this.pcSelect = el(
      "select",
      {
        "aria-label": "Which PC",
        class: "pc-pick",
        onchange: () => {
          this.pcId = this.pcSelect.value;
          savePart({ pc: this.pcId });
          this.load();
        },
      },
      this.pcs.map((p) => el("option", { value: p.id, selected: p.id === this.pcId }, p.name)),
    );
    if (this.pcs.length < 2) this.pcSelect.hidden = true;

    this.status = el("div", { class: "sub" }, "Checking ComfyUI…");
    this.wfSelect = el("select", { "aria-label": "Workflow", onchange: () => this.pickWorkflow(true) });
    this.wfNote = el("p", { class: "small warn-text", hidden: true });
    this.prompt = el("textarea", { rows: 4, placeholder: "Describe the image…", "aria-label": "Prompt" });
    this.prompt.value = saved.prompt || "";
    this.negative = el("textarea", {
      rows: 2,
      placeholder: "Things to avoid (optional)",
      "aria-label": "Negative prompt",
    });
    this.negative.value = saved.negative || "";
    this.negWrap = el(
      "label",
      { class: "field" },
      el("span", { class: "small muted" }, "Negative prompt"),
      this.negative,
    );

    this.size = el(
      "select",
      { "aria-label": "Size", onchange: () => this.sizeChanged() },
      SIZES.map(([v, label]) => el("option", { value: v, selected: v === (saved.size || "workflow") }, label)),
    );
    this.w = el("input", {
      type: "number",
      inputmode: "numeric",
      min: 64,
      max: 4096,
      step: 8,
      value: saved.w || 1024,
      "aria-label": "Width",
    });
    this.h = el("input", {
      type: "number",
      inputmode: "numeric",
      min: 64,
      max: 4096,
      step: 8,
      value: saved.h || 1024,
      "aria-label": "Height",
    });
    this.custom = el("div", { class: "row tight" }, this.w, el("span", { class: "x" }, "×"), this.h);
    this.sizeWrap = el(
      "label",
      { class: "field" },
      el("span", { class: "small muted" }, "Size"),
      this.size,
      this.custom,
    );

    this.seed = el("input", {
      type: "number",
      inputmode: "numeric",
      min: 0,
      placeholder: "Random every time",
      "aria-label": "Seed",
    });
    this.seed.value = saved.seed ?? "";
    const dice = el(
      "button",
      {
        type: "button",
        class: "btn mini",
        "aria-label": "Random seed",
        onclick: () => {
          this.seed.value = "";
          toast("Seed: random every time.");
        },
      },
      "🎲",
    );
    this.seedWrap = el(
      "label",
      { class: "field" },
      el("span", { class: "small muted" }, "Seed (blank = random)"),
      el("div", { class: "row tight" }, this.seed, dice),
    );

    const more = el(
      "details",
      { class: "inner", open: !!saved.moreOpen, ontoggle: (e) => savePart({ moreOpen: e.currentTarget.open }) },
      el("summary", {}, "More options"),
      this.negWrap,
      this.sizeWrap,
      this.seedWrap,
    );

    this.goBtn = el(
      "button",
      { class: "btn primary wide", onclick: (e) => this.generate(e.currentTarget) },
      "Generate",
    );
    this.progress = el("div");
    this.result = el("div");
    this.form = el(
      "div",
      {},
      el("label", { class: "field" }, el("span", { class: "small muted" }, "Workflow"), this.wfSelect),
      this.wfNote,
      el("label", { class: "field" }, el("span", { class: "small muted" }, "Prompt"), this.prompt),
      more,
      el("div", { class: "row" }, this.goBtn),
    );
    this.help = el("div");

    // ---- Claude mode: type an idea, Claude Code on the PC writes the prompt (and can build workflows)
    this.modeBtns = {
      manual: el("button", { type: "button", class: "seg-btn", onclick: () => this.setMode("manual") }, "Manual"),
      claude: el("button", { type: "button", class: "seg-btn", onclick: () => this.setMode("claude") }, "Claude"),
    };
    this.modeBar = el(
      "div",
      { class: "seg", role: "group", "aria-label": "Mode" },
      this.modeBtns.manual,
      this.modeBtns.claude,
    );
    this.idea = el("textarea", {
      rows: 4,
      placeholder:
        "Your idea, in plain words. e.g. “a cozy cabin in the snow at night, watercolor” or “make me a workflow with my anime LoRA and a hires fix”",
      "aria-label": "Your idea",
    });
    this.idea.value = saved.idea || "";
    this.claudeWf = el("select", {
      "aria-label": "Workflow for Claude",
      onchange: () => savePart({ claudeWf: this.claudeWf.value }),
    });
    this.autoGo = el("input", {
      type: "checkbox",
      checked: saved.autoGo !== false,
      onchange: () => savePart({ autoGo: this.autoGo.checked }),
    });
    this.askBtn = el(
      "button",
      { class: "btn primary wide", onclick: (e) => this.askClaude(e.currentTarget) },
      "Ask Claude",
    );
    this.claudeOut = el("div");
    this.claudeForm = el(
      "div",
      {},
      el("label", { class: "field" }, el("span", { class: "small muted" }, "What do you want?"), this.idea),
      el("label", { class: "field" }, el("span", { class: "small muted" }, "Workflow"), this.claudeWf),
      el("label", { class: "check" }, this.autoGo, " Generate right away"),
      el("div", { class: "row" }, this.askBtn),
      el(
        "p",
        { class: "small muted" },
        "Claude Code on the PC picks the workflow and writes the prompt. Uses your normal Claude plan. Usually 15 to 60 seconds.",
      ),
      this.claudeOut,
    );
    if (saved.claudeLast) this.showClaude(saved.claudeLast, false);

    this.root = el(
      "section",
      { class: "card gen" },
      el("div", { class: "card-head" }, el("h2", {}, "Generate"), this.pcSelect),
      this.status,
      this.modeBar,
      this.help,
      this.form,
      this.claudeForm,
      this.progress,
      this.result,
    );
    this.sizeChanged();
    this.setMode(this.mode);
  }

  setMode(mode) {
    this.mode = mode;
    savePart({ mode });
    for (const [m, b] of Object.entries(this.modeBtns)) {
      b.classList.toggle("on", m === mode);
      b.setAttribute("aria-pressed", String(m === mode));
    }
    this.modeBar.hidden = !this.reachable;
    this.help.hidden = mode !== "manual";
    this.form.hidden = mode !== "manual" || !this.manualReady;
    this.claudeForm.hidden = mode !== "claude" || !this.reachable;
  }

  sizeChanged() {
    this.custom.hidden = this.size.value !== "custom";
    savePart({ size: this.size.value });
  }

  async load() {
    this.status.textContent = `Checking ComfyUI on ${this.pcName}…`;
    const r = await api(this.base);
    this.help.replaceChildren();
    if (r.ok === false) {
      this.status.textContent = r.message;
      this.reachable = this.manualReady = false;
      this.setMode(this.mode);
      return;
    }
    this.reachable = true;
    this.status.replaceChildren(
      el("span", { class: `dot inline ${r.online ? "on" : "off"}` }),
      r.online
        ? `ComfyUI is running on ${this.pcName}`
        : `ComfyUI isn't running on ${this.pcName}. Start it, then tap ↻.`,
    );
    this.workflows = r.workflows || [];
    const usable = this.workflows.filter((w) => w.ok);
    const keepClaude = this.claudeWf.value || loadSaved().claudeWf || "";
    this.claudeWf.replaceChildren(
      el("option", { value: "" }, "Claude picks the best one"),
      el("option", { value: CLAUDE_NEW, selected: keepClaude === CLAUDE_NEW }, "Build a new workflow"),
      ...usable.map((w) => el("option", { value: w.name, selected: w.name === keepClaude }, `Use “${w.name}”`)),
    );
    this.manualReady = usable.length > 0;
    this.setMode(this.mode);
    this.resumeClaude();
    if (!usable.length) {
      this.help.replaceChildren(
        el(
          "div",
          { class: "panel" },
          el("p", { class: "verdict bad" }, "No workflows yet"),
          el(
            "p",
            { class: "small" },
            "In ComfyUI on this PC: open a workflow you like, then ",
            el("b", {}, "menu › File › Export (API)"),
            ". Move the saved .json file into this folder:",
          ),
          el("pre", { class: "tail" }, (r.folders || [])[0] || "~/ComfyUI Phone Workflows"),
          el("p", { class: "small muted" }, "Then tap ↻ at the top. Or switch to Claude and ask it to build one."),
          ...this.workflows
            .filter((w) => !w.ok)
            .map((w) => el("p", { class: "small warn-text" }, `${w.file}: ${w.problem}`)),
        ),
      );
      return;
    }
    const saved = loadSaved();
    const keep = this.wfSelect.value || saved.workflow;
    this.wfSelect.replaceChildren(
      ...usable.map((w) => el("option", { value: w.name, selected: w.name === keep }, w.name)),
    );
    this.pickWorkflow(false);
    this.resume();
  }

  pickWorkflow(changed) {
    const w = this.workflows.find((x) => x.name === this.wfSelect.value);
    if (!w) return;
    savePart({ workflow: w.name });
    this.wfNote.hidden = !w.problem;
    this.wfNote.textContent = w.problem || "";
    this.negWrap.hidden = !w.has_negative;
    this.sizeWrap.hidden = !w.has_size;
    this.seedWrap.hidden = !w.has_seed;
    const wfOpt = this.size.querySelector('option[value="workflow"]');
    wfOpt.textContent = w.width ? `Workflow's size (${w.width}×${w.height})` : "Workflow's size";
    // First time with an empty box: start from the workflow's own prompt.
    if ((changed || !this.prompt.value) && w.prompt && !this.prompt.value) this.prompt.value = w.prompt;
    if ((changed || !this.negative.value) && w.negative && !this.negative.value) this.negative.value = w.negative;
  }

  values() {
    const w = this.workflows.find((x) => x.name === this.wfSelect.value) || {};
    const body = { workflow: this.wfSelect.value, prompt: this.prompt.value };
    if (w.has_negative) body.negative = this.negative.value;
    if (w.has_size && this.size.value !== "workflow") {
      const [wd, ht] =
        this.size.value === "custom" ? [+this.w.value, +this.h.value] : this.size.value.split("x").map(Number);
      body.width = wd;
      body.height = ht;
    }
    if (w.has_seed && this.seed.value !== "") body.seed = Math.max(0, Math.floor(+this.seed.value));
    return body;
  }

  async generate(btn) {
    const body = this.values();
    if (!body.workflow) return;
    if (body.width && (!(body.width >= 64 && body.width <= 4096) || !(body.height >= 64 && body.height <= 4096)))
      return toast("Size must be between 64 and 4096.", true);
    savePart({
      prompt: this.prompt.value,
      negative: this.negative.value,
      seed: this.seed.value,
      w: this.w.value,
      h: this.h.value,
    });
    const r = await busy(btn, () => api(`${this.base}/generate`, body));
    if (!r) return;
    if (r.ok === false) return report(r);
    savePart({ job: { pc: this.pcId, id: r.prompt_id, seed: r.seed, started: Date.now() } });
    this.result.replaceChildren();
    this.track(r.prompt_id, r.seed);
  }

  resume() {
    const job = loadSaved().job;
    if (job && job.pc === this.pcId && !this.pollTimer && Date.now() - job.started < 6 * 3600e3)
      this.track(job.id, job.seed);
  }

  track(id, seed) {
    clearTimeout(this.pollTimer);
    const base = this.base;
    this.goBtn.disabled = this.askBtn.disabled = true;
    const bar = el("div", { class: "bar" }, el("span"));
    const label = el("p", { class: "small" }, "Sent to ComfyUI…");
    const cancel = el("button", { class: "btn", onclick: (e) => this.cancel(e.currentTarget, base, id) }, "Cancel");
    this.progress.replaceChildren(el("div", { class: "panel" }, label, bar, el("div", { class: "row" }, cancel)));
    const t0 = Date.now();
    let lastGood = Date.now();
    const tick = async () => {
      const r = await api(`${base}/jobs/${encodeURIComponent(id)}`);
      const secs = Math.round((Date.now() - t0) / 1000);
      if (r.ok === false) {
        // A lost phone connection is worth waiting out (the job keeps running on the PC).
        // A PC or ComfyUI that keeps failing for 3 minutes (stopped, swapped for Kobold) isn't coming back by itself.
        if (!r.unreachable && Date.now() - lastGood > JOB_GIVE_UP_MS) {
          return this.finish(
            { state: "error", message: `${r.message} Gave up waiting for this image. Start ComfyUI and try again.` },
            seed,
            base,
          );
        }
        label.textContent = `${r.message} Still trying…`;
      } else if (r.state === "queued") {
        label.textContent = r.ahead ? `Waiting in line (${r.ahead} ahead)…` : "Starting…";
        bar.classList.add("waiting");
      } else if (r.state === "running") {
        bar.classList.toggle("waiting", !r.max);
        if (r.max) {
          bar.firstChild.style.width = `${Math.round((100 * r.value) / r.max)}%`;
          label.textContent = `Generating… step ${r.value} of ${r.max}`;
        } else {
          label.textContent = r.node ? `Working: ${r.node}… (${secs}s)` : `Working… (${secs}s)`;
        }
      } else {
        return this.finish(r, seed, base);
      }
      if (r.ok !== false) lastGood = Date.now();
      this.pollTimer = setTimeout(tick, document.hidden ? 4000 : 1000);
    };
    tick();
  }

  finish(r, seed, base) {
    this.pollTimer = null;
    this.goBtn.disabled = this.askBtn.disabled = false;
    this.progress.replaceChildren();
    savePart({ job: null });
    if (r.state !== "done") {
      this.result.replaceChildren(
        el("div", { class: "panel" }, el("p", { class: "verdict bad" }, r.message || "Something went wrong.")),
      );
      return;
    }
    const usedSeed = r.seed ?? seed;
    const imgs = (r.images || []).map((im) => {
      const q = new URLSearchParams({
        filename: im.filename,
        subfolder: im.subfolder || "",
        type: im.type || "output",
      });
      const src = `${base}/image?${q}`;
      const save = el("a", { class: "btn link", href: `${src}&download=1`, download: im.filename }, "Save image");
      const share = navigator.canShare
        ? el("button", { class: "btn", onclick: (e) => this.share(e.currentTarget, src, im.filename) }, "Share")
        : "";
      return el(
        "div",
        { class: "gen-result" },
        el(
          "a",
          { href: src, target: "_blank", rel: "noopener" },
          el("img", { src, alt: "Generated image", loading: "lazy" }),
        ),
        el("div", { class: "row" }, save, share),
      );
    });
    this.result.replaceChildren(
      el(
        "div",
        { class: "panel" },
        el("p", { class: "verdict good" }, "Done!"),
        ...imgs,
        usedSeed != null
          ? el(
              "p",
              { class: "small muted" },
              `Seed ${usedSeed} `,
              el(
                "button",
                {
                  class: "linkish",
                  onclick: () => {
                    this.seed.value = usedSeed;
                    toast("Seed kept. Change the prompt and generate again.");
                  },
                },
                "Keep this seed",
              ),
            )
          : "",
      ),
    );
    toast("Image ready.");
  }

  // ---- Claude mode

  async askClaude(btn) {
    const idea = this.idea.value.trim();
    if (!idea) return toast("Type an idea first.", true);
    savePart({ idea: this.idea.value, claudeWf: this.claudeWf.value, autoGo: this.autoGo.checked });
    const body = { idea, workflow: this.claudeWf.value, generate: this.autoGo.checked };
    const r = await busy(btn, () => api(`${this.base}/claude`, body));
    if (!r) return;
    if (r.ok === false && !r.id) return report(r);
    if (r.ok === false) toast(r.message); // already working on one: show that one
    savePart({ claudeJob: { pc: this.pcId, id: r.id, started: Date.now() } });
    this.claudeOut.replaceChildren();
    this.result.replaceChildren();
    this.trackClaude(r.id);
  }

  resumeClaude() {
    const job = loadSaved().claudeJob;
    if (job && job.pc === this.pcId && !this.claudeTimer && Date.now() - job.started < 3600e3) this.trackClaude(job.id);
  }

  trackClaude(id) {
    clearTimeout(this.claudeTimer);
    const base = this.base;
    this.askBtn.disabled = this.goBtn.disabled = true;
    const bar = el("div", { class: "bar waiting" }, el("span"));
    const label = el("p", { class: "small" }, "Asking Claude…");
    const cancel = el(
      "button",
      {
        class: "btn",
        onclick: (e) =>
          busy(e.currentTarget, async () => report(await api(`${base}/claude/cancel`, { id }), "Cancelled.")),
      },
      "Cancel",
    );
    this.progress.replaceChildren(el("div", { class: "panel" }, label, bar, el("div", { class: "row" }, cancel)));
    let lastGood = Date.now();
    const tick = async () => {
      const r = await api(`${base}/claude/${encodeURIComponent(id)}`);
      if (r.state === "working") {
        lastGood = Date.now();
        label.textContent = `${r.step} (${r.seconds}s)`;
      } else if (r.state === "done") {
        return this.claudeFinished(r.result, base);
      } else if (r.state) {
        return this.claudeFailed(r.message || "Claude stopped.", r.state === "cancelled");
      } else if (!r.unreachable && Date.now() - lastGood > JOB_GIVE_UP_MS) {
        return this.claudeFailed(`${r.message} Gave up waiting for Claude.`);
      } else {
        label.textContent = `${r.message} Still trying…`;
      }
      this.claudeTimer = setTimeout(tick, document.hidden ? 4000 : 1500);
    };
    tick();
  }

  claudeFailed(message, quiet = false) {
    this.claudeTimer = null;
    this.askBtn.disabled = this.goBtn.disabled = false;
    this.progress.replaceChildren();
    savePart({ claudeJob: null });
    if (quiet) return toast(message);
    this.claudeOut.replaceChildren(el("div", { class: "panel" }, el("p", { class: "verdict bad" }, message)));
  }

  async claudeFinished(res, base) {
    this.claudeTimer = null;
    this.askBtn.disabled = this.goBtn.disabled = false;
    this.progress.replaceChildren();
    savePart({ claudeJob: null, claudeLast: res });
    if (res.new_workflow) await this.load(); // show the new workflow in the lists
    this.fillFromClaude(res);
    this.showClaude(res, true);
    if (res.prompt_id && base === this.base) {
      savePart({ job: { pc: this.pcId, id: res.prompt_id, seed: res.seed, started: Date.now() } });
      this.track(res.prompt_id, res.seed);
    } else if (res.prompt_id) {
      toast("Claude's image is generating on the other PC.");
    } else {
      toast("Claude's done. Check it, then tap Generate.");
    }
  }

  // Put Claude's choices into the Manual boxes, so "Generate this" and Manual mode use them.
  fillFromClaude(res) {
    if (res.workflow && [...this.wfSelect.options].some((o) => o.value === res.workflow)) {
      this.wfSelect.value = res.workflow;
      this.pickWorkflow(false);
    }
    this.prompt.value = res.prompt || "";
    this.negative.value = res.negative || "";
    if (res.width && res.height) {
      const key = `${res.width}x${res.height}`;
      if (SIZES.some(([v]) => v === key)) this.size.value = key;
      else {
        this.size.value = "custom";
        this.w.value = res.width;
        this.h.value = res.height;
      }
    } else this.size.value = "workflow";
    this.seed.value = "";
    this.sizeChanged();
    savePart({ prompt: this.prompt.value, negative: this.negative.value, seed: "", w: this.w.value, h: this.h.value });
  }

  showClaude(res, fresh) {
    const line = (label, text) =>
      text
        ? el(
            "div",
            { class: "claude-line" },
            el("span", { class: "small muted" }, label),
            el("div", { class: "small pre" }, text),
          )
        : "";
    const size = res.width && res.height ? `${res.width}×${res.height}` : "Workflow's size";
    const go = el(
      "button",
      {
        class: "btn primary",
        onclick: (e) => {
          this.fillFromClaude(res);
          this.generate(e.currentTarget);
        },
      },
      res.prompt_id && fresh ? "Again" : "Generate this",
    );
    const edit = el(
      "button",
      {
        class: "btn",
        onclick: () => {
          this.fillFromClaude(res);
          this.setMode("manual");
          toast("Claude's prompt is in the boxes. Tweak and generate.");
        },
      },
      "Edit in Manual",
    );
    this.claudeOut.replaceChildren(
      el(
        "div",
        { class: "panel" },
        el("p", { class: "verdict good" }, fresh ? "Claude's pick" : "Claude's last pick"),
        res.note ? el("p", { class: "small" }, res.note) : "",
        res.new_workflow
          ? el("p", { class: "small good-text" }, `New workflow saved: “${res.new_workflow}”. It's in Manual mode too.`)
          : "",
        line("Workflow", res.workflow),
        line("Prompt", res.prompt),
        line("Negative prompt", res.negative),
        line("Size", size),
        el("div", { class: "row" }, go, edit),
      ),
    );
  }

  async share(btn, src, name) {
    await busy(btn, async () => {
      try {
        const blob = await (await fetch(src)).blob();
        const file = new File([blob], name, { type: blob.type });
        if (navigator.canShare({ files: [file] })) await navigator.share({ files: [file] });
        else toast("This phone can't share files from here. Use Save instead.", true);
      } catch (e) {
        if (e && e.name !== "AbortError") toast("Couldn't share.", true);
      }
    });
  }

  async cancel(btn, base, id) {
    await busy(btn, async () => report(await api(`${base}/cancel`, { prompt_id: id }), "Cancelled."));
  }
}

// ---------- page ----------

const VIEW_KEY = "pcc-view";

// Show one PC's details at a time (the tiles at the top always show both).
function selectPc(id) {
  if (!cards.length) return;
  const pick = cards.find((c) => c.pc.id === id) || cards[0];
  localStorage.setItem(VIEW_KEY, pick.pc.id);
  for (const c of cards) {
    const on = c === pick;
    c.root.hidden = !on;
    c.tile.classList.toggle("sel", on && cards.length > 1);
  }
  for (const b of $("#switch").children) {
    const on = b.dataset.pc === pick.pc.id;
    b.classList.toggle("on", on);
    b.setAttribute("aria-pressed", String(on));
  }
}

// Shortcut row near the top: mirrors the Generate card's status line and jumps down to it.
function showGenLink(g) {
  const note = el("span", { class: "small muted" });
  const copy = () => (note.textContent = g.status.textContent);
  new MutationObserver(copy).observe(g.status, { childList: true, characterData: true, subtree: true });
  copy();
  $("#genlink").replaceChildren(
    el("div", { class: "genlink-text" }, el("b", {}, "Generate"), note),
    el(
      "button",
      {
        class: "btn primary app-btn",
        onclick: () =>
          g.root.scrollIntoView({
            behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
            block: "start",
          }),
      },
      "Open",
    ),
  );
  $("#genlink").hidden = false;
}

let cards = [];
let gen = null;

async function refreshAll() {
  await Promise.all(cards.map((c) => c.refresh()));
}

async function init() {
  const r = await api("/api/pcs");
  const probs = $("#problems");
  probs.replaceChildren(...(r.problems || []).map((p) => el("div", { class: "problem" }, p)));
  if (r.ok === false) {
    // Opened while offline (or the home lab is restarting): say so, and let ↻ or coming back try again.
    $("#pcs").replaceChildren(
      el(
        "div",
        { class: "card center" },
        el("p", {}, r.unreachable ? "Can't reach the control page right now." : r.message),
        el("p", { class: "small muted" }, "Check that Tailscale is on and the home lab is running."),
        el("button", { class: "btn primary", onclick: (e) => busy(e.currentTarget, startOnce) }, "Try again"),
      ),
    );
    return;
  }
  cards = (r.pcs || []).map((pc) => new PcCard(pc));
  // Top of the page: one small tile per PC (screen state + quick button), then a Generate shortcut,
  // then a switcher that picks which PC's details show below.
  $("#tiles").replaceChildren(...cards.map((c) => c.tile));
  $("#tiles").classList.toggle("one", cards.length === 1);
  $("#switch").replaceChildren(
    ...cards.map((c) =>
      el(
        "button",
        { type: "button", class: "seg-btn", "data-pc": c.pc.id, onclick: () => selectPc(c.pc.id) },
        c.pc.name,
      ),
    ),
  );
  $("#switch").hidden = cards.length < 2;
  $("#pcs").replaceChildren(...cards.map((c) => c.root));
  if (!cards.length)
    $("#pcs").append(
      el("p", { class: "muted center" }, "No PCs set up yet. Add PC1_NAME, PC1_URL and PC1_TOKEN in the app settings."),
    );
  selectPc(localStorage.getItem(VIEW_KEY));
  if (r.pcs?.length) {
    gen = new GenerateCard(r.pcs);
    $("#gen").replaceChildren(gen.root);
    showGenLink(gen);
    gen.load();
  }
  started = true;
  refreshAll();
}

let started = false; // true once the PC list has loaded
let starting = null; // the init() in progress, so retries don't stack up
function startOnce() {
  starting ??= init().finally(() => {
    starting = null;
  });
  return starting;
}
function refreshOrStart(full = false) {
  if (!started) return startOnce();
  return full ? Promise.all([refreshAll(), gen?.load()]) : refreshAll();
}
$("#refresh").addEventListener("click", (e) => busy(e.currentTarget, () => refreshOrStart(true)));
setInterval(() => {
  if (!document.hidden) refreshOrStart();
}, REFRESH_MS);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refreshOrStart();
});
startOnce();
