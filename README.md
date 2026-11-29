# Uncharted Studio

A desktop localization toolkit for **Uncharted: The Nathan Drake Collection** (PS4 / PC) and the PS3 trilogy,
plus a translation installer for **Uncharted: Golden Abyss** on PC through [Project Nativ](https://github.com/TheLostPantheon/nativ).
It exports and rebuilds the game text, generates fonts with the Ukrainian letters, unpacks and repacks PSARC archives,
and round-trips PS3 and PS4 textures.

> **The interface is in English and Ukrainian.** It follows the Windows language and can be switched with the
> `UA / EN` button in the title bar. Made in Ukraine by Dmytro Bidlov (Little Bit Team).

## Features

- **Translation**: export the game's text tables to TXT, translate, and build them back into the game files.
- **Fonts**: generate game fonts from a TTF/OTF with the full Ukrainian alphabet (including Ґ, Є, І, Ї), shaped with HarfBuzz.
- **PSARC archives**: list, extract (all or one file) and repack.
- **PS3 textures**: inspect `.pak` files, preview and export textures.
- **PS4 textures (`tstrm.pak`)**: index, preview, export to PNG, inject an edited PNG back with its full mip chain, and verify.
  Uses [texconv](https://github.com/microsoft/DirectXTex) for BCn encoding when it is found next to the Studio or in `PATH`.
- **Golden Abyss (Project Nativ)**: check the translation TXT, build the fonts, BSP files and the patch, install it into
  `gamedata.bin` and restore the original. It finds `gamedata.bin` in the Nativ library automatically (the
  `recomp/fs/app0` junction and `decrypted/<title>/app0` are recognised as the same file).
- **Player release**: one button makes a ready-to-share installer (`GA_UA_Installer.exe` + delta) for players.
- Every operation works on copies. Originals are kept, and results are verified before anything is written.

## Download

Get the portable Windows package from [Releases](../../releases): `Uncharted-Studio-v3.0.0-windows-x64.zip`.
Unpack it anywhere (not into Program Files) and run `Uncharted Studio.exe`.

- Windows 10 / 11 x64. Python and all libraries are already inside the package; nothing else to install.
- The exe is not code-signed, so SmartScreen may warn about an unknown publisher ("More info" → "Run anyway").

## What you need from your own copy of the game

No game files and no game text are included. From your copy you need:

| Game | Used for |
|---|---|
| Nathan Drake Collection (PS4 / PC) | the game folder: text tables, fonts, `.psarc` archives and `tstrm.pak` textures |
| Uncharted 1–3 (PS3) | the `.pak` files for the texture tools |
| Golden Abyss (Project Nativ) | the Nativ library with the decrypted `gamedata.bin`, and the original text extracted from it in `studio/games/golden_abyss/payload/` (`all_text.txt`, `all_text_sources.json`, `all_text_index.tsv`) |

## Quick start

1. Open **Settings** (`Ctrl+,`) and set the game folder and the output folder.
2. Pick a module in the sidebar (`Ctrl+1` … `Ctrl+5`), or press `Ctrl+K` for the command palette.
3. For Golden Abyss, pick it in the game menu at the top of the sidebar, choose the translation TXT and press **Check TXT**,
   then **Build and install** or **Player release (.zip)**.

Close the game before installing.

## Status

- Nathan Drake Collection: text, fonts and archives are in use; the PS4 texture injection is format-verified,
  in-game testing is still in progress.
- Golden Abyss: builds are verified at the format level; check every release in game before publishing it.
- Real PS4 / PS Vita hardware has not been tested.

## Building from source

Requirements: [Node.js](https://nodejs.org/) LTS and Python 3.9+ with `pip install -r studio/requirements.txt`.

```
npm install
npm start                          # run the Studio with your Python
python tools/build_portable.py     # dist/Uncharted-Studio-v<version>-windows-x64.zip
```

`build_portable.py` works on Windows, macOS and Linux. It downloads the official Electron and the embeddable Python
for Windows (both SHA-256 checked) and the Windows wheels of Pillow, fontTools and uharfbuzz. If the
[.NET SDK](https://dotnet.microsoft.com/download) 10+ is installed, it also builds `GA_UA_Installer.exe`;
without it, the Golden Abyss **Player release** stops with a message that the installer is missing
(build it later with `studio/games/golden_abyss/release_tools/build_installer.sh` or `.cmd`).

Python is looked up in this order: the path set in Settings, the bundled `python/`, then `py -3` / `python` on Windows
or `python3` elsewhere.

Layout: `main.js`, `preload.js` Electron shell · `renderer/` interface (HTML, CSS, JS; `i18n.js` holds the English strings) ·
`bridge/studio_bridge.py` JSON-lines bridge to the backend · `studio/` Python backend (formats, texture and font tools,
`games/golden_abyss/` for Project Nativ) · `tools/` packaging.

The interface fonts (Inter, Cormorant Garamond, JetBrains Mono) are under the SIL Open Font License; see `renderer/fonts/`.

## Disclaimer

Unofficial fan tool. Not affiliated with or endorsed by Sony Interactive Entertainment or Naughty Dog.
Uncharted is a trademark of its owners. Use it only with a copy of the game that you own.
