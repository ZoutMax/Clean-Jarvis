// Clean Jarvis "the model is loading" (step 711, optional_looks.py). A local model leaves the memory after a while without use; the first
// answer then waits until it is loaded again, and Home Assistant's own Assist pop-up (ha-voice-command-dialog) shows nothing meanwhile.
// - When the pop-up opens, and when another assistant is picked, JARVIS is asked (jarvis/assistant_ready) whether that assistant's model
//   is in memory. If not, an info line says so, in the style of Home Assistant's own lines there. It is asked again every 10 seconds.
// - A message sent meanwhile gets the same text as a first bubble. It stays in the chat, but Assist history does not keep it.
// - The line goes when the model is in memory. The server already names a model that is still loading, so after a message the line also
//   waits for the first sign of the answer.
// If Home Assistant changes its pop-up, or JARVIS does not know the question, this does nothing. Added to every page with
// add_extra_js_url, with a content hash (?v=); a second copy does nothing.
(() => {
  if (window.__jhAssistLoading) return;
  window.__jhAssistLoading = true;
  const DIALOG = "ha-voice-command-dialog", CHAT = "ha-assist-chat", LINE = "jh-assist-loading";
  const EVERY = 10;                    // seconds between two questions while the model is not ready
  const words = (name) => (name || "This assistant") + " is loading its model, the first answer can take a few minutes.";

  let dialog = null, seen = null;      // the pop-up, and the observer on it
  let now = null;                      // the chat that is shown: { chat, pid, loading, ready, text, bubble, timer, ticks, waited }

  const app = () => document.querySelector("home-assistant");
  const live = (st) => now === st && st.chat.isConnected;

  // a message was sent while the model was loading, and nothing of its answer is there yet
  const waiting = (st) => {
    const conv = st.bubble && st.chat._processing && st.chat._conversation;
    if (!Array.isArray(conv)) return false;
    return !conv.slice(conv.indexOf(st.bubble) + 1).some((m) => m && m.who === "hass"
      && (m.error || m.thinking || (m.text && m.text !== "\u2026") || Object.keys(m.tool_calls || {}).length));
  };

  const draw = (st) => {
    const root = st.chat.shadowRoot, old = root && root.querySelector("." + LINE);
    if (!st.loading) { if (old) old.remove(); return; }
    const messages = root && root.querySelector(".messages");
    if (old || !messages) return;
    const line = document.createElement("ha-alert");
    line.className = LINE;
    line.alertType = "info";
    line.style.marginBottom = "8px";
    line.textContent = st.text;
    messages.parentNode.insertBefore(line, messages);   // above the messages, so a long chat does not scroll it away
  };

  const stop = (st) => {
    clearInterval(st.timer);
    st.timer = null;
    st.loading = false;
    draw(st);
  };

  const ask = (st) => {
    const hass = (dialog && dialog.hass) || app().hass;
    return hass.callWS({ type: "jarvis/assistant_ready", pipeline: st.pid }).then((r) => {
      if (!live(st)) return;
      st.ready = !(r && r.ready === false);
      if (st.ready) { if (!waiting(st)) stop(st); return; }
      st.text = words(r.name);
      st.loading = true;
      draw(st);
      if (!st.timer) st.timer = setInterval(() => tick(st), 1000);
    }).catch(() => stop(st));
  };

  const tick = (st) => {
    try {
      if (!live(st)) { stop(st); return; }
      draw(st);
      const waits = waiting(st), answered = st.waited && !waits;
      st.waited = waits;
      if (st.ready && !waits) stop(st);
      else if (answered || ++st.ticks % EVERY === 0) ask(st);   // an instant answer needs no model: then it may still be loading
    } catch (e) { stop(st); }
  };

  // the bubble goes between the message and the place of its answer
  const watchMessages = (st) => {
    const chat = st.chat, add = chat._addMessage;
    if (typeof add !== "function" || chat.__jhLoadingAdd) return;
    chat.__jhLoadingAdd = true;
    chat._addMessage = function (m) {
      try {
        const conv = this._conversation, last = Array.isArray(conv) && conv[conv.length - 1];
        const cur = now && now.chat === this ? now : null;
        if (cur && cur.loading && !cur.ready && m && m.who === "hass" && !m.error && last && last.who === "user") {
          cur.bubble = { who: "hass", text: cur.text, thinking: "", tool_calls: {}, jhLoading: true };
          add.call(this, cur.bubble);
        }
      } catch (e) { /* the message itself always goes on */ }
      return add.apply(this, arguments);
    };
  };

  const look = () => {
    try {
      const d = app().shadowRoot.querySelector(DIALOG);
      if (d !== dialog) {
        if (seen) seen.disconnect();
        seen = null;
        dialog = d;
      }
      if (d && d.shadowRoot && !seen) {
        seen = new MutationObserver(look);
        seen.observe(d.shadowRoot, { childList: true, subtree: true });
      }
      const chat = d && d.shadowRoot && d.shadowRoot.querySelector(CHAT), pid = chat && chat.pipeline && chat.pipeline.id;
      if (now && now.chat === chat && now.pid === pid) return;
      if (now) stop(now);
      now = pid ? { chat, pid, loading: false, ready: true, text: "", bubble: null, timer: null, ticks: 0, waited: false } : null;
      if (!now) return;
      watchMessages(now);
      ask(now);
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
