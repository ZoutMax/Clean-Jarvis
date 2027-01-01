/* Clean Jarvis optional "Login protection" (step 194): the Login protection page, administrators only (panel_custom,
 * require_admin). Plain web component, no build step. Talks to the admin-only websocket commands jarvis/lockouts,
 * lockout_unlock, lockout_ban, lockout_temporary, login_audit and lockout_settings.
 * Addresses, usernames and devices are untrusted text: they go in with textContent, never as HTML. */
(() => {
const TAG = "jarvis-login-guard-panel";
if (customElements.get(TAG)) return;

const KIND = {
  user: ["Household login", "Failed logins for a real login of this home. Timed, grows each time, never permanent."],
  bot: ["Unknown / bot", "Unknown usernames, bad tokens or probes. Timed, longer."],
  manual: ["Locked by admin", "Locked by an administrator for a set time."],
  permanent: ["Permanent", "Home Assistant's own ban (ip_bans.yaml). Stays until removed here."],
  watch: ["Watching", "Failed attempts, not locked yet."],
};
const RESULT = {
  success: "Success", wrong_password: "Wrong password", wrong_code: "Wrong 2FA code", unknown_user: "Unknown user",
  token: "Bad token / probe", locked: "Locked by admin", spared: "Not locked (last admin)",
};
const REASON = {
  ip_ban_off: "Home Assistant's IP ban is off (http: ip_ban_enabled), so nothing can be locked; Home Assistant's own rules apply.",
  foreign: "Another integration already changes Home Assistant's IP ban, so JARVIS stays out of it; that integration's rules apply.",
  error: "The login protection could not start (see the log); Home Assistant's own rules apply.",
  off: "Login protection is switched off in JARVIS Settings > Optional pages.",
};
const LOG_COLUMNS = [["t", "Time"], ["result", "Result"], ["user", "Username"], ["ip", "Address"], ["place", "Place"],
  ["device", "Device"], ["lockout", "Lockout"]];
const DURATIONS = [[60, "1 hour"], [1440, "24 hours"], [10080, "7 days"], [43200, "30 days"]];

function human(minutes) {
  if (minutes % 1440 === 0) return minutes === 1440 ? "1 day" : `${minutes / 1440} days`;
  if (minutes % 60 === 0) return minutes === 60 ? "1 hour" : `${minutes / 60} hours`;
  return minutes === 1 ? "1 minute" : `${minutes} minutes`;
}

function when(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleString([], { dateStyle: "short", timeStyle: "short" });
}

function left(iso) {
  const ms = new Date(iso) - Date.now();
  if (!(ms > 0)) return "ending";
  const m = Math.ceil(ms / 60000);
  return m < 60 ? `${m} min left` : m < 2880 ? `${Math.round(m / 60)} h left` : `${Math.round(m / 1440)} days left`;
}

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const k of kids) if (k) e.append(k);
  return e;
}

function durationSelect(withPermanent) {
  const s = el("select");
  for (const [m, label] of DURATIONS) s.append(el("option", { value: String(m), text: label }));
  if (withPermanent) s.append(el("option", { value: "permanent", text: "Permanent" }));
  s.value = "1440";
  return s;
}

class JarvisLoginGuardPanel extends HTMLElement {
  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._start();
  }

  set narrow(_v) {}
  set panel(_v) {}

  connectedCallback() {
    if (this._hass && !this._timer) this._start();
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    clearInterval(this._logTimer);
    this._timer = null;
  }

  _start() {
    if (!this.shadowRoot) this._build();
    this._load();
    clearInterval(this._timer);
    this._timer = setInterval(() => this._load(true), 15000);
    this._loadLog();
    clearInterval(this._logTimer);
    this._logTimer = setInterval(() => this._loadLog(), 60000);
  }

  _build() {
    const root = this.attachShadow({ mode: "open" });
    root.append(el("style", { text: `
      :host { display: block; padding: 16px; max-width: 1100px; margin: 0 auto; color: var(--primary-text-color);
        font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif); box-sizing: border-box; }
      h1 { font-size: 22px; font-weight: 400; margin: 8px 0 4px; }
      .rules { color: var(--secondary-text-color); font-size: 14px; margin-bottom: 16px; line-height: 1.5; }
      .card { background: var(--card-background-color, #fff); border-radius: 12px; padding: 16px; margin-bottom: 16px;
        box-shadow: var(--ha-card-box-shadow, 0 1px 3px rgba(0,0,0,.2)); overflow-wrap: anywhere; }
      table { width: 100%; border-collapse: collapse; font-size: 14px; }
      th, td { text-align: left; padding: 8px 6px; border-bottom: 1px solid var(--divider-color, #ddd); vertical-align: top; }
      th { color: var(--secondary-text-color); font-weight: 500; }
      .kind { display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 12px; white-space: nowrap; }
      .k-user { background: rgba(255,152,0,.2); } .k-bot { background: rgba(244,67,54,.18); }
      .k-manual { background: rgba(33,150,243,.2); } .k-permanent { background: rgba(120,120,120,.25); }
      .k-watch { background: rgba(76,175,80,.18); }
      .ip { font-family: monospace; word-break: break-all; }
      .muted { color: var(--secondary-text-color); font-size: 12px; }
      button { background: var(--primary-color, #03a9f4); color: var(--text-primary-color, #fff); border: 0; border-radius: 6px;
        padding: 6px 10px; cursor: pointer; font-size: 13px; margin: 2px 4px 2px 0; min-height: 44px; min-width: 44px; }
      button.secondary { background: transparent; color: var(--primary-color, #03a9f4); border: 1px solid var(--primary-color, #03a9f4); }
      button:disabled { opacity: .5; cursor: default; }
      input, select { padding: 6px 8px; font-size: 14px; border-radius: 6px; border: 1px solid var(--divider-color, #bbb);
        background: var(--card-background-color, #fff); color: var(--primary-text-color); margin: 2px 6px 2px 0; min-height: 36px;
        max-width: 100%; box-sizing: border-box; }
      .row-actions { white-space: normal; }
      .msg { margin: 8px 0; min-height: 20px; font-size: 14px; }
      .msg.err { color: var(--error-color, #db4437); }
      .empty { color: var(--secondary-text-color); padding: 12px 0; }
      .r-success { color: var(--success-color, #43a047); } .r-fail { color: var(--error-color, #db4437); }
      th.sort { cursor: pointer; user-select: none; } th.sort:hover { color: var(--primary-text-color); }
      .filters button.on { box-shadow: inset 0 0 0 2px var(--text-primary-color, #fff); }
      .settings label { display: block; margin: 8px 0; font-size: 14px; }
      .logwrap { max-height: 70vh; overflow: auto; }
      .title { font-weight: 500; margin-bottom: 8px; }
      @media (pointer:coarse) and (max-width:940px) { input, select { min-height: 44px; } th.sort { min-width: 44px; } }   /* jh-mobile-210: touch */
      @media (max-width: 700px) {
        :host { padding: 8px; }
        thead { display: none; } tr { display: block; border-bottom: 1px solid var(--divider-color, #ddd); padding: 8px 0; }
        td { display: block; border: 0; padding: 2px 0; }
      }` }));
    this._rules = el("div", { class: "rules" });
    this._msg = el("div", { class: "msg", role: "status" });
    this._body = el("div");
    const ip = el("input", { placeholder: "IP address, e.g. 203.0.113.7", size: "28", "aria-label": "IP address to ban" });
    const dur = durationSelect(true);
    const banBtn = el("button", { text: "Ban", onclick: async () => {
      const value = ip.value.trim();
      if (!value) return this._say("Type an IP address first.", true);
      const msg = { type: "jarvis/lockout_ban", ip: value };
      if (dur.value === "permanent") msg.permanent = true; else msg.minutes = Number(dur.value);
      if (await this._send(msg, `${value} banned${msg.permanent ? " permanently" : " for " + human(msg.minutes)}.`)) ip.value = "";
    } });
    this._logKind = "all";
    this._sort = { key: "t", dir: -1 };
    this._logRows = [];
    this._edited = new Set();   // settings changed here and not saved yet: a refresh leaves them alone
    this._chosen = new Map();   // address -> the duration picked in its row, kept when the table is drawn again
    this._logBody = el("div", { class: "logwrap" });
    this._logInfo = el("div", { class: "muted" });
    const filters = el("div", { class: "filters" });
    this._filterButtons = {};
    for (const [kind, label] of [["all", "All"], ["success", "Success"], ["failed", "Failed"]]) {
      const b = el("button", { class: kind === "all" ? "on" : "secondary", text: label, onclick: () => {
        this._logKind = kind;
        for (const [k, btn] of Object.entries(this._filterButtons)) btn.className = k === kind ? "on" : "secondary";
        this._loadLog();
      } });
      this._filterButtons[kind] = b;
      filters.append(b);
    }
    this._days = el("input", { type: "number", min: "1", max: "730", style: "width:90px", "aria-label": "Days to keep the login log" });
    this._threshold = el("input", { type: "number", min: "2", max: "50", style: "width:90px", "aria-label": "Failed logins before a lockout" });
    this._newPlace = el("input", { type: "checkbox" });
    this._botAlerts = el("input", { type: "checkbox" });
    this._geoInfo = el("div", { class: "muted" });
    for (const input of [this._days, this._threshold, this._newPlace, this._botAlerts]) {
      for (const type of ["input", "change"]) input.addEventListener(type, () => this._edited.add(input));
    }
    const save = el("button", { text: "Save settings", onclick: () => this._send({ type: "jarvis/lockout_settings",
      days: Number(this._days.value), threshold: Number(this._threshold.value), alert_new_place: this._newPlace.checked,
      alert_bot_lockouts: this._botAlerts.checked }, "Settings saved.").then((ok) => {
        if (ok) this._edited.clear();
        return this._loadLog();
      }) });
    root.append(
      el("h1", { text: "Login protection" }),
      this._rules,
      this._msg,
      el("div", { class: "card" }, this._body),
      el("div", { class: "card" }, el("div", { text: "Ban an address", class: "title" }), ip, dur, banBtn),
      el("div", { class: "card" }, el("div", { text: "Login log", class: "title" }), filters, this._logInfo, this._logBody),
      el("div", { class: "card settings" }, el("div", { text: "Settings", class: "title" }),
        el("label", {}, el("span", { text: "Keep the login log for " }), this._days, el("span", { text: " days" })),
        el("label", {}, el("span", { text: "Lock after " }), this._threshold,
          el("span", { text: " failed logins (only while Home Assistant's own login_attempts_threshold is not set)" })),
        el("label", {}, this._botAlerts, el("span", { text: " Phone alert to admins when a bot or unknown visitor is locked out" })),
        el("label", {}, this._newPlace, el("span", { text: " Phone alert to admins on a good login from a new address or country" })),
        el("div", { class: "muted", text: "Failed logins for a real account of this home and their lockouts always alert the administrators' own phones, at most once per address per 10 minutes. The last administrator's home-network address is never locked." }),
        this._geoInfo, save),
    );
  }

  async _loadLog() {
    let data;
    try {
      data = await this._hass.connection.sendMessagePromise({ type: "jarvis/login_audit", kind: this._logKind, limit: 2000 });
    } catch (e) {
      return;
    }
    this._logRows = data.rows || [];
    const st = data.settings || {};
    const active = this.shadowRoot.activeElement;
    const fresh = (input) => input !== active && !this._edited.has(input);
    if (fresh(this._days) && st.days) this._days.value = st.days;
    if (fresh(this._threshold) && st.threshold) this._threshold.value = st.threshold;
    if (fresh(this._newPlace)) this._newPlace.checked = !!st.alert_new_place;
    if (fresh(this._botAlerts)) this._botAlerts.checked = st.alert_bot_lockouts !== false;
    this._geoInfo.textContent = data.geo
      ? "Places come from the local place file (for example DB-IP Lite, IP Geolocation by DB-IP, CC BY 4.0); no address leaves the house."
      : "Places are unknown: there is no local place file at <config>/jarvis/geoip.mmdb (DB-IP Lite or MaxMind GeoLite2, .mmdb). Addresses are never sent anywhere to look them up.";
    this._renderLog();
  }

  _renderLog() {
    const { key, dir } = this._sort;
    const rows = [...this._logRows].sort((a, b) => {
      const x = a[key] == null ? "" : String(a[key]);
      const y = b[key] == null ? "" : String(b[key]);
      return x < y ? -dir : x > y ? dir : 0;
    });
    this._logInfo.textContent = `${rows.length} rows${rows.length >= 2000 ? " (newest 2000)" : ""}. Click a column to sort.`;
    this._logBody.replaceChildren();
    if (!rows.length) {
      this._logBody.append(el("div", { class: "empty", text: "No login attempts in the log." }));
      return;
    }
    const head = el("tr");
    for (const [k, label] of LOG_COLUMNS) {
      head.append(el("th", { class: "sort", text: label + (k === key ? (dir > 0 ? " ▲" : " ▼") : ""), onclick: () => {
        this._sort = { key: k, dir: k === key ? -dir : (k === "t" ? -1 : 1) };
        this._renderLog();
      } }));
    }
    const tbody = el("tbody");
    for (const r of rows) {
      const ok = r.result === "success";
      tbody.append(el("tr", {},
        el("td", { text: when(r.t) }),
        el("td", { class: ok ? "r-success" : "r-fail", text: RESULT[r.result] || String(r.result || "") }),
        el("td", { text: r.user || "—" }),
        el("td", { class: "ip", text: String(r.ip || "") }),
        el("td", { text: r.place || "unknown" }),
        el("td", { title: String(r.ua || ""), text: r.device || "unknown" }),
        el("td", { text: (r.lockout || "") + (r.attempt ? ` (try ${r.attempt})` : "") })));
    }
    this._logBody.append(el("table", {}, el("thead", {}, head), tbody));
  }

  _say(text, err = false) {
    this._msg.textContent = text;
    this._msg.className = "msg" + (err ? " err" : "");
  }

  async _send(msg, ok) {
    try {
      await this._hass.connection.sendMessagePromise(msg);
      this._say(ok);
      await this._load();
      return true;
    } catch (e) {
      this._say((e && e.message) || "That did not work.", true);
      return false;
    }
  }

  async _load(timed) {
    let data;
    try {
      data = await this._hass.connection.sendMessagePromise({ type: "jarvis/lockouts" });
    } catch (e) {
      this._say((e && e.message) || "Could not load the lockouts (administrators only).", true);
      return;
    }
    const active = this.shadowRoot.activeElement;
    // the timer does not redraw the table under an open drop-down
    if (timed && active && active.tagName === "SELECT" && this._body.contains(active)) return;
    this._render(data);
  }

  _render(data) {
    this._rules.textContent = data.active
      ? `After ${data.threshold} failed attempts an address is locked. Logins of this home: ${data.user_steps.map(human).join(", ")}, ` +
        `never permanent. Unknown visitors and bots: ${data.bot_steps.map(human).join(", ")}. ` +
        "A good login, or a quiet day, starts a login of this home over at the first step. The proxy and the last administrator's home-network address are never locked."
      : (REASON[data.reason] || REASON.error);
    const rows = data.rows || [];
    this._body.replaceChildren();
    if (!rows.length) {
      this._body.append(el("div", { class: "empty", text: "No address is locked or collecting failed logins." }));
      return;
    }
    const tbody = el("tbody");
    for (const r of rows) {
      const [label, tip] = KIND[r.kind] || [String(r.kind || ""), ""];
      let status = "";
      if (r.until) status = `until ${when(r.until)} (${left(r.until)})`;
      else if (r.kind === "permanent") status = r.since ? `since ${when(r.since)}` : "permanent";
      else if (r.kind === "watch") status = `${r.pending || 0} of ${data.threshold} attempts; next lock ${human(r.next_minutes || 0)}`;
      const actions = el("td", { class: "row-actions" });
      if (r.kind !== "watch") {
        actions.append(el("button", { text: r.kind === "permanent" ? "Remove ban" : "Unlock", onclick: (ev) => {
          ev.target.disabled = true;
          this._send({ type: "jarvis/lockout_unlock", ip: r.ip }, `${r.ip} can log in again.`);
        } }));
      }
      if (r.kind === "permanent" || r.kind === "bot") {
        const sel = durationSelect(false);
        if (this._chosen.has(r.ip)) sel.value = this._chosen.get(r.ip);
        sel.addEventListener("change", () => this._chosen.set(r.ip, sel.value));
        actions.append(sel, el("button", { class: "secondary", text: "Make temporary", onclick: async () => {
          if (await this._send({ type: "jarvis/lockout_temporary", ip: r.ip, minutes: Number(sel.value) },
            `${r.ip} is now locked for ${human(Number(sel.value))}, then unlocks by itself.`)) this._chosen.delete(r.ip);
        } }));
      }
      if (r.kind === "watch") {
        actions.append(el("button", { class: "secondary", text: "Clear", onclick: () =>
          this._send({ type: "jarvis/lockout_unlock", ip: r.ip }, `${r.ip}: failed attempts cleared.`) }));
      }
      tbody.append(el("tr", {},
        el("td", {}, el("div", { class: "ip", text: String(r.ip || "") }), el("div", { class: "muted", text: r.place || "" })),
        el("td", {}, el("span", { class: `kind k-${String(r.kind || "").replace(/[^a-z]/g, "")}`, title: tip, text: label })),
        el("td", { text: (r.names || []).join(", ") || "—" }),
        el("td", { text: String(r.failures || 0) + (r.level ? ` (lock ${r.level})` : "") }),
        el("td", { text: status }),
        actions));
    }
    this._body.append(el("table", {},
      el("thead", {}, el("tr", {}, ...["Address", "Reason", "Username tried", "Failed attempts", "Locked", ""].map((t) => el("th", { text: t })))),
      tbody));
  }
}

customElements.define(TAG, JarvisLoginGuardPanel);
window.__jhLockoutPanel = JarvisLoginGuardPanel;
})();
