"""Pictures JARVIS draws in the house Chat (2026-11-26): "JARVIS, draw a cat on the balcony in the snow". The picture is made by
a picture service on the household's own computer (JARVIS setting image_server_url, the address of that computer with port 8189; empty = off):
POST <url>/generate {"prompt": ...} -> PNG. A copy goes to Media > AI generated images (step 512: every picture drawn in any chat). Nothing is switched; English and French requests. Part of Clean Jarvis."""
from __future__ import annotations

import os
import re

DRAW_RE = re.compile(
    r"^(?:@?jarvis[\s,:!.]*)?(?:please\s+|can you\s+|could you\s+|peux-tu\s+|tu peux\s+)?"
    r"(?:draw|paint|sketch|(?:make|create|generate)\s+(?:me\s+)?(?:an?\s+)?(?:picture|image|drawing|painting|photo)\s+of"
    r"|dessine(?:-moi|\s+moi)?|peins(?:-moi)?|(?:fais|cr[ée]e|g[ée]n[èe]re)(?:-moi|\s+moi)?\s+(?:une?\s+)?(?:image|dessin|photo)\s+(?:de|d'|du|des))"
    r"\s*[:,]?\s*(.{3,500})$", re.I | re.S)


class NoImageServer(RuntimeError):
    """No picture service is set (JARVIS setting image_server_url)."""


def prompt_of(text: str) -> str | None:
    """The thing to draw, or None when the message is not a request to draw."""
    m = DRAW_RE.match((text or "").strip())
    if not m:
        return None
    p = re.sub(r"^(?:me|for me|us)\s+", "", m.group(1).strip(), flags=re.I).rstrip("?!. ")
    return p or None


SELF_RE = re.compile(r"^(?:your\s?self(?:ves)?|you(?:rselves)?|jarvis(?:\s+(?:himself|itself))?|toi(?:-m[êe]me)?|vous(?:-m[êe]mes)?|"
                     r"(?:your|ton|votre)\s+(?:own\s+)?(?:portrait|look|apparence|visage|face|logo))$", re.I)
SELF_LOOK = ("the JARVIS logo, a round emblem: dark navy circle background, glowing cyan concentric ring segments around the edge "
             "like a futuristic interface, and a bold white letter J in the centre, digital art, sharp, centred")


def look_of(prompt: str) -> str:
    """Step 527: "yourself" / "yourselves" in a drawing request is JARVIS's own look (the JARVIS logo), not a crowd of people;
    a request that only mentions it ("a poster of yourself on a beach") keeps its words with the look added."""
    p = (prompt or "").strip().lstrip("-").strip()   # "dessine-toi": the draw pattern leaves "-toi"
    if SELF_RE.match(p):
        return SELF_LOOK
    m = re.search(r"\b(?:your\s?self|yourselves|toi-m[êe]me)\b", p, re.I)
    if m:
        return (p[:m.start()] + "an emblem in this style: " + SELF_LOOK + p[m.end():])[:500]
    return p


def _file_name(prompt: str) -> str:
    """The name Home Assistant's own AI Task gives a picture: <date>_<time>_<slug>.png."""
    from homeassistant.util import dt as dt_util   # Home Assistant's clock and time zone, never the process clock
    slug = re.sub(r"[^a-z0-9]+", "_", prompt.lower()).strip("_")[:48] or "picture"
    return "%s_%s.png" % (dt_util.now().strftime("%Y-%m-%d_%H%M%S"), slug)


def _save_folder(hass, data: bytes, name: str) -> None:
    """Fallback: write into the folder Home Assistant's AI Task media source serves, <first media dir>/ai_task/image (its own rule).
    Blocking: run in the executor."""
    dirs = list((getattr(hass.config, "media_dirs", None) or {}).values())
    folder = os.path.join(dirs[0] if dirs else "/media", "ai_task", "image")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, name), "wb") as f:
        f.write(data)


async def save_copy(hass, data: bytes, prompt: str) -> str:
    """A copy in Media > AI generated images (Home Assistant's AI Task media source). Step 512: through that source's own upload
    (the way ai_task.generate_image stores a picture), else its folder. Returns "source", "folder" or "" (nothing saved)."""
    name = _file_name(prompt)
    try:
        import io
        from dataclasses import dataclass
        from homeassistant.components import media_source
        from homeassistant.components.ai_task.media_source import async_get_media_source

        @dataclass
        class _Upload:   # media_source.local_source.UploadedFile
            filename: str
            file: object
            content_type: str

        source = await async_get_media_source(hass)
        target = media_source.MediaSourceItem.from_uri(hass, "media-source://ai_task/image", None)
        await source.async_upload_media(target, _Upload(name, io.BytesIO(data), "image/png"))
        return "source"
    except Exception:  # noqa: BLE001 - AI Task not there (older Home Assistant): its folder
        pass
    try:
        await hass.async_add_executor_job(_save_folder, hass, data, name)
        return "folder"
    except OSError:
        return ""


async def draw(hass, prompt: str, share: bool = True) -> bytes:
    """The picture as PNG bytes. Raises NoImageServer when none is set, other errors when it fails. a copy also goes to Media > AI generated images
    (step 512, the owner: AI pictures are not personal data, so every picture drawn in any chat goes there; share=False keeps it out)."""
    from . import camera as cam
    url = str(cam._cfg_opt(hass, "image_server_url", "") or "").strip().rstrip("/")
    if not url:
        raise NoImageServer()
    import aiohttp
    from homeassistant.helpers.aiohttp_client import async_get_clientsession
    session = async_get_clientsession(hass)
    async with session.post(url + "/generate", json={"prompt": prompt}, timeout=aiohttp.ClientTimeout(total=240)) as r:
        if r.status != 200 or not (r.headers.get("Content-Type") or "").startswith("image/png"):
            raise RuntimeError("picture service answered %s" % r.status)
        data = await r.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n" or len(data) > 20_000_000:
        raise RuntimeError("not a picture")
    if share:
        await save_copy(hass, data, prompt)   # the chat still gets the picture when this fails
    return data
