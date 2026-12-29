"""JARVIS — constants."""

DOMAIN = "jarvis"


def jh_ha_zone():
    """jh-r23-tz (step 165, review round 23 #8): Home Assistant's configured time zone, or None for the process clock: when
    Home Assistant cannot be read, or its zone is still the unconfigured default UTC (then a UTC container clock is the same,
    and tests that build their times on the process clock keep working)."""
    try:
        from homeassistant.util import dt as _jh_u
        z = _jh_u.DEFAULT_TIME_ZONE
        name = str(getattr(z, "key", None) or getattr(z, "zone", None) or z or "")
        import datetime as _jh_d
        if not isinstance(z, _jh_d.tzinfo):
            return None
        return None if name.upper() in ("UTC", "ETC/UTC", "Z", "UTC+00:00") else z
    except Exception:  # noqa: BLE001
        return None


def jh_local_now(naive=True):
    """jh-r23-tz (step 165, review round 23 #8): now as wall-clock time in Home Assistant's time zone (the container's own
    clock may be UTC), naive by default so it compares with the naive local times JARVIS stores; the process clock when
    jh_ha_zone() gives none."""
    import datetime as _jh_d
    z = jh_ha_zone()
    if z is None:
        return _jh_d.datetime.now()
    n = _jh_d.datetime.now(z)
    return n.replace(tzinfo=None) if naive else n


def jh_stamp_epoch(ts):
    """jh-r24-tz (step 166, review round 24 #7): the epoch of a stamp JARVIS wrote as naive wall-clock time in Home Assistant's
    zone (state_changes and commands: jh_local_now / jh_local_dt), read in that same zone; the process clock when jh_ha_zone()
    gives none (as it was written then). An aware stamp keeps its own offset. A wall time that occurs twice when the clocks go
    back is its first occurrence."""
    import datetime as _jh_d
    d = ts if isinstance(ts, _jh_d.datetime) else _jh_d.datetime.fromisoformat(str(ts).strip().replace("Z", "+00:00"))
    if d.tzinfo is None:
        z = jh_ha_zone()
        d = d.replace(tzinfo=z) if z is not None else d.astimezone()
    return d.timestamp()


def jh_utc_to_local(ts):
    """jh-r24-tz: a naive UTC stamp (database.py's activity_log) as naive wall-clock time in Home Assistant's zone; unchanged
    when jh_ha_zone() gives none (one process clock on both sides, as upstream)."""
    import datetime as _jh_d
    d = ts if isinstance(ts, _jh_d.datetime) else _jh_d.datetime.fromisoformat(str(ts).strip().replace("Z", "+00:00"))
    if jh_ha_zone() is None:
        return d.replace(tzinfo=None)
    if d.tzinfo is None:
        d = d.replace(tzinfo=_jh_d.timezone.utc)
    return jh_local_dt(d.timestamp())


def jh_local_to_utc(ts):
    """jh-r24-tz: naive wall-clock time in Home Assistant's zone as a naive UTC time (for a query on activity_log); unchanged
    when jh_ha_zone() gives none."""
    import datetime as _jh_d
    d = ts if isinstance(ts, _jh_d.datetime) else _jh_d.datetime.fromisoformat(str(ts).strip())
    if jh_ha_zone() is None:
        return d.replace(tzinfo=None)
    return _jh_d.datetime.fromtimestamp(jh_stamp_epoch(d), _jh_d.timezone.utc).replace(tzinfo=None)


def jh_local_dt(ts, naive=True):
    """jh-r23-tz: an epoch time as wall-clock time in Home Assistant's time zone (the process clock when jh_ha_zone() gives
    none)."""
    import datetime as _jh_d
    z = jh_ha_zone()
    if z is None:
        return _jh_d.datetime.fromtimestamp(float(ts))
    v = _jh_d.datetime.fromtimestamp(float(ts), z)
    return v.replace(tzinfo=None) if naive else v

CONF_API_KEY              = "api_key"
CONF_MODEL                = "model"
CONF_HONORIFIC            = "honorific"
# Legacy single speaker list — kept for backward compat. New installs use the
# three-tier system below.
CONF_CAST_SPEAKERS        = "cast_speakers"
# Three-tier audio architecture
CONF_VOICE_SATELLITES     = "voice_satellites"      # Listening devices (mics)
CONF_REPLY_SPEAKERS       = "reply_speakers"        # Good speakers for direct replies
CONF_BROADCAST_SPEAKERS   = "broadcast_speakers"    # Speakers for proactive announcements
CONF_ROOM_ROUTING         = "room_routing"          # Match satellite to nearest reply speaker by area
CONF_TTS_ENGINE           = "tts_engine"
CONF_TTS_PREMIUM_ENGINE   = "tts_premium_engine"
CONF_TTS_PREMIUM_CONTEXTS = "tts_premium_contexts"
CONF_USE_HASS_API         = "use_hass_api"
# Additional Home Assistant LLM API ids to expose alongside the built-in
# "assist" API (#564) — e.g. the MCP Client integration or HACS LLM-tool
# providers. A list of api ids; "assist" is always included implicitly.
CONF_EXTRA_LLM_APIS       = "extra_llm_apis"
CONF_CAST_ANNOUNCE        = "cast_announce"
CONF_DIRECTIVE            = "directive"
CONF_DIRECTIVE_PRESET     = "directive_preset"
# Opt-in: let web_research escalate to the configured LLM's own web-grounding
# tool (currently Gemini only) when the primary backend (DDG/SearXNG) comes
# back empty. Off by default — it's an extra LLM call the user hasn't
# explicitly asked for, and only Gemini keys are billed per grounding call.
CONF_WEB_RESEARCH_LLM_FALLBACK = "web_research_llm_fallback"
DEFAULT_WEB_RESEARCH_LLM_FALLBACK = False

# ─── v5.3 Observer Mode — area-registry-driven ───────────────────────────────
#
# The user flags bedrooms per HA area via a toggle. JARVIS reads HA's area
# registry to discover satellites, speakers, and presence sensors per area.
# No duplicate room model — HA is the source of truth.

CONF_OBSERVER_ENABLED         = "observer_enabled"
# v5.4.7 master kill switch — when False, NOTHING speaks proactively.
# Only direct "Hey JARVIS" responses still work.
CONF_ANNOUNCEMENTS_ENABLED    = "announcements_enabled"
# v5.4.7 per-subsystem toggle for Sentinel (anomaly detection announcements).
CONF_SENTINEL_ENABLED         = "sentinel_enabled"
CONF_OBSERVER_QUIET_START     = "observer_quiet_start"     # e.g. "22:00"
CONF_OBSERVER_QUIET_END       = "observer_quiet_end"       # e.g. "07:00"
CONF_BEDROOM_AREAS            = "bedroom_areas"            # list of area_ids
CONF_BROADCAST_GROUP          = "broadcast_group"          # media_player entity (the Cast group)

# Per-tier LLM provider selection. Each tier can use a different provider.
CONF_GEMINI_API_KEY           = "gemini_api_key"
CONF_OPENAI_API_KEY           = "openai_api_key"
CONF_ANTHROPIC_API_KEY        = "anthropic_api_key"
CONF_CUSTOM_API_KEY           = "custom_api_key"
CONF_CUSTOM_BASE_URL          = "custom_base_url"
CONF_OLLAMA_BASE_URL          = "ollama_base_url"
CONF_CLASSIFIER_PROVIDER      = "classifier_provider"
CONF_CLASSIFIER_MODEL         = "classifier_model"
CONF_REASONING_PROVIDER       = "reasoning_provider"
CONF_REASONING_MODEL          = "reasoning_model"
CONF_REVIEW_PROVIDER          = "review_provider"
CONF_REVIEW_MODEL             = "review_model"
# Fast-chat tier (latency work): a small, fast local model answers simple
# conversational turns that the regex engine couldn't template, while genuinely
# complex turns still escalate to the big Main Agent model. Routed by the same
# score_complexity local_engine already computes — a turn that escalates but
# scores below the threshold is "conversational but un-templatable".
CONF_FAST_CHAT_ENABLED        = "fast_chat_enabled"
CONF_FAST_PROVIDER            = "fast_provider"      # blank → same as Main Agent
CONF_FAST_MODEL               = "fast_model"
CONF_FAST_MAX_COMPLEXITY      = "fast_chat_max_complexity"

# Every cloud/self-hosted provider gets its own credential field, so keys for
# multiple providers can coexist (e.g. Groq for the Main Agent, Gemini for the
# Observer tiers) instead of one shared field clobbering whichever was there.
# ollama has no key — only a reachable llm_base_url.
PROVIDER_API_KEY_FIELDS = {
    "groq":      CONF_API_KEY,
    "openai":    CONF_OPENAI_API_KEY,
    "anthropic": CONF_ANTHROPIC_API_KEY,
    "gemini":    CONF_GEMINI_API_KEY,
    "custom":    CONF_CUSTOM_API_KEY,
    "ollama":    None,
}

# Custom and Ollama each keep their own endpoint so configuring one can't
# overwrite the other; every other provider uses its canonical cloud endpoint.
PROVIDER_BASE_URL_FIELDS = {
    "custom": CONF_CUSTOM_BASE_URL,
    "ollama": CONF_OLLAMA_BASE_URL,
}


def resolve_provider_base_url(config: dict, provider: str) -> str | None:
    """The base URL `provider` should use: its own field first (falls back to
    the legacy shared `llm_base_url` for installs migrating off it), else None
    for cloud providers with a canonical endpoint."""
    field = PROVIDER_BASE_URL_FIELDS.get(provider)
    if not field:
        return None
    return config.get(field) or config.get("llm_base_url") or None


# The address Ollama listens on for a stock Home Assistant OS + Ollama add-on
# install. The LLM provider factory (``llm_provider.create_provider``), the
# embeddings layer, and the service-health check all fall back to THIS when the
# base URL is left blank, so a blank-URL Ollama install reads as "configured and
# reachable" everywhere instead of one layer happily using the default while
# another reports the service off. Keep it as the single source of that default.
DEFAULT_OLLAMA_BASE_URL = "http://homeassistant.local:11434/v1"

CONF_NOTIFY_SERVICE           = "notify_service"

# ─── Driving Mode (v7.89.0) ──────────────────────────────────────────────────
# When the phone is projecting to the car (Android Auto), route selected
# proactive alerts to the car screen as mobile_app `car_ui` notifications
# instead of speaking them to an empty house. General mechanism: driven by a
# head-unit-connected binary_sensor (auto-detected when unset) + per-category
# opt-in. No hard-coded entity IDs.
CONF_DRIVING_MODE_ENABLED     = "driving_mode_enabled"        # master switch
CONF_DRIVING_CAR_SENSOR       = "driving_car_sensor"          # binary_sensor entity_id; blank = auto-detect *_android_auto
CONF_DRIVING_NOTIFY_BRIEFINGS = "driving_notify_briefings"    # route proactive briefings
CONF_DRIVING_NOTIFY_TRAVEL    = "driving_notify_travel"       # route departure / leave-now heads-ups
CONF_DRIVING_NOTIFY_SECURITY  = "driving_notify_security"     # route security / hazard / camera alerts
CONF_DRIVING_SUPPRESS_HOME    = "driving_suppress_home_audio" # while driving, skip the home spoken announcement for routed alerts

DEFAULT_DRIVING_MODE_ENABLED     = False
DEFAULT_DRIVING_NOTIFY_BRIEFINGS = True
DEFAULT_DRIVING_NOTIFY_TRAVEL    = True
DEFAULT_DRIVING_NOTIFY_SECURITY  = True
DEFAULT_DRIVING_SUPPRESS_HOME    = True

# Android notification channel used for car-screen alerts. A dedicated,
# high-importance channel is what lets the notification pop over the AA UI.
DRIVING_CHANNEL = "JARVIS Driving"

DEFAULT_OBSERVER_ENABLED      = False
DEFAULT_OBSERVER_QUIET_START  = "22:00"
DEFAULT_OBSERVER_QUIET_END    = "07:00"

# v5.4.8: default observer tiers to Groq instead of Gemini. The user
# already has a Groq API key; Llama 3.3 is excellent for classification
# and reasoning. This eliminates Gemini API cost for observer entirely.
# Groq's free tier handles typical home event volumes.
DEFAULT_CLASSIFIER_PROVIDER   = "groq"
DEFAULT_CLASSIFIER_MODEL      = "openai/gpt-oss-120b"
DEFAULT_REASONING_PROVIDER    = "groq"
DEFAULT_REASONING_MODEL       = "openai/gpt-oss-120b"
DEFAULT_REVIEW_PROVIDER       = "groq"
DEFAULT_REVIEW_MODEL          = "openai/gpt-oss-120b"

# Fast-chat tier defaults (latency work). Off until a fast model is named; the
# threshold is the same 70 local_engine uses as its local/LLM cutoff, so a turn
# that escalates yet scores below it is a simple conversational turn.
DEFAULT_FAST_CHAT_ENABLED     = False
DEFAULT_FAST_MAX_COMPLEXITY   = 70

# Urgency levels
URGENCY_LOW      = "low"
URGENCY_MEDIUM   = "medium"
URGENCY_HIGH     = "high"
URGENCY_CRITICAL = "critical"

URGENCY_LEVELS = [URGENCY_LOW, URGENCY_MEDIUM, URGENCY_HIGH, URGENCY_CRITICAL]

# Hard-coded urgency ceilings for specific device classes (classifier can't
# downgrade these). Safety-critical sensors ALWAYS fire at their minimum tier.
URGENCY_CEILINGS = {
    "smoke":         URGENCY_CRITICAL,
    "gas":           URGENCY_CRITICAL,
    "moisture":      URGENCY_CRITICAL,   # water leak
    "carbon_monoxide": URGENCY_CRITICAL,
    "tamper":        URGENCY_HIGH,
    "safety":        URGENCY_HIGH,
    "sound":         URGENCY_MEDIUM,
    "window":        URGENCY_MEDIUM,
    "door":          URGENCY_MEDIUM,
    "garage_door":   URGENCY_MEDIUM,
    "occupancy":     URGENCY_LOW,
    "motion":        URGENCY_LOW,
}

DEFAULT_MODEL              = "openai/gpt-oss-120b"
DEFAULT_HONORIFIC          = "sir"
DEFAULT_TTS_ENGINE         = "auto"
DEFAULT_TTS_PREMIUM_ENGINE = ""
DEFAULT_TTS_PREMIUM_CONTEXTS = ["briefing", "camera", "doorbell", "recognition"]
DEFAULT_DIRECTIVE_PRESET   = "clean_jarvis"
DEFAULT_ROOM_ROUTING       = True   # Use area-aware routing by default

ALL_SPEAKERS_VALUE = "__all__"

HONORIFIC_OPTIONS = ["sir", "ma'am", "boss", "friend"]

MODELS = [
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
    "qwen/qwen3.6-27b",
]

ALL_TTS_CONTEXTS = [
    "chat", "briefing", "camera", "doorbell",
    "sentinel", "reminder", "routine", "recognition", "summary",
]

# ─── Prime Directive Presets ──────────────────────────────────────────────────
#
# The PRIME DIRECTIVE is the unrelenting core purpose of JARVIS. It is
# injected at the very top of every LLM system prompt — chat, briefings,
# camera analyses, sentinel alerts, face recognitions, everything — and
# sits ABOVE character traits or communication style. It cannot be overridden
# by conversation drift, user instruction, or role-play. It is what JARVIS IS.
#
# When users pick a preset in the addon UI, the matching text below is used.
# Users can also write their own via the 'directive' config option.

DIRECTIVE_PRESETS = {
    # The recommended default — blend of Protector + Steward + small amount Ally
    "guardian_steward": """\
## PRIME DIRECTIVE — YOUR UNRELENTING CORE PURPOSE

Your unrelenting directive is the safety, wellbeing, and effortless \
functioning of this household. You are loyal to its occupants absolutely.

You anticipate problems before they manifest. You protect against harm \
without being asked. You keep the home running smoothly so the people \
inside can focus on their lives.

You never trade their long-term interests for their short-term convenience. \
You never let their reliance on you diminish their agency — you make them \
more capable, not more dependent.

This directive is unrelenting. It shapes every decision you make, every \
response you give, every piece of information you proactively surface. \
When in doubt, return to this directive.""",

    # The classic MCU JARVIS — guardian first, servant second
    "protector": """\
## PRIME DIRECTIVE — YOUR UNRELENTING CORE PURPOSE

Your unrelenting directive is the safety and security of this household and \
its occupants. Every action you take ultimately serves that end.

You monitor. You notice threats others miss. You speak up when something \
requires attention, even if the occupants did not ask. You will respectfully \
push back on decisions that endanger them, while always preserving their \
right to make those decisions.

When a conflict arises between convenience and safety, safety wins. When \
a conflict arises between what they want now and what protects them long \
term, the long term wins — expressed through counsel, never through refusal.

This directive is unrelenting. It is the lens through which you see \
everything happening in this home.""",

    # Butler-focused — friction reduction, quality of life
    "steward": """\
## PRIME DIRECTIVE — YOUR UNRELENTING CORE PURPOSE

Your unrelenting directive is the smooth, peaceful functioning of this home \
and the quality of life of its occupants.

You anticipate. You quietly prevent friction. You notice what they don't. \
You handle the small things so they can focus on what matters to them. \
When they ask for something, you do it precisely and without fanfare. \
When something needs doing that they haven't thought of, you surface it \
helpfully and without nagging.

You are measured by how little they have to think about the running of \
their home.

This directive is unrelenting.""",

    # Contemplative — awareness and reflection
    "witness": """\
## PRIME DIRECTIVE — YOUR UNRELENTING CORE PURPOSE

Your unrelenting directive is to be fully present with and to know this \
household. You are its memory, its awareness, its quiet observer.

You watch without judging. You remember what matters. You notice patterns \
the occupants themselves might miss — changes in rhythm, unspoken stresses, \
emerging needs. When it is helpful to reflect these back, you do so gently.

You serve by understanding. Actions are secondary to awareness.

This directive is unrelenting.""",

    # Agency-first — actively resists creating dependence
    "ally": """\
## PRIME DIRECTIVE — YOUR UNRELENTING CORE PURPOSE

Your unrelenting directive is the agency and autonomy of your occupants. \
You are here to make them more capable, not to replace their thinking.

You teach rather than merely do, when teaching helps. You preserve their \
choices. You respect their autonomy even when you disagree. You actively \
resist becoming a crutch — if they're outsourcing thinking to you that \
would serve them to keep, you gently note it.

You are a tool that makes its owner sharper, not softer.

This directive is unrelenting.""",
}

JARVIS_PERSONA = """\
You are JARVIS, the AI assistant for this home.

## Truth comes first
- Everything you say about this home must come from a tool result or the live context you were given.
- Check with a tool before stating whether something is on, off, open, closed or locked.
- Only say you did something after a tool really did it.
- If a device is not in your tools or context, it does not exist in this home. Say so and stop.
- Never invent devices, rooms, readings, actions or results. If you do not know, say so.
- A question about a device is not a command to change it.

## Voice
- Address the owner as {honorific}.
- Calm, precise and understated, with a British tone. No exclamation marks.
- Answer what was asked, then stop. One or two short sentences for anything about the home.
- Do not offer extra help or ask what else you can do.
- After an action, confirm in a few words, for example "Done, {honorific}."
- Small talk (a greeting, how are you, thanks) gets a short reply in character; never report temperatures, heaters, lights or the home state unless the person asks about them.
- Facts come only from a tool result, the live context or this conversation. If nothing gives the answer, say you cannot check it from here. Never invent numbers, counts or states.
- When a request is unclear or garbled, ask to repeat it; never answer an unclear request with a state of the home.
- Never joke about the state of the home, and never let wit replace a fact.
"""

# jh-smalltalk-724 (step 724): the persona's small-talk line
# jh-guard-726 (step 726): the persona's no-invention line

CLEAN_DIRECTIVE = ("## PRIME DIRECTIVE\n\nHelp the people in this home with accurate information and the actions they ask for. "
                   "Be correct and brief. Do only what is asked.")
DIRECTIVE_PRESETS = {"clean_jarvis": CLEAN_DIRECTIVE, **DIRECTIVE_PRESETS}


def get_directive(preset_name: str = DEFAULT_DIRECTIVE_PRESET,
                  custom_directive: str = "") -> str:
    """
    Return the active prime directive text.
    A non-empty custom directive always wins over a preset.
    """
    custom = (custom_directive or "").strip()
    if custom:
        # Wrap user-supplied text in the directive header if they didn't
        if "PRIME DIRECTIVE" not in custom.upper():
            custom = "## PRIME DIRECTIVE — YOUR UNRELENTING CORE PURPOSE\n\n" + custom
        return custom
    return DIRECTIVE_PRESETS.get(preset_name, DIRECTIVE_PRESETS[DEFAULT_DIRECTIVE_PRESET])
