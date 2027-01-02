"""
JARVIS — Centralized Configuration.

Single source of truth for all JARVIS settings EXCEPT credentials — API keys
live only in secrets.yaml (see ha_secrets.py); set()/set_many()/init_from_entry()
refuse to store them here, so config.json can never hold a plaintext key again.

Config file: /config/jarvis/config.json

Lifecycle (v6.45.0 — config-entry-only, no add-on):
  1. Integration loads → reads config.json
  2. Panel / Configure-dialog changes → written to config.json + in-memory cache
  3. Restart → config.json persists, in-memory reloads from it

All modules should import and use `get()` and `set()` from this module
instead of reading from entry.options or hass.data directly.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path
from typing import Any, Optional

from .paths import config_path

_LOGGER = logging.getLogger(__name__)

CONFIG_PATH = config_path("jarvis", "config.json")
_lock = threading.Lock()
_cache: dict = {}
_loaded = False
_entry_credential_fallback: dict[str, str] = {}
# v6.48.0 hardening: set when a hand-edited config.json couldn't be used
# (invalid JSON, or valid JSON whose top level isn't an object). The bad
# file is sidelined — never deleted — and defaults take over, so a typo in
# the file can no longer kill integration setup (which killed the panel).
last_load_error: Optional[str] = None


def set_config_path(path: str | Path) -> None:
    """Point the runtime config store at Home Assistant's active config dir."""
    global CONFIG_PATH, _loaded
    new_path = Path(path)
    if new_path != CONFIG_PATH:
        CONFIG_PATH = new_path
        _loaded = False


# jh-listval-940: the settings that are a list of ids or names and that the panel saves as a list
LIST_KEYS = frozenset((
    "presence_only_entities", "outdoor_areas", "outdoor_entities", "indoor_entities", "voice_confirm_entities",
    "energy_mode_bump", "tts_premium_contexts", "bedroom_areas", "lab_areas"))
_LIST_TOLD: set = set()   # list settings named in the log because they cannot be read


def _json_list(text: str) -> Optional[list]:
    try:
        out = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(out, list) or any(isinstance(x, (list, dict)) for x in out):
        return None
    return [str(x).strip() for x in out if x is not None and str(x).strip()]


def _is_cut(value) -> bool:
    """A list that starts as the single characters of a text: no id or name of one character contains such a mark."""
    run = []
    for x in value:
        if not isinstance(x, str) or len(x) != 1:
            break
        run.append(x)
    return len(run) > 1 and (run[0] == "[" or (len(run) == len(value) and any(c in run for c in ',."')))


def list_value(value) -> Optional[list]:
    """What a list setting means: a list is itself; a JSON text of a list, a comma-separated text and either of them cut into single
    characters are turned back into the list. None when it cannot be read."""
    if isinstance(value, (list, tuple)):
        if not _is_cut(value):
            return list(value)
        n = next((i for i, x in enumerate(value) if not isinstance(x, str) or len(x) != 1), len(value))
        text, rest = "".join(value[:n]), list(value[n:])   # rest: what was typed behind the characters
        if text.startswith("["):
            out = _json_list(text)
            if out is None:   # saved once more by the panel: the commas and spaces were lost
                out = _json_list(text.replace('""', '","'))
            return None if out is None else out + rest
        parts = [p.strip() for p in text.split(",")]
        ok = all(parts) and (len(parts) > 1 or re.fullmatch(r"!?[a-z0-9_*?]+\.[a-z0-9_*?]+", text))
        return parts if ok and not any(c in text for c in '[]{}"') else None
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in ("[", "{") or '"' in text:
            return _json_list(text)
        return [p.strip() for p in text.split(",") if p.strip()]
    return None


def _repair_lists(cfg: dict) -> bool:
    """The stored list settings that are no list any more, turned back into one. One that cannot be read stays as it is."""
    fixed = []
    for key in LIST_KEYS:
        value = cfg.get(key)
        if not (isinstance(value, str) and value.strip()) and not (isinstance(value, list) and _is_cut(value)):
            continue
        out = list_value(value)
        if out is not None:
            cfg[key] = out
            fixed.append(key)
        elif key not in _LIST_TOLD:
            _LIST_TOLD.add(key)
            _LOGGER.warning("JARVIS config: the setting %s is not a list and cannot be read; choose it again in Settings", key)
    if fixed:
        _LOGGER.warning("JARVIS config: repaired the list setting(s) %s", ", ".join(sorted(fixed)))
    return bool(fixed)


def _ensure_dir():
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)


def _sideline_corrupt(reason: str) -> None:
    """Move the unusable config aside (preserving the user's edits for
    recovery) and record why. Best-effort — failure to move must not stop
    startup either."""
    global last_load_error
    import time as _t
    dest = CONFIG_PATH.with_name(
        CONFIG_PATH.name + f".corrupt-{int(_t.time())}")
    try:
        CONFIG_PATH.rename(dest)
        last_load_error = f"{reason} — file preserved at {dest.name}"
    except Exception:
        last_load_error = f"{reason} — could not sideline file"
    _LOGGER.error(
        "JARVIS config.json unusable (%s). Starting with defaults; "
        "your file was kept for recovery. Fix the JSON and settings return.",
        last_load_error,
    )


def load() -> dict:
    """Load config from disk into cache. A file that can't be parsed, or
    parses to something that isn't a JSON object, is sidelined instead of
    crashing setup (v6.48.0 — a hand-edited config took the panel down)."""
    global _cache, _loaded, last_load_error
    _ensure_dir()
    repaired = False
    with _lock:
        last_load_error = None
        try:
            if CONFIG_PATH.exists():
                with open(CONFIG_PATH) as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    _cache = data
                    try:   # jh-listval-940: a fault in the repair never costs the stored settings
                        repaired = _repair_lists(_cache)
                    except Exception as exc:  # noqa: BLE001
                        _LOGGER.warning("JARVIS config: the list settings were not repaired: %s", type(exc).__name__)
                else:
                    _cache = {}
                    _sideline_corrupt(
                        f"top level is {type(data).__name__}, expected object")
            else:
                _cache = {}
            _loaded = True
            _LOGGER.info(
                "JARVIS config loaded: %d keys from %s",
                len(_cache), CONFIG_PATH,
            )
        except json.JSONDecodeError as exc:
            _cache = {}
            _loaded = True
            _sideline_corrupt(f"invalid JSON: {exc}")
        except Exception as exc:
            _LOGGER.warning("JARVIS config load error: %s", exc)
            _cache = {}
            _loaded = True
    if repaired:
        save()
    return dict(_cache)


def _cache_dict() -> dict:
    """Belt-and-braces: the cache is ALWAYS a dict at point of use, even if
    something replaced it at runtime."""
    global _cache
    if not isinstance(_cache, dict):
        _LOGGER.error("JARVIS config cache was %s — resetting to {}",
                      type(_cache).__name__)
        _cache = {}
    return _cache


def save() -> bool:
    """Persist current cache to disk. jh-savefail-838: False when it could not be written."""
    _ensure_dir()
    with _lock:
        try:
            # Write atomically via temp file
            tmp = CONFIG_PATH.with_suffix(".tmp")
            with open(tmp, "w") as f:
                json.dump(_cache, f, indent=2, default=str)
            tmp.replace(CONFIG_PATH)
            return True
        except Exception as exc:
            _LOGGER.warning("JARVIS config save error: %s", exc)
            return False


def get(key: str, default: Any = None) -> Any:
    """Read a config value. Loads from disk on first access."""
    global _loaded
    if not _loaded:
        load()
    with _lock:
        return _cache_dict().get(key, default)


def get_all() -> dict:
    """Return a copy of the entire config."""
    global _loaded
    if not _loaded:
        load()
    with _lock:
        return dict(_cache_dict())


def get_entry_credential_fallback(provider: str) -> str:
    """Return a legacy entry credential kept in memory until migration succeeds."""
    return _entry_credential_fallback.get(provider, "")


def effective_config(entry=None) -> dict:
    """The single source of truth for runtime config (v6.82.0).

    Merges the HA config entry (data, then options) with the panel config
    (config.json), letting the panel win — but only where the panel sets a
    meaningful (non-empty) value, so a blank panel field can't wipe a real
    credential carried on the entry. Use this for ALL provider/model/key
    resolution (boot client, conversation, agent, observer) so no two code
    paths can disagree about which LLM to run.

    Blocking on first access (loads config.json); from async code call via the
    executor: await hass.async_add_executor_job(jarvis_config.effective_config, entry)
    Tolerates entry=None (returns just the panel config).
    """
    cfg = get_all()
    merged: dict = {}
    if entry is not None:
        merged.update(dict(getattr(entry, "data", None) or {}))
        merged.update(dict(getattr(entry, "options", None) or {}))
    for k, v in cfg.items():
        if v is None or v == "":
            continue      # a blank panel value must not clobber the entry
        merged[k] = v
    # Credentials live in secrets.yaml and win over config/entry (v6.83.0).
    from . import ha_secrets
    return ha_secrets.overlay_credentials(merged)


def effective_config_with_runtime(entry=None, runtime_config: dict | None = None) -> dict:
    """:func:`effective_config` with live panel ``runtime_config`` overlaid.

    ``runtime_config`` (held in ``hass.data`` and written by the panel for
    no-reload changes) carries the freshest values; this returns the full merged
    view a subsystem should act on. Use it anywhere a subsystem is (re)started
    from the current config — a panel install has empty entry.data/options, so
    building config from the entry alone would drop every config.json setting.
    Blocking (loads config.json); from async code call via the executor.
    """
    cfg = effective_config(entry)
    if runtime_config:
        for k, v in runtime_config.items():
            if v is not None and v != "":
                cfg[k] = v
    return cfg


def runtime_get(hass, entry, key: str, default=None):
    """Fast, single-key config read matching :func:`effective_config` precedence,
    for hot paths that can't afford the blocking full merge on every read:
    runtime_config (panel-live) → config.json → entry.options → entry.data →
    default. In-memory after boot.

    Use this instead of reading ``entry.options``/``entry.data`` directly — on a
    panel-configured install those are empty, so a direct read silently returns
    the default for anything set via the panel or config.json (the recurring
    divergence class behind several past bugs). Never raises.
    """
    # runtime_config — the panel's live, no-reload values.
    try:
        from .const import DOMAIN
        if hass is not None and entry is not None:
            data = hass.data.get(DOMAIN, {}).get(getattr(entry, "entry_id", None), {})
            rc = data.get("runtime_config", {}) if isinstance(data, dict) else {}
            if key in rc and rc[key] not in (None, ""):
                return rc[key]
    except Exception:
        pass
    # config.json — the persisted panel config (wins over the entry, per
    # effective_config); cached in-memory after boot.
    try:
        v = get(key, None)
        if v not in (None, ""):
            return v
    except Exception:
        pass
    # entry options/data — authoritative on a YAML install, empty on a panel one.
    if entry is not None:
        opts = getattr(entry, "options", None) or {}
        if key in opts:
            return opts[key]
        data_ = getattr(entry, "data", None) or {}
        if key in data_:
            return data_[key]
    return default


def _drop_credentials(updates: dict) -> dict:
    """Strip any credential key (const.PROVIDER_API_KEY_FIELDS / legacy names) —
    those live only in secrets.yaml now, never in config.json. Guards against a
    future call site accidentally re-introducing the old plaintext leak."""
    from . import ha_secrets
    dropped = [k for k in updates if k in ha_secrets.CREDENTIAL_KEYS]
    if dropped:
        _LOGGER.warning(
            "JARVIS config: refusing to store credential key(s) %s in config.json "
            "— use ha_secrets.set_provider_key_sync instead", dropped)
    return {k: v for k, v in updates.items() if k not in ha_secrets.CREDENTIAL_KEYS}


def set(key: str, value: Any) -> None:
    """Set a config value and persist to disk."""
    global _loaded
    if not _loaded:
        load()
    if not _drop_credentials({key: value}):
        return
    with _lock:
        _cache_dict()[key] = value
    save()
    _LOGGER.debug("JARVIS config set: %s = %s", key, str(value)[:100])


def set_many(updates: dict) -> bool:
    """Set multiple config values and persist. False: they count now, but could not be written to disk."""
    global _loaded
    if not _loaded:
        load()
    updates = _drop_credentials(updates)
    if not updates:
        return True
    with _lock:
        _cache_dict().update(updates)
    saved = save()
    _LOGGER.debug("JARVIS config set_many: %d keys", len(updates))
    return saved


def delete(key: str) -> None:
    """Remove a config key."""
    global _loaded
    if not _loaded:
        load()
    with _lock:
        _cache_dict().pop(key, None)
    save()


def init_from_addon(addon_options: dict) -> None:
    """
    Called by bootstrap/run.sh on addon startup.
    Writes addon options to config.json, but only for keys that
    aren't already set (preserves panel overrides).
    """
    global _loaded
    if not _loaded:
        load()

    updated = 0
    from . import ha_secrets
    with _lock:
        for key, value in addon_options.items():
            if key in ha_secrets.CREDENTIAL_KEYS:
                if value:
                    ha_secrets.set_secret_sync(ha_secrets.secret_key_for(key), value)
                continue
            if key not in _cache_dict():
                _cache_dict()[key] = value
                updated += 1

    if updated:
        save()
        _LOGGER.info(
            "JARVIS config: merged %d addon options (preserved %d panel overrides)",
            updated, len(addon_options) - updated,
        )


def init_from_entry(entry_data: dict, entry_options: dict) -> None:
    """
    Called when the HA integration loads. Backfills any settings
    from the entry that aren't in config.json yet.
    """
    global _loaded, _entry_credential_fallback
    if not _loaded:
        load()

    from . import ha_secrets
    from .const import CONF_API_KEY, PROVIDER_API_KEY_FIELDS

    merged = dict(entry_data or {})
    for key, value in dict(entry_options or {}).items():
        if key not in ha_secrets.CREDENTIAL_KEYS or value not in (None, ""):
            merged[key] = value
    provider = merged.get("llm_provider", "groq")
    credential_providers = {
        field: provider_name
        for provider_name, field in PROVIDER_API_KEY_FIELDS.items()
        if field
    }
    credential_providers["groq_api_key"] = "groq"
    updated = 0
    with _lock:
        for key, value in merged.items():
            if key in ha_secrets.CREDENTIAL_KEYS:
                if value:
                    fallback_provider = (
                        provider if key == CONF_API_KEY else credential_providers.get(key)
                    )
                    if fallback_provider:
                        _entry_credential_fallback[fallback_provider] = str(value)
                continue   # secrets.yaml only — never backfilled into config.json
            if key not in _cache_dict() and value:
                _cache_dict()[key] = value
                updated += 1

    if updated:
        save()
        _LOGGER.debug(
            "JARVIS config: backfilled %d keys from integration entry",
            updated,
        )
