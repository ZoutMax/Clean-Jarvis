"""Clean Jarvis step 535: the Doctor, one administrator-only list in the SYSTEM tab of what is wrong with this JARVIS and the next step for each.

Read-only: it only reads Home Assistant's registries and states, the sensor watch's rules (step 518), the loop watch and the boot guard.
It never changes anything, never switches anything and never writes a setting. Each line says WHAT is wrong, WHERE (the room or device,
read live, never a fixed name) and the NEXT STEP in plain words. Nothing to fix: "all good".

  missing set-up   no vision model while cameras exist; nowhere to send alerts (no notify service, no phone with the app); a room with
                   lamps but no presence sensor while presence lighting is on; a room with a heater but no temperature sensor
  sensors          devices unavailable, quiet for much longer than their own rhythm, or missing events (sensor_watch rules)
                   step 535b: no "missing events" for a device that is demonstrably alive (an entity of it reported, or Zigbee heard it,
                   within the window), nor for a door or window while no person came or went in that time
  batteries        a battery under 20 percent (sensor_watch rules)
                   step 535b: not for phones and tablets (the Home Assistant app) or a device that is charging or says it is rechargeable
  integrations     Home Assistant integrations that wait to retry (setup_retry) or failed to set up
  options          a JARVIS option that is switched on while what it needs is missing (the table OPTION_NEEDS, one line each)
  system           an announcement queue that never opened (the boot guard) and long stalls of Home Assistant's event loop (the loop watch);
                   step 619: a camera whose voice stream could not be brought in sync with the Tapo cloud password (the computer's camera script)

The command jarvis/health_doctor is administrator only (a login that is no administrator gets the usual refusal and no data). English and
French. Nothing here names a home, a room, a person or a device.
"""
from __future__ import annotations

import asyncio
import logging
import re
import sys
import time

_LOGGER = logging.getLogger(__name__)

DATA = "jh_health_doctor"
LOW_BATTERY_BAD = 10
LOOP_STALL_MS = 2000       # a stall of this length or more in the last day is reported
LOOP_WINDOW_S = 86400
LOOP_CORE_REPEAT = 3       # step 539: a stall inside Home Assistant itself is reported only when it came this often in the last day
BOOT_WAIT_S = 600          # the announcement queue must be open this long after the integration started
PRESENCE_CLASSES = ("occupancy", "presence", "motion")
OPENING_CLASSES = ("door", "window", "opening", "garage_door")
MISSING_DAYS = 3
START_GRACE_S = 900        # step 535b: what was written while Home Assistant started is no sign of life and no movement
NEVER_S = 10 ** 9          # step 535b: "no change seen", as an age in seconds
SENSOR_KINDS = {"unavailable": "sensors", "quiet": "sensors", "missing": "sensors", "battery": "batteries"}
GROUPS = ("inputs", "sensors", "batteries", "integrations", "options", "housekeeping", "system")

TEXT = {
    "en": {
        "g_inputs": "Missing set-up", "g_sensors": "Sensors", "g_batteries": "Batteries", "g_integrations": "Integrations",
        "g_options": "Options", "g_system": "System", "g_housekeeping": "Housekeeper",
        "hk_silent": "%(n)d of its entities have been silent since %(d)s.", "hk_silent_1": "It has been silent since %(d)s.",
        "hk_unavailable": "%(n)d of its entities are unavailable.", "hk_unavailable_1": "It is unavailable.",
        "hk_other": "Housekeeper has %(n)d finding(s) here that need a person.", "hk_other_1": "Housekeeper has a finding here that needs a person.",
        "hk_n": "Check its power, battery or app. If it is really fine, mark it \"Fine as is\" in Housekeeper. JARVIS already marked the harmless ones (Settings, Optional pages, Housekeeping round).",
        "voice_w": "JARVIS cannot speak through the camera \"%(cam)s\": its voice stream is not in sync with the Tapo account (%(why)s).",
        "voice_n": "It is tried again every 2 minutes. Check that go2rtc (the camera relay) runs on the computer, and that the cloud password in Settings > Devices > Tapo control is the one of the Tapo app. See the SYSTEM tab, Camera voice.",
        "mon_w": "The Uptime Kuma monitor \"%(cam)s\" could not be pointed at the camera's new address (%(why)s), so it may show the camera as down.",
        "mon_n": "It is tried again every 15 minutes. Check that Uptime Kuma runs and its login is right, or change the monitor's address by hand in Uptime Kuma. See the SYSTEM tab, Camera monitors.",
        "no_room": "No room", "whole": "The whole house",
        "sensors_pending": "Still checking the sensors and batteries (this can take a minute right after a restart). The rest is already checked.",
        "sensors_failed": "The sensors and batteries could not be checked just now, so this list may be incomplete. It is tried again in a moment.",
        "vision_w": "No vision model is set, so JARVIS cannot look at pictures.", "vision_where": "%(n)d camera(s)",
        "vision_n": "Open Settings, AI Models, and choose a vision model (or switch cameras off if you do not want pictures judged).",
        "notify_w": "JARVIS has nowhere to send alerts: no notify service is chosen and no phone with the Home Assistant app is found.",
        "notify_n": "Install the Home Assistant app on a phone and log in, or choose a notify service in Settings, Core.",
        "pres_w": "Presence lighting is on, but this room has lamps and no presence sensor.",
        "pres_n": "Add a presence or motion sensor to this room (give it the room as its area), or leave the room out of presence lighting.",
        "heat_w": "This room has a heater but no temperature sensor, so the heater is never started by temperature.",
        "heat_n": "Add a temperature sensor to this room (put it in the room's area; it must not be the heater's own device).",
        "unavailable": "%(device)s is unavailable (%(h)s).",
        "unavailable_n": "Check its power or battery and its connection. If it is gone for good, remove the device in Settings, Devices.",
        "quiet": "%(device)s has stopped reporting (%(h)s, usually every %(u)s).",
        "quiet_n": "Wake it (press its button) and check its battery and its distance to the hub or router.",
        "missing": "%(device)s may miss events: no change in %(d)d days while the room was busy.",
        "missing_n": "Open and close it and watch whether Home Assistant sees it; if not, re-pair it or move it closer to the hub.",
        "battery": "%(device)s has a low battery (%(pct)s).",
        "battery_n": "Replace the battery soon.",
        "retry": "%(title)s cannot connect and is waiting to retry.",
        "retry_n": "Check that the device or service is on and reachable. Home Assistant retries by itself; if it stays, reload it in Settings, Devices and services.",
        "error": "%(title)s failed to set up.",
        "error_n": "Open it in Settings, Devices and services and read the error, then reload or reconfigure it.",
        "opt_w": "%(option)s is switched on, but %(need)s.",
        "opt_n": "Fix what is missing, or switch the option off in Settings.",
        "o_presence": "Presence lighting", "o_presence_need": "no room has both lamps and a presence sensor",
        "o_heating": "Presence heating", "o_heating_need": "no room has both a heater and a presence sensor",
        "o_away": "Away pack", "o_away_need": "there is no person in Home Assistant",
        "o_whereis": "Where is everyone", "o_whereis_need": "there is no person in Home Assistant",
        "o_people": "People page", "o_people_need": "there is no person in Home Assistant",
        "o_map": "Map page", "o_map_need": "there is no person in Home Assistant",
        "o_report": "Morning report", "o_report_need": "there is no notify service and no speaker",
        "o_private": "Private alerts through a notify service", "o_private_need": "no notify service is chosen",
        "o_web": "Web search through SearXNG", "o_web_need": "no SearXNG address is set",
        "o_tuya": "Tuya page", "o_tuya_need": "no Tuya integration is installed",
        "boot_w": "The announcement queue never opened: %(n)d announcement(s) are waiting.",
        "boot_n": "Reload the JARVIS integration in Settings, Devices and services; if it repeats, read the Home Assistant log.",
        "loop_w": "Home Assistant's event loop stalled up to %(s).1f s (%(n)d time(s) in the last day).",
        "loop_n": "The place named here (package and line) is the code that blocked: update or remove that integration, or JARVIS if it is JARVIS code; if it keeps happening, restart Home Assistant.",
        "loop_x_w": "Home Assistant paused %(s).1f s while %(who)s ran (%(n)d time(s) in the last day).",
        "loop_x_n": "Update that integration, or check the devices it talks to: a device that does not answer is a common cause.",
        "loop_core_n": "This is part of Home Assistant itself (or a library it ships), so nothing to fix here; it should go with a Home Assistant update. If it keeps happening, restart Home Assistant.",
        "ok": "All good: nothing to fix.", "some": "%(n)d to fix", "bad": "%(n)d urgent",
        "h": "%(n)d h", "m": "%(n)d min", "d": "%(n)d days",
    },
    "fr": {
        "g_inputs": "Réglages manquants", "g_sensors": "Capteurs", "g_batteries": "Piles", "g_integrations": "Intégrations",
        "g_options": "Options", "g_system": "Système", "g_housekeeping": "Housekeeper",
        "hk_silent": "%(n)d de ses entités sont muettes depuis le %(d)s.", "hk_silent_1": "Il est muet depuis le %(d)s.",
        "hk_unavailable": "%(n)d de ses entités sont indisponibles.", "hk_unavailable_1": "Il est indisponible.",
        "hk_other": "Housekeeper signale ici %(n)d point(s) qui demandent une personne.", "hk_other_1": "Housekeeper signale ici un point qui demande une personne.",
        "hk_n": "Vérifiez son alimentation, sa pile ou son application. Si tout va bien, marquez-le « Tel quel » dans Housekeeper. JARVIS a déjà marqué les cas sans danger (Réglages, Pages optionnelles, Tour de ménage).",
        "voice_w": "JARVIS ne peut pas parler par la caméra « %(cam)s » : son flux vocal n'est pas à jour avec le compte Tapo (%(why)s).",
        "voice_n": "Un nouvel essai a lieu toutes les 2 minutes. Vérifiez que go2rtc (le relais des caméras) tourne sur l'ordinateur, et que le mot de passe cloud dans Réglages > Appareils > Tapo control est celui de l'application Tapo. Voir l'onglet SYSTÈME, Voix des caméras.",
        "mon_w": "Le moniteur Uptime Kuma « %(cam)s » n'a pas pu être dirigé vers la nouvelle adresse de la caméra (%(why)s) : il peut la montrer hors ligne.",
        "mon_n": "Un nouvel essai a lieu toutes les 15 minutes. Vérifiez qu'Uptime Kuma tourne et que son identifiant est bon, ou changez l'adresse du moniteur à la main dans Uptime Kuma. Voir l'onglet SYSTÈME, Moniteurs des caméras.",
        "no_room": "Sans pièce", "whole": "Toute la maison",
        "sensors_pending": "Vérification des capteurs et des piles en cours (cela peut prendre une minute juste après un redémarrage). Le reste est déjà vérifié.",
        "sensors_failed": "Les capteurs et les piles n'ont pas pu être vérifiés à l'instant, la liste peut donc être incomplète. Nouvel essai dans un instant.",
        "vision_w": "Aucun modèle de vision n'est choisi : JARVIS ne peut pas regarder les images.", "vision_where": "%(n)d caméra(s)",
        "vision_n": "Ouvrez Réglages, Modèles IA, et choisissez un modèle de vision (ou coupez les caméras si vous ne voulez pas d'analyse d'images).",
        "notify_w": "JARVIS n'a nulle part où envoyer les alertes : aucun service notify n'est choisi et aucun téléphone avec l'application Home Assistant n'est trouvé.",
        "notify_n": "Installez l'application Home Assistant sur un téléphone et connectez-vous, ou choisissez un service notify dans Réglages, Cœur.",
        "pres_w": "L'éclairage de présence est activé, mais cette pièce a des lampes et aucun capteur de présence.",
        "pres_n": "Ajoutez un capteur de présence ou de mouvement à cette pièce (donnez-lui la pièce comme zone), ou laissez la pièce hors de l'éclairage de présence.",
        "heat_w": "Cette pièce a un radiateur mais aucun capteur de température : le radiateur ne démarre jamais selon la température.",
        "heat_n": "Ajoutez un capteur de température à cette pièce (dans la zone de la pièce ; ce ne doit pas être l'appareil du radiateur).",
        "unavailable": "%(device)s est indisponible (%(h)s).",
        "unavailable_n": "Vérifiez son alimentation ou sa pile et sa connexion. S'il est perdu, supprimez l'appareil dans Réglages, Appareils.",
        "quiet": "%(device)s ne donne plus de nouvelles (%(h)s, d'habitude toutes les %(u)s).",
        "quiet_n": "Réveillez-le (appuyez sur son bouton) et vérifiez sa pile et sa distance à la passerelle ou au routeur.",
        "missing": "%(device)s rate peut-être des événements : aucun changement en %(d)d jours alors que la pièce était active.",
        "missing_n": "Ouvrez et fermez-le et regardez si Home Assistant le voit ; sinon, réappairez-le ou rapprochez-le de la passerelle.",
        "battery": "%(device)s a une pile faible (%(pct)s).",
        "battery_n": "Remplacez la pile bientôt.",
        "retry": "%(title)s ne peut pas se connecter et réessaiera.",
        "retry_n": "Vérifiez que l'appareil ou le service est allumé et joignable. Home Assistant réessaie seul ; si cela dure, rechargez-le dans Réglages, Appareils et services.",
        "error": "%(title)s n'a pas pu démarrer.",
        "error_n": "Ouvrez-le dans Réglages, Appareils et services et lisez l'erreur, puis rechargez-le ou reconfigurez-le.",
        "opt_w": "%(option)s est activé, mais %(need)s.",
        "opt_n": "Corrigez ce qui manque, ou désactivez l'option dans Réglages.",
        "o_presence": "L'éclairage de présence", "o_presence_need": "aucune pièce n'a à la fois des lampes et un capteur de présence",
        "o_heating": "Le chauffage de présence", "o_heating_need": "aucune pièce n'a à la fois un radiateur et un capteur de présence",
        "o_away": "Le pack absence", "o_away_need": "il n'y a aucune personne dans Home Assistant",
        "o_whereis": "Où est chacun", "o_whereis_need": "il n'y a aucune personne dans Home Assistant",
        "o_people": "La page Personnes", "o_people_need": "il n'y a aucune personne dans Home Assistant",
        "o_map": "La page Carte", "o_map_need": "il n'y a aucune personne dans Home Assistant",
        "o_report": "Le rapport du matin", "o_report_need": "il n'y a ni service notify ni haut-parleur",
        "o_private": "Les alertes privées par un service notify", "o_private_need": "aucun service notify n'est choisi",
        "o_web": "La recherche web par SearXNG", "o_web_need": "aucune adresse SearXNG n'est définie",
        "o_tuya": "La page Tuya", "o_tuya_need": "aucune intégration Tuya n'est installée",
        "boot_w": "La file d'annonces ne s'est jamais ouverte : %(n)d annonce(s) attendent.",
        "boot_n": "Rechargez l'intégration JARVIS dans Réglages, Appareils et services ; si cela se répète, lisez le journal de Home Assistant.",
        "loop_w": "La boucle d'événements de Home Assistant a calé jusqu'à %(s).1f s (%(n)d fois sur le dernier jour).",
        "loop_n": "L'endroit nommé ici (paquet et ligne) est le code qui a bloqué : mettez à jour ou retirez cette intégration, ou JARVIS si c'est du code JARVIS ; si cela continue, redémarrez Home Assistant.",
        "loop_x_w": "Home Assistant s'est arrêté %(s).1f s pendant que %(who)s tournait (%(n)d fois sur le dernier jour).",
        "loop_x_n": "Mettez à jour cette intégration, ou vérifiez les appareils auxquels elle parle : un appareil qui ne répond pas en est une cause fréquente.",
        "loop_core_n": "Cela fait partie de Home Assistant lui-même (ou d'une bibliothèque qu'il fournit), donc rien à corriger ici ; une mise à jour de Home Assistant devrait le résoudre. Si cela continue, redémarrez Home Assistant.",
        "ok": "Tout va bien : rien à corriger.", "some": "%(n)d à corriger", "bad": "%(n)d urgent(s)",
        "h": "%(n)d h", "m": "%(n)d min", "d": "%(n)d jours",
    },
}


def _t(lang) -> dict:
    return TEXT["fr" if str(lang or "en").lower().startswith("fr") else "en"]


def _span(seconds, t) -> str:
    s = max(0, float(seconds or 0))
    if s >= 86400 * 2:
        return t["d"] % {"n": int(s // 86400)}
    if s >= 3600:
        return t["h"] % {"n": int(s // 3600)}
    return t["m"] % {"n": max(1, int(s // 60))}


# ---- options and what they need: ONE line each (key, text id, test(ctx) -> True when the need is met) -------------------------------------
def _has_room(ctx, *kinds) -> bool:
    return any(all(r.get(k, 0) > 0 for k in kinds) for r in ctx.get("rooms", []))


def _needs_notify(ctx) -> bool:
    return bool(ctx.get("notify_service") or ctx.get("mobile_notify"))


OPTION_NEEDS = (
    ("jh_opt_presence", "presence", lambda c: _has_room(c, "lights", "presence")),
    ("jh_opt_heating", "heating", lambda c: _has_room(c, "heaters", "presence")),
    ("jh_opt_away", "away", lambda c: c.get("persons", 0) > 0),
    ("jh_opt_whereis", "whereis", lambda c: c.get("persons", 0) > 0),
    ("jh_opt_people", "people", lambda c: c.get("persons", 0) > 0),
    ("jh_opt_map", "map", lambda c: c.get("persons", 0) > 0),
    ("jh_opt_report", "report", lambda c: _needs_notify(c) or c.get("speakers", 0) > 0),
    ("jh_opt_tuya", "tuya", lambda c: bool(c.get("tuya"))),
)


def _day(ts) -> str:
    """A date in Home Assistant's time zone (the shared helper; the process clock only when it cannot be read)."""
    try:
        from .const import jh_local_dt
        return jh_local_dt(ts).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        return "?"


def _false_alarm(ctx: dict, f: dict) -> bool:
    """Step 535b: True for a "missing" or "battery" finding that what is known of the device (ctx["devices"]) shows to be wrong."""
    dev = (ctx.get("devices") or {}).get(f.get("id")) or {}
    if f.get("kind") == "battery":
        return bool(dev.get("mobile") or dev.get("charging"))
    if f.get("kind") != "missing":
        return False
    window = int(f.get("days") or MISSING_DAYS) * 86400
    if dev.get("seen") is not None and dev["seen"] <= window:
        return True
    still = ctx.get("people_still_s")   # None: no person is tracked, so nothing is known about who came or went
    return bool(dev.get("opening") and still is not None and still > window)


def diagnose(ctx: dict, lang: str = "en") -> list:
    """ctx (see read_house) -> [{"id", "group", "level", "what", "where", "next"}], urgent first, then by group and place. Pure."""
    t = _t(lang)
    out = []

    def add(fid, group, level, what, where, nxt):
        out.append({"id": fid, "group": group, "level": level, "what": what, "where": where or t["whole"], "next": nxt})

    opts = ctx.get("options", {})
    if ctx.get("cameras", 0) > 0 and not str(opts.get("vision_model") or "").strip():
        add("vision", "inputs", "warn", t["vision_w"], t["vision_where"] % {"n": ctx["cameras"]}, t["vision_n"])
    if not _needs_notify(ctx):
        add("notify", "inputs", "warn", t["notify_w"], "", t["notify_n"])
    for r in ctx.get("rooms", []):
        name = r.get("name") or t["no_room"]
        if opts.get("jh_opt_presence") is True and r.get("lights_presence", r.get("lights", 0)) > 0 and r.get("presence", 0) == 0:
            add("presence:" + str(r.get("area_id")), "inputs", "warn", t["pres_w"], name, t["pres_n"])
        if r.get("heaters", 0) > 0 and r.get("temps", 0) == 0:
            add("heat:" + str(r.get("area_id")), "inputs", "warn", t["heat_w"], name, t["heat_n"])
    for f in ctx.get("sensor_findings", []):
        k = f.get("kind")
        if k not in SENSOR_KINDS or _false_alarm(ctx, f):
            continue
        place = " / ".join(x for x in (f.get("room") or t["no_room"], f.get("device")) if x)
        dev = f.get("device") or "?"
        if k == "unavailable":
            what = t["unavailable"] % {"device": dev, "h": _span(f.get("seconds"), t)}
            level = "bad" if f.get("urgent") else "warn"
        elif k == "quiet":
            what = t["quiet"] % {"device": dev, "h": _span(f.get("seconds"), t), "u": _span(f.get("usual"), t)}
            level = "warn"
        elif k == "missing":
            what = t["missing"] % {"device": dev, "d": int(f.get("days") or 3)}
            level = "warn"
        else:
            pct = ("%d%%" % f["pct"]) if f.get("pct") is not None else "low"
            what = t["battery"] % {"device": dev, "pct": pct}
            level = "bad" if f.get("pct") is not None and f["pct"] < LOW_BATTERY_BAD else "warn"
        add("%s:%s" % (k, f.get("id")), SENSOR_KINDS[k], level, what, place, t[k + "_n"])
    for e in ctx.get("entries", []):
        if e.get("state") == "setup_retry" and not e.get("ignored"):   # step 631: not when all its devices are labelled as offline-is-normal
            add("retry:" + str(e.get("entry_id")), "integrations", "warn", t["retry"] % {"title": e.get("title") or e.get("domain")},
                e.get("domain") or "", t["retry_n"])
        elif e.get("state") in ("setup_error", "migration_error"):
            add("error:" + str(e.get("entry_id")), "integrations", "bad", t["error"] % {"title": e.get("title") or e.get("domain")},
                e.get("domain") or "", t["error_n"])
    for key, short, met in OPTION_NEEDS:
        if opts.get(key) is True and not met(ctx):
            add("option:" + key, "options", "warn", t["opt_w"] % {"option": t["o_" + short], "need": t["o_" + short + "_need"]}, t["o_" + short], t["opt_n"])
    if opts.get("jh_notify_private") == "notify_service" and not ctx.get("notify_service"):
        add("option:jh_notify_private", "options", "warn", t["opt_w"] % {"option": t["o_private"], "need": t["o_private_need"]}, t["o_private"], t["opt_n"])
    if opts.get("jh_web_rescue") is True and opts.get("search_backend") == "searxng" and not str(opts.get("searxng_url") or "").strip():
        add("option:jh_web_rescue", "options", "warn", t["opt_w"] % {"option": t["o_web"], "need": t["o_web_need"]}, t["o_web"], t["opt_n"])
    boot = ctx.get("boot") or {}
    if boot.get("exists") and not boot.get("ready") and boot.get("age", 0) > BOOT_WAIT_S:
        add("boot", "system", "warn", t["boot_w"] % {"n": boot.get("pending", 0)}, "JARVIS", t["boot_n"])
    loop = ctx.get("loop") or {}
    recent = [r for r in loop.get("recent", []) if r.get("ms", 0) >= LOOP_STALL_MS]
    if recent:
        # step 539: the count is the number of stalls of that length at the SAME place in the last day (the line in the log says "since
        # start" and "in the last day" too); a stall inside Home Assistant itself (or a library it ships) is no finding unless it
        # keeps coming back (the Marketplace list loading is never reported: it blocks Home Assistant's own code and cannot be fixed here)
        per = {}
        for r in recent:
            per[r.get("where")] = per.get(r.get("where"), 0) + 1
        keep = [r for r in recent if not (r.get("kind") == "core" and (r.get("via") == "marketplace" or per[r.get("where")] < LOOP_CORE_REPEAT))]
        if keep:   # the Marketplace list loading blocks Home Assistant itself: never reported
            worst = max(keep, key=lambda r: r["ms"])
            if worst.get("inner") and worst.get("via"):
                # jh-loop-blame-542 (step 542): another integration's call into Home Assistant ran JARVIS listeners; the stall is that integration's (a
                # custom integration counts from LOOP_STALL_MS like before, a core one only when repeated, as in 539); no JARVIS wording
                add("loop", "system", "warn", t["loop_x_w"] % {"s": worst["ms"] / 1000.0, "who": worst["via"], "n": per[worst.get("where")]},
                    worst.get("site") or worst.get("where") or "", t["loop_x_n"])
            else:
                add("loop", "system", "warn", t["loop_w"] % {"s": worst["ms"] / 1000.0, "n": per[worst.get("where")]}, worst.get("where") or "",
                    t["loop_core_n"] if worst.get("kind") == "core" else t["loop_n"])
    for g in ctx.get("housekeeping", []):   # step 618: what the Housekeeping round left for a person (kinds: silent, unavailable, other)
        kind, n = g.get("kind") if g.get("kind") in ("silent", "unavailable") else "other", int(g.get("n") or 1)
        day = _day(g["since"]) if g.get("since") else "?"
        add("hk:%s:%s" % (g.get("device"), kind), "housekeeping", "warn", t["hk_" + kind + ("_1" if n == 1 else "")] % {"n": n, "d": day},
            str(g.get("device") or ""), t["hk_n"])
    for v in ctx.get("voice", []):   # step 619: a camera whose voice stream could not be brought in sync (the computer's camera script says so)
        mon = str(v.get("id")).startswith("binary_sensor.jarvis_pc_monitor_")   # step 619b: an Uptime Kuma camera monitor, not a voice stream
        add("voice:" + str(v.get("id")), "system", "warn" if mon else "bad", t["mon_w" if mon else "voice_w"] % {"cam": v.get("name") or "?", "why": v.get("why") or "?"},
            v.get("name") or "", t["mon_n" if mon else "voice_n"])
    order = {g: i for i, g in enumerate(GROUPS)}
    out.sort(key=lambda x: (0 if x["level"] == "bad" else 1, order.get(x["group"], 9), x["where"].casefold(), x["id"]))
    for x in out:
        x["group_name"] = t["g_" + x["group"]]
    return out


def summary(findings: list, lang: str = "en") -> str:
    t = _t(lang)
    if not findings:
        return t["ok"]
    bad = sum(1 for f in findings if f["level"] == "bad")
    text = t["some"] % {"n": len(findings)}
    return text + (", " + t["bad"] % {"n": bad}) if bad else text


# ---- reading the house (read-only) -----------------------------------------------------------------------------------------------------------
def _opt(hass, key, default=None):
    try:
        from .optional_pages import _opt as o
        return o(hass, key, default)
    except Exception:  # noqa: BLE001
        return default


def _presence_skips(lab: set, ent) -> bool:
    """Step 616: True when presence lighting does not switch this lamp - the same rule as presence_lighting.lamps() (its two skip labels
    and its configuration/diagnostic lights, its own constants and its own name matching)."""
    try:
        from . import presence_lighting as pl
        skip = {pl._norm(pl.SKIP_LABEL), pl._norm(pl.SKIP_LABEL_2)}
        return bool(skip & {pl._norm(x) for x in lab}) or pl.is_setting({"category": getattr(ent, "entity_category", None)})
    except Exception:  # noqa: BLE001 - no presence helper: count the lamp (the old behaviour)
        return False


def voice_problems(hass) -> list:
    """Step 619: [{id, name, why}] for every camera voice line of the computer's camera script that is a problem (state on). The script
    pushes binary_sensor.jarvis_pc_voice_<stream> (attributes friendly_name, reason). No such sensor (no Tapo cameras, no computer
    script) = nothing. The reason text never holds a password (the script masks it)."""
    out = []
    try:
        for st in hass.states.async_all("binary_sensor"):
            if st.entity_id.startswith(("binary_sensor.jarvis_pc_voice_", "binary_sensor.jarvis_pc_monitor_")) and st.state == "on":
                a = st.attributes
                name = re.sub(r"\s+(?:voice|monitor)$", "", str(a.get("friendly_name") or st.entity_id))
                out.append({"id": st.entity_id, "name": name, "why": re.sub(r"^could not update:\s*", "", str(a.get("reason") or a.get("detail") or ""))[:100]})
    except Exception:  # noqa: BLE001
        return []
    return out


def entry_ignored(device_label_sets) -> bool:
    """Step 631: True when the entry has at least one device and EVERY device carries a label the sensor findings respect
    (sensor_watch.SKIP_LABELS, or any label containing "ignore"; names compared case-insensitive, underscores as spaces)."""
    from . import sensor_watch
    sets = [{re.sub(r"[\s_]+", " ", str(n)).strip().casefold() for n in ls} for ls in device_label_sets]
    return bool(sets) and all(sensor_watch._ignored(ls) for ls in sets)


def zigbee_last_seen(hass) -> dict:
    """Step 535b: {ieee: time Zigbee last heard the device} from the running ZHA integration; {} without it. Nothing is imported."""
    try:
        helpers = sys.modules.get("homeassistant.components.zha.helpers")
        if helpers is None:
            return {}
        proxies = helpers.get_zha_gateway_proxy(hass).device_proxies
        return {str(ieee): float(p.device.last_seen) for ieee, p in proxies.items() if p.device.last_seen}
    except Exception:  # noqa: BLE001 - ZHA not ready or changed: the entities' own reports are used
        return {}


def _stamp(st, *names):
    """The first of these times the state has, as a timestamp; None when it has none."""
    for n in names:
        v = getattr(st, n, None)
        if v is not None:
            return v.timestamp()
    return None


def _started():
    try:
        from . import websocket as ws
        return float(getattr(ws, "_STARTUP_TS", None) or 0) or None
    except Exception:  # noqa: BLE001
        return None


def _device_facts(facts: dict, ent, dev, st, now: float, since: float, heard: dict) -> None:
    """Step 535b: adds what this entity says about its device to facts[device id]."""
    d = facts.get(ent.device_id)
    if d is None:
        ids = getattr(dev, "identifiers", None) or ()
        d = facts[ent.device_id] = {"seen": None, "mobile": any(i[0] == "mobile_app" for i in ids), "charging": False, "opening": False}
        for i in ids:
            if i[0] == "zha" and str(i[1]) in heard:
                d["seen"] = max(0.0, now - heard[str(i[1])])
    platform = getattr(ent, "platform", None)
    value = str(st.state).strip().casefold()
    dc = st.attributes.get("device_class")
    if platform == "mobile_app":
        d["mobile"] = True
    if ent.domain == "binary_sensor" and dc == "battery_charging":
        d["charging"] = d["charging"] or value == "on"
    elif ent.domain == "sensor" and value in ("charging", "rechargeable"):
        d["charging"] = True
    if ent.domain == "binary_sensor" and dc in OPENING_CLASSES:
        d["opening"] = True
    at = _stamp(st, "last_reported", "last_updated")
    if at is not None and at > since and value not in ("unavailable", "unknown") and platform != "jarvis":
        age = max(0.0, now - at)
        d["seen"] = age if d["seen"] is None else min(d["seen"], age)


def read_house(hass) -> dict:
    """The snapshot diagnose() needs, from Home Assistant's registries, states and services. Reads only. Runs on the loop (no recorder)."""
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er, label_registry as lr
    ereg, dreg, areg, lreg = er.async_get(hass), dr.async_get(hass), ar.async_get(hass), lr.async_get(hass)
    names = {x.label_id: re.sub(r"[\s_]+", " ", x.name).strip().casefold() for x in lreg.async_list_labels()}

    def labels(obj):
        return {names.get(x, "") for x in (getattr(obj, "labels", None) or ())}

    rooms, heater_devs, cameras, persons, speakers = {}, set(), 0, 0, 0
    temps = []
    now, started = time.time(), _started()
    since = started + START_GRACE_S if started else 0
    facts, heard, people_still = {}, zigbee_last_seen(hass), None
    for ent in ereg.entities.values():
        st = hass.states.get(ent.entity_id)
        if ent.disabled_by or st is None:
            continue
        dev = dreg.async_get(ent.device_id) if ent.device_id else None
        if ent.device_id:
            _device_facts(facts, ent, dev, st, now, since, heard)
        if ent.domain == "camera":
            cameras += 1
        elif ent.domain == "person":
            persons += 1
            at = _stamp(st, "last_changed")
            if at is not None and st.state not in ("unavailable", "unknown"):
                age = max(0.0, now - at) if at > since else NEVER_S
                people_still = age if people_still is None else min(people_still, age)
        elif ent.domain == "media_player":
            speakers += 1
        aid = ent.area_id or (dev.area_id if dev else None)
        if not aid or areg.async_get_area(aid) is None:
            continue
        r = rooms.setdefault(aid, {"area_id": aid, "name": areg.async_get_area(aid).name, "lights": 0, "lights_presence": 0, "presence": 0, "heaters": 0, "temps": 0})
        dc = st.attributes.get("device_class")
        lab = labels(ent) | (labels(dev) if dev else set())
        if ent.domain == "light":
            r["lights"] += 1
            if not _presence_skips(lab, ent):   # step 616: a lamp presence lighting leaves alone does not need a presence sensor
                r["lights_presence"] += 1
        elif ent.domain == "binary_sensor" and dc in PRESENCE_CLASSES:
            r["presence"] += 1
        elif ent.domain in ("switch", "climate") and "heater" in lab and "self-regulating heater" not in lab:
            if ent.device_id:
                heater_devs.add(ent.device_id)
        elif ent.domain == "sensor" and dc == "temperature":
            temps.append((aid, ent.device_id))
    for aid, did in temps:
        if did not in heater_devs:
            rooms[aid]["temps"] += 1
    try:   # step 539: a room counts only when the room heating would drive a heater there (the rule's own selection, minus Manual heater)
        from . import heating_rooms
        driven = set(heating_rooms.heater_rooms(heating_rooms.read_home(hass), temperature_needed=True))
        for aid, r in rooms.items():
            r["heaters"] = 1 if aid in driven else 0
    except Exception as exc:  # noqa: BLE001 - no heating helper: no heater finding rather than a wrong one
        _LOGGER.debug("JARVIS: doctor could not read the heaters: %s", type(exc).__name__)
    entries = []
    for e in hass.config_entries.async_entries():
        try:   # step 631: an entry whose devices ALL carry a skip label ("Offline is normal", "No health alerts", "...ignore...") is no retry finding
            devs = dr.async_entries_for_config_entry(dreg, e.entry_id)
            dev_labels = [labels(d) for d in devs]
            skip_all = entry_ignored(dev_labels)
        except Exception:  # noqa: BLE001 - no device list: the entry stays visible
            skip_all = False
        entries.append({"entry_id": e.entry_id, "title": e.title, "domain": e.domain, "state": getattr(e.state, "value", str(e.state)),
                        "ignored": skip_all})
    notify = (hass.services.async_services() or {}).get("notify", {}) or {}
    keys = ("jh_opt_presence", "jh_opt_heating", "jh_opt_away", "jh_opt_whereis", "jh_opt_people", "jh_opt_map", "jh_opt_report", "jh_opt_tuya",
            "jh_web_rescue")
    options = {k: _opt(hass, k, False) is True for k in keys}
    for k, d in (("vision_model", ""), ("jh_notify_private", ""), ("search_backend", ""), ("searxng_url", "")):
        options[k] = _opt(hass, k, d)
    domain = "jarvis"
    try:
        from .const import DOMAIN as domain  # noqa: N811
    except Exception:  # noqa: BLE001
        pass
    buf = (hass.data.get(domain) or {}).get("_alert_buffer") if isinstance(hass.data.get(domain), dict) else None
    loop = {}
    try:
        from . import loop_watch
        loop = loop_watch.stats(hass)
        cut = time.time() - LOOP_WINDOW_S
        rows = loop.get("day") if isinstance(loop.get("day"), list) else loop.get("recent", [])   # step 539: every stall of the last day
        loop = {"recent": [r for r in rows if r.get("at", 0) >= cut], "where": [p.get("where") for p in loop.get("places", [])]}
    except Exception:  # noqa: BLE001
        pass
    return {"rooms": list(rooms.values()), "cameras": cameras, "persons": persons, "speakers": speakers, "options": options, "entries": entries,
            "notify_service": str(_opt(hass, "notify_service", "") or "").strip(),
            "mobile_notify": any(s.startswith("mobile_app_") for s in notify),
            "tuya": any(e["domain"] in ("tuya", "tuya_local") for e in entries),
            "boot": {"exists": buf is not None, "ready": bool(getattr(buf, "ready", True)),
                     "pending": buf.pending() if buf is not None else 0, "age": time.time() - started if started else 0},
            "loop": loop, "sensor_findings": [], "voice": voice_problems(hass), "devices": facts, "people_still_s": people_still}


SENSORS_KEY = "jh_health_doctor_sensors"
SENSORS_FRESH_S = 300      # step 620: the sensor read (recorder history) is reused this long
SENSORS_WARM_S = 150
SENSORS_WAIT_S = 1.5       # step 620: the page waits this long for it, then shows the fast checks and "still checking"


async def _read_sensors(hass, box) -> None:
    """The slow group (history of the sensors from the recorder). Runs as a background job; stores its answer in box."""
    try:
        from . import sensor_watch
        now = time.time()
        devices, rooms = await sensor_watch.db_job(hass, sensor_watch.gather, hass, now)
        box["findings"], box["ok"] = sensor_watch.collect(devices, rooms, now), True
    except Exception as exc:  # noqa: BLE001 - the rest of the Doctor still answers
        _LOGGER.debug("JARVIS: doctor could not read the sensors: %s", type(exc).__name__)
        box["ok"] = False   # step 679: the last findings stay (an empty list would read as "all good"); the answer says they could not be checked
        box.setdefault("findings", [])
    box["at"] = time.time() if box["ok"] else time.time() - SENSORS_FRESH_S + 30   # a failed read is tried again after 30 s
    box["task"] = None
    box["want_fresh"] = False   # step 679: the read CHECK AGAIN asked for has landed (or failed)


def _start_sensors(hass, box):
    """Starts the background read unless one is running; returns its task."""
    task = box.get("task")
    if task is None or task.done():
        make = getattr(hass, "async_create_background_task", None)
        coro = _read_sensors(hass, box)
        task = box["task"] = make(coro, "jarvis health doctor sensors") if make else asyncio.ensure_future(coro)
    return task


async def sensors(hass, fresh: bool = False) -> tuple:
    """(findings, checked, pending). Step 620: the first answer after a restart used to wait for the whole recorder read (127 s seen live).
    Now: a read newer than SENSORS_FRESH_S is reused; otherwise the read runs in the background and the page waits at most SENSORS_WAIT_S
    for it. When it is not done by then the last answer (if any) is used, else the sensor group is "pending" and the next call finds it."""
    box = hass.data.setdefault(SENSORS_KEY, {})
    if fresh:
        box["want_fresh"] = True   # step 679: stays "pending" for every later call until that read has landed (the page asks again without "fresh")
    if fresh or "at" not in box or time.time() - box["at"] >= SENSORS_FRESH_S:
        await asyncio.wait({_start_sensors(hass, box)}, timeout=SENSORS_WAIT_S)
    if "at" not in box:
        return [], False, True
    return box["findings"], box["ok"], bool(box.get("want_fresh") and box.get("task") is not None)   # a read the page asked for is still running


async def run(hass, lang="en", fresh: bool = False) -> dict:
    """The Doctor's whole answer: [findings], the summary line and the time. Read-only."""
    ctx = read_house(hass)
    ctx["sensor_findings"], ctx["sensors_checked"], pending = await sensors(hass, fresh)
    try:   # step 618: the findings the Housekeeping round did not mark (nothing while its switch is off)
        from . import housekeeping_round
        ctx["housekeeping"] = housekeeping_round.current_problems(hass)
    except Exception:  # noqa: BLE001
        ctx["housekeeping"] = []
    found = diagnose(ctx, lang)
    text = _t(lang)["sensors_pending"] if pending else ""
    failed = "" if (pending or ctx["sensors_checked"]) else _t(lang)["sensors_failed"]   # step 679: never "All good" for sensors that were not checked
    shown = text if (pending and not found) else (failed if (failed and not found) else summary(found, lang))
    return {"findings": found, "summary": shown, "bad": sum(1 for f in found if f["level"] == "bad"),
            "sensors_checked": ctx["sensors_checked"], "pending": pending, "pending_text": text, "failed_text": failed, "at": time.time()}


def register(hass) -> None:
    """The administrator-only command. Safe to call twice."""
    if hass.data.get(DATA):
        return
    hass.data[DATA] = True
    import voluptuous as vol
    from homeassistant.components import websocket_api

    @websocket_api.require_admin
    @websocket_api.websocket_command({vol.Required("type"): "jarvis/health_doctor", vol.Optional("lang"): str, vol.Optional("fresh"): bool})
    @websocket_api.async_response
    async def ws_doctor(hass_, connection, msg):
        connection.send_result(msg["id"], await run(hass_, msg.get("lang", "en"), bool(msg.get("fresh"))))

    websocket_api.async_register_command(hass, ws_doctor)
    try:   # step 620: the sensor read starts by itself 2.5 minutes after the start, so the first visit to the page finds it ready
        from homeassistant.helpers.event import async_call_later

        async def _warm(_now):
            _start_sensors(hass, hass.data.setdefault(SENSORS_KEY, {}))
        async_call_later(hass, SENSORS_WARM_S, _warm)
    except Exception:  # noqa: BLE001 - no timer: the first visit starts the read
        pass
