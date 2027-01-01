"""Real-time multi-hazard monitor (v6.71.0).

Polls three free, no-key government/agency feeds on an interval and speaks/pushes
only *new*, *nearby*, *significant* events through JARVIS's existing alert path:

  - USGS earthquakes  — FDSN event query, bounding-box + min-magnitude scoped
  - NWS weather alerts — api.weather.gov active alerts for the home point
  - NASA EONET        — Earth Observatory natural events (wildfires, volcanoes,
                        severe storms), bbox-scoped, status=open

Location comes from the home coordinates HA already knows (zone.home /
hass.config), or a lat/long override the user sets in the panel. None of these
APIs take a ZIP directly, so a ZIP is converted to lat/long once (via a free
geocode) and stored as the override.

Design deliberately mirrors the rest of JARVIS and the lessons this codebase has
learned the hard way:
  - Each feed dedups on stable event IDs (a per-feed "seen" set) so a standing
    event never re-alerts — the same discipline package_monitor uses.
  - A feed that errors is logged and skipped; it never fabricates an alert. A
    transient fetch failure is not a hazard. (Same "don't cry wolf" principle as
    the service-health work.)
  - NWS *requires* a descriptive User-Agent or it rejects the request; we send
    one. A missing UA is a silent-failure trap, so it's not optional here.
  - Severity/magnitude thresholds keep it to genuinely notable events, not every
    micro-quake or minor advisory.

Nothing here runs unless the user turns the monitor on (hazard_monitor_enabled).
"""
from __future__ import annotations

import logging
import math
import time
from typing import Optional

_LOGGER = logging.getLogger(__name__)

# ── endpoints (verified real, not the placeholder hosts some guides show) ────
_USGS_FDSN = "https://earthquake.usgs.gov/fdsnws/event/1/query"
_NWS_ACTIVE = "https://api.weather.gov/alerts/active"
_EONET_EVENTS = "https://eonet.gsfc.nasa.gov/api/v3/events"

# A descriptive User-Agent. NWS mandates one; EONET/USGS appreciate one. Generic
# on purpose — no personal data (contact is the project, not the user).
_USER_AGENT = "JARVIS-AIO Home Assistant hazard monitor (github.com/sam3gp8/jarvis-aio)"

# ── defaults (all overridable via config) ────────────────────────────────────
_DEF_QUAKE_RADIUS_KM = 300.0     # earthquakes within this of home
_DEF_QUAKE_MIN_MAG = 2.5         # ignore micro-quakes
_DEF_DISASTER_RADIUS_KM = 300.0  # EONET events within this of home
_DEF_DISASTER_DAYS = 3           # EONET look-back window
# NWS severities we alert on (skip Minor/Unknown advisories by default)
_DEF_WX_SEVERITIES = ("Extreme", "Severe")

# Per-feed dedup sets + a cap so they don't grow without bound across a long
# uptime. Module-level so they persist across polls within a HA run.
_SEEN: dict = {"quake": {}, "wx": {}, "disaster": {}}   # jh-hazard-662: feed -> {event id: time first delivered}
_SEEN_CAP = 500
_SEEN_DAYS = 7
_LOADED = False

# Titles for the push (reuses _notify_all_devices' action_type → title map where
# possible; these are new types so we pass a readable title via the message).
_ACTION = {
    "quake": "hazard_earthquake",
    "wx": "hazard_weather",
    "disaster": "hazard_disaster",
}


# ── config access ────────────────────────────────────────────────────────────

def _cfg(key: str, default=None):
    try:
        from . import jarvis_config
        v = jarvis_config.get(key, default)
        return v if v is not None else default
    except Exception:
        return default


def _number(value) -> Optional[float]:
    """A number typed in Settings ("2,5" too), or None."""
    try:
        n = float(str(value).strip().replace(",", "."))
    except ValueError:
        return None
    return n if math.isfinite(n) else None


def _cfg_num(key: str, default: float) -> float:
    """jh-hazard-number-791: a number setting; empty or unreadable text is the default."""
    n = _number(_cfg(key, default))
    return default if n is None else n


def _enabled() -> bool:
    return bool(_cfg("hazard_monitor_enabled", False))


def _home_latlon(hass) -> Optional[tuple[float, float]]:
    """Resolve the monitoring center: an explicit override if set, else HA's
    home coordinates. Returns (lat, lon) or None."""
    ov_lat = _number(_cfg("hazard_lat", None))
    ov_lon = _number(_cfg("hazard_lon", None))
    if ov_lat is not None and ov_lon is not None:
        return ov_lat, ov_lon
    # fall back to HA's known home location
    try:
        z = hass.states.get("zone.home")
        if z is not None:
            la = z.attributes.get("latitude")
            lo = z.attributes.get("longitude")
            if la is not None and lo is not None:
                return float(la), float(lo)
    except Exception:
        pass
    try:
        return float(hass.config.latitude), float(hass.config.longitude)
    except Exception:
        return None


def _haversine_km(lat1, lon1, lat2, lon2) -> float:
    """Great-circle distance in km."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * r * math.asin(math.sqrt(a))


def _bbox(lat: float, lon: float, radius_km: float) -> tuple[float, float, float, float]:
    """A lat/long bounding box roughly `radius_km` around a point. Coarse (used
    to pre-filter the API query); exact distance is checked with haversine after."""
    dlat = radius_km / 111.0
    # guard against cos(lat)=0 near the poles
    coslat = max(0.01, math.cos(math.radians(lat)))
    dlon = radius_km / (111.0 * coslat)
    return (lat - dlat, lat + dlat, lon - dlon, lon + dlon)


def _is_new(feed: str, event_id: str) -> bool:
    """jh-hazard-662: True if this event id was not delivered before. Marking is a separate step, after delivery."""
    return event_id not in _SEEN.setdefault(feed, {})


def _mark(feed: str, event_id: str) -> None:
    """jh-hazard-662: record a delivered event id with the time; old ids (7 days) go first, then the oldest past the cap."""
    now = time.time()
    s = _SEEN.setdefault(feed, {})
    s[event_id] = now
    for k in [k for k, t in s.items() if now - t > _SEEN_DAYS * 86400]:
        del s[k]
    if len(s) > _SEEN_CAP:
        for k in sorted(s, key=s.get)[:len(s) - _SEEN_CAP]:
            del s[k]


def _seen_path(hass) -> str:
    from .paths import config_path_str
    return config_path_str("jarvis", "hazard_seen.json", hass=hass)


def _load_seen(hass) -> None:
    """jh-hazard-662: read the seen ids once per run (a missing or broken file means none)."""
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    try:
        import json
        with open(_seen_path(hass), encoding="utf-8") as f:
            data = json.load(f)
        now = time.time()
        for feed in _SEEN:
            for k, t in ((data or {}).get(feed) or {}).items():
                if now - float(t) <= _SEEN_DAYS * 86400:
                    _SEEN[feed].setdefault(k, float(t))
    except Exception:
        pass


def _save_seen(hass) -> None:
    try:
        import json, os
        path = _seen_path(hass)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_SEEN, f)
        os.replace(tmp, path)
    except Exception as exc:
        _LOGGER.debug("hazard: saving the seen list failed: %s", exc)


async def _get_json(hass, url: str, params: dict | None = None) -> Optional[dict]:
    """GET JSON with the required User-Agent. Returns parsed dict or None on any
    failure (never raises, never fabricates)."""
    try:
        import aiohttp
        from homeassistant.helpers.aiohttp_client import async_get_clientsession
        session = async_get_clientsession(hass)
        headers = {"User-Agent": _USER_AGENT, "Accept": "application/geo+json"}
        async with session.get(
            url, params=params, headers=headers,
            timeout=aiohttp.ClientTimeout(total=20),
        ) as resp:
            if resp.status != 200:
                _LOGGER.debug("hazard: %s → HTTP %s", url, resp.status)
                return None
            return await resp.json(content_type=None)
    except Exception as exc:
        _LOGGER.debug("hazard: fetch failed %s: %s", url, exc)
        return None


# ── individual feeds ─────────────────────────────────────────────────────────

async def _check_earthquakes(hass, lat: float, lon: float, include_seen: bool = False) -> list[dict]:
    """USGS FDSN, bounding-box + min-mag scoped. Returns NEW nearby quakes (with include_seen also those already announced)."""
    radius = _cfg_num("hazard_quake_radius_km", _DEF_QUAKE_RADIUS_KM)
    min_mag = _cfg_num("hazard_quake_min_mag", _DEF_QUAKE_MIN_MAG)
    min_lat, max_lat, min_lon, max_lon = _bbox(lat, lon, radius)
    params = {
        "format": "geojson",
        "starttime": time.strftime("%Y-%m-%dT%H:%M:%S",
                                    time.gmtime(time.time() - 3600)),  # last hour
        "minlatitude": f"{min_lat:.4f}", "maxlatitude": f"{max_lat:.4f}",
        "minlongitude": f"{min_lon:.4f}", "maxlongitude": f"{max_lon:.4f}",
        "minmagnitude": f"{min_mag:.1f}", "orderby": "time",
    }
    data = await _get_json(hass, _USGS_FDSN, params)
    if not data or "features" not in data:
        return []
    out = []
    for feat in data.get("features", []):
        try:
            eid = feat.get("id")
            props = feat.get("properties", {}) or {}
            coords = (feat.get("geometry", {}) or {}).get("coordinates", [])
            if not eid or len(coords) < 2:
                continue
            qlon, qlat = float(coords[0]), float(coords[1])
            dist = _haversine_km(lat, lon, qlat, qlon)
            if dist > radius:                     # exact radius (bbox is square)
                continue
            if not include_seen and not _is_new("quake", eid):         # already alerted (jh-hazard-662: marked after delivery)
                continue
            out.append({
                "id": eid,
                "mag": props.get("mag"),
                "place": props.get("place") or "unknown location",
                "dist_km": round(dist),
                "url": props.get("url"),
            })
        except Exception:
            continue
    return out


async def _check_weather(hass, lat: float, lon: float, include_seen: bool = False) -> list[dict]:
    """NWS active alerts for the home point, filtered to notable severities."""
    sevs = _cfg("hazard_wx_severities", None) or _DEF_WX_SEVERITIES
    sevs = tuple(sevs) if isinstance(sevs, (list, tuple)) else _DEF_WX_SEVERITIES
    params = {"point": f"{lat:.4f},{lon:.4f}"}
    data = await _get_json(hass, _NWS_ACTIVE, params)
    if not data or "features" not in data:
        return []
    out = []
    for feat in data.get("features", []):
        try:
            eid = feat.get("id")
            props = feat.get("properties", {}) or {}
            severity = props.get("severity") or "Unknown"
            if severity not in sevs:
                continue
            if not eid or not (include_seen or _is_new("wx", eid)):
                continue
            out.append({
                "id": eid,
                "event": props.get("event") or "Weather alert",
                "severity": severity,
                "headline": props.get("headline") or "",
                "area": props.get("areaDesc") or "",
                "instruction": props.get("instruction") or "",
            })
        except Exception:
            continue
    return out


async def _check_disasters(hass, lat: float, lon: float, include_seen: bool = False) -> list[dict]:
    """NASA EONET open natural events, bbox-scoped + exact-radius filtered."""
    radius = _cfg_num("hazard_disaster_radius_km", _DEF_DISASTER_RADIUS_KM)
    days = int(_cfg_num("hazard_disaster_days", _DEF_DISASTER_DAYS))
    min_lat, max_lat, min_lon, max_lon = _bbox(lat, lon, radius)
    # EONET bbox order is minlon,maxlat,maxlon,minlat (WWSE)
    params = {
        "status": "open", "days": str(days),
        "bbox": f"{min_lon:.4f},{max_lat:.4f},{max_lon:.4f},{min_lat:.4f}",
    }
    data = await _get_json(hass, _EONET_EVENTS, params)
    if not data or "events" not in data:
        return []
    out = []
    for ev in data.get("events", []):
        try:
            eid = ev.get("id")
            if not eid:
                continue
            # nearest geometry point to home
            best = None
            for g in ev.get("geometry", []) or []:
                c = g.get("coordinates")
                if not c or len(c) < 2:
                    continue
                try:
                    elon, elat = float(c[0]), float(c[1])
                except Exception:
                    continue
                d = _haversine_km(lat, lon, elat, elon)
                if best is None or d < best:
                    best = d
            if best is None or best > radius:
                continue
            if not include_seen and not _is_new("disaster", eid):
                continue
            cats = ", ".join(c.get("title", "") for c in ev.get("categories", []) if c)
            out.append({
                "id": eid,
                "title": ev.get("title") or "Natural event",
                "category": cats or "event",
                "dist_km": round(best),
                "url": (ev.get("sources") or [{}])[0].get("url") if ev.get("sources") else None,
            })
        except Exception:
            continue
    return out


# ── message formatting ───────────────────────────────────────────────────────

def _fmt_quake(q: dict, honorific: str) -> str:
    mag = q.get("mag")
    magtxt = f"magnitude {mag:.1f}" if isinstance(mag, (int, float)) else "an earthquake"
    return (f"Seismic alert, {honorific}. A {magtxt} earthquake was just "
            f"recorded {q['dist_km']} km away — {q['place']}.")


def _fmt_weather(w: dict, honorific: str) -> str:
    base = f"{w['severity']} weather alert, {honorific}: {w['event']}"
    if w.get("area"):
        base += f" for {w['area']}"
    base += "."
    if w.get("instruction"):
        base += f" {w['instruction'][:200]}"
    return base


def _fmt_disaster(d: dict, honorific: str) -> str:
    return (f"Natural hazard nearby, {honorific}: {d['title']} ({d['category']}), "
            f"about {d['dist_km']} km away.")


def _quiet_now(hass) -> bool:
    """jh-hazard-662: the household's quiet hours (the observer window)."""
    try:
        from . import sleep_detection

        def _live(key, default):   # the panel's live value first, then the saved config
            try:
                from .const import DOMAIN
                for data in (hass.data.get(DOMAIN) or {}).values():
                    rc = data.get("runtime_config") if isinstance(data, dict) else None
                    if isinstance(rc, dict) and rc.get(key) not in (None, ""):
                        return rc[key]
            except Exception:
                pass
            return _cfg(key, default)
        return sleep_detection._in_quiet_hours(str(_live("observer_quiet_start", "22:00")), str(_live("observer_quiet_end", "07:00")))
    except Exception:
        return False


# ── the periodic entry point (called on an interval from __init__) ───────────

async def periodic_check(hass, honorific: str = "sir") -> dict:
    """Poll all enabled feeds once; push/speak any NEW nearby significant events.
    Returns a small summary dict. Never raises."""
    if not _enabled():
        return {"skipped": "disabled"}

    center = _home_latlon(hass)
    if center is None:
        _LOGGER.debug("hazard: no home coordinates available; skipping")
        return {"skipped": "no_location"}
    lat, lon = center

    fired = {"quake": 0, "wx": 0, "disaster": 0}

    await hass.async_add_executor_job(_load_seen, hass)   # jh-hazard-662

    async def _announce(action_key: str, message: str, urgent: bool = True) -> bool:
        # deliver via the same paths every other JARVIS alert uses; True when it went out (push or speech)
        delivered = False
        try:   # no form of address set: no stray comma in the message either
            from .text_tidy import tidy_address
            message = tidy_address(message)
        except Exception:
            pass
        try:
            from . import cognitive_core as cc
            config = getattr(cc, "_CORE", None)
            cfg_obj = getattr(config, "config", None) if config else None
            await cc._notify_all_devices(hass, cfg_obj, message, _ACTION[action_key])
            delivered = True
        except Exception as exc:
            _LOGGER.debug("hazard: notify failed: %s", exc)
        # also speak it, if announcements are on and speakers exist (jh-hazard-662: in quiet hours only an urgent event)
        try:
            if urgent or not _quiet_now(hass):
                from . import tts_helper, audio_routing
                tts = tts_helper.find_best_tts_entity(hass)
                spk = audio_routing.speakers_in_area(hass, None)
                if tts and spk and await tts_helper.async_announce(hass, message, tts, spk, context="hazard") is not False:
                    delivered = True
        except Exception:
            pass
        return delivered

    async def _feed(check) -> list[dict]:   # jh-hazard-feed-791: a feed that fails does not stop the others
        try:
            return await check(hass, lat, lon)
        except Exception as exc:
            _LOGGER.warning("JARVIS hazard check %s failed: %s", getattr(check, "__name__", check), exc)
            return []

    # Earthquakes
    if _cfg("hazard_quakes_on", True):
        for q in await _feed(_check_earthquakes):
            mag = q.get("mag")
            if await _announce("quake", _fmt_quake(q, honorific), urgent=isinstance(mag, (int, float)) and mag >= 5.0):
                _mark("quake", q["id"])
                fired["quake"] += 1

    # Weather
    if _cfg("hazard_weather_on", True):
        for w in await _feed(_check_weather):
            if await _announce("wx", _fmt_weather(w, honorific), urgent=(w.get("severity") == "Extreme")):
                _mark("wx", w["id"])
                fired["wx"] += 1

    # Disasters
    if _cfg("hazard_disasters_on", True):
        for d in await _feed(_check_disasters):
            if await _announce("disaster", _fmt_disaster(d, honorific), urgent=False):
                _mark("disaster", d["id"])
                fired["disaster"] += 1

    if sum(fired.values()):
        await hass.async_add_executor_job(_save_seen, hass)   # jh-hazard-662
    total = sum(fired.values())
    if total:
        _LOGGER.info("hazard: %d new alert(s) — %s", total, fired)
    return {"checked": True, "fired": fired, "center": [round(lat, 3), round(lon, 3)]}


async def scan_now(hass, honorific: str = "sir") -> dict:
    """On-demand read-only scan for the agent tool / panel test. Queries all
    feeds and returns what's currently active near home WITHOUT touching the
    dedup sets or announcing — so asking 'any hazards?' never suppresses the
    background monitor's future alerts, and never double-speaks. Never raises."""
    center = _home_latlon(hass)
    if center is None:
        return {"ok": False, "error": "no home location configured"}
    lat, lon = center

    # everything active, also what was announced before; nothing is marked
    quakes = await _check_earthquakes(hass, lat, lon, include_seen=True)
    wx = await _check_weather(hass, lat, lon, include_seen=True)
    disasters = await _check_disasters(hass, lat, lon, include_seen=True)

    return {
        "ok": True,
        "center": [round(lat, 3), round(lon, 3)],
        "earthquakes": quakes,
        "weather": wx,
        "disasters": disasters,
        "counts": {"earthquakes": len(quakes), "weather": len(wx),
                   "disasters": len(disasters)},
    }


async def status(hass) -> dict:
    """Panel status: config + what the monitor would watch, without alerting.
    Runs a *read-only* count so the user can confirm it's wired to their area."""
    center = _home_latlon(hass)
    out = {
        "enabled": _enabled(),
        "center": [round(center[0], 3), round(center[1], 3)] if center else None,
        "using_override": bool(_cfg("hazard_lat", None) and _cfg("hazard_lon", None)),
        "quake_radius_km": _cfg_num("hazard_quake_radius_km", _DEF_QUAKE_RADIUS_KM),
        "quake_min_mag": _cfg_num("hazard_quake_min_mag", _DEF_QUAKE_MIN_MAG),
        "disaster_radius_km": _cfg_num("hazard_disaster_radius_km", _DEF_DISASTER_RADIUS_KM),
        "feeds": {
            "earthquakes": bool(_cfg("hazard_quakes_on", True)),
            "weather": bool(_cfg("hazard_weather_on", True)),
            "disasters": bool(_cfg("hazard_disasters_on", True)),
        },
    }
    return out
