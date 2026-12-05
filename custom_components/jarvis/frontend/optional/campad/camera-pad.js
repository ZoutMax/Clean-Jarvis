// Clean Jarvis optional "Camera control pad" (step 370, jh_opt_campad; ON by default, an administrator can switch it off).
// Every picture of a camera that has controls (PTZ) gets an always-visible, semi-transparent arrow pad (up, down, left, right and a red stop
// button in the middle) in the top right corner of the picture: dashboard picture cards (picture-entity, picture-glance, the Rooms live cards), Home
// Assistant's camera pop-up (more-info) and the camera player of the Media page. Never on the JARVIS page (it has its own side
// controls), never on a camera without controls (a USB webcam), and nothing is named here: the server says which camera pictures
// can move and which camera moves them (jarvis/camera_pad_map: a camera that can move maps to itself, its fast-stream twin without
// PTZ of its own maps to it), and whether this login may control it (jarvis/camera_ptz_info can_control; hidden when not).
// A click sends the move to the control camera (jarvis/camera_ptz, the same command as the JARVIS page's pad: the camera's own
// flips and speed are applied by the server) with the step size the login chose there (jarvis_ptz_step). No stream is opened:
// the pad only sits on top of the picture that is already there; no pointer, mouse, touch or click event from it reaches the card below (no more-info pop-up).
// How it finds pictures: a light scan every 2 s (only while the page is visible) through the page and its shadow roots for
// hui-image (card pictures), ha-camera-stream (live pictures, more-info) and the Media page's camera player dialog; a pad is
// remade by the next scan when a card re-renders. Home Assistant's own elements are only read and get one extra child.
// Added to every page with add_extra_js_url while the switch is on, always with a content hash (?v=); a second copy does nothing.
(() => {
  if (window.__jhCamPad) return;
  const PANEL_TAG = "jarvis-panel", PANEL_PATH = "jarvis";
  const SCAN_MS = 2000, MAP_TTL = 30000, INFO_TTL = 60000, MAX_DEPTH = 30;
  const STEPS = ["small", "medium", "large"];
  const PADS = new WeakMap();                 // picture element -> { pad, entity, root }
  const st = { map: null, mapAt: 0, mapAsk: null, info: new Map(), timer: null, busy: false };
  window.__jhCamPad = { scan: () => scan(), state: st };

  const hassOf = () => { const ha = document.querySelector("home-assistant"); return ha && ha.hass ? ha.hass : null; };
  const onJarvisRoute = () => { const p = String((window.location && window.location.pathname) || "").split("/").filter(Boolean)[0]; return p === PANEL_PATH; };

  // ---- what the server says
  async function getMap(hass, force) {
    const now = Date.now();
    if (st.map && !force && now - st.mapAt < MAP_TTL) return st.map;
    if (st.mapAsk) return st.mapAsk;
    st.mapAsk = (async () => {
      try {
        const r = await hass.callWS({ type: "jarvis/camera_pad_map" });
        st.map = (r && r.map && typeof r.map === "object") ? r.map : {};
      } catch (e) { st.map = st.map || {}; }
      st.mapAt = Date.now();
      st.mapAsk = null;
      return st.map;
    })();
    return st.mapAsk;
  }
  async function infoFor(hass, control) {
    const hit = st.info.get(control), now = Date.now();
    if (hit && now - hit.at < INFO_TTL) return hit.v;
    let v = null;
    try { v = await hass.callWS({ type: "jarvis/camera_ptz_info", entity_id: control }); } catch (e) { v = null; }
    const ok = !!(v && v.ptz && v.can_control);
    st.info.set(control, { at: now, v: ok });
    return ok;
  }
  async function stepPref(hass) {
    let v;
    try {
      const r = await Promise.race([hass.callWS({ type: "frontend/get_user_data", key: "jarvis_prefs" }), new Promise((res) => setTimeout(() => res(null), 1500))]);
      v = r && r.value && r.value.jarvis_ptz_step;
    } catch (e) { v = undefined; }
    if (!STEPS.includes(v)) {
      try { const c = JSON.parse(localStorage.getItem("jarvis_prefs:" + ((hass.user && hass.user.id) || "")) || "null"); v = c && c.jarvis_ptz_step; } catch (e) { v = undefined; }
    }
    return STEPS.includes(v) ? v : "medium";
  }

  // ---- the pad
  const CSS = `
    :host { pointer-events: auto !important; position: absolute; right: 8px; top: 8px; z-index: 6; width: 88px; height: 88px; box-sizing: border-box;
      display: grid; grid-template-columns: repeat(3, 1fr); grid-template-rows: repeat(3, 1fr); gap: 0; padding: 4px;
      border-radius: 50%; background: rgba(0, 0, 0, 0.45); box-shadow: 0 0 0 1px rgba(255, 255, 255, 0.25), 0 2px 8px rgba(0, 0, 0, 0.35);
      opacity: 0.9; transform-origin: 100% 0; transform: scale(var(--jh-pad-scale, 1));
      user-select: none; -webkit-user-select: none; touch-action: none; transition: opacity 0.15s; }
    :host(:hover), :host(:focus-within), :host([data-busy]) { opacity: 1; }
    button { border: 0; margin: 0; padding: 0; border-radius: 50%; background: transparent; color: #fff; font: 700 16px/1 sans-serif;
      text-shadow: 0 0 3px #000; cursor: pointer; pointer-events: auto; display: flex; align-items: center; justify-content: center; -webkit-tap-highlight-color: transparent; }
    button:hover, button:active { background: rgba(255, 255, 255, 0.3); }
    button[data-dir="up"] { grid-column: 2; grid-row: 1; } button[data-dir="left"] { grid-column: 1; grid-row: 2; }
    button[data-dir="right"] { grid-column: 3; grid-row: 2; } button[data-dir="down"] { grid-column: 2; grid-row: 3; }
    button[data-dir="stop"] { grid-column: 2; grid-row: 2; color: #ff5a5a; font-size: 0.8em; }
    /* step 522: on a touch screen (or at most 900 px wide) every button is at least 44 x 44 px; the desktop size stays */
    @media (pointer: coarse), (max-width: 900px) {
      :host { width: 140px; height: 140px; }
      button { min-width: 44px; min-height: 44px; font-size: 20px; }
    }`;
  const TOUCH_MQ = "(pointer: coarse), (max-width: 900px)";
  const touchSized = () => { try { return !!(window.matchMedia && window.matchMedia(TOUCH_MQ).matches); } catch (e) { return false; } };
  const GLYPH = { up: "▲", down: "▼", left: "◀", right: "▶", stop: "■" };
  const LABEL = { up: "Tilt up", down: "Tilt down", left: "Pan left", right: "Pan right", stop: "Stop" };
  // Home Assistant cards run their tap / hold logic ("action-handler") on pointer, mouse and touch events, with timers of its own, and
  // on a phone it fires the tap from those. So the pad takes the press itself, as early as possible:
  //  1. every pointer / mouse / touch / click event from a pad is stopped at the window AND the document in the CAPTURE phase (before
  //     any card, dialog or ancestor listener); the touch and pointer ones are also cancelled (preventDefault), so the browser
  //     makes no mouse events or click from them; the pad CSS has touch-action none;
  //  2. the move is done on the first press event (pointerdown, touchstart or mousedown), once per press; a click without a press
  //     before it (keyboard) does it too;
  //  3. safety net: for 600 ms after any event from a pad, a hass-more-info event (the pop-up Home Assistant opens on a tap) is
  //     stopped before anything listens to it.
  const SHIELD = ["click", "dblclick", "auxclick", "pointerdown", "pointerup", "pointermove", "pointercancel", "mousedown", "mouseup",
                  "touchstart", "touchend", "touchmove", "touchcancel", "contextmenu", "keydown", "keyup", "keypress", "dragstart"];
  const CANCEL = ["touchstart", "touchend", "touchmove", "touchcancel", "pointerdown", "pointerup", "pointercancel", "click", "dblclick", "auxclick", "contextmenu"];
  const PRESS = ["pointerdown", "touchstart", "mousedown"];
  const GUARD_MS = 600, SAME_PRESS_MS = 350, AFTER_PRESS_MS = 800;
  let guardUntil = 0;

  async function move(pad, dir) {
    const hass = hassOf();
    if (!hass) return;
    pad.setAttribute("data-busy", "1");
    try {
      await hass.callWS(dir === "stop" ? { type: "jarvis/camera_ptz", entity_id: pad.getAttribute("data-jh-campad"), action: "stop" } : { type: "jarvis/camera_ptz", entity_id: pad.getAttribute("data-jh-campad"), action: "move", direction: dir, step: await stepPref(hass) });
    } catch (err) {
      try { pad.dispatchEvent(new CustomEvent("hass-notification", { bubbles: true, composed: true, detail: { message: "Camera move: " + ((err && err.message) || err) } })); } catch (e2) { /* no toast */ }
    }
    pad.removeAttribute("data-busy");
  }

  const shield = (e) => {
    let path = [];
    try { path = e.composedPath ? e.composedPath() : []; } catch (x) { path = []; }
    const pad = path.find((n) => n && n.nodeType === 1 && n.hasAttribute && n.hasAttribute("data-jh-campad"));
    if (!pad) return;
    guardUntil = Date.now() + GUARD_MS;
    e.stopImmediatePropagation();
    e.stopPropagation();
    if (CANCEL.includes(e.type) && e.cancelable) e.preventDefault();
    if (PRESS.includes(e.type) || e.type === "click") {
      const b = path.find((n) => n && n.nodeType === 1 && n.matches && n.matches("button[data-dir]"));
      const now = Date.now(), press = e.type !== "click";
      // one move per press (pointerdown, touchstart and mousedown of one tap come together); a click right after a press is that same tap
      if (b && now - (pad.__jhPressAt || 0) > (press ? SAME_PRESS_MS : AFTER_PRESS_MS)) { move(pad, b.dataset.dir); }
      if (press) pad.__jhPressAt = now;
    }
  };
  const noMoreInfo = (e) => {
    if (Date.now() < guardUntil) { e.stopImmediatePropagation(); e.stopPropagation(); if (e.cancelable) e.preventDefault(); }
  };
  for (const target of [window, document]) {
    SHIELD.forEach((ev) => target.addEventListener(ev, shield, { capture: true, passive: false }));
    target.addEventListener("hass-more-info", noMoreInfo, true);
  }

  function makePad(control) {
    const pad = document.createElement("div");
    pad.setAttribute("data-jh-campad", control);
    pad.setAttribute("role", "group");
    pad.setAttribute("aria-label", "Camera control");
    const root = pad.attachShadow({ mode: "open" });
    const style = document.createElement("style");
    style.textContent = CSS;
    root.appendChild(style);
    for (const dir of ["up", "left", "stop", "right", "down"]) {
      const b = document.createElement("button");
      b.type = "button";
      b.setAttribute("data-dir", dir);
      b.setAttribute("title", LABEL[dir]);
      b.setAttribute("aria-label", LABEL[dir]);
      b.textContent = GLYPH[dir];
      root.appendChild(b);
    }
    return pad;
  }

  // ---- where pictures are
  const insideJarvis = (el) => { try { return !!(el.closest && el.closest(PANEL_TAG)); } catch (e) { return false; } };
  const camId = (v) => (typeof v === "string" && v.startsWith("camera.") ? v : "");
  const norm = (s) => String(s || "").trim().toLowerCase();

  // the Media page's camera player has no entity id, only the title of the item (a camera's name): found by the camera's own name
  function entityByTitle(hass, title) {
    const t = norm(title);
    if (!t || !hass || !hass.states) return "";
    const hits = Object.keys(hass.states).filter((id) => id.startsWith("camera.") &&
      norm((hass.states[id].attributes || {}).friendly_name) === t);
    return hits.length === 1 ? hits[0] : "";
  }

  // [{ el, entity, mount }]: the element that is the picture, the camera it shows, and where the pad goes (a shadow root or a parent)
  function candidates(hass) {
    const found = [];
    const walk = (root, depth, inPicture) => {
      if (!root || depth > MAX_DEPTH) return;
      let nodes;
      try { nodes = root.querySelectorAll("*"); } catch (e) { return; }
      for (const el of nodes) {
        const tag = el.localName;
        if (tag === PANEL_TAG) continue;                       // the JARVIS page: its own controls (its children are not walked)
        let entity = "", kind = "";
        if (tag === "hui-image") { entity = camId(el.cameraImage) || camId(el.entity); kind = "image"; }
        else if (tag === "ha-camera-stream") { entity = camId(el.stateObj && el.stateObj.entity_id); kind = "stream"; }
        else if (tag === "dialog-media-player") { entity = entityByTitle(hass, el._params && el._params.title); kind = "media"; }
        let picture = inPicture;
        if (entity && !inPicture && !insideJarvis(el)) { found.push({ el, entity, kind }); picture = true; }   // outermost picture only
        if (el.shadowRoot && tag !== PANEL_TAG) walk(el.shadowRoot, depth + 1, picture);
      }
    };
    walk(document, 0, false);
    return found;
  }

  function mountOf(c) {
    const el = c.el;
    if (c.kind === "media") {   // the dialog's player: put the pad next to the video / picture itself
      const root = el.shadowRoot;
      const media = root && root.querySelector("ha-hls-player, ha-web-rtc-player, video, img");
      if (!media) return null;
      return media.shadowRoot && media.localName.startsWith("ha-") ? { host: media, root: media.shadowRoot } : { host: media.parentNode, root: media.parentNode };
    }
    return el.shadowRoot ? { host: el, root: el.shadowRoot } : { host: el.parentNode, root: el.parentNode };
  }

  function placeScale(pad, host) {
    let w = 0, h = 0;
    try { const r = host.getBoundingClientRect(); w = r.width; h = r.height; } catch (e) { /* none */ }
    // small cards: the pad shrinks (never below half); on touch (step 522) never, so its buttons stay 44 px
    const k = touchSized() ? 1 : w > 0 && h > 0 ? Math.max(0.5, Math.min(1, w / 260, h / 140)) : 1;
    pad.style.setProperty("--jh-pad-scale", String(k));
  }

  function ensurePositioned(host) {
    try {
      if (host && host.nodeType === 1 && getComputedStyle(host).position === "static") host.style.position = "relative";
    } catch (e) { /* none */ }
  }

  function drop(c) {
    const rec = PADS.get(c.el);
    if (rec && rec.pad && rec.pad.parentNode) rec.pad.parentNode.removeChild(rec.pad);
    PADS.delete(c.el);
  }

  // small tiles (a 2-column phone grid, about 200 px) get no pad at all: the picture must be at least MIN_W wide when it is drawn.
  // An unmeasurable width (0: not laid out) does not hide it. A ResizeObserver follows every picture seen, so a tile that is
  // resized (rotation, another grid) loses or gets its pad at once; the 2 s scan is the fallback.
  const MIN_W = 300;
  const widthOf = (host) => { try { return host.getBoundingClientRect().width || 0; } catch (e) { return 0; } };
  const tooSmall = (w) => w > 0 && w < MIN_W;
  const WATCHED = new WeakMap();                 // picture's host -> the picture element the pad is keyed by
  let ro = null;
  function watch(host, el) {
    if (typeof ResizeObserver !== "function" || !host || host.nodeType !== 1 || WATCHED.has(host)) return;
    try {
      ro = ro || new ResizeObserver((entries) => {
        let again = false;
        for (const en of entries) {
          const key = WATCHED.get(en.target), w = en.contentRect ? en.contentRect.width : widthOf(en.target);
          const rec = key && PADS.get(key);
          if (tooSmall(w)) { if (rec && rec.pad.parentNode) rec.pad.parentNode.removeChild(rec.pad); if (key) PADS.delete(key); }
          else if (!rec || !rec.pad.isConnected) again = true;
        }
        if (again) scan();
      });
      WATCHED.set(host, el);
      ro.observe(host);
    } catch (e) { /* no observer: the scan does it */ }
  }

  async function handle(hass, c) {
    const map = await getMap(hass, false);
    let control = map[c.entity];
    if (!control && Date.now() - st.mapAt > 20000) { control = (await getMap(hass, true))[c.entity]; }   // a camera added meanwhile
    if (!control || !(await infoFor(hass, control))) { drop(c); return; }
    const mount = mountOf(c);
    if (!mount || !mount.root) return;
    watch(mount.host, c.el);
    if (tooSmall(widthOf(mount.host))) { drop(c); return; }
    let rec = PADS.get(c.el);
    if (rec && rec.pad.isConnected && rec.root === mount.root && rec.entity === c.entity) {
      if (rec.control !== control) { rec.control = control; rec.pad.setAttribute("data-jh-campad", control); }
      placeScale(rec.pad, mount.host);
      return;
    }
    if (rec && rec.pad.parentNode) rec.pad.parentNode.removeChild(rec.pad);
    const pad = makePad(control);
    ensurePositioned(mount.host);
    mount.root.appendChild(pad);
    PADS.set(c.el, { pad, entity: c.entity, control, root: mount.root });
    placeScale(pad, mount.host);
  }

  async function scan() {
    if (st.busy) return;
    const hass = hassOf();
    if (!hass || !hass.callWS) return;
    st.busy = true;
    try {
      if (onJarvisRoute()) return;
      for (const c of candidates(hass)) await handle(hass, c);
    } catch (e) { /* a scan never breaks the page */ }
    finally { st.busy = false; }
  }

  const tick = () => { if (!document.hidden) scan(); };
  st.timer = setInterval(tick, SCAN_MS);
  window.addEventListener("location-changed", () => setTimeout(tick, 400));
  window.addEventListener("hass-more-info", () => setTimeout(tick, 400));
  window.addEventListener("show-dialog", () => setTimeout(tick, 600));
  setTimeout(tick, 1500);
})();
