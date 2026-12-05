"""Clean Jarvis step 255: an event-loop stall watch.

Home Assistant runs every integration on ONE Python event loop. When code on it blocks (file or database I/O, a big registry
walk), the whole of Home Assistant waits: panels go empty, cameras time out, phones cannot load. The live install showed stalls of
0.5-11 s. This watch says WHERE such a stall happens, so it can be fixed instead of guessed:

  * a small callback on the loop marks a heartbeat every 0.1 s;
  * a daemon thread checks the heartbeat; when it is late by more than STALL_S it reads the loop thread's current stack
    (sys._current_frames, read-only) every 0.1 s until the loop runs again;
  * each stall is put down to the deepest frame in JARVIS's own code (else the deepest frame at all, marked "not JARVIS"),
    counted per place, and logged once per place per LOG_EVERY_S with its length;
  * step 539: a place is named by its full module path (aiogithubapi.client:92 from_obj, not just "utils.py:92"), so the package or
    integration to update is visible; each stall also says whose code it was in (JARVIS, another custom integration, or Home Assistant
    itself and the libraries it ships: "core") and the Home Assistant integration on the stack (for example marketplace);
  * step 542: a stall whose stack has another integration's frame (homeassistant.components.<x> or another custom_components.<x>)
    OUTSIDE the deepest JARVIS frame, i.e. that integration called Home Assistant, which ran a JARVIS listener (a state write
    fires JARVIS's observers), belongs to that integration: jarvis False, kind custom / core, the place is that integration's
    outermost frame (the JARVIS line is kept as "inner"). A stack of JARVIS frames only, or where JARVIS calls the integration,
    is attributed as before. Dispatcher components that call into any code by design (websocket_api, http, automation, ...) never count;
  * stats() gives the counts, the worst stalls and their places (administrators see them in the panel data's jh_perf).

Nothing is changed in Home Assistant; the thread only reads. It stops with the integration. Nothing here names a home.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections import deque
from typing import Optional

_LOGGER = logging.getLogger(__name__)

STALL_S = 0.5            # a heartbeat later than this is a stall
BEAT_S = 0.1
LOG_EVERY_S = 600.0      # one log line per place per 10 minutes
DAY_S = 86400.0          # the Doctor's window (step 539)
DATA = "jarvis_loop_watch"
_OWN = os.sep + "jarvis" + os.sep


def _module(f) -> str:
    """The dotted module path of a frame (its __name__), else the path below site-packages / the config folder, else the file name."""
    name = ""
    try:
        name = str(f.f_globals.get("__name__") or "")
    except Exception:  # noqa: BLE001
        pass
    if name and name != "__main__":
        return name
    fn = f.f_code.co_filename.replace("\\", "/")
    for marker in ("/site-packages/", "/dist-packages/", "/config/"):
        if marker in fn:
            return fn.split(marker, 1)[1].rsplit(".", 1)[0].replace("/", ".")
    return os.path.basename(fn)


def _where(f) -> str:
    return "%s:%d %s" % (_module(f), f.f_lineno, f.f_code.co_name)


# Home Assistant components that only dispatch to other code (a websocket command, a service call, a template, a request): a stall
# below one of them is not that component's, so they never take the blame for JARVIS code they called.
DISPATCHERS = frozenset({"websocket_api", "http", "api", "automation", "script", "template", "conversation", "assist_pipeline",
                         "webhook", "frontend", "scene", "group", "homeassistant", "persistent_notification", "event", "trace"})


def _is_jarvis(f) -> bool:
    fn = f.f_code.co_filename
    return (_OWN in fn or "/jarvis/" in fn or _module(f).startswith("custom_components.jarvis")) and "loop_watch" not in fn


def _integration(mod: str) -> str:
    """The integration a module path belongs to: "custom:<x>" (not JARVIS), "core:<x>" (homeassistant.components.<x>), else ""."""
    if mod.startswith("custom_components.") and not mod.startswith("custom_components.jarvis"):
        return "custom:" + mod.split(".")[1]
    if mod.startswith("homeassistant.components."):
        x = mod.split(".")[2]
        return "" if x in DISPATCHERS else "core:" + x
    return ""


def _blame(frames) -> Optional[dict]:
    """jh-loop-blame-542. Step 542: when another integration is on the stack OUTSIDE (a caller of) the deepest JARVIS frame, the stall is that
    integration's. Returns {"site", "kind", "via", "inner"} (site = the integration's outermost frame, inner = the JARVIS line) or None."""
    j = next((i for i, f in enumerate(frames) if _is_jarvis(f)), None)   # innermost first
    if j is None:
        return None
    key, outer = "", None
    for f in frames[j + 1:]:
        k = _integration(_module(f))
        if not k:
            continue
        if not key:
            key = k
        if k == key:
            outer = f   # keeps the outermost frame of that integration
    if not key:
        return None
    return {"site": _where(outer), "kind": "custom" if key.startswith("custom:") else "core", "via": key.split(":", 1)[1],
            "inner": _where(frames[j])}


def _info(frames) -> dict:
    """Step 539: whose code a stall was in. kind: "own" (JARVIS), "custom" (another custom integration anywhere on the stack),
    "core" (Home Assistant and the libraries it ships); via: the Home Assistant integration (homeassistant.components.<x>) or the
    custom integration nearest the blocking frame, so "happens while the Marketplace loads" can be told apart from a bug."""
    mods = [_module(f) for f in frames]
    via = ""
    for m in mods:
        if m.startswith("homeassistant.components."):
            via = m.split(".")[2]
            break
        if m.startswith("custom_components.") and not m.startswith("custom_components.jarvis"):
            via = m.split(".")[1]
            break
    own = any(m.startswith("custom_components.jarvis") and "loop_watch" not in m for m in mods)
    custom = any(m.startswith("custom_components.") and not m.startswith("custom_components.jarvis") for m in mods)
    b = _blame(frames)
    if b:   # step 542: another integration's call into Home Assistant ran JARVIS code
        return {"module": mods[0] if mods else "", "via": b["via"], "kind": b["kind"], "inner": b["inner"], "site": b["site"]}
    return {"module": mods[0] if mods else "", "via": via, "kind": "own" if own else ("custom" if custom else "core")}


def _place(frames) -> tuple:
    """(where, own): the deepest frame in JARVIS's code, else the deepest frame (own False). where = module path:line function.
    Step 542: with another integration outside the deepest JARVIS frame, the integration's outermost frame (own False)."""
    b = _blame(frames)
    if b:
        return b["site"], False
    deepest = None
    for f in frames:   # innermost first
        fn = f.f_code.co_filename
        where = _where(f)
        if deepest is None:
            deepest = where
        if (_OWN in fn or "/jarvis/" in fn or _module(f).startswith("custom_components.jarvis")) and "loop_watch" not in fn:
            return where, True
    return deepest or "?", False


def _stack(frame, limit=60) -> list:
    out = []
    while frame is not None and len(out) < limit:
        out.append(frame)
        frame = frame.f_back
    return out


class LoopWatch:
    def __init__(self, loop, stall_s: float = STALL_S, beat_s: float = BEAT_S, clock=time.monotonic) -> None:
        self.loop = loop
        self.stall_s = stall_s
        self.beat_s = beat_s
        self.clock = clock
        self.beat = clock()
        self.loop_thread = None
        self.places: dict = {}            # where -> {"n", "worst_s", "total_s", "own", "logged"}
        self.recent = deque(maxlen=300)   # (end time, seconds, where, own, info); step 539: all of the last day, for the Doctor
        self.count = 0
        self.worst = 0.0
        self.started = time.time()
        self._stop = threading.Event()
        self._thread = None
        self._handle = None

    # -- on the loop
    def _tick(self) -> None:
        self.beat = self.clock()
        self.loop_thread = threading.get_ident()
        if not self._stop.is_set():
            self._handle = self.loop.call_later(self.beat_s, self._tick)

    def start(self) -> None:
        self.loop.call_soon_threadsafe(self._tick)
        self._thread = threading.Thread(target=self._run, name="jarvis-loop-watch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            if self._handle is not None:
                self._handle.cancel()
        except Exception:  # noqa: BLE001
            pass

    # -- in the watch thread
    def _run(self) -> None:
        while not self._stop.wait(self.beat_s):
            try:
                self.check()
            except Exception:  # noqa: BLE001 - a watch never breaks anything
                pass

    def check(self, frames=None) -> float:
        """One look: when the loop is late, follow the stall to its end and record it. Returns the stall length (0 when none)."""
        late = self.clock() - self.beat
        if late < self.stall_s or self.loop_thread is None:
            return 0.0
        start_beat = self.beat
        seen, infos = {}, {}
        while self.beat == start_beat and not self._stop.is_set():
            stack = frames if frames is not None else _stack(sys._current_frames().get(self.loop_thread))
            where, own = _place(stack)
            seen[where] = (seen.get(where, (0, own))[0] + 1, own)
            infos[where] = _info(stack)
            if frames is not None:
                break
            time.sleep(self.beat_s / 2)
        end = self.beat if self.beat != start_beat else self.clock()
        took = max(end - start_beat, late) - self.beat_s
        if not seen:
            return 0.0
        own_seen = {w: v for w, v in seen.items() if v[1]}
        where, (_n, own) = max((own_seen or seen).items(), key=lambda kv: kv[1][0])
        self.record(where, own, took, infos.get(where))
        return took

    def record(self, where, own, took, info: Optional[dict] = None) -> None:
        self.count += 1
        self.worst = max(self.worst, took)
        p = self.places.setdefault(where, {"n": 0, "worst_s": 0.0, "total_s": 0.0, "own": own, "logged": 0.0})
        p["n"] += 1
        p["worst_s"] = max(p["worst_s"], took)
        p["total_s"] += took
        info = dict(info or {})
        info.setdefault("kind", "own" if own else "core")
        info.setdefault("site", where)
        info.setdefault("inner", "")
        self.recent.append((time.time(), round(took, 2), where, own, info))
        if time.monotonic() - p["logged"] > LOG_EVERY_S:
            p["logged"] = time.monotonic()
            day = sum(1 for r in self.recent if r[2] == where and r[0] >= time.time() - DAY_S)
            via = (", while %s runs" % info["via"]) if info.get("via") else ""
            _LOGGER.warning("JARVIS loop watch: Home Assistant's event loop was blocked %.1f s at %s%s%s "
                            "(%d time(s) here since start, %d in the last day)",
                            took, where, "" if own else " (not JARVIS code)", via, p["n"], day)

    def stats(self, top: int = 6) -> dict:
        rows = sorted(self.places.items(), key=lambda kv: -kv[1]["total_s"])[:top]
        return {"stalls": self.count, "worst_ms": int(self.worst * 1000), "since": int(self.started),
                "places": [{"where": w, "n": p["n"], "worst_ms": int(p["worst_s"] * 1000), "total_ms": int(p["total_s"] * 1000),
                            "jarvis": p["own"]} for w, p in rows],
                "recent": [{"at": int(t), "ms": int(s * 1000), "where": w, "jarvis": o, "kind": i.get("kind"), "via": i.get("via", ""),
                           "site": i.get("site") or w, "inner": i.get("inner", "")}
                           for t, s, w, o, i in list(self.recent)[-5:]],
                "day": [{"at": int(t), "ms": int(s * 1000), "where": w, "jarvis": o, "kind": i.get("kind"), "via": i.get("via", ""),
                           "site": i.get("site") or w, "inner": i.get("inner", "")}
                        for t, s, w, o, i in self.recent if t >= time.time() - DAY_S]}


def async_start(hass) -> LoopWatch | None:
    """Start the watch once per Home Assistant (a reload keeps the running one)."""
    try:
        w = hass.data.get(DATA)
        if w is not None:
            return w
        w = LoopWatch(hass.loop)
        w.start()
        hass.data[DATA] = w
        return w
    except Exception as exc:  # noqa: BLE001
        _LOGGER.debug("JARVIS loop watch not started: %s", exc)
        return None


def async_stop(hass) -> None:
    w = hass.data.pop(DATA, None) if isinstance(getattr(hass, "data", None), dict) else None
    if w is not None:
        w.stop()


def stats(hass) -> dict:
    w = hass.data.get(DATA) if isinstance(getattr(hass, "data", None), dict) else None
    return w.stats() if w is not None else {}
