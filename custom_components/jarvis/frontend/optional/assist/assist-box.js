// Clean Jarvis "a bigger Assist pop-up" (step 713, optional_looks.py). On a large window (at least 1024 x 700) Home Assistant's own Assist
// pop-up (ha-voice-command-dialog) opens at min(72% of the width, 1150 px) by 85% of the height, can be moved by its header and resized by
// its edges and its bottom right corner (mouse, pen and touch). A double click on the header puts it back.
// - Place and size belong to the Home Assistant login (frontend user data, key jh_assist_box; null = the default). They are read once per
//   page and always fitted into the window as it is now; what was stored is kept for the next larger window.
// - On a smaller window nothing is touched: Home Assistant fills the whole screen on a phone.
// If Home Assistant changes its pop-up, this does nothing. Added to every page with add_extra_js_url, with a content hash (?v=); a second
// copy does nothing.
(() => {
  if (window.__jhAssistBox) return;
  window.__jhAssistBox = true;
  const DIALOG = "ha-voice-command-dialog", KEY = "jh_assist_box", HANDLE = "jh-assist-handle";
  const WIDE = 1024, TALL = 700;       // from this window size on
  const MIN_W = 360, MIN_H = 420, MOVED = 3;
  const BUTTONS = "button, a, input, ha-icon-button, ha-button, ha-dropdown, ha-dropdown-item, [role='button'], [role='menuitem']";
  const OURS = ["position", "width", "min-width", "max-width", "height", "min-height", "max-height", "left", "top", "right", "bottom", "margin", "transform"];

  let dialog = null, seen = null;      // the pop-up, and the observer on it
  let box = null, asked = null;        // the stored { x, y, w, h } (null: the default), and the login it was read for
  let hands = null;                    // the drag that goes on now

  const app = () => document.querySelector("home-assistant");
  const hassOf = () => (dialog && dialog.hass) || (app() || {}).hass;
  const large = () => window.innerWidth >= WIDE && window.innerHeight >= TALL;
  const inside = (root, sel) => (root && root.shadowRoot && root.shadowRoot.querySelector(sel)) || null;
  const surface = () => inside(inside(inside(dialog, "ha-dialog"), "wa-dialog"), "dialog");
  const header = () => inside(dialog, "ha-dialog-header");
  const between = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const good = (b) => !!b && ["x", "y", "w", "h"].every((k) => Number.isFinite(b[k]));

  const fitted = (b) => {
    const W = window.innerWidth, H = window.innerHeight;
    const w = between(b ? b.w : Math.min(0.72 * W, 1150), MIN_W, W), h = between(b ? b.h : 0.85 * H, MIN_H, H);
    return { w: Math.round(w), h: Math.round(h), x: Math.round(between(b ? b.x : (W - w) / 2, 0, W - w)), y: Math.round(between(b ? b.y : (H - h) / 2, 0, H - h)) };
  };

  const draw = () => {
    const s = surface(), h = header();
    if (!s) return;
    if (!large()) {
      if (!s.__jhBox) return;
      s.__jhBox = false;
      OURS.forEach((p) => s.style.removeProperty(p));
      s.querySelectorAll("." + HANDLE).forEach((e) => e.remove());
      if (h) ["cursor", "touch-action", "user-select"].forEach((p) => h.style.removeProperty(p));
      return;
    }
    const b = fitted(box), px = (v) => v + "px";
    const css = { position: "fixed", width: px(b.w), "min-width": px(b.w), "max-width": px(b.w), height: px(b.h), "min-height": px(b.h),
      "max-height": px(b.h), left: px(b.x), top: px(b.y), right: "auto", bottom: "auto", margin: "0", transform: "none" };
    OURS.forEach((p) => s.style.setProperty(p, css[p], "important"));   // else ha-dialog's own ::part(dialog) rules win
    if (h) { h.style.cursor = "move"; h.style.touchAction = "none"; h.style.userSelect = "none"; }
    if (!s.__jhBox) handles(s);
    s.__jhBox = true;
  };

  const save = () => {
    try { hassOf().callWS({ type: "frontend/set_user_data", key: KEY, value: box }).catch(() => {}); } catch (e) { /* it holds for this page */ }
  };

  // ---- moving and resizing. how: "move", or the edges that follow the pointer (n, e, s, w)
  const grab = (ev, el, how) => {
    if (hands || !large() || (ev.pointerType === "mouse" && ev.button !== 0)) return;
    hands = { id: ev.pointerId, el, how, x: ev.clientX, y: ev.clientY, from: fitted(box), was: box, moved: false };
    try { el.setPointerCapture(ev.pointerId); } catch (e) { /* the events still come while the pointer is over it */ }
  };
  const drag = (ev) => {
    if (!hands || ev.pointerId !== hands.id) return;
    const dx = ev.clientX - hands.x, dy = ev.clientY - hands.y, f = hands.from, how = hands.how, W = window.innerWidth, H = window.innerHeight;
    if (!hands.moved && Math.hypot(dx, dy) < MOVED) return;   // a click, or half a double click
    hands.moved = true;
    const b = { ...f };
    if (how === "move") {
      b.x = f.x + dx;
      b.y = f.y + dy;
    } else {
      if (how.includes("e")) b.w = between(f.w + dx, MIN_W, W - f.x);
      if (how.includes("s")) b.h = between(f.h + dy, MIN_H, H - f.y);
      if (how.includes("w")) { b.w = between(f.w - dx, MIN_W, f.x + f.w); b.x = f.x + f.w - b.w; }
      if (how.includes("n")) { b.h = between(f.h - dy, MIN_H, f.y + f.h); b.y = f.y + f.h - b.h; }
    }
    box = fitted(b);
    draw();
  };
  const drop = (ev) => {
    if (!hands || ev.pointerId !== hands.id) return;
    const { moved, was } = hands;
    hands = null;
    if (!moved) return;
    if (ev.type === "pointercancel") { box = was; draw(); return; }
    save();
  };
  const follow = (el) => {
    el.addEventListener("pointermove", drag);
    el.addEventListener("pointerup", drop);
    el.addEventListener("pointercancel", drop);
  };

  const handles = (s) => {
    const wide = window.matchMedia("(pointer: coarse)").matches ? 12 : 4;   // narrow for a mouse: the scroll bar is at the same edge
    const edges = { n: `left:0;right:0;top:0;height:${wide}px;cursor:ns-resize`, s: `left:0;right:0;bottom:0;height:${wide}px;cursor:ns-resize`,
      w: `top:0;bottom:0;left:0;width:${wide}px;cursor:ew-resize`, e: `top:0;bottom:0;right:0;width:${wide}px;cursor:ew-resize`,
      se: "right:0;bottom:0;width:26px;height:26px;cursor:nwse-resize" };   // the round corner of the pop-up cuts off its tip
    for (const [how, css] of Object.entries(edges)) {
      const e = document.createElement("div");
      e.className = HANDLE;
      e.dataset.edge = how;
      e.style.cssText = "position:absolute;z-index:10;touch-action:none;" + css;
      e.addEventListener("pointerdown", (ev) => { ev.preventDefault(); ev.stopPropagation(); grab(ev, e, how); });
      follow(e);
      s.appendChild(e);
    }
  };

  const onButton = (ev, h) => {
    for (const n of ev.composedPath()) {
      if (n === h) return false;
      if (n && n.nodeType === 1 && n.matches(BUTTONS)) return true;
    }
    return true;
  };
  const wire = (h) => {
    if (h.__jhBox) return;
    h.__jhBox = true;
    h.addEventListener("pointerdown", (ev) => { if (!onButton(ev, h)) grab(ev, h, "move"); });
    follow(h);
    h.addEventListener("dblclick", (ev) => {
      if (!large() || onButton(ev, h)) return;
      box = null;
      draw();
      save();
    });
  };

  const load = () => {
    const hass = hassOf(), uid = hass && hass.user && hass.user.id;
    if (!uid || asked === uid) return;
    asked = uid;
    hass.callWS({ type: "frontend/get_user_data", key: KEY }).then((r) => {
      if (hands) return;
      box = r && good(r.value) ? r.value : null;
      draw();
    }).catch(() => { asked = null; });
  };

  const look = (tries) => {
    try {
      const d = app().shadowRoot.querySelector(DIALOG);
      if (d !== dialog) {
        if (seen) seen.disconnect();
        seen = null;
        dialog = d;
      }
      if (!d) return;
      load();
      if (d.shadowRoot && !seen) {
        seen = new MutationObserver(() => look());
        seen.observe(d.shadowRoot, { childList: true, subtree: true });
      }
      if (!inside(d, "ha-dialog")) return;   // closed
      const s = surface(), h = header();
      if (!s || !h) {                        // its parts are drawn one after the other
        const left = tries === undefined ? 60 : tries;
        if (left > 0) requestAnimationFrame(() => look(left - 1));
        return;
      }
      wire(h);
      if (!s.__jhBox) draw();
    } catch (e) { /* leave the pop-up as Home Assistant has it */ }
  };

  window.addEventListener("resize", () => { try { draw(); } catch (e) { /* as above */ } });
  customElements.whenDefined("home-assistant").then(() => {
    const root = app() && app().shadowRoot;
    if (!root) return;
    new MutationObserver(() => look()).observe(root, { childList: true });   // Home Assistant puts its pop-ups here
    customElements.whenDefined(DIALOG).then(() => look());
    look();
  });
})();
