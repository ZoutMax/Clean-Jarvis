// Clean Jarvis "the chat remembers" (step 712, optional_looks.py). Home Assistant's own Assist pop-up (ha-voice-command-dialog) starts empty
// every time. JARVIS keeps each login's chat per assistant until it is cleared (assist_memory.py); this shows it again when the pop-up
// opens or another assistant is picked, and Clear history (the bin at the top) deletes it.
// - Only this login's own messages ever come back (jarvis/assist_history). Nothing is kept in the browser.
// - JARVIS's own agent, and a server without the command, answer "no memory": then this does nothing at all.
// - The older Assist history add-on (assist-history.js) may be on too. It puts its own copy of the last messages in the chat: for an
//   assistant with a memory that copy is left out. Its Clear history button is used when it is there; else this adds one.
// If Home Assistant changes its pop-up, this does nothing. Added to every page with add_extra_js_url, with a content hash (?v=); a second
// copy does nothing.
(() => {
  if (window.__jhAssistMemory) return;
  window.__jhAssistMemory = true;
  const DIALOG = "ha-voice-command-dialog", CHAT = "ha-assist-chat", CLEAR = "jh-assist-clear";
  const WAIT_BUTTON = 1000;            // ms the older add-on gets to put its own Clear history button
  const BIN = "M15,16H19V18H15V16M15,8H22V10H15V8M15,12H21V14H15V12M11,10V18H5V10H11M13,8H3V18A2,2 0 0,0 5,20H11A2,2 0 0,0 13,18V8M14,5H11L10,4H6L5,5H2V7H14V5Z";

  let dialog = null, seen = null;      // the pop-up, and the observer on it
  let now = null;                      // the chat that is shown: { chat, pid, memory, old, own }

  const app = () => document.querySelector("home-assistant");
  const call = (type, pid) => ((dialog && dialog.hass) || app().hass).callWS({ type, pipeline: pid });
  const known = (st, m) => st.old.includes(m) || st.own.has(m) || !!(m && m.jhLoading);   // jhLoading: the bubble of step 711

  // greeting, the remembered messages, what was said since: anything else before the first message said here is another copy
  const tidy = (st) => {
    const conv = st.chat._conversation;
    if (!st.old.length || !Array.isArray(conv)) return;
    let g = 0;
    while (g < conv.length && conv[g] && conv[g].who === "hass" && !known(st, conv[g])) g++;
    let first = conv.findIndex((m) => m && !st.old.includes(m) && known(st, m));
    if (first < 0) first = conv.length;
    const want = [...conv.slice(0, Math.min(g, first)), ...st.old, ...conv.slice(first)];
    if (want.length !== conv.length || want.some((m, i) => m !== conv[i])) st.chat._conversation = want;
  };

  const watch = (st) => {
    const chat = st.chat;
    if (chat.__jhMemory) { chat.__jhMemory = st; return true; }
    const add = chat._addMessage, will = chat.willUpdate;
    if (typeof add !== "function" || typeof will !== "function" || !Array.isArray(chat._conversation)) return false;
    chat.__jhMemory = st;
    chat._addMessage = function (m) {
      if (m && typeof m === "object") this.__jhMemory.own.add(m);
      return add.apply(this, arguments);
    };
    chat.willUpdate = function () {    // before it is drawn, so a second copy is never seen
      const r = will.apply(this, arguments);
      try { tidy(this.__jhMemory); } catch (e) { /* leave the chat as it is */ }
      return r;
    };
    return true;
  };

  const forget = (st) => {
    st.old = [];
    call("jarvis/assist_history_clear", st.pid).catch(() => {});
  };

  const header = () => dialog && dialog.shadowRoot && dialog.shadowRoot.querySelector("ha-dialog-header");
  const button = (st) => {
    const h = header();
    if (now !== st || !st.memory || !h || h.querySelector("." + CLEAR) || !customElements.get("ha-icon-button")) return;
    const b = document.createElement("ha-icon-button");
    b.className = CLEAR + " " + CLEAR + "-memory";
    b.slot = "actionItems";
    b.path = BIN;
    b.label = "Clear history";
    b.title = "Clear history";
    b.addEventListener("click", (ev) => {
      ev.stopPropagation();
      try {
        if (window.jhHaptic) window.jhHaptic("warning", b);
        const chat = now.chat, conv = chat._conversation || [], first = conv.findIndex((m) => m && m.who === "user");
        chat._conversation = (first < 0 ? conv : conv.slice(0, first)).filter((m) => m.who === "hass" && !now.own.has(m));   // the greeting
        if ("_conversationId" in chat) chat._conversationId = null;   // and a new conversation
      } catch (e) { /* the memory is cleared all the same */ }
    });
    h.insertBefore(b, h.querySelector('[slot="actionItems"]'));
  };

  // any Clear history button of the pop-up, before its own handler empties the chat
  const clicked = (ev) => {
    try {
      const hit = ev.composedPath().some((n) => n && n.classList && n.classList.contains(CLEAR));
      if (hit && now && now.memory) forget(now);
    } catch (e) { /* the button does its own work */ }
  };

  const start = (chat, pid) => {
    const st = now = { chat, pid, memory: false, old: [], own: new WeakSet() };
    if (!watch(st)) return;
    call("jarvis/assist_history", pid).then((r) => {
      if (now !== st || !chat.isConnected || !r || r.memory !== true || !Array.isArray(r.messages)) return;
      st.memory = true;
      st.old = r.messages.filter((m) => m && typeof m.text === "string")
        .map((m) => ({ who: m.role === "user" ? "user" : "hass", text: m.text, thinking: "", tool_calls: {} }));
      tidy(st);
      setTimeout(() => button(st), WAIT_BUTTON);
    }).catch(() => { /* a server without the command: as before */ });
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
        d.shadowRoot.addEventListener("click", clicked, true);
      }
      const chat = d && d.shadowRoot && d.shadowRoot.querySelector(CHAT), pid = chat && chat.pipeline && chat.pipeline.id;
      if (!pid) {
        now = null;
        const own = d && d.shadowRoot && d.shadowRoot.querySelector("." + CLEAR + "-memory");
        if (own) own.remove();         // the next assistant may have no memory
        return;
      }
      if (!now || now.chat !== chat || now.pid !== pid) start(chat, pid);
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
