// Clean Jarvis "Spoken replies on/off" (step 710, optional_looks.py). A speaker button in the header of Home Assistant's own Assist
// pop-up (ha-voice-command-dialog), for every assistant. Off: the answer is still shown, but no voice is heard. On (the default): as
// Home Assistant does it.
// - The choice belongs to the Home Assistant login (frontend user data, key jh_assist_mute, true = off), so it is the same on every
//   device of that login. It is read once per page (a subscription, so a change on another device arrives too) and written on a click.
// - The voice is made silent, not stopped: the pop-up waits for the audio's "ended" event before it listens again.
// - Only audio from /api/tts_proxy/ that starts while the pop-up is open is touched, never a camera, music or another page's voice.
// If Home Assistant changes its pop-up, this does nothing and the pop-up works as before. Added to every page with add_extra_js_url,
// with a content hash (?v=); a second copy does nothing.
(() => {
  if (window.__jhAssistMute) return;
  window.__jhAssistMute = true;
  const DIALOG = "ha-voice-command-dialog", KEY = "jh_assist_mute", BTN = "jh-assist-mute", CLEAR = "jh-assist-clear";
  const LABEL = "Spoken replies on/off";
  const ON = "M14,3.23V5.29C16.89,6.15 19,8.83 19,12C19,15.17 16.89,17.84 14,18.7V20.77C18,19.86 21,16.28 21,12C21,7.72 18,4.14 14,3.23M16.5,12C16.5,10.23 15.5,8.71 14,7.97V16C15.5,15.29 16.5,13.76 16.5,12M3,9V15H7L12,20V4L7,9H3Z";
  const OFF = "M12,4L9.91,6.09L12,8.18M4.27,3L3,4.27L7.73,9H3V15H7L12,20V13.27L16.25,17.53C15.58,18.04 14.83,18.46 14,18.7V20.77C15.38,20.45 16.63,19.82 17.68,18.96L19.73,21L21,19.73L12,10.73M19,12C19,12.94 18.8,13.82 18.46,14.64L19.97,16.15C20.62,14.91 21,13.5 21,12C21,7.72 18,4.14 14,3.23V5.29C16.89,6.15 19,8.83 19,12M16.5,12C16.5,10.23 15.5,8.71 14,7.97V10.18L16.45,12.63C16.5,12.43 16.5,12.21 16.5,12Z";

  let muted = false, asked = null;     // asked: the login whose choice was read
  let dialog = null, seen = null;      // the pop-up, and the observer on it
  let voice = null;                    // the last reply audio (the pop-up plays one at a time)
  const own = new WeakMap();           // reply audio -> its own { muted, volume }

  const app = () => document.querySelector("home-assistant");
  const hassOf = () => {
    const h = (dialog && dialog.hass) || (app() || {}).hass;
    return h && typeof h.callWS === "function" && h.user && h.user.id ? h : null;
  };
  const header = () => {
    const root = dialog && dialog.isConnected && dialog.shadowRoot;
    return (root && root.querySelector("ha-dialog-header")) || null;
  };

  // ---- the voice
  const apply = () => {
    if (!voice) return;
    const o = own.get(voice);
    voice.muted = muted || o.muted;
    voice.volume = muted ? 0 : o.volume;
  };
  const play = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function () {
    try {
      if (String(this.currentSrc || this.src || "").includes("/api/tts_proxy/") && header()) {
        if (!own.has(this)) own.set(this, { muted: this.muted, volume: this.volume });
        voice = this;
        apply();
      }
    } catch (e) { /* the voice plays as Home Assistant wants it */ }
    return play.apply(this, arguments);
  };

  // ---- the choice
  const show = () => {
    const h = header(), b = h && h.querySelector("." + BTN);
    if (b) b.path = muted ? OFF : ON;
  };
  const set = (value) => {
    muted = value === true;
    apply();
    show();
  };
  const load = () => {
    const hass = hassOf();
    if (!hass || asked === hass.user.id) return;
    asked = hass.user.id;
    const once = () => hass.callWS({ type: "frontend/get_user_data", key: KEY }).then((r) => set(r && r.value), () => { asked = null; });
    const conn = hass.connection;
    if (!conn || typeof conn.subscribeMessage !== "function") { once(); return; }
    conn.subscribeMessage((r) => set(r && r.value), { type: "frontend/subscribe_user_data", key: KEY }).catch(once);
  };
  const toggle = () => {
    set(!muted);
    const hass = hassOf();
    if (hass) hass.callWS({ type: "frontend/set_user_data", key: KEY, value: muted }).catch(() => {});   // not saved: it holds for this page
  };

  // ---- the button, between Clear history (when that option is on) and Home Assistant's help button
  const button = () => {
    const h = header();
    if (!h || h.querySelector("." + BTN) || !customElements.get("ha-icon-button")) return;
    const b = document.createElement("ha-icon-button");
    b.className = BTN;
    b.slot = "actionItems";
    b.path = muted ? OFF : ON;
    b.label = LABEL;
    b.title = LABEL;
    b.addEventListener("click", (ev) => {
      ev.stopPropagation();
      try { if (window.jhHaptic) window.jhHaptic("light", b); } catch (e) { /* no haptics */ }
      toggle();
    });
    h.insertBefore(b, h.querySelector('[slot="actionItems"]:not(.' + CLEAR + ")"));
  };

  const look = () => {
    try {
      const d = app().shadowRoot.querySelector(DIALOG);
      if (d !== dialog) {
        if (seen) seen.disconnect();
        seen = null;
        dialog = d;
      }
      if (!d || !d.shadowRoot) return;
      if (!seen) {   // drawn when it opens, and again when Home Assistant draws it anew
        seen = new MutationObserver(look);
        seen.observe(d.shadowRoot, { childList: true, subtree: true });
      }
      if (!header()) return;
      load();
      button();
    } catch (e) { /* leave the pop-up as Home Assistant has it */ }
  };

  customElements.whenDefined("home-assistant").then(() => {
    const root = app() && app().shadowRoot;
    if (!root) return;
    new MutationObserver(look).observe(root, { childList: true });   // Home Assistant puts its pop-ups here
    customElements.whenDefined(DIALOG).then(look);
    look();
  });
})();
