"""Clean Jarvis step 192: when the house counts as asleep, as an explicit setting, and why.

JARVIS's "Sleep" status (System Status, and every "don't wake anyone" rule behind it) said ASLEEP as soon as ANY bedroom showed
presence in quiet hours or ANY wearable said asleep, and never said why or about whom. Settings > Routing, "Asleep when":

  any         (default, as before) any resident is asleep: a manual nap, a wearable that reports asleep, a bedroom occupied in
              quiet hours, or a night-mode switch that is on;
  all         every resident at home is asleep: each one's own wearable reports asleep, or, in quiet hours, people are only in
              bedrooms / night-mode rooms (nobody is up anywhere else); a wearable that reports awake keeps the house awake;
  night_mode  only a night-mode switch (input_boolean / switch with the "Night mode" label or an id ending in night_mode) that is
              on, or a manual nap.
The status tooltip names WHY, and WHO when a person's own wearable is behind it. Privacy (admin + self): an administrator sees
every name; anyone else sees the household reasons (rooms, night mode, nap) and only their own name.
Nothing here names a person, room or device; all read live.
"""
from __future__ import annotations

OPT = "jh_sleep_rule"
CHOICES = ("any", "all", "night_mode")
DEFAULT = "any"


def _opt(hass, key, default=None):
    try:
        from . import jarvis_config
        from .directive_helper import get_entry
        value = jarvis_config.runtime_get(hass, get_entry(hass), key, default)
    except Exception:  # noqa: BLE001
        return default
    return default if value is None else value


def clean_rule(value) -> str:
    if value in CHOICES:
        return value
    raise ValueError("Asleep when must be one of: " + ", ".join(CHOICES))


def sleep_mode(hass) -> str:
    value = _opt(hass, OPT, DEFAULT)
    return value if value in CHOICES else DEFAULT


def _area_name(hass, area_id) -> str:
    try:
        from homeassistant.helpers import area_registry as ar
        area = ar.async_get(hass).async_get_area(area_id)
        if area is not None and getattr(area, "name", None):
            return str(area.name)
    except Exception:  # noqa: BLE001
        pass
    return str(area_id).replace("_", " ").title()


def _night(hass) -> list:
    try:
        from .speaker_routing import night_mode_areas, night_mode_entities
        ents = night_mode_entities(hass)
        rooms = night_mode_areas(hass)
        return [_area_name(hass, a) for a in rooms] or (["the house"] if ents else [])
    except Exception:  # noqa: BLE001
        return []


def _home_residents(hass) -> list:
    try:
        from .notify_routing import resident_persons
        persons = resident_persons(hass)
    except Exception:  # noqa: BLE001
        persons = list(hass.states.async_all("person"))
    return [p for p in persons if str(p.state).lower() == "home"]


def _own_wearables(hass, person) -> set:
    try:
        from . import biometrics
        from .presence import _jh_person_devices
        found = biometrics.discover(hass)
        ents = {e.get("entity") for k in getattr(biometrics, "_SLEEP_KINDS", ()) for e in found.get(k, [])}
        own = set()
        for group in _jh_person_devices(hass, person):
            own |= set(group)
        return ents & own
    except Exception:  # noqa: BLE001
        return set()


def person_sleep(hass, person):
    """True / False from the person's OWN wearable, None when they have none (or it says nothing)."""
    own = _own_wearables(hass, person)
    if not own:
        return None
    try:
        from . import biometrics
        return biometrics.sleep_signal(hass, only=own)
    except Exception:  # noqa: BLE001
        return None


def _quiet(quiet_start, quiet_end) -> bool:
    try:
        from . import sleep_detection
        return sleep_detection._in_quiet_hours(quiet_start, quiet_end)
    except Exception:  # noqa: BLE001
        return False


def _all_rule(hass, bedrooms, quiet_start, quiet_end, wearable=True):
    home = _home_residents(hass)
    if not home:
        return False, "awake: no resident is home"
    if wearable:
        signals = [person_sleep(hass, p) for p in home]
        if any(s is False for s in signals):
            return False, "awake: a resident's wearable reports awake"
        if signals and all(s is True for s in signals):
            return True, "every resident's wearable reports asleep"
    if not _quiet(quiet_start, quiet_end):
        return False, "awake: outside quiet hours"
    try:
        from . import audio_routing
        from .speaker_routing import night_mode_areas
        rest = set(bedrooms or ()) | set(night_mode_areas(hass))
        occupied = list(audio_routing.currently_occupied_areas(hass))
    except Exception:  # noqa: BLE001
        return False, "awake"
    up = [a for a in occupied if a not in rest]
    if up:
        return False, "awake: someone is up in " + ", ".join(_area_name(hass, a) for a in up)
    in_bed = [a for a in occupied if a in rest]
    if in_bed:
        return True, "everyone is in bed: only %s occupied during quiet hours" % ", ".join(_area_name(hass, a) for a in in_bed)
    return False, "awake: no bedroom shows presence"


def sleep_decide(hass, bedrooms=(), quiet_start="22:00", quiet_end="07:00", wearable=True):
    """(sleeping, reason) for rules all / night_mode and for a night-mode switch; None = the rule "any" with no night-mode
    switch on (sleep_detection then decides as it always did). Called after the manual nap check."""
    r = sleep_mode(hass)
    night = _night(hass)
    if r == "night_mode":
        return (True, "night mode on in " + ", ".join(night)) if night else (False, "awake: no night mode is on")
    if night:
        return True, "night mode on in " + ", ".join(night)
    if r == "all":
        return _all_rule(hass, bedrooms, quiet_start, quiet_end, wearable)
    return None


def asleep_names(hass, viewer_uid=None, admin=True) -> list:
    """Names of residents at home whose own wearable reports asleep. Not an administrator: only the viewer's own name."""
    out = []
    for p in _home_residents(hass):
        if not admin and p.attributes.get("user_id") != viewer_uid:
            continue
        if person_sleep(hass, p) is True:
            out.append(str(p.attributes.get("friendly_name") or p.entity_id))
    return out


def sleep_explain(hass, sleeping, reason, viewer_uid=None, admin=True) -> dict:
    """What the status tooltip shows: the rule, why, and who (privacy as in who())."""
    why = str(reason or ("asleep" if sleeping else "awake"))
    names = asleep_names(hass, viewer_uid, admin) if sleeping else []
    if not admin and "wearable" in why:
        why = "asleep" if sleeping else "awake"   # whose wearable is that person's own data
        if names:
            why = "your wearable reports asleep"
    if sleeping and rule_is_all(hass) and admin and not names and why.startswith("everyone"):
        names = [str(p.attributes.get("friendly_name") or p.entity_id) for p in _home_residents(hass)]
    label = {"any": "any resident", "all": "all residents", "night_mode": "night mode only"}[sleep_mode(hass)]
    text = why + (" - " + ", ".join(names) if names else "") + " (rule: " + label + ")"
    return {"why": text, "who": names, "rule": sleep_mode(hass)}


def rule_is_all(hass) -> bool:
    return sleep_mode(hass) == "all"
