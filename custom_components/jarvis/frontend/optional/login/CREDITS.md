# Credits: JARVIS login screen (optional page)

The login screen is off by default. Its large media files are not in this repository or in the HACS download. When an
administrator switches the login screen on, JARVIS downloads them once from this repository's pinned release asset
(`jarvis-login-assets-v2.zip`, checked against its SHA-256) into `/config/www/jarvis-login/`. A copy of this file is in
that download.

Every picture in the download is public domain, dedicated to the public domain (CC0) or made for this project; none of
them needs a credit line, so the login screen shows none.

## Login screen media

- **Flight towards the Orion Nebula** (`space.mp4`, `space-poster.jpg`): made for Clean Jarvis (MIT) from the photograph
  "Space Clouds - M42 Orion" by Dylan O'Donnell, https://deography.com/space-clouds-m42-orion/ (public domain: "Public Domain
  Astrophotography ... use it however you want for free"). The stars are separated from the gas and both are moved and
  zoomed at different speeds; silent, 46 seconds, looping.
- **The Great Carina Nebula** (`space-1.jpg`): Dylan O'Donnell, https://deography.com/the-great-carina-nebula/ (public domain;
  on Wikimedia Commons under CC0 1.0). Resized.
- **The Pillars of Creation, M16** (`space-2.jpg`): Dylan O'Donnell, https://deography.com/the-pillars-of-creation-m16/
  (public domain). Resized.
- **Earth** (`tex/2k_earth_daymap.jpg`): NASA Blue Marble, NASA Goddard Space Flight Center,
  https://visibleearth.nasa.gov/view.php?id=57730 (US government work, not subject to copyright).
- **Mars** (`tex/2k_mars.jpg`): Viking images processed at the USGS, from NASA 3D Resources,
  https://github.com/nasa/NASA-3D-Resources ("free and without copyright"). Resized.
- **Moon** (`tex/2k_moon.jpg`): NASA Scientific Visualization Studio, CGI Moon Kit, https://svs.gsfc.nasa.gov/4720 ("All of our
  content is in the public domain").
- **Jupiter, Saturn and its ring, Uranus, Neptune, Mercury, Venus, the Earth's clouds** (the other `tex/` files): made in code
  for Clean Jarvis (MIT); no public-domain map of these was found without a credit condition.
- **Fonts** (`fonts/`): Orbitron, Copyright 2018 The Orbitron Project Authors, and Inter, Copyright 2020 The Inter Project
  Authors, both under the SIL Open Font License 1.1 (`fonts/OFL-Orbitron.txt`, `fonts/OFL-Inter.txt`). The latin subsets
  as served by Google Fonts, unmodified.
- **Voice prompt** "Identify yourself." (`identify.mp3`, in this repository): generated with Piper TTS
  (https://github.com/rhasspy/piper, MIT) using the voice en_US-joe-medium from https://huggingface.co/rhasspy/piper-voices.
  Its training data is CC0 (https://github.com/OHF-Voice/voice-datasets) and it was fine-tuned from Piper's rdh base model,
  which is CC0 as well, so no other licence applies to the clip; it is shared under CC0.

NASA is named here as the source of its pictures, as NASA asks; no agency logo is used and no endorsement is
implied.

## Software

- **three.js** r128 (`three.min.js`, in the download): MIT License, Copyright (c) 2010-2021 three.js authors.
  https://github.com/mrdoob/three.js. Its licence text is `three-LICENSE.txt` in the download.
