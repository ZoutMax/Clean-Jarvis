<div align="center">

# Clean Jarvis

### Your home's own AI butler. Honest, private, and yours.

A privacy-first edition of the JARVIS AI assistant for Home Assistant.<br>
It runs inside your own Home Assistant, works on a PC, a tablet and a phone, and keeps every person's data to that person.

<img src="docs/hero.png" alt="Clean Jarvis on a PC and a phone: the live 3D view of the home and the login screen" width="100%">

[![Open in your Home Assistant](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=ZoutMax&repository=Clean-Jarvis&category=integration)
[![Version](https://img.shields.io/badge/version-1.0.30-00d9ff)](https://github.com/ZoutMax/Clean-Jarvis/releases)
[![Built on JARVIS 9.190.0](https://img.shields.io/badge/built%20on-JARVIS%209.190.0-0b7285)](https://github.com/sam3gp8/jarvis-aio)

</div>

---

## Why Clean Jarvis

JARVIS is an AI assistant for Home Assistant with voice, vision and a control panel in the style of a film computer. Clean Jarvis is that assistant, reworked around three promises:

| | |
|---|---|
| **Honest** | JARVIS only says it did something when the device command really ran, and says plainly when it could not. Briefings and quick answers use real facts from your own sensors. |
| **Private** | Location, activity, camera and bank data are for administrators only until you share them. Every other person sees only their own data: in the panel, in chat and in spoken answers. |
| **Yours** | Nothing is hard-coded. Rooms, devices, people and cameras all follow your own Home Assistant, and keep following it when you add, rename or remove something. |

## On every screen

The panel, the map, the camera pages and every card were reworked for phones, so the whole assistant fits in your pocket.

<img src="docs/mobile.png" alt="Clean Jarvis on a phone: login screen, Command Center and Settings" width="100%">

## What you get

**A home that answers honestly**
- "Is it warm in the living room?" and "is a door open?" are answered from that room's own sensors.
- "How much electricity did we use this month?" comes from your Energy dashboard.
- "Undo that" reverses JARVIS's last action. Risky actions ask for a clear confirmation first.
- A web search tool that every assistant in Home Assistant can use, with your own private search server if you have one.

**Privacy between people**
- People marked "Not resident" (guests, a wall tablet) never count as someone being home.
- A "where is everyone" view that respects each person's own privacy setting.
- Cameras in the JARVIS panel and on the Home overview are for administrators, unless an administrator switches on "Cameras for everyone" (Settings > Home & Extras > Optional pages > Home overview). The Rooms dashboard has its own switch. Hidden tabs stop streaming.
- A private household chat, with JARVIS as one of the contacts.

**A watchful front door**
- Optional lockouts after repeated wrong passwords, with a login log and an offline country lookup. Nothing is sent to any service.
- Login watch: a new device, a success after failed attempts or an attack on a real account is reported to the administrators.
- Real alerts go to phones. Routine information stays in the Home Assistant bell.

<img src="docs/login.png" alt="The optional Clean Jarvis login screen on a PC, and the Command Center on a phone" width="100%">

**Rooms that run themselves**
- An optional Rooms dashboard built from your own rooms and devices. New devices appear in their room without moving your layout.
- Optional presence lighting and heating per room, and an "away" pack when the last person leaves.
- One on/off switch per heated room with a clear status, and a "Good night" script: night mode on, lamps and heaters off.
- Automations step back when you switch something by hand.

**A panel that tells you what to fix**
- A Maintenance page lists what needs attention in plain words, each with its next step.
- It names the integration that caused a slowdown, instead of leaving you to guess.
- The main panel loads quickly on large homes and does not slow Home Assistant down while it is open.

<img src="docs/settings.png" alt="Clean Jarvis settings on a PC and a phone" width="100%">

**Optional extras are switches**

The login screen, the Rooms dashboard, the household chat, the lamp clean-up for Tuya Local and the other extras are switches in the JARVIS settings. They are off after installation, and switching one off puts things back. Two are on from the start:

- **Apps lead names, rooms and devices:** the apps your devices come from decide their names and rooms, so JARVIS may rename devices, move them to rooms and create rooms that are missing. Switch it off to keep everything as it is from then on.
- **Camera control pad:** arrows on the pictures of cameras that can move.

## Install in three steps

[![Open in your Home Assistant](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=ZoutMax&repository=Clean-Jarvis&category=integration)

1. Press the button above. It opens the Marketplace of your own Home Assistant with this repository filled in; confirm to add it. If Home Assistant asks you to connect GitHub first, do that once and press the button again.
2. Download **JARVIS** and restart Home Assistant.
3. Add the integration under **Settings → Devices & services**, or reload it if you already use JARVIS. Your existing JARVIS data and settings are kept.

Without the button: in the Marketplace (HACS on older Home Assistant versions), open **Custom repositories** and add `https://github.com/ZoutMax/Clean-Jarvis` with type **Integration**.

You need Home Assistant and one language model: a local Ollama server, or one of the cloud providers JARVIS supports. Cameras, voice hardware and a graphics card are optional.

## Good to know

- Clean Jarvis 1.0.0 is built on **JARVIS 9.190.0** by [sam3gp8](https://github.com/sam3gp8/jarvis-aio). All the credit for the original assistant goes there.
- The `login-assets-v2` entry in the releases list is only the free, public-domain media for the optional login screen. It is not a version of the integration, and its checksum is verified before use.
- The pictures on this page come from a test home with made-up names.

## License

MIT, the same as upstream JARVIS. See [LICENSE](LICENSE).
