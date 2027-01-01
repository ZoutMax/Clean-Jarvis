"""Clean Jarvis: safety sensors. When a smoke, gas, CO, water or other safety sensor goes on, this module decides whether and when it
is told; the Observer then tells it, on the speakers and on the phones at the same time.

The rules:
  * the first alarm of a sensor is told at once. While it keeps going on and off the next ones are told after 1, 2, 4, 8 and then every
    10 minutes. Half an hour without an alarm starts again;
  * an alarm that comes inside that wait and lasts 30 seconds is told then, at most 6 times an hour per sensor; otherwise it is told
    when the wait ends. So an alarm that stays on is always told;
  * a detector (smoke, fire, gas, CO, water) that stays on is told again every 5 minutes until it is clear; after two hours, when it
    is rather a broken sensor, once an hour. A mute given after its first message (jarvis.shush) ends the repeats of this alarm, not
    the first message of the next one. Offline stops that clock, and after a restart it starts again. It is no new alarm, so
    the limit of 6 an hour above is not about these;
  * told is told when a speaker or a phone took it. When none did, it is tried again on the same spacing;
  * a sensor that is offline in between ("unavailable", "unknown") is neither clear nor in a new alarm. After half an hour offline, or
    with Home Assistant down for that long, nobody knows: a detector that is on then is in a new alarm;
  * which sensors were on and told is kept over a restart; a detector that is on at the start and was not told is told then. Another
    "safety" sensor (a status that can be on for weeks) is never told only because it is on when JARVIS starts or when its first value
    arrives in the minutes after it;
  * in the minutes after a start an alarm goes at once to the channel that is loaded, and to the other one when that has loaded: if the
    sensor is still on or went on less than ten minutes before.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time

_LOGGER = logging.getLogger(__name__)

STORE_KEY = "jarvis_safety_alarms"
STOPPED = "jarvis_safety_alarms_stopped"   # hass.data: when the Observer was stopped while Home Assistant goes on
SPEECH, PUSH = "speech", "push"
CHANNELS = frozenset((SPEECH, PUSH))
FIRST_WAIT_S = 60
LONGEST_WAIT_S = 600
QUIET_S = 1800
STEADY_S = 30
STEADY_PER_HOUR = 6
OFFLINE_S = 1800    # offline or down for this long: what was known about the alarm no longer counts
START_S = 180       # the first value of a sensor that comes this soon after the start was there before it
READY_LOOK_S = 5
LATE_S = 600        # an alarm that is over is still told to a channel that loads this soon after it began
BEAT_S = 300        # while a detector is on, the time is kept this often, so a start knows how long Home Assistant was down
REPEAT_S = 300      # a detector that stays on is told again this often
STUCK_S = 7200      # for this long, and then every STUCK_REPEAT_S
STUCK_REPEAT_S = 3600
GONE_S = 7 * 86400  # a detector that went offline or was removed during its alarm is forgotten after this long
KEEP = 500

DETECTORS = {"smoke": "smoke", "carbon_monoxide": "carbon_monoxide", "gas": "gas", "moisture": "leak"}
# A detector of the general class "safety" is known by its name: the words for it in the languages of the panel, as Home Assistant
# writes them in an entity id. The first kind that fits counts ("gas_leak" is gas).
# A word with ">" has other meanings too and counts only at the end.
_WORDS = {
    "carbon_monoxide": "co(?!2|_(?:worker|working|pilot|op)) carbon_?monoxide kohlenmonoxid kohlenmonoxyd koolmonoxide monoxyde(?:_de)?(?:_carbone)? monoxido monossido monoxid "
                       "kolmonoxid kulilte kullos karbonmonoksid karbon_?monoksit hiilimonoksidi haka> haka(?=_?(?:varoit|halyt|ilmais)) czad czadu tlenek_wegla oxid_uhelnaty "
                       "oxid_uholnaty ugarn\\w*_gaz\\w* chadn\\w*_gaz\\w* yi_yang_hua_tan",
    "smoke": "smoke(?!_free) rauch rauchwarn rook fumee humo fumo fumaca dym dymu dyma dimu dimovyi zadimlennia kour koure savu royk roeg rog(?=alarm|detek|meld) "
             "rok(?=alarm|detek|varn) fum duman yan_wu yanwu",
    "gas": "gas gaz (?:utechka|datchik|signalizator|detektor|sensor)_gaza gaza> gazu gass plyn plynu kaasu ran_qi mei_qi wa_si",
    "fire": "fire(?!_?(?:door|place|wall|tv|stick|pit|fly)) heat_?(?:alarm|detector) hitzemelder hittemelder feuer "
            "brand> brand(?=_?(?:alarm|dete|meld|varsl|varn|warn|sensor)) feu incendie incendio incendiu fuego fuoco "
            "(?:alarme|detector|detetor|sensor)(?:_de)?_fogo fogo> "
            "pozar(?:ni)? poziar(?:ny)? ohen ogien pozhar(?:nyi)? pozhezha palo> palo(?=_?(?:varoit|halyt|ilmais)) brann foc> "
            "(?:alarma|detector|senzor)(?:_de)?_foc yangin huo_zai huo_jing",
    "leak": "leak water_?(?:leak|alarm|detector|sensor) moisture flood(?!_?light) wasserleck wassermelder wassersensor wasseraustritt leckage waterlek(?:kage)? lekkage fuite inondation "
            "fuga fuga_de_agua inundacion perdita(?:_d)?_acqua allagamento vazamento inundacao wyciek zalanie unik_vody zaplaveni zaplavenie "
            "vesivuoto vandlaekage laekage vannlekkasje lekkasje vattenlacka vattenlackage lackage scurgere inundatie su_kacagi su_baskini "
            "protechka utechka vitik protikannia lou_shui shui_jin",
}
_JOINED = r"(?:(?:alarm|dete[ck]t|sensor|leak|melder|warn|varn|varsl|varoit|ilmais|halyt|vuoto|lek|leck)[a-z]*)?"   # "smokedetector", "gasmelder"
_KINDS = [(kind, re.compile(r"(?:^|_)(?:%s)%s\d*(?:_|$)" % ("|".join(words.replace(">", r"(?=_?\d*$)").split()), _JOINED))) for kind, words in _WORDS.items()]


def is_safety(entity_id, device_class) -> bool:
    return str(entity_id or "").startswith("binary_sensor.") and (device_class in DETECTORS or device_class == "safety")


def detector_kind(hass, entity_id, device_class):
    """The kind of smoke, fire, gas, CO or water detector this is, None for anything else: by its device class; one of the general class
    "safety" by what its integration says it is, last by a word in its entity id. A sensor without a class is never one."""
    if not is_safety(entity_id, device_class):
        return None
    if device_class in DETECTORS:
        return DETECTORS[device_class]
    texts = [str(entity_id).partition(".")[2].lower()]
    try:
        from homeassistant.helpers import entity_registry as er
        entry = er.async_get(hass).async_get(entity_id)
        own = str(getattr(entry, "original_device_class", None) or "").lower()
        if own in DETECTORS:
            return DETECTORS[own]
        texts.insert(0, str(getattr(entry, "translation_key", None) or "").lower())
    except Exception:  # noqa: BLE001
        pass
    return next((kind for text in texts for kind, words in _KINDS if words.search(text)), None)


def decision(hass, *, honorific, entity_id, device_class, to_state, friendly_name):
    """What is said about a safety sensor that is on: a fixed sentence, no model can silence it. None for anything else."""
    if str(to_state or "").lower() != "on" or not is_safety(entity_id, device_class):
        return None
    kind, name = detector_kind(hass, entity_id, device_class), friendly_name or entity_id
    if kind:
        return {"speak": True, "urgency": "critical",
                "message": f"{honorific.title()}, a {kind.replace('_', ' ')} alert from {name} \u2014 immediate attention required."}
    return {"speak": True, "urgency": "high", "message": f"{honorific.title()}, {name} reports an unsafe situation. Please check it."}


class SafetyAlarms:
    """tell(entity_id, state, channels, told) gives the coroutine that tells an alarm; it calls told() for every channel that took it, or
    when the household's settings keep it quiet. wanted(entity_id) is False for a sensor the household excluded.
    muted(entity_id, since) says whether the household muted it at that time or later.
    loaded(channel, looks) says whether the speakers or the phones are loaded, asked every 5 seconds after the start."""

    def __init__(self, hass, tell, wanted, loaded=None, muted=lambda entity_id, since: False):
        self.hass, self._tell, self._wanted, self._is_loaded, self._muted = hass, tell, wanted, loaded, muted
        # entity id -> on, told, said (when it was told last), first (when that message started), tried (since this on), detector, since,
        # gone (offline since, 0: it is not), clear, last, wait, steady (times of the alarms told after 30 seconds)
        self.sensors: dict = {}
        self.timers: dict = {}
        self._known: set = set()       # sensors that were on or off since the start
        self._owed: dict = {}          # entity id -> (since, state, channels that were not loaded yet, sent to none so far)
        self._kept_owed: dict = {}     # the same over a restart
        self._sending: dict = {}       # entity id -> how many messages are on their way
        self._tasks: set = set()
        self._stopped = False
        self._began = None
        self._store = None
        self._alive = 0.0              # the time kept last before the start

    # ---- start and stop
    async def load(self) -> None:
        """What was on and told before the restart."""
        try:
            from homeassistant.helpers.storage import Store
            self._store = Store(self.hass, 1, STORE_KEY, private=True)
            kept = (await self._store.async_load()) or {}
            self._alive = float(kept.get("alive") or 0)
            for eid, row in (kept.get("sensors") or {}).items():
                self.sensors[str(eid)] = {
                    **{k: bool(row[k]) for k in ("on", "told", "detector")}, "tried": False,
                    "steady": [float(t) for t in row["steady"]][-STEADY_PER_HOUR:],
                    **{k: float(row[k]) for k in ("since", "gone", "said", "first", "clear", "last", "wait")}}
                self._kept_owed[str(eid)] = CHANNELS & set(row["owed"])
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("JARVIS: the kept safety alarms could not be read: %s", exc)

    def begin(self) -> None:
        self._began = time.time()
        stopped = self.hass.data.pop(STOPPED, None)   # None: Home Assistant itself was down
        for eid, row in self.sensors.items():
            state = self.hass.states.get(eid)
            row["said"] = self._began   # no second message at once
            if row["on"] and not row["gone"] and (stopped is None or state is None or state.state not in ("on", "off")):
                row["gone"] = self._alive if stopped is None else max(stopped, state.last_changed.timestamp() if state else 0)
        for state in self.hass.states.async_all("binary_sensor"):
            eid, device_class = state.entity_id, state.attributes.get("device_class")
            if not is_safety(eid, device_class):
                continue
            if state.state == "off":
                self._clear(eid)
            elif state.state == "on":
                row = self.sensors.get(eid)
                if row and row["on"] and stopped and state.last_changed.timestamp() > stopped:
                    self._clear(eid)   # it went off and on again while the Observer was off
                self._alarm(eid, device_class, quiet=True)
                row = self.sensors[eid]
                if row["told"] and self._kept_owed.get(eid):
                    self._owed[eid] = (row["since"], state, set(self._kept_owed[eid]), False)
        self._plan_owed()
        for eid in list(self.sensors):
            self._look(eid)

    def _loaded(self) -> set:
        looks = int((time.time() - (self._began or 0)) / READY_LOOK_S + 0.001)
        return {c for c in CHANNELS if self._is_loaded is None or self._is_loaded(c, looks)}

    def _look_owed(self) -> None:
        """A channel that has loaded since gets the alarms it missed."""
        self.timers.pop("", None)
        there = self._loaded()
        for eid, (since, state, channels, unsent) in list(self._owed.items()):
            if not channels & there:
                continue
            del self._owed[eid]
            row, now, is_now = self.sensors.get(eid), time.time(), self.hass.states.get(eid)
            still = bool(row and row["on"] and row["since"] == since and is_now is not None and is_now.state == "on")
            if not still and now - since >= LATE_S:
                continue
            if channels - there:
                self._owed[eid] = (since, state, channels - there, False)
            if row and unsent:
                self._space(row, now)
            self._keep()
            self._send(eid, state, channels & there, since, now)
        self._plan_owed()

    def _plan_owed(self) -> None:
        if self._owed and "" not in self.timers:
            self._later("", READY_LOOK_S - (time.time() - (self._began or 0) + 0.001) % READY_LOOK_S + 0.001, self._look_owed)

    def cancel(self) -> None:
        self._stopped = True
        for cancel in self.timers.values():
            cancel()
        self.timers.clear()

    async def stop(self) -> None:
        self.cancel()
        self.hass.data[STOPPED] = time.time()
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=5)   # an alarm on its way is told or not told, never both
        if self._store is not None:
            try:
                await self._store.async_save(self._data())
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("JARVIS: the safety alarms could not be kept: %s", exc)

    # ---- one sensor
    def handle(self, event) -> bool:
        """Every state change comes here. True: a safety sensor that is on; the Observer has nothing more to do with it."""
        eid, old, new = (event.data.get(k) for k in ("entity_id", "old_state", "new_state"))
        row = self.sensors.get(eid)
        if row and row["on"] and not row["gone"] and (new is None or new.state not in ("on", "off")):
            row["gone"] = time.time()
            self._unplan(eid)
            self._keep()
        if new is None or not is_safety(eid, new.attributes.get("device_class")):
            return False
        if old is not None and old.state in ("on", "off"):
            self._known.add(eid)
        if new.state == "off":
            self._clear(eid)
        if new.state != "on":
            return False
        late = eid not in self._known and self._began is not None and time.time() - self._began < START_S
        self._alarm(eid, new.attributes.get("device_class"), quiet=late or old is not None and old.state == "on")
        self._look(eid)
        return True

    def _clear(self, eid) -> None:
        self._known.add(eid)
        row = self.sensors.get(eid)
        if row and row["on"]:
            row.update(on=False, gone=0.0, clear=time.time())
            self._unplan(eid)
            self._keep()

    def _alarm(self, eid, device_class, quiet) -> None:
        """The sensor is on. quiet: it may have been on for long; only a detector is told then."""
        now = time.time()
        self._known.add(eid)
        detector = detector_kind(self.hass, eid, device_class) is not None
        row = self.sensors.setdefault(eid, {"on": False, "told": False, "tried": False, "detector": detector, "since": 0.0, "gone": 0.0, "said": 0.0, "first": 0.0,
                                            "clear": 0.0, "last": 0.0, "wait": 0.0, "steady": []})
        if row["on"]:
            gone, row["gone"] = row["gone"], 0.0
            if not (detector and gone and now - gone >= OFFLINE_S):
                if gone:
                    row["said"] += now - max(gone, self._began or 0)
                    self._keep()
                return   # the same alarm
            row["clear"] = gone
        if now - row["clear"] >= QUIET_S:
            row["wait"] = 0.0
        row.update(on=True, since=now, told=quiet and not detector, tried=False, detector=detector)
        self._keep()

    def _look(self, eid) -> None:
        """Tell the alarm of this sensor, or tell it again, when it is due, or look again when it can be."""
        self._unplan(eid)
        row, state = self.sensors.get(eid), self.hass.states.get(eid)
        if row is None or not row["on"] or state is None or state.state != "on":
            return   # offline: looked at again when it is back
        again = row["told"]
        if again and not row["detector"] or (again or row["tried"]) and eid in self._sending:
            return
        now = time.time()
        row["last"], row["since"] = min(row["last"], now), min(row["since"], now)   # the clock was set back
        row["steady"] = [t for t in row["steady"] if now - 3600 < t <= now]
        due = spaced = row["last"] + row["wait"]
        if not row["tried"]:
            steady = row["since"] + STEADY_S
            if len(row["steady"]) >= STEADY_PER_HOUR:
                steady = max(steady, row["steady"][0] + 3600)
            due = min(spaced, steady)
        if again:
            row["said"] = min(row["said"], now)
            due = row["said"] + REPEAT_S
            if due - row["since"] > STUCK_S:
                due = row["said"] + STUCK_REPEAT_S
        if now < due:
            self._later(eid, due - now, lambda: self._look(eid))
            return
        self._owed.pop(eid, None)   # this message takes its place
        row["said"] = now
        if not self._wanted(eid) or again and self._muted(eid, row["first"]):
            row["told"] = True
            self._look(eid)
        else:
            row["tried"], there = True, self._loaded()
            if there != CHANNELS:
                self._owed[eid] = (row["since"], state, set(CHANNELS - there), not there)
                self._plan_owed()
            if there:
                if not again and now >= spaced:
                    self._space(row, now)
                elif not again:
                    row["steady"].append(now)
                self._send(eid, state, there, row["since"], now)
        self._keep()

    @staticmethod
    def _space(row, now) -> None:
        row.update(last=now, wait=min(max(FIRST_WAIT_S, row["wait"] * 2), LONGEST_WAIT_S))

    def _send(self, eid, state, channels, since, at) -> None:
        """at: the moment _look decided on, the same one that is in row["steady"]."""
        self._sending[eid] = self._sending.get(eid, 0) + 1

        def told() -> None:
            now = self.sensors.get(eid)
            if now is not None and now["on"] and now["since"] == since and not now["told"]:
                now.update(told=True, said=time.time(), first=at)   # a mute during this message counts
                self._keep()

        async def send(job) -> None:
            try:
                await job
            finally:
                self._sending[eid] -= 1
                if not self._sending[eid]:
                    del self._sending[eid]
                    self._sent(eid, since, at)
        task = self.hass.async_create_task(send(self._tell(eid, state, channels, told)))
        if isinstance(task, asyncio.Future):
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def _sent(self, eid, since, at) -> None:
        """Every message about this sensor is out. Nobody took it: again on the normal spacing."""
        row = self.sensors.get(eid)
        if row is None or not row["on"] or self._stopped:
            return
        if not row["told"] and row["since"] == since and at in row["steady"]:
            row["steady"].remove(at)
            self._space(row, at)
            self._keep()
        self._look(eid)

    # ---- helpers
    def _later(self, key, delay, job) -> None:
        if self._stopped:
            return
        from homeassistant.core import callback
        from homeassistant.helpers.event import async_call_later
        self.timers[key] = async_call_later(self.hass, max(0.1, delay), callback(lambda _now: job()))

    def _unplan(self, key) -> None:
        cancel = self.timers.pop(key, None)
        if cancel is not None:
            cancel()

    def _keep(self) -> None:
        """Kept: no sensor that has been clear for an hour, no detector that has been offline for a week (on again, it is in a new alarm
        anyway), and never more than KEEP."""
        now = time.time()
        self.sensors = {e: r for e, r in self.sensors.items()
                        if (not (r["detector"] and r["gone"] and now - r["gone"] >= GONE_S) if r["on"] else now - r["clear"] < 3600)}
        for eid in sorted(self.sensors, key=lambda e: (self.sensors[e]["on"], self.sensors[e]["since"]))[:-KEEP]:
            self._unplan(eid)
            del self.sensors[eid]
        if self._store is not None:
            self._store.async_delay_save(self._data, 1)
            if not any(r["on"] and r["detector"] and not r["gone"] for r in self.sensors.values()):
                self._unplan("alive")
            elif "alive" not in self.timers:
                self._later("alive", BEAT_S, self._beat)

    def _beat(self) -> None:
        self.timers.pop("alive", None)
        self._keep()

    def _data(self) -> dict:
        return {"alive": time.time(), "sensors": {
            eid: {**{k: list(v) if k == "steady" else v for k, v in row.items() if k != "tried"},
                  "owed": sorted(self._owed[eid][2]) if eid in self._owed and self._owed[eid][0] == row["since"] else []}
            for eid, row in self.sensors.items()}}
