/* jh-haptic (step 156) BEGIN - one shared haptic helper for the JARVIS panel, the optional cards, Household Chat and the login
   screen; the same block is in each file and the first one loaded defines it (window.jhHaptic). jhHaptic(type, el):
   - fires Home Assistant's own "haptic" event (the Home Assistant apps on Android and iOS turn it into a native haptic);
   - in a mobile browser without the app: navigator.vibrate with a pattern per type (Android browsers; iOS Safari has none);
   - only on touch screens (pointer: coarse), never with prefers-reduced-motion, never when this login switched it off
     (frontend user data "jh_haptics", default on), and at most one pulse per 80 ms (a stronger type may follow a tap at once).
   Types: selection (tabs, pickers, dropdowns), light (buttons, arrows, toggles), medium (long press), heavy, success (an action
   confirmed), warning (sent but not confirmed; a destructive confirmation), failure (refused or failed). */
(() => {
  if (window.jhHaptic) return;
  const PAT = { selection: 5, light: 10, medium: 20, heavy: 30, success: [10, 40, 10], warning: [20, 60, 20],
                failure: [30, 60, 30, 60, 30] };
  const RANK = { selection: 1, light: 1, medium: 2, heavy: 3, success: 3, warning: 3, failure: 3 };
  const S = window.__jhHapticState = { on: true, last: 0, rank: 0, loaded: null, sent: [], v: 1 };
  const mm = (q) => { try { return !!(window.matchMedia && window.matchMedia(q).matches); } catch (e) { return false; } };
  window.jhHapticLoad = (hass) => {   // this login's switch (frontend user data), read once per login
    const uid = hass && hass.user && hass.user.id;
    if (!uid || typeof hass.callWS !== "function") return Promise.resolve(S.on);
    if (S.loaded && S.loaded.uid === uid) return S.loaded.p;
    let p;
    try {
      p = Promise.resolve(hass.callWS({ type: "frontend/get_user_data", key: "jh_haptics" }))
        .then((r) => { if (r && typeof r.value === "boolean") S.on = r.value; return S.on; }).catch(() => S.on);
    } catch (e) { p = Promise.resolve(S.on); }   // offline: the default stands
    S.loaded = { uid, p };
    return p;
  };
  window.jhHapticOn = () => S.on;
  window.jhHapticSet = (hass, on) => {
    S.on = !!on;
    try { return hass.callWS({ type: "frontend/set_user_data", key: "jh_haptics", value: !!on }); } catch (e) { return Promise.resolve(); }
  };
  window.jhHaptic = (type, el) => {
    if (!PAT[type]) type = "light";
    if (!S.on || !mm("(pointer: coarse)") || mm("(prefers-reduced-motion: reduce)")) return false;
    const now = Date.now(), rank = RANK[type];
    if (now - S.last < 80 && rank <= S.rank) return false;   // throttled: a held or repeated button does not buzz on and on
    S.last = now; S.rank = rank;
    S.sent.push(type); if (S.sent.length > 50) S.sent.shift();
    const app = !!(window.externalApp || (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.externalBus));
    const frontend = !!document.querySelector("home-assistant");
    try {
      const target = el && el.isConnected ? el : window;
      target.dispatchEvent(new CustomEvent("haptic", { detail: type, bubbles: true, composed: true }));
    } catch (e) { /* no event support */ }
    if (app && !frontend) {   // a page of the app without Home Assistant's frontend (the login screen): tell the app directly
      const msg = { id: now, type: "haptic", payload: { hapticType: type } };
      try {
        if (window.externalApp && window.externalApp.externalBus) window.externalApp.externalBus(JSON.stringify(msg));
        else window.webkit.messageHandlers.externalBus.postMessage(msg);
      } catch (e) { /* the app has no bus here */ }
    } else if (!app && navigator.vibrate) {   // a plain mobile browser: vibrate (the app does its own haptics)
      try { navigator.vibrate(PAT[type]); } catch (e) { /* not allowed */ }
    }
    return true;
  };
  // what a tap means: a choice (tabs, chips, pickers) is "selection", any other button "light"
  const SEL = '[role="tab"], .tab, [data-tab], [data-settings-section], [data-step], [aria-pressed], [aria-selected], .seg button, [class*="chip"]';
  const BTN = 'button, [role="button"], .ctrl, a.btn, ha-icon-button, ha-button, mwc-button';
  window.jhHapticWire = (root) => {   // one listener per root: taps and changes inside it give their pulse
    if (!root || root.__jhHaptic) return;
    root.__jhHaptic = true;
    const pick = (e, sel) => {
      for (const n of (e.composedPath ? e.composedPath() : [e.target])) {
        if (n === root) break;
        if (n && n.nodeType === 1 && n.matches && n.matches(sel)) return n;
      }
      return null;
    };
    root.addEventListener("click", (e) => {
      const own = pick(e, "[data-haptic]");
      if (own) { if (own.dataset.haptic !== "none") window.jhHaptic(own.dataset.haptic, own); return; }
      const sel = pick(e, SEL);
      if (sel) { if (!sel.disabled) window.jhHaptic("selection", sel); return; }
      const btn = pick(e, BTN);
      if (btn && !btn.disabled) window.jhHaptic("light", btn);
    }, true);
    root.addEventListener("change", (e) => {
      const t = e.composedPath ? e.composedPath()[0] : e.target;
      if (!t || !t.tagName) return;
      if (t.dataset && t.dataset.haptic) { if (t.dataset.haptic !== "none") window.jhHaptic(t.dataset.haptic, t); return; }
      if (t.tagName === "SELECT" || (t.tagName === "INPUT" && t.type === "range")) window.jhHaptic("selection", t);
      else if (t.tagName === "INPUT" && (t.type === "checkbox" || t.type === "radio")) window.jhHaptic("light", t);
    }, true);
  };
  if (window.confirm && !window.confirm.__jhHaptic) {   // a destructive confirmation (Remove, Clear, Delete) warns first
    const ask = window.confirm.bind(window);
    window.confirm = function (msg) { window.jhHaptic("warning"); return ask(msg); };
    window.confirm.__jhHaptic = true;
  }
})();
/* jh-haptic END */
/* Household Chat: the Chat page in the sidebar. Plain web component, no build step.
 * Talks to the household_chat websocket commands; live updates come from household_chat/subscribe.
 * Every user text is put in the page with textContent, never as HTML. */
const T = {
  en: {
    chats: "Chats", typing: "typing…", isTyping: (n) => `${n} is typing…`, type: "Message", today: "Today",
    yesterday: "Yesterday", deleted: "This message was deleted", youDeleted: "You deleted this message", photo: "Photo",
    unread: (n) => (n === 1 ? "1 unread message" : `${n} unread messages`), mute: "Mute notifications",
    unmute: "Unmute notifications", clear: "Clear chat", clearAsk: "Clear this chat for you? The others keep their copy.",
    del: "Delete for everyone", delAsk: "Delete this message for everyone?", cancel: "Cancel", ok: "OK", you: "You",
    nobody: "No messages yet. Say hello!", failed: "Not sent. Tap to try again.", former: "Former member",
    pick: "Pick a chat", tooBig: "That photo is too large.", nudge: "Nudge",
    nudged: (n) => `${n} sent a nudge`, youNudged: "You sent a nudge", tooSoon: "Wait a few seconds before nudging again.",
    notMember: "This login is not linked to a person, so it has no chats.", left: "This person has left.",
    send: "Send", attach: "Send a photo", dropHere: "Drop files here", removePic: "Remove picture", notPicture: "Only pictures can be sent", back: "Back", menu: "Menu", muted: "Muted",
    online: "online", offline: "offline", idle: (w) => (w ? `idle · last active ${w}` : "idle"), lastSeen: (w) => `last seen ${w}`, at: (d, t) => `${d} at ${t}`, hideOnline: "Hide my online status",
    showOnline: "Show my online status",
    reply: "Reply", edit: "Edit", edited: "edited", delMe: "Delete for me",
    editing: "Edit message", newMsgs: "New messages", jarvisHint: "Ask JARVIS anything, as in the JARVIS chat. You can also send a picture.",
    emoji: "Emoji", noRecent: "Emoji you use show up here.",
    voiceMsg: "Voice message", attachPhoto: "Photo", attachVideo: "Video", attachFile: "File", recording: "Recording", recReady: "Ready to send",
    micDenied: "The microphone is not allowed. Allow it for this page and try again.",
    micNone: "Voice messages are not possible in this browser.", tooBigVoice: "That voice message is too large (25 MB at most).",
    tooBigFile: "That file is too large (200 MB at most).", badMedia: "That type cannot be sent this way. Send it as a file instead.",
    play: "Play", playFail: "This sound cannot be played.", pause: "Pause", seek: "Position", download: "Download", recCancel: "Cancel recording", recSend: "Send voice message",
    search: "Search", searchPlaceholder: "Search in this chat", searchHint: "Type to find messages in this chat.", noHits: "No messages found.",
    fullscreen: "Full screen", close: "Close", forward: "Forward", forwarded: "Forwarded", forwardTo: "Forward to", forwardDone: "Forwarded", forwardFailed: "Could not forward to some chats.",
    info: "Info", infoTitle: "Message info", delivered: "Delivered", readBy: "Read", notYet: "Not yet", yes: "Yes", noOthers: "Nobody else can see this message.",
    propHead: "Change for approval", propWords: "The assistant's reason:", propNew: "new file", propShow: "Show the change", propHide: "Hide the change", propYes: "Approve", propNo: "Reject",
    propAsk: "Make this change now? The old files are kept as a backup.", propAskM: "Do this on the computer now?", propNoAsk: "Reject this change?", propGone: "This proposal is no longer in the list.",
    propState: { waiting: "Waiting for approval", applying: "Being made and checked\u2026", applied: "Approved and made", rejected: "Rejected", undone: "Undone: the check found errors", failed: "Not made", unknown: "Not known how it went" },
    emojiGroups: { recent: "Recent", smileys: "Smileys", people: "People", nature: "Animals & nature", food: "Food & drink",
      activity: "Activities & travel", objects: "Objects", symbols: "Symbols & flags" },
  },
  nl: {
    chats: "Chats", typing: "typt…", isTyping: (n) => `${n} typt…`, type: "Bericht", today: "Vandaag",
    yesterday: "Gisteren", deleted: "Dit bericht is verwijderd", youDeleted: "Je hebt dit bericht verwijderd", photo: "Foto",
    unread: (n) => (n === 1 ? "1 ongelezen bericht" : `${n} ongelezen berichten`), mute: "Meldingen dempen",
    unmute: "Meldingen aan", clear: "Chat wissen", clearAsk: "Deze chat voor jou wissen? De anderen houden hun kopie.",
    del: "Verwijderen voor iedereen", delAsk: "Dit bericht voor iedereen verwijderen?", cancel: "Annuleren", ok: "OK",
    you: "Jij", nobody: "Nog geen berichten. Zeg hallo!", failed: "Niet verstuurd. Tik om opnieuw te proberen.",
    former: "Oud-lid", pick: "Kies een chat", tooBig: "Die foto is te groot.", nudge: "Por",
    nudged: (n) => `${n} gaf een por`, youNudged: "Je gaf een por", tooSoon: "Wacht een paar seconden voor je weer port.",
    notMember: "Deze login hoort niet bij een persoon en heeft dus geen chats.", left: "Deze persoon is vertrokken.",
    send: "Versturen", attach: "Foto versturen", dropHere: "Zet bestanden hier neer", removePic: "Foto weghalen", notPicture: "Alleen foto's kunnen worden verstuurd", back: "Terug", menu: "Menu", muted: "Gedempt",
    online: "online", offline: "offline", idle: (w) => (w ? `inactief · laatst actief ${w}` : "inactief"), lastSeen: (w) => `laatst gezien ${w}`, at: (d, t) => `${d} om ${t}`, hideOnline: "Mijn online-status verbergen",
    showOnline: "Mijn online-status tonen",
    reply: "Beantwoorden", edit: "Bewerken", edited: "bewerkt", delMe: "Verwijderen voor mij",
    editing: "Bericht bewerken", newMsgs: "Nieuwe berichten",
    jarvisHint: "Vraag JARVIS wat je wilt, net als in de JARVIS-chat. Je kunt ook een foto sturen.",
    emoji: "Emoji", noRecent: "Emoji die je gebruikt komen hier.",
    voiceMsg: "Spraakbericht", attachPhoto: "Foto", attachVideo: "Video", attachFile: "Bestand", recording: "Opnemen", recReady: "Klaar om te versturen",
    micDenied: "De microfoon is niet toegestaan. Sta hem toe voor deze pagina en probeer het opnieuw.",
    micNone: "Spraakberichten kunnen niet in deze browser.", tooBigVoice: "Dat spraakbericht is te groot (maximaal 25 MB).",
    tooBigFile: "Dat bestand is te groot (maximaal 200 MB).", badMedia: "Dat type kan zo niet worden verstuurd. Stuur het als bestand.",
    play: "Afspelen", playFail: "Dit geluid kan niet worden afgespeeld.", pause: "Pauze", seek: "Positie", download: "Downloaden", recCancel: "Opname annuleren", recSend: "Spraakbericht versturen",
    search: "Zoeken", searchPlaceholder: "Zoek in deze chat", searchHint: "Typ om berichten in deze chat te vinden.", noHits: "Geen berichten gevonden.",
    fullscreen: "Volledig scherm", close: "Sluiten", forward: "Doorsturen", forwarded: "Doorgestuurd", forwardTo: "Doorsturen naar", forwardDone: "Doorgestuurd", forwardFailed: "Doorsturen naar sommige chats lukte niet.",
    info: "Info", infoTitle: "Berichtinfo", delivered: "Afgeleverd", readBy: "Gelezen", notYet: "Nog niet", yes: "Ja", noOthers: "Niemand anders kan dit bericht zien.",
    propHead: "Wijziging ter goedkeuring", propWords: "De reden van de assistent:", propNew: "nieuw bestand", propShow: "Toon de wijziging", propHide: "Verberg de wijziging", propYes: "Goedkeuren", propNo: "Afwijzen",
    propAsk: "Deze wijziging nu uitvoeren? De oude bestanden worden bewaard.", propAskM: "Dit nu op de computer uitvoeren?", propNoAsk: "Deze wijziging afwijzen?", propGone: "Dit voorstel staat niet meer in de lijst.",
    propState: { waiting: "Wacht op goedkeuring", applying: "Wordt uitgevoerd en gecontroleerd\u2026", applied: "Goedgekeurd en uitgevoerd", rejected: "Afgewezen", undone: "Teruggedraaid: de controle vond fouten", failed: "Niet uitgevoerd", unknown: "Niet bekend hoe het ging" },
    emojiGroups: { recent: "Recent", smileys: "Smileys", people: "Mensen", nature: "Dieren en natuur", food: "Eten en drinken",
      activity: "Activiteiten en reizen", objects: "Voorwerpen", symbols: "Symbolen en vlaggen" },
  },
};
const EMOJI = [
  ["\u{1F600}", "smileys", "😀 😃 😄 😁 😆 😅 😂 🤣 🥲 😊 😇 🙂 🙃 😉 😌 😍 🥰 😘 😗 😙 😚 😋 😛 😝 😜 🤪 🤨 🧐 🤓 😎 🥸 🤩 🥳 😏 😒 😞 😔 😟 😕 🙁 ☹️ 😣 😖 😫 😩 🥺 😢 😭 😤 😠 😡 🤬 🤯 😳 🥵 🥶 😱 😨 😰 😥 😓 🤗 🤔 🫣 🤭 🫢 🤫 🤥 😶 😐 😑 😬 🙄 😯 😦 😧 😮 😲 🥱 😴 🤤 😪 😵 🤐 🥴 🤢 🤮 🤧 😷 🤒 🤕 🤑 🤠 😈 👿 🤡 💩 👻 💀 👽 🤖 🎃 😺 😸 😹 😻 😼 😽 🙀 😿 😾"],
  ["\u{1F44B}", "people", "👋 🤚 🖐️ ✋ 🖖 👌 🤌 🤏 ✌️ 🤞 🫰 🤟 🤘 🤙 👈 👉 👆 👇 ☝️ 👍 👎 ✊ 👊 🤛 🤜 👏 🙌 🫶 👐 🤲 🤝 🙏 ✍️ 💅 💪 🦵 🦶 👂 👃 🧠 👀 👅 👄 💋 👶 🧒 👦 👧 🧑 👨 👩 🧓 👴 👵 🙋 🙅 🙆 💁 🤷 🤦 🙇 💃 🕺 👫 👪 🧑‍🍳 🧑‍💻 🧑‍🔧 👮 🤰 🎅"],
  ["\u{1F431}", "nature", "🐶 🐱 🐭 🐹 🐰 🦊 🐻 🐼 🐨 🐯 🦁 🐮 🐷 🐸 🐵 🙈 🙉 🙊 🐔 🐧 🐦 🐤 🦆 🦅 🦉 🐺 🐴 🦄 🐝 🦋 🐌 🐞 🐢 🐍 🐙 🐠 🐟 🐬 🐳 🦈 🐘 🦒 🐈 🐕 🌵 🎄 🌲 🌳 🌴 🌱 🌿 🍀 🍁 🍂 🌷 🌹 🌺 🌸 🌼 🌻 🌞 🌝 🌛 ⭐ 🌟 ✨ ⚡ 🔥 🌈 ☀️ ⛅ ☁️ 🌧️ ⛈️ ❄️ ☃️ 💧 🌊"],
  ["\u{1F354}", "food", "🍏 🍎 🍐 🍊 🍋 🍌 🍉 🍇 🍓 🫐 🍒 🍑 🥭 🍍 🥥 🥝 🍅 🥑 🥦 🥒 🌶️ 🌽 🥕 🥔 🥐 🍞 🥖 🧀 🥚 🍳 🥓 🍗 🍖 🌭 🍔 🍟 🍕 🥪 🌮 🌯 🥗 🍝 🍜 🍲 🍛 🍣 🍱 🥟 🍤 🍚 🍙 🍰 🎂 🧁 🍩 🍪 🍫 🍬 🍭 🍦 ☕ 🍵 🧃 🥤 🍺 🍻 🥂 🍷 🥃 🍸 🍹 🧊"],
  ["\u26BD", "activity", "⚽ 🏀 🏈 ⚾ 🎾 🏐 🎱 🏓 🏸 🥊 🚴 🏊 🏃 🧘 🎮 🎲 🎯 🎳 🎸 🎹 🎤 🎧 🎬 🎨 🏆 🥇 🎉 🎊 🎈 🎁 🚗 🚕 🚌 🚑 🚒 🚓 🏍️ 🚲 🛴 ✈️ 🚀 🚂 🚢 ⛵ 🏠 🏡 🏢 🏥 🏫 🏖️ 🏝️ ⛰️ 🗽 🗼 🌍"],
  ["\u{1F4A1}", "objects", "⌚ 📱 💻 🖥️ 📷 📺 📞 ⏰ 💡 🔦 🕯️ 💰 💳 🔑 🔒 🔨 🛠️ 🧹 🛒 🎓 📚 📝 ✏️ 📅 📌 📎 ✂️ 🗑️ 💊 🩺 🌡️ 🧸 🎀 💤 💬 💭 🎵 🔔 🔕"],
  ["\u2764\uFE0F", "symbols", "❤️ 🧡 💛 💚 💙 💜 🖤 🤍 🤎 💔 ❣️ 💕 💞 💓 💗 💖 💘 💝 💯 ✅ ❌ ❓ ❗ ⚠️ 🚫 ➕ ➖ ✔️ 🆗 🆕 🔴 🟠 🟡 🟢 🔵 🟣 ⭕ 🏳️ 🏴 🇳🇱 🇹🇭 🇬🇧 🇺🇸 🇧🇪 🇩🇪 🇫🇷"],
];
const GROUP = "g:house";
const CHUNK_ABOVE = 32 * 1024 * 1024;   // step 563: files above this go up in parts of CHUNK_SIZE (below the 100 MB a tunnel allows)
const CHUNK_SIZE = 8 * 1024 * 1024;
const RECENT_KEY = "household_chat_recent_emoji";
const KEPT_RECS = new Map(); // "<login> <chat>" -> a recording that waits there for Send or the bin; a page opened anew finds it too
const PAGE_HINT = 120; // px from the bottom that still counts as "at the bottom"
const ICONS = {
  send: "M2,21L23,12L2,3V10L17,12L2,14V21Z",
  mic: "M12,2A3,3 0 0,1 15,5V11A3,3 0 0,1 12,14A3,3 0 0,1 9,11V5A3,3 0 0,1 12,2M19,11C19,14.53 16.39,17.44 13,17.93V21H11V17.93C7.61,17.44 5,14.53 5,11H7A5,5 0 0,0 12,16A5,5 0 0,0 17,11H19Z",
  play: "M8,5.14V19.14L19,12.14L8,5.14Z",
  pause: "M14,19H18V5H14M6,19H10V5H6V19Z",
  trash: "M19,4H15.5L14.5,3H9.5L8.5,4H5V6H19M6,19A2,2 0 0,0 8,21H16A2,2 0 0,0 18,19V7H6V19Z",
  file: "M14,2H6A2,2 0 0,0 4,4V20A2,2 0 0,0 6,22H18A2,2 0 0,0 20,20V8L14,2M18,20H6V4H13V9H18V20Z",
  download: "M5,20H19V18H5M19,9H15V3H9V9H5L12,16L19,9Z",
  video: "M17,10.5V7A1,1 0 0,0 16,6H4A1,1 0 0,0 3,7V17A1,1 0 0,0 4,18H16A1,1 0 0,0 17,17V13.5L21,17.5V6.5L17,10.5Z",
  attach: "M16.5,6V17.5A4,4 0 0,1 12.5,21.5A4,4 0 0,1 8.5,17.5V5A2.5,2.5 0 0,1 11,2.5A2.5,2.5 0 0,1 13.5,5V15.5A1,1 0 0,1 12.5,16.5A1,1 0 0,1 11.5,15.5V6H10V15.5A2.5,2.5 0 0,0 12.5,18A2.5,2.5 0 0,0 15,15.5V5A4,4 0 0,0 11,1A4,4 0 0,0 7,5V17.5A5.5,5.5 0 0,0 12.5,23A5.5,5.5 0 0,0 18,17.5V6H16.5Z",
  back: "M20,11V13H8L13.5,18.5L12.08,19.92L4.16,12L12.08,4.08L13.5,5.5L8,11H20Z",
  dots: "M12,16A2,2 0 0,1 14,18A2,2 0 0,1 12,20A2,2 0 0,1 10,18A2,2 0 0,1 12,16M12,10A2,2 0 0,1 14,12A2,2 0 0,1 12,14A2,2 0 0,1 10,12A2,2 0 0,1 12,10M12,4A2,2 0 0,1 14,6A2,2 0 0,1 12,8A2,2 0 0,1 10,6A2,2 0 0,1 12,4Z",
  home: "M10,20V14H14V20H19V12H22L12,3L2,12H5V20H10Z",
  fullscreen: "M5,5H10V7H7V10H5V5M14,5H19V10H17V7H14V5M17,14H19V19H14V17H17V14M10,17V19H5V14H7V17H10Z",
  search: "M9.5,3A6.5,6.5 0 0,1 16,9.5C16,11.11 15.41,12.59 14.44,13.73L14.71,14H15.5L20.5,19L19,20.5L14,15.5V14.71L13.73,14.44C12.59,15.41 11.11,16 9.5,16A6.5,6.5 0 0,1 3,9.5A6.5,6.5 0 0,1 9.5,3M9.5,5C7,5 5,7 5,9.5C5,12 7,14 9.5,14C12,14 14,12 14,9.5C14,7 12,5 9.5,5Z",
  close: "M19,6.41L17.59,5L12,10.59L6.41,5L5,6.41L10.59,12L5,17.59L6.41,19L12,13.41L17.59,19L19,17.59L13.41,12L19,6.41Z",
  fwd: "M14,8V4L22,12L14,20V16C8,16 4,18 1,22C2,15 6,9 14,8Z",
  muted: "M20.84,22.73L18.11,20H3V19L5,17V11C5,9.86 5.29,8.73 5.83,7.72L1.11,3L2.39,1.73L22.11,21.46L20.84,22.73M19,15.8V11C19,7.9 16.97,5.17 14,4.29C14,4.19 14,4.1 14,4A2,2 0 0,0 12,2A2,2 0 0,0 10,4C10,4.1 10,4.19 10,4.29C9.39,4.47 8.8,4.74 8.26,5.09L19,15.8M12,23A2,2 0 0,0 14,21H10A2,2 0 0,0 12,23Z",
  check: "M9,20.42L2.79,14.21L5.62,11.38L9,14.77L18.88,4.88L21.71,7.71L9,20.42Z",
  clock: "M12,20A8,8 0 0,0 20,12A8,8 0 0,0 12,4A8,8 0 0,0 4,12A8,8 0 0,0 12,20M12,2A10,10 0 0,1 22,12A10,10 0 0,1 12,22C6.47,22 2,17.5 2,12A10,10 0 0,1 12,2M12.5,7V12.25L17,14.92L16.25,16.15L11,13V7H12.5Z",
  alert: "M13,13H11V7H13M13,17H11V15H13M12,2A10,10 0 0,0 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2Z",
  chevron: "M7.41,8.58L12,13.17L16.59,8.58L18,10L12,16L6,10L7.41,8.58Z",
  smile: "M12,2C6.47,2 2,6.5 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2M12,20A8,8 0 0,1 4,12A8,8 0 0,1 12,4A8,8 0 0,1 20,12A8,8 0 0,1 12,20M15.5,11A1.5,1.5 0 0,0 17,9.5A1.5,1.5 0 0,0 15.5,8A1.5,1.5 0 0,0 14,9.5A1.5,1.5 0 0,0 15.5,11M8.5,11A1.5,1.5 0 0,0 10,9.5A1.5,1.5 0 0,0 8.5,8A1.5,1.5 0 0,0 7,9.5A1.5,1.5 0 0,0 8.5,11M12,17.5C14.33,17.5 16.31,16.04 17.11,14H6.89C7.69,16.04 9.67,17.5 12,17.5Z",
  clockrecent: "M13.5,8H12V13L16.28,15.54L17,14.33L13.5,12.25V8M13,3A9,9 0 0,0 4,12H1L4.96,16.03L9,12H6A7,7 0 0,1 13,5A7,7 0 0,1 20,12A7,7 0 0,1 13,19C11.07,19 9.32,18.21 8.06,16.94L6.64,18.36C8.27,20 10.5,21 13,21A9,9 0 0,0 22,12A9,9 0 0,0 13,3",
};

const STYLE = `
:host { display:block; height:calc(100vh - var(--safe-area-inset-top, 0px) - var(--safe-area-inset-bottom, 0px));
  height:calc(100dvh - var(--safe-area-inset-top, 0px) - var(--safe-area-inset-bottom, 0px)); overflow:hidden; --mine:#d9fdd3; --theirs:#ffffff; --wall:#efeae2; --tick-read:#53bdeb;
  --accent:#00a884; color:var(--primary-text-color); font-family:var(--ha-font-family-body, Roboto, sans-serif); }
:host([dark]) { --mine:#005c4b; --theirs:#202c33; --wall:#0b141a; }
* { box-sizing:border-box; -webkit-tap-highlight-color:transparent; }
.rows, .msgs, .emojis .grid { overscroll-behavior:contain; scrollbar-width:thin; }
.app.narrow .rows, .app.narrow .msgs, .app.narrow .emojis .grid { scrollbar-width:none; }
.app.narrow .rows::-webkit-scrollbar, .app.narrow .msgs::-webkit-scrollbar, .app.narrow .emojis .grid::-webkit-scrollbar { display:none; }
.app.narrow .bubble { -webkit-user-select:none; user-select:none; -webkit-touch-callout:none; }
[hidden] { display:none !important; }
.app { display:flex; height:100%; background:var(--primary-background-color); overflow:hidden; }
.list { width:360px; max-width:100%; display:flex; flex-direction:column; border-right:1px solid var(--divider-color);
  background:var(--card-background-color); }
.conv { flex:1; display:flex; flex-direction:column; min-width:0; background:var(--wall); position:relative; }
.app.narrow .list { width:100%; border-right:none; }
.app.narrow.open .list { display:none; }
.app.narrow:not(.open) .conv { display:none; }
header { height:56px; display:flex; align-items:center; gap:8px; padding:0 8px 0 4px; flex-shrink:0;
  background:var(--app-header-background-color, var(--primary-color)); color:var(--app-header-text-color, #fff); }
header .title { font-size:18px; font-weight:500; flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
header .sub { font-size:12px; opacity:.85; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
header .who { flex:1; min-width:0; display:flex; flex-direction:column; justify-content:center; }
header .who .title { flex:none; font-size:16px; }
.iconbtn { width:40px; height:40px; border:none; background:none; color:inherit; border-radius:50%; cursor:pointer;
  display:flex; align-items:center; justify-content:center; flex-shrink:0; padding:0; }
.iconbtn:hover { background:rgba(127,127,127,.18); }
.iconbtn svg { width:24px; height:24px; fill:currentColor; }
.pad { width:12px; }
.rows { flex:1; overflow-y:auto; }
.row { display:flex; gap:14px; align-items:center; padding:10px 14px; min-height:72px; cursor:pointer; position:relative; }
.row::after { content:""; position:absolute; left:77px; right:0; bottom:0; border-bottom:1px solid var(--divider-color); }   /* step 562: the divider starts at the name, as in WhatsApp */
.row:hover { background:var(--secondary-background-color); }
.row.sel { background:var(--secondary-background-color); }
.avatar { width:49px; height:49px; border-radius:50%; flex-shrink:0; display:flex; align-items:center; justify-content:center;
  color:#fff; font-weight:500; font-size:18px; overflow:hidden; background:#888; }
header .avatar { width:38px; height:38px; font-size:15px; }
.avatar img { width:100%; height:100%; object-fit:cover; }
.av { position:relative; flex-shrink:0; display:flex; }
.av .dot { position:absolute; right:0; bottom:1px; width:13px; height:13px; border-radius:50%; background:#25d366;
  border:2px solid var(--card-background-color); }
header .av .dot { width:11px; height:11px; border-color:var(--app-header-background-color, var(--primary-color)); }
.av .dot.idle { background:#f5a623; }
.av .dot.away { background:#8a8f98; }
.avatar svg { width:60%; height:60%; fill:#fff; }
.mid { flex:1; min-width:0; }
.line1, .line2 { display:flex; align-items:center; gap:6px; }
.name { flex:1; font-size:16px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.when { font-size:12px; color:var(--secondary-text-color); flex-shrink:0; }
.when.new { color:var(--accent); font-weight:500; }
.preview { flex:1; font-size:14px; color:var(--secondary-text-color); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; min-height:20px; }
.preview.typing { color:var(--accent); }
.badge { min-width:20px; height:20px; padding:0 6px; border-radius:10px; background:var(--accent); color:#fff; font-size:12px;
  display:flex; align-items:center; justify-content:center; font-weight:500; }
.mutedicon svg { width:16px; height:16px; fill:var(--secondary-text-color); display:block; }
.msgs { flex:1; overflow-y:auto; padding:8px 4% 12px; display:flex; flex-direction:column; }
.empty { margin:auto; color:var(--secondary-text-color); text-align:center; padding:24px; }
.day { position:sticky; top:6px; z-index:2; align-self:center; margin:10px 0 6px; padding:5px 12px; border-radius:8px; font-size:12.5px;
  background:var(--card-background-color); color:var(--secondary-text-color); box-shadow:0 1px .5px rgba(0,0,0,.13); }
.unreadbar { align-self:stretch; text-align:center; margin:8px -4%; padding:5px; font-size:12.5px;
  background:rgba(127,127,127,.18); color:var(--secondary-text-color); }
.event { align-self:center; margin:6px 0; padding:5px 12px; border-radius:8px; font-size:13px;
  background:var(--card-background-color); color:var(--secondary-text-color); }
.m { display:flex; margin:1px 0; position:relative; }
.m.first { margin-top:8px; }
.m.mine { justify-content:flex-end; }
.bubble { max-width:min(80%, 560px); padding:6px 8px 7px 9px; border-radius:7.5px; background:var(--theirs);
  box-shadow:0 1px .5px rgba(0,0,0,.13); position:relative; overflow-wrap:anywhere; }
.m.mine .bubble { background:var(--mine); }
.m.first:not(.mine) .bubble { border-top-left-radius:0; }
.m.first.mine .bubble { border-top-right-radius:0; }
/* step 562: the little tail on the first bubble of a run, as in WhatsApp (the tail takes the bubble's own colour) */
.m.first .bubble::after { content:""; position:absolute; top:0; width:8px; height:13px; background:inherit; }
.m.first:not(.mine) .bubble::after { left:-8px; clip-path:polygon(100% 0, 0 0, 100% 100%); }
.m.first.mine .bubble::after { right:-8px; clip-path:polygon(0 0, 100% 0, 0 100%); }
/* a picture without text: the time and ticks sit on the picture */
.bubble.photoonly { padding:3px; }
.bubble.photoonly .photo { border-radius:5px; }
.bubble.photoonly .meta { position:absolute; right:8px; bottom:7px; float:none; margin:0; top:auto; padding:1px 6px; border-radius:10px;
  background:rgba(0,0,0,.45); color:#fff; }
.bubble.photoonly .meta .ticks svg { fill:#fff; }
.bubble.photoonly .meta .ticks.read svg { fill:var(--tick-read); }
/* a voice message: the time sits right under the player, close to it */
.bubble .voice + .meta { float:none; justify-content:flex-end; margin:-8px 0 -3px; top:0; }
.event.missed { color:var(--error-color, #db4437); }
.event.callline { border-radius:999px; padding:5px 14px; box-shadow:0 1px .5px rgba(0,0,0,.13); }   /* step 563: a centred pill, as in WhatsApp */
.event { max-width:90%; text-align:center; }
.sender { font-size:12.8px; font-weight:500; margin-bottom:2px; }
.text { white-space:pre-wrap; font-size:14.5px; line-height:19px; }
.text a { color:var(--primary-color); }
.text.gone { font-style:italic; color:var(--secondary-text-color); }
.meta { float:right; margin:6px 0 -4px 10px; font-size:11px; color:var(--secondary-text-color); display:flex; align-items:center; gap:3px;
  position:relative; top:2px; }
.ticks { display:inline-flex; }
.ticks svg { width:15px; height:15px; fill:var(--secondary-text-color); }
.ticks.double svg + svg { margin-left:-9px; }
.ticks.read svg { fill:var(--tick-read); }
.ticks.failed svg { fill:var(--error-color, #db4437); }
.photo { display:block; max-width:100%; width:300px; max-height:340px; object-fit:cover; border-radius:6px; cursor:zoom-in;
  background:rgba(127,127,127,.2); min-height:120px; }
.vid { display:block; max-width:100%; width:300px; max-height:340px; border-radius:6px; background:#000; cursor:pointer; }
/* step 563: the video player, in the chat look; the bar sits on the bottom of the picture */
.vidbox { position:relative; width:300px; max-width:100%; border-radius:6px; overflow:hidden; background:#000; }
.vidbox .vid { width:100%; border-radius:0; }
.vidbar { position:absolute; left:0; right:0; bottom:0; display:flex; align-items:center; gap:2px; padding:2px 4px;
  background:linear-gradient(transparent, rgba(0,0,0,.65)); color:#fff; }
.vidbar .iconbtn { color:#fff; flex:0 0 auto; }
.vidbar .vidseek { flex:1; min-width:0; margin:0; height:24px; accent-color:var(--accent); cursor:pointer; }
.vidbar .vidtime { flex:0 0 auto; min-width:34px; text-align:right; font-size:12px; font-variant-numeric:tabular-nums; }
.vidbox:fullscreen { width:100%; border-radius:0; }
.vidbox:fullscreen .vid { width:100%; max-width:none; max-height:100%; height:100%; object-fit:contain; }
@media (max-width:480px) { .vidbox { width:min(300px, 72vw); } }
.voice { display:flex; align-items:center; gap:4px; width:min(260px, 62vw); }
.voice .voiceplay { flex:0 0 auto; color:var(--accent); }
.voice .voiceseek { flex:1; min-width:0; margin:0; height:24px; accent-color:var(--accent); cursor:pointer; }
.voice .voicetime { flex:0 0 auto; min-width:36px; text-align:right; font-size:12px; color:var(--secondary-text-color); font-variant-numeric:tabular-nums; }
.filebox { display:flex; align-items:center; gap:8px; width:min(280px, 66vw); }
.filebox .fileicon svg { width:32px; height:32px; fill:var(--secondary-text-color); display:block; }
.filebox .fileinfo { flex:1; min-width:0; }
.filebox .filename { font-size:14px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.filebox .filesize { font-size:12px; color:var(--secondary-text-color); }
.filebox .filedl { flex:0 0 auto; width:40px; height:40px; border-radius:50%; display:flex; align-items:center; justify-content:center;
  color:var(--accent); }
.filebox .filedl:hover { background:rgba(127,127,127,.18); }
.filebox .filedl svg { width:24px; height:24px; fill:currentColor; }
.recbar { flex:1; min-width:0; display:flex; align-items:center; gap:8px; height:44px; padding:0 14px 0 4px; border-radius:24px;
  background:var(--secondary-background-color); }
.recbar .recdot { flex:0 0 auto; width:10px; height:10px; border-radius:50%; background:var(--error-color, #db4437); animation:recblink 1s infinite; }
.recbar.held .recdot { display:none; }
.micbtn { touch-action:none; user-select:none; -webkit-user-select:none; }
.micbtn.live { background:var(--error-color, #db4437); }
.recbar .rectime { font-variant-numeric:tabular-nums; }
.recbar .recname { flex:1; min-width:0; color:var(--secondary-text-color); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
@keyframes recblink { 50% { opacity:.25; } }
.more { position:absolute; top:2px; right:2px; width:24px; height:24px; border:none; border-radius:50%; cursor:pointer;
  background:inherit; color:var(--secondary-text-color); display:none; padding:0; }
.more svg { width:20px; height:20px; fill:currentColor; }
.bubble:hover .more, .more:focus { display:block; }
.m.failed .bubble { cursor:pointer; }
.composer { display:flex; align-items:flex-end; gap:6px; padding:6px 8px 8px; background:var(--card-background-color); flex-shrink:0; }
.pill { flex:1; min-width:0; display:flex; align-items:flex-end; background:var(--secondary-background-color); border-radius:24px;
  padding:0 4px; }
.pill .iconbtn { width:38px; height:42px; border-radius:50%; }
.tray { display:flex; gap:8px; padding:8px 10px 2px; overflow-x:auto; background:var(--card-background-color); flex-shrink:0; }
.tray[hidden] { display:none; }
.traypic { position:relative; flex:0 0 auto; }
.traypic img { width:72px; height:72px; object-fit:cover; border-radius:10px; display:block; }
.trayx { position:absolute; top:0; right:0; width:28px; height:28px; border:none; border-radius:50%; cursor:pointer;
  background:rgba(0,0,0,.7); color:#fff; font-size:18px; line-height:1; }
.conv.dropping::after { content:attr(data-drop); position:absolute; inset:8px; z-index:5; display:flex; align-items:center;
  justify-content:center; border:3px dashed var(--accent); border-radius:16px; background:rgba(0,0,0,.45); color:#fff;
  font-size:20px; pointer-events:none; }
.composer textarea { flex:1; min-width:0; resize:none; border:none; outline:none; padding:11px 6px; font:inherit;
  font-size:15px; line-height:20px; height:42px; max-height:140px; overflow-y:hidden; scrollbar-width:thin;
  background:transparent; color:var(--primary-text-color); }
.app.narrow .composer textarea { scrollbar-width:none; }
.app.narrow .composer textarea::-webkit-scrollbar { display:none; }
.composer .iconbtn { color:var(--secondary-text-color); }
.composer .sendbtn { background:var(--accent); color:#fff; width:44px; height:44px; flex-shrink:0; }
.composer .sendbtn:hover { background:var(--accent); filter:brightness(1.08); }
.nudgebtn { font-size:21px; }
.notice { padding:8px 12px; text-align:center; font-size:13px; color:var(--secondary-text-color); background:var(--card-background-color); }
.toast { position:absolute; left:50%; bottom:76px; transform:translateX(-50%); background:rgba(0,0,0,.8); color:#fff; padding:8px 14px;
  border-radius:8px; font-size:13px; z-index:5; max-width:90%; }
.pickhint { margin:auto; color:var(--secondary-text-color); font-size:15px; }
.menu { position:absolute; z-index:6; background:var(--card-background-color); color:var(--primary-text-color); border-radius:8px;
  box-shadow:0 4px 18px rgba(0,0,0,.3); padding:6px 0; min-width:200px; }
.menu button { display:block; width:100%; text-align:left; background:none; border:none; padding:11px 18px; font:inherit;
  font-size:14.5px; color:inherit; cursor:pointer; }
.menu button:hover { background:var(--secondary-background-color); }
.overlay { position:fixed; inset:0; background:rgba(0,0,0,.85); display:flex; align-items:center; justify-content:center; z-index:9; }
.overlay img { max-width:96vw; max-height:92vh; }
.dialog { position:absolute; inset:0; background:rgba(0,0,0,.4); display:flex; align-items:center; justify-content:center; z-index:8; }
.dialog .box { background:var(--card-background-color); border-radius:12px; padding:20px; max-width:340px; margin:16px; }
.dialog .btns { display:flex; justify-content:flex-end; gap:8px; margin-top:16px; }
.dialog .btns button { background:none; border:none; color:var(--accent); font:inherit; font-weight:500; padding:8px 12px; min-width:44px; min-height:44px; cursor:pointer; }
.quote { border-left:4px solid var(--qc, var(--accent)); background:rgba(127,127,127,.14); border-radius:6px;
  padding:4px 8px; margin:0 0 4px; font-size:13px; cursor:pointer; overflow:hidden; }
.quote .qn { font-weight:500; color:var(--qc, var(--accent)); font-size:12.5px; }
.quote .qt { color:var(--secondary-text-color); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.reacts { display:flex; gap:4px; flex-wrap:wrap; margin:-9px 10px 4px; position:relative; z-index:1; }
.m.mine .reacts { justify-content:flex-end; }
.react { background:var(--card-background-color); border:1px solid var(--divider-color); border-radius:12px; padding:1px 7px; box-shadow:0 1px 2px rgba(0,0,0,.2);
  font-size:13px; cursor:pointer; color:var(--primary-text-color); font-family:inherit; }
.react.minec { border-color:var(--accent); }
.m { flex-wrap:wrap; }
.m .reacts { flex-basis:100%; }
.edited { font-style:italic; margin-right:3px; }
/* step 716: a change of the Coder that waits for approval */
.bubble.prop { width:min(92%, 620px); max-width:none; box-sizing:border-box; }
.prop .ph { font-size:12.5px; color:var(--secondary-text-color); padding-right:26px; }
.prop .pt2 { font-weight:500; margin:2px 0 4px; overflow-wrap:anywhere; }
.prop .pr { white-space:pre-wrap; overflow-wrap:anywhere; }
.prop .pw { margin-top:8px; padding:4px 10px; border-left:3px solid var(--divider-color); font-size:13px; font-style:italic; color:var(--secondary-text-color); overflow-wrap:anywhere; }
.prop .pwl { font-style:normal; font-weight:500; }
.prop .pf { display:flex; justify-content:space-between; gap:10px; font-size:13px; margin-top:6px; }
.prop .pf span:first-child { overflow-wrap:anywhere; min-width:0; }
.prop .pf span:last-child { white-space:nowrap; color:var(--secondary-text-color); }
.prop .pd { margin:6px 0 0; max-height:50vh; overflow:auto; overscroll-behavior:contain; background:rgba(127,127,127,.12); border-radius:6px; padding:6px 0;
  font:12px/1.45 ui-monospace,Consolas,Menlo,monospace; -webkit-user-select:text; user-select:text; }
.prop .pd div { white-space:pre-wrap; overflow-wrap:anywhere; padding:0 8px; }
.prop .pd .add { background:rgba(46,160,67,.24); }
.prop .pd .del { background:rgba(218,54,51,.24); }
.prop .pd .at { color:var(--secondary-text-color); }
.prop .ps { font-size:13px; font-weight:500; margin-top:8px; overflow-wrap:anywhere; }
.prop .pb { display:flex; flex-wrap:wrap; gap:8px; margin-top:8px; }
.prop .pb button { flex:1 1 120px; min-height:44px; border-radius:22px; border:1px solid var(--divider-color); background:transparent; color:inherit; font:inherit;
  font-size:14.5px; font-weight:500; padding:6px 14px; cursor:pointer; }
.prop .pb button.yes { background:var(--accent); border-color:var(--accent); color:#fff; }
.prop .pb button:disabled { opacity:.5; cursor:default; }
.prop .pb button.show { flex-basis:100%; }
.flash .bubble { animation:flash 1.2s; }
@keyframes flash { 0%,60% { box-shadow:0 0 0 3px var(--accent); } 100% { box-shadow:0 1px .5px rgba(0,0,0,.13); } }
.bar { display:flex; align-items:center; gap:8px; padding:6px 10px 0; background:var(--card-background-color); }
.bar .quote { flex:1; margin:0; cursor:default; }
.emojirow { display:flex; justify-content:space-around; padding:4px 8px 8px; border-bottom:1px solid var(--divider-color); }
.emojirow button { font-size:22px; padding:4px 6px; width:auto; border-radius:50%; }
.tobottom { position:absolute; right:18px; bottom:76px; width:42px; height:42px; border-radius:50%; border:none; cursor:pointer;
  background:var(--card-background-color); color:var(--secondary-text-color); box-shadow:0 2px 6px rgba(0,0,0,.3); z-index:4;
  display:flex; align-items:center; justify-content:center; }
.tobottom svg { width:26px; height:26px; fill:currentColor; }
.tobottom .badge { position:absolute; top:-6px; right:-4px; }
.hint { margin:auto; color:var(--secondary-text-color); text-align:center; padding:24px; }
.emojis { position:absolute; left:8px; right:8px; bottom:64px; height:300px; max-height:45vh; z-index:6; display:flex;
  flex-direction:column; background:var(--card-background-color); border-radius:12px; box-shadow:0 4px 18px rgba(0,0,0,.35); }
.emojis .tabs { display:flex; border-bottom:1px solid var(--divider-color); padding:2px 4px; flex-shrink:0; }
.emojis .tabs button { flex:1; background:none; border:none; font-size:20px; padding:6px 0; cursor:pointer; opacity:.55;
  border-bottom:2px solid transparent; color:var(--secondary-text-color); }
.emojis .tabs button.on { opacity:1; border-bottom-color:var(--accent); }
.emojis .tabs svg { width:20px; height:20px; fill:currentColor; }
.emojis .grid { flex:1; overflow-y:auto; display:grid; grid-template-columns:repeat(auto-fill, minmax(40px, 1fr)); padding:6px; align-content:start; }
.emojis .grid button { background:none; border:none; font-size:26px; line-height:1; padding:6px 0; cursor:pointer; border-radius:8px;
  font-family:"Segoe UI Emoji","Apple Color Emoji","Noto Color Emoji",sans-serif; }
.emojis .grid button:hover { background:var(--secondary-background-color); }
.emojis .empty2 { grid-column:1/-1; color:var(--secondary-text-color); padding:16px; text-align:center; font-size:13px; }
@keyframes shake { 10%,90% { transform:translateX(-2px); } 20%,80% { transform:translateX(4px); }
  30%,50%,70% { transform:translateX(-8px); } 40%,60% { transform:translateX(8px); } }
.shake { animation:shake .7s cubic-bezier(.36,.07,.19,.97) 2; }
/* step 561: search in a chat, forward chooser, message info */
.searchpanel { position:absolute; left:0; right:0; top:56px; bottom:0; z-index:4; display:flex; flex-direction:column;
  background:var(--card-background-color); }
.searchbar { display:flex; align-items:center; gap:4px; padding:6px 8px; border-bottom:1px solid var(--divider-color); flex-shrink:0; }
.searchbar input { flex:1; min-width:0; border:none; outline:none; font:inherit; font-size:15px; padding:10px 6px; background:transparent;
  color:var(--primary-text-color); }
.searchbar .iconbtn { color:var(--secondary-text-color); }
.hits { flex:1; overflow-y:auto; }
.hits .hint { padding:24px; text-align:center; color:var(--secondary-text-color); font-size:14px; }
.hit { padding:10px 14px; border-bottom:1px solid var(--divider-color); cursor:pointer; }
.hit:hover { background:var(--secondary-background-color); }
.hit .ht { display:flex; justify-content:space-between; gap:8px; font-size:12.5px; color:var(--secondary-text-color); }
.hit .ht b { font-weight:500; color:var(--primary-text-color); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.hit .hs { font-size:14.5px; margin-top:2px; overflow:hidden; text-overflow:ellipsis; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; word-break:break-word; }
.hit mark { background:rgba(255,213,0,.45); color:inherit; border-radius:2px; }
.fwd { display:flex; align-items:center; gap:4px; font-size:12.5px; font-style:italic; color:var(--secondary-text-color); margin:0 0 3px; }
.fwd svg { width:14px; height:14px; fill:currentColor; }
.dialog .box.pick { width:min(360px, 100%); max-height:80%; display:flex; flex-direction:column; box-sizing:border-box; }
.pickhead { font-weight:500; margin-bottom:8px; }
.pickrows { overflow-y:auto; margin:0 -8px; }
.pickrow { display:flex; align-items:center; gap:12px; padding:8px; cursor:pointer; min-height:44px; }
.pickrow:hover { background:var(--secondary-background-color); }
.pickrow .pt { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.pickrow input { width:20px; height:20px; accent-color:var(--accent); flex-shrink:0; }
.dialog .btns button:disabled { opacity:.4; cursor:default; }
.infoline { display:flex; justify-content:space-between; gap:12px; padding:3px 0; font-size:14px; }
.infoline span:last-child { color:var(--secondary-text-color); text-align:right; }
.infowho { font-weight:500; margin-top:10px; }
/* jh-r22-motion (step 164, review round 22 #8): with reduced motion a nudge and a found message give a still cue, no movement */
@media (prefers-reduced-motion: reduce) {
  .shake, .flash .bubble { animation:none; }
  .recbar .recdot { animation:none; }
  .shake { outline:3px solid var(--accent); outline-offset:-3px; }
  .flash .bubble { box-shadow:0 0 0 3px var(--accent); }
}
/* Wide (PC) layout like WhatsApp Desktop/Web: chat list ~30% (340-500px), conversation pane full width,
   bubbles hug the pane edges with a side gutter of clamp(24px, 6%, 90px), max 65% / 640px wide.
   The gutter sits on the rows (not on .msgs) so the unread bar can still span the whole pane.
   Composer, reply bar, emoji panel and scroll button use the same gutter. Phone (.narrow) is untouched. */
.app:not(.narrow) .list { width:clamp(340px, 30%, 500px); flex-shrink:0; }
.app:not(.narrow) .msgs { padding-left:0; padding-right:0; }
.app:not(.narrow) .m, .app:not(.narrow) .event { margin-left:clamp(24px, 6%, 90px); margin-right:clamp(24px, 6%, 90px); }
.app:not(.narrow) .unreadbar { margin:8px 0; }
.app:not(.narrow) .bubble { max-width:min(65%, 640px); }
.app:not(.narrow) .composer { padding-left:clamp(24px, 6%, 90px); padding-right:clamp(24px, 6%, 90px); }
.app:not(.narrow) .bar { padding-left:clamp(24px, 6%, 90px); padding-right:clamp(24px, 6%, 90px); }
.app:not(.narrow) .emojis { left:clamp(24px, 6%, 90px); right:clamp(24px, 6%, 90px); }
.app:not(.narrow) .tobottom { right:clamp(24px, 6%, 90px); }
@media (pointer:coarse) and (max-width:940px) {   /* jh-mobile-210: phones, 44 px touch targets and 12 px text */
  .iconbtn, .pill .iconbtn { width:44px; height:44px; min-width:44px; }
  .composer textarea { min-height:44px; }
  .meta { font-size:12px; }
}
`;

const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
};
const svg = (path) => {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
  p.setAttribute("d", path);
  s.appendChild(p);
  return s;
};
const iconBtn = (path, title, cls) => {
  const b = el("button", "iconbtn" + (cls ? " " + cls : ""));
  b.type = "button";
  b.title = title;
  b.setAttribute("aria-label", title);
  b.appendChild(svg(path));
  return b;
};
const hue = (s) => {
  let h = 0;
  for (const c of s || "") h = (h * 31 + c.charCodeAt(0)) % 360;
  return h;
};
const URL_RE = /(https?:\/\/[^\s<>"']+)/g;

class HouseholdChatPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    try { window.jhHapticWire(this.shadowRoot); } catch (e) {}   // jh-haptic (step 156)
    this._people = new Map();
    this._convs = new Map();
    this._msgs = new Map();
    this._marks = new Map();
    this._more = new Map();
    this._typing = new Map();
    this._signed = new Map();
    this._pending = [];
    this._open = null;
    this._me = null;
    this._built = false;
    this._lastTyping = 0;
    this._onVisible = () => this._visibility();
    this._onReady = () => { this._reload(); for (const p of this._pending.filter((x) => x.failed)) this._retry(p); };
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    try { window.jhHapticLoad(hass); } catch (e) {}   // jh-haptic
    if (this._menuBtn) this._menuBtn.hass = hass;
    const dark = !!(hass.themes && hass.themes.darkMode);
    if (dark !== this.hasAttribute("dark")) this.toggleAttribute("dark", dark);
    if (first && this.isConnected) this._start();
  }
  get hass() { return this._hass; }
  set narrow(v) { this._narrow = !!v; if (this._menuBtn) this._menuBtn.narrow = this._narrow; this._layout(); requestAnimationFrame(() => this._fit()); }
  set route(v) { this._route = v; }
  set panel(v) { this._panelCfg = v; }

  connectedCallback() {
    document.addEventListener("visibilitychange", this._onVisible);
    this._onResize = () => this._fit();
    window.addEventListener("resize", this._onResize);
    if (window.visualViewport) window.visualViewport.addEventListener("resize", this._onResize);
    this._onPop = () => { if (this._pushed && this._narrow && this._open) { this._pushed = false; this._close(true); } };
    window.addEventListener("popstate", this._onPop);
    this._onHide = () => this._recHold();   // the microphone never stays on behind a page that is closing
    window.addEventListener("pagehide", this._onHide);
    requestAnimationFrame(() => this._fit());
    // people added or removed in Home Assistant show up by themselves, also while the page stays open
    this._peopleTimer = setInterval(() => { if (document.visibilityState === "visible") this._refresh(); }, 120000);
    this._lastInput = Date.now();
    this._onTouch = () => this._touched();
    for (const ev of ["pointerdown", "keydown", "touchstart", "wheel"]) window.addEventListener(ev, this._onTouch, { passive: true });
    window.addEventListener("focus", this._onTouch);
    window.addEventListener("blur", this._onVisible);
    this._activeTimer = setInterval(() => { if (this._active() !== this._sentActive) this._sendView(); }, 30000);
    if (this._hass) this._start();
  }

  disconnectedCallback() {
    this._recPark();
    window.removeEventListener("pagehide", this._onHide);
    document.removeEventListener("visibilitychange", this._onVisible);
    window.removeEventListener("resize", this._onResize);
    if (window.visualViewport) window.visualViewport.removeEventListener("resize", this._onResize);
    window.removeEventListener("popstate", this._onPop);
    clearInterval(this._peopleTimer);
    clearInterval(this._activeTimer);
    for (const ev of ["pointerdown", "keydown", "touchstart", "wheel"]) window.removeEventListener(ev, this._onTouch);
    window.removeEventListener("focus", this._onTouch);
    window.removeEventListener("blur", this._onVisible);
    this._callHangUp();   // jh-calls-559: leaving the page ends its call
    this._stop();
  }

  _fit() {
    // exactly the visible screen between the panel's top and the phone's bottom bar: Home Assistant pads the panel by the
    // phone's safe areas (status bar, navigation buttons), so that padding is left free; the typing bar stays above the
    // keyboard and the navigation buttons, and there is no page scroll bar
    const top = Math.max(0, this.getBoundingClientRect().top);
    let bottom = 0;
    try { bottom = parseFloat(getComputedStyle(this.parentElement).paddingBottom) || 0; } catch (e) { /* no parent yet */ }
    const view = window.visualViewport ? window.visualViewport.height : window.innerHeight;
    const keyboard = window.visualViewport ? Math.max(0, window.innerHeight - window.visualViewport.height) : 0;
    const h = view - top - (keyboard > 80 ? 0 : bottom);   // with the keyboard open the bottom bar is under the keyboard
    if (h > 200) this.style.height = Math.round(h) + "px";
  }

  get t() {
    const lang = ((this._hass && ((this._hass.locale && this._hass.locale.language) || this._hass.language)) || "en").split("-")[0];
    return T[lang] || T.en;
  }

  // ---------- life cycle
  async _start() {
    if (this._starting || this._unsub) return;
    this._starting = true;
    this._build();
    try {
      this._hass.connection.addEventListener("ready", this._onReady);
      this._unsub = await this._hass.connection.subscribeMessage((ev) => this._event(ev), { type: "household_chat/subscribe" });
      this._sendView();
      await this._reload();
    } catch (err) {
      this._showNotice(err && err.code === "not_loaded" ? "Household Chat is not loaded." : String((err && err.message) || err));
    } finally {
      this._starting = false;
    }
  }

  _stop() {
    if (this._hass) this._hass.connection.removeEventListener("ready", this._onReady);
    if (this._unsub) { try { this._unsub(); } catch (e) { /* closed */ } }
    this._unsub = null;
  }

  async _reload() {
    let data;
    try {
      data = await this._hass.callWS({ type: "household_chat/bootstrap" });
    } catch (err) {
      this._showNotice(err && err.code === "not_a_member" ? this.t.notMember : String((err && err.message) || err));
      return;
    }
    this._me = data.me;
    this._hideOnline = !!data.hide_online;
    this._admin = !!data.admin;
    this._jarvis = data.jarvis || null;
    this._reactions = data.reactions || ["\u{1F44D}", "\u2764\uFE0F", "\u{1F602}", "\u{1F62E}", "\u{1F622}", "\u{1F64F}"];
    this._groupTitle = data.group_title;
    this._people = new Map(data.people.map((p) => [p.id, p]));
    this._convs = new Map(data.convs.map((c) => [c.id, c]));
    this._showNotice(null);
    const wanted = new URLSearchParams(location.search).get("c");
    if (wanted && this._convs.has(wanted) && !this._deepLinked) {
      this._deepLinked = true;
      this._open = wanted;
    }
    if (!this._open && !this._narrow) this._open = GROUP;
    if (this._open && !this._convs.has(this._open)) this._open = null;
    this._renderList();
    if (this._open) await this._openConv(this._open, true);
    else this._renderConv();
    this._layout();
    this._loadTicks();
    this._callResume();   // jh-calls-559: a call that is ringing for this login
  }

  async _loadTicks() {
    // the ticks in the chat list need the others' delivered/read marks of chats whose last message is mine
    for (const conv of this._convs.values()) {
      if (!conv.last || conv.last.sender !== this._me || this._marks.has(conv.id)) continue;
      try {
        const res = await this._hass.callWS({ type: "household_chat/history", conv: conv.id });
        if (!this._msgs.has(conv.id)) { this._msgs.set(conv.id, res.messages); this._more.set(conv.id, res.has_more); }
        this._marks.set(conv.id, res.marks || {});
      } catch (e) { /* the ticks stay grey until the chat is opened */ }
    }
    this._renderList();
  }

  // ---------- events from the server
  _event(ev) {
    if (ev.type === "call") { this._callEvent(ev); return; }   // jh-calls-559
    const conv = this._convs.get(ev.conv);
    if (ev.type === "message") {
      const m = ev.message;
      const list = this._msgs.get(ev.conv);
      if (list && !list.some((x) => x.id === m.id)) list.push(m);
      if (conv) {
        conv.last = m;
        if (m.sender !== this._me && !(this._open === ev.conv && this._seeing())) conv.unread = (conv.unread || 0) + 1;
      } else {
        this._reload();
        return;
      }
      this._typing.delete(ev.conv);
      if (m.kind === "nudge" && m.sender !== this._me) this._nudged(ev.conv);
      this._renderList();
      if (this._open === ev.conv) {
        const atBottom = this._seeing();
        if (!atBottom && m.sender !== this._me) this._newBelow = (this._newBelow || 0) + 1;
        this._renderMessages(m.sender === this._me ? "bottom" : "keep-or-bottom");
        this._markRead();
      }
    } else if (ev.type === "reaction") {
      const list = this._msgs.get(ev.conv);
      const msg = list && list.find((x) => x.id === ev.message_id);
      if (msg) { msg.reactions = ev.reactions; if (this._open === ev.conv) this._renderMessages("keep"); }
    } else if (ev.type === "proposal") {   // step 716: it was decided, or its outcome is known
      (this._props = this._props || new Map()).delete(ev.id);
      if (this._open === ev.conv) this._renderMessages("keep");
    } else if (ev.type === "hidden") {
      const list = this._msgs.get(ev.conv);
      if (list) this._msgs.set(ev.conv, list.filter((x) => x.id !== ev.message_id));
      if (conv && conv.last && conv.last.id === ev.message_id) { this._refresh(); }
      if (this._open === ev.conv) this._renderMessages("keep");
    } else if (ev.type === "update") {
      const list = this._msgs.get(ev.conv);
      if (list) { const i = list.findIndex((x) => x.id === ev.message.id); if (i >= 0) list[i] = ev.message; }
      if (conv && conv.last && conv.last.id === ev.message.id) conv.last = ev.message;
      this._renderList();
      if (this._open === ev.conv) this._renderMessages("keep");
    } else if (ev.type === "marks") {
      const marks = this._marks.get(ev.conv) || {};
      marks[ev.user] = { delivered: ev.delivered, read: ev.read };
      this._marks.set(ev.conv, marks);
      if (ev.user === this._me && conv) { conv.read = ev.read; if (ev.read >= ((conv.last && conv.last.id) || 0)) conv.unread = 0; this._renderList(); }
      if (this._open === ev.conv) this._updateTicks();
      else this._renderList();
    } else if (ev.type === "typing") {
      this._typing.set(ev.conv, { user: ev.user, until: Date.now() + 5000 });
      this._renderList();
      if (this._open === ev.conv) this._renderHeader();
      clearTimeout(this._typingTimer);
      this._typingTimer = setTimeout(() => { this._renderList(); if (this._open) this._renderHeader(); }, 5100);
    } else if (ev.type === "cleared") {
      this._msgs.delete(ev.conv);
      this._reload();
    } else if (ev.type === "presence") {
      const p = this._people.get(ev.user);
      if (p) {
        Object.assign(p, { online: ev.online, idle: !!ev.idle, last_seen: ev.last_seen, hidden: ev.hidden });
        this._renderList();
        const open = this._open && this._convs.get(this._open);
        if (open && open.kind === "direct" && open.with === ev.user) this._renderHeader();
      }
    } else if (ev.type === "muted" && conv) {
      conv.muted = ev.muted;
      this._renderList();
      if (this._open === ev.conv) this._renderHeader();
    }
  }

  _seeing() {
    if (document.visibilityState !== "visible") return false;
    const box = this._msgsBox;
    return !box || box.scrollHeight - box.scrollTop - box.clientHeight < PAGE_HINT;
  }

  _visibility() {
    this._sendView();
    if (document.visibilityState === "visible") { this._markRead(); this._refresh(); }
    else if (document.visibilityState === "hidden") this._recHold();
  }

  async _refresh() {
    // the people and chat list again (new or removed people, new chats); open chats keep their messages and scroll place
    if (!this._hass || !this._me || this._refreshing) return;
    this._refreshing = true;
    try {
      const data = await this._hass.callWS({ type: "household_chat/bootstrap" });
      this._people = new Map(data.people.map((p) => [p.id, p]));
      this._groupTitle = data.group_title;
      this._hideOnline = !!data.hide_online;
      this._jarvis = data.jarvis || null;
      this._convs = new Map(data.convs.map((c) => [c.id, c]));
      if (this._open && !this._convs.has(this._open)) { this._close(); return; }
      this._renderList();
      if (this._open) this._renderHeader();
      this._loadTicks();
    } catch (e) {
      /* offline for a moment: the next try comes by itself */
    } finally {
      this._refreshing = false;
    }
  }

  _active() {
    // in use = visible and touched in the last 2 minutes (or focused on a computer), like WhatsApp's "online"
    return document.visibilityState === "visible" && (Date.now() - (this._lastInput || 0) < 120000 || (document.hasFocus && document.hasFocus()));
  }

  _sendView() {
    if (!this._hass || !this._unsub) return;
    const active = this._active();
    this._sentActive = active;
    this._hass.callWS({ type: "household_chat/view", conv: active ? this._open : null, active }).catch(() => {});
  }

  _touched() {
    this._lastInput = Date.now();
    if (!this._sentActive) this._sendView();
  }

  // ---------- skeleton
  _build() {
    if (this._built) return;
    this._built = true;
    const root = this.shadowRoot;
    root.innerHTML = "";
    const style = el("style");
    style.textContent = STYLE;
    root.appendChild(style);
    this._app = el("div", "app");
    // list pane
    this._list = el("div", "list");
    const lh = el("header");
    if (customElements.get("ha-menu-button")) {
      this._menuBtn = document.createElement("ha-menu-button");
      this._menuBtn.hass = this._hass;
      this._menuBtn.narrow = this._narrow;
      lh.appendChild(this._menuBtn);
    } else {
      lh.appendChild(el("span", "pad"));
    }
    this._listTitle = el("div", "title", this.t.chats);
    lh.appendChild(this._listTitle);
    this._list.appendChild(lh);
    this._notice = el("div", "notice");
    this._notice.hidden = true;
    this._list.appendChild(this._notice);
    this._rows = el("div", "rows");
    this._list.appendChild(this._rows);
    // conversation pane
    this._conv = el("div", "conv");
    this._app.appendChild(this._list);
    this._app.appendChild(this._conv);
    root.appendChild(this._app);
    this._layout();
  }

  _layout() {
    if (!this._app) return;
    this._app.classList.toggle("narrow", !!this._narrow);
    this._app.classList.toggle("open", !!this._open);
  }

  _showNotice(text) {
    if (!this._notice) return;
    this._notice.hidden = !text;
    this._notice.textContent = text || "";
  }

  // ---------- helpers
  _name(uid) {
    if (uid === this._me) return this.t.you;
    if (uid === "jarvis") return (this._jarvis && this._jarvis.name) || "JARVIS";   // jh-identity-187: the JARVIS user's name
    const p = this._people.get(uid);
    return p ? p.name : this.t.former;
  }

  _title(conv) {
    if (conv.kind === "group") return this._groupTitle || "Home";
    if (conv.kind === "jarvis") return (this._jarvis && this._jarvis.name) || "JARVIS";   // jh-identity-187
    const p = this._people.get(conv.with);
    return p ? p.name : this.t.former;
  }

  _members(convId) {
    // the humans whose ticks count; in a JARVIS chat JARVIS himself reads the messages
    if (convId === GROUP) return [...this._people.keys()];
    if (convId.startsWith("j:")) return [this._me, "jarvis"];
    return convId.slice(2).split("|");
  }

  _avatar(conv) {
    const wrap = el("div", "av");
    wrap.appendChild(this._face(conv));
    const p = conv.kind === "direct" ? this._people.get(conv.with) : conv.kind === "jarvis" ? this._jarvis : null;
    // green: using the phone (or the chat open); orange: phone connected, not in use; grey: no connection (last seen)
    if (p && !p.hidden) wrap.appendChild(el("span", p.online ? "dot" : p.idle ? "dot idle" : "dot away"));
    return wrap;
  }

  _seen(p) {
    if (!p || p.hidden) return "";
    if (p.online) return this.t.online;
    let when = "";
    if (p.last_seen) {
      let day = this._dayLabel(p.last_seen);
      if (day === this.t.today || day === this.t.yesterday) day = day.toLowerCase();
      when = this.t.at(day, this._time(p.last_seen));
    }
    if (p.idle) return this.t.idle(when);
    return when ? this.t.lastSeen(when) : this.t.offline;
  }

  _face(conv) {
    const a = el("div", "avatar");
    if (conv.kind === "group") {
      a.style.background = "var(--accent)";
      a.appendChild(svg(ICONS.home));
      return a;
    }
    const p = conv.kind === "jarvis" ? this._jarvis : this._people.get(conv.with);
    if (p && p.picture) {
      const img = el("img");
      img.alt = "";
      img.src = p.picture;
      a.appendChild(img);
    } else {
      a.style.background = `hsl(${hue(conv.with)},45%,45%)`;
      a.textContent = ((p && p.name) || "?").trim().charAt(0).toUpperCase();
    }
    return a;
  }

  _lang() { return ((this._hass.locale && this._hass.locale.language) || this._hass.language || "en"); }

  _time(ts) {
    return new Date(ts * 1000).toLocaleTimeString(this._lang(), { hour: "2-digit", minute: "2-digit" });
  }

  _dayLabel(ts) {
    const d = new Date(ts * 1000);
    const today = new Date();
    const y = new Date(); y.setDate(today.getDate() - 1);
    const same = (a, b) => a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
    if (same(d, today)) return this.t.today;
    if (same(d, y)) return this.t.yesterday;
    const opts = today - d < 6 * 864e5 ? { weekday: "long" } : { day: "numeric", month: "long", year: "numeric" };
    return d.toLocaleDateString(this._lang(), opts);
  }

  _listWhen(ts) {
    const d = new Date(ts * 1000);
    const label = this._dayLabel(ts);
    return label === this.t.today ? this._time(ts) : (label === this.t.yesterday ? label : d.toLocaleDateString(this._lang(), { day: "numeric", month: "numeric" }));
  }

  _preview(conv) {
    const m = conv.last;
    if (!m) return "";
    if (m.kind === "nudge") return m.sender === this._me ? this.t.youNudged : this.t.nudged(this._name(m.sender));
    if (m.deleted) return m.sender === this._me ? this.t.youDeleted : this.t.deleted;
    let text = m.attach ? this._attachLabel(m.attach.kind, m.attach.name) : m.photo ? "\u{1F4F7} " + (m.text || this.t.photo) : m.text;
    if (conv.kind === "group" && m.sender !== this._me) text = this._name(m.sender) + ": " + text;
    return text;
  }

  _tickState(convId, m) {
    if (m.pending) return "pending";
    if (m.failed) return "failed";
    const others = this._members(convId).filter((u) => u !== this._me);
    if (!others.length) return "sent";
    const marks = this._marks.get(convId) || {};
    const conv = this._convs.get(convId);
    if (conv && conv.kind === "direct" && !marks[conv.with] && conv.theirMarks) Object.assign(marks, conv.theirMarks);
    const all = (key) => others.every((u) => marks[u] && marks[u][key] >= m.id);
    if (all("read")) return "read";
    if (all("delivered")) return "delivered";
    return "sent";
  }

  _ticks(state) {
    const t = el("span", "ticks");
    if (state === "pending") { t.appendChild(svg(ICONS.clock)); return t; }
    if (state === "failed") { t.classList.add("failed"); t.appendChild(svg(ICONS.alert)); return t; }
    t.appendChild(svg(ICONS.check));
    if (state !== "sent") { t.classList.add("double"); t.appendChild(svg(ICONS.check)); }
    if (state === "read") t.classList.add("read");
    return t;
  }

  _toast(text) {
    window.jhHaptic && window.jhHaptic("failure");   // jh-haptic: every chat toast is a refusal or a failure
    if (!this._conv) return;
    const old = this._conv.querySelector(".toast");
    if (old) old.remove();
    const t = el("div", "toast", text);
    this._conv.appendChild(t);
    setTimeout(() => t.remove(), 3500);
  }

  // ---------- chat list
  _renderList() {
    if (!this._rows) return;
    const convs = [...this._convs.values()];
    const pin = (c) => (c.last ? 0 : c.kind === "group" ? 2 : c.kind === "jarvis" ? 1 : 0);
    convs.sort((a, b) => {
      if (pin(a) || pin(b)) return pin(b) - pin(a);
      return ((b.last && b.last.ts) || 0) - ((a.last && a.last.ts) || 0) || this._title(a).localeCompare(this._title(b));
    });
    this._rows.textContent = "";
    for (const conv of convs) {
      const row = el("div", "row" + (conv.id === this._open ? " sel" : ""));
      row.setAttribute("role", "button");
      row.tabIndex = 0;
      row.appendChild(this._avatar(conv));
      const mid = el("div", "mid");
      const l1 = el("div", "line1");
      l1.appendChild(el("span", "name", this._title(conv)));
      if (conv.last) l1.appendChild(el("span", "when" + (conv.unread ? " new" : ""), this._listWhen(conv.last.ts)));
      const l2 = el("div", "line2");
      const typing = this._typing.get(conv.id);
      if (typing && typing.until > Date.now()) {
        l2.appendChild(el("span", "preview typing", conv.kind === "group" ? this.t.isTyping(this._name(typing.user)) : this.t.typing));
      } else {
        if (conv.last && conv.last.sender === this._me && conv.last.kind === "text" && !conv.last.deleted) {
          l2.appendChild(this._ticks(this._tickState(conv.id, conv.last)));
        }
        l2.appendChild(el("span", "preview", this._preview(conv)));
      }
      if (conv.muted) { const mi = el("span", "mutedicon"); mi.appendChild(svg(ICONS.muted)); l2.appendChild(mi); }
      if (conv.unread) l2.appendChild(el("span", "badge", String(conv.unread)));
      mid.appendChild(l1);
      mid.appendChild(l2);
      row.appendChild(mid);
      const go = () => this._openConv(conv.id);
      row.addEventListener("click", go);
      row.addEventListener("keydown", (e) => { if (e.key === "Enter") go(); });
      this._rows.appendChild(row);
    }
  }

  // ---------- one conversation
  async _openConv(id, keepHistory) {
    const conv = this._convs.get(id);
    if (!conv) return;
    const changed = this._open !== id;
    this._open = id;
    if (changed && this._narrow && !this._pushed) {
      try { history.pushState(history.state, "", location.pathname + location.search); this._pushed = true; } catch (e) { /* no history */ }
    }
    this._layout();
    this._unreadFrom = changed || !this._msgs.has(id) ? ((conv.unread && conv.read) || null) : this._unreadFrom;
    this._unreadCount = conv.unread || 0;
    if (changed) this._draftFor(id);
    this._renderList();
    this._renderConv();
    if (!this._msgs.has(id) || keepHistory) {
      try {
        const res = await this._hass.callWS({ type: "household_chat/history", conv: id });
        this._msgs.set(id, res.messages);
        this._marks.set(id, res.marks || {});
        this._more.set(id, res.has_more);
      } catch (err) {
        this._toast(String((err && err.message) || err));
      }
    }
    if (this._open !== id) return;
    this._renderMessages("unread");
    this._sendView();
    this._markRead();
    if (!this._narrow && this._input) this._input.focus();
  }

  _draftFor(id) {
    this._drafts = this._drafts || {};
    if (this._input && this._draftConv) this._drafts[this._draftConv] = this._input.value;
    this._draftConv = id;
  }

  _renderConv() {
    const box = this._conv;
    if (!box) return;
    if (this._rec) this._recPark();   // step 558: a recording does not follow into another chat, it waits in its own
    if (this._input && this._inputConv) {   // what was typed survives a redraw of the chat
      this._drafts = this._drafts || {};
      this._drafts[this._inputConv] = this._input.value;
    }
    box.textContent = "";
    const conv = this._open && this._convs.get(this._open);
    if (!conv) {
      box.appendChild(el("div", "pickhint", this.t.pick));
      return;
    }
    this._header = el("header");
    box.appendChild(this._header);
    this._renderHeader();
    this._dropTarget(box);
    this._msgsBox = el("div", "msgs");
    this._msgsBox.addEventListener("scroll", () => this._onScroll());
    box.appendChild(this._msgsBox);
    const canSend = conv.kind === "group" || (conv.kind === "jarvis" ? !!this._jarvis : this._people.has(conv.with));
    if (!canSend) {
      box.appendChild(el("div", "notice", this.t.left));
      this._input = null;
      return;
    }
    const comp = el("div", "composer");
    const attach = iconBtn(ICONS.attach, this.t.attach);
    const file = el("input");
    file.type = "file";
    file.accept = "image/*";
    file.multiple = !/; wv\)|Home ?Assistant\//i.test(navigator.userAgent);   // jh-chat-pics-app: one at a time in an Android app
    file.hidden = true;
    const vidIn = el("input");   // step 558: a video, and any other file
    vidIn.type = "file";
    vidIn.accept = "video/*";
    vidIn.hidden = true;
    const anyIn = el("input");
    anyIn.type = "file";
    anyIn.hidden = true;
    attach.addEventListener("click", (e) => {
      e.stopPropagation();
      const r = attach.getBoundingClientRect();
      const host = this._conv.getBoundingClientRect();
      this._menu([[this.t.attachPhoto, () => file.click()], [this.t.attachVideo, () => vidIn.click()],
        [this.t.attachFile, () => anyIn.click()]], r.right - host.left - 200, r.top - host.top - 3 * 44 - 20);
    });
    file.addEventListener("change", () => { this._addPics(file.files).then(() => { file.value = ""; }); });
    vidIn.addEventListener("change", () => { const f = vidIn.files && vidIn.files[0]; vidIn.value = ""; if (f) this._sendMedia(this._open, f, "video", { name: f.name }); });
    anyIn.addEventListener("change", () => { const f = anyIn.files && anyIn.files[0]; anyIn.value = ""; if (f) this._sendMedia(this._open, f, "file", { name: f.name }); });
    const nudge = el("button", "iconbtn nudgebtn", "\u{1F44B}");
    nudge.type = "button";
    nudge.title = this.t.nudge;
    nudge.setAttribute("aria-label", this.t.nudge);
    nudge.addEventListener("click", () => this._nudge());
    this._input = el("textarea");
    this._inputConv = conv.id;
    this._input.rows = 1;
    this._input.placeholder = this.t.type;
    this._input.value = (this._drafts && this._drafts[conv.id]) || "";
    this._input.addEventListener("input", () => { this._grow(); this._typed(); });   // _grow also swaps the microphone and send buttons
    this._input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !this._narrow && !e.isComposing) { e.preventDefault(); this._sendText(); }
    });
    this._input.addEventListener("paste", (e) => {
      const items = [...((e.clipboardData && e.clipboardData.items) || [])].filter((i) => i.kind === "file" && i.type.startsWith("image/"));
      if (items.length) { e.preventDefault(); this._addPics(items.map((i) => i.getAsFile())); }
    });
    const send = iconBtn(ICONS.send, this.t.send, "sendbtn");
    send.addEventListener("click", () => this._sendText());
    const mic = iconBtn(ICONS.mic, this.t.voiceMsg, "sendbtn micbtn");   // step 558: shown while the text box is empty
    this._sendBtn = send;
    this._micBtn = mic;
    mic.addEventListener("pointerdown", (e) => this._micDown(e));
    mic.addEventListener("pointermove", (e) => this._micMove(e));
    mic.addEventListener("pointerup", () => this._micUp());
    mic.addEventListener("pointercancel", () => { if (this._rec && !this._rec.locked) this._recHold(); });   // a screen lock or tab switch takes the finger away first
    mic.addEventListener("contextmenu", (e) => e.preventDefault());
    const recbar = el("div", "recbar");
    recbar.hidden = true;
    this._recBar = recbar;
    const recx = iconBtn(ICONS.trash, this.t.recCancel, "recCancel");
    recx.addEventListener("click", () => this._recCancel());
    this._recTime = el("span", "rectime", "0:00");
    recbar.appendChild(recx);
    recbar.appendChild(el("span", "recdot"));
    recbar.appendChild(this._recTime);
    this._recName = el("span", "recname", this.t.recording);
    recbar.appendChild(this._recName);
    const smile = iconBtn(ICONS.smile, this.t.emoji, "smilebtn");
    this._smileBtn = smile;
    smile.addEventListener("click", (e) => { e.stopPropagation(); this._toggleEmojis(); });
    this._input.addEventListener("keydown", (e) => { if (e.key === "Escape") this._closeEmojis(); });
    const pill = el("div", "pill");
    pill.appendChild(smile);
    pill.appendChild(this._input);
    if (conv.kind !== "jarvis") pill.appendChild(nudge);
    pill.appendChild(attach);
    pill.appendChild(file);
    pill.appendChild(vidIn);
    pill.appendChild(anyIn);
    this._pill = pill;
    comp.appendChild(pill);
    comp.appendChild(recbar);
    comp.appendChild(send);
    comp.appendChild(mic);
    this._bar = el("div", "bar");
    this._bar.hidden = true;
    box.appendChild(this._bar);
    this._tray = el("div", "tray");
    box.appendChild(this._tray);
    box.appendChild(comp);
    this._renderTray();
    this._toBottom = el("button", "tobottom");
    this._toBottom.type = "button";
    this._toBottom.title = this.t.newMsgs;
    this._toBottom.appendChild(svg(ICONS.chevron));
    this._toBottom.hidden = true;
    this._toBottom.addEventListener("click", () => { this._newBelow = 0; this._msgsBox.scrollTop = this._msgsBox.scrollHeight; this._onScroll(); });
    box.appendChild(this._toBottom);
    if (this._replyTo && this._replyTo.conv !== conv.id) this._replyTo = null;
    if (this._editing && this._editing.conv !== conv.id) this._editing = null;
    this._renderBar();
    this._recRestore(conv.id);
    this._grow();
  }

  _renderHeader() {
    const h = this._header;
    const conv = this._open && this._convs.get(this._open);
    if (!h || !conv) return;
    h.textContent = "";
    if (this._narrow) {
      const back = iconBtn(ICONS.back, this.t.back);
      back.addEventListener("click", () => this._close());
      h.appendChild(back);
    } else {
      h.appendChild(el("span", "pad"));
    }
    h.appendChild(this._avatar(conv));
    const who = el("div", "who");
    who.appendChild(el("div", "title", this._title(conv)));
    const typing = this._typing.get(conv.id);
    let sub = "";
    if (typing && typing.until > Date.now()) sub = conv.kind === "group" ? this.t.isTyping(this._name(typing.user)) : this.t.typing;
    else if (conv.kind === "group") sub = [...this._people.values()].map((p) => (p.id === this._me ? this.t.you : p.name))
      .concat(this._jarvis && !(this._jarvis.user && this._people.has(this._jarvis.user)) ? [this._jarvis.name || "JARVIS"] : []).join(", ");   // jh-identity-187
    else if (conv.kind === "jarvis") sub = this.t.online;
    else sub = this._seen(this._people.get(conv.with));
    if (conv.muted) sub = (sub ? sub + " · " : "") + this.t.muted;
    if (sub) who.appendChild(el("div", "sub", sub));
    h.appendChild(who);
    this._callButtons(h, conv);   // jh-calls-559: phone and camera in a direct chat
    const find = iconBtn(ICONS.search, this.t.search);   // step 561
    find.addEventListener("click", () => this._openSearch());
    h.appendChild(find);
    const menu = iconBtn(ICONS.dots, this.t.menu);
    menu.addEventListener("click", (e) => {
      const rect = menu.getBoundingClientRect();
      const host = this._conv.getBoundingClientRect();
      this._menu([
        [conv.muted ? this.t.unmute : this.t.mute, () => this._hass.callWS({ type: "household_chat/mute", conv: conv.id, muted: !conv.muted })],
        [this.t.clear, () => this._confirm(this.t.clearAsk, () => this._hass.callWS({ type: "household_chat/clear", conv: conv.id }))],
        [this._hideOnline ? this.t.showOnline : this.t.hideOnline, async () => {
          await this._hass.callWS({ type: "household_chat/settings", hide_online: !this._hideOnline });
          this._hideOnline = !this._hideOnline;
        }],
      ], rect.right - host.left - 230, rect.bottom - host.top);
      e.stopPropagation();
    });
    h.appendChild(menu);
  }

  _close(fromBack) {
    if (!fromBack && this._pushed) { this._pushed = false; try { history.back(); } catch (e) { /* no history */ } }
    this._recPark();
    this._closeEmojis();
    this._draftFor(null);
    this._open = null;
    this._sendView();
    this._layout();
    this._renderList();
  }

  _renderMessages(scroll) {
    const box = this._msgsBox;
    const id = this._open;
    if (!box || !id) return;
    const fromBottom = box.scrollHeight - box.scrollTop;
    const wasAtBottom = box.scrollHeight - box.scrollTop - box.clientHeight < PAGE_HINT;
    const list = [...(this._msgs.get(id) || []), ...this._pending.filter((p) => p.conv === id)];
    const conv = this._convs.get(id);
    box.textContent = "";
    if (!list.length) {
      box.appendChild(el("div", "empty", conv && conv.kind === "jarvis" ? this.t.jarvisHint : this.t.nobody));
      return;
    }
    let lastDay = null;
    let prev = null;
    let unreadEl = null;
    for (const m of list) {
      const day = this._dayLabel(m.ts);
      if (day !== lastDay) { box.appendChild(el("div", "day", day)); lastDay = day; prev = null; }
      if (this._unreadFrom && !unreadEl && m.id > this._unreadFrom && m.sender !== this._me && !m.pending) {
        unreadEl = el("div", "unreadbar", this.t.unread(this._unreadCount || 1));
        box.appendChild(unreadEl);
        prev = null;
      }
      if (m.kind === "nudge") {
        box.appendChild(el("div", "event", "\u{1F44B} " + (m.sender === this._me ? this.t.youNudged : this.t.nudged(this._name(m.sender)))));
        prev = null;
        continue;
      }
      if (m.kind === "call") { box.appendChild(this._callLine(m)); prev = null; continue; }   // jh-calls-559
      const mine = m.sender === this._me;
      const first = !prev || prev.sender !== m.sender || m.ts - prev.ts > 600;
      const row = el("div", "m" + (mine ? " mine" : "") + (first ? " first" : "") + (m.failed ? " failed" : ""));
      row.dataset.id = m.id || "";
      const b = el("div", "bubble");
      if (conv && conv.kind === "group" && !mine && first) {
        const s = el("div", "sender", this._name(m.sender));
        s.style.color = `hsl(${hue(m.sender)},55%,${this.hasAttribute("dark") ? 65 : 38}%)`;
        b.appendChild(s);
      }
      if (m.deleted) {
        b.appendChild(el("span", "text gone", mine ? this.t.youDeleted : this.t.deleted));
      } else {
        if (m.fwd) { const f = el("div", "fwd"); f.appendChild(svg(ICONS.fwd)); f.appendChild(document.createTextNode(this.t.forwarded)); b.appendChild(f); }   // step 561
        if (m.reply) b.appendChild(this._quote(m.reply, true));
        if (m.photo || m.localPhoto) b.appendChild(this._photo(m));
        const att = m.attach || m.localAttach;   // step 558
        if (att) b.appendChild(att.kind === "voice" ? this._voiceBubble(m, att) : att.kind === "video" ? this._videoBubble(m, att) : this._fileBubble(m, att));
        if (m.kind === "proposal") { b.classList.add("prop"); this._proposal(b, m); }   // step 716
        else if (m.text) b.appendChild(this._linkify(m.text));
      }
      const meta = el("span", "meta");
      if ((m.photo || m.localPhoto) && !m.text && !m.reply && !m.fwd && !m.deleted) b.classList.add("photoonly");   // step 562: the time sits on the picture
      if (m.edited && !m.deleted) meta.appendChild(el("span", "edited", this.t.edited));
      meta.appendChild(el("span", "", this._time(m.ts)));
      if (mine && !m.deleted) meta.appendChild(this._ticks(this._tickState(id, m)));
      b.appendChild(meta);
      if (!m.pending && !m.failed && m.id) {
        const more = el("button", "more");
        more.type = "button";
        more.setAttribute("aria-label", this.t.menu);
        more.appendChild(svg(ICONS.chevron));
        const open = (e) => {
          if (e.type === "contextmenu") window.jhHaptic && window.jhHaptic("medium", b);   // jh-haptic: a long press
          e.preventDefault();
          e.stopPropagation();
          const r = (e.type === "contextmenu" ? b : more).getBoundingClientRect();
          const host = this._conv.getBoundingClientRect();
          this._messageMenu(m, mine ? r.right - host.left - 230 : r.left - host.left, r.bottom - host.top);
        };
        more.addEventListener("click", open);
        b.addEventListener("contextmenu", open);   // right click, and a long press on a phone
        b.appendChild(more);
      }
      if (m.failed) { b.title = this.t.failed; b.addEventListener("click", () => this._retry(m)); }
      row.appendChild(b);
      const reacts = this._reactionChips(m);
      if (reacts) row.appendChild(reacts);
      box.appendChild(row);
      prev = m;
    }
    if (scroll === "unread" && unreadEl) unreadEl.scrollIntoView({ block: "center" });
    else if (scroll === "bottom" || scroll === "unread" || (scroll === "keep-or-bottom" && wasAtBottom)) box.scrollTop = box.scrollHeight;
    else box.scrollTop = box.scrollHeight - fromBottom;
    this._stickDays();
  }
  // Every date pill is sticky in the same list, so the ones scrolled past all stay at the top on top of each other, and a wider
  // older one ("14 November 2026") showed around a narrower newer one ("Yesterday"). Only the newest stuck pill is shown (as in
  // WhatsApp); the others come back when scrolled to (review 2026-11-15).
  _stickDays() {
    const box = this._msgsBox;
    if (!box || !box.isConnected) return;
    // pills stuck at the top all sit at the same height: each one with the next pill at its height is covered by that one
    const days = [...box.querySelectorAll(":scope > .day")], tops = days.map((d) => d.getBoundingClientRect().top);
    days.forEach((d, i) => { d.style.visibility = i + 1 < days.length && Math.abs(tops[i + 1] - tops[i]) < 1.5 ? "hidden" : ""; });
  }

  _updateTicks() {
    if (!this._msgsBox || !this._open) return;
    const list = this._msgs.get(this._open) || [];
    for (const row of this._msgsBox.querySelectorAll(".m.mine")) {
      const m = list.find((x) => String(x.id) === row.dataset.id);
      const old = row.querySelector(".ticks");
      if (m && old && !m.deleted) old.replaceWith(this._ticks(this._tickState(this._open, m)));
    }
  }

  _linkify(text) {
    const span = el("span", "text");
    let last = 0;
    for (const match of text.matchAll(URL_RE)) {
      if (match.index > last) span.appendChild(document.createTextNode(text.slice(last, match.index)));
      const a = el("a", "", match[0]);
      a.href = match[0];
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      span.appendChild(a);
      last = match.index + match[0].length;
    }
    if (last < text.length) span.appendChild(document.createTextNode(text.slice(last)));
    return span;
  }

  _photo(m) {
    const img = el("img", "photo");
    img.alt = this.t.photo;
    img.loading = "lazy";
    if (m.localPhoto) img.src = m.localPhoto;
    else this._signedUrl(m.photo).then((url) => { if (url) img.src = url; });
    img.addEventListener("load", () => { if (this._msgsBox && this._stickBottom) this._msgsBox.scrollTop = this._msgsBox.scrollHeight; });
    img.addEventListener("click", () => {
      const o = el("div", "overlay");
      const big = el("img");
      big.src = img.src;
      big.alt = this.t.photo;
      o.appendChild(big);
      o.addEventListener("click", () => o.remove());
      this.shadowRoot.appendChild(o);
    });
    return img;
  }

  async _signedUrl(mediaId) {
    const hit = this._signed.get(mediaId);
    if (hit && hit.until > Date.now()) return hit.url;
    try {
      const res = await this._hass.callWS({ type: "auth/sign_path", path: `/api/household_chat/media/${mediaId}`, expires: 3600 });
      this._signed.set(mediaId, { url: res.path, until: Date.now() + 3000 * 1000 });
      return res.path;
    } catch (e) {
      return null;
    }
  }

  async _onScroll() {
    const box = this._msgsBox;
    if (!box) return;
    this._stickDays();
    this._stickBottom = box.scrollHeight - box.scrollTop - box.clientHeight < PAGE_HINT;
    if (this._stickBottom) this._newBelow = 0;
    this._showToBottom();
    if (this._stickBottom) this._markRead();
    const id = this._open;
    if (box.scrollTop < 80 && this._more.get(id) && !this._loadingOlder) {
      const list = this._msgs.get(id) || [];
      if (!list.length) return;
      this._loadingOlder = true;
      try {
        const res = await this._hass.callWS({ type: "household_chat/history", conv: id, before: list[0].id });
        this._msgs.set(id, [...res.messages, ...(this._msgs.get(id) || [])]);
        this._more.set(id, res.has_more);
        if (this._open === id) this._renderMessages("older");
      } finally {
        this._loadingOlder = false;
      }
    }
  }

  _markRead() {
    const id = this._open;
    const conv = id && this._convs.get(id);
    if (!conv || !this._seeing()) return;
    const list = this._msgs.get(id) || [];
    const top = list.length ? list[list.length - 1].id : 0;
    if (!top || (conv.read || 0) >= top) { if (conv.unread) { conv.unread = 0; this._renderList(); } return; }
    conv.read = top;
    conv.unread = 0;
    this._renderList();
    this._hass.callWS({ type: "household_chat/read", conv: id, up_to: top }).catch(() => {});
  }

  _toggleSend() {   // step 558: a microphone while there is nothing to send, the send button otherwise (as in WhatsApp)
    if (!this._sendBtn || !this._micBtn) return;
    const canRecord = !!(window.MediaRecorder && navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
    const has = !!(this._input && this._input.value.trim()) || !!(this._pics && (this._pics[this._open] || []).length) || !!this._editing || !canRecord;
    this._sendBtn.hidden = has ? !!this._rec : true;
    this._micBtn.hidden = has && !this._rec;
  }

  _grow() {
    this._toggleSend();
    // grows line by line up to about 6 lines (like WhatsApp); only then it scrolls, so nothing jumps while typing
    const t = this._input;
    if (!t) return;
    const box = this._msgsBox;
    const atBottom = box && box.scrollHeight - box.scrollTop - box.clientHeight < PAGE_HINT;
    t.style.height = "42px";
    const want = Math.min(Math.max(t.scrollHeight, 42), 140);
    t.style.height = want + "px";
    t.style.overflowY = t.scrollHeight > 140 ? "auto" : "hidden";
    if (atBottom) box.scrollTop = box.scrollHeight;   // the newest message stays in view while the box grows
  }

  _typed() {
    const now = Date.now();
    if (!this._open || !this._input.value.trim() || now - this._lastTyping < 3000) return;
    this._lastTyping = now;
    this._hass.callWS({ type: "household_chat/typing", conv: this._open }).catch(() => {});
  }

  // ---------- sending
  _recent() {
    try { return JSON.parse(localStorage.getItem(RECENT_KEY) || "[]").slice(0, 32); } catch (e) { return []; }
  }

  _toggleEmojis() {
    if (this._emojiBox) { this._closeEmojis(); return; }
    const box = el("div", "emojis");
    const tabs = el("div", "tabs");
    const grid = el("div", "grid");
    const recent = this._recent();
    const groups = [[null, "recent", recent.join(" ")], ...EMOJI];
    const show = (i) => {
      [...tabs.children].forEach((b, j) => b.classList.toggle("on", i === j));
      grid.textContent = "";
      const list = groups[i][2].split(" ").filter(Boolean);
      if (!list.length) grid.appendChild(el("div", "empty2", this.t.noRecent));
      for (const e of list) {
        const b = el("button", "", e);
        b.type = "button";
        b.addEventListener("click", (ev) => { ev.stopPropagation(); this._insertEmoji(e); });
        grid.appendChild(b);
      }
      grid.scrollTop = 0;
    };
    groups.forEach((g, i) => {
      const b = el("button", "", g[0] || "");
      b.type = "button";
      b.title = this.t.emojiGroups[g[1]] || g[1];
      if (!g[0]) b.appendChild(svg(ICONS.clockrecent));
      b.addEventListener("click", (ev) => { ev.stopPropagation(); show(i); });
      tabs.appendChild(b);
    });
    box.appendChild(tabs);
    box.appendChild(grid);
    box.addEventListener("click", (e) => e.stopPropagation());
    this._conv.appendChild(box);
    this._emojiBox = box;
    show(recent.length ? 0 : 1);
    this._emojiAway = (e) => { const path = e.composedPath(); if (!path.includes(box) && !path.includes(this._smileBtn)) this._closeEmojis(); };
    setTimeout(() => document.addEventListener("click", this._emojiAway, true), 0);
  }

  _closeEmojis() {
    if (this._emojiBox) this._emojiBox.remove();
    this._emojiBox = null;
    if (this._emojiAway) document.removeEventListener("click", this._emojiAway, true);
  }

  _insertEmoji(e) {
    const t = this._input;
    if (!t) return;
    const a = t.selectionStart ?? t.value.length, b = t.selectionEnd ?? t.value.length;
    t.setRangeText(e, a, b, "end");
    t.dispatchEvent(new Event("input"));
    if (!this._narrow) t.focus();
    try {
      const list = [e, ...this._recent().filter((x) => x !== e)].slice(0, 32);
      localStorage.setItem(RECENT_KEY, JSON.stringify(list));
    } catch (err) { /* private window: no recent list */ }
  }

  async _sendText() {
    if (this._pics && (this._pics[this._open] || []).length && !(this._editing && this._editing.conv === this._open)) return this._sendPics();   // jh-chat-pics
    this._closeEmojis();
    const text = this._input ? this._input.value.trim() : "";
    if (!text || !this._open) return;
    this._input.value = "";
    if (this._drafts) delete this._drafts[this._open];
    this._grow();
    this._input.focus();
    if (this._editing) {
      const id = this._editing.msg.id;
      this._editing = null;
      this._renderBar();
      try { await this._hass.callWS({ type: "household_chat/edit", message_id: id, text }); }
      catch (err) { this._toast(String((err && err.message) || err)); }
      return;
    }
    const reply = this._replyTo && this._replyTo.conv === this._open ? this._replyTo.msg : null;
    this._replyTo = null;
    this._renderBar();
    await this._deliver({ conv: this._open, text, reply_to: reply ? reply.id : null, reply: reply ? this._snippet(reply) : null });
  }

  _snippet(m) {
    return { id: m.id, sender: m.sender, text: (m.text || "").slice(0, 160), photo: !!m.photo, deleted: !!m.deleted, kind: m.kind,
      attach: m.attach ? m.attach.kind : null, name: m.attach ? m.attach.name : "" };
  }

  _quote(r, clickable) {
    const q = el("div", "quote");
    q.style.setProperty("--qc", r.sender === this._me ? "var(--accent)" : `hsl(${hue(r.sender)},55%,${this.hasAttribute("dark") ? 65 : 38}%)`);
    q.appendChild(el("div", "qn", r.unavailable ? "" : this._name(r.sender)));
    q.appendChild(el("div", "qt", r.unavailable ? "\u2026" : r.deleted ? this.t.deleted : r.attach ? this._attachLabel(r.attach, r.name) : r.photo ? "\u{1F4F7} " + (r.text || this.t.photo) : r.text));
    if (clickable) q.addEventListener("click", (e) => { e.stopPropagation(); this._jumpTo(r.id); });
    return q;
  }

  _jumpTo(id) {
    const row = this._msgsBox && this._msgsBox.querySelector(`.m[data-id="${id}"]`);
    if (!row) return;
    row.scrollIntoView({ block: "center" });
    row.classList.remove("flash");
    void row.offsetWidth;
    row.classList.add("flash");
  }

  // ---------- step 561: search in a chat
  _openSearch() {
    if (!this._open || !this._conv || this._conv.querySelector(".searchpanel")) return;
    const id = this._open;
    const panel = el("div", "searchpanel");
    const bar = el("div", "searchbar");
    const input = el("input");
    input.type = "search";
    input.maxLength = 100;
    input.placeholder = this.t.searchPlaceholder;
    input.setAttribute("aria-label", this.t.search);
    const close = iconBtn(ICONS.close, this.t.close);
    close.addEventListener("click", () => panel.remove());
    bar.appendChild(input);
    bar.appendChild(close);
    const list = el("div", "hits");
    list.appendChild(el("div", "hint", this.t.searchHint));
    panel.appendChild(bar);
    panel.appendChild(list);
    this._conv.appendChild(panel);
    let timer = null, seq = 0;
    input.addEventListener("input", () => {
      clearTimeout(timer);
      const q = input.value.trim();
      const mine = ++seq;
      if (!q) { list.textContent = ""; list.appendChild(el("div", "hint", this.t.searchHint)); return; }
      timer = setTimeout(async () => {
        try {
          const res = await this._hass.callWS({ type: "household_chat/search", conv: id, query: q });
          if (mine !== seq || !panel.isConnected) return;
          this._renderHits(list, res.hits || [], q, () => panel.remove(), id);
        } catch (err) {
          if (mine === seq) this._toast(String((err && err.message) || err));
        }
      }, 300);
    });
    input.focus();
  }

  _renderHits(list, hits, q, done, convId) {
    list.textContent = "";
    if (!hits.length) { list.appendChild(el("div", "hint", this.t.noHits)); return; }
    for (const h of hits) {
      const row = el("div", "hit");
      row.tabIndex = 0;
      const top = el("div", "ht");
      top.appendChild(el("b", "", this._name(h.sender)));
      top.appendChild(el("span", "", this.t.at(this._dayLabel(h.ts), this._time(h.ts))));
      row.appendChild(top);
      const text = h.text || (h.attach ? this._attachLabel(h.attach, h.name) : h.photo ? "\u{1F4F7} " + this.t.photo : "");
      const snip = el("div", "hs");
      const low = text.toLowerCase(), at = low.indexOf(q.toLowerCase());
      if (at < 0) snip.textContent = h.attach ? this._attachLabel(h.attach, h.name) : text;
      else {
        snip.appendChild(document.createTextNode(text.slice(0, at)));
        snip.appendChild(el("mark", "", text.slice(at, at + q.length)));
        snip.appendChild(document.createTextNode(text.slice(at + q.length)));
      }
      row.appendChild(snip);
      const go = () => { done(); this._goTo(convId, h.id); };
      row.addEventListener("click", go);
      row.addEventListener("keydown", (e) => { if (e.key === "Enter") go(); });
      list.appendChild(row);
    }
  }

  // loads older history until the message is in the list, then scrolls to it and highlights it
  async _goTo(convId, mid) {
    if (this._open !== convId) return;
    let guard = 0;
    this._loadingOlder = true;
    try {
      while (this._open === convId && guard++ < 80) {
        const list = this._msgs.get(convId) || [];
        if (!list.length || list.some((x) => x.id === mid) || !this._more.get(convId)) break;
        const res = await this._hass.callWS({ type: "household_chat/history", conv: convId, before: list[0].id });
        this._msgs.set(convId, [...res.messages, ...(this._msgs.get(convId) || [])]);
        this._more.set(convId, res.has_more);
      }
    } catch (err) {
      this._toast(String((err && err.message) || err));
    } finally {
      this._loadingOlder = false;
    }
    if (this._open !== convId) return;
    this._renderMessages("keep");
    this._jumpTo(mid);
  }

  // ---------- step 561: forward a message to other chats
  _forwardPick(m) {
    const d = el("div", "dialog");
    const box = el("div", "box pick");
    box.appendChild(el("div", "pickhead", this.t.forwardTo));
    const rows = el("div", "pickrows");
    const chosen = new Set();
    const yes = el("button", "", this.t.send);
    yes.type = "button";
    yes.disabled = true;
    for (const c of this._convs.values()) {
      if (!(c.kind === "group" || (c.kind === "direct" && this._people.has(c.with)))) continue;
      const r = el("label", "pickrow");
      const cb = el("input");
      cb.type = "checkbox";
      cb.addEventListener("change", () => { if (cb.checked) chosen.add(c.id); else chosen.delete(c.id); yes.disabled = !chosen.size; });
      r.appendChild(cb);
      r.appendChild(this._avatar(c));
      r.appendChild(el("span", "pt", this._title(c)));
      rows.appendChild(r);
    }
    box.appendChild(rows);
    const btns = el("div", "btns");
    const no = el("button", "", this.t.cancel);
    no.type = "button";
    no.addEventListener("click", () => d.remove());
    yes.addEventListener("click", async () => {
      yes.disabled = true;
      try {
        const res = await this._hass.callWS({ type: "household_chat/forward", message_id: m.id, targets: [...chosen] });
        d.remove();
        this._toast((res.failed || []).length ? this.t.forwardFailed : this.t.forwardDone);
      } catch (err) {
        yes.disabled = false;
        this._toast(String((err && err.message) || err));
      }
    });
    btns.appendChild(no);
    btns.appendChild(yes);
    box.appendChild(btns);
    d.appendChild(box);
    this._conv.appendChild(d);
  }

  // ---------- step 561: who got and read my message, and when
  async _info(m) {
    const res = await this._hass.callWS({ type: "household_chat/info", message_id: m.id });
    const d = el("div", "dialog");
    const box = el("div", "box pick");
    box.appendChild(el("div", "pickhead", this.t.infoTitle));
    const body = el("div", "pickrows");
    const when = (on, ts) => (ts ? this.t.at(this._dayLabel(ts), this._time(ts)) : on ? this.t.yes : this.t.notYet);
    if (!(res.members || []).length) body.appendChild(el("div", "infoline", this.t.noOthers));
    for (const u of res.members || []) {
      body.appendChild(el("div", "infowho", this._name(u.user)));
      const a = el("div", "infoline");
      a.appendChild(el("span", "", this.t.delivered));
      a.appendChild(el("span", "", when(u.delivered, u.delivered_ts)));
      const b = el("div", "infoline");
      b.appendChild(el("span", "", this.t.readBy));
      b.appendChild(el("span", "", when(u.read, u.read_ts)));
      body.appendChild(a);
      body.appendChild(b);
    }
    box.appendChild(body);
    const btns = el("div", "btns");
    const ok = el("button", "", this.t.close);
    ok.type = "button";
    ok.addEventListener("click", () => d.remove());
    btns.appendChild(ok);
    box.appendChild(btns);
    d.appendChild(box);
    this._conv.appendChild(d);
  }

  _renderBar() {
    const bar = this._bar;
    if (!bar) return;
    bar.textContent = "";
    const job = this._editing ? { label: this.t.editing, msg: this._editing.msg } : this._replyTo ? { label: null, msg: this._replyTo.msg } : null;
    bar.hidden = !job;
    if (!job) return;
    const q = this._quote(this._snippet(job.msg), false);
    if (job.label) q.querySelector(".qn").textContent = job.label;
    bar.appendChild(q);
    const x = iconBtn("M19,6.41L17.59,5L12,10.59L6.41,5L5,6.41L10.59,12L5,17.59L6.41,19L12,13.41L17.59,19L19,17.59L13.41,12L19,6.41Z", this.t.cancel);
    x.addEventListener("click", () => {
      if (this._editing && this._input) this._input.value = "";
      this._editing = null;
      this._replyTo = null;
      this._renderBar();
      this._grow();
    });
    bar.appendChild(x);
  }

  _reactionChips(m) {
    const all = Object.entries(m.reactions || {});
    if (!all.length || m.deleted) return null;
    const wrap = el("div", "reacts");
    const counts = new Map();
    for (const [, e] of all) counts.set(e, (counts.get(e) || 0) + 1);
    const mineE = (m.reactions || {})[this._me];
    for (const [e, n] of counts) {
      const b = el("button", "react" + (e === mineE ? " minec" : ""), n > 1 ? `${e} ${n}` : e);
      b.type = "button";
      b.title = all.filter(([, x]) => x === e).map(([u]) => this._name(u)).join(", ");
      b.addEventListener("click", () => this._react(m, e));
      wrap.appendChild(b);
    }
    return wrap;
  }

  _react(m, emoji) {
    this._hass.callWS({ type: "household_chat/react", message_id: m.id, emoji }).catch((err) => this._toast(String((err && err.message) || err)));
  }

  // step 716: a change the Coder tool set proposes. The message says which one (ref); what it is and how it stands is read live, so
  // every approver sees the same state. The difference is shown as plain text, never as HTML.
  _proposal(b, m) {
    this._props = this._props || new Map();
    this._propOpen = this._propOpen || new Set();
    const p = this._props.get(m.ref);
    if (!p) {
      b.appendChild(el("div", "pr", m.text || this.t.propHead));
      this._props.set(m.ref, { loading: true });
      this._hass.callWS({ type: "jarvis/coder_proposal", proposal: m.ref }).then((r) => this._props.set(m.ref, r), () => this._props.set(m.ref, { gone: true }))
        .then(() => this._renderMessages("keep-or-bottom"));
      return;
    }
    if (p.loading || p.gone) {
      b.appendChild(el("div", "pr", m.text || this.t.propHead));
      if (p.gone) b.appendChild(el("div", "ps", this.t.propGone));
      return;
    }
    b.appendChild(el("div", "ph", this.t.propHead));
    b.appendChild(el("div", "pt2", p.title));
    b.appendChild(el("div", "pr", p.reason));
    if (p.words) {   // an action on a machine: above is what the PC says it does, this is only what the assistant wrote
      const w = el("div", "pw");
      w.appendChild(el("div", "pwl", this.t.propWords));
      w.appendChild(el("div", "", p.words));
      b.appendChild(w);
    }
    for (const f of p.files) {
      const row = el("div", "pf");
      row.appendChild(el("span", "", f.path));
      row.appendChild(el("span", "", (f.new ? this.t.propNew + "  " : "") + `+${f.added} \u2212${f.removed}`));
      b.appendChild(row);
    }
    const open = this._propOpen.has(m.ref);
    if (open) {
      const d = el("div", "pd");
      d.tabIndex = 0;
      for (const line of p.diff.split("\n")) {
        const head = line.startsWith("+++") || line.startsWith("---") || line.startsWith("@@");
        d.appendChild(el("div", head ? "at" : line[0] === "+" ? "add" : line[0] === "-" ? "del" : "", line || " "));
      }
      b.appendChild(d);
    }
    b.appendChild(el("div", "ps", (this.t.propState[p.status] || p.status) + (p.by && p.status !== "waiting" ? ` (${p.by})` : "")));
    const bar = el("div", "pb");
    const button = (cls, text, go) => {
      const x = el("button", cls, text);
      x.type = "button";
      x.addEventListener("click", (e) => { e.stopPropagation(); go(); });
      bar.appendChild(x);
      return x;
    };
    button("show", open ? this.t.propHide : this.t.propShow, () => { open ? this._propOpen.delete(m.ref) : this._propOpen.add(m.ref); this._renderMessages("keep"); })
      .setAttribute("aria-expanded", String(open));
    if (p.can_decide) {
      const decide = (approve) => this._confirm(approve ? (p.words ? this.t.propAskM : this.t.propAsk) : this.t.propNoAsk, () => {
        for (const x of bar.querySelectorAll("button")) x.disabled = true;
        this._hass.callWS({ type: "jarvis/coder_decide", proposal: m.ref, approve }).then((r) => this._props.set(m.ref, r), (err) => {
          this._props.delete(m.ref);
          this._toast(String((err && err.message) || err));
        }).then(() => this._renderMessages("keep"));
      });
      button("no", this.t.propNo, () => decide(false));
      button("yes", this.t.propYes, () => decide(true));
    }
    b.appendChild(bar);
  }

  _messageMenu(m, x, y) {
    const mine = m.sender === this._me;
    const items = [];
    if (!m.deleted && m.kind === "text") {
      const row = el("div", "emojirow");
      for (const e of this._reactions) {
        const b = el("button", "", e);
        b.type = "button";
        b.addEventListener("click", () => { row.closest(".menu").remove(); this._react(m, e); });
        row.appendChild(b);
      }
      items.push(row);
      items.push([this.t.reply, () => { this._editing = null; this._replyTo = { conv: this._open, msg: m }; this._renderBar(); if (this._input) this._input.focus(); }]);
      if (mine && m.text && Date.now() / 1000 - m.ts < 15 * 60) {
        items.push([this.t.edit, () => {
          this._replyTo = null;
          this._editing = { conv: this._open, msg: m };
          if (this._input) { this._input.value = m.text; this._grow(); this._input.focus(); }
          this._renderBar();
        }]);
      }
      if (mine) items.push([this.t.del, () => this._confirm(this.t.delAsk, () => this._hass.callWS({ type: "household_chat/delete", message_id: m.id }))]);
    }
    if (!m.deleted && m.kind === "text" && (m.text || m.photo || m.attach)) items.push([this.t.forward, () => this._forwardPick(m)]);   // step 561
    if (!m.deleted && m.kind === "text" && mine && (this._convs.get(m.conv || this._open) || {}).kind !== "jarvis") items.push([this.t.info, () => this._info(m)]);
    items.push([this.t.delMe, () => this._hass.callWS({ type: "household_chat/hide", message_id: m.id })]);
    this._menu(items, x, y);
  }

  _showToBottom() {
    const b = this._toBottom;
    if (!b || !this._msgsBox) return;
    const box = this._msgsBox;
    const far = box.scrollHeight - box.scrollTop - box.clientHeight > 300;
    b.hidden = !far && !this._newBelow;
    const old = b.querySelector(".badge");
    if (old) old.remove();
    if (this._newBelow) b.appendChild(el("span", "badge", String(this._newBelow)));
  }

  _freeLocal(job) {   // the server's copy took over: the browser lets go of the sent file
    for (const url of [job.preview, job.localAttach && job.localAttach.url]) {
      if (!url) continue;
      const au = this._audios && this._audios.get(url);
      if (au) { au.onerror = null; au.pause(); this._audios.delete(url); }
      if (this._vids) this._vids.delete(url);
      URL.revokeObjectURL(url);
    }
  }

  async _deliver(job) {
    const local = { pending: true, conv: job.conv, sender: this._me, ts: Date.now() / 1000, kind: "text", text: job.text || "",
      localPhoto: job.preview || null, localAttach: job.localAttach || null, reply: job.reply || null, job, key: Math.random() };
    this._pending.push(local);
    if (this._open === job.conv) this._renderMessages("bottom");
    try {
      let photo = null, attach = null;
      if (job.blob && job.kind) attach = await this._upload(job.conv, job.blob, job);   // step 558: voice message, video or file
      else if (job.blob) photo = await this._upload(job.conv, job.blob);
      const msg = await this._hass.callWS({ type: "household_chat/send", conv: job.conv, text: job.text || "", ...(photo ? { photo } : {}),
        ...(attach ? { attach } : {}),
        ...(job.reply_to ? { reply_to: job.reply_to } : {}) });
      this._pending = this._pending.filter((p) => p !== local);
      window.jhHaptic && window.jhHaptic("success");   // jh-haptic: the server has it
      const list = this._msgs.get(job.conv);
      if (list && !list.some((x) => x.id === msg.id)) list.push(msg);
      const conv = this._convs.get(job.conv);
      if (conv) conv.last = msg;
      this._renderList();
    } catch (err) {
      local.pending = false;
      local.failed = true;
      window.jhHaptic && window.jhHaptic("failure");   // jh-haptic
      if (err && err.message === "too_large") this._toast(job.kind === "voice" ? this.t.tooBigVoice : job.kind ? this.t.tooBigFile : this.t.tooBig);
      else if (err && err.message === "bad_type" && job.kind) this._toast(this.t.badMedia);
    }
    if (this._open === job.conv) this._renderMessages("bottom");
    if (!local.failed) this._freeLocal(job);   // a failed one keeps its file for another try
  }

  _retry(m) {
    this._pending = this._pending.filter((p) => p !== m);
    this._deliver(m.job);
  }

  // jh-chat-pics: pictures (button, paste, drag and drop) wait above the message box, as in WhatsApp: seen before they go, one by
  // one removable, sent with the message text as their caption. Kept per chat, so a picture never goes to another chat.
  _dropFiles(files) {   // step 563: drag and drop takes what the attach button takes: pictures wait in the tray, the rest is sent
    const all = [...(files || [])].filter(Boolean);
    const pics = all.filter((f) => /^image\//.test(f.type));
    const rest = all.filter((f) => !/^image\//.test(f.type));
    if (pics.length) this._addPics(pics);
    const conv = this._open;
    for (const f of rest) this._sendMedia(conv, f, /^video\//.test(f.type) ? "video" : "file", { name: f.name });
  }

  async _addPics(files) {
    if (!this._open || !this._input) return;
    const conv = this._open;
    const all = [];
    for (const f of [...(files || [])].filter(Boolean)) {   // jh-chat-pics-mem: copied into memory now
      try { all.push(new File([await f.arrayBuffer()], f.name || "picture", { type: f.type })); }
      catch (e) { this._toast(this.t.notPicture); }
    }
    if (this._open !== conv || !this._input) return;
    const pics = all.filter((f) => !f.type || f.type.startsWith("image/"));   // jh-chat-pics-app: no type given = let the server look
    if (pics.length < all.length) this._toast(this.t.notPicture);
    if (!pics.length) return;
    this._pics = this._pics || {};
    const list = (this._pics[this._open] = this._pics[this._open] || []);
    for (const f of pics) if (list.length < 10) list.push({ file: f, url: URL.createObjectURL(f) });
    this._renderTray();
    this._input.focus();
  }

  _renderTray() {
    this._toggleSend();
    const tray = this._tray;
    if (!tray) return;
    const conv = this._open;
    const list = (this._pics && this._pics[conv]) || [];
    tray.textContent = "";
    tray.hidden = !list.length;
    for (const p of list) {
      const card = el("div", "traypic");
      const img = el("img");
      img.src = p.url;
      img.alt = this.t.photo;
      const x = el("button", "trayx", "\u00d7");
      x.type = "button";
      x.title = this.t.removePic;
      x.setAttribute("aria-label", this.t.removePic);
      x.addEventListener("click", () => {
        this._pics[conv] = (this._pics[conv] || []).filter((q) => q !== p);
        URL.revokeObjectURL(p.url);
        this._renderTray();
      });
      card.appendChild(img);
      card.appendChild(x);
      tray.appendChild(card);
    }
  }

  async _sendPics() {
    const conv = this._open;
    const list = (this._pics && this._pics[conv]) || [];
    const text = this._input ? this._input.value.trim() : "";
    delete this._pics[conv];
    this._renderTray();
    if (this._input) { this._input.value = ""; this._grow(); }
    for (let i = 0; i < list.length; i++) {   // the first one carries the text
      await this._sendPhoto(list[i].file, conv, i ? "" : text);
      URL.revokeObjectURL(list[i].url);
    }
  }

  _dropTarget(box) {   // set once on the conversation box: the open chat gets the pictures
    if (box.jhDrop) return;
    box.jhDrop = true;
    const has = (e) => [...((e.dataTransfer && e.dataTransfer.types) || [])].includes("Files");
    let depth = 0;
    const off = () => { depth = 0; box.classList.remove("dropping"); };
    box.addEventListener("dragenter", (e) => {
      if (!has(e)) return;
      e.preventDefault();
      depth += 1;
      if (this._input) { box.dataset.drop = this.t.dropHere; box.classList.add("dropping"); }
    });
    box.addEventListener("dragover", (e) => { if (has(e)) { e.preventDefault(); e.dataTransfer.dropEffect = this._input ? "copy" : "none"; } });
    box.addEventListener("dragleave", (e) => { if (has(e) && --depth <= 0) off(); });
    box.addEventListener("drop", (e) => {
      if (!has(e)) return;
      e.preventDefault();   // never let the browser open the file instead of the page
      off();
      this._dropFiles(e.dataTransfer.files);
    });
  }

  async _sendPhoto(file, conv, text) {
    if (!file || !conv) return;
    let blob = file;
    try { blob = await this._shrink(file); } catch (e) { /* send the original */ }
    if (blob.size > 8 * 1024 * 1024) { this._toast(this.t.tooBig); return; }
    await this._deliver({ conv, text, blob, preview: URL.createObjectURL(blob) });
  }

  async _shrink(file) {
    if (file.type === "image/gif") return file;
    const bitmap = await createImageBitmap(file);
    const scale = Math.min(1, 1600 / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    return await new Promise((resolve, reject) => canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("no blob"))), "image/jpeg", 0.85));
  }

  async _upload(conv, blob, job) {
    let path = `/api/household_chat/upload?conv=${encodeURIComponent(conv)}`;
    if (job && job.kind) {
      path += `&kind=${job.kind}&secs=${Math.round((job.secs || 0) * 10) / 10}`;
      if (job.kind === "file") path += `&name=${encodeURIComponent((job.name || "").slice(0, 120))}`;
    }
    const type = blob.type || (job && job.kind ? "application/octet-stream" : "image/jpeg");
    if (job && job.kind && blob.size > CHUNK_ABOVE) {   // step 563: a tunnel allows about 100 MB per request: big files go in parts
      const parts = Math.ceil(blob.size / CHUNK_SIZE);
      let upload = "";
      for (let i = 0; i < parts; i++) {
        const q = `${path}&part=${i}&parts=${parts}` + (upload ? `&upload=${upload}` : "");
        const body = await this._post(q, blob.slice(i * CHUNK_SIZE, (i + 1) * CHUNK_SIZE), type);
        if (i === parts - 1) return body.id;
        upload = body.upload;
      }
    }
    return (await this._post(path, blob, type)).id;
  }

  async _post(path, body, type) {
    const init = { method: "POST", body, headers: { "Content-Type": type } };
    let res;
    if (this._hass.fetchWithAuth) res = await this._hass.fetchWithAuth(path, init);
    else {
      init.headers.Authorization = "Bearer " + this._hass.auth.data.access_token;
      res = await fetch(path, init);
    }
    if (res.status === 413) throw new Error("too_large");
    if (res.status === 415) throw new Error("bad_type");
    if (!res.ok) throw new Error("upload " + res.status);
    return await res.json();
  }

  // ---------- step 558: voice messages. Press and hold: sends on release (slide left to cancel); a short tap keeps recording
  // until the button is pressed again (or the bin cancels it).
  _micDown(e) {
    e.preventDefault();
    if (this._rec && this._rec.locked) { this._recStop(true); return; }
    if (this._rec || !this._open) return;
    try { this._micBtn.setPointerCapture(e.pointerId); } catch (err) { /* not supported */ }
    this._micX = e.clientX;
    this._recStart();
  }

  _micMove(e) {
    if (this._rec && !this._rec.locked && this._micX !== undefined && e.clientX - this._micX < -80) this._recCancel();
  }

  _micUp() {
    const rec = this._rec;
    if (!rec || rec.locked) return;
    rec.up = true;
    if (!rec.started) return;   // still waiting for the microphone: stays recording once it starts
    if (Date.now() - rec.started >= 700) this._recStop(true);
    else this._recLock();
  }

  _recLock() {
    this._rec.locked = true;
    this._micBtn.textContent = "";
    this._micBtn.appendChild(svg(ICONS.send));
    this._micBtn.title = this.t.recSend;
    this._micBtn.setAttribute("aria-label", this.t.recSend);
  }

  async _recStart() {
    if (!window.MediaRecorder || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { this._toast(this.t.micNone); return; }
    const rec = (this._rec = { conv: this._open, up: false, locked: false, started: 0, chunks: [], send: false, mr: null, stream: null, timer: 0, page: this });
    this._toggleSend();
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch (err) { if (this._rec === rec) this._recEnd(rec); this._toast(this.t.micDenied); return; }
    if (this._rec !== rec) { stream.getTracks().forEach((t) => t.stop()); return; }   // cancelled while asking
    rec.stream = stream;
    const mime = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"].find((m) => MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(m)) || "";
    try { rec.mr = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined); }
    catch (err) { this._recEnd(rec); this._toast(this.t.micNone); return; }
    rec.mr.ondataavailable = (ev) => { if (ev.data && ev.data.size) rec.chunks.push(ev.data); };
    rec.mr.onstop = () => rec.page._recDone(rec);
    rec.mr.start(500);
    rec.started = Date.now();
    this._recShow();
    rec.timer = setInterval(() => {
      const s = (Date.now() - rec.started) / 1000;
      if (this._recTime) this._recTime.textContent = this._clock(s);
      if (s >= 1800) this._recLimit(rec);   // half an hour at most
    }, 250);
    if (rec.up) this._recLock();   // released while the microphone was starting: counts as a tap
  }

  _recStop(send) {
    const rec = this._rec;
    if (!rec || rec.stopping) return;
    rec.stopping = true;
    rec.send = !!send;
    if (rec.mr && rec.mr.state !== "inactive") {
      rec.mr.stop();
      if (!send) this._recEnd(rec);   // cancelled: the composer is back at once
    } else if (send && rec.full) {
      if (rec.held) this._recDone(rec);   // otherwise the recorder's last part is still coming: onstop sends it
    } else this._recEnd(rec);
  }

  _recShow() {
    this._pill.hidden = true;
    this._recBar.hidden = false;
    this._micBtn.classList.add("live");
    this._recWord();
  }

  _recWord() {   // the red dot and "Recording" only while the microphone is on
    const held = !!(this._rec && this._rec.full);
    this._recBar.classList.toggle("held", held);
    this._recName.textContent = held ? this.t.recReady : this.t.recording;
  }

  _recLimit(rec) {   // the longest recording, or one the person was taken from: the microphone goes off, the recording waits for Send or the bin, never sent by itself
    if (this._rec !== rec || rec.stopping || rec.full) return;
    rec.full = (Date.now() - rec.started) / 1000;
    clearInterval(rec.timer);
    if (!rec.locked) this._recLock();
    this._recWord();
    if (rec.mr.state !== "inactive") rec.mr.stop();
    rec.stream.getTracks().forEach((t) => t.stop());
  }

  _recHold() {   // the page is hidden or closing: what was said stays, waiting like a recording that reached the limit
    const rec = this._rec;
    if (!rec || rec.stopping || rec.full) return;
    if (!rec.started || Date.now() - rec.started < 700) this._recCancel();   // nothing was recorded yet, or only a touch
    else this._recLimit(rec);
  }

  _recPark() {   // the chat is left: held as above, and shown again when that chat is opened
    this._recHold();
    const rec = this._rec;
    if (!rec || rec.stopping) return;
    KEPT_RECS.set(this._me + " " + rec.conv, rec);
    this._rec = null;
    this._recIdle();
  }

  _recRestore(conv) {
    const key = this._me + " " + conv, rec = KEPT_RECS.get(key);
    if (!rec || this._rec) return;
    KEPT_RECS.delete(key);
    rec.page = this;
    this._rec = rec;
    this._recShow();
    this._recLock();
    this._recTime.textContent = this._clock(rec.full);
  }

  _recCancel() { this._recStop(false); }

  _recEnd(rec) {   // microphone off, the composer back to normal
    clearInterval(rec.timer);
    if (rec.stream) rec.stream.getTracks().forEach((t) => t.stop());
    if (this._rec === rec) this._rec = null;
    this._recIdle();
  }

  _recIdle() {   // the composer without a recording
    if (this._pill) this._pill.hidden = false;
    if (this._recBar) this._recBar.hidden = true;
    if (this._recTime) this._recTime.textContent = "0:00";
    if (this._micBtn) {
      this._micBtn.classList.remove("live");
      this._micBtn.textContent = "";
      this._micBtn.appendChild(svg(ICONS.mic));
      this._micBtn.title = this.t.voiceMsg;
      this._micBtn.setAttribute("aria-label", this.t.voiceMsg);
    }
    this._toggleSend();
  }

  _recDone(rec) {
    if (!rec.stopping) {   // stopped at the limit, on leaving, or by the browser itself (it took the microphone): kept until the person presses
      this._recLimit(rec);
      rec.held = true;
      return;
    }
    const secs = rec.full || (Date.now() - rec.started) / 1000;
    const blob = new Blob(rec.chunks, { type: (rec.mr && rec.mr.mimeType) || "audio/webm" });
    this._recEnd(rec);
    if (!rec.send || secs < 0.7 || !blob.size) return;   // cancelled, or only a touch
    this._sendMedia(rec.conv, blob, "voice", { secs });
  }

  _clock(secs) {
    const n = Math.max(0, Math.round(secs || 0));
    return Math.floor(n / 60) + ":" + String(n % 60).padStart(2, "0");
  }

  // a voice message, video or file: checked against the size limits, then sent like a photo
  async _sendMedia(conv, blob, kind, extra) {
    if (!blob || !conv) return;
    const limit = kind === "voice" ? 25 * 1024 * 1024 : 200 * 1024 * 1024;
    if (blob.size > limit) { this._toast(kind === "voice" ? this.t.tooBigVoice : this.t.tooBigFile); return; }
    const name = (extra && extra.name) || "";
    const secs = (extra && extra.secs) || 0;
    await this._deliver({ conv, text: "", blob, kind, name, secs,
      localAttach: { kind, url: URL.createObjectURL(blob), name, size: blob.size, secs } });
  }

  _attachLabel(kind, name) {
    if (kind === "voice") return "\u{1F3A4} " + this.t.voiceMsg;
    if (kind === "video") return "\u{1F3AC} " + this.t.attachVideo;
    return "\u{1F4C4} " + (name || this.t.attachFile);
  }

  _size(n) {
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return Math.round(n / 1024) + " KB";
    return (n / 1048576).toFixed(n < 10485760 ? 1 : 0) + " MB";
  }

  _voiceBubble(m, a) {
    const box = el("div", "voice");
    const btn = iconBtn(ICONS.play, this.t.play, "voiceplay");
    const seek = el("input", "voiceseek");
    seek.type = "range";
    seek.min = "0";
    seek.max = "1000";
    seek.step = "1";
    seek.value = "0";
    seek.setAttribute("aria-label", this.t.seek);
    const time = el("span", "voicetime", this._clock(a.secs));
    this._audios = this._audios || new Map();
    const key = a.id || a.url;
    const length = (au) => (au && isFinite(au.duration) && au.duration > 0 ? au.duration : a.secs || 0);
    const icon = (playing) => {
      btn.textContent = "";
      btn.appendChild(svg(playing ? ICONS.pause : ICONS.play));
      btn.title = playing ? this.t.pause : this.t.play;
      btn.setAttribute("aria-label", btn.title);
    };
    const show = (au) => {
      const d = length(au);
      seek.value = d ? String(Math.min(1000, Math.round((au.currentTime / d) * 1000))) : "0";
      time.textContent = this._clock(au.paused && au.currentTime === 0 ? d : au.currentTime);
      icon(!au.paused);
    };
    const bind = (au) => {   // the page redraws its messages: the same sound goes on with the new buttons
      au.ontimeupdate = () => show(au);
      au.onplay = () => show(au);
      au.onpause = () => show(au);
      au.onended = () => { au.currentTime = 0; show(au); };
      au.onerror = () => { icon(false); this._toast(this.t.playFail); };
      show(au);
    };
    const get = async () => {
      let au = this._audios.get(key);
      if (!au) {
        const url = a.url || (await this._signedUrl(a.id));
        if (!url) throw new Error("no sound");
        au = new Audio(url);
        au.preload = "metadata";
        this._audios.set(key, au);
        bind(au);
      }
      return au;
    };
    const have = this._audios.get(key);
    if (have) bind(have);
    btn.addEventListener("click", async () => {
      const au = await get();
      bind(au);
      if (!au.paused) { au.pause(); return; }
      if (this._voiceNow && this._voiceNow !== au) this._voiceNow.pause();   // one voice message at a time
      this._voiceNow = au;
      await au.play();
    });
    seek.addEventListener("input", async () => {
      const au = await get();
      bind(au);
      const d = length(au);
      if (d) au.currentTime = (Number(seek.value) / 1000) * d;
      time.textContent = this._clock(au.currentTime);
    });
    box.appendChild(btn);
    box.appendChild(seek);
    box.appendChild(time);
    return box;
  }

  _videoBubble(m, a) {
    this._vids = this._vids || new Map();
    const key = a.id || a.url;
    let box = this._vids.get(key);
    if (box) return box;
    // step 563: own controls in the chat look: play/pause, progress, time left, full screen (not the browser's bar)
    box = el("div", "vidbox");
    const v = el("video", "vid");
    v.preload = "metadata";
    v.setAttribute("playsinline", "");
    if (a.url) v.src = a.url;
    else this._signedUrl(a.id).then((url) => { if (url) v.src = url; });
    v.addEventListener("loadedmetadata", () => { if (this._msgsBox && this._stickBottom) this._msgsBox.scrollTop = this._msgsBox.scrollHeight; });
    const bar = el("div", "vidbar");
    const play = iconBtn(ICONS.play, this.t.play, "vidplay");
    const seek = el("input", "vidseek");
    seek.type = "range";
    seek.min = "0";
    seek.max = "1000";
    seek.value = "0";
    seek.setAttribute("aria-label", this.t.seek);
    const time = el("span", "vidtime", this._clock(a.secs));
    const full = iconBtn(ICONS.fullscreen, this.t.fullscreen, "vidfull");
    const len = () => (isFinite(v.duration) && v.duration > 0 ? v.duration : 0);
    const toggle = () => { if (v.paused) v.play().catch(() => this._toast(this.t.playFail)); else v.pause(); };
    const icon = () => {
      play.textContent = "";
      play.appendChild(svg(v.paused ? ICONS.play : ICONS.pause));
      play.title = v.paused ? this.t.play : this.t.pause;
      play.setAttribute("aria-label", play.title);
      box.classList.toggle("playing", !v.paused);
    };
    play.addEventListener("click", toggle);
    v.addEventListener("click", toggle);
    v.addEventListener("play", icon);
    v.addEventListener("pause", icon);
    v.addEventListener("ended", icon);
    v.addEventListener("timeupdate", () => {
      if (len()) seek.value = String(Math.round((v.currentTime / len()) * 1000));
      time.textContent = this._clock(v.paused && !v.currentTime ? len() : v.currentTime);
    });
    v.addEventListener("loadedmetadata", () => { if (!v.currentTime) time.textContent = this._clock(len()); });
    seek.addEventListener("input", () => { if (len()) v.currentTime = (Number(seek.value) / 1000) * len(); });
    full.addEventListener("click", () => {
      const f = v.requestFullscreen || v.webkitRequestFullscreen;
      if (f) f.call(v);
      else if (v.webkitEnterFullscreen) v.webkitEnterFullscreen();   // iPhone
    });
    bar.appendChild(play);
    bar.appendChild(seek);
    bar.appendChild(time);
    bar.appendChild(full);
    box.appendChild(v);
    box.appendChild(bar);
    this._vids.set(key, box);
    return box;
  }

  _fileBubble(m, a) {
    const box = el("div", "filebox");
    const ic = el("span", "fileicon");
    ic.appendChild(svg(ICONS.file));
    const info = el("div", "fileinfo");
    info.appendChild(el("div", "filename", a.name || this.t.attachFile));
    info.appendChild(el("div", "filesize", this._size(a.size || 0)));
    const dl = el("a", "filedl");
    dl.title = this.t.download;
    dl.setAttribute("aria-label", this.t.download);
    dl.download = a.name || "file";
    dl.appendChild(svg(ICONS.download));
    if (a.url) dl.href = a.url;
    else this._signedUrl(a.id).then((url) => { if (url) dl.href = url; });
    dl.addEventListener("click", (e) => { if (!dl.getAttribute("href")) e.preventDefault(); });
    box.appendChild(ic);
    box.appendChild(info);
    box.appendChild(dl);
    return box;
  }

  async _nudge() {
    if (!this._open) return;
    try {
      await this._hass.callWS({ type: "household_chat/nudge", conv: this._open });
      window.jhHaptic && window.jhHaptic("success");   // jh-haptic
      this._shake();
    } catch (err) {
      this._toast(err && err.code === "too_soon" ? this.t.tooSoon : String((err && err.message) || err));
    }
  }

  _nudged(convId) {
    // jh-r22-motion (step 164, review round 22 #8): the buzz goes through the shared haptics rule (this login's haptics switch,
    // touch screens only, never with prefers-reduced-motion), not straight to navigator.vibrate
    try { if (window.jhHaptic) window.jhHaptic("warning", this._app); } catch (e) { /* no haptics */ }
    if (this._open === convId || !this._open) this._shake();
  }

  _shake() {
    if (!this._app) return;
    this._app.classList.remove("shake");
    void this._app.offsetWidth;
    this._app.classList.add("shake");
    setTimeout(() => this._app && this._app.classList.remove("shake"), 1500);
  }

  // ---------- small menus and questions
  _menu(items, x, y) {
    const old = this._conv.querySelector(".menu");
    if (old) old.remove();
    const m = el("div", "menu");
    m.style.left = Math.max(8, x) + "px";
    m.style.top = y + "px";
    for (const item of items) {
      if (item instanceof HTMLElement) { m.appendChild(item); continue; }
      const [label, fn] = item;
      const b = el("button", "", label);
      b.type = "button";
      b.addEventListener("click", () => { m.remove(); Promise.resolve(fn()).catch((err) => this._toast(String((err && err.message) || err))); });
      m.appendChild(b);
    }
    this._conv.appendChild(m);
    // step 560: a menu opened near the bottom or right edge stays fully inside the chat (its last entries were cut off)
    const hostW = this._conv.clientWidth, hostH = this._conv.clientHeight;
    m.style.maxHeight = Math.max(120, hostH - 16) + "px";
    m.style.overflowY = "auto";
    if (m.offsetLeft + m.offsetWidth > hostW - 8) m.style.left = Math.max(8, hostW - 8 - m.offsetWidth) + "px";
    if (m.offsetTop + m.offsetHeight > hostH - 8) m.style.top = Math.max(8, hostH - 8 - m.offsetHeight) + "px";
    const away = (e) => { if (!e.composedPath().includes(m)) { m.remove(); document.removeEventListener("click", away, true); } };
    setTimeout(() => document.addEventListener("click", away, true), 0);
  }

  _confirm(text, fn) {
    window.jhHaptic && window.jhHaptic("warning");   // jh-haptic: a destructive confirmation
    const d = el("div", "dialog");
    const box = el("div", "box");
    box.appendChild(el("div", "", text));
    const btns = el("div", "btns");
    const no = el("button", "", this.t.cancel);
    const yes = el("button", "", this.t.ok);
    no.type = yes.type = "button";
    no.addEventListener("click", () => d.remove());
    yes.addEventListener("click", () => { d.remove(); Promise.resolve(fn()).catch((err) => this._toast(String((err && err.message) || err))); });
    btns.appendChild(no);
    btns.appendChild(yes);
    box.appendChild(btns);
    d.appendChild(box);
    this._conv.appendChild(d);
  }
}

/* jh-calls-559 (step 559) BEGIN: one-to-one voice and video calls in a direct chat (not the group, not the chat with JARVIS).
 * The sound and picture go straight from one browser to the other (RTCPeerConnection). The household_chat/call_* commands
 * only pass the set-up messages to the other person and keep who rings whom; the network (ICE) servers come from
 * household_chat/call_config, never from this file. this._call is the one call of this page:
 *   state   starting (asking for the microphone) > ringing (I call) | incoming (I am called) > connecting > active | error
 * Both sides always agree on one sound and one picture line, so the camera can go on and off (and switch on a phone) by
 * replacing the track, with no new set-up. Everything is released when the call ends, when the page closes or leaves, and
 * when the connection is lost. */
Object.assign(T.en, {
  callVoice: "Voice call", callVideo: "Video call", callCalling: "Calling…", callRinging: "Ringing…",
  callInVoice: "Incoming voice call", callInVideo: "Incoming video call", callConnecting: "Connecting…",
  callWeak: "Connection lost. Trying again…", callAnswerVoice: "Answer with voice", callAnswerVideo: "Answer with video",
  callVoiceShort: "Voice", callVideoShort: "Video", callDecline: "Decline", callCancel: "Cancel", callHangUp: "Hang up",
  callMute: "Mute", callUnmute: "Unmute", callCam: "Camera", callCamOn: "Turn the camera on", callCamOff: "Turn the camera off",
  callFlip: "Switch", callFlipLong: "Switch camera", callClose: "Close",
  callBusy: (n) => `${n} is in another call.`, callNoAnswer: "No answer.", callDeclined: "The call was declined.",
  callLost: "The call was lost.", callGone: "That call is over.", callNoConnect: "The call could not connect.",
  callNoMedia: "Calls need a secure (https) page and a browser that can use the microphone.",
  callNoMic: "The microphone is blocked. Allow the microphone for this page in the browser or app settings, then call again.",
  callNoCam: "The camera is blocked or missing. The call goes on with voice only.",
  callMissedVoice: "Missed voice call", callMissedVideo: "Missed video call",
});
Object.assign(T.nl, {   // the call words in Dutch (step 563)
  callVoice: "Spraakoproep", callVideo: "Video-oproep", callCalling: "Bellen…", callRinging: "Het gaat over…",
  callInVoice: "Inkomende spraakoproep", callInVideo: "Inkomende video-oproep", callConnecting: "Verbinden…",
  callWeak: "Verbinding verbroken. Opnieuw proberen…", callAnswerVoice: "Opnemen met spraak", callAnswerVideo: "Opnemen met video",
  callVoiceShort: "Spraak", callVideoShort: "Video", callDecline: "Weigeren", callCancel: "Annuleren", callHangUp: "Ophangen",
  callMute: "Dempen", callUnmute: "Dempen opheffen", callCam: "Camera", callCamOn: "Camera aanzetten", callCamOff: "Camera uitzetten",
  callFlip: "Wisselen", callFlipLong: "Camera wisselen", callClose: "Sluiten",
  callBusy: (n) => `${n} is in een ander gesprek.`, callNoAnswer: "Geen antwoord.", callDeclined: "De oproep is geweigerd.",
  callLost: "De oproep is verbroken.", callGone: "Die oproep is afgelopen.", callNoConnect: "De oproep kon niet verbinden.",
  callNoMedia: "Oproepen hebben een beveiligde (https) pagina nodig en een browser die de microfoon kan gebruiken.",
  callNoMic: "De microfoon is geblokkeerd. Sta de microfoon toe voor deze pagina in de instellingen van de browser of app en bel opnieuw.",
  callNoCam: "De camera is geblokkeerd of ontbreekt. Het gesprek gaat verder met alleen spraak.",
  callMissedVoice: "Gemiste spraakoproep", callMissedVideo: "Gemiste video-oproep",
});
const CALL_POSTER = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
const CALL_ICONS = {
  phone: "M6.62,10.79C8.06,13.62 10.38,15.94 13.21,17.38L15.41,15.18C15.69,14.9 16.08,14.82 16.43,14.93C17.55,15.3 18.75,15.5 20,15.5A1,1 0 0,1 21,16.5V20A1,1 0 0,1 20,21A17,17 0 0,1 3,4A1,1 0 0,1 4,3H7.5A1,1 0 0,1 8.5,4C8.5,5.25 8.7,6.45 9.07,7.57C9.18,7.92 9.1,8.31 8.82,8.59L6.62,10.79Z",
  hangup: "M12,9C10.4,9 8.85,9.25 7.4,9.72V12.82C7.4,13.22 7.17,13.56 6.84,13.72C5.86,14.21 4.97,14.84 4.17,15.57C4,15.75 3.75,15.86 3.5,15.86C3.2,15.86 2.95,15.74 2.77,15.56L0.29,13.08C0.11,12.9 0,12.65 0,12.38C0,12.1 0.11,11.85 0.29,11.67C3.34,8.77 7.46,7 12,7C16.54,7 20.66,8.77 23.71,11.67C23.89,11.85 24,12.1 24,12.38C24,12.65 23.89,12.9 23.71,13.08L21.23,15.56C21.05,15.74 20.8,15.86 20.5,15.86C20.25,15.86 20,15.75 19.82,15.57C19.03,14.84 18.14,14.21 17.16,13.72C16.83,13.56 16.6,13.22 16.6,12.82V9.72C15.15,9.25 13.6,9 12,9Z",
  video: "M17,10.5V7A1,1 0 0,0 16,6H4A1,1 0 0,0 3,7V17A1,1 0 0,0 4,18H16A1,1 0 0,0 17,17V13.5L21,17.5V6.5L17,10.5Z",
  videoOff: "M3.27,2L2,3.27L4.73,6H4A1,1 0 0,0 3,7V17A1,1 0 0,0 4,18H16C16.2,18 16.39,17.92 16.54,17.82L19.73,21L21,19.73M21,6.5L17,10.5V7A1,1 0 0,0 16,6H9.82L21,17.18V6.5Z",
  mic: "M12,2A3,3 0 0,1 15,5V11A3,3 0 0,1 12,14A3,3 0 0,1 9,11V5A3,3 0 0,1 12,2M19,11C19,14.53 16.39,17.44 13,17.93V21H11V17.93C7.61,17.44 5,14.53 5,11H7A5,5 0 0,0 12,16A5,5 0 0,0 17,11H19Z",
  micOff: "M19,11C19,12.19 18.66,13.3 18.1,14.28L16.87,13.05C17.14,12.43 17.3,11.74 17.3,11H19M15,11.16L9,5.18V5A3,3 0 0,1 12,2A3,3 0 0,1 15,5V11L15,11.16M4.27,3L21,19.73L19.73,21L15.54,16.81C14.77,17.27 13.91,17.58 13,17.72V21H11V17.72C7.72,17.23 5,14.41 5,11H6.7C6.7,14 9.24,16.1 12,16.1C12.81,16.1 13.6,15.91 14.31,15.58L12.65,13.92L12,14A3,3 0 0,1 9,11V10.28L3,4.27L4.27,3Z",
  flip: "M20,4H16.83L15,2H9L7.17,4H4A2,2 0 0,0 2,6V18A2,2 0 0,0 4,20H20A2,2 0 0,0 22,18V6A2,2 0 0,0 20,4M15,15.5V13H9V15.5L5.5,12L9,8.5V11H15V8.5L18.5,12L15,15.5Z",
};
const CALL_STYLE = `
.call { position:fixed; inset:0; z-index:20; display:flex; flex-direction:column; align-items:center; gap:14px; overflow:hidden;
  padding:calc(24px + var(--safe-area-inset-top, 0px)) 16px calc(24px + var(--safe-area-inset-bottom, 0px)); text-align:center;
  background:var(--card-background-color); color:var(--primary-text-color); }
.call.video { background:#000; color:#fff; }
.call-remote { position:absolute; inset:0; width:100%; height:100%; object-fit:cover; background:#000; opacity:0; pointer-events:none; }
.call.video .call-remote { opacity:1; }
.call.video .call-top, .call.video .call-btns { transition:opacity .25s; }
.call.video.hud-off .call-top, .call.video.hud-off .call-btns { opacity:0; pointer-events:none; }   /* tap the picture: name and buttons hide, like WhatsApp */
.call.video.swap .call-self { inset:0; right:auto; top:0; width:100%; height:100%; aspect-ratio:auto; border-radius:0; z-index:0; }
.call.video.swap .call-remote { inset:auto; right:12px; top:calc(12px + var(--safe-area-inset-top, 0px)); width:clamp(84px, 24vw, 180px); height:auto; aspect-ratio:3/4;
  z-index:2; border-radius:12px; pointer-events:auto; box-shadow:0 2px 10px rgba(0,0,0,.45); }
.call.video .call-self { cursor:pointer; }
.call-top, .call-mid, .call-btns { position:relative; z-index:1; width:100%; max-width:520px; }
.call.cam .call-top { padding:0 clamp(96px, 26vw, 196px); }
.call-name { font-size:24px; font-weight:500; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.call-status { font-size:15px; margin-top:6px; min-height:20px; color:var(--secondary-text-color); font-variant-numeric:tabular-nums; }
.call.video .call-status, .call.video .call-msg { color:#fff; }
.call.video .call-top, .call.video .call-msg, .call.video .call-btn { text-shadow:0 1px 3px rgba(0,0,0,.9); }
.call-mid { flex:1; min-height:0; display:flex; flex-direction:column; align-items:center; justify-content:center; gap:16px; }
.call .avatar { width:132px; height:132px; font-size:52px; }
.call-msg { font-size:15px; line-height:21px; max-width:420px; overflow-wrap:anywhere; }
.call-self { position:absolute; z-index:2; right:12px; top:calc(12px + var(--safe-area-inset-top, 0px)); width:clamp(84px, 24vw, 180px);
  aspect-ratio:3/4; object-fit:cover; border-radius:12px; background:#000; box-shadow:0 2px 10px rgba(0,0,0,.45); }
.call-self.mirror { transform:scaleX(-1); }
.call-btns { display:flex; justify-content:center; gap:18px; flex-wrap:wrap; }
.call-btn { display:flex; flex-direction:column; align-items:center; gap:6px; min-width:64px; padding:0; border:none; background:none;
  color:inherit; font:inherit; font-size:12.5px; cursor:pointer; }
.call-btn .round { width:60px; height:60px; border-radius:50%; display:flex; align-items:center; justify-content:center;
  background:rgba(127,127,127,.25); }
.call-btn svg { width:28px; height:28px; fill:currentColor; }
.call-btn.go .round { background:var(--accent); color:#fff; }
.call-btn.stop .round { background:var(--error-color, #db4437); color:#fff; }
.call-btn.off .round { background:var(--primary-text-color); color:var(--card-background-color); }
.call.video .call-btn .round { background:rgba(255,255,255,.28); }
.call.video .call-btn.go .round { background:var(--accent); }
.call.video .call-btn.stop .round { background:var(--error-color, #db4437); }
.call.video .call-btn.off .round { background:#fff; color:#000; }
.call-btn:focus-visible { outline:none; }
.call-btn:focus-visible .round { outline:3px solid var(--accent); outline-offset:2px; }
@media (max-height:480px) {   /* a phone held sideways */
  .call { padding-top:calc(10px + var(--safe-area-inset-top, 0px)); padding-bottom:calc(10px + var(--safe-area-inset-bottom, 0px)); gap:6px; }
  .call .avatar { width:64px; height:64px; font-size:26px; }
  .call-btn .round { width:48px; height:48px; }
  .call-name { font-size:19px; }
}
`;
const callCoarse = () => { try { return !!(window.matchMedia && window.matchMedia("(pointer: coarse)").matches); } catch (e) { return false; } };
const callClock = (ms) => {
  const s = Math.max(0, Math.floor(ms / 1000)), two = (n) => String(n).padStart(2, "0");
  return (s >= 3600 ? Math.floor(s / 3600) + ":" + two(Math.floor(s / 60) % 60) : two(Math.floor(s / 60))) + ":" + two(s % 60);
};
Object.assign(HouseholdChatPanel.prototype, {
  _ct(key) { const v = this.t[key]; return v === undefined ? T.en[key] : v; },   // a language without the call words: English

  // ---------- in the chat: the two header buttons and the line a call leaves
  _callButtons(h, conv) {
    const other = conv.kind === "direct" && this._people.get(conv.with);
    if (!other || other.can_call === false) return;   // a text-only login (a helper that never opens the page) cannot take a call
    for (const video of [true, false]) {   // step 562: video first, then the phone (as in WhatsApp)
      const b = iconBtn(video ? CALL_ICONS.video : CALL_ICONS.phone, this._ct(video ? "callVideo" : "callVoice"), "callbtn");
      b.addEventListener("click", () => this._callStart(conv, video));
      h.appendChild(b);
    }
  },

  _callLine(m) {
    const missed = /missed|gemist|manqu/i.test(m.text || "");   // step 562: a missed call reads red, as in WhatsApp
    let text = m.text || "";
    const mm = /^Missed (voice|video) call$/.exec(text);   // the server writes English; the page says it in the reader's language
    const dm = /^(Voice|Video) call, (.+)$/.exec(text);
    if (mm) text = this._ct(mm[1] === "video" ? "callMissedVideo" : "callMissedVoice");
    else if (dm) text = this._ct(dm[1] === "Video" ? "callVideo" : "callVoice") + ", " + dm[2];
    return el("div", "event callline" + (missed ? " missed" : ""), "\u{1F4DE} " + (text || this._ct("callVoice")));
  },

  // ---------- the call screen
  _callOpen(call) {
    this._callClose();
    this._build();
    if (!this._callCss || !this._callCss.isConnected) {
      this._callCss = el("style");
      this._callCss.textContent = CALL_STYLE;
      this.shadowRoot.appendChild(this._callCss);
    }
    const box = call.box = el("div", "call");
    box.addEventListener("click", (ev) => {   // any tap also restarts a stalled picture
      this._callPlay(call);
      if (!box.classList.contains("video")) return;
      if (ev.target.closest && ev.target.closest(".call-self, .call-remote")) {
        if (ev.target.closest(".call-self") && call.camOn && !box.classList.contains("swap")) call.swap = true;   // the small picture: make it the big one
        else if (box.classList.contains("swap") && ev.target.closest(".call-remote")) call.swap = false;
        else this._callHud(call, box.classList.contains("hud-off"));
        this._callRender();
      } else if (!(ev.target.closest && ev.target.closest(".call-btn"))) this._callHud(call, box.classList.contains("hud-off"));
      else this._callHud(call, true);
    });
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-modal", "true");
    const video = (cls) => {
      const v = el("video", cls);
      v.autoplay = true;
      v.playsInline = true;
      v.setAttribute("playsinline", "");
      v.poster = CALL_POSTER;   // a clear picture, so a phone's web view never draws its grey play button
      return v;
    };
    call.remoteEl = video("call-remote");
    call.remoteEl.muted = true;   // the picture is silent (a muted player may always start); the sound has its own player
    call.audioEl = el("audio");
    call.audioEl.autoplay = true;
    call.audioEl.hidden = true;
    call.selfEl = video("call-self");
    call.selfEl.muted = true;   // never my own voice back to me
    call.selfEl.hidden = true;
    const top = el("div", "call-top");
    top.appendChild(el("div", "call-name", this._name(call.peer)));
    call.statusEl = el("div", "call-status");
    call.statusEl.setAttribute("aria-live", "polite");
    top.appendChild(call.statusEl);
    const mid = el("div", "call-mid");
    call.faceEl = this._face({ kind: "direct", with: call.peer });
    call.msgEl = el("div", "call-msg");
    mid.appendChild(call.faceEl);
    mid.appendChild(call.msgEl);
    call.btnsEl = el("div", "call-btns");
    for (const part of [call.remoteEl, call.audioEl, top, mid, call.selfEl, call.btnsEl]) box.appendChild(part);
    call.onHide = () => this._callHangUp();
    window.addEventListener("pagehide", call.onHide);
    this._call = call;
    this.shadowRoot.appendChild(box);
    this._callRender();
  },

  _callBtn(icon, text, cls, fn, title) {
    const b = el("button", "call-btn" + (cls ? " " + cls : ""));
    b.type = "button";
    b.title = title || text;
    b.setAttribute("aria-label", title || text);
    const round = el("span", "round");
    round.appendChild(svg(icon));
    b.appendChild(round);
    b.appendChild(el("span", "", text));
    b.addEventListener("click", fn);
    return b;
  },

  _callRender() {
    const call = this._call;
    if (!call || !call.box) return;
    const s = call.state, active = s === "active";
    const far = active && !!call.peerVideo && !call.farMuted;   // the other person's camera is on and sending: their picture fills the screen
    const mine = !!call.camOn && s !== "error";
    call.box.classList.toggle("video", far);
    call.box.classList.toggle("cam", mine);
    call.box.classList.toggle("swap", far && mine && !!call.swap);
    if (far && !call.wasFar) this._callHud(call, true);
    if (!far) { clearTimeout(call.hudTimer); call.box.classList.remove("hud-off"); }
    call.wasFar = far;
    call.faceEl.hidden = far;
    call.selfEl.hidden = !mine;
    call.selfEl.classList.toggle("mirror", call.facing !== "environment");
    call.msgEl.textContent = (s === "error" ? call.error : call.note) || "";
    call.msgEl.hidden = !call.msgEl.textContent;
    call.statusEl.textContent = s === "starting" ? this._ct("callCalling") : s === "ringing" ? this._ct("callRinging")
      : s === "incoming" ? this._ct(call.video ? "callInVideo" : "callInVoice") : s === "connecting" ? this._ct("callConnecting")
      : active ? (call.weak ? this._ct("callWeak") : callClock(Date.now() - call.began)) : "";
    const btns = call.btnsEl;
    btns.textContent = "";
    if (s === "error") {
      btns.appendChild(this._callBtn(ICONS.check, this._ct("callClose"), "", () => this._callClose()));
    } else if (s === "incoming") {
      btns.appendChild(this._callBtn(CALL_ICONS.hangup, this._ct("callDecline"), "stop", () => this._callHangUp()));
      btns.appendChild(this._callBtn(CALL_ICONS.phone, this._ct("callVoiceShort"), "go", () => this._callAccept(false), this._ct("callAnswerVoice")));
      btns.appendChild(this._callBtn(CALL_ICONS.video, this._ct("callVideoShort"), "go", () => this._callAccept(true), this._ct("callAnswerVideo")));
    } else if (active) {
      const mute = this._callBtn(call.micOn ? CALL_ICONS.mic : CALL_ICONS.micOff, this._ct("callMute"), call.micOn ? "" : "off",
        () => this._callMute(), this._ct(call.micOn ? "callMute" : "callUnmute"));
      mute.setAttribute("aria-pressed", String(!call.micOn));
      const cam = this._callBtn(call.camOn ? CALL_ICONS.video : CALL_ICONS.videoOff, this._ct("callCam"), call.camOn ? "" : "off",
        () => this._callCam(false), this._ct(call.camOn ? "callCamOff" : "callCamOn"));
      cam.setAttribute("aria-pressed", String(!!call.camOn));
      btns.appendChild(mute);
      btns.appendChild(cam);
      if (call.camOn && callCoarse()) btns.appendChild(this._callBtn(CALL_ICONS.flip, this._ct("callFlip"), "", () => this._callCam(true), this._ct("callFlipLong")));
      btns.appendChild(this._callBtn(CALL_ICONS.hangup, this._ct("callHangUp"), "stop", () => this._callHangUp()));
    } else {
      btns.appendChild(this._callBtn(CALL_ICONS.hangup, this._ct(s === "connecting" ? "callHangUp" : "callCancel"), "stop", () => this._callHangUp()));
    }
  },

  // ---------- sound while it rings (no sound file: two tones made here)
  _callTone(kind) {
    const old = this._callSound;
    this._callSound = null;
    if (old) { clearInterval(old.timer); try { old.ctx.close(); } catch (e) { /* closed */ } }
    if (!kind) return;
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      const ctx = new AC(), gain = ctx.createGain(), osc = ctx.createOscillator();
      const ring = kind === "ring", level = ring ? 0.2 : 0.06;
      gain.gain.value = 0;
      osc.frequency.value = ring ? 660 : 425;
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      const beep = () => {
        const t = ctx.currentTime;
        for (const [a, b] of ring ? [[0, 0.35], [0.5, 0.85]] : [[0, 1]]) { gain.gain.setValueAtTime(level, t + a); gain.gain.setValueAtTime(0, t + b); }
        if (ring && window.jhHaptic) window.jhHaptic("heavy");
      };
      beep();
      this._callSound = { ctx, timer: setInterval(beep, ring ? 2500 : 4000) };
    } catch (e) { /* no sound here: the screen still shows the call */ }
  },

  // ---------- release: tracks, connection, timers. Called for every way a call ends
  _callRelease(call) {
    this._callTone(null);
    clearInterval(call.clock);
    clearInterval(call.picTimer);
    clearTimeout(call.hudTimer);
    clearTimeout(call.linkTimer);
    clearTimeout(call.lostTimer);
    if (call.onHide) window.removeEventListener("pagehide", call.onHide);
    call.onHide = null;
    if (call.pc) {
      call.pc.onicecandidate = call.pc.ontrack = call.pc.onconnectionstatechange = null;
      try { call.pc.close(); } catch (e) { /* closed */ }
      call.pc = null;
    }
    for (const stream of [call.local, call.remote]) {
      if (stream) for (const track of stream.getTracks()) { try { track.stop(); } catch (e) { /* stopped */ } }
    }
    call.local = call.remote = null;
    call.camOn = false;
    for (const v of [call.remoteEl, call.audioEl, call.selfEl]) { if (v) { try { v.srcObject = null; } catch (e) { /* gone */ } } }
  },

  _callClose() {
    const call = this._call;
    if (!call) return;
    this._call = null;
    this._callRelease(call);
    if (call.box) call.box.remove();
  },

  _callFail(call, text) {   // the call is over, and the screen says why until Close
    this._callRelease(call);
    if (this._call !== call) return;
    call.state = "error";
    call.error = text;
    this._callRender();
  },

  _callHangUp(text) {   // I end it (hang up, cancel, decline), or it failed here: the other side is told
    const call = this._call;
    if (!call) return;
    if (call.id && call.state !== "error") this._hass.callWS({ type: "household_chat/call_end", call: call.id }).catch(() => {});
    if (text) this._callFail(call, text);
    else this._callClose();
  },

  // ---------- microphone and camera
  async _callMedia(call, video) {
    if (!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.RTCPeerConnection)) {
      this._callFail(call, this._ct("callNoMedia"));
      return false;
    }
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: video ? { facingMode: "user" } : false });
    } catch (err) {
      if (video) {   // no camera, or the camera refused: the call still works with voice
        try { stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false }); call.note = this._ct("callNoCam"); } catch (e) { stream = null; }
      }
    }
    if (this._call !== call || call.state === "error") {   // ended while the browser asked
      if (stream) for (const track of stream.getTracks()) track.stop();
      return false;
    }
    if (!stream) { this._callFail(call, this._ct("callNoMic")); return false; }
    call.local = stream;
    call.micOn = true;
    call.camOn = stream.getVideoTracks().length > 0;
    call.selfEl.srcObject = stream;
    this._callRender();
    return true;
  },

  _callMute() {
    const call = this._call;
    if (!call || !call.local) return;
    call.micOn = !call.micOn;
    for (const track of call.local.getAudioTracks()) track.enabled = call.micOn;
    this._callRender();
  },

  async _callCam(flip) {   // camera on / off, or (flip) the other camera of a phone
    const call = this._call;
    if (!call || !call.local || call.camBusy) return;
    call.camBusy = true;
    const local = call.local;
    try {
      const old = local.getVideoTracks()[0];
      if (old) { old.stop(); local.removeTrack(old); }   // a phone opens one camera at a time
      if (old && !flip) {
        if (call.videoTx) await call.videoTx.sender.replaceTrack(null);
      } else {
        const facing = flip ? (call.facing === "environment" ? "user" : "environment") : (call.facing || "user");
        const got = await navigator.mediaDevices.getUserMedia({ video: { facingMode: facing } });
        const track = got.getVideoTracks()[0];
        if (this._call !== call || call.local !== local) { track.stop(); return; }
        local.addTrack(track);
        call.facing = facing;
        if (call.videoTx) await call.videoTx.sender.replaceTrack(track);
      }
      call.note = "";
    } catch (e) {
      call.note = this._ct("callNoCam");
    } finally {
      call.camBusy = false;
    }
    if (this._call !== call || call.local !== local) return;
    call.camOn = local.getVideoTracks().length > 0;
    call.selfEl.srcObject = local;
    if (call.state === "active") this._callSignal(call, { kind: "media", video: call.camOn });
    this._callRender();
  },

  // ---------- starting and answering
  async _callStart(conv, video) {
    if (this._call) return;
    const call = { conv: conv.id, peer: conv.with, video: !!video, role: "caller", state: "starting", facing: "user" };
    this._callOpen(call);
    if (!(await this._callMedia(call, video))) return;
    let res = null;
    try {
      call.ice = (await this._hass.callWS({ type: "household_chat/call_config" })).ice_servers;
      res = await this._hass.callWS({ type: "household_chat/call_start", conv: conv.id, video: !!video });
    } catch (err) {
      if (this._call === call) this._callFail(call, err && err.code === "busy" ? this._ct("callBusy")(this._name(conv.with)) : String((err && err.message) || err));
      return;
    }
    if (this._call !== call) {   // cancelled before the server answered
      this._hass.callWS({ type: "household_chat/call_end", call: res.call.id }).catch(() => {});
      return;
    }
    call.id = res.call.id;
    call.state = "ringing";
    this._callTone("back");
    this._callRender();
  },

  _callIncoming(view) {
    if (this._call && this._call.state !== "error") return;   // this page is in a call (the server answers "busy" for the person)
    this._callOpen({ id: view.id, conv: view.conv, peer: view.from, video: !!view.video, role: "callee", state: "incoming", facing: "user" });
    this._callTone("ring");
  },

  async _callAccept(video) {
    const call = this._call;
    if (!call || call.state !== "incoming") return;
    call.state = "connecting";
    this._callTone(null);
    this._callRender();
    if (!(await this._callMedia(call, video))) {
      this._hass.callWS({ type: "household_chat/call_end", call: call.id }).catch(() => {});   // no microphone: declined
      return;
    }
    try {
      call.ice = (await this._hass.callWS({ type: "household_chat/call_config" })).ice_servers;
      if (this._call !== call) return;
      call.peerVideo = call.video;
      this._callPeer(call);   // ready before the caller's offer can arrive
      await this._hass.callWS({ type: "household_chat/call_accept", call: call.id, video: !!call.camOn });
    } catch (err) {
      if (this._call === call) this._callFail(call, err && err.code === "no_call" ? this._ct("callGone") : String((err && err.message) || err));
    }
  },

  async _callResume() {   // the page opened or its connection came back: what does the server know?
    let view = null;
    try {
      const res = await this._hass.callWS({ type: "household_chat/call_state" });
      view = (res && res.call) || null;
    } catch (e) { return; }
    const call = this._call;
    if (call && call.id && call.state !== "error" && (!view || view.id !== call.id)) this._callFail(call, this._ct("callLost"));
    else if (!call && view && view.state === "ringing" && view.to === this._me) this._callIncoming(view);
    const asked = new URLSearchParams(location.search).get("call");   // opened from the phone's call notification
    if (asked && !this._callAsked) {
      this._callAsked = true;
      if (!(view && view.id === asked && view.state === "ringing")) this._toast(this._ct("callGone"));
    }
  },

  // ---------- the connection between the two browsers
  _callSignal(call, data) {
    if (call.id) this._hass.callWS({ type: "household_chat/call_signal", call: call.id, data }).catch(() => {});
  },

  _callHud(call, show) {   // name and buttons over the picture: hide after a few seconds, a tap brings them back
    clearTimeout(call.hudTimer);
    if (call.box) call.box.classList.toggle("hud-off", !show);
    if (show) call.hudTimer = setTimeout(() => { if (call.box && call.box.classList.contains("video")) call.box.classList.add("hud-off"); }, 5000);
  },

  _callRebind(call) {   // hand the player a fresh stream with her current picture track: gets it going when it started black
    const el = call && call.remoteEl;
    if (!el || !call.remote) return;
    const tracks = call.remote.getVideoTracks().filter((t) => t.readyState === "live");
    if (!tracks.length) return;
    call.remoteVideo = new MediaStream(tracks);
    el.srcObject = call.remoteVideo;
    this._callPlay(call);
  },

  _callWatch(call) {   // once a second while the call is on: her picture should show and move; if not, bind it again
    if (this._call !== call || call.state !== "active" || !call.remoteEl) return;
    const el = call.remoteEl, t = el.currentTime;
    if (call.peerVideo && (el.videoWidth === 0 || t === call.lastT)) {
      call.stuck = (call.stuck || 0) + 1;
      if (call.stuck >= 2) { call.stuck = 0; this._callRebind(call); }
    } else call.stuck = 0;
    call.lastT = t;
  },

  _callPlay(call) {   // start the sound and the picture (again): answering or any tap is the user's gesture
    for (const m of [call && call.audioEl, call && call.remoteEl]) {
      if (!m || !m.srcObject) continue;
      const playing = m.play();
      if (playing && playing.catch) playing.catch(() => {});
    }
  },

  _callPeer(call) {
    const pc = call.pc = new RTCPeerConnection({ iceServers: call.ice || [] });
    call.remote = new MediaStream();
    call.remoteAudio = new MediaStream();   // sound only, for the audio player
    call.remoteVideo = new MediaStream();   // picture only, for the muted video player
    call.audioEl.srcObject = call.remoteAudio;
    call.queue = [];
    pc.onicecandidate = (e) => { if (e.candidate) this._callSignal(call, { kind: "candidate", candidate: e.candidate.toJSON() }); };
    pc.ontrack = (e) => {
      if (!call.remote) return;
      if (!call.remote.getTracks().includes(e.track)) call.remote.addTrack(e.track);
      if (e.track.kind === "video") { call.remoteVideo.addTrack(e.track); call.remoteEl.srcObject = call.remoteVideo; }
      else call.remoteAudio.addTrack(e.track);
      this._callPlay(call);
      if (e.track.kind === "video") {   // her camera paused (app in the background) or is back: show the face, or the picture again
        e.track.onmute = () => { call.farMuted = true; this._callRender(); };
        e.track.onunmute = () => { call.farMuted = false; this._callRebind(call); this._callRender(); };
        e.track.onended = () => { call.farMuted = true; this._callRender(); };
        call.farMuted = !!e.track.muted;
      }
    };
    pc.onconnectionstatechange = () => this._callLink(call);
    call.linkTimer = setTimeout(() => { if (this._call === call && call.state === "connecting") this._callHangUp(this._ct("callNoConnect")); }, 30000);
    return pc;
  },

  async _callOffer(call) {   // the caller, once the other person answered
    const pc = this._callPeer(call);
    const audio = call.local.getAudioTracks()[0], video = call.local.getVideoTracks()[0];
    call.audioTx = pc.addTransceiver(audio || "audio", { direction: "sendrecv", streams: [call.local] });
    call.videoTx = pc.addTransceiver(video || "video", { direction: "sendrecv", streams: [call.local] });
    await pc.setLocalDescription(await pc.createOffer());
    this._callSignal(call, { kind: "offer", sdp: pc.localDescription.sdp });
  },

  async _callAnswer(call, sdp) {   // the callee: my microphone (and camera) on the caller's two lines
    const pc = call.pc;
    await pc.setRemoteDescription({ type: "offer", sdp });
    for (const tx of pc.getTransceivers()) {
      const kind = tx.receiver && tx.receiver.track && tx.receiver.track.kind;
      if (kind === "audio" && !call.audioTx) call.audioTx = tx;
      else if (kind === "video" && !call.videoTx) call.videoTx = tx;
      else continue;
      tx.direction = "sendrecv";
      const track = call.local && (kind === "audio" ? call.local.getAudioTracks()[0] : call.local.getVideoTracks()[0]);
      if (track) await tx.sender.replaceTrack(track);
    }
    await pc.setLocalDescription(await pc.createAnswer());
    this._callSignal(call, { kind: "answer", sdp: pc.localDescription.sdp });
    this._callFlush(call);
  },

  _callFlush(call) {
    const queue = call.queue || [];
    call.queue = [];
    for (const c of queue) call.pc.addIceCandidate(c).catch(() => {});
  },

  async _callSignalIn(call, data) {
    const pc = call.pc;
    try {
      if (data.kind === "offer" && call.role === "callee") await this._callAnswer(call, data.sdp);
      else if (data.kind === "answer" && call.role === "caller") { await pc.setRemoteDescription({ type: "answer", sdp: data.sdp }); this._callFlush(call); }
      else if (data.kind === "candidate" && data.candidate) {
        if (pc.remoteDescription && pc.remoteDescription.type) await pc.addIceCandidate(data.candidate);
        else call.queue.push(data.candidate);
      } else if (data.kind === "media") { call.peerVideo = !!data.video; this._callRender(); }
    } catch (e) {
      if (data.kind !== "candidate" && this._call === call) this._callHangUp(this._ct("callNoConnect"));
    }
  },

  _callLink(call) {
    if (this._call !== call || !call.pc) return;
    const s = call.pc.connectionState;
    if (s === "connected") {
      clearTimeout(call.linkTimer);
      clearTimeout(call.lostTimer);
      call.weak = false;
      if (call.state !== "active") {
        call.state = "active";
        call.began = Date.now();
        call.clock = setInterval(() => { if (this._call === call && !call.weak) call.statusEl.textContent = callClock(Date.now() - call.began); }, 1000);
        this._callSignal(call, { kind: "media", video: !!call.camOn });
        call.picTimer = setInterval(() => this._callWatch(call), 1000);
        const tx = call.videoTx, mine = tx && tx.sender && tx.sender.track;
        if (mine && call.camOn) tx.sender.replaceTrack(mine).catch(() => {});   // one nudge so the camera starts sending at once
      }
      this._callRender();
    } else if (s === "disconnected") {   // often comes back by itself: wait a little
      call.weak = true;
      this._callRender();
      clearTimeout(call.lostTimer);
      call.lostTimer = setTimeout(() => {
        if (this._call === call && call.pc && call.pc.connectionState !== "connected") this._callHangUp(this._ct("callLost"));
      }, 12000);
    } else if (s === "failed") {
      this._callHangUp(this._ct("callLost"));
    }
  },

  // ---------- what the server says about a call (only ever sent to the two people of it)
  _callEvent(ev) {
    const view = ev.call || {};
    if (ev.event === "incoming") {
      if (view.to === this._me) this._callIncoming(view);
      return;
    }
    const call = this._call;
    if (!call || call.id !== view.id || call.state === "error") return;
    if (ev.event === "accepted") {
      if (call.role === "caller" && call.state === "ringing") {
        call.state = "connecting";
        call.peerVideo = !!view.answer_video;
        this._callTone(null);
        this._callRender();
        this._callOffer(call).catch(() => { if (this._call === call) this._callHangUp(this._ct("callNoConnect")); });
      } else if (call.role === "callee" && call.state === "incoming") {
        this._callClose();   // answered on another of my devices
      }
    } else if (ev.event === "signal") {
      if (call.pc) this._callSignalIn(call, ev.data || {});
    } else if (ev.event === "ended") {
      if (ev.reason === "lost" && call.state !== "incoming") this._callFail(call, this._ct("callLost"));
      else if (call.role === "caller" && call.state === "ringing" && ev.reason !== "cancelled") this._callFail(call, this._ct(ev.reason === "declined" ? "callDeclined" : "callNoAnswer"));
      else this._callClose();
    }
  },
});
/* jh-calls-559 END */

if (!customElements.get("household-chat-panel")) customElements.define("household-chat-panel", HouseholdChatPanel);
