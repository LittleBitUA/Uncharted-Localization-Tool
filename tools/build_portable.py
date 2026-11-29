#!/usr/bin/env python3
"""Build the portable Windows x64 package: dist/Uncharted-Studio-v<version>-windows-x64.zip

The package contains:
  Uncharted Studio.exe + Electron runtime   (official Electron build, SHA-256 checked)
  resources/app/                            (main.js, preload.js, renderer/, bridge/)
  python/                                   (embeddable CPython for Windows + Pillow, fontTools, uharfbuzz)
  studio/                                   (the Python Studio backend from this repository)

Runs on Windows, macOS or Linux with Python 3.9+ and pip. The Golden Abyss player installer
(GA_UA_Installer.exe) is built with the .NET SDK when it is available; without it the package is
still built, but the Golden Abyss "player release" reports that the installer is missing.

Usage:  python tools/build_portable.py [--keep-folder]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / 'dist'
CACHE = DIST / '.cache'

PYTHON_VERSION = '3.12.10'
PYTHON_URL = f'https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-embed-amd64.zip'
PYTHON_SHA256 = '4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3'
WHEELS = ['Pillow>=10', 'fonttools>=4.40', 'uharfbuzz>=0.37']
KEEP_LOCALES = {'en-US.pak', 'uk.pak'}
# Project data that must never be published (game text, private notes, outputs).
EXCLUDE_DIRS = {'__pycache__', 'payload', 'docs', 'Uncharted-Output', 'bin', 'obj', '_publish'}
EXCLUDE_FILES = {'.DS_Store', 'all_text.txt', 'TextureDictionaries.csv'}

README_TXT = '''UNCHARTED STUDIO {version} — Ukrainian localization tools (Nathan Drake Collection + Golden Abyss)
Made in Ukraine by Little Bit Team · https://github.com/LittleBitUA

HOW TO RUN / ЯК ЗАПУСТИТИ
  1. Unpack the "Uncharted Studio" folder anywhere (not into Program Files).
     Розпакуй теку «Uncharted Studio» куди завгодно (не в Program Files).
  2. Run "Uncharted Studio.exe". Python and all libraries are included.
     Запусти «Uncharted Studio.exe». Python і всі бібліотеки вже всередині.
  3. Open Settings (Ctrl+,) and set the game folder and the output folder.
     Відкрий налаштування (Ctrl+,) і вкажи папку гри та папку результатів.

  The interface follows the Windows language (Ukrainian or English); switch it with the UA/EN button.
  Мова інтерфейсу — як у Windows (українська або англійська); перемикач UA/EN у заголовку вікна.

  SmartScreen: the exe is not code-signed. "More info" → "Run anyway".
  SmartScreen: exe не підписаний. «Докладніше» → «Виконати в будь-якому разі».

CONTENTS / ВМІСТ
  Uncharted Studio.exe      the interface (Electron)
  studio\\                  the Studio backend (Python scripts)
  python\\                  embedded Python {python} + Pillow, fontTools, uharfbuzz
  resources\\, *.dll, *.pak  runtime files — do not touch

No game files or game text are included. Use the tools only with a copy of the game that you own.
Жодних файлів чи тексту гри в пакеті немає. Використовуй лише зі своєю копією гри.
'''


def say(msg):
    print(msg, flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, target: Path, expected: str | None = None) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.is_file() or (expected and sha256(target) != expected):
        say(f'  ↓ {url}')
        tmp = target.with_suffix(target.suffix + '.part')
        with urllib.request.urlopen(url) as r, open(tmp, 'wb') as f:
            shutil.copyfileobj(r, f, 1 << 20)
        tmp.replace(target)
    if expected and sha256(target) != expected:
        raise SystemExit(f'SHA-256 mismatch for {target.name}')
    return target


def electron_version() -> str:
    installed = ROOT / 'node_modules' / 'electron' / 'package.json'
    if installed.is_file():
        return json.loads(installed.read_text(encoding='utf-8'))['version']
    spec = json.loads((ROOT / 'package.json').read_text(encoding='utf-8'))['devDependencies']['electron']
    return spec.lstrip('^~')


def electron_zip(version: str) -> Path:
    name = f'electron-v{version}-win32-x64.zip'
    base = f'https://github.com/electron/electron/releases/download/v{version}/'
    sums = download(base + 'SHASUMS256.txt', CACHE / f'electron-{version}-SHASUMS256.txt').read_text()
    expected = next(line.split()[0] for line in sums.splitlines() if line.strip().endswith(name))
    return download(base + name, CACHE / name, expected)


def copy_tree(src: Path, dst: Path):
    for root, dirs, files in os.walk(src):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDE_DIRS)
        rel = Path(root).relative_to(src)
        (dst / rel).mkdir(parents=True, exist_ok=True)
        for f in sorted(files):
            if f in EXCLUDE_FILES or f.endswith('.pyc'):
                continue
            shutil.copy2(Path(root) / f, dst / rel / f)


def build_ga_installer(studio: Path):
    tools = studio / 'games' / 'golden_abyss' / 'release_tools'
    exe = tools / 'GA_UA_Installer.exe'
    if exe.is_file():
        return exe
    if not shutil.which('dotnet'):
        say('  ! .NET SDK not found: GA_UA_Installer.exe is not built (Golden Abyss player releases will report it missing).')
        return None
    say('  • building GA_UA_Installer.exe (.NET, win-x64 single file)…')
    out = CACHE / 'ga_installer'
    subprocess.run(['dotnet', 'publish', '-c', 'Release', '-r', 'win-x64', '-o', str(out)],
                   cwd=tools / 'installer_src', check=True)
    shutil.copy2(out / 'GA_UA_Installer.exe', exe)
    for d in ('bin', 'obj'):
        shutil.rmtree(tools / 'installer_src' / d, ignore_errors=True)
    return exe


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--keep-folder', action='store_true', help='keep dist/Uncharted Studio after zipping')
    args = ap.parse_args()

    version = json.loads((ROOT / 'package.json').read_text(encoding='utf-8'))['version']
    ev = electron_version()
    stage = DIST / 'Uncharted Studio'
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    say(f'Electron {ev} (win32-x64)')
    with zipfile.ZipFile(electron_zip(ev)) as z:
        z.extractall(stage)
    (stage / 'electron.exe').rename(stage / 'Uncharted Studio.exe')
    for junk in ('resources/default_app.asar', 'LICENSES.chromium.html'):
        (stage / junk).unlink(missing_ok=True)
    for pak in (stage / 'locales').iterdir():
        if pak.name not in KEEP_LOCALES:
            pak.unlink()

    say('App files')
    app = stage / 'resources' / 'app'
    app.mkdir(parents=True)
    for f in ('main.js', 'preload.js'):
        shutil.copy2(ROOT / f, app / f)
    pkg = json.loads((ROOT / 'package.json').read_text(encoding='utf-8'))
    for k in ('devDependencies', 'scripts'):
        pkg.pop(k, None)
    (app / 'package.json').write_text(json.dumps(pkg, ensure_ascii=False, indent=2), encoding='utf-8')
    copy_tree(ROOT / 'renderer', app / 'renderer')
    copy_tree(ROOT / 'bridge', app / 'bridge')

    say(f'Embedded Python {PYTHON_VERSION} + {", ".join(WHEELS)}')
    py = stage / 'python'
    with zipfile.ZipFile(download(PYTHON_URL, CACHE / Path(PYTHON_URL).name, PYTHON_SHA256)) as z:
        z.extractall(py)
    tag = ''.join(PYTHON_VERSION.split('.')[:2])
    (py / f'python{tag}._pth').write_text(f'python{tag}.zip\n.\nLib\\site-packages\nimport site\n', encoding='ascii')
    wheels = CACHE / f'wheels-cp{tag}'
    subprocess.run([sys.executable, '-m', 'pip', 'download', '--only-binary=:all:', '--platform', 'win_amd64',
                    '--python-version', '.'.join(PYTHON_VERSION.split('.')[:2]), '--implementation', 'cp',
                    '-d', str(wheels), '-q', *WHEELS], check=True)
    site = py / 'Lib' / 'site-packages'
    site.mkdir(parents=True)
    for whl in sorted(wheels.glob('*.whl')):
        with zipfile.ZipFile(whl) as z:
            z.extractall(site)

    say('Studio backend')
    copy_tree(ROOT / 'studio', stage / 'studio')
    build_ga_installer(stage / 'studio')

    (stage / 'README.txt').write_bytes(
        README_TXT.format(version=version, python=PYTHON_VERSION).replace('\n', '\r\n').encode('utf-8-sig'))

    out = DIST / f'Uncharted-Studio-v{version}-windows-x64.zip'
    say(f'Packing {out.name}…')
    tmp = out.with_suffix('.zip.part')
    with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for root, dirs, files in os.walk(stage):
            dirs.sort()
            rel = Path(root).relative_to(DIST)
            if rel != Path('.'):
                z.write(root, rel.as_posix() + '/')
            for f in sorted(files):
                p = Path(root) / f
                stored = p.suffix in ('.zip', '.woff2', '.png')
                z.write(p, (rel / f).as_posix(), compress_type=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED)
    tmp.replace(out)
    if not args.keep_folder:
        shutil.rmtree(stage)
    say(f'Done: {out}  ({out.stat().st_size / 2**20:.0f} MiB)\nSHA-256: {sha256(out)}')


if __name__ == '__main__':
    main()
