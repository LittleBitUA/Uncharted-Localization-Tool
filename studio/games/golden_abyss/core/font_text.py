#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Exact glyph inventory from edited all_text.txt blocks.

Only the *translation* physical line in a recognized ### block contributes
characters. English headers, BSP paths, IDs, index TSVs and other files are
never counted. Scans multiple files when given a directory.
"""
from __future__ import annotations
from collections import Counter
from pathlib import Path
import re
import unicodedata
from . import txt_format

# Known non-rendered game/UI markup: these are not font glyphs.
TAG = re.compile(r'<(?:/?[A-Za-z_][^<>\n]{0,250})>|'
                 r'\[(?:[A-Za-z_][\w.:-]*=[^\]\n]{0,250})\]|'
                 r'\{(?:[A-Z_][A-Z0-9_]*(?::[^{}\n]*)?)\}')
# Count NBSP and other non-control special characters; ordinary spaces are
# spacing operations, and \n / \r / \t are layout operations, not glyphs.
CONTROL = frozenset(' \t\r\n')


def _input_files(path):
    path = Path(path).expanduser()
    if path.is_file():
        if path.suffix.casefold() != '.txt':
            raise ValueError('Вибери TXT із блоками ### ID — наприклад, all_text.txt')
        return [path]
    if path.is_dir():
        # Only .txt with recognizable header at the beginning is accepted.
        candidates = sorted(path.rglob('*.txt'), key=lambda p: str(p).casefold())
        selected = []
        for file in candidates:
            with file.open('r', encoding='utf-8-sig', errors='replace') as f:
                first = f.readline()
            if txt_format.HEADER.fullmatch(first.rstrip('\r\n')):
                selected.append(file)
        if not selected:
            raise ValueError('У вибраній папці немає TXT у форматі ### ID — рядок — EN / UA')
        return selected
    raise FileNotFoundError(f'Не знайдено TXT або каталог: {path}')


def _parse_file(path):
    with path.open('r', encoding='utf-8-sig', newline=None) as f:
        lines = f.read().split('\n')
    if lines and lines[-1] == '':
        lines.pop()
    if len(lines) % 3:
        raise ValueError(f'{path}: пошкоджене розбиття на трирядкові блоки (у файлі {len(lines)} рядків)')
    parsed = []
    for i in range(0, len(lines), 3):
        if not txt_format.HEADER.fullmatch(lines[i]):
            raise ValueError(f'{path}: некоректний заголовок у фізичному рядку {i+1}')
        if lines[i+2] != '':
            raise ValueError(f'{path}: немає порожнього роздільника після рядка {i+2}')
        try:
            ua = txt_format.decode_line(lines[i+1], i+2)
        except Exception as exc:
            raise ValueError(f'{path}: помилка у перекладі в рядку {i+2}: {exc}') from exc
        parsed.append(ua)
    return parsed


def inspect(path, font_path=None, ttf_path=None):
    """Return exact font-relevant code points found in translations, sorted.

    Missing cmap is reported without substituting glyphs silently.
    """
    files = _input_files(path)
    blocks = filled = markup_count = 0
    counts = Counter()
    for file in files:
        translations = _parse_file(file)
        blocks += len(translations)
        for translation in translations:
            if not translation:
                continue
            filled += 1
            without_tags, n = TAG.subn('', translation)
            markup_count += n
            for ch in without_tags:
                if ch not in CONTROL and not unicodedata.category(ch).startswith('C'):
                    counts[ch] += 1
    chars = ''.join(sorted(counts, key=ord))
    report = dict(files=[str(p) for p in files], files_count=len(files), total_blocks=blocks,
                  translated_blocks=filled, distinct=len(chars), chars=chars,
                  codepoints=[f'U+{ord(c):04X}' for c in chars],
                  occurrences=dict(counts), markup_removed=markup_count,
                  combining=[ch for ch in chars if unicodedata.combining(ch)])
    if font_path:
        from . import font_core as font
        present = {ord(r['char']) for r in font.read_font(font_path)}
        needed = ''.join(c for c in chars if ord(c) not in present)
        report['font_total'] = len(present)
        report['missing_font'] = needed
        report['missing_font_codes'] = [f'U+{ord(c):04X}' for c in needed]
        report['already_font'] = len(chars)-len(needed)
    if ttf_path:
        try:
            from fontTools.ttLib import TTFont
        except ImportError as exc:
            raise RuntimeError('Для точного аналізу TTF потрібен fonttools: py -3 -m pip install fonttools') from exc
        face = TTFont(str(ttf_path), lazy=True)
        try:
            cmap = face.getBestCmap() or {}
        finally:
            face.close()
        test_chars = report.get('missing_font', chars)
        absent = ''.join(c for c in test_chars if ord(c) not in cmap)
        report['missing_ttf'] = absent
        report['missing_ttf_codes'] = [f'U+{ord(c):04X}' for c in absent]
    return report


def format_report(report):
    lines = [
        'Перевірка символів для шрифту Golden Abyss (тільки заповнені UA-рядки)',
        f"TXT-файлів: {report['files_count']}",
        f"Блоків: {report['total_blocks']}",
        f"Заповнених українських полів: {report['translated_blocks']}",
        f"Унікальних відображуваних символів: {report['distinct']}",
        f"Відкинуто службових тегів: {report['markup_removed']}",
        '', 'Потрібні символи:', report['chars'] or '(поки немає перекладеного тексту)',
        'Unicode:', ' '.join(report['codepoints']),
    ]
    if 'missing_font' in report:
        lines += ['', f"Уже є у BSFNT: {report['already_font']}",
                  f"Додати до BSFNT: {len(report['missing_font'])}",
                  report['missing_font'] or '(нічого)',
                  ' '.join(report['missing_font_codes'])]
    if 'missing_ttf' in report:
        lines += ['', f"Відсутні у вибраному TTF: {len(report['missing_ttf'])}",
                  report['missing_ttf'] or '(усі потрібні символи підтримуються)',
                  ' '.join(report['missing_ttf_codes'])]
    if report['combining']:
        lines += ['', 'УВАГА: комбінувальні символи (нормалізуйте український текст у NFC):',
                  ' '.join(f'U+{ord(c):04X}' for c in report['combining'])]
    lines += ['', 'Перевірені файли:', *report['files']]
    return '\n'.join(lines)+'\n'
