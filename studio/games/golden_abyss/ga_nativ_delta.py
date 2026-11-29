#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Portable, stdlib-only, base-verified delta format for Uncharted: Golden Abyss / Nativ.

A release contains ONLY a delta against a pristine gamedata.bin. No full game
archive or resource archive is copied into the release ZIP.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import tempfile
import zipfile
import zlib
from datetime import datetime, timezone

MAGIC = b'GAUAPCH1'
PATCH_NAME = 'Golden_Abyss_UA_Nativ.gapatch'
MIN_CHUNK = 64 * 1024
AVG_MASK = 256 * 1024 - 1
MAX_CHUNK = 1024 * 1024
GEAR = [int.from_bytes(hashlib.sha256(b'ga-rolling-v1-'+bytes([i])).digest()[:8], 'little') for i in range(256)]
MASK_64 = (1 << 64) - 1


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for buf in iter(lambda: f.read(4 * 1024 * 1024), b''):
            h.update(buf)
    return h.hexdigest()


def _chunks(path: Path):
    """Content-defined boundaries survive most insertions/offset shifts."""
    offset = 0
    chunk = bytearray()
    fingerprint = 0
    with Path(path).open('rb') as src:
        while True:
            part = src.read(1024 * 1024)
            if not part:
                break
            for byte in part:
                chunk.append(byte)
                fingerprint = ((fingerprint << 1) + GEAR[byte]) & MASK_64
                size = len(chunk)
                if size >= MIN_CHUNK and ((fingerprint & AVG_MASK) == 0 or size >= MAX_CHUNK):
                    yield offset, bytes(chunk)
                    offset += size
                    chunk.clear()
                    fingerprint = 0
        if chunk:
            yield offset, bytes(chunk)


def _metadata(src: Path, dst: Path, extra=None) -> dict:
    return {
        'format': 'GA_NATIV_DELTA_V1',
        'target': 'Uncharted: Golden Abyss / Project Nativ / PCSA00029',
        'game_file': 'gamedata.bin',
        'created_utc': datetime.now(timezone.utc).isoformat(),
        'base_sha256': sha256_file(src),
        'base_bytes': src.stat().st_size,
        'patched_sha256': sha256_file(dst),
        'patched_bytes': dst.stat().st_size,
        'chunking': 'gear-v1-cdc-64k-256k-1m',
        'localization': extra or {},
    }


def _write_patch(src: Path, dst: Path, patch: Path, extra=None) -> dict:
    src, dst, patch = Path(src), Path(dst), Path(patch)
    if src.resolve() == dst.resolve():
        raise ValueError('Оригінал і модифікований gamedata.bin не можуть збігатися.')
    info = _metadata(src, dst, extra)
    if info['base_sha256'] == info['patched_sha256']:
        raise ValueError('Патч не змінює gamedata.bin; немає чого поширювати.')
    # Source index contains hashes + offsets only, never unmodified original bytes.
    index = {}
    for offset, content in _chunks(src):
        key = (len(content), hashlib.sha256(content).digest())
        index.setdefault(key, offset)
    header = json.dumps(info, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(header) > 16384:
        raise ValueError('Занадто великий заголовок патча.')
    copied = inserted = copy_ops = add_ops = 0
    with patch.open('xb') as out:
        out.write(MAGIC + struct.pack('>I', len(header)) + header)
        for _, content in _chunks(dst):
            offset = index.get((len(content), hashlib.sha256(content).digest()))
            if offset is not None:
                out.write(b'C' + struct.pack('>QI', offset, len(content)))
                copied += len(content)
                copy_ops += 1
            else:
                encoded = zlib.compress(content, 9)
                out.write(b'A' + struct.pack('>II', len(content), len(encoded)) + encoded)
                inserted += len(content)
                add_ops += 1
        out.flush()
        os.fsync(out.fileno())
    info.update(patch_bytes=patch.stat().st_size, reused_bytes=copied,
                changed_payload_raw_bytes=inserted, copy_ops=copy_ops, add_ops=add_ops,
                patch_sha256=sha256_file(patch))
    return info


def patch_info(patch: Path) -> dict:
    with Path(patch).open('rb') as f:
        if f.read(len(MAGIC)) != MAGIC:
            raise ValueError('Невідомий формат патча. Очікується GAUAPCH1.')
        size_raw = f.read(4)
        if len(size_raw) != 4:
            raise ValueError('Пошкоджений заголовок патча.')
        size = struct.unpack('>I', size_raw)[0]
        if size < 10 or size > 16384:
            raise ValueError('Недопустима довжина заголовка.')
        info = json.loads(f.read(size).decode('utf-8'))
        if info.get('format') != 'GA_NATIV_DELTA_V1' or info.get('game_file') != 'gamedata.bin':
            raise ValueError('Непідтримуваний формат/гра.')
        for key in ('base_sha256', 'patched_sha256'):
            val = info.get(key)
            if not isinstance(val, str) or len(val) != 64 or any(c not in '0123456789abcdef' for c in val):
                raise ValueError('Некоректна SHA-256 у маніфесті.')
        for key in ('base_bytes', 'patched_bytes'):
            if not isinstance(info.get(key), int) or info[key] <= 0:
                raise ValueError('Некоректний розмір файлу у маніфесті.')
        return info


def apply_patch(clean: Path, patch: Path, destination: Path) -> dict:
    """Rebuild to NEW output only; pre- and post-verify SHA256, no partial success."""
    clean, patch, destination = Path(clean), Path(patch), Path(destination)
    if clean.resolve() == destination.resolve() or patch.resolve() == destination.resolve():
        raise ValueError('Не можна перезаписувати джерело під час побудови.')
    info = patch_info(patch)
    if clean.name.lower() != 'gamedata.bin' and not clean.name.endswith('.bin'):
        raise ValueError('Очікується архів gamedata.bin.')
    if clean.stat().st_size != info['base_bytes'] or sha256_file(clean) != info['base_sha256']:
        raise ValueError('Вихідний gamedata.bin не збігається з базою цього патча (SHA-256). Інша версія гри або вже змінена копія. Запис ЗАБОРОНЕНО.')
    if destination.exists():
        raise FileExistsError(f'Вихідний файл уже існує: {destination}')
    destination.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    h = hashlib.sha256()
    try:
        with clean.open('rb') as base, patch.open('rb') as delta, destination.open('xb') as output:
            delta.seek(len(MAGIC))
            header_length = struct.unpack('>I', delta.read(4))[0]
            delta.seek(header_length, 1)
            while True:
                opcode = delta.read(1)
                if not opcode:
                    break
                if opcode == b'C':
                    args = delta.read(12)
                    if len(args) != 12:
                        raise ValueError('Обрізана команда копіювання.')
                    offset, length = struct.unpack('>QI', args)
                    if length == 0 or length > MAX_CHUNK or offset + length > info['base_bytes']:
                        raise ValueError('Недопустимий діапазон копіювання.')
                    base.seek(offset)
                    data = base.read(length)
                    if len(data) != length:
                        raise ValueError('Неповна копія вихідних даних.')
                elif opcode == b'A':
                    args = delta.read(8)
                    if len(args) != 8:
                        raise ValueError('Обрізана команда додавання.')
                    expected, compressed_size = struct.unpack('>II', args)
                    if not (0 < expected <= MAX_CHUNK and 0 < compressed_size <= MAX_CHUNK + 1024):
                        raise ValueError('Завеликий або недопустимий блок.')
                    payload = delta.read(compressed_size)
                    if len(payload) != compressed_size:
                        raise ValueError('Обрізаний стиснений блок.')
                    decomp = zlib.decompressobj()
                    data = decomp.decompress(payload, expected + 1)
                    if (len(data) != expected or not decomp.eof or
                            decomp.unused_data or decomp.unconsumed_tail or decomp.flush()):
                        raise ValueError('Пошкоджений блок ZLIB у патчі.')
                else:
                    raise ValueError('Невідома команда в пакеті: '+repr(opcode))
                written += len(data)
                if written > info['patched_bytes']:
                    raise ValueError('Патч намагається створити більший файл, ніж заявлено.')
                h.update(data)
                output.write(data)
            output.flush()
            os.fsync(output.fileno())
        if written != info['patched_bytes'] or h.hexdigest() != info['patched_sha256']:
            raise ValueError('SHA-256 або розмір отриманого HG2 не збігаються з еталоном!')
        return info
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def create_release_package(clean: Path, patched: Path, output_dir: Path,
                           version='v312', metadata=None) -> dict:
    """Create a ready-to-share release ZIP (delta + one-click installer), like other UA releases.

    The player unpacks the ZIP anywhere and runs «Встановити українізатор.exe»: it finds
    gamedata.bin in the Project Nativ library by itself, verifies SHA-256, keeps the original
    as gamedata.bin.UA_ORIGINAL.bak and can roll back. No game archive is shipped.
    Verified by reconstructing the localized gamedata.bin from the delta before packing.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    package = output_dir / f'Golden_Abyss_UA_Nativ_{version}.zip'
    if package.exists():
        raise FileExistsError('Релізний ZIP уже існує (не перезаписую): '+str(package))
    installer = Path(__file__).with_name('GA_NATIV_INSTALLER.py')
    if not installer.is_file():
        raise FileNotFoundError('Потрібний модуль GA_NATIV_INSTALLER.py поруч із ga_nativ_delta.py.')
    exe = Path(__file__).with_name('release_tools') / RELEASE_EXE_SOURCE
    if not exe.is_file():
        raise FileNotFoundError('Немає інсталятора для гравців: '+str(exe)+
                                '\nЗбери його: release_tools/installer_src → dotnet publish -c Release -r win-x64.')
    with tempfile.TemporaryDirectory(prefix='ga_release_') as temp_dir:
        temp = Path(temp_dir)
        patch = temp / PATCH_NAME
        info = _write_patch(clean, patched, patch, {'version': version, **(metadata or {})})
        # Guard against accidentally distributing what amounts to a full game
        # archive if repacking destroys the majority of reusable source data.
        if (info['patched_bytes'] >= 128 * 1024 * 1024 and
                info['changed_payload_raw_bytes'] > info['patched_bytes'] * 0.75):
            raise ValueError('Занадто велика частка нових байтів у патчі (>75%). '
                             'Це схоже на майже повний ігровий архів. Публічний ZIP НЕ створено; '
                             'потрібен ресурсний диференційний патч.')
        reconstructed = temp / 'test' / 'gamedata.bin'
        apply_patch(clean, patch, reconstructed)
        if sha256_file(reconstructed) != info['patched_sha256']:
            raise RuntimeError('Самоперевірка релізу не пройдена!')
        report = dict(info)
        (temp / 'RELEASE_INFO.txt').write_bytes(_release_info(info).replace('\n', '\r\n').encode('utf-8-sig'))
        (temp / 'manifest.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
        (temp / 'extras').mkdir()
        (temp / 'extras' / 'README_extras.txt').write_bytes((
            'Запасний спосіб (macOS / Linux або якщо .exe не запускається):\r\n'
            '  python3 extras/GA_NATIV_INSTALLER.py            — вікно з автопошуком gamedata.bin\r\n'
            '  python3 extras/GA_NATIV_INSTALLER.py <шлях>     — встановити в конкретний файл\r\n'
            'Потрібен Python 3.9+. Патч береться з теки вище (Golden_Abyss_UA_Nativ.gapatch).\r\n'
        ).encode('utf-8-sig'))
        # Does not ship a game archive, clean assets, or private source paths.
        entries = [
            (exe, RELEASE_EXE_NAME, zipfile.ZIP_DEFLATED),
            (patch, PATCH_NAME, zipfile.ZIP_STORED),
            (temp / 'RELEASE_INFO.txt', 'RELEASE_INFO.txt', zipfile.ZIP_DEFLATED),
            (temp / 'manifest.json', 'manifest.json', zipfile.ZIP_DEFLATED),
            (Path(__file__), 'extras/ga_nativ_delta.py', zipfile.ZIP_DEFLATED),
            (installer, 'extras/GA_NATIV_INSTALLER.py', zipfile.ZIP_DEFLATED),
            (temp / 'extras' / 'README_extras.txt', 'extras/README_extras.txt', zipfile.ZIP_DEFLATED),
        ]
        with zipfile.ZipFile(package, 'x', compression=zipfile.ZIP_DEFLATED,
                             compresslevel=6, allowZip64=True) as out:
            for source, arcname, method in entries:
                out.write(source, arcname=arcname, compress_type=method)
        with zipfile.ZipFile(package) as zipped:
            if zipped.testzip() is not None:
                raise RuntimeError('CRC-32 перевірка ZIP не пройдена.')
        report.update(archive=str(package), archive_sha256=sha256_file(package),
                      release_bytes=package.stat().st_size, checked_roundtrip=True,
                      installer=RELEASE_EXE_NAME)
    return report


RELEASE_EXE_SOURCE = 'GA_UA_Installer.exe'
RELEASE_EXE_NAME = 'Встановити українізатор.exe'
NATIV_GAME_PATH = r'%LOCALAPPDATA%\ProjectNativ\Nativ\library\decrypted\PCSA00029\app0\gamedata.bin'


def _release_info(info: dict) -> str:
    loc = info.get('localization') or {}
    stats = []
    if loc.get('translated') is not None:
        stats.append(f"{loc['translated']} перекладених рядків")
    if loc.get('bsp_count') is not None:
        stats.append(f"{loc['bsp_count']} BSP")
    return (
        f"Uncharted: Golden Abyss — українська локалізація для Project Nativ\n"
        f"Реліз: {loc.get('version', '—')}" + (f" · {' · '.join(stats)}" if stats else '') + "\n"
        "==================================================================\n\n"
        "ВСТАНОВЛЕННЯ (Windows)\n"
        "1. Закрийте гру та Project Nativ.\n"
        "2. Розпакуйте цей ZIP у будь-яку теку.\n"
        f"3. Запустіть «{RELEASE_EXE_NAME}».\n"
        "   Інсталятор сам знайде гру в бібліотеці Nativ:\n"
        f"     {NATIV_GAME_PATH}\n"
        "   перевірить, що це чиста гра потрібної версії, збереже оригінал поруч\n"
        "   (gamedata.bin.UA_ORIGINAL.bak) і встановить переклад. Python не потрібен.\n"
        "   Якщо стоїть попередній український патч, а його оригінал (.bak) лежить поруч,\n"
        "   інсталятор сам збере нову версію з оригіналу.\n"
        "4. Видалити переклад: запустіть інсталятор ще раз і виберіть «Відкотити».\n\n"
        "Якщо Windows покаже «Windows захистив ваш ПК» — натисніть «Докладніше» →\n"
        "«Виконати все одно» (інсталятор не підписаний сертифікатом).\n"
        "Якщо бібліотека Nativ лежить в іншому місці — інсталятор попросить перетягнути\n"
        "gamedata.bin у його вікно.\n\n"
        "ЩО ЗМІНЮЄТЬСЯ\n"
        "  library\\decrypted\\PCSA00029\\app0\\gamedata.bin\n"
        f"    оригінал:   {info['base_bytes']} байт, SHA-256 {info['base_sha256']}\n"
        f"    з перекладом: {info['patched_bytes']} байт, SHA-256 {info['patched_sha256']}\n"
        "  поруч з'являються gamedata.bin.UA_ORIGINAL.bak і GA_UA_INSTALL_STATE.json (для відкату).\n\n"
        "ВМІСТ АРХІВУ\n"
        f"  {RELEASE_EXE_NAME}  — інсталятор / відкат\n"
        f"  {PATCH_NAME}  — патч-різниця ({info['patch_bytes']} байт, SHA-256 {info['patch_sha256']})\n"
        "  manifest.json  — технічні дані релізу\n"
        "  extras\\  — запасний Python-інсталятор для macOS / Linux\n\n"
        "Архів НЕ містить гри: лише різницю для вашої власної копії. Інсталятор відмовиться\n"
        "працювати з іншою версією або вже зміненим gamedata.bin, тож гру не буде пошкоджено.\n"
    )
