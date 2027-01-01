// Clean Jarvis step 723: the page of the panel's VIRTUAL AI tab, <jh-virtual-ai>. jarvis-panel.js loads this file when the tab is opened
// (or Hey JARVIS hears something first), gives it `hass` and `panel`, and puts the same element back after each redraw, so a recording or
// an answer goes on. The tab took the place of the panel's Chat tab.
//   head      a 3D head (head.bin), drawn with three.js r128 (three.min.js), both in this folder; nothing from the internet.
//             Seen from the front: the left half a net of points, the right half a dark face with landmarks, whose links slowly rewire.
//             It follows this tab's own question first, else the most active assist_satellite of the home (whatever satellites there are)
//   face      a rig of expression units (RIG): the state or the mood of the answer gives the expression (FACES), the voice moves the mouth,
//             which takes the shapes of the words he says (step 739: spelling rules for en, fr, nl, de, es; the voice opens and closes it).
//             While he talks the face follows each sentence (step 738): first a hint from its words (HINTS), then the model's word; the time
//             of a sentence comes from the length of the voice, else from a speaking rate. Nods, brows, eyes and a slight tilt go with it
//   eyes      left a machine with a red light, right a human eye: a blue iris painted on a canvas, its pupil follows the state (step 741)
//             and has the light and the colour of the machine, in every view (step 930)
//   me        the button ME (step 750): the whole head as the dark face of the right half, mirrored, without net, dots and lines; per login. All that moves or lights is the same in every view
//   you       the button YOU (step 753): the same for the left half: the net and the machine's eye on both halves; it and ME release each other
//   breath    he breathes (step 751), in every view: the head rises a little and leans back with the inhale; the pattern follows his expression
//             (AIR), and while he speaks he breathes in between the sentences
//   log       jarvis/virtual_ai_subscribe (virtual_ai.py decides who sees what, sends each change, and after it the moods of an answer, from
//             JARVIS's model), newest at the top, plus this visit's own questions. CLEAN deletes this login's conversation (jarvis/virtual_ai_clear)
//   command   text, pictures, microphone and INTERRUPT, through Home Assistant's Assist pipeline (JARVIS's own assistant, or the one this
//             login picks in the selector beside Send, step 740: the eye in the socket has its colour, step 743, the log names it); spoken
//             answers on or off, Hey JARVIS (the panel's own _wake functions), and Say something: a text for the speakers
// With "reduce motion" the head stands still and only its label, brightness and expression (sentence by sentence too) follow. While the tab is not shown the
// recording, the voice and the 3D picture stop. While the face is scrolled out of view or the window is hidden no picture is drawn.
(() => {
  if (customElements.get("jh-virtual-ai")) return;
  const url = window.jhVaiUrl;   // from the panel: the address of a file of this folder, with the hash of its content
  const SILENCE = "data:audio/wav;base64,UklGRsQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YaAAAACAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICA";   // 20 ms of nothing
  const STATES = { idle: "Idle", listening: "Listening", thinking: "Thinking", speaking: "Speaking" };
  const SATELLITE = { responding: "speaking", processing: "thinking", listening: "listening" };   // most active first
  const RETRY = 10000, SAME = 120000, SLACK = 5000;   // ms: a log that was refused is asked for again; a stored turn may be this tab's own question (not one from before it was sent, but for SLACK), and an answer is new enough to show its mood
  const KNOWN = 3000; // ms: the head waits this long at most for the login's saved choices, the assistants and their eye colours, so that another view or colour is not shown first
  const AGAIN = [5000, 15000, 30000, 60000];   // ms: a 3D head that did not come up is tried again after each of these
  const MIC = "M12,2A3,3 0 0,1 15,5V11A3,3 0 0,1 12,14A3,3 0 0,1 9,11V5A3,3 0 0,1 12,2M19,11C19,14.53 16.39,17.44 13,17.93V21H11V17.93C7.61,17.44 5,14.53 5,11H7A5,5 0 0,0 12,16A5,5 0 0,0 17,11H19Z";

  // ---------------------------------------------------------------------------------------------------------------- the head
  let three = null;
  const loadThree = () => three || (three = new Promise((done, fail) => {
    const before = window.THREE, s = document.createElement("script");   // another page's own three.js stays as it is
    s.src = url("three.min.js");
    s.onload = () => { const T = window.THREE; if (before) window.THREE = before; else delete window.THREE; s.remove(); T && T.WebGLRenderer ? done(T) : fail(new Error("three.js")); };
    s.onerror = () => { s.remove(); fail(new Error("three.js")); };
    document.head.append(s);
  }).catch((e) => { three = null; throw e; }));   // a failure is not kept: the next try loads it anew

  // The head of the MakeHuman project with its own facial expressions (CC0, see CREDITS.md). head.bin holds seven counts, then the skin's
  // points, how open to the light each is, the four-sided faces, the units of the rig (which points move and how far), and the landmarks
  // and drawn lines, each tied to the skin so that they move with it
  const RIG = ["jaw", "smile", "frown", "upper", "lower", "pucker", "round", "wide", "press", "grin", "browDown", "browLeft", "browRight", "browIn", "closed", "open", "squint"];
  const MOST = 1.6;   // a unit never goes further than this
  const SEEN = 0.01;  // a smaller change of a unit is not worth working the face out again
  // every expression is a blend of those units; the server answers with the first nine words (virtual_ai.py MOODS)
  const FACES = {
    neutral: {},
    happy: { smile: 0.95, grin: 0.2, squint: 0.55, browLeft: 0.45, browRight: 0.45 },
    amused: { smile: 0.85, grin: 0.8, squint: 0.75, browLeft: 0.6, browRight: 0.3 },
    sorry: { frown: 1.0, browIn: 1.6, closed: 0.14, press: 0.15 },
    concerned: { browIn: 1.1, browDown: 0.5, frown: 0.45, press: 0.35, squint: 0.2 },
    surprised: { browLeft: 1.6, browRight: 1.6, browIn: 0.7, open: 1.5, jaw: 0.2, round: 0.2 },
    thinking: { browDown: 0.45, browRight: 1.5, squint: 0.4, press: 0.55, frown: 0.15 },
    serious: { browDown: 1.6, squint: 0.65, press: 0.7, frown: 0.25 },
    curious: { browLeft: 0.35, browRight: 1.15, browIn: 0.2, open: 0.6, smile: 0.15 },
    listening: { browLeft: 0.7, browRight: 0.7, browIn: 0.3, open: 0.5 },
  };
  const isFace = (word) => Object.prototype.hasOwnProperty.call(FACES, word);
  const GLOW = { idle: 0.08, listening: 0.4, thinking: 0.5, speaking: 0.45 };
  const BREATH = { idle: [0.52, 0.34, 3.5], listening: [0.72, 0.28, 2.7], thinking: [0.72, 0.28, 2.4], speaking: [0.90, 0.10, 2.8] };   // the red eye: middle, depth, seconds
  // how he breathes (step 751): with every expression [breaths a minute, the inhale's share of inhale and exhale, held in, rest after the
  // exhale (shares of the whole breath), depth]. While he speaks (SPOKEN) the expression still gives the rate and the depth, but he breathes
  // in quickly, in the pause after a sentence, and out over the words. RISE and LEAN: how far the head goes up (1 is half a face) and
  // back (rad) at depth 1; AIR_EASE: seconds, a change of pattern is there after about two of them
  const AIR = {
    neutral: [13.5, 0.40, 0, 0.12, 1],
    listening: [13, 0.42, 0.10, 0.10, 0.7],
    thinking: [10, 0.40, 0, 0.26, 0.9],
    happy: [16, 0.42, 0, 0.05, 1.2],
    amused: [18, 0.36, 0, 0.04, 1.25],
    curious: [14.5, 0.42, 0.08, 0.06, 0.95],
    surprised: [17, 0.28, 0.12, 0.04, 1.3],
    concerned: [16, 0.45, 0, 0.05, 0.8],
    serious: [18, 0.33, 0, 0.03, 1.2],
    sorry: [10, 0.30, 0, 0.10, 1.15],
  };
  const SPOKEN = [12, 0.12, 0, 0.02], RISE = 0.026, LEAN = 0.011, AIR_EASE = 1.5;
  const soft = (x) => x * x * (3 - 2 * x), chance = (n) => { const x = Math.sin(n * 12.9898 + 4.1) * 43758.5453; return 2 * (x - Math.floor(x)) - 1; };   // chance: -1 to 1, the same for the same n
  const THINKING_LOOK = [0.022, 0.016];   // where the eyes go while he thinks
  // the light of the mechanical eye (steps 740, 743 and 841), one colour per assistant: JARVIS's own red; another one the colour of `by`
  // chosen for it in Settings > AI Models (virtual_ai.py sends the choices); any other the next colour of spare, by its place among those.
  // The white one is a warm off-white. A list of colours is shown in turn: each pulse of the eye fades to the next one while it is dark. _eyeFor decides
  const EYES = { own: [1, 0, 0], by: { red: [1, 0, 0], orange: [1, 0.38, 0], blue: [0.1, 0.42, 1], tricolour: [[0, 0.2, 1], [1, 1, 1], [1, 0, 0]], white: [1, 0.94, 0.85],
    magenta: [1, 0, 0.75], cyan: [0, 0.85, 1], violet: [0.55, 0.22, 1], yellow: [1, 0.82, 0] },
    spare: [[1, 0, 0.75], [0, 0.85, 1], [0.55, 0.22, 1], [1, 0.82, 0]] };   // magenta, cyan, violet, yellow
  // EASE: seconds from one colour to the next. TURN: the share of a pulse, from its dimmest point to its brightest, a list's change takes
  const EASE = 0.5, TURN = 0.5, PICK = "jarvis_vai_pipeline", USED = "jarvis_vai_used";   // USED: the other assistants this login asked from here, for CLEAN
  const VIEWS = { me: "jarvis_vai_me", you: "jarvis_vai_you" };   // the views of the head beside "normal": the class of the button and the saved choice; of two saved ones the first counts

  // ------------------------------------------------------------------------------------------ what he says, sentence by sentence (step 738)
  const RATE = 15, PAUSE = 6;   // characters spoken in a second when no voice tells the length; the pause after a sentence, in characters
  const SENTENCES = 12, SENTENCE = 200;   // as virtual_ai.py gives them to the model
  const ATTACK = 0.1, RELEASE = 0.36, SMILE_RELEASE = 0.6;   // seconds: a unit is nearly there after 2.5 of them; nothing snaps
  const NOD = 0.035, TILT = 0.025, ONSET = 0.12, ROOM_FRESH = 45000;   // rad; the rise of the voice that is a stressed syllable; ms: a room's stored answer may be this much older than its voice
  // a few words per feeling, as whole words or phrases, then what is found anywhere (Thai has no spaces; emoji). The first that fits counts,
  // so "no problem" is happy before "problem" is a concern
  const HINTS = [
    ["serious", "warning|danger|dangerous|alarm|emergency|smoke|attention|alerte|urgence|fumée|warnung|gefahr|achtung|notfall|waarschuwing|gevaar|let op|noodgeval|advertencia|peligro|alerta|emergencia|attenzione|pericolo|allarme|emergenza", ["\u26a0", "🚨", "อันตราย", "คำเตือน", "ระวัง", "ฉุกเฉิน"]],
    ["sorry", "sorry|unfortunately|apologies|failed|i cannot|i could not|désolé|désolée|malheureusement|pardon|échoué|leider|entschuldigung|tut mir leid|helaas|het spijt me|lo siento|lamentablemente|desafortunadamente|perdón|mi dispiace|purtroppo|scusa", ["😢", "😞", "ขอโทษ", "ขออภัย", "เสียใจ", "น่าเสียดาย"]],
    ["amused", "haha|hahaha|hihi|lol|funny|joke|mdr|blague|drôle|lustig|witz|grappig|jaja|jajaja|chiste|gracioso|ahah|barzelletta|divertente", ["😂", "🤣", "😄", "😆", "ฮ่าฮ่า", "ตลก"]],
    ["happy", "thanks|thank you|great|congratulations|wonderful|excellent|glad|happy|no problem|welcome|merci|super|génial|félicitations|bravo|avec plaisir|pas de problème|danke|toll|prima|glückwunsch|gerne|kein problem|dankjewel|bedankt|geweldig|gefeliciteerd|graag gedaan|geen probleem|gracias|genial|felicidades|estupendo|ningún problema|grazie|ottimo|complimenti|fantastico|nessun problema", ["🎉", "😊", "🙂", "👍", "ขอบคุณ", "ยินดี", "เยี่ยม", "ดีมาก"]],
    ["concerned", "problem|worried|worry|careful|leak|problème|inquiet|prudence|souci|sorge|vorsicht|probleem|zorgen|voorzichtig|problema|preocupado|cuidado|preoccupato", ["ปัญหา", "เป็นห่วง", "กังวล"]],
    ["surprised", "wow|surprisingly|amazing|unbelievable|incroyable|surprenant|unglaublich|überraschend|ongelooflijk|verrassend|increíble|sorprendente|incredibile", ["😮", "😲", "ว้าว", "ไม่น่าเชื่อ"]],
    ["thinking", "maybe|perhaps|probably|i think|let me see|peut être|probablement|je pense|vielleicht|wahrscheinlich|misschien|waarschijnlijk|quizá|quizás|tal vez|probablemente|forse|probabilmente", ["🤔", "อาจจะ", "น่าจะ"]],
  ].map(([word, words, any]) => [word, words.split("|"), any]);
  // cut at new lines and after . ! ? or an ellipsis followed by a space: exactly as virtual_ai.py sentences(), or its words would miss
  const pieces = (text) => String(text || "").replace(/([.!?\u2026]+)[ \t\r\u00a0]+/g, "$1\n").split("\n").map((s) => s.trim()).filter(Boolean);
  const sentences = (text) => pieces(text).slice(0, SENTENCES).map((s) => s.slice(0, SENTENCE));
  const hint = (sentence) => {   // word "" when nothing tells
    const low = String(sentence).toLowerCase().normalize("NFC"), line = " " + (low.match(/[\p{L}\p{M}]+/gu) || []).join(" ") + " ";
    const found = HINTS.find(([, words, any]) => words.some((w) => line.includes(" " + w + " ")) || any.some((x) => low.includes(x)));
    const ask = /\?["'\u00bb\u201d)\s]*$/.test(low);
    return { word: found ? found[0] : ask ? "curious" : "", strength: low.includes("!") ? 1.25 : 1, ask };
  };
  const planOf = (text) => pieces(text).map((s) => Object.assign({ chars: s.length, text: s }, hint(s)));   // all of them: the voice says them all
  // when each sentence ends, in seconds: the voice's length shared by their characters and a pause each, else at the speaking rate
  const timeline = (chars, seconds) => {
    const all = chars.reduce((a, n) => a + n + PAUSE, 0), each = seconds > 0 ? seconds / all : 1 / RATE;
    let at = 0;
    return chars.map((n) => (at += n + PAUSE) * each);
  };

  // --------------------------------------------------------------------------------------------- the mouth follows the words (step 739)
  // the shapes of the mouth, in units of the rig ("lower" only draws the lower lip down, so for f and v it is pressed up instead)
  const SHAPES = {
    AA: { jaw: 0.62, lower: 0.3, upper: 0.15 },                  // open
    EE: { wide: 0.65, jaw: 0.16, upper: 0.18, lower: 0.15 },     // spread
    OH: { round: 0.75, jaw: 0.36, pucker: 0.1 },                 // round
    OO: { pucker: 0.8, round: 0.35, jaw: 0.1 },                  // pushed forward
    FV: { press: 0.5, upper: 0.4, jaw: 0.06 },                   // lower lip to the teeth
    MBP: { press: 0.9 },                                         // lips closed
    DD: { jaw: 0.2, upper: 0.32, lower: 0.12 },                  // tongue: l th d t n
    CH: { pucker: 0.35, jaw: 0.08, upper: 0.3, lower: 0.22 },    // sh ch
    SS: { wide: 0.3, jaw: 0.05, upper: 0.22, lower: 0.18 },      // s z
  };
  const MOUTH = ["jaw", "upper", "lower", "pucker", "round", "wide", "press"];
  const LIPS = 0.028, QUIET = 0.04, LOUD = 0.2;   // seconds: from one shape to the next; the voice's level below which the mouth is closed, and from which it is fully open
  // spelling to shapes: what a language writes in its own way (the first rule that fits counts), then letter by letter. Approximate
  const LETTERS = { a: "AA", b: "MBP", c: "DD", d: "DD", e: "EE", f: "FV", g: "DD", h: "", i: "EE", j: "CH", k: "DD", l: "DD", m: "MBP", n: "DD", o: "OH", p: "MBP", q: "DD", r: "DD", s: "SS", t: "DD", u: "OO", v: "FV", w: "OO", x: "DD SS", y: "EE", z: "SS" };
  const SPELLING = Object.fromEntries(Object.entries({
    en: "you$=EE OO;igh=AA EE;tion=CH DD;th=DD;sh|ch=CH;ph=FV;wh|oo=OO;ee|ea|ai|ay=EE;ou|ow=AA OO;oa=OH;ck|ng=DD;kn=DD;gh=;qu=DD OO;u(?=[^aeiouy](?![aeiouy]))=AA",
    fr: "eau|au=OH;oi=OO AA;ou=OO;eu|œu=OH;(ai|ei)(?!n)=EE;(an|am|en|em)(?![aeiouynmh])=AA;(on|om)(?![aeiouynmh])=OH;(ain|in|im|un)(?![aeiouynmh])=EE;ill=EE;ch=CH;ph=FV;gn=DD;qu=DD;g(?=[eiy])=CH;é|è|ê=EE;ç=SS",
    nl: "sch=SS DD;sj=CH;ch=DD;oe=OO;ui|ou|au=AA OO;eu=OH;ij|ei=AA EE;ie=EE;aa=AA;ee=EE;oo=OH;uu=OO;w=FV;j=EE",
    de: "sch=CH;^s(?=[pt])=CH;ch=DD;eu|äu=OH EE;ei|ai=AA EE;ie=EE;au=AA OO;ä=EE;ö=OH;ü=OO;w|v=FV;z=SS DD;ß=SS;j=EE",
    es: "ch=CH;ll=EE;qu|gu(?=[ei])=DD;j=DD;g(?=[ei])=DD;v=MBP;ñ=DD EE",
  }).map(([lang, rules]) => [lang, rules.split(";").map((r) => { const i = r.lastIndexOf("="); return [new RegExp("(?:" + r.slice(0, i) + ")", "y"), r.slice(i + 1)]; })]));
  // the most frequent little words tell which language an answer is in; with none of them, the language of Home Assistant
  const COMMON = Object.entries({
    en: "the and is are you it of to in for your not this with", fr: "le la les est et vous je il une un des pas dans pour oui",
    nl: "het een niet ik van dat zijn uw ook maar geen naar wordt", de: "der die das und ist nicht ich sie ein mit auch kein wird im", es: "el los las es y que un una por está hay pero con sí",
  }).map(([lang, words]) => [lang, words.split(" ")]);
  const languageOf = (text, fallback) => {
    const words = String(text || "").toLowerCase().match(/[\p{L}\p{M}]+/gu) || [], own = String(fallback || "").slice(0, 2);
    let best = SPELLING[own] ? own : "en", most = 0;
    for (const [lang, common] of COMMON) {
      const n = words.filter((w) => common.includes(w)).length;
      if (n > most || (n && n === most && lang === own)) { best = lang; most = n; }
    }
    return best;
  };
  // the shapes of one word, in order, the same one never twice in a row
  const visemes = (word, lang) => {
    let w = String(word).toLowerCase().normalize("NFC").replace(/[^\p{L}\p{M}\p{N}]/gu, "");
    if (lang === "fr" && w.length > 2) w = w.replace(/(?<=..)[sxtdzp]+$/, "");   // silent endings
    if ((lang === "fr" || lang === "en") && w.length > 3) w = w.replace(/(?<=[^e])e$/, "");
    const rules = SPELLING[lang] || [], out = [];
    for (let i = 0; i < w.length;) {
      let found = null, long = 1;
      for (const [rule, shapes] of rules) {
        rule.lastIndex = i;
        const m = rule.exec(w);
        if (m && m[0]) { found = shapes; long = m[0].length; break; }
      }
      if (found === null) found = /\p{N}/u.test(w[i]) ? "DD AA DD" : LETTERS[w[i].normalize("NFD")[0]] || "";
      for (const v of found.split(" ")) if (v && v !== out[out.length - 1]) out.push(v);
      i += long;
    }
    return out;
  };
  // a sentence on a line from 0 to 1: words get their part by their letters, the shapes of a word share it, a short closure lies between two
  // words (longer after a comma). stress: where the longest word is. null for a script these rules cannot read (Thai, Cyrillic ...)
  const lipTrack = (sentence, lang) => {
    const text = String(sentence || "").normalize("NFC");
    if (/(?!\p{Script=Latin})\p{L}/u.test(text)) return null;
    const words = (text.match(/[\p{L}\p{M}\p{N}]+(?:['\u2019][\p{L}\p{M}]+)*[,;:]?/gu) || []).map((w) => {
      const bare = w.replace(/[^\p{L}\p{N}]/gu, "");
      return { shapes: visemes(w, lang), size: bare.length + 2 * (bare.match(/\p{N}/gu) || []).length, gap: /[,;:]$/.test(w) ? 4 : 1 };
    });
    if (!words.some((w) => w.shapes.length)) return null;
    words[words.length - 1].gap = 0;
    const all = words.reduce((a, w) => a + w.size + w.gap, 0), keys = [];
    let at = 0, stress = null, longest = 0;
    for (const w of words) {
      w.shapes.forEach((v, i) => keys.push([(at + w.size * i / w.shapes.length) / all, (at + w.size * (i + 1) / w.shapes.length) / all, v]));
      if (w.size > longest) { longest = w.size; stress = [at / all, (at + w.size) / all]; }
      at += w.size + w.gap;
    }
    return { keys, stress };
  };
  let mesh = null;
  const loadMesh = () => mesh || (mesh = (async () => {
    const r = await fetch(url("head.bin"));
    if (!r.ok) throw new Error("head.bin");
    const b = await r.arrayBuffer(), [n, faces, units, points, nodes, net, lines] = new Uint16Array(b, 0, 7);
    let at = 14;
    const u16 = (k) => { const a = new Uint16Array(b, at, k); at += k * 2; return a; }, real = (k) => { const a = new Int16Array(b, at, k); at += k * 2; return Float32Array.from(a, (x) => x / 10000); };
    const base = real(n * 3), open = Float32Array.from(u16(n), (x) => x / 1000), quads = u16(faces * 4), rounder = refine(n, quads);
    const at0 = rounder.of(base, 3), n0 = normals(at0, rounder.faces), rig = [];
    for (const k of [...u16(units)]) {
      const id = u16(k), d = real(k * 3), all = new Float32Array(n * 3);
      id.forEach((v, i) => { for (let c = 0; c < 3; c++) all[v * 3 + c] = d[i * 3 + c]; });
      const move = rounder.of(all, 3), n1 = normals(move.map((x, i) => x + at0[i]), rounder.faces), list = [];
      for (let i = 0; i < move.length / 3; i++) if (Math.abs(move[i * 3]) + Math.abs(move[i * 3 + 1]) + Math.abs(move[i * 3 + 2]) > 1e-4) list.push(i);
      const dp = new Float32Array(list.length * 3), dn = new Float32Array(list.length * 3);
      list.forEach((v, i) => { for (let c = 0; c < 3; c++) { dp[i * 3 + c] = move[v * 3 + c]; dn[i * 3 + c] = n1[v * 3 + c] - n0[v * 3 + c]; } });
      rig.push({ id: Uint16Array.from(list), dp, dn });
    }
    const corners = u16(points * 3), ties = real(points * 5);   // tied to the skin as it was: the rounder skin lies a little deeper
    for (let i = 0; i < points; i++) for (let c = 0; c < 3; c++) ties[i * 5 + 2 + c] += onSkin(corners, ties, i, c, base, at0, -1);
    return { at: at0, normal: n0, light: rounder.of(open, 1), faces: rounder.faces, rig, points, corners, ties, nodes, look: u16(nodes), net: u16(net * 3), lines: u16(lines * 3) };
  })().catch((e) => { mesh = null; throw e; }));

  // one round of Catmull-Clark: four smaller faces for each, and a rounder skin. of(values, k) does it for any k numbers per point
  const refine = (n, quads) => {
    const f = quads.length / 4, edge = new Map(), ends = [], sides = [], on = new Int32Array(f * 4), many = new Uint8Array(n), rim = new Uint8Array(n);
    for (let i = 0; i < f * 4; i++) {
      const a = quads[i], b = quads[i % 4 === 3 ? i - 3 : i + 1], key = a < b ? a * n + b : b * n + a;
      let e = edge.get(key);
      if (e === undefined) { edge.set(key, e = ends.length); ends.push([a, b]); sides.push([]); }
      on[i] = e; sides[e].push(i >> 2); many[a]++;
    }
    ends.forEach(([a, b], e) => { if (sides[e].length < 2) rim[a] = rim[b] = 1; });
    const m = ends.length, faces = new Uint32Array(f * 16);
    for (let i = 0; i < f; i++) for (let k = 0; k < 4; k++) faces.set([quads[i * 4 + k], n + on[i * 4 + k], n + m + i, n + on[i * 4 + (k + 3) % 4]], (i * 4 + k) * 4);
    const of = (v, k) => {
      const out = new Float32Array((n + m + f) * k), sum = new Float32Array(n);
      for (let c = 0; c < k; c++) {
        sum.fill(0);
        for (let i = 0; i < f; i++) {
          const mid = out[(n + m + i) * k + c] = (v[quads[i * 4] * k + c] + v[quads[i * 4 + 1] * k + c] + v[quads[i * 4 + 2] * k + c] + v[quads[i * 4 + 3] * k + c]) / 4;
          for (let j = i * 4; j < i * 4 + 4; j++) sum[quads[j]] += mid / many[quads[j]];
        }
        for (let e = 0; e < m; e++) {
          const [a, b] = ends[e], both = v[a * k + c] + v[b * k + c], s = sides[e];
          out[(n + e) * k + c] = s.length < 2 ? both / 2 : (both + out[(n + m + s[0]) * k + c] + out[(n + m + s[1]) * k + c]) / 4;
          sum[a] += both / many[a]; sum[b] += both / many[b];   // twice the mean of the edges' middles
        }
        for (let i = 0; i < n; i++) out[i * k + c] = rim[i] ? v[i * k + c] : (sum[i] + (many[i] - 3) * v[i * k + c]) / many[i];   // the rim stays
      }
      return out;
    };
    return { faces, of };
  };
  // point i of the landmarks, coordinate c: the mix of the three skin points it is tied to (corners, with the two weights in ties);
  // the skin is p, plus sign times add when given. Without the landmark's own offset from the skin (ties[i * 5 + 2 + c])
  const onSkin = (corners, ties, i, c, p, add, sign = 1) => {
    const A = corners[i * 3] * 3 + c, B = corners[i * 3 + 1] * 3 + c, C = corners[i * 3 + 2] * 3 + c, u = ties[i * 5], v = ties[i * 5 + 1];
    return add ? (p[A] + sign * add[A]) * (1 - u - v) + (p[B] + sign * add[B]) * u + (p[C] + sign * add[C]) * v : p[A] * (1 - u - v) + p[B] * u + p[C] * v;
  };
  // coordinate c of landmark n for one end of a stroke. side -1: the mirrored stroke. A point on the middle is exactly on it, or the two
  // halves of a stroke would not quite meet
  const strokeEnd = (p, n, c, side) => (c ? p[n * 3 + c] : Math.abs(p[n * 3]) < 0.005 ? 0 : side * p[n * 3]);
  const normals = (p, faces) => {
    const n = new Float32Array(p.length);
    for (let i = 0; i < faces.length; i += 4) {
      const a = faces[i] * 3, b = faces[i + 1] * 3, c = faces[i + 2] * 3, d = faces[i + 3] * 3;
      const x = p[c] - p[a], y = p[c + 1] - p[a + 1], z = p[c + 2] - p[a + 2], u = p[d] - p[b], v = p[d + 1] - p[b + 1], w = p[d + 2] - p[b + 2], nx = y * w - z * v, ny = z * u - x * w, nz = x * v - y * u;
      for (const k of [a, b, c, d]) { n[k] += nx; n[k + 1] += ny; n[k + 2] += nz; }
    }
    for (let i = 0; i < n.length; i += 3) { const l = Math.hypot(n[i], n[i + 1], n[i + 2]) || 1; n[i] /= l; n[i + 1] /= l; n[i + 2] /= l; }
    return n;
  };

  // The picture is planned on a sheet where the middle line is x = 603 and the head goes from y = 30 to 678: one unit of the sheet is
  // `scale` pixels, the same for the head and for what is drawn behind it
  const scale = (w, h) => Math.min(h / 697, w / 590), sheet = (x, y) => [(x - 603) / 324, 1 - (y - 30) / 324];
  // the eye: the centre of the mechanical one (the human eye is its mirror image) and the radius of the socket; RIM: the middle of the
  // glowing rim and of the frame around the right eye
  const EYE = { x: 0.3372, y: 0.1761, z: 0.8493, r: 0.1565 }, RIM = [0.347, 0.18];
  const AHEAD = 0.0116;   // how far from its ball's middle, away from the nose, each iris is in the middle of its eye opening, looking at the viewer
  const HUE = `
    uniform vec3 eyeCol; vec3 hue(vec3 c) { return c + max(0.0, c.r - c.g) * (eyeCol - vec3(1.0, 0.0, 0.0)); }
`;   // moves what is red to the eye's colour
  const LIGHT = HUE + `
    vec3 violet(vec3 p) { float v = smoothstep(0.62, 1.0, p.y) + smoothstep(-0.42, -0.78, p.y) + exp(-pow((p.x + 0.13) * 11.0, 2.0) - pow((p.y + 0.28) * 7.0, 2.0)); return mix(vec3(0.22, 0.33, 1.0), vec3(0.60, 0.24, 1.0), clamp(v, 0.0, 1.0)); }
    uniform float red; float ember(vec3 p) { vec2 d = (p.xy - vec2(-${EYE.x}, ${EYE.y})) / vec2(0.165, 0.125); return red * exp(-dot(d, d)); }
    bool orbit(vec3 p) { vec2 d = (p.xy - vec2(-${EYE.x}, ${EYE.y})) / ${EYE.r}; return dot(d, d) < 0.97 && p.z < ${EYE.z} + 0.146 * sqrt(1.0 - dot(d, d)); }   // the red eye's light on the skin and the net around it
    uniform float you; uniform vec3 lampL; uniform vec3 lampR;
    vec3 leftward(vec3 p) { return you > 0.5 ? vec3(-abs(p.x), p.yz) : p; }   // the place on the left half
    vec3 lampAt(float x) { return mix(lampL, lampR, you * smoothstep(-0.25, 0.0, x)); }   // the lamp that shines on the dotted half there`;
  // me (step 750): 1 shows the right half's skin on both halves, the left one lit as its mirror image, without the printed dots
  // you (step 753): 1 shows the left half's skin and net on both halves, the right one drawn and lit as its mirror image
  const SKIN_V = `
    uniform float me; uniform float you;
    attribute vec3 open; attribute vec3 bend; attribute float light; varying vec3 vO; varying vec3 vN; varying vec3 vT; varying vec3 vV; varying float vL;   // vT: the normal as it is, for the edge
    void main() { vec4 v = modelViewMatrix * vec4(position + open, 1.0); vO = position; vL = light; vec3 b = normal + bend; vT = normalMatrix * b; if (me > 0.5 && position.x < 0.0 || you > 0.5 && position.x > 0.0) b.x = -b.x; vN = normalMatrix * b; vV = -v.xyz; gl_Position = projectionMatrix * v; }`;
  const SKIN_F = LIGHT + `
    uniform float me; uniform float glow; uniform float scan; uniform float unit; varying vec3 vO; varying vec3 vN; varying vec3 vT; varying vec3 vV; varying float vL;
    float spot(vec2 p, vec2 c, vec2 s) { vec2 d = (p - c) / s; return exp(-dot(d, d)); }
    void main() {
      vec3 o = leftward(vO);
      if (me < 0.5 && orbit(o)) discard;   // inside the socket there is only the machine
      vec3 n = normalize(vN), e = normalize(vV), h = normalize(vec3(-0.45, 0.42, 0.8) + (me > 0.5 && vO.x < 0.0 ? vec3(-e.x, e.yz) : e));
      float rim = 1.0 - clamp(dot(normalize(vT), e), 0.0, 1.0), open = smoothstep(0.25, 0.95, vL), shade = open * (0.35 + 0.65 * open);
      vec3 c;
      if (you > 0.5 || me < 0.5 && -vV.x < 0.0) {   // the left half: deep blue under the net, lighter where the face comes forward
        float lit = pow(max(0.0, dot(n, normalize(vec3(0.42, 0.18, 0.9)))), 5.0);
        vec3 v = violet(o);
        c = vec3(0.016, 0.016, 0.062) + mix(vec3(0.10, 0.17, 0.42), v * 0.35, 0.35) * lit * shade * (0.75 + 0.35 * glow) + v * (0.10 * rim + 0.55 * pow(rim, 4.0)) * (0.7 + 0.5 * glow) + hue(vec3(0.26, 0.008, 0.02)) * ember(o) * (0.35 + 0.65 * max(0.0, dot(n, normalize(vec3(-${EYE.x}, ${EYE.y}, 1.12) - o))));
        c += lampAt(vO.x) * (0.11 * pow(max(0.0, dot(n, normalize(vec3(-0.85, 0.4, 0.35)))), 2.0) * (0.3 + 0.7 * shade) + 0.10 * rim * rim);
      } else {   // the right half: dark skin in a cool light from above, in the middle
        float key = max(0.0, dot(n, normalize(vec3(-0.45, 0.42, 0.8)))), side = max(0.0, dot(n, normalize(vec3(0.3, 0.1, 0.95))));
        c = vec3(0.024, 0.034, 0.046) + vec3(0.27, 0.33, 0.40) * pow(key, 2.6) * shade + vec3(0.075, 0.098, 0.122) * side * shade + vec3(0.17, 0.22, 0.27) * pow(max(0.0, dot(n, h)), 16.0) * shade;
        c += vec3(0.02, 0.11, 0.17) * smoothstep(0.45, 0.85, rim) * (0.8 + 0.4 * glow);   // the edge lets a little light through
        vec2 p = vO.xy, g = p * 88.0; g.x += step(1.0, mod(g.y, 2.0)) * 0.5;   // fine printed dots on forehead, nose, cheek and chin
        float dots = smoothstep(0.34, 0.2, length(fract(g) - 0.5)) * min(1.0, unit * 0.8), where = spot(p, vec2(0.06, 0.55), vec2(0.17, 0.16)) + spot(p, vec2(0.1, -0.83), vec2(0.13, 0.09)) + spot(p, vec2(0.52, -0.42), vec2(0.07, 0.14)) + spot(p, vec2(0.03, -0.02), vec2(0.05, 0.12));
        c += vec3(0.12, 0.30, 0.33) * dots * min(1.0, where) * 0.55 * (1.0 - me);
        c += mix(lampR, lampL, me * smoothstep(0.0, -0.25, vO.x)) * (0.26 * pow(max(0.0, dot(n, normalize(vec3(0.85, 0.4, 0.35)))), 2.0) * (0.3 + 0.7 * shade) + 0.14 * rim * rim);   // the plain face: each lamp on its own side, the two meet softly left of the middle
      }
      c += mix(vec3(0.35, 0.3, 1.0), vec3(0.1, 0.9, 0.7), max(me, step(0.0, -vV.x) * (1.0 - you))) * exp(-pow((vO.y - scan) * 11.0, 2.0)) * 0.22;
      gl_FragColor = vec4(c, smoothstep(-1.22, -1.0, vO.y) * smoothstep(0.75, 0.6, abs(vO.x) - max(0.0, vO.y + 0.9) * 3.0));
    }`;
  const NET_V = `
    attribute vec3 open; attribute vec3 bend; attribute float gap; uniform float unit; varying vec3 vO; varying float vA; varying float vR; varying float vX; varying float vH;
    void main() {
      vec4 v = modelViewMatrix * vec4(position + open, 1.0);
      float facing = dot(normalize(normalMatrix * (normal + bend)), normalize(-v.xyz));
      vO = position; vX = v.x; vR = 1.0 - clamp(facing, 0.0, 1.0);
      vA = step(-0.05, facing) * smoothstep(-1.22, -0.98, position.y) * smoothstep(0.75, 0.6, abs(position.x) - max(0.0, position.y + 0.9) * 3.0);
      vH = clamp(gap * 34.0, 0.25, 1.0);
      gl_Position = projectionMatrix * v; gl_PointSize = max(2.0, unit * mix(3.2, 6.4, vH));
    }`;
  const NET_F = LIGHT + `
    uniform float glow; uniform float scan; uniform float dots; uniform vec2 room; varying vec3 vO; varying float vA; varying float vR; varying float vX; varying float vH;
    void main() {
      vec3 o = leftward(vO), lamp = lampAt(vO.x);
      if (you < 0.5 && (vX > 0.0 || gl_FragCoord.x > room.x * 0.5) || orbit(o)) discard;   // pixel by pixel too: a point is wide
      vec3 v = violet(o); float a = vA, eye = exp(-pow((length((o.xy - vec2(-${RIM[0]}, ${RIM[1]})) / vec2(0.165, 0.085)) - 1.0) * 4.0, 2.0));   // the rim of the empty eye glows
      if (dots > 0.5) {
        float d = length(gl_PointCoord - 0.5) * 2.0, core = smoothstep(0.52, 0.2, d);
        v = mix(v * 1.1, vec3(0.70, 0.76, 1.0), core); a *= (core * (0.6 + 0.4 * vH) + 0.22 * pow(max(0.0, 1.0 - d), 2.0)) * (0.75 + 0.5 * eye);
      } else { v = mix(v, vec3(0.50, 0.58, 1.0), 0.3); a *= (0.50 * vH + 0.25 * eye) * (1.0 - 0.6 * vR); }
      v = mix(v, v * 0.55 + lamp * 0.8, 0.45 * smoothstep(0.1, -0.6, o.x) * max(lamp.r, max(lamp.g, lamp.b)));
      v = mix(v, hue(vec3(1.0, 0.15, 0.13)), min(0.7, 0.75 * ember(o)));
      gl_FragColor = vec4(v * (0.9 + 0.35 * glow), a * (1.0 + exp(-pow((vO.y - scan) * 11.0, 2.0))));
    }`;
  // lines with a width, a soft edge and a glow: each is a thin strip that faces the viewer. size: the line, its glow (units of the sheet)
  // and the half of the face it belongs to (0: both)
  const LINE_V = `
    attribute vec3 to; attribute vec2 corner; attribute vec4 tint; attribute vec3 size; uniform vec2 room; uniform float unit; varying vec4 vT; varying vec3 vS; varying vec2 vX; varying float vZ;
    void main() {
      vec4 va = modelViewMatrix * vec4(position, 1.0), vb = modelViewMatrix * vec4(to, 1.0), a = projectionMatrix * va, b = projectionMatrix * vb;
      vec2 d = (b.xy / b.w - a.xy / a.w) * room; float far = length(d) * 0.5; d /= max(0.001, length(d));
      float line = max(1.1, size.x * unit), wide = max(line, size.y * unit) * 0.5 + 1.0;
      vec4 p = mix(a, b, corner.x);
      p.xy += (vec2(-d.y, d.x) * corner.y * wide + d * (corner.x * 2.0 - 1.0) * line * 0.3) / room * 2.0 * p.w;
      vT = tint; vS = vec3(corner.y * wide, line * 0.5, wide); vZ = size.z; vX = vec2(mix(va.x, vb.x, corner.x) * size.z, corner.x * far / max(0.1, unit)); gl_Position = p;
    }`;
  const LINE_F = `
    uniform float glow; uniform float show; uniform vec2 room; varying vec4 vT; varying vec3 vS; varying vec2 vX; varying float vZ;
    void main() {
      if (vX.x < 0.0 || vZ * (gl_FragCoord.x - room.x * 0.5) < 0.0) discard;   // a half's line and its glow stay on their side of the middle
      float d = abs(vS.x), a = smoothstep(vS.y + 0.6, vS.y - 0.6, d) + 0.42 * (0.75 + 0.5 * glow) * pow(max(0.0, 1.0 - d / vS.z), 2.0) * step(vS.y * 2.0, vS.z);
      float dash = vT.a < 0.0 ? step(0.5, fract(vX.y / 5.0)) : 1.0;
      a = min(1.0, a * abs(vT.a) * show * dash);
      gl_FragColor = vec4(vT.rgb * min(1.0, 0.85 + 0.3 * glow) * a, a);   // the brighter one wins (BRIGHT): no beads where two strips meet
    }`;
  const NODE_V = `
    attribute float big; attribute vec4 tint; uniform float unit; varying vec4 vT; varying float vX;
    void main() { vec4 v = modelViewMatrix * vec4(position, 1.0); vT = tint; vX = v.x; gl_Position = projectionMatrix * v; gl_PointSize = unit * big * 2.6; }`;
  const NODE_F = `
    uniform float glow; uniform vec2 room; varying vec4 vT; varying float vX;
    void main() {
      if (vX < -0.012 || gl_FragCoord.x < room.x * 0.5) discard;
      float d = length(gl_PointCoord - 0.5) * 2.0 * 2.6, disc = smoothstep(1.06, 0.92, d);
      gl_FragColor = vec4(mix(vT.rgb, vec3(0.62, 1.0, 0.82), 0.35 * smoothstep(0.9, 0.0, d)), max(disc, (0.5 + 0.35 * glow) * pow(max(0.0, 1.0 - d / 2.6), 2.2)) * vT.a);
    }`;
  // the human eye's iris, painted once, the same each time (step 741): blue-grey, radial fibres, a few darker crypts, a darker ring at its
  // edge and a black pupil of PUPIL_DRAWN of its radius. The shader squeezes the fibres when the pupil widens, as a real iris does, and lights
  // the pupil in the colour of the mechanical eye (step 930)
  const PUPIL_DRAWN = 0.36, PUPIL = { idle: 0.36, listening: 0.44, thinking: 0.43, speaking: 0.30 };
  const paintIris = () => {
    const c = document.createElement("canvas"), N = 256, R = N / 2, TAU = 2 * Math.PI;
    c.width = c.height = N;
    const g = c.getContext("2d");
    let seed = 741;
    const rnd = () => (seed = (seed * 48271) % 2147483647) / 2147483647;
    const disc = (r, fill) => { g.fillStyle = fill; g.beginPath(); g.arc(R, R, r, 0, TAU); g.fill(); };
    const ring = (stops) => { const f = g.createRadialGradient(R, R, 0, R, R, R); for (const [at, colour] of stops) f.addColorStop(at, colour); disc(R, f); };
    ring([[0, "#3c5568"], [0.45, "#47708c"], [0.62, "#36628a"], [0.85, "#28507a"], [1, "#11243a"]]);
    g.lineCap = "round";
    for (let i = 0; i < 520; i++) {   // fibres: thin, light and dark, a little crooked, from the pupil outwards
      const a = rnd() * TAU, from = R * (PUPIL_DRAWN + 0.3 * rnd() * rnd()), to = Math.min(R * 0.93, from + R * (0.15 + 0.45 * rnd())), bend = (rnd() - 0.5) * 0.09;
      const at = (r, b) => [R + r * Math.cos(a + b), R + r * Math.sin(a + b)];
      g.strokeStyle = rnd() < 0.55 ? "rgba(150,190,218," + (0.10 + 0.28 * rnd()) + ")" : "rgba(12,30,48," + (0.14 + 0.30 * rnd()) + ")";
      g.lineWidth = 0.8 + 1.8 * rnd();
      g.beginPath(); g.moveTo(...at(from, 0)); g.quadraticCurveTo(...at((from + to) / 2, bend), ...at(to, bend / 3)); g.stroke();
    }
    for (let i = 0; i < 16; i++) {   // crypts
      const a = rnd() * TAU, r = R * (0.48 + 0.28 * rnd());
      g.fillStyle = "rgba(10,24,38," + (0.30 + 0.30 * rnd()) + ")";
      g.beginPath(); g.ellipse(R + r * Math.cos(a), R + r * Math.sin(a), 4 + 6 * rnd(), 2 + 3 * rnd(), a, 0, TAU); g.fill();
    }
    ring([[0.34, "rgba(150,138,112,0)"], [0.42, "rgba(150,138,112,0.45)"], [0.54, "rgba(150,138,112,0)"]]);   // the collar around the pupil
    ring([[0.78, "rgba(8,18,32,0)"], [0.90, "rgba(8,18,32,0.55)"], [1, "rgba(8,18,32,0.95)"]]);                // the limbal ring
    ring([[PUPIL_DRAWN - 0.03, "#010305"], [PUPIL_DRAWN + 0.03, "rgba(1,3,5,0)"]]);
    return c;
  };
  const EYE_V = `varying vec3 vO; varying vec3 vN; void main() { vO = position; vN = normalMatrix * normal; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`;
  const EYE_F = `
    uniform float me; uniform float red; uniform vec3 eyeCol; uniform vec2 look; uniform float pupil; uniform sampler2D irisMap; varying vec3 vO; varying vec3 vN;
    void main() {
      vec2 p = vO.xy * 0.161 - look; float d = length(p), r = 0.0715;
      vec3 n = normalize(vN), c = vec3(0.20, 0.225, 0.285) * (0.35 + 0.65 * pow(max(0.0, dot(n, normalize(vec3(-0.35, 0.05, 0.95)))), 2.0));
      float out1 = d / r, t = clamp((out1 - pupil) / (1.0 - pupil), 0.0, 1.0);   // the iris between the pupil's edge and its own
      float drawn = out1 < pupil ? out1 / pupil * ${PUPIL_DRAWN} : ${PUPIL_DRAWN} + t * (1.0 - ${PUPIL_DRAWN});
      vec3 iris = texture2D(irisMap, 0.5 + 0.5 * drawn * p / max(d, 0.0001)).rgb;
      iris *= (0.56 + 0.28 * max(0.0, dot(n, normalize(vec3(-0.35, 0.3, 0.9))))) * (1.0 + 0.18 * smoothstep(0.02, -0.05, p.y));   // lit from above, the light gathers low
      c = mix(iris, c, smoothstep(r, r + 0.003, d));
      if (me < 0.5) c += vec3(0.18, 0.85, 0.88) * exp(-pow((d - r) * 330.0, 2.0)) * 0.95;
      c = mix(c, eyeCol * (0.80 - 0.30 * out1 * out1 / pupil / pupil) * (0.45 + 0.50 * red), smoothstep(1.06, 0.88, out1 / pupil));   // jh-pupil-930: a pupil in the light of the mechanical eye, in every view; the plain face has no ring around the iris
      c *= smoothstep(0.075, 0.03, vO.y * 0.161) * 0.75 + 0.25;
      c = mix(c, vec3(0.93, 0.97, 1.0), 0.92 * smoothstep(0.017, 0.004, length(p - vec2(-0.027, 0.025))));   // the catchlight
      gl_FragColor = vec4(c, 1.0);
    }`;
  // the glass of the mechanical eye: rings of red, the blades of an iris that opens and closes, beads around a white-hot core, a highlight
  const LENS_V = `varying vec3 vO; varying vec3 vN; varying vec3 vV; void main() { vec4 v = modelViewMatrix * vec4(position, 1.0); vO = position; vN = normalMatrix * normal; vV = -v.xyz; gl_Position = projectionMatrix * v; }`;
  const LENS_F = HUE + `
    uniform float red; uniform float iris; uniform float unit; varying vec3 vO; varying vec3 vN; varying vec3 vV;
    void main() {
      vec2 p = vO.xy / 0.043; float d = length(p), a = atan(p.y, p.x), fine = smoothstep(0.9, 2.6, unit), lit = 0.30 + 0.95 * red;
      float open = mix(0.70, 0.44, iris), blade = 6.28319 / 9.0, t = mod(a + iris * 0.7, blade) - blade * 0.5, edge = open * cos(blade * 0.5) / cos(t);
      float ring = 0.5 + 0.5 * cos(d * 46.0);
      vec3 c = vec3(0.52, 0.0, 0.015) * (0.30 + 0.75 * smoothstep(0.75, 0.2, d)) + vec3(0.45, 0.02, 0.02) * ring * 0.45 * fine;   // behind the iris
      float row = floor(d * 17.0), many = max(1.0, row * 6.0), u = fract(a / 6.28319 * many + row * 0.5) - 0.5, w = fract(d * 17.0) - 0.5;
      c += vec3(1.0, 0.42, 0.36) * smoothstep(0.42, 0.12, length(vec2(u, w))) * smoothstep(0.42, 0.34, d) * smoothstep(0.10, 0.16, d) * fine * 0.8;
      vec3 leaf = mix(vec3(0.30, 0.0, 0.01), vec3(0.95, 0.03, 0.04), smoothstep(0.45, 0.95, d)) * (0.75 + 0.35 * sin(t * 4.0));   // the blades, red from the light behind them
      leaf += vec3(1.0, 0.25, 0.2) * exp(-pow((d - edge) * 34.0, 2.0)) * 0.55 + vec3(0.7, 0.05, 0.05) * exp(-pow((d - 0.86) * 30.0, 2.0)) * 0.8;
      leaf *= 1.0 - 0.55 * smoothstep(0.035, 0.0, abs(t + blade * 0.5 - (d - open) * 0.9)) * fine;
      c = mix(c, leaf, smoothstep(edge - 0.02, edge + 0.02, d)) * lit;
      c += (vec3(1.0, 0.16, 0.11) * exp(-pow(d / 0.30, 2.0)) * 0.55 + vec3(1.0, 0.80, 0.74) * exp(-pow(d / 0.155, 2.0)) * 1.15) * lit;
      c -= vec3(0.25, 0.3, 0.3) * exp(-pow((d - 0.105) * 60.0, 2.0)) * fine * lit;
      c *= 1.0 - 0.75 * smoothstep(0.88, 1.0, d);
      vec3 n = normalize(vN), e = normalize(vV), h = normalize(vec3(-0.42, 0.52, 0.75) + e);
      vec2 g = (p - vec2(-0.36, 0.44)) * mat2(0.77, 0.64, -0.64, 0.77);
      c += vec3(0.95, 0.90, 0.92) * (exp(-dot(g * vec2(3.4, 8.0), g * vec2(3.4, 8.0))) * 0.75 + pow(max(0.0, dot(n, h)), 90.0) * 0.5);   // a window in the glass
      c += vec3(0.5, 0.35, 0.4) * smoothstep(0.05, 0.0, abs(d - 0.80)) * smoothstep(0.35, 1.0, cos(a + 0.75)) * 0.45;
      gl_FragColor = vec4(hue(c), 1.0);
    }`;
  const HALO_V = `varying vec2 vP; varying float vX; void main() { vec4 v = modelViewMatrix * vec4(position, 1.0); vP = position.xy; vX = v.x; gl_Position = projectionMatrix * v; }`;
  const HALO_F = HUE + `
    uniform float you; uniform float red; varying vec2 vP; varying float vX;
    void main() {
      float d = length(vP) / (0.15 + 0.12 * red), streak = exp(-pow(vP.y * 130.0, 2.0)) * exp(-pow(vP.x * 6.5, 2.0));   // grows and shrinks with the breath
      gl_FragColor = vec4(hue(vec3(1.0, 0.07, 0.06)), (0.30 * exp(-d * d * 3.2) * smoothstep(0.02, 0.075, length(vP)) + 0.13 * streak) * red * max(you, smoothstep(0.0, -0.06, vX)));
    }`;
  const GREEN = [0.25, 1, 0.62], CYAN = [0.16, 0.86, 0.93], DIM = [0.13, 0.52, 0.48], PALE = [0.36, 0.86, 0.76];
  const COAT = [   // the drawn lines: colour, strength, line, glow, half of the face
    [[0.40, 0.92, 0.88], 0.85, 1.9, 0, 1], [[0.30, 0.88, 0.94], 0.95, 2.6, 13, 1], [[0.42, 0.46, 1], 0.72, 2.2, 30, -1], [[0.66, 0.36, 1], 0.72, 2.0, 26, -1], [[0.35, 0.8, 0.8], 0.4, 1.3, 0, 1], [[0.36, 0.42, 1], 0.8, 1.8, 13, -1]];

  // the net between the landmarks rewires itself, like connections between neurons: one link fades out while another, between two other
  // neighbouring landmarks, fades in. FADE: seconds a link takes; a change every GAP[0] to GAP[0] + GAP[1] seconds; SPARE: slots beyond
  // the links of head.bin, so that the old and the new one are both there for a while; BUSY: links a landmark takes at most (or as many
  // as it has in head.bin)
  // STILL: the chain of links down the side of the nose never rewires: from the dot at the inner corner of the eye, through the one halfway
  // down, to the one by the nose wing (the dots nearest to these places)
  const STILL = [[0.06, 0.16], [0.14, 0], [0.17, -0.22]];
  const FADE = 1.6, GAP = [0.6, 0.8], SPARE = 8, BUSY = 7, ALPHA = [0.85, 0.32, -0.75];   // ALPHA: the three kinds of link, below 0: dashed
  const LINES_PACE = 3;   // the open tab runs the net's time this many times faster than FADE and GAP say (step 742)

  class Head {   // throws when the browser has no WebGL
    constructor(T, canvas, m) {
      this.T = T; this.m = m;
      this.renderer = new T.WebGLRenderer({ canvas, alpha: true, antialias: true, powerPreference: "low-power" });
      this.scene = new T.Scene();
      try { this._build(T, m); } catch (e) { this.gone(); throw e; }   // it is tried again: the browser has only a few places for 3D pictures
    }
    _build(T, m) {
      this.camera = new T.PerspectiveCamera(10, 1, 1, 60);   // from far away, as in a drawing
      this.group = new T.Group();
      this.weights = new Float32Array(RIG.length); this._was = new Float32Array(RIG.length).fill(-1);
      this.uniforms = { glow: { value: 0 }, scan: { value: 9 }, me: { value: 0 }, you: { value: 0 }, aim: { value: 0 }, unit: { value: 1 }, room: { value: new T.Vector2(1, 1) }, look: { value: new T.Vector2() }, red: { value: 0.7 }, iris: { value: 0 }, pupil: { value: PUPIL.idle }, irisMap: { value: new T.CanvasTexture(paintIris()) }, lampL: { value: new T.Color() }, lampR: { value: new T.Color() }, eyeCol: { value: new T.Vector3(...EYES.own) } };
      this.lamps(0);
      const part = (vertexShader, fragmentShader, own, extra) => new T.ShaderMaterial(Object.assign({ vertexShader, fragmentShader: "precision highp float;\n" + fragmentShader, transparent: true, depthWrite: false,
        blending: T.AdditiveBlending, uniforms: Object.assign({}, this.uniforms, own) }, extra));
      const BRIGHT = this._bright = { depthTest: false, blending: T.CustomBlending, blendEquation: T.MaxEquation, blendSrc: T.OneFactor, blendDst: T.OneFactor };
      const add = (o, order, to) => { o.renderOrder = order; o.frustumCulled = false; (to || this.group).add(o); return o; };

      // the skin
      const count = m.light.length, skin = new T.BufferGeometry(), at = m.at, tri = [], wire = [], left = [], wires = [], gap = new Float32Array(count), many = new Uint8Array(count), seen = new Set();
      const moving = (k) => { const a = new T.BufferAttribute(new Float32Array(k * 3), 3); a.setUsage(T.DynamicDrawUsage); return a; };
      this.open = moving(count); this.bend = moving(count);
      skin.setAttribute("position", new T.BufferAttribute(at, 3)); skin.setAttribute("normal", new T.BufferAttribute(m.normal, 3)); skin.setAttribute("light", new T.BufferAttribute(m.light, 1));
      skin.setAttribute("open", this.open); skin.setAttribute("bend", this.bend);
      for (let i = 0; i < m.faces.length; i += 4) {
        const f = m.faces.subarray(i, i + 4);
        tri.push(f[0], f[1], f[2], f[0], f[2], f[3]);
        for (let k = 0; k < 4; k++) {
          const a = Math.min(f[k], f[(k + 1) % 4]), b = Math.max(f[k], f[(k + 1) % 4]), key = a * count + b;
          if (seen.has(key)) continue;
          seen.add(key);
          const long = Math.hypot(at[a * 3] - at[b * 3], at[a * 3 + 1] - at[b * 3 + 1], at[a * 3 + 2] - at[b * 3 + 2]);
          gap[a] += long; gap[b] += long; many[a]++; many[b]++;
          wires.push(a, b);
          if (at[a * 3] < 0.12 && at[b * 3] < 0.12) wire.push(a, b);   // a little past the middle: the head turns, the middle line does not
        }
      }
      for (let i = 0; i < count; i++) { gap[i] /= many[i] || 1; if (at[i * 3] < 0.12) left.push(i); }
      skin.setIndex(tri);
      const face = add(new T.Mesh(skin, part(SKIN_V, SKIN_F, {}, { depthWrite: true, blending: T.NormalBlending, polygonOffset: true, polygonOffsetFactor: 1.5, polygonOffsetUnits: 2 })), 1);

      // the left half: a fine net of lines and points; all of it for both halves (step 753)
      const nets = this._nets = [];
      for (const [Kind, index, all, dots, order] of [[T.LineSegments, wire, wires, 0, 2], [T.Points, left, Array.from({ length: count }, (_, i) => i), 1, 3]]) {
        const g = new T.BufferGeometry();
        for (const n of ["position", "normal", "open", "bend"]) g.setAttribute(n, skin.getAttribute(n));
        g.setAttribute("gap", new T.BufferAttribute(gap, 1)); g.setIndex(all); const whole = g.index; g.setIndex(index);
        nets.push({ o: add(new Kind(g, part(NET_V, NET_F, { dots: { value: dots } })), order), half: g.index, whole });
      }

      // the lines a face is read by, the net between the landmarks, and the landmarks
      this.at = new Float32Array(m.points * 3);
      const strips = this._tied = [];
      for (let i = 0; i < m.lines.length; i += 3) { const [c, a, line, halo, half] = COAT[m.lines[i + 2]]; strips.push([m.lines[i], m.lines[i + 1], [...c, a], [line, halo, half]]); }
      // a stroke that starts or ends on the middle of the face goes on, mirrored: turned, the head takes its middle aside, and the stroke
      // still reaches the middle line of the picture, where it is cut like the rest
      const restX = (i) => onSkin(m.corners, m.ties, i, 0, at) + m.ties[i * 5 + 2];
      for (let k = 0, from = 0, count = m.lines.length / 3; k < count; k++) {
        if (k + 1 < count && m.lines[k * 3 + 3] === m.lines[k * 3 + 1] && m.lines[k * 3 + 5] === m.lines[k * 3 + 2]) continue;   // the stroke goes on
        const stroke = strips.slice(from, from = k + 1);
        if (stroke[0][3][2] === 1 && [stroke[0][0], stroke[stroke.length - 1][1]].some((i) => Math.abs(restX(i)) < 0.005)) strips.push(...stroke.map((s) => [...s, -1]));
      }
      this.lines = add(this._strips(strips.map(([, , tint, size]) => [[0, 0, 0], [0, 0, 0], tint, size]), part(LINE_V, LINE_F, { show: { value: 1 } }, BRIGHT)), 4);
      // the left half's lines and their mirror image (step 753); the outline stops just before the middle of the crown and goes on there to its mirror image
      const lefts = strips.filter((s) => s[3][2] === -1), ends = lefts.flatMap((s) => [s[0], s[1]]), last = (i) => onSkin(m.corners, m.ties, i, 1, at) > 0.9 && ends.filter((e) => e === i).length === 1;
      this._pairs = lefts.flatMap((s) => [[...s, 1], [...s, -1], ...[s[0], s[1]].filter(last).map((i) => [i, i, s[2], s[3], 1, -1])]);
      this.pairs = add(this._strips(this._pairs.map(([, , tint, [line, halo]]) => [[0, 0, 0], [0, 0, 0], tint, [line, halo, 0]]), part(LINE_V, LINE_F, { show: { value: 1 } }, BRIGHT)), 4);
      this._wiring(m, at, part, add);
      const dots = new T.BufferGeometry(), big = [], tint = [];
      for (const v of m.look) { big.push(v % 100); tint.push(...[GREEN, CYAN, DIM][Math.floor(v / 100)], 1); }
      this.dots = moving(m.nodes);
      dots.setAttribute("position", this.dots); dots.setAttribute("big", new T.Float32BufferAttribute(big, 1)); dots.setAttribute("tint", new T.Float32BufferAttribute(tint, 4));
      const marks = add(new T.Points(dots, part(NODE_V, NODE_F, {}, { depthTest: false, blending: T.NormalBlending })), 6);

      // the eyes of the normal head: a machine in the dark socket on the left, a human eye on the right
      const eye = add(new T.Mesh(new T.SphereGeometry(1, 40, 28), part(EYE_V, EYE_F, {}, { depthWrite: true, transparent: false, blending: T.NoBlending })), 0);
      eye.position.set(EYE.x, EYE.y, EYE.z); eye.scale.set(EYE.r, EYE.r, 0.148);
      this._machine(part, add);
      this._lookL = new T.Vector2();   // the left eye of the plain face (step 750), at the place of the machine; it looks the same way as the right one
      const twin = add(new T.Mesh(eye.geometry, part(EYE_V, EYE_F, { look: { value: this._lookL } }, { depthWrite: true, transparent: false, blending: T.NoBlending })), 0);
      twin.position.set(-EYE.x, EYE.y, EYE.z); twin.scale.copy(eye.scale);

      // the frame around the right eye: faint at rest, bright while he listens or thinks
      const bar = (list, x0, y0, x1, y1, c, a, line, halo) => list.push([[...sheet(x0, y0), 0.5], [...sheet(x1, y1), 0.5], [...c, a], [line, halo, 0]]);
      const frame = [], LIME = [0.42, 0.95, 0.55];
      for (const [x, s] of [[648, 1], [795, -1]]) for (const [y, v] of [[226, 1], [357, -1]]) { bar(frame, x - s * 1.5, y, x + s * 34, y, CYAN, 1, 3.4, 12); bar(frame, x, y, x, y + v * 34, CYAN, 1, 3.4, 12); }
      for (const y of [235, 349]) bar(frame, 657, y, 785, y, LIME, 0.85, 2.4, 9);
      for (const x of [658, 784]) bar(frame, x, 235, x, 349, LIME, 0.85, 2.4, 9);
      // at the depth of the eye, so that it turns as one with it; drawn that much smaller, seen from the front it is where it was
      const front = 0.97, q = (12.79 - front) / 12.29, cy = 1 - 318.5 / 324, near = ([x, y]) => [x * q, cy + (y - cy) * q, front];   // 12.79: the camera's distance
      this.frame = add(this._strips(frame.map(([p0, p1, tint, size]) => [near(p0), near(p1), tint, size]), part(LINE_V, LINE_F, { show: this.uniforms.aim }, BRIGHT)), 5);

      // what does not turn with the head: the line in the middle
      const fixed = [], stands = new T.Group();
      for (const [y0, y1, c, a, w, g] of [[-60, 28, [0.40, 0.36, 0.8], 0.45, 1.5, 0], [28, 200, [0.24, 0.62, 0.72], 0.8, 2, 10], [200, 470, [0.30, 0.86, 0.95], 1, 2.6, 18], [470, 679, [0.34, 0.72, 1], 0.9, 2.4, 16], [679, 780, [0.2, 0.5, 0.6], 0.5, 1.5, 0]]) bar(fixed, 603, y0, 603, y1, c, a, w, g);
      add(this._strips(fixed, part(LINE_V, LINE_F, { show: { value: 1 } }, BRIGHT)), 7, stands);
      this.scene.add(this.group, stands);
      const home = this.machine.parent, other = add(home.clone(), 0);   // the machine in the right socket (step 753): the mirror image of the left one
      other.position.x = EYE.x; other.scale.x = -1;
      this.machine2 = other.children[home.children.indexOf(this.machine)]; this.ember2 = this.machine2.children.find((o) => o.isPointLight);
      // what is drawn in each view; the shaders have the rest of the difference (the uniforms me and you)
      const net = nets.map((n) => n.o);
      this._shown = { normal: [face, ...net, home, this.lines, this.net, marks, eye, this.frame, stands], me: [face, eye, twin], you: [face, ...net, home, other, this.pairs] };
      this._parts = [...new Set(Object.values(this._shown).flat())];
      this.show("normal");
      this.camera.position.set(0, 1 - 318.5 / 324, 13);
      this.pose({});
    }
    // The mechanical eye, all of it made here: a steel bowl, a housing on radial rods with sleeves and struts, and the lens. Real metal: it
    // mirrors a small studio of three lamps, and the red light of the lens falls on it
    _machine(part, add) {
      const T = this.T, home = new T.Group(), look = this.machine = new T.Group();
      home.position.set(-EYE.x, EYE.y, EYE.z); this.group.add(home); home.add(look);
      look.position.set(-AHEAD * (EYE.r / 0.161), -0.0142 * (EYE.r / 0.161), 0);   // in the middle of the eye opening, as the human eyes (draw)
      let mirror = null;
      try {
        const studio = new T.Scene(), pm = new T.PMREMGenerator(this.renderer);
        for (const [x, y, z, w, h, c, k] of [[-3, 4, 3, 3, 2, 0xdfeaff, 7], [4, 1, 2, 1, 4, 0x4fb8c8, 3], [-4, -2, 1, 1, 3, 0x7a6cff, 2], [0, -4, 3, 4, 1, 0x8a2020, 2]]) {
          const lamp = new T.Mesh(new T.PlaneGeometry(w, h), new T.MeshBasicMaterial({ color: new T.Color(c).multiplyScalar(k), side: T.DoubleSide }));
          lamp.position.set(x, y, z); lamp.lookAt(0, 0, 0); studio.add(lamp);
        }
        this.mirror = pm.fromScene(studio, 0.02); mirror = this.mirror.texture; pm.dispose();
        studio.traverse((o) => { if (o.geometry) { o.geometry.dispose(); o.material.dispose(); } });
      } catch (e) { /* the metal is then lit by the lamps alone */ }
      const tinted = (material) => { material.onBeforeCompile = (s) => { s.uniforms.eyeCol = this.uniforms.eyeCol; s.fragmentShader = HUE + s.fragmentShader.replace("#include <dithering_fragment>", "#include <dithering_fragment>\n gl_FragColor.rgb = hue(gl_FragColor.rgb);"); }; return material; };   // the red on the metal
      const metal = (color, roughness, more) => tinted(new T.MeshStandardMaterial(Object.assign({ color, roughness, metalness: mirror ? 0.95 : 0.4, envMap: mirror, envMapIntensity: 1.5 }, more)));
      const steel = metal(0xc3ccd2, 0.24, { side: T.DoubleSide }), dark = metal(0x4a545c, 0.42), up = new T.Vector3(0, 1, 0), P = (r, a, z) => new T.Vector3(r * Math.cos(a), r * Math.sin(a), z);
      const many = (geometry, material, list) => {   // one draw for all of a kind
        const o = new T.InstancedMesh(geometry, material, list.length), t = new T.Object3D();
        list.forEach(([from, to, r], i) => { const d = to.clone().sub(from), l = d.length(); t.position.copy(from).addScaledVector(d, 0.5); t.quaternion.setFromUnitVectors(up, d.normalize()); t.scale.set(r, l, r); t.updateMatrix(); o.setMatrixAt(i, t.matrix); });
        return add(o, 0, look);
      };
      add(new T.Mesh(new T.SphereGeometry(0.152, 32, 20), metal(0x12161a, 0.5, { side: T.BackSide, envMapIntensity: 0.12 })), 0, home);
      const turned = (points, material) => { const g = new T.LatheGeometry(points.map(([r, z]) => new T.Vector2(r, z)), 56); g.rotateX(Math.PI / 2); return add(new T.Mesh(g, material), 0, look); };
      turned([[0.0425, 0.096], [0.0438, 0.1055], [0.0465, 0.109], [0.0495, 0.1085], [0.0515, 0.105], [0.052, 0.099], [0.0548, 0.097], [0.0552, 0.084], [0.0528, 0.082], [0.053, 0.064], [0.060, 0.06], [0.061, 0.04]], steel);
      turned([[0.078, 0.052], [0.081, 0.057], [0.084, 0.052], [0.081, 0.047], [0.078, 0.052]], dark);
      turned([[0.110, 0.030], [0.114, 0.037], [0.119, 0.030], [0.114, 0.023], [0.110, 0.030]], steel);
      const rod = new T.CylinderGeometry(1, 1, 1, 10), rods = [], sleeves = [], ribs = [], struts = [], studs = [], N = 18;
      for (let i = 0; i < N; i++) {
        const a = (i + 0.5) / N * 2 * Math.PI, on = (k, off) => P(0.054 + 0.086 * k, a + (off || 0), 0.088 - 0.058 * k);
        rods.push([on(0), on(1), i % 3 ? 0.0021 : 0.0030]);
        if (i % 3 === 0) { sleeves.push([on(0.30), on(0.66), 0.0052]); for (let k = 0; k < 6; k++) ribs.push([on(0.33 + k * 0.058), on(0.35 + k * 0.058), 0.0066]); }
        else if (i % 3 === 1) struts.push([on(0.52), on(0.86, 2 * Math.PI / N), 0.0014], [on(0.30, 0.10), on(0.95, 0.10), 0.0011]);
        const s = P(0.0535, a + Math.PI / N, 0.0905); studs.push([s, s.clone().add(P(0.0052, a + Math.PI / N, 0)), 0.0030]);
        const j = on(0.99); studs.push([j, j.clone().add(new T.Vector3(0, 0, 0.007)), 0.0048]);
      }
      many(rod, steel, rods.concat(studs, ribs)); many(rod, dark, sleeves.concat(struts));
      const glass = new T.SphereGeometry(0.068, 40, 14, 0, 2 * Math.PI, 0, Math.asin(0.043 / 0.068)); glass.rotateX(Math.PI / 2); glass.translate(0, 0, 0.0455);
      add(new T.Mesh(glass, part(LENS_V, LENS_F, {}, { depthWrite: true, transparent: false, blending: T.NoBlending })), 0, look);
      const halo = add(new T.Mesh(new T.PlaneGeometry(0.9, 0.9), part(HALO_V, HALO_F, {}, { depthTest: false })), 4, home); halo.position.z = 0.16;
      this.ember = new T.PointLight(0xff1408, 1, 0.42, 1.4); this.ember.position.set(0, 0, 0.135); look.add(this.ember);
      const key = new T.DirectionalLight(0xe6efff, 0.7); key.position.set(-2, 3, 4); this.scene.add(key);
    }
    // the view: "normal"; "me", the whole head as the plain face (step 750); "you", the whole head as its left half, with the net, its lines
    // and the machine on both halves (step 753). The same skin and light, only what is shown changes
    show(view) {
      if (view === this.view) return;
      this.view = view;
      this.uniforms.me.value = view === "me" ? 1 : 0; this.uniforms.you.value = view === "you" ? 1 : 0;
      for (const o of this._parts) o.visible = this._shown[view].includes(o);
      for (const n of this._nets) n.o.geometry.setIndex(view === "you" ? n.whole : n.half);
      this._was.fill(-1);   // what is not shown was not moved meanwhile: the next pose() does
    }
    get plain() { return this.view === "me"; }
    get dotted() { return this.view === "you"; }
    me(on) { this.show(on ? "me" : this.dotted ? "you" : "normal"); }   // one view on or off, whatever the other is
    you(on) { this.show(on ? "you" : this.plain ? "me" : "normal"); }
    eye(rgb) { this.uniforms.eyeCol.value.set(...rgb); }
    // which pairs of landmarks may be linked, worked out once, and the slots the links are drawn from
    _wiring(m, skin, part, add) {
      const T = this.T, count = m.nodes, had = m.net.length / 3, size = had + SPARE;
      const rest = (i) => [0, 1].map((c) => onSkin(m.corners, m.ties, i, c, skin) + m.ties[i * 5 + 2 + c]);
      const at = Array.from({ length: count }, (_, i) => rest(i)), near = at.map(() => new Set()), own = new Map();
      for (let i = 0; i < had; i++) { const a = m.net[i * 3], b = m.net[i * 3 + 1]; near[a].add(b); near[b].add(a); own.set(Math.min(a, b) * count + Math.max(a, b), i); }
      const side = (p, q, r) => (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]);
      const cross = (p, q, r, t) => side(p, q, r) * side(p, q, t) < 0 && side(r, t, p) * side(r, t, q) < 0;
      const away = (p, q, r) => { const x = q[0] - p[0], y = q[1] - p[1], k = Math.max(0, Math.min(1, ((r[0] - p[0]) * x + (r[1] - p[1]) * y) / (x * x + y * y || 1))); return Math.hypot(p[0] + x * k - r[0], p[1] + y * k - r[1]); };
      const box = [[0.17, 0.015], [0.56, 0.015], [0.56, 0.367], [0.17, 0.367]], eye = (p) => [(p[0] - RIM[0]) / 0.165, (p[1] - RIM[1]) / 0.095];   // the frame around the right eye, and the eye
      const fits = (a, b) => {   // a new link: short, not over the eye or its frame, not through a third landmark
        const p = at[a], q = at[b], far = Math.hypot(p[0] - q[0], p[1] - q[1]);
        if (far > 0.34 && !(far <= 0.45 && [...near[a]].some((n) => near[b].has(n)))) return false;
        return !box.some((r, i) => cross(p, q, r, box[(i + 1) % 4])) && away(eye(p), eye(q), [0, 0]) > 1 && !at.some((r, i) => i !== a && i !== b && away(p, q, r) < 0.03);
      };
      const pairs = [], first = new Int16Array(had);
      for (let a = 0; a < count; a++) for (let b = a + 1; b < count; b++) {
        const i = own.get(a * count + b);
        if (i !== undefined) first[i] = pairs.length; else if (!fits(a, b)) continue;
        pairs.push([a, b]);
      }
      const all = pairs.length, over = new Uint8Array(all * all);
      pairs.forEach(([a, b], i) => pairs.forEach(([c, d], j) => { over[i * all + j] = a !== c && a !== d && b !== c && b !== d && cross(at[a], at[b], at[c], at[d]) ? 1 : 0; }));
      const degree = Uint8Array.from(near, (s) => s.size), most = degree.map((d) => Math.max(d, BUSY)), fixed = new Uint8Array(size);
      const chain = STILL.map((p) => at.reduce((best, q, i) => (Math.hypot(q[0] - p[0], q[1] - p[1]) < Math.hypot(at[best][0] - p[0], at[best][1] - p[1]) ? i : best), 0));
      chain.slice(1).forEach((b, i) => {   // a link that stays keeps its slot and leaves its dots as free as before for new ones
        const a = chain[i], link = own.get(Math.min(a, b) * count + Math.max(a, b));
        if (link !== undefined) { fixed[link] = 1; most[a]++; most[b]++; }
      });
      const w = this.wires = { had, size, all, over, first, pairs: Uint16Array.from(pairs.flat()), slot: new Int16Array(size), way: new Int8Array(size), fade: new Float32Array(size), kind: new Uint8Array(size),
        used: new Uint8Array(all), links: new Uint8Array(count), least: degree.map((d) => Math.min(2, d)), most, fixed, wait: GAP[0], changed: false };
      const mesh = this._strips(Array.from({ length: size }, () => [[0, 0, 0], [0, 0, 0], [...PALE, 0], [1.7, 0, 1]]), part(LINE_V, LINE_F, { show: { value: 1 } }, this._bright));
      for (const n of ["position", "to", "tint"]) mesh.geometry.getAttribute(n).setUsage(T.DynamicDrawUsage);
      this.net = add(mesh, 4);
      this._asBuilt();
    }
    _asBuilt() {   // the net of head.bin
      const w = this.wires, m = this.m;
      w.used.fill(0); w.links.fill(0); w.way.fill(0); w.fade.fill(0); w.slot.fill(-1); w.wait = GAP[0]; w.changed = false;
      for (let k = 0; k < w.had; k++) { this._link(k, w.first[k], m.net[k * 3 + 2]); w.fade[k] = 1; }
      for (let k = 0; k < w.size; k++) this._shade(k);
    }
    _count(pair, delta) {   // the links of the two landmarks of a pair
      const w = this.wires;
      w.links[w.pairs[pair * 2]] += delta; w.links[w.pairs[pair * 2 + 1]] += delta;
    }
    _link(k, pair, kind) {
      const w = this.wires;
      w.slot[k] = pair; w.kind[k] = kind; w.used[pair] = 1; this._count(pair, 1);
      this._ends(k);
    }
    _ends(k) {   // the strip of slot k between its two landmarks, where they are now
      const w = this.wires, pair = w.slot[k], p = this.at, g = this.net.geometry, from = g.getAttribute("position"), to = g.getAttribute("to");
      if (pair < 0) return;
      const a = w.pairs[pair * 2] * 3, b = w.pairs[pair * 2 + 1] * 3;
      for (let v = k * 12, e = v + 12; v < e; v += 3) for (let c = 0; c < 3; c++) { from.array[v + c] = p[a + c]; to.array[v + c] = p[b + c]; }
      from.needsUpdate = to.needsUpdate = true;
    }
    _shade(k) {
      const w = this.wires, tint = this.net.geometry.getAttribute("tint"), f = w.fade[k], v = ALPHA[w.kind[k]] * f * f * (3 - 2 * f);
      for (let i = k * 16 + 3; i < k * 16 + 16; i += 4) tint.array[i] = v;
      tint.needsUpdate = true;
    }
    _change() {   // one link starts to go and another starts to come; neither when there is no good pair
      const w = this.wires;
      let free = -1, old = -1;
      for (let k = 0; k < w.size; k++) if (w.slot[k] < 0) { free = k; break; }
      if (free < 0) return;
      for (let i = 0, k = Math.floor(Math.random() * w.size); i < w.size && old < 0; i++, k = (k + 1) % w.size) {
        const pair = w.slot[k];
        if (pair < 0 || w.fixed[k] || w.way[k] || w.links[w.pairs[pair * 2]] <= w.least[w.pairs[pair * 2]] || w.links[w.pairs[pair * 2 + 1]] <= w.least[w.pairs[pair * 2 + 1]]) continue;
        old = k;
      }
      if (old < 0) return;
      w.way[old] = -1; this._count(w.slot[old], -1);
      for (let over = 1; over <= 2; over++) for (let i = 0, c = Math.floor(Math.random() * w.all); i < w.all; i++, c = (c + 1) % w.all) {   // across as few other links as possible
        const a = w.pairs[c * 2], b = w.pairs[c * 2 + 1];
        if (w.used[c] || w.links[a] >= w.most[a] || w.links[b] >= w.most[b]) continue;
        let n = 0;
        for (let k = 0; k < w.size && n <= over; k++) if (w.slot[k] >= 0 && w.way[k] >= 0) n += w.over[c * w.all + w.slot[k]];
        if (n > over) continue;
        this._link(free, c, w.kind[old]); w.way[free] = 1; w.changed = true;
        return;
      }
      w.way[old] = 0; this._count(w.slot[old], 1);
    }
    // past: seconds since the last picture. With reduce motion the net is the one of head.bin and stays
    rewire(past, calm) {
      if (this.view !== "normal") return;
      const w = this.wires;
      if (calm) { if (w.changed) this._asBuilt(); return; }
      for (let k = 0; k < w.size; k++) {
        if (!w.way[k]) continue;
        w.fade[k] = Math.min(1, Math.max(0, w.fade[k] + w.way[k] * past / FADE));
        this._shade(k);
        if (w.way[k] > 0 && w.fade[k] === 1) w.way[k] = 0;
        else if (w.way[k] < 0 && w.fade[k] === 0) { w.way[k] = 0; w.used[w.slot[k]] = 0; w.slot[k] = -1; }
      }
      if ((w.wait -= past) <= 0) { w.wait = GAP[0] + GAP[1] * Math.random(); this._change(); }
    }
    _strips(list, material) {
      const T = this.T, g = new T.BufferGeometry(), a = { position: [], to: [], corner: [], tint: [], size: [] }, index = [];
      list.forEach(([p, q, tint, size], i) => {
        for (const c of [[0, -1], [0, 1], [1, -1], [1, 1]]) { a.position.push(...p); a.to.push(...q); a.corner.push(...c); a.tint.push(...tint); a.size.push(...size); }
        index.push(i * 4, i * 4 + 1, i * 4 + 2, i * 4 + 2, i * 4 + 1, i * 4 + 3);
      });
      for (const k in a) g.setAttribute(k, new T.Float32BufferAttribute(a[k], { corner: 2, tint: 4 }[k] || 3));
      g.setIndex(index);
      material.side = T.DoubleSide;
      return new T.Mesh(g, material);
    }
    // the units of the rig, by name, 0 to MOST; the skin, the lines and the landmarks follow. Nearly the same face is not worked out twice,
    // but a unit that goes back to nothing always gets there
    pose(want) {
      let same = true;
      for (let i = 0; i < RIG.length; i++) {
        const v = this.weights[i] = Math.min(MOST, Math.max(0, want[RIG[i]] || 0));
        if (Math.abs(v - this._was[i]) > SEEN || (!v && this._was[i])) same = false;
      }
      if (same) return;
      this._was.set(this.weights);
      const { m, open, bend } = this, o = open.array, b = bend.array;
      o.fill(0); b.fill(0);
      for (let u = 0; u < m.rig.length; u++) {
        const w = this.weights[u];
        if (!w) continue;
        const { id, dp, dn } = m.rig[u];
        for (let i = 0, k = 0; i < id.length; i++) for (let c = id[i] * 3, e = c + 3; c < e; c++, k++) { o[c] += dp[k] * w; b[c] += dn[k] * w; }
      }
      open.needsUpdate = bend.needsUpdate = true;
      if (this.view === "me") return;   // only the skin and the eyes are seen
      const p = this.at, s = m.at;
      for (let i = 0; i < m.points; i++) for (let c = 0; c < 3; c++) p[i * 3 + c] = onSkin(m.corners, m.ties, i, c, s, o) + m.ties[i * 5 + 2 + c];
      const [lines, tied] = this.view === "you" ? [this.pairs, this._pairs] : [this.lines, this._tied], from = lines.geometry.getAttribute("position"), to = lines.geometry.getAttribute("to");
      for (let i = 0; i < tied.length; i++) {
        const stroke = tied[i], side = stroke[4] || 1;   // [5]: the side of its end, when that is another one
        for (let k = 0; k < 4; k++) for (let c = 0; c < 3; c++) { from.array[(i * 4 + k) * 3 + c] = strokeEnd(p, stroke[0], c, side); to.array[(i * 4 + k) * 3 + c] = strokeEnd(p, stroke[1], c, stroke[5] || side); }
      }
      from.needsUpdate = to.needsUpdate = true;
      if (this.view !== "normal") return;   // the landmarks and the links between them are on the normal head only
      this.dots.array.set(p.subarray(0, m.nodes * 3)); this.dots.needsUpdate = true;
      for (let k = 0; k < this.wires.size; k++) this._ends(k);
    }
    size(w, h) {
      if (!w || !h) return;
      const ratio = Math.min(2, window.devicePixelRatio || 1), k = scale(w, h);
      this.renderer.setPixelRatio(ratio);
      this.renderer.setSize(w, h, false);
      this.camera.aspect = w / h;
      this.camera.position.z = 0.5 + h / k / 324 / 2 / Math.tan(Math.PI / 36);
      this.camera.updateProjectionMatrix();
      this.uniforms.room.value.set(w * ratio, h * ratio);
      this.uniforms.unit.value = ratio * k;
    }
    // two coloured lamps in the room, one to each side of the head: they stand still, their colour goes round the hue circle.
    // how (step 733, lampsFor): {rgb} holds both in one colour, {level} 0 to 1 is their strength; without it the circle at full strength
    lamps(t, how) {
      const hue = (0.55 + t / 8) % 1, { rgb, level = 1 } = how || {}, l = this.uniforms.lampL.value, r = this.uniforms.lampR.value;
      if (rgb) { l.setRGB(rgb[0] / 255, rgb[1] / 255, rgb[2] / 255); r.copy(l); }
      else { l.setHSL(hue, 1, 0.5); r.setHSL((hue + 0.3) % 1, 1, 0.5); }
      l.multiplyScalar(level); r.multiplyScalar(level);
    }
    draw(glow, scan, aim, turn, nod, look, red, iris, tilt = 0, air = 0) {   // red: the light of the mechanical eye, 0 to 1; iris: 0 open, 1 small; air: how full his lungs are (step 751)
      const u = this.uniforms;
      u.red.value = red; u.iris.value = iris; this.ember.intensity = this.ember2.intensity = 0.1 + 1.15 * u.red.value;
      u.glow.value = glow; u.scan.value = scan; u.aim.value = aim;
      // the eyes, the same in every view (step 753): each in the middle of its eye opening, at the viewer, also when the head turns, and both to the same side
      const x = (look ? look[0] : 0) - turn * 0.1, y = (look ? look[1] : 0) + nod * 0.1;
      u.look.value.set(x + AHEAD, y - 0.0142); this._lookL.set(x - AHEAD, y - 0.0142);
      this.machine.rotation.set(-9 * y, 9 * x, 0); this.machine2.rotation.set(-9 * y, -9 * x, 0);   // the right one is mirrored: the other sign is the same side
      this.group.rotation.set(nod - LEAN * air, turn, tilt); this.group.position.y = RISE * air;
      this.renderer.render(this.scene, this.camera);
    }
    gone() {
      this.scene.traverse((o) => { if (o.geometry) o.geometry.dispose(); if (o.material) o.material.dispose(); });
      if (this.mirror) this.mirror.dispose();
      if (this.uniforms) this.uniforms.irisMap.value.dispose();   // not there when it was not built to its end
      this.renderer.dispose();
      try { this.renderer.forceContextLoss(); } catch (e) { /* already lost */ }
    }
  }

  // the lines of the wave: [how high, how strong]. At rest it is nearly flat: one line, as strong as the three together
  const WAVES = [[1, 1], [0.6, 0.45], [-0.5, 0.25]], LIVE_WAVE = [[1, 1]], REST_WAVE = [[1, 1.25]];

  // behind the head: circuit traces, streaks of light and specks, and arrows with ones and zeros. All of it stands still: only the head moves.
  // Drawn once per size, the same each time, on the sheet of the head
  const drawBack = (back, w, h, ratio) => {
    const k = scale(w, h), X0 = 603 - w / 2 / k, X1 = 603 + w / 2 / k, Y0 = 348.5 - h / 2 / k, Y1 = 348.5 + h / 2 / k;
    let seed = 7;
    const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
    back.width = Math.round(w * ratio); back.height = Math.round(h * ratio);
    const g = back.getContext("2d");
    if (!g || !w || !h) return;
    g.setTransform(ratio * k, 0, 0, ratio * k, -X0 * ratio * k, -Y0 * ratio * k);
    const path = (c, pts, ink, line) => { c.strokeStyle = ink; c.lineWidth = Math.max(line, 0.7 / k); c.beginPath(); pts.forEach(([x, y], i) => (i ? c.lineTo(x, y) : c.moveTo(x, y))); c.stroke(); };
    const dot = (c, x, y, r, ink, halo) => { c.fillStyle = ink; if (halo) { c.shadowColor = ink; c.shadowBlur = halo * k * ratio; } c.beginPath(); c.arc(x, y, r, 0, 7); c.fill(); c.shadowBlur = 0; };
    // soft light on both sides
    for (const [x, y, r, ink] of [[330, 330, 380, "62, 58, 170"], [880, 330, 330, "20, 100, 115"]]) { const s = g.createRadialGradient(x, y, 0, x, y, r); s.addColorStop(0, `rgba(${ink}, 0.09)`); s.addColorStop(1, `rgba(${ink}, 0)`); g.fillStyle = s; g.fillRect(X0, Y0, X1 - X0, Y1 - Y0); }
    // circuit traces in bundles: out from the head, a slanted step, on to the side
    const bundle = (s, y, n, gap, from, bend, step, end, ink) => { for (let i = 0; i < n; i++) {
      const x = (v) => 603 + s * v, yy = y + i * gap, b = bend - i * 5, to = end - i * 9;
      path(g, [[x(from), yy], [x(b), yy], [x(b + Math.abs(step)), yy + step], [x(to), yy + step]], `rgba(${ink}, 0.30)`, 1);
      if (i % 2 === 0) { g.beginPath(); g.arc(x(to + 3), yy + step, 3, 0, 7); g.stroke(); }
    } };
    const wide = Math.max(560, w / 2 / k - 12), grey = "96, 118, 150", teal = "70, 150, 150";
    bundle(-1, 268, 6, 10, 236, 400, -42, wide - 20, grey); bundle(-1, 352, 4, 13, 236, 330, 26, 520, grey); bundle(-1, 432, 7, 10, 210, 330, 46, 480, grey);
    bundle(1, 262, 5, 10, 262, 372, -62, 530, teal); bundle(1, 318, 4, 13, 262, 400, -34, wide - 60, teal); bundle(1, 420, 6, 11, 250, 380, 30, 470, teal);
    for (const [x, y, y1, y2] of [[336, 540, 505, 640], [351, 540, 500, 700], [367, 530, 495, 690]]) path(g, [[x, y2], [x, y], [x + 22, y - 24], [x + 22, y1 - 10]], `rgba(${grey}, 0.22)`, 1);
    path(g, [[453, Y0], [453, 60]], "rgba(110, 100, 200, 0.5)", 1); path(g, [[351, Y0], [351, 190]], "rgba(110, 120, 180, 0.2)", 1);
    // blocks and rows of points
    g.fillStyle = "rgba(120, 145, 180, 0.17)";
    for (let i = 0; i < 9; i++) { let x = 158; while (x < 212) { const l = 5 + rnd() * 16; g.fillRect(x, 180 + i * 6, l, 3); x += l + 4; } }
    for (let i = 0; i < 10; i++) { g.fillRect(281, 500 + i * 11, 17, 5); if (i % 2) g.fillRect(314, 510 + i * 9, 12, 4); g.fillRect(342, 516 + i * 9, 4, 5); }
    for (let i = 0; i < 6; i++) for (const y of [421, 440]) dot(g, 78 + i * 24, y, 4, `rgba(130, 150, 185, ${0.10 + 0.05 * (i % 3)})`);
    g.fillStyle = "rgba(80, 150, 150, 0.30)"; for (const x of [1072, 1092, 1112]) g.fillRect(x, 179, 9, 9);
    // streaks of light from the left
    for (const [y, a, b, ink, line] of [[157, 270, 430, "80, 150, 255", 1], [184, 216, 430, "190, 80, 255", 2], [277, 196, 410, "70, 170, 255", 2.4], [302, 236, 400, "60, 140, 255", 1.6], [324, 104, 400, "190, 80, 255", 1.8], [340, 300, 390, "90, 100, 255", 1], [531, 350, 420, "190, 80, 220", 1], [579, 240, 480, "180, 80, 255", 2.2], [590, 240, 460, "80, 130, 255", 1.6], [601, 286, 470, "70, 170, 255", 1.4]]) {
      const s = g.createLinearGradient(a, 0, b, 0); s.addColorStop(0, `rgba(${ink}, 0)`); s.addColorStop(0.75, `rgba(${ink}, 0.95)`); s.addColorStop(1, `rgba(${ink}, 0.5)`);
      g.shadowColor = `rgba(${ink}, 0.9)`; g.shadowBlur = 6 * k * ratio; g.fillStyle = s; g.fillRect(a, y - line / 2, b - a, line); g.shadowBlur = 0;
    }
    for (let i = 0; i < 46; i++) dot(g, X0 + rnd() * (380 - X0), 90 + rnd() * 440, 0.8 + 2.2 * rnd() ** 2, `rgba(${["110, 120, 255", "150, 175, 255", "215, 225, 255"][i % 3]}, ${0.35 + 0.6 * rnd()})`, 4);
    for (let i = 0; i < 40; i++) dot(g, 250 + rnd() * 125, 110 + rnd() * 420, 0.7 + 1.8 * rnd() ** 2, `rgba(${i % 2 ? "120, 130, 255" : "165, 185, 255"}, ${0.35 + 0.6 * rnd()})`, 4);
    for (let i = 0; i < 46; i++) dot(g, 850 + rnd() * (X1 - 850), 120 + rnd() * 480, 0.8 + 2.4 * rnd() ** 2, `rgba(${i % 3 ? "60, 235, 175" : "70, 215, 235"}, ${0.35 + 0.6 * rnd()})`, 4);
    // the corner at the lower right, and a dashed line above it
    for (let y = 458; y < 598;) { const l = 2 + rnd() * 18; path(g, [[817, y], [817, Math.min(598, y + l)]], "rgba(110, 215, 200, 0.55)", 1.5); y += l + 5; }
    path(g, [[796, 628], [817, 628], [817, 597]], "rgba(130, 235, 215, 0.95)", 2.6); path(g, [[742, 628], [796, 628]], "rgba(110, 215, 200, 0.5)", 1.2);
    g.fillStyle = "rgba(30, 120, 95, 0.6)"; g.fillRect(796, 605, 17, 19);
    // ones and zeros, and thin arrows
    g.font = "500 13px ui-monospace, Consolas, monospace"; g.textAlign = "center"; g.textBaseline = "middle";
    const digit = (x, y, a) => { g.fillStyle = `rgba(165, 235, 220, ${a})`; g.fillText(rnd() < 0.45 ? "0" : "1", x, y); };
    for (const [x, a, b] of [[861, 151, 276], [861, 440, 606], [891, 178, 336], [925, 195, 285], [925, 325, 405]]) for (let y = a; y <= b; y += 15) digit(x, y, y < a + 16 || rnd() < 0.2 ? 0.28 : 0.85);
    for (const [y, a, b] of [[320, 996, 1012], [336, 890, 925], [351, 880, 958], [351, 988, 990], [368, 898, 900], [368, 955, 1050], [384, 866, 892], [488, 918, 980]]) for (let x = a; x <= b; x += 12.5) digit(x, y, 0.8);
    for (const [x, y] of [[831, 526], [831, 544], [884, 544], [895, 516], [895, 545], [965, 471], [976, 471], [1013, 496]]) digit(x, y, 0.65);
    for (let i = 0; i < 6; i++) path(g, [[918 + i * 12, 497], [918 + i * 12, 545 + 32 * rnd()]], "rgba(90, 190, 175, 0.4)", 1);
    for (const [y, a, b, strong] of [[335, 905, 1052, 0.7], [368, 940, 1027, 0.7], [380, 868, 1178, 1], [413, 880, 1028, 0.6], [433.5, 920, 1128, 0.6]]) {
      const s = g.createLinearGradient(a, 0, b, 0); s.addColorStop(0, "rgba(60, 220, 215, 0.15)"); s.addColorStop(1, `rgba(75, 230, 215, ${strong})`);
      path(g, [[a, y], [b - 6, y]], s, 1.6); g.fillStyle = `rgba(75, 230, 215, ${strong})`; g.beginPath(); g.moveTo(b, y); g.lineTo(b - 13, y - 5.5); g.lineTo(b - 9, y); g.lineTo(b - 13, y + 5.5); g.fill();
    }
    for (const [x, y, r] of [[1037, 413, 4], [1135, 433.5, 3.5], [1085, 318, 4], [1146, 321, 3], [886, 128, 3], [958, 401, 2.5], [905, 414, 3]]) dot(g, x, y, r, "rgba(45, 235, 150, 0.95)", 8);
    path(g, [[850, 256], [876, 256]], "rgba(60, 235, 150, 0.9)", 2);
  };

  // ---------------------------------------------------------------------------------------------------------------- the page
  const CSS = `
    :host { display: block; min-width: 0; color: var(--text); font-family: var(--font-body); }
    * { box-sizing: border-box; }
    [hidden] { display: none !important; }
    .page { display: grid; gap: 14px; grid-template-columns: minmax(0, 1fr); grid-template-areas: "face" "say" "log"; }
    .box { position: relative; min-width: 0; background: var(--bg-panel); border: 1px solid var(--line); border-radius: var(--radius-lg); }
    .box::before, .box::after { content: ""; position: absolute; width: 10px; height: 10px; border: 0 solid var(--cyan-dim); pointer-events: none; }
    .box::before { top: -1px; left: -1px; border-width: 1.5px 0 0 1.5px; border-radius: var(--radius-lg) 0 0 0; }
    .box::after { bottom: -1px; right: -1px; border-width: 0 1.5px 1.5px 0; border-radius: 0 0 var(--radius-lg) 0; }
    .face { grid-area: face; display: flex; flex-direction: column; width: 100%; max-width: 60vh; aspect-ratio: 1; max-height: 60vh; justify-self: center; overflow: hidden;
      background: radial-gradient(ellipse 45% 60% at 40% 42%, rgba(70, 60, 220, calc(0.02 + 0.13 * var(--glow, 0))) 0%, transparent 100%),
        radial-gradient(ellipse 45% 60% at 62% 42%, rgba(20, 150, 170, calc(0.01 + 0.09 * var(--glow, 0))) 0%, transparent 100%), linear-gradient(to bottom, transparent 55%, rgba(2, 4, 8, 0.6) 100%), radial-gradient(ellipse 75% 80% at 50% 36%, #1b2430 0%, #111923 55%, #090e15 100%); }
    .stage { position: relative; flex: 1 1 0; min-height: 0; }
    .stage canvas { position: absolute; inset: 0; width: 100%; height: 100%; display: block; }
    .stage p { position: absolute; inset: 0; margin: 0; display: flex; align-items: center; justify-content: center; padding: 20px; text-align: center; font-size: 13px; color: var(--text-dim); }
    .wave { flex: 0 0 auto; width: 100%; height: 44px; display: block; filter: drop-shadow(0 0 6px rgba(0, 242, 254, 0.8)); }
    .state { flex: 0 0 auto; padding: 2px 0 14px; text-align: center; font-family: var(--font-display); font-size: 14px; font-weight: 700; letter-spacing: 0.42em; text-indent: 0.42em;
      text-transform: uppercase; color: var(--cyan); text-shadow: 0 0 12px var(--cyan-glow); }
    .me, .you, .me:hover:not(:disabled), .you:hover:not(:disabled) { position: absolute; top: 0; right: 0; z-index: 1; min-width: 0; width: 44px; height: 44px; padding: 8px 8px 0 0; align-items: flex-start; justify-content: flex-end; background: none; border: 0; }   /* the finger's room; what is seen is half of it */
    .you, .you:hover:not(:disabled) { right: auto; left: 0; padding: 8px 0 0 8px; justify-content: flex-start; }
    .you b { font-weight: inherit; transform: scaleX(0.78); }   /* three letters as high as those of ME, in the same room */
    .me span, .you span { width: 24px; height: 22px; display: flex; align-items: center; justify-content: center; letter-spacing: 0; background: var(--cyan-faint); border: 1px solid var(--cyan-dim); border-radius: 4px; }
    .me:hover span, .you:hover span { background: rgba(0, 242, 254, 0.16); }
    .me[aria-pressed="true"] span, .you[aria-pressed="true"] span { background: rgba(0, 242, 254, 0.24); border-color: var(--cyan); }
    .me:focus-visible, .you:focus-visible { outline: none; }
    .me:focus-visible span, .you:focus-visible span { outline: 2px solid var(--cyan); outline-offset: 2px; }
    .play { flex: 0 0 auto; align-self: center; height: 44px; padding: 0 22px; margin: 0 0 8px; }
    .state[data-s="idle"] { color: var(--cyan-dim); text-shadow: none; }
    .state.loading { color: var(--red); text-shadow: none; }
    .say { grid-area: say; padding: 12px; container-type: inline-size; }
    .row { display: flex; gap: 8px; flex-wrap: wrap; }
    .tools { flex: 1 1 100%; display: flex; gap: 8px; }
    .row + .row { margin-top: 8px; }
    input, select { flex: 1 1 100%; min-width: 0; height: 46px; padding: 0 14px; font: 16px var(--font-body); color: var(--text); background: rgba(0, 0, 0, 0.35); border: 1px solid var(--line-hot, var(--line)); border-radius: var(--radius); }
    select { cursor: pointer; text-overflow: ellipsis; }
    .ask .ai { flex: 1.4 1 0; max-width: max-content; padding: 0 6px; font: 700 12px var(--font-display); letter-spacing: 0.06em; text-transform: uppercase; color: var(--cyan); background: linear-gradient(var(--cyan-faint), var(--cyan-faint)) #0d1622; border-color: var(--cyan-dim); }
    option { background: #0d1622; color: #e6f1ff; }
    input::placeholder { color: #8496ad; }
    input:focus, select:focus { outline: none; border-color: var(--cyan); box-shadow: 0 0 0 1px var(--cyan-glow); }
    button { flex: 1 1 0; min-width: 48px; height: 46px; padding: 0 16px; display: inline-flex; align-items: center; justify-content: center; font: 700 12px var(--font-display); letter-spacing: 0.14em;
      text-transform: uppercase; color: var(--cyan); background: var(--cyan-faint); border: 1px solid var(--cyan-dim); border-radius: var(--radius); cursor: pointer; }
    button:hover:not(:disabled) { background: rgba(0, 242, 254, 0.16); }
    button:focus-visible { outline: 2px solid var(--cyan); outline-offset: 2px; }
    button:disabled { opacity: 0.4; cursor: default; }
    button svg { width: 22px; height: 22px; fill: currentColor; }
    .mic.on { color: #fff; background: rgba(255, 77, 109, 0.35); border-color: var(--red); }
    .small { flex: 1 1 0; padding: 0; color: #8fa2ba; background: none; border-color: var(--line-hot, var(--line)); }
    .small.on { color: var(--cyan); background: var(--cyan-faint); border-color: var(--cyan-dim); }
    .small.hot { color: var(--red); border-color: var(--red); }
    .small.on.rest { border-style: dashed; opacity: 0.6; }
    .small.on.asleep { background: none; border-style: dotted; opacity: 0.55; }
    .small.on.other { color: #ffb020; border-color: #ffb020; }
    .aloud { margin-top: 12px; padding-top: 12px; border-top: 1px solid rgba(255, 255, 255, 0.05); }
    .aloud input, .aloud select { height: 44px; font-size: 16px; }
    .aloud select, .aloud .to { flex: 1 1 100%; }
    .aloud .words { flex: 1 1 50%; }
    .aloud select { padding: 0 4px 0 8px; }   /* the first choice is long */
    .aloud button { flex: 0 0 auto; height: 44px; }
    .tray { display: flex; gap: 8px; margin-bottom: 8px; overflow-x: auto; }
    .chat-traypic { position: relative; flex: 0 0 auto; }
    .chat-traypic img { width: 72px; height: 72px; object-fit: cover; border-radius: var(--radius); display: block; }
    .chat-traypic button { position: absolute; top: 0; right: 0; min-width: 0; width: 28px; height: 28px; padding: 0; border-radius: 50%; font-size: 16px; color: #fff; background: rgba(0, 0, 0, 0.7); }
    .say.chat-drop::after { content: "Drop pictures here"; position: absolute; inset: 6px; z-index: 5; width: auto; height: auto; display: flex; align-items: center; justify-content: center;
      color: var(--cyan); background: rgba(5, 12, 20, 0.88); border: 1px dashed var(--cyan); border-radius: var(--radius); }
    .stop:not(:disabled) { color: var(--red); border-color: var(--red); background: rgba(255, 77, 109, 0.1); }
    .note { margin: 8px 2px 0; font-size: 13px; line-height: 1.4; color: var(--amber); overflow-wrap: anywhere; }
    .log { grid-area: log; display: flex; flex-direction: column; min-height: 0; height: min(60vh, 480px); }
    .top { flex: 0 0 auto; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; padding: 8px 10px 8px 16px; border-bottom: 1px solid rgba(255, 255, 255, 0.05); }
    .top button { flex: 0 0 auto; height: 44px; padding: 0 12px; }
    .sure { flex: 1 1 100%; display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 13px; line-height: 1.4; color: var(--red); }
    .sure span { flex: 1 1 100%; }
    .sure .yes { color: var(--red); border-color: var(--red); background: rgba(255, 77, 109, 0.1); }
    .log h2 { margin: 0; font: 700 12px var(--font-display); letter-spacing: 0.22em; text-transform: uppercase; color: var(--text); }
    .list { flex: 1 1 0; min-height: 0; margin: 0; padding: 12px 16px; list-style: none; overflow-y: auto; overscroll-behavior: contain; scrollbar-width: thin; scrollbar-color: var(--cyan-dim) transparent; }
    .list:focus-visible { outline: 1px solid var(--cyan); outline-offset: -2px; }
    .list li { padding: 0 0 12px 12px; margin: 0 0 12px; border-left: 2px solid rgba(0, 242, 254, 0.22); font-size: 14px; line-height: 1.45; overflow-wrap: anywhere; min-width: 0; }
    .list li.own { border-left-color: var(--cyan); }
    .list .none { border: 0; padding: 0; color: #8496ad; }
    .meta { font-family: var(--font-mono); font-size: 12px; color: #8fa2ba; }
    .meta b { color: var(--cyan); font-weight: 600; }
    .q { margin-top: 3px; color: var(--text); white-space: pre-wrap; }
    .a { margin-top: 3px; color: #9fe9f5; white-space: pre-wrap; }
    .a i { font-style: normal; font-size: 12px; letter-spacing: 0.1em; color: var(--cyan-dim); margin-right: 6px; }
    .bad { color: var(--red); }
    .list img { display: block; max-width: min(240px, 100%); max-height: 200px; margin-top: 6px; border-radius: var(--radius); }
    @media (max-width: 599px) { .ask .send, .ask .stop { flex: 0 0 auto; padding: 0 6px; letter-spacing: 0.06em; } .ask .mic { flex: 0 0 48px; padding: 0; } .ask .ai { margin-right: auto; } }   /* the words keep their room, the selector as wide as its longest name, or what is left */
    @media (min-width: 600px) {
      input { flex: 1 1 0; }
      button { flex: 0 0 auto; }
      .small { flex: 0 0 48px; }
      .tools { display: contents; }
      .aloud select { flex: 0 1 230px; }
      .aloud .to { flex: 0 1 150px; }
      .aloud .words { flex: 1 1 160px; }
    }
    @media (min-width: 600px) and (max-width: 1023px) { .ask .send, .ask .stop { padding: 0 8px; letter-spacing: 0.06em; } }
    @media (max-width: 699px) and (min-width: 600px) { .ask input { flex: 1 0 100%; } }
    @media (min-width: 1024px) { @container (max-width: 919px) { .ask input { flex: 1 0 100%; } } }   /* a narrow column: beside the selector and the buttons nothing of the words was left */
    @media (min-width: 700px) and (max-width: 1023px) {
      .aloud select { flex: 0 1 330px; }
      .aloud .to { flex: 0 1 120px; }
      .aloud .words { flex: 1 1 100px; }
      .page { grid-template-areas: "face" "log" "say"; }
      .page { --face: clamp(280px, calc(var(--room, 900px) - 520px), min(46vh, 520px)); }   /* the log keeps 350 px, the controls 170 */
      .face { max-width: none; aspect-ratio: auto; height: var(--face); }
      .log { height: clamp(350px, calc(var(--room, 900px) - var(--face) - 170px), 520px); }
      .list { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); column-gap: 18px; align-content: start; }
      .list .none { grid-column: 1 / -1; }
    }
    @media (min-width: 1024px) {
      .page { grid-template-columns: minmax(0, 66fr) minmax(0, 34fr); grid-template-rows: minmax(0, 1fr) auto; grid-template-areas: "face log" "say log"; height: max(440px, var(--room, 640px)); }
      .face { max-width: none; max-height: none; aspect-ratio: auto; height: 100%; }
      .log { height: auto; }
    }
    @media (max-width: 1023px) and (max-height: 499px) {   /* a phone on its side: the head stays readable, the rest is scrolled to */
      .face { max-width: none; max-height: none; aspect-ratio: auto; height: min(82vh, 520px); }
      .wave { height: 30px; }
      .state { padding-bottom: 8px; }
      .log { height: max(260px, 84vh); }
    }`;

  class VirtualAi extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" }).innerHTML = `<style>${CSS}</style>
        <div class="page">
          <section class="box face" aria-label="JARVIS">
            <div class="stage"><canvas class="back" aria-hidden="true"></canvas><canvas class="head" aria-hidden="true"></canvas><p hidden></p></div>
            <button class="you" type="button" aria-pressed="false" title="You: the whole head as a dotted net" hidden><span><b>You</b></span></button>
            <button class="me" type="button" aria-pressed="false" title="Me: the whole head as a plain face" hidden><span>Me</span></button>
            <canvas class="wave" aria-hidden="true"></canvas>
            <div class="state" role="status" data-s="idle">Idle</div>
            <button class="play" type="button" hidden>Play answer</button>
          </section>
          <section class="box say">
            <div class="tray" id="chat-tray" hidden></div>
            <form class="row ask"><input id="chat-input" type="text" autocomplete="off" enterkeyhint="send" aria-label="Command for JARVIS" placeholder="Ask or tell JARVIS">
              <select class="ai" aria-label="Assistant" title="Assistant" hidden></select><button class="send" type="submit">Send</button><button class="mic" type="button" aria-label="Speak" aria-pressed="false"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="${MIC}"/></svg></button>
              <button class="stop" type="button" disabled>Interrupt</button>
              <span class="tools"><input id="chat-file" type="file" accept="image/*" hidden>
                <button class="small" id="chat-pic" type="button" title="Send a picture (you can also paste or drop one)" aria-label="Send a picture"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8.5 13.5l2.5 3 3.5-4.5 4.5 6H5m16 1V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2z"/></svg></button>
                <button class="small voice" type="button" title="Spoken answers on or off" aria-label="Spoken answers"></button>
                <button class="small" id="chat-wake" type="button" aria-label="Hey JARVIS" aria-pressed="false"></button></span></form>
            <p class="note" role="status" hidden></p>
            <form class="row aloud"><select aria-label="Speaker" title="Speaker"></select><input class="to" type="text" autocomplete="off" aria-label="For whom" placeholder="For whom">
              <input class="words" type="text" autocomplete="off" enterkeyhint="send" aria-label="Say something" placeholder="Say something"><button type="submit">Announce</button></form>
          </section>
          <section class="box log"><div class="top"><h2>Conversation log</h2><button class="clean" type="button">Clean</button>
            <div class="sure" hidden><span>Delete all messages on every device? JARVIS forgets this conversation.</span><button class="no" type="button">Cancel</button><button class="yes" type="button">Yes, delete all</button></div></div>
            <ol class="list" tabindex="0" aria-label="Conversation log"></ol></section>
        </div>`;
      this.$ = (s) => this.shadowRoot.querySelector(s);
      this._box = this.$(".face"); this._stage = this.$(".stage"); this._wave = this.$(".wave"); this._ink = this._wave.getContext("2d");   // used for every picture
      this._own = [];         // this visit's own questions
      this._entries = null;   // the stored log
      this._mine = new Set(); // stored turns that are this tab's own questions
      this._skew = 0;         // ms: this device's clock minus Home Assistant's, as of the last push of the log
      this._run = null;       // the question that is being asked or answered
      this._state = "idle";
      this._level = 0; this._mouth = 0; this._glow = 0; this._aim = 0;
      this._raw = 0; this._lips = {}; this._moving = false;   // the voice as measured now; the mouth's shape
      this._face = {}; this._now = {}; this._look = [0, 0]; this._part = [0, 0, 0]; this._wide = 0; this._round = 0; this._blink = 0; this._gaze = { x: 0, y: 0, to: [0, 0], next: 0 };
      this._mood = "";        // the word for the newest answer, one of FACES
      this._talk = null;      // what he is saying: its sentences, their words and which one is now
      this._move = { nod: 0, tilt: 0, side: 1 }; this._nodAt = -9; this._lift = -9; this._slow = 0;
      this._stick = true;
      this._pipes = null; this._eye = null; this._eyeWant = EYES.own;
      this._eyes = null;      // {pipeline: colour name}, the choices; null until the server has sent them
      this._eyesSent = false; // the server has sent them; a log that was refused says nothing
      this._eyeTold = null;   // the head waits for its colour (_eyeWait)
      this.$(".ask").addEventListener("submit", (e) => { e.preventDefault(); this._send(); });
      this.$(".aloud").addEventListener("submit", (e) => { e.preventDefault(); this._announce(); });
      this.$(".aloud select").addEventListener("change", (e) => { this.panel._announceSpeaker = e.currentTarget.value; });
      this.$(".aloud select").addEventListener("focus", () => this._speakers(true));
      this.$(".ai").addEventListener("change", (e) => { this.panel._jhPrefSet(PICK, e.currentTarget.value); this._selected(); this.panel._wakeRepick(); });
      this.$(".ai").addEventListener("focus", () => this._pipeline().catch(() => {}));   // the list as it is now
      this.$(".voice").addEventListener("click", () => this._mute());
      this.$("#chat-wake").addEventListener("click", () => {
        if (Date.now() - (this.panel._wakeUnmuted || 0) < 1000) { this.panel._wakeUnmuted = 0; return; }   // the press woke the microphone
        this.panel._wakeSet(!this.panel._wakeOn, undefined, true);
      });
      const box = this.$("#chat-input"), again = () => { if (this.panel._wakeOn) setTimeout(() => this.panel._wakeSync(), 0); };   // Hey JARVIS rests while a question is typed
      for (const n of ["focus", "blur", "input"]) box.addEventListener(n, again);
      this.$(".say").addEventListener("pointerdown", (e) => { if (this.panel._wakeRest && e.target.closest("button")) this.panel._wakeGrace = Date.now() + 1000; }, true);
      this.$(".clean").addEventListener("click", () => this._sure(true));
      this.$(".no").addEventListener("click", () => this._sure(false));
      this.$(".yes").addEventListener("click", () => this._clean());
      this.$(".mic").addEventListener("click", () => this._speak());
      this.$(".stop").addEventListener("click", () => this.interrupt());
      this.$(".play").addEventListener("click", () => this._replay());
      for (const view in VIEWS) this.$("." + view).addEventListener("click", () => this._viewPress(view));
      this.$(".stage").addEventListener("click", () => { if (this._failed) this._start3d(); });
      this.$(".list").addEventListener("scroll", (e) => { this._stick = e.currentTarget.scrollTop < 40; }, { passive: true });   // at the top = following the newest
    }

    set hass(hass) {
      const first = !this._hass;
      this._hass = hass;
      this._selected(); this._viewShow();   // the login's choices may have just arrived
      if (this._states !== hass.states) { this._states = hass.states; this._follow(); this._lampsRead(); this._speakersSoon(); }
      const run = this._run;
      if (run && !(run.audio && run.playing) && hass.connected === false) { this._stopAudio(run); this._fail(run, "The connection to Home Assistant was lost"); }   // also a voice still loading
      if (first && this.isConnected) this._begin();
    }
    get hass() { return this._hass; }
    get busy() { return !!this._run; }   // Hey JARVIS on this page rests meanwhile (jarvis-panel.js _wakeBusy)

    connectedCallback() {
      if (this._on) { this._fit(); this._tail(); return; }   // put back after a redraw of the panel: everything goes on
      this._on = true;
      this._fitEv = () => { if (!this._fitting) this._fitting = requestAnimationFrame(() => { this._fitting = 0; this._fit(); }); };   // once per picture
      window.addEventListener("resize", this._fitEv);
      this._sizes = new ResizeObserver(this._fitEv);
      this._sizes.observe(this._stage);
      this._view = new IntersectionObserver((seen) => { this._away = !seen[seen.length - 1].isIntersecting; if (this._away) this._rest(); else this._wake(); });   // scrolled out of view: no pictures
      this._view.observe(this._box);
      this._motion = matchMedia("(prefers-reduced-motion: reduce)");
      this._still = this._motion.matches;
      this._motionEv = () => { this._still = this._motion.matches; this._wake(); };
      this._motion.addEventListener("change", this._motionEv);
      this._seenEv = () => { if (document.hidden) this._rest(); else { if (this._failed) this._start3d(); if (this._logBad) this._watchLog(); else this._paint(); this._wake(); } };   // painted again: "today" may be another day
      this._readyEv = () => {   // connected again: asked for anew, which brings what was missed
        if (!this._pipes) this._pipeline().then((p) => this._abilities(p), () => {});
        this._watchLog();
      };
      document.addEventListener("visibilitychange", this._seenEv);
      this._fit();
      this._start3d();
      if (this._hass) this._begin();
    }

    disconnectedCallback() { setTimeout(() => { if (!this.isConnected) this._leave(); }, 0); }   // a redraw puts it back at once

    _leave() {
      if (!this._on) return;
      this._on = false;
      this.interrupt();
      this._unwatchLog(); this._conn.removeEventListener("ready", this._readyEv); this._conn = null;
      clearTimeout(this._later); this._later = 0;
      this._rest();
      this._view.disconnect(); this._away = false;
      window.removeEventListener("resize", this._fitEv);
      document.removeEventListener("visibilitychange", this._seenEv);
      this._motion.removeEventListener("change", this._motionEv);
      this._sizes.disconnect();
      clearTimeout(this._again); this._again = 0; this._failed = 0;
      if (this._head) this._drop();
      if (this._audioCtx) { this._audioCtx.close().catch(() => {}); this._audioCtx = this._ear = null; }
      this._player = null; this._tapped = false;
      this._sats = null;
      cancelAnimationFrame(this._fitting); this._fitting = 0; this._size = "";
    }

    _begin() {
      this._pipeline().then((p) => this._abilities(p), () => {});
      this._voice(); this._speakers();
      if (this._conn) this._conn.removeEventListener("ready", this._readyEv);
      this._conn = this._hass.connection;
      this._conn.addEventListener("ready", this._readyEv);
      this._watchLog();
      this._follow();
    }

    // ------------------------------------------------------------------------------------------------ the lamps (step 733)
    // state: the OpenRGB light the server named (head_light), undefined when Home Assistant has none for it now. The integration tells
    // a colour only while the running mode can be given one (its effect "off": the steady Direct or Static mode); with an animated
    // effect the light is just on, without colour or brightness, and the lamps go round the circle
    static lampsFor(state) {
      if (!state || state.state !== "on") return { rgb: null, level: 0 };
      const a = state.attributes || {};
      return { rgb: a.rgb_color || null, level: a.brightness == null ? 1 : Math.min(1, Math.max(0, a.brightness / 255)) };
    }
    _lampsRead() {
      const id = this._light, state = id && this._hass && this._hass.states[id];
      if (id === this._lightWas && state === this._lightState) return;
      this._lightWas = id; this._lightState = state;
      this._lamps = id ? VirtualAi.lampsFor(state) : null;
      this._wake();   // with reduce motion nothing else draws it
    }

    // ------------------------------------------------------------------------------------------------ the state of the face
    _follow() {
      if (!this._on) return;
      const hass = this._hass || {}, states = hass.states || {};
      if (!this._sats || this._known !== hass.entities) {   // which entities are satellites: looked up again when Home Assistant's list of entities changes
        this._known = hass.entities;
        this._sats = [...new Set(Object.keys(hass.entities || {}).concat(Object.keys(states)))].filter((id) => id.startsWith("assist_satellite.")).sort();
      }
      let best = "idle", sign = "";
      for (const id of this._sats) {
        if (!states[id]) continue;
        const s = states[id].state;
        sign += id + s + " ";
        if (SATELLITE[s] && (best === "idle" || Object.keys(SATELLITE).indexOf(s) < Object.values(SATELLITE).indexOf(best))) best = SATELLITE[s];
      }
      if (sign === this._sign) return;   // nothing about a satellite changed
      if (best === "listening" && this._home !== best && !this._run) this._mood = "";
      this._home = best;
      this._sign = sign;
      this._show();
    }

    _show() {
      const s = (this._run && this._run.state) || (this.panel && this.panel._wakeHot && "listening") || this._home || "idle";
      this.$(".stop").disabled = !this._run;
      const mic = this.$(".mic"), rec = !!(this._run && this._run.mic);
      mic.classList.toggle("on", rec); mic.setAttribute("aria-pressed", String(rec));
      if (s !== this._state) {
        if (this._state === "speaking") this._moodEnd = performance.now() / 1000 + 2.5;
        this._state = s;
        this._gaze.next = 0;   // the eyes find their place for this state at once
        if (s === "speaking") this._talkStart();
        else if (s !== "idle") this._talk = null;
        const el = this.$(".state");
        el.dataset.s = s;
      }
      // step 748: the model of the asked assistant is still loading
      const el = this.$(".state"), loading = !!(this._run && this._run.loading), label = loading ? "Loading model" : STATES[s];
      el.classList.toggle("loading", loading);
      if (el.textContent !== label) el.textContent = label;
      this._wake();
    }

    // step 748: asked as the question is sent (jarvis/assistant_ready, step 711: false only when the assistant's own server says that
    // its model is not in memory). The line says so until the first sign of an answer, and never longer than 180 s.
    async _ready(run) {
      let r = null;
      try { r = await this._hass.callWS({ type: "jarvis/assistant_ready", pipeline: run.pipe }); } catch (e) { return; }   // not known: no line
      if (!r || r.ready !== false || run.answered || run.ended || this._run !== run) return;
      run.loading = true;
      run.loadTimer = setTimeout(() => this._answered(run), this._loadWait ?? 180000);
      this._show();
    }
    _answered(run) {
      run.answered = true;
      clearTimeout(run.loadTimer);
      if (!run.loading) return;
      run.loading = false;
      if (this._run === run) this._show();
    }

    // ------------------------------------------------------------------------------------------------ the picture
    // a browser may refuse WebGL, or a file may not arrive, for one load only: tried again after a while (AGAIN), when the tab is seen
    // again and on a click on the stage; the note stays until a try succeeds
    async _start3d() {
      clearTimeout(this._again); this._again = 0;
      if (!this._on || this._head || this._trying) return;
      this._trying = true;
      const p = this.$(".stage p");
      try {
        const [T, m] = await Promise.all([loadThree(), loadMesh(), this._eyeWait()]);
        if (!this._on || this._head) return;
        this._selected();   // the login's choice of assistant is known now
        const c = this._canvas();   // a canvas that was once refused is not used again
        this._head = new Head(T, c, m);
        this._viewShow();   // before its first picture
        if (this.panel && this.panel._jhPrefsReady) this.panel._jhPrefsReady.then(() => this._viewShow(), () => {});   // choices that come later than KNOWN
        c.addEventListener("webglcontextlost", (e) => e.preventDefault());   // so that the browser gives it back
        c.addEventListener("webglcontextrestored", () => { if (this._head && c === this.$(".head")) { this._drop(); this._start3d(); } });
        p.hidden = true;
        this._failed = 0;
        this._size = "";   // the new head has no size yet
        this._fit();
      } catch (e) {
        if (!this._on) return;
        p.textContent = "This browser cannot show the 3D head. Everything else on this page works.";
        p.hidden = false;
        const wait = AGAIN[this._failed || 0];
        this._failed = (this._failed || 0) + 1;
        if (wait) this._again = setTimeout(() => this._start3d(), wait);
      } finally { this._trying = false; }
    }
    _canvas() {   // a fresh one in place of the old
      const c = document.createElement("canvas");
      c.className = "head"; c.setAttribute("aria-hidden", "true");
      this.$(".head").replaceWith(c);
      return c;
    }
    _drop() { this._head.gone(); this._head = null; this._canvas(); this._viewShow(); }

    // ME (step 750) and YOU (step 753): the choice of this login, one of the two at most; without a 3D head there is nothing to switch
    get _headView() { return Object.keys(VIEWS).find((view) => this.panel && this.panel._jhPrefGet(VIEWS[view]) === true) || "normal"; }
    _viewPress(view) {   // on, which releases the other one, or off again
      const on = this._headView !== view;
      for (const each in VIEWS) this.panel._jhPrefSet(VIEWS[each], on && each === view);   // both are saved: another device may have saved the other one
      this._viewShow();
    }
    _viewShow() {   // the head and its buttons follow the choice
      const view = this._headView, head = this._head;
      if (view === this._viewWas && head === this._viewHead) return;   // asked with every change in the home
      this._viewWas = view; this._viewHead = head;
      for (const name in VIEWS) { const b = this.$("." + name); b.hidden = !head; b.setAttribute("aria-pressed", String(name === view)); }
      if (head) { head.show(view); this._wake(); }
    }

    _fit() {
      if (!this._on) return;
      const foot = this.panel && this.panel.shadowRoot && this.panel.shadowRoot.querySelector(".footer");
      this.style.setProperty("--room", Math.round(window.innerHeight - this.getBoundingClientRect().top - window.scrollY - (foot ? foot.offsetHeight + 16 : 0) - 20) + "px");
      const w = this._stage.clientWidth, h = this._stage.clientHeight, ww = this._wave.clientWidth, wh = this._wave.clientHeight, ratio = Math.min(2, window.devicePixelRatio || 1);
      const size = [w, h, ww, wh, ratio].join();
      if (size !== this._size) {   // the canvases are drawn and sized again only when something about them changed
        this._size = size;
        if (this._head) this._head.size(w, h);
        drawBack(this.$(".back"), w, h, ratio);
        this._wave.width = Math.round(ww * ratio); this._wave.height = Math.round(wh * ratio);
      }
      this._tail();
      this._wake();
    }

    _wake() { if (this._on && !this._away && !this._frame) this._frame = requestAnimationFrame((t) => this._tick(t)); }
    _rest() { cancelAnimationFrame(this._frame); this._frame = 0; clearTimeout(this._step); }

    _tick(ms) {
      this._frame = 0;
      if (!this._on) return;
      if (this._state === "idle" && !this._still && ms - (this._drawn || 0) < 30) { this._wake(); return; }   // at rest half the pictures are enough
      const past = Math.min(0.1, Math.max(0, ms - (this._drawn || ms)) / 1000);
      this._drawn = ms;
      const t = ms / 1000, s = this._state, run = this._run, calm = this._still;
      let level = 0;
      if (run && run.heard) {   // the voice that this browser plays
        const b = this._bytes || (this._bytes = new Uint8Array(this._ear.fftSize));
        this._ear.getByteTimeDomainData(b);
        let sum = 0;
        for (const v of b) sum += (v - 128) * (v - 128);
        level = Math.min(1, Math.sqrt(sum / b.length) / 34);
        const f = this._tones || (this._tones = new Uint8Array(this._ear.frequencyBinCount)), hz = this._audioCtx.sampleRate / this._ear.fftSize, part = this._part;
        part.fill(0);
        this._ear.getByteFrequencyData(f);
        for (let i = Math.ceil(150 / hz); i * hz < 6000; i++) part[i * hz < 550 ? 0 : i * hz < 2000 ? 1 : 2] += f[i];
        const all = part[0] + part[1] + part[2] + 1;
        this._wide = Math.min(1, 1.5 * part[2] / all); this._round = Math.min(1, Math.max(0, 3 * part[0] / all - 0.6));   // "ee" and "s" are high, "oo" is low
      } else if (run && run.mic) level = run.level || 0;
      else if (s === "speaking") level = Math.max(0, 0.42 + 0.34 * Math.sin(t * 11) * Math.sin(t * 3.1) + 0.22 * Math.sin(t * 17.3));   // a satellite speaks: from its state only
      else if (s === "listening") level = 0.3 + 0.12 * Math.sin(t * 5);
      this._raw = level;   // not eased: silence closes the mouth at once
      if (calm) level = s === "idle" ? 0 : 0.4;
      this._level += (level - this._level) * (calm ? 1 : 0.35);
      const glow = GLOW[s] + (s === "speaking" ? 0.65 : 0.3) * this._level;
      this._glow += (glow - this._glow) * (calm ? 1 : 0.12);
      const mouth = s === "speaking" && !calm ? this._level : 0;
      this._mouth += (mouth - this._mouth) * (calm ? 1 : 0.5);
      const lit = Math.round(this._glow * 100);
      if (lit !== this._lit) { this._lit = lit; this._box.style.setProperty("--glow", (lit / 100).toFixed(2)); }
      if (this._head) {
        const scan = s === "thinking" && !calm ? 1.2 - ((t * 0.7) % 1) * 2.4 : 9;
        this._aim += ((s === "listening" || s === "thinking" ? 1 : 0) - this._aim) * (calm ? 1 : 1 - Math.exp(-past / 0.1));   // the frame around the right eye
        this._look[0] = this._gaze.x; this._look[1] = this._gaze.y;
        this._head.pose(this._express(t, past, calm));
        this._head.rewire(past * LINES_PACE, calm);
        this._head.lamps(calm ? 0 : t, this._lamps);
        this._head.eye(this._eyeNow(past, calm));
        this._head.uniforms.pupil.value = this._widen(t, past, calm);
        this._head.draw(this._glow, scan, 0.42 + this._aim * (calm ? 0.58 : 0.5 + 0.08 * Math.sin(t * 6)), calm ? 0 : 0.07 * Math.sin(t * 0.45), calm ? 0 : 0.015 * Math.sin(t * 0.31) + this._move.nod, this._look, this._breath(t, past, calm), this._iris, this._move.tilt, this._air(past, calm));
      }
      this._drawWave(t, calm);
      if ((!calm || this._moving) && !document.hidden) this._wake();   // with reduce motion only the mouth goes on
    }

    // ------------------------------------------------------------------------------------------------ what he is saying (step 738)
    static sentences(text) { return sentences(text); }
    static hint(sentence) { return hint(sentence); }
    static timeline(chars, seconds) { return timeline(chars, seconds); }
    static language(text, fallback) { return languageOf(text, fallback); }
    static visemes(word, lang) { return visemes(word, lang); }
    static lips(sentence, lang) { return lipTrack(sentence, lang); }

    // he begins to speak: this tab's own answer is known, a room's answer comes from the log (_retell)
    _talkStart(text) {
      const run = this._run, own = !!(run && run.playing), said = String(text || (own && (run.said || run.own.a)) || "").trim();
      this._talk = { own, run: own ? run : null, quiet: !!text, text: said, plan: planOf(said), cur: 0, started: false, t0: performance.now() / 1000, since: Date.now() - this._skew };
      this._retell();
    }

    // the log changed: the text of a room's answer, and the model's words in the place of the hints; a sentence already said stays
    _retell() {
      const talk = this._talk, all = this._entries || [], last = all[all.length - 1];
      if (!talk) return;
      if (!talk.text && !talk.own && last && last.a && Date.parse(last.t) > talk.since - ROOM_FRESH) { talk.text = last.a.trim(); talk.plan = planOf(talk.text); }
      const e = all.slice().reverse().find((x) => x.moods && x.moods.length && (x.a || "").trim() === talk.text);
      if (e) e.moods.forEach((word, i) => { const p = talk.plan[i]; if (p && i >= talk.cur && isFace(word)) p.word = word; });
      this._wake();
    }

    // the sentence of this moment; a new one raises the brows, turns the tilt and often blinks at the end of the one before
    _sentence(t) {
      const talk = this._talk;
      if (!talk || !talk.plan.length) return null;
      if (this._state === "speaking" || talk.quiet) {
        const a = talk.run && talk.run === this._run && talk.run.audio, pos = a ? a.currentTime : t - talk.t0;
        const long = a && Number.isFinite(a.duration) ? a.duration : 0;
        if (talk.timed !== talk.plan || talk.long !== long) { talk.timed = talk.plan; talk.long = long; talk.ends = timeline(talk.plan.map((p) => p.chars), long); }   // worked out again only for another text or length
        const ends = talk.ends;
        let i = ends.findIndex((end) => pos < end);
        if (i < 0) i = ends.length - 1;
        if (i !== talk.cur || !talk.started) {
          if (i && Math.random() < 0.7) this._blink = t + 0.001;
          talk.cur = i; talk.started = true; this._lift = t; this._move.side = -this._move.side;
        }
        talk.left = ends[i] - pos;
        talk.pos = pos; talk.from = i ? ends[i - 1] : 0; talk.to = ends[i];
        talk.speech = (ends[i] - talk.from) * talk.plan[i].chars / (talk.plan[i].chars + PAUSE);   // the rest of its time is the pause
      }
      return talk.plan[talk.cur];
    }

    // the face of this moment: the expression of the state or of the sentence he says, the mouth on the voice, blinking and small movements
    _express(t, past, calm) {
      const s = this._state, held = s === "speaking" || t < (this._moodEnd || 0), p = held ? this._sentence(t) : null;
      const word = s === "listening" || s === "thinking" ? s : held ? (p && p.word) || this._mood : "", want = FACES[word] || FACES.neutral, now = this._now;
      const much = p ? p.strength : 1, g = this._gaze, move = this._move;
      this._worn = word;   // his breath follows it (_air)
      for (const u of RIG) {
        const from = this._face[u] || 0, to = (want[u] || 0) * much, tau = to > from ? ATTACK : u === "smile" ? SMILE_RELEASE : RELEASE;
        now[u] = this._face[u] = from + (to - from) * (calm ? 1 : 1 - Math.exp(-past / tau));
      }
      if (p && p.ask && s === "speaking") { now.browLeft += 0.3; now.browRight += 0.3; }
      const said = this._lipsNow(now, p, t, past);   // how far into the words of the sentence, else -1
      if (calm) {
        g.x = g.y = move.nod = move.tilt = 0;
        clearTimeout(this._step);   // nothing is drawn by itself: woken for the next sentence
        if (p && (s === "speaking" || this._talk.quiet) && this._talk.cur < this._talk.plan.length - 1) this._step = setTimeout(() => this._wake(), Math.max(0, this._talk.left) * 1000 + 30);
        return now;
      }
      const rise = (t - this._lift) / 0.6;
      if (p && rise >= 0 && rise < 1) { const up = 0.35 * much * Math.sin(Math.PI * rise); now.browLeft += up; now.browRight += up; }
      this._slow += (this._level - this._slow) * (1 - Math.exp(-past / 0.25));
      if (s === "speaking" && this._level - this._slow > ONSET && t - this._nodAt > 0.5) this._nodAt = t;   // at most two nods a second
      const down = (t - this._nodAt) / 0.35;
      move.nod = down >= 0 && down < 1 ? NOD * much * Math.sin(Math.PI * down) : 0;
      move.tilt += ((p && s === "speaking" ? TILT * move.side : 0) - move.tilt) * (1 - Math.exp(-past / 0.35));
      if (said >= 0) {
        const [a, b] = p.track.stress, x = (said - a) / (b - a);
        if (x > 0 && x < 1) { const up = 0.25 * Math.sin(Math.PI * x); now.browLeft += up; now.browRight += up; }   // the longest word
        if (said > 0.9 && !p.blinked && this._talk.cur === this._talk.plan.length - 1) { p.blinked = true; this._blink = t + 0.001; }   // the end of the answer
      }
      if (!this._blink) this._blink = t + 2;
      const x = (t - this._blink) / 0.18;
      if (x >= 1) this._blink = t + 3 + 3 * Math.random(); else if (x > 0) now.closed = Math.max(now.closed, Math.sin(Math.PI * x));
      const lift = 0.06 * (1 + Math.sin(t * 0.8) * Math.sin(t * 0.37));
      now.browLeft += lift; now.browRight += lift;
      if (t > g.next) {   // speaking: at the viewer, in small quick jumps
        const near = s === "speaking" ? 0.5 : 1;
        g.next = t + (0.8 + 2.5 * Math.random()) * near; g.to = [0.014 * near * (Math.random() - 0.5), 0.01 * near * (Math.random() - 0.5)];
      }
      if (s === "thinking" || (s === "speaking" && p && p.word === "thinking" && t - this._lift < 0.8)) g.to = THINKING_LOOK;
      g.x += (g.to[0] - g.x) * Math.min(1, past * 18); g.y += (g.to[1] - g.y) * Math.min(1, past * 18);
      return now;
    }

    // the mouth: while he speaks a sentence whose words can be read, their shapes, opened by the voice (heard here: its measured level,
    // silence closes it); else, and past the estimated end of the answer, the voice alone moves it
    _lipsNow(now, p, t, past) {
      const s = this._state, talk = this._talk, lips = this._lips;
      if (s === "speaking" && p && p.track === undefined) p.track = p.text ? lipTrack(p.text, languageOf(talk.text, this._hass && this._hass.language)) : null;
      const track = s === "speaking" && p && p.track && talk.pos < talk.to ? p.track : null;
      const heard = !!(this._run && this._run.heard), at = track ? Math.max(0, talk.pos - talk.from) / talk.speech : -1;
      const words = at >= 0 && at < 1;
      if (s === "speaking" && !heard) { this._wide = 0.5 + 0.5 * Math.sin(t * 7.1); this._round = 0.5 + 0.5 * Math.sin(t * 5.3 + 1); }
      const m = this._mouth, voice = { jaw: 0.62 * m, lower: 0.42 * m, upper: 0.2 * m, wide: 0.5 * m * this._wide, round: 0.6 * m * this._round, pucker: 0.3 * m * this._round, press: 0 };
      const key = words && track.keys.find((k) => at >= k[0] && at < k[1]), shape = (key && SHAPES[key[2]]) || {};
      const loud = heard ? this._raw : 0.5, gate = heard ? Math.min(1, Math.max(0, (this._raw - QUIET) / (LOUD - QUIET))) : 1;
      const ease = 1 - Math.exp(-past / LIPS);
      for (const u of MOUTH) {
        if (words || (track && !heard)) {   // in the pause after a sentence that is not heard here: closed
          const to = (shape[u] || 0) * gate * (u === "jaw" ? 0.7 + 0.7 * loud : 0.85 + 0.3 * loud);
          lips[u] = (lips[u] || 0) + (to - (lips[u] || 0)) * ease;
        } else lips[u] = voice[u];
      }
      if (words) now.press *= 1 - Math.min(1, 2.5 * (lips.jaw + lips.round + lips.pucker));   // a pressed expression gives way to an open mouth
      let moved = 0;
      for (const u of MOUTH) { now[u] += lips[u]; moved = Math.max(moved, lips[u]); }
      this._moving = (s === "speaking" && !!(p && p.track)) || moved > SEEN;
      return words ? at : -1;
    }

    // the red light of the mechanical eye breathes: slow at rest, a touch faster and brighter while he listens or thinks, bright with a soft
    // pulse while he speaks; now and then its iris closes a little and opens again
    _breath(t, past, calm) {
      const [mid, wide, time] = BREATH[this._state], b = this._lungs || (this._lungs = { mid, wide, at: 0, next: t + 4 });
      this._iris = 0;
      if (calm) return 0.75;
      const k = 1 - Math.exp(-past / 0.4);
      b.mid += (mid - b.mid) * k; b.wide += (wide - b.wide) * k; b.at += past / time;
      if (b.at >= 1) { b.at %= 1; this._eyeBeat(); }   // the dimmest point: one pulse ends, the next begins
      const x = (t - b.next) / 2.6;
      if (x >= 1) b.next = t + 5 + 7 * Math.random(); else if (x > 0) this._iris = Math.sin(Math.PI * x) ** 2;
      return b.mid - b.wide * Math.cos(2 * Math.PI * b.at);
    }

    // how full his lungs are (step 751): 0 after the exhale, about 1 at the top of a calm breath. No two breaths are quite the same. The
    // pattern of a new expression comes softly, and the breath he is in goes on from where it is
    _air(past, calm) {
      if (calm) return 0;
      const speaks = this._state === "speaking", mine = AIR[this._worn] || AIR.neutral;
      const want = speaks ? [SPOKEN[0] * mine[0] / AIR.neutral[0], ...SPOKEN.slice(1), mine[4]] : mine;
      const b = this._chest || (this._chest = { now: want.slice(), at: 0, n: 0, from: 0, level: 0, spoke: false, after: null }), k = 1 - Math.exp(-past / AIR_EASE);
      want.forEach((x, i) => { b.now[i] += (x - b.now[i]) * k; });
      const [rate, share, hold, rest, depth] = b.now, up = share * (1 - hold - rest), deep = () => depth * (1 + 0.1 * chance(b.n + 0.5));
      const talk = speaks && this._talk && this._talk.speech ? this._talk : null, said = talk && talk.pos > talk.from + talk.speech ? talk.plan[talk.cur] : null;   // said: the sentence whose pause it is
      const now = speaks && (!b.spoke || (said && said !== b.after));   // he begins to speak, or a sentence is over: time to breathe in
      b.spoke = speaks; if (said) b.after = said;
      if (now && b.at > up + hold && b.level < 0.6 * depth) { b.n++; b.at = 0; b.from = b.level / deep(); }
      b.at += past * rate / 60 * (1 + 0.07 * chance(b.n));
      if (b.at >= 1) {
        if (talk && !said && talk.left < 1.6) b.at = 1;   // the sentence is nearly over: he waits for its end
        else { b.at %= 1; b.n++; b.from = 0; }
      }
      const x = b.at, out = (x - up - hold) / (1 - rest - up - hold);
      return b.level = deep() * (x < up ? b.from + (1 - b.from) * soft(x / up) : out <= 0 ? 1 : out < 1 ? 1 - soft(out ** 0.7) : 0);   // the exhale: quick at first, then slower
    }

    // the pupil of the human eye (step 741), as a share of its iris: wider while he listens or thinks, narrower while he speaks, at rest
    // it drifts slowly; it gets there softly, with reduce motion at once
    _widen(t, past, calm) {
      const s = this._state, to = PUPIL[s] + (s === "idle" && !calm ? 0.022 * Math.sin(t * 0.53) + 0.012 * Math.sin(t * 1.37) : 0);
      this._open = calm || !this._open ? to : this._open + (to - this._open) * (1 - Math.exp(-past / 0.45));
      return this._open;
    }

    _drawWave(t, calm) {
      const g = this._ink, w = this._wave.width, h = this._wave.height;
      if (!g || !w) return;
      g.clearRect(0, 0, w, h);
      const live = !calm && this._run && this._run.heard && this._bytes, amp = 0.05 + 0.9 * this._level;
      g.strokeStyle = "rgb(0, 242, 254)";
      g.lineWidth = Math.max(1.5, h / 30);
      for (const [k, alpha] of live ? LIVE_WAVE : this._state === "idle" ? REST_WAVE : WAVES) {
        g.beginPath();
        for (let x = 0; x <= w; x += Math.max(2, w / 220)) {
          const u = x / w, edge = Math.sin(Math.PI * u) ** 2;
          const v = live ? (this._bytes[Math.floor(u * (this._bytes.length - 1))] - 128) / 50
            : amp * k * (0.6 * Math.sin(u * 34 - (calm ? 0 : t * 5)) + 0.4 * Math.sin(u * 61 + (calm ? 0 : t * 7.3)));
          const y = h / 2 + Math.max(-1, Math.min(1, v * edge)) * h * 0.44;
          x ? g.lineTo(x, y) : g.moveTo(x, y);
        }
        g.globalAlpha = Math.min(1, alpha * (0.5 + 0.5 * Math.min(1, this._glow)));
        g.stroke();
      }
    }

    // ------------------------------------------------------------------------------------------------ the log
    // one subscription while the page is there: the server sends the log, each change of it, and the word for how a new answer sounds
    _watchLog() {
      this._unwatchLog();
      if (!this._on || !this._conn) return;
      const mine = this._watch = { unsub: null, retry: 0 };
      const refused = () => { if (this._watch !== mine) return; this._logBad = true; this._eyesRead(this._eyes); this._paint(); mine.retry = setTimeout(() => this._watchLog(), RETRY); };
      Promise.resolve()
        .then(() => this._conn.subscribeMessage((m) => { if (this._watch === mine) this._logged(m); }, { type: "jarvis/virtual_ai_subscribe" }, { resubscribe: false }))
        .then((unsub) => { if (this._watch === mine) mine.unsub = unsub; else Promise.resolve().then(unsub).catch(() => {}); }, refused);
    }

    _unwatchLog() {
      const w = this._watch;
      this._watch = null;
      if (!w) return;
      clearTimeout(w.retry);
      if (w.unsub) Promise.resolve().then(w.unsub).catch(() => {});
    }

    _logged(r) {
      if (r.mood) {
        const e = (this._entries || []).find((x) => x.id === r.mood.id);
        if (e) { e.mood = r.mood.mood; e.moods = r.mood.moods; this._feel(); this._retell(); }
        return;
      }
      this._logBad = !!r.error;
      if (!r.error) { this._light = r.head_light || null; this._lampsRead(); }
      if (!r.error) this._eyesSent = true;
      this._eyesRead(r.error ? this._eyes : r.eyes);
      this._eyeTell();
      if (r.now) this._skew = Date.now() - Date.parse(r.now);   // a time of this device less _skew is one of Home Assistant's
      if (!r.error) {
        this._entries = r.entries || [];
        const at = Date.parse(r.cleared || "");   // blank or unreadable (the store could not be read) says nothing
        if (this._cleared === undefined) this._cleared = r.cleared || "";   // the first log says how things stand: nothing was cleaned now
        else if (at > (Date.parse(this._cleared) || 0)) {   // cleaned here or on another device
          this._cleared = r.cleared;
          this._own = this._own.filter((o) => o.t - this._skew > at || (this._run && this._run.own === o));
          this._conversation = null;
        }
        const by = r.cleared_by || {}, seen = this._by;   // step 749: CLEAN of one assistant, here or on another device
        this._by = Object.keys(by).length ? by : this._by;
        if (this._byRead) for (const [k, v] of Object.entries(by)) {
          const when = Date.parse(v);
          if (when > (Date.parse((seen || {})[k] || "") || 0))
            this._own = this._own.filter((o) => this._keyOf(o) !== k || o.t - this._skew > when || (this._run && this._run.own === o));
        }
        this._byRead = true;
        this._feel();
        this._retell();
      }
      this._paint();
    }

    // the face takes the mood of the newest answer, unless another question is on its way here
    _feel() {
      const e = this._entries[this._entries.length - 1], run = this._run;
      if (e && isFace(e.mood) && Date.now() - this._skew - Date.parse(e.t) < SAME && (!run || (run.own && run.own.q.trim() === (e.q || "").trim()))) {
        this._mood = e.mood;
        if (this._moodOf !== e.id && this._state === "idle" && this._moodOf !== undefined) {   // no voice: the face alone shows it, sentence by sentence
          this._talkStart(e.a);
          this._moodEnd = performance.now() / 1000 + Math.max(5, timeline(this._talk.plan.map((p) => p.chars)).pop() || 0);
          this._wake();
        }
        this._moodOf = e.id;
      } else if (this._moodOf === undefined) this._moodOf = "";
    }

    _speakersSoon() {   // many states change in a second: the speaker list looks once
      if (this._on && !this._later) this._later = setTimeout(() => { this._later = 0; if (this.panel && this.shadowRoot.activeElement !== this.$(".aloud select")) this._speakers(); }, 2000);
    }

    _sure(on) {   // CLEAN asks first, on the page itself; the question closes by itself
      this.$(".sure").hidden = !on; this.$(".clean").hidden = on;
      const p = this._pick, name = p && !this._isJarvis(p) ? p.name || "another assistant" : "JARVIS";   // step 749: whose
      if (on) this.$(".sure span").textContent = `Delete the conversation with ${name} on every device? ${name} forgets it.`;
      clearTimeout(this._sureEnd);
      if (on) { this._sureEnd = setTimeout(() => this._sure(false), 10000); this.$(".no").focus(); }
    }

    async _clean() {
      this._sure(false);
      if (this._run) for (const x of (this._run.todo || []).splice(0)) URL.revokeObjectURL(x.pic.url);   // CLEAN drops the waiting pictures
      this.interrupt();
      this._note("");
      const talk = this._conversation, gone = new Set(this._own);   // what is asked from here on stays (by the row itself: no clock needed)
      const p = this._pick;   // step 749: only the picked assistant's turns, memory and conversation
      if (this._talksWith(p)) this._conversation = null;   // a question asked while this is under way begins a new conversation
      const begun = this._conversation;
      try {
        const r = await this._hass.callWS(Object.assign({ type: "jarvis/virtual_ai_clear" }, p ? { pipeline: p.id } : {}));
        const hit = (e) => !r.keys || r.keys.includes(this._keyOf(e));
        if (r.keys) this._by = Object.assign({}, this._by, ...r.keys.map((k) => ({ [k]: r.cleared })));
        else this._cleared = r.cleared;   // this CLEAN: the log that follows the save below is not one from another device
        // what the picked assistant remembers of this login (step 712); JARVIS's own CLEAN does his
        if (p && !this._isJarvis(p)) await this._hass.callWS({ type: "jarvis/assist_history_clear", pipeline: p.id }).catch(() => {});
        await this._hass.callWS({ type: "frontend/set_user_data", key: "jarvis_chat",   // also what the former Chat tab kept
          value: Object.assign({ messages: [], removed: [], cleared: this._cleared || "" }, this._by ? { by: this._by } : {}) });
        for (const o of gone) if (o.pic && hit(o)) URL.revokeObjectURL(o.pic);
        this._own = this._own.filter((o) => !gone.has(o) || !hit(o));
        this._entries = (this._entries || []).filter((e) => !hit(e) || Date.parse(e.t) > Date.parse(r.cleared));   // both are times of Home Assistant
        this._mood = "";
        this._talk = null;
        this._paint();
      } catch (e) {
        this._conversation = this._conversation || begun || talk;
        this._note("Not everything was deleted: " + ((e && e.message) || e));
      }
    }

    _talksWith(p) {   // is the running conversation this assistant's (step 749)
      const held = this._pipes && this._pipes.all.find((x) => x.id === this._conversationFor);
      if (!p || !held) return true;
      return this._isJarvis(p) ? this._isJarvis(held) : held.id === p.id;
    }

    // stored turns and this visit's own questions, each question once
    _rows() {
      const used = new Set(), twins = new Map(), stored = (this._entries || []).map((e) => Object.assign({}, e)), mine = stored.filter((e) => e.own);
      // a picture is never stored, so its row is never one of the stored turns
      for (const e of mine) { const o = this._own.find((x) => !x.pic && x.kept === e.id); if (o) { used.add(o); twins.set(e, o); } }
      // the others, the newest question first: the closest stored turn of the same words, none from before it was asked (that one was asked elsewhere)
      for (const o of this._own.filter((x) => !x.pic && !x.kept).sort((a, b) => b.t - a.t)) {
        let twin = null, near = SAME;
        for (const e of mine) {
          const d = Date.parse(e.t) - (o.t - this._skew);
          if (d >= -SLACK && d < near && !twins.has(e) && !this._mine.has(e.id) && o.q.trim() === (e.q || "").trim()) { twin = e; near = d; }
        }
        if (twin) { used.add(o); twins.set(twin, o); }
      }
      for (const [e, o] of twins) {
        o.kept = e.id; this._mine.add(e.id);
        o.a = o.a || e.a; if (o.a) o.bad = "";   // kept here too: the stored turn may leave the server's list before this visit ends
        e.where = "This tab"; e.a = o.a; e.bad = o.bad; e.wait = o.wait; e.by = o.by || e.by; e.agent = o.agent || e.agent; e.none = o.none;
      }
      return stored.concat(this._own.filter((o) => !used.has(o)).map((o) => Object.assign({}, o, { t: new Date(o.t - this._skew).toISOString(), where: "This tab", own: true })))
        .filter(this._ofPick())
        .sort((a, b) => Date.parse(b.t) - Date.parse(a.t));   // the most recent on top
    }

    // step 749: the log shows the picked assistant's turns. JARVIS's own name nobody; another one's are known by its conversation
    // entity, older ones by the name. A picture asked here stays (JARVIS answers it whatever is picked, and it is stored nowhere)
    _ofPick() {
      const p = this._pick;
      if (!p) return () => true;
      const jarvis = this._isJarvis(p);
      return (e) => !!e.pic || (jarvis ? this._keyOf(e) === "jarvis" : e.agent ? e.agent === p.conversation_engine : e.by === p.name);
    }
    _keyOf(e) {   // whose turn: as the server names it (virtual_ai.py _whose)
      if (e.pic) return "jarvis";
      if (e.agent) return this._isJarvis({ conversation_engine: e.agent }) ? "jarvis" : e.agent;
      return e.by ? "name:" + e.by : "jarvis";
    }

    _time(iso) {
      const d = new Date(iso);
      if (isNaN(d)) return "";
      const loc = (this._hass && this._hass.locale) || {}, lang = loc.language || undefined, o = { hour: "2-digit", minute: "2-digit" };
      if (loc.time_format === "12" || loc.time_format === "24") o.hour12 = loc.time_format === "12";
      const day = d.toDateString() === new Date().toDateString() ? "" : d.toLocaleDateString(lang, { day: "numeric", month: "short" }) + " ";
      return day + d.toLocaleTimeString(lang, o);
    }

    _paint() {
      if (!this.panel) return;
      const list = this.$(".list"), rows = this._rows(), sign = JSON.stringify([rows, !!this._logBad, this._entries === null, new Date().toDateString()]);
      if (sign === this._painted) return;
      this._painted = sign;
      const el = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text) n.textContent = text; return n; };
      const items = rows.map((e) => {
        const li = el("li", e.own ? "own" : ""), meta = el("div", "meta", this._time(e.t) + " \u00b7 ");
        meta.append(el("b", "", e.where + (e.none ? " \u00b7 JARVIS has no voice assistant in Home Assistant, " + e.by + " answers" : "")));
        li.append(meta);
        if (e.q) li.append(el("div", "q", e.q));
        if (e.pic) { const i = document.createElement("img"); i.src = e.pic; i.alt = "Picture"; li.append(i); }
        if (e.a || e.wait) { const a = el("div", "a"); a.append(el("i", "", (e.by || "JARVIS").toUpperCase()), e.a || "\u2026"); li.append(a); }
        if (e.bad) li.append(el("div", "bad", e.bad));
        return li;
      });
      if (this._logBad) items.push(el("li", "none", "The stored conversations are not available right now."));
      else if (!items.length) items.push(el("li", "none", this._entries === null ? "Loading\u2026" : "Ask JARVIS anything \u2014 " + this.panel._jhChatExamples().map((x) => "\u201c" + x + "\u201d").join(", ")));
      const top = list.scrollTop, height = list.scrollHeight;
      list.replaceChildren(...items);
      if (this._stick) this._tail(); else list.scrollTop = top + (list.scrollHeight - height);   // whoever scrolled down keeps reading the same lines
    }

    _tail() { if (this._stick) this.$(".list").scrollTop = 0; }

    // ------------------------------------------------------------------------------------------------ asking
    // the assistant that answers here is always JARVIS: the one whose conversation entity comes from this integration, whatever it is called.
    // Of several the preferred one, else the first; only a home without any gets its preferred assistant, and the log says so
    // the assistant of this tab's own questions: this login's pick, else JARVIS's own. kit: JARVIS's own whatever was picked
    async _pipeline(kit) {
      const r = await this._hass.callWS({ type: "assist_pipeline/pipeline/list" }), all = r.pipelines || [], known = this._hass.entities || {};
      const jarvis = all.filter((p) => (known[p.conversation_engine] || {}).platform === "jarvis"), from = jarvis.length ? jarvis : all;
      const def = from.find((x) => x.id === r.preferred_pipeline) || from[0];
      this._pipes = { all, def };
      this._choices();
      const p = kit ? def : this._pick;
      return p ? Object.assign({}, p, { other: !this._isJarvis(p), none: !jarvis.length }) : null;
    }

    // ------------------------------------------------------------------------------------------------ which assistant (step 740)
    get _used() { return [].concat((this.panel && this.panel._jhPrefGet(USED)) || []); }
    _nowUsed(id) { if (!this._used.includes(id)) this.panel._jhPrefSet(USED, this._used.concat(id).slice(-20)); }
    _isJarvis(p) { return ((this._hass.entities || {})[p.conversation_engine] || {}).platform === "jarvis"; }
    get _pick() {
      if (!this._pipes) return null;
      const id = this.panel && this.panel._jhPrefGet(PICK);
      return this._pipes.all.find((x) => x.id === id) || this._pipes.def || null;
    }
    _choices() {   // every pipeline of Home Assistant, by name
      const calls = JSON.stringify(this._pipes.all.map((p) => [p.id, p.wake_word_entity, p.wake_word_id, p.stt_engine]));
      if (this._calls && calls !== this._calls && this.panel && this.panel._wakeRepick) this.panel._wakeRepick();   // other wake words: the ear listens anew (step 746)
      this._calls = calls;
      const list = this.$(".ai"), key = JSON.stringify(this._pipes.all.map((p) => [p.id, p.name]));
      if (key !== this._choiceKey) {
        this._choiceKey = key;
        list.replaceChildren(...this._pipes.all.map((p) => new Option(p.name || p.id, p.id)));
        list.hidden = !this._pipes.all.length;
        this._pickedKey = null;
      }
      this._selected();
      this._eyeTell();
    }
    _selected() {   // the selector, the message box, the microphone and the eye follow the pick
      const p = this._pick;
      if (!p) return;
      const other = !this._isJarvis(p), name = other ? p.name || "another assistant" : "JARVIS", key = JSON.stringify([p.id, name]);
      if (key === this._pickedKey) return;
      this._pickedKey = key;
      this.$(".ai").value = p.id;
      const box = this.$("#chat-input");
      // while Hey JARVIS listens the box says so, and what it said before waits in dataset.hint (jarvis-panel.js _wakeShow)
      if (box.dataset.hint === undefined) box.placeholder = "Ask or tell " + name; else box.dataset.hint = "Ask or tell " + name;
      box.setAttribute("aria-label", "Command for " + name);
      this._eyeSet(this._eyeFor(p));
      this._abilities(p);
      this._paint();   // the log follows (step 749)
      this._wake();
    }
    _eyesRead(eyes) {   // the chosen colours arrived, or were changed in Settings
      const was = JSON.stringify(this._eyes), p = this._pick;
      this._eyes = eyes || {};
      if (p && JSON.stringify(this._eyes) !== was) this._eyeSet(this._eyeFor(p));
    }
    // the first picture has the right view and colour: it waits for the login's choices, the assistants and, unless JARVIS himself is picked, for the colours
    get _eyeKnown() { const p = this._pick; return !!this._pipes && (this._eyesSent || !p || this._isJarvis(p)); }
    _eyeWait() {
      const known = () => new Promise((done) => { if (this._eyeKnown) done(); else this._eyeTold = done; });
      return Promise.race([Promise.resolve(this.panel && this.panel._jhPrefsReady).then(known, known), new Promise((done) => setTimeout(done, KNOWN))]);
    }
    _eyeTell() { if (this._eyeTold && this._eyeKnown) { this._eyeTold(); this._eyeTold = null; } }
    _eyeFor(p) {   // the eye's colour for this pipeline (steps 743 and 841)
      if (this._isJarvis(p)) return EYES.own;
      const chosen = (x) => EYES.by[(this._eyes || {})[x.id]];
      const hit = chosen(p);
      if (hit) return hit;
      const rest = this._pipes.all.filter((x) => !this._isJarvis(x) && !chosen(x));
      return EYES.spare[Math.max(0, rest.findIndex((x) => x.id === p.id)) % EYES.spare.length];
    }
    _eyeSet(colour) {   // one colour is eased to; of a list the first is there at once, each pulse brings the next (_eyeBeat, _eyeNow)
      this._turns = Array.isArray(colour[0]) ? colour : null;
      this._hueStep = 0;
      this._eyeWant = this._turns ? colour[0] : colour;
      if (this._turns) this._eye = this._eyeWant.slice();
    }
    _eyeBeat() {   // a new pulse of the eye: the list's next colour is wanted
      if (this._turns) this._eyeWant = this._turns[++this._hueStep % this._turns.length];
    }
    _eyeNow(past, calm) {   // eases to the colour wanted; the first one, and with reduce motion every one, is there at once
      const want = this._eyeWant;
      if (!this._pipes || !this._eyes) return EYES.own;
      if (this._turns) {   // in step with the pulse, whatever its length now: from the colour before at its trough to the new one at its peak
        const k = this._hueStep && !calm ? Math.min(1, this._lungs.at / TURN) : 1, from = this._turns[(this._hueStep + this._turns.length - 1) % this._turns.length];
        return this._eye = k < 1 ? from.map((x, i) => x + (want[i] - x) * k) : want.slice();
      }
      if (!this._eye || calm) this._eye = want.slice();
      else this._eye = this._eye.map((x, i) => x + Math.max(-past / EASE, Math.min(past / EASE, want[i] - x)));
      return this._eye;
    }
    _store(run, own) {   // another assistant's turn has finished: JARVIS's store has only his own; the server reads this one itself
      if (run.via && own.q && own.a) Promise.resolve(this._hass.callWS({ type: "jarvis/virtual_ai_turn", pipeline: run.via })).catch(() => {});
    }

    _abilities(p) {
      const mic = this.$(".mic"), secure = !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
      const why = !secure ? "The microphone needs the HTTPS address of Home Assistant" : p && !p.stt_engine ? "This voice assistant has no speech-to-text; you can type" : "";
      mic.disabled = !!why;
      mic.title = why || "Speak";
      mic.setAttribute("aria-label", why || "Speak");
    }

    _note(text) { const n = this.$(".note"); n.textContent = text || ""; n.hidden = !text; }

    // spoken answers: the choice of this login, made with the button (the former Chat tab's own setting); without a choice he speaks.
    // Every saved off counts, in any form; a press saves true or false.
    get _muted() { return !!this.panel && [false, 0, "0", "false", ""].includes(this.panel._jhPrefGet("jarvis_chat_speak")); }
    _voice() {
      const b = this.$(".voice"), on = !this._muted;
      b.innerHTML = this.panel._ttsIcon(on);
      b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on));
      const w = this.$("#chat-wake");
      if (!w.firstChild) w.innerHTML = this.panel._wakeIcon();
      this.panel._wakeShow();
    }
    _mute() {
      this.panel._jhPrefSet("jarvis_chat_speak", this._muted);
      this._voice();
      if (this._muted) this._hold(null);
      const run = this._run;
      if (this._muted && run && this._stopAudio(run)) this._finish(run);
    }

    // the list is built again when the media players, Home Assistant's list of entities, the announcement speakers or the choice change,
    // and (for a new name, say) when it gets the focus
    _speakers(again) {
      const hass = this._hass || {}, live = this.panel._liveData, set = live && live.config && live.config.announcement_speakers;
      const key = JSON.stringify([Object.keys(hass.states || {}).filter((id) => id.startsWith("media_player.")), set, this.panel._announceSpeaker]);
      if (!again && key === this._speakerKey && hass.entities === this._speakerKnown) return;
      this._speakerKey = key; this._speakerKnown = hass.entities;
      const list = this.$(".aloud select"), html = this.panel._announceSpeakerOptions(this.panel._announceSpeaker || "");
      if (html !== this._speakerHtml) { this._speakerHtml = html; list.innerHTML = html; }
    }
    async _announce() {   // a text for the speakers, not for JARVIS
      const words = this.$(".words"), message = words.value.trim(), speaker = this.$(".aloud select").value, b = this.$(".aloud button");
      if (!message || b.disabled) { words.focus(); return; }
      b.disabled = true;
      try {
        const r = await this._hass.callWS(Object.assign({ type: "jarvis/announce", message, to: this.$(".to").value.trim() }, speaker ? { speakers: [speaker] } : {}));
        words.value = "";
        this._note((r && r.note) || "Spoken.");
      } catch (e) { this._note("Not spoken: " + ((e && e.message) || e)); }
      b.disabled = false;
    }

    _send() {
      const box = this.$("#chat-input"), text = box.value.trim(), pics = this.panel._chatTray || [];
      if (!text && !pics.length) return;
      box.value = "";
      if (pics.length) { this.panel._chatTray = []; this.panel._chatTrayDraw(); this._askPics(text, pics); } else this._ask(text);
    }

    ask(text) { return this._ask(text); }   // what Hey JARVIS heard: the picked assistant answers it, as everything in this tab (step 744)

    _newRun(own, state, ended = false) { return { own, state, unsub: null, rec: null, mic: null, audio: null, level: 0, ended }; }

    // JARVIS looks at each picture and answers (jarvis/chat_picture, step 491); nothing of it is stored, so it is in this visit's log only
    async _askPics(text, pics) {
      this.interrupt();
      this._note("");
      this._sound();
      text = text.slice(0, 2000);   // jarvis/chat_picture takes no more
      const run = this._run = this._newRun(null, "thinking"), mine = () => this._run === run;
      if (this.panel && this.panel._wakeSync) { try { this.panel._wakeSync(); } catch (e) { /* Hey JARVIS looks again itself */ } }
      const said = [];
      const rows = pics.map((p) => ({ id: "p" + Date.now() + Math.random(), t: Date.now(), q: text, a: "", wait: true, pic: p.url }));
      const asked = (row) => { run.todo = run.todo.filter((x) => x.row !== row); };
      run.todo = pics.map((pic, i) => ({ pic, row: rows[i] }));   // not asked yet: an interrupted run gives these back
      for (const [i, p] of pics.entries()) {
        if (!run.late) this._arm(run);
        const own = run.own = rows[i];
        run.rest = rows.slice(i + 1);   // the time limit puts these into the log at once
        if (!run.late) this._keep(own);
        else if (!this._own.includes(own)) return;   // CLEAN took it out: not asked any more
        this._show();
        try {
          const image = await this.panel._chatPicData(p.file);
          const r = await this._turn(() => {
            if (run.late ? !this._own.includes(own) : !mine()) return null;   // interrupted or cleaned while it waited
            asked(own);
            return this._hass.callWS({ type: "jarvis/chat_picture", image, text });
          });
          if (!mine() && !run.late) return;
          own.a = ((((r || {}).response || {}).speech || {}).plain || {}).speech || "";
          own.wait = false;
          if (own.a) said.push(own.a);
          own.bad = own.a ? "" : "No answer";
        } catch (e) { if (!mine() && !run.late) return; asked(own); own.wait = false; own.bad = (e && e.message) || "This picture was not answered"; }
        this._paint();
      }
      if (run.late) return;   // after the time limit the other pictures are still asked: the answers are in the log only
      try {
        const p = said.length && !this._muted ? await this._pipeline(true) : null;
        if (!mine()) return;
        if (!p || !p.tts_engine) { this._finish(run); return; }
        run.said = said.join("\n");   // the voice says every picture's answer
        await this._listen(run, { type: "assist_pipeline/run", pipeline: p.id, start_stage: "tts", end_stage: "tts", input: { text: said.join("\n") } });
      } catch (e) { if (mine()) this._finish(run); }
    }

    // The server looks at one picture of a login at a time and refuses a second: every ask of this page waits for the one before,
    // also for one that nobody waits for any more (interrupted, or past the time limit)
    _turn(ask) {
      const turn = (this.panel._jhPicTurn || Promise.resolve()).then(ask);
      this.panel._jhPicTurn = turn.catch(() => {});
      return turn;
    }

    async _listen(run, msg) {
      // jh-ha-up-731: no voice run while Home Assistant starts (its start-up would wait for the run): what was asked is sent after
      let up = run.up, held = false;   // the first answer may be on its way already
      while (this.panel && !(await (up || this.panel._jhHaUp()))) {
        up = null; held = true;
        await new Promise((ok) => setTimeout(ok, this.panel._jhUpPoll ?? 3000));
        if (this._run !== run || run.ended) return;
      }
      if (this._run !== run || run.ended) return;
      if (held && !run.own.pic) run.own.t = Date.now();   // asked now: the server stores it with this time (_rows finds its twin by it)
      this._arm(run);   // from here an answer is awaited; the wait for Home Assistant to start does not count
      const unsub = await this._hass.connection.subscribeMessage((ev) => { if (run.late) this._lateEvent(run, ev); else if (this._run === run && !run.ended) this._event(run, ev); }, msg, { resubscribe: false });   // a lost connection never asks it a second time
      if ((this._run !== run && !run.late) || run.ended) Promise.resolve().then(unsub).catch(() => {}); else run.unsub = unsub;
    }

    _speak() {
      const r = this._run;
      if (r && r.mic) { r.mic.end(); this._to(r, "thinking"); return; }   // a second press: that was the question
      if (r && !r.rec && r.state === "listening") { this.interrupt(); return; }   // the browser still asks whether it may listen
      this._ask(null);
    }

    // The browser plays sound only after a press, and a strict one (the companion app) only on the very element that was started by
    // that press. So Send and the microphone start this tab's one audio element with a moment of silence, and every answer uses it.
    _sound() {
      if (!this._player) { this._player = new Audio(); this._tapped = false; }
      this._player.src = SILENCE;
      try { Promise.resolve(this._player.play()).catch(() => {}); } catch (e) { /* the answer gets a button */ }
      try {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!this._audioCtx) {
          this._audioCtx = new AC();
          this._ear = this._audioCtx.createAnalyser();
          this._ear.fftSize = 1024;
          this._ear.connect(this._audioCtx.destination);
        }
        if (this._audioCtx.state === "suspended") this._audioCtx.resume().catch(() => {});
      } catch (e) { this._ear = null; }
    }

    // A time limit on every wait for JARVIS (as the former Chat tab had): without it a lost answer kept the face on Thinking, and
    // Hey JARVIS paused, until Home Assistant gave the run up minutes later. Only the waiting ends: Home Assistant cancels a run
    // that nobody listens to, and what it has done already would be done again when asked again. A late answer goes into the log.
    _arm(run) {
      clearTimeout(run.timer);
      run.timer = setTimeout(() => this._late(run), this.panel._jhChatWait ?? 90000);
    }
    _late(run) {
      if (this._run !== run) return;
      const own = run.own, text = own.a ? "The answer was not spoken in time" : "No answer in time: if it comes later, it is shown here";
      if (!own.q && !own.pic && run.state === "listening") this._fail(run, text);   // nothing was asked yet
      else {
        run.late = true;
        if (!own.a && (own.q || own.pic)) { own.bad = text; this._keep(own); } else this._note(text);
        this._stopAudio(run);   // a voice still loading must not start to speak after all
        this._finish(run);
        this._holdAgain(run);
        for (const row of run.rest || []) this._keep(row);
      }
      if (this.panel._wakeSync) { try { this.panel._wakeSync(); } catch (e) { /* Hey JARVIS looks again itself */ } }
    }
    _lateEvent(run, ev) {   // never the face or the voice: the page may be on another question
      const d = ev.data || {}, own = run.own;
      if (run.ended) return;
      if (ev.type === "stt-end") {
        own.q = ((d.stt_output || {}).text || "").trim();
        this._keep(own);
        return;
      }
      if (ev.type === "intent-end") {
        own.a = ((((d.intent_output || {}).response || {}).speech || {}).plain || {}).speech || "";
        if (own.a) own.bad = "";
        this._store(run, own);
      } else if (ev.type === "error") { if (!own.a) own.bad = d.message || d.code || "This did not work"; }
      else if (ev.type !== "run-end") return;
      run.ended = true;
      this._unsubscribe(run);
      this._paint();
    }

    _to(run, state) { if (this._run === run) { run.state = state; this._show(); } }

    async _ask(text) {
      const conn = this._hass && this._hass.connection;
      if (!conn) return;
      this.interrupt();
      this._note("");
      this._sound();
      this._mood = "";
      const own = { id: "t" + Date.now() + Math.random(), t: Date.now(), q: text || "", a: "", wait: text !== null };
      const now = this._pick;   // whose row it is, from the start (step 749)
      if (now && !this._isJarvis(now)) { own.agent = now.conversation_engine; own.by = now.name || "another assistant"; }
      const run = this._run = this._newRun(own, text === null ? "listening" : "thinking");
      const mine = () => this._run === run;
      if (text !== null) this._keep(own);
      this._show();
      if (this.panel && this.panel._wakeSync) { try { this.panel._wakeSync(); } catch (e) { /* Hey JARVIS looks again itself */ } }
      try {
        if (text === null) run.rec = run.mic = await this._record(conn, run);   // asked for while the button is pressed
        if (!mine()) { if (run.mic) run.mic.cancel(); return; }
        this._show();
        if (this.panel) run.up = this.panel._jhHaUp();   // is Home Assistant up: asked beside the list of assistants, not after it
        const p = await this._pipeline();
        if (!mine()) return;
        if (!p) throw new Error("No voice assistant is set up in Home Assistant");
        run.pipe = p.id;
        own.agent = p.other ? p.conversation_engine : undefined;
        if (!p.other) delete own.by;
        if (p.other) { this._nowUsed(p.id); run.via = p.id; own.by = p.name || "another assistant"; own.none = p.none; }
        this._paint();
        if (text === null && !p.stt_engine) throw new Error("This voice assistant has no speech-to-text; you can type");
        const msg = { type: "assist_pipeline/run", pipeline: p.id, start_stage: text === null ? "stt" : "intent", end_stage: p.tts_engine && !this._muted ? "tts" : "intent",
          input: text === null ? { sample_rate: run.rec.rate, ...this.panel._jhAudio(run.rec.rate) } : { text } };
        if (this._conversation && (!this._conversationFor || this._conversationFor === p.id)) msg.conversation_id = this._conversation;   // each assistant has its own
        if (text !== null) {   // before the run: its own start loads the model. A slow answer does not hold the question back
          await Promise.race([this._ready(run), new Promise((ok) => setTimeout(ok, 1000))]);
          if (!mine()) return;
        }
        await this._listen(run, msg);
      } catch (e) { if (mine()) this._fail(run, (e && e.message) || String(e)); }
    }

    _keep(own) { if (!this._own.includes(own)) { this._own = this._own.concat(own).slice(-40); this._stick = true; } this._paint(); }

    _event(run, ev) {
      const d = ev.data || {}, own = run.own, delta = d.chat_log_delta || {};
      if (["intent-end", "tts-start", "tts-end", "error", "run-end"].includes(ev.type)
          || (ev.type === "intent-progress" && (d.tts_start_streaming || delta.content || delta.thinking_content || delta.tool_calls))) this._answered(run);
      if (ev.type === "run-start") {
        if (run.rec) run.rec.open((d.runner_data || {}).stt_binary_handler_id);
      } else if (ev.type === "stt-vad-start") this._to(run, "listening");
      else if (ev.type === "stt-vad-end") { if (run.mic) run.mic.end(); this._to(run, "thinking"); }
      else if (ev.type === "stt-end") {
        if (run.mic) run.mic.end();
        this._arm(run);   // the question is complete: the answer gets the whole limit
        own.q = ((d.stt_output || {}).text || "").trim();
        own.wait = true;
        this._keep(own);
        this._to(run, "thinking");
        this._ready(run);   // the spoken question goes to the assistant now
      } else if (ev.type === "intent-end") {
        const out = d.intent_output || {};
        this._conversation = out.conversation_id || this._conversation;
        this._conversationFor = run.pipe;
        const speech = ((out.response || {}).speech || {}).plain || {};
        own.a = (speech.speech || "").trim();
        own.wait = false;
        this._paint();
        this._store(run, own);
        this._arm(run);   // and so does its voice
      } else if (ev.type === "tts-end") {
        const url = (d.tts_output || {}).url;
        if (url && !this._muted) this._play(run, url);   // the button may have been pressed off while he was thinking
      } else if (ev.type === "error") this._fail(run, d.message || d.code || "This did not work");
      else if (ev.type === "run-end") {
        run.ended = true;
        this._unsubscribe(run);
        if (!run.audio) this._finish(run);
      }
    }

    _play(run, path, pressed) {
      const url = this._hass.hassUrl ? this._hass.hassUrl(path) : path;   // the address this browser uses, at home or outside
      let near = false;
      try { near = /^data:/.test(url) || new URL(url, location.href).origin === location.origin; } catch (e) { /* not tapped */ }
      const tap = !!(near && this._ear && this._audioCtx.state === "running");
      if (!this._player || (this._tapped && !tap)) { this._player = new Audio(); this._tapped = false; }   // tapped for a sound path that rests now: it would be silent
      const audio = run.audio = this._player;
      run.playing = false;
      this._arm(run);   // the voice may still stall while it loads: the limit ends when it is heard
      try { if (tap && !this._tapped) { this._audioCtx.createMediaElementSource(audio).connect(this._ear); this._tapped = true; } } catch (e) { /* plays without the picture of the voice */ }
      run.heard = this._tapped;
      const over = () => { if (run.audio !== audio) return false; run.audio = null; run.heard = false; this._finish(run); return true; };
      const stuck = () => {
        if (!over()) return;
        if (pressed) { this._note("The answer could not be played; it is in the log."); return; }
        this._hold({ own: run.own, path });
        // heard from another tab (Hey JARVIS): the button cannot be seen there, so the panel says the answer
        if (this._held && !this.isConnected) this.panel._jhSay(`Open Virtual AI to hear ${run.own.by || "JARVIS"}: ${run.own.a}`);
      };
      audio.onended = over;
      audio.onerror = stuck;
      audio.onpause = () => { if (!audio.ended) stuck(); };   // stopped by the phone itself, for a call for instance
      audio.onplaying = () => { if (run.audio === audio) { pressed = false; run.playing = true; clearTimeout(run.timer); this._to(run, "speaking"); } };   // the face follows the sound, not the question's end; it may speak as long as it likes
      audio.src = url;
      try { Promise.resolve(audio.play()).catch(stuck); } catch (e) { stuck(); }
    }

    // An answer that the browser did not let speak: a button in the place of the state plays it
    _hold(held) {
      if (held && (this._muted || this._run)) held = null;
      this._held = held;
      this.$(".play").hidden = !held; this.$(".state").hidden = !!held;
    }
    _replay() {
      const held = this._held;
      if (!held) return;
      this.interrupt();
      this._note("");
      this._sound();
      const run = this._run = this._newRun(held.own, "thinking", true);
      if (this.panel && this.panel._wakeSync) { try { this.panel._wakeSync(); } catch (e) { /* Hey JARVIS looks again itself */ } }   // the microphone must not hear the answer
      this._show();
      run.replay = held.path;
      this._play(run, held.path, true);
    }

    _fail(run, text) {
      run.own.wait = false;
      const back = (run.todo || []).some((x) => x.row === run.own);   // it was never asked: not logged again
      this._giveBack(run);
      if ((run.own.q || run.own.pic) && !run.own.a && !back) { run.own.bad = text; this._keep(run.own); } else if (!run.replay) this._note(text);   // a replayed answer is in the log already
      run.ended = true;
      this._unsubscribe(run);
      if (run.mic) run.mic.cancel();
      if (!run.audio) this._finish(run);
      this._holdAgain(run);
    }
    _holdAgain(run) { if (run.replay) this._hold({ own: run.own, path: run.replay }); }   // a replay that was given up: the button stays the way to hear it

    _unsubscribe(run) { const u = run.unsub; run.unsub = null; if (u) Promise.resolve().then(u).catch(() => {}); }

    _finish(run) {
      if (this._run !== run) return;
      clearTimeout(run.timer);
      clearTimeout(run.loadTimer);
      if (run.mic) run.mic.cancel();
      if (!run.late) this._unsubscribe(run);
      run.own.wait = false;
      this._run = null;
      this._show();
      this._paint();
    }

    _stopAudio(run) {   // whether there was a voice to stop
      const a = run.audio;
      if (!a) return false;
      run.audio = null; a.pause(); a.removeAttribute("src"); a.load();
      return true;
    }

    _giveBack(run) {   // pictures not asked yet: out of the log, back above the message box
      const todo = run.todo || [];
      if (!todo.length) return;
      run.todo = [];
      this._own = this._own.filter((o) => !todo.some((x) => x.row === o));
      this.panel._chatTray = todo.map((x) => x.pic).concat(this.panel._chatTray || []);
      this.panel._chatTrayDraw();
    }

    interrupt() {   // the voice, the recording and the question itself (Home Assistant ends a run when nobody listens to it any more)
      const run = this._run;
      this._hold(null);
      if (!run) return;
      this._stopAudio(run);
      this._giveBack(run);
      if ((run.own.q || run.own.pic) && !run.own.a) run.own.bad = "Interrupted";
      this._finish(run);
    }

    // The microphone: recorded from the first moment, sent when Home Assistant is ready, so the first word is not lost. The panel's own
    // audio path turns it into 16 bit PCM.
    async _record(conn, run) {
      if (!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia)) throw new Error("The microphone needs the HTTPS address of Home Assistant");
      let stream;
      try { stream = await navigator.mediaDevices.getUserMedia(this.panel._jhMic()); }
      catch (e) { throw new Error("Microphone not available: " + ((e && e.message) || e)); }
      const early = [];
      let hid = null, off = false, ended = false, pipe = null;
      const last = () => { if (hid !== null) this.panel._micSend(conn, hid, new Int16Array(0)); };   // the handler id alone: the sound has ended
      const close = () => {
        if (off) return;
        off = true;
        if (pipe) { try { pipe.proc.disconnect(); pipe.src.disconnect(); } catch (e) { /* already */ } pipe.ctx.close().catch(() => {}); }
        stream.getTracks().forEach((t) => t.stop());
        run.mic = null; run.level = 0;
        if (this._run === run) this._show();
      };
      try {
        pipe = this.panel._micPipe(stream, (pcm) => {
          if (off) return;
          let sum = 0;
          for (let i = 0; i < pcm.length; i += 4) sum += pcm[i] * pcm[i];
          run.level = Math.min(1, Math.sqrt(sum / (pcm.length / 4)) / 5000);
          if (hid !== null) this.panel._micSend(conn, hid, pcm); else if (early.length < 400) early.push(pcm);
        });
      } catch (e) { close(); throw new Error("Microphone not available: " + ((e && e.message) || e)); }
      return {
        rate: Math.round(pipe.ctx.sampleRate),
        open: (id) => {
          if (id === undefined || id === null) return;
          hid = id;
          early.splice(0).forEach((pcm) => this.panel._micSend(conn, hid, pcm));
          if (ended) last();
        },
        end: () => { if (off) return; ended = true; last(); close(); },
        cancel: () => { if (off) return; last(); close(); },
      };
    }
  }
  customElements.define("jh-virtual-ai", VirtualAi);
})();
