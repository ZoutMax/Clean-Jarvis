# Credits: VIRTUAL AI tab

## The head

- **MakeHuman base mesh** (`head.bin`, in this folder): released as CC0 1.0 Universal by the MakeHuman project (Data Collection AB,
  Joel Palmius, Jonas Hauquier; shape targets originally by Manuel Bastioni).
  https://github.com/makehumancommunity/makehuman, commit a8bc2d54ff0ac92e78ff71431b1023eda42bf482, files
  `makehuman/data/3dobjs/base.obj` and from `makehuman/data/targets`: `macrodetails/{african,asian,caucasian}-male-young`, and for the
  same three from `expression/units/{african,asian,caucasian}`: `mouth-open`, `mouth-corner-puller`, `mouth-depression`, `mouth-elevation`,
  `mouth-depression-retraction`, `mouth-pursing`, `mouth-protusion`, `mouth-retraction`, `mouth-compression`, `mouth-upward-retraction`,
  `eyebrows-{left,right}-{down,up,inner-up}` and `eye-{left,right}-{closure,opened-up,slit}`. The text of CC0 is `head-LICENSE.txt` in this folder.
  Changed for JARVIS: the three shapes are averaged, only the front of the head and the neck is kept (3785 points), its proportions are changed, stored as whole
  numbers, with landmarks and drawn lines added. It is no real person.

The colours, the net, the eyes and the background are made in code (`virtual-ai.js`). The mechanical eye with the red light is procedural
3D geometry too: no third-party model or picture. No picture or sound is used.

## Software

- **three.js** r128 (`three.min.js`, in this folder): MIT License, Copyright (c) 2010-2021 three.js authors.
  https://github.com/mrdoob/three.js. Its licence text is `three-LICENSE.txt` in this folder. It is the same, unmodified file
  as in the login screen's media download; it is part of JARVIS here because the tab works without that download.
