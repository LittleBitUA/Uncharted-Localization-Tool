#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Uncharted Studio — Python bridge for the Electron interface.

Loads the existing Studio script (Uncharted_Studio_Collection*.py) from the Studio
folder and exposes its backend functions over JSON lines on stdin/stdout.
No localization logic lives here: every operation calls the same functions the
old tkinter window used.

Protocol
  request  {"id": 1, "method": "name", "params": {...}}
  response {"id": 1, "ok": true, "result": ...} | {"id": 1, "ok": false, "error": "...", "trace": "..."}
  events   {"event": "log", "text": "..."}
           {"event": "progress", "job": 7, "done": 10, "total": 99, "name": "..."}
           {"event": "job", "job": 7, "state": "start|done|error", "kind": "...", ...}
"""
from __future__ import annotations

import argparse
import base64
import importlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

# ----------------------------------------------------------------- channel
# Protocol messages go to a private copy of fd 1; fd 1 itself is pointed at
# stderr so that output of C libraries or subprocesses can never corrupt it.
# Set up only in the main bridge process (see setup_channel), never in
# multiprocessing children that re-import this file as __mp_main__.
PROTO = None
_SEND_LOCK = threading.Lock()


def setup_channel():
    global PROTO
    fd = os.dup(1)
    os.dup2(2, 1)
    PROTO = io.open(fd, 'w', encoding='utf-8', buffering=1, newline='\n')
    sys.stdout = LogWriter()


def _json_default(value):
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return None
    if isinstance(value, (set, frozenset, tuple)):
        return list(value)
    return str(value)


def send(message):
    if PROTO is None:
        return
    line = json.dumps(message, ensure_ascii=False, default=_json_default)
    with _SEND_LOCK:
        PROTO.write(line + '\n')
        PROTO.flush()


class LogWriter(io.TextIOBase):
    """print() inside Studio functions becomes a 'log' event, line by line."""

    def __init__(self):
        super().__init__()
        self._buf = ''
        self._lock = threading.Lock()

    def writable(self):
        return True

    def write(self, text):
        text = str(text)
        with self._lock:
            self._buf += text.replace('\r\n', '\n').replace('\r', '\n')
            while '\n' in self._buf:
                line, self._buf = self._buf.split('\n', 1)
                if line.strip():
                    send({'event': 'log', 'text': line})
        return len(text)

    def flush(self):
        with self._lock:
            if self._buf.strip():
                send({'event': 'log', 'text': self._buf})
            self._buf = ''


# ---------------------------------------------------------------- language
LANG = 'uk'   # set from --lang; Studio's own messages stay Ukrainian


def _(uk, en):
    """Bridge's own messages in the interface language."""
    return en if LANG == 'en' else uk


# ------------------------------------------------------------------ studio
S = None                     # the Studio module
STUDIO_DIR = None
STUDIO_MAIN = None
LOAD_ERROR = None


def find_main(folder):
    folder = Path(folder).expanduser().resolve()
    mains = sorted(folder.glob('Uncharted_Studio_Collection*.py'), key=lambda p: p.stat().st_mtime, reverse=True)
    return mains[0] if mains else None


def load_studio(folder):
    global S, STUDIO_DIR, STUDIO_MAIN, LOAD_ERROR
    try:
        folder = Path(folder).expanduser().resolve()
        main = find_main(folder)
        if main is None:
            raise FileNotFoundError(_('У теці Studio немає Uncharted_Studio_Collection*.py: ', 'No Uncharted_Studio_Collection*.py in the Studio folder: ') + str(folder))
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
        spec = importlib.util.spec_from_file_location('uncharted_studio', main)
        module = importlib.util.module_from_spec(spec)
        sys.modules['uncharted_studio'] = module
        spec.loader.exec_module(module)
        S, STUDIO_DIR, STUDIO_MAIN, LOAD_ERROR = module, folder, main, None
    except Exception as exc:  # reported by "info"; every call then explains it
        S, LOAD_ERROR = None, f'{exc}\n{traceback.format_exc()}'


def studio():
    if S is None:
        raise RuntimeError(_('Скрипт Studio не завантажено. Вкажи теку Studio в налаштуваннях.\n', 'The Studio script is not loaded. Set the Studio folder in Settings.\n') + (LOAD_ERROR or ''))
    return S


def has_module(name):
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def image_data_url(image, max_side=None):
    if max_side:
        image = image.copy()
        image.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    image.save(buf, 'PNG')
    return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')


def file_data_url(path, max_side=900):
    from PIL import Image
    with Image.open(path) as img:
        img.load()
        return image_data_url(img.convert('RGBA'), max_side)


# --------------------------------------------------------------- job state
class Job:
    current = None
    lock = threading.Lock()

    def __init__(self, job_id, kind):
        self.id = job_id
        self.kind = kind
        self.cancel = threading.Event()
        self._last = 0.0

    def progress(self, done, total, name=''):
        now = time.monotonic()
        if now - self._last < 0.08 and done < total:
            return
        self._last = now
        send({'event': 'progress', 'job': self.id, 'done': int(done), 'total': int(total), 'name': str(name)})

    def cancelled(self):
        return self.cancel.is_set()


DROP_KEYS = {'pak_buffer', 'pak_blocks'}


def clean_result(value):
    if isinstance(value, dict):
        return {str(k): clean_result(v) for k, v in value.items() if k not in DROP_KEYS}
    if isinstance(value, (list, tuple, set)):
        return [clean_result(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return None
    return value


# ------------------------------------------------------------------ TSTRM
class Tstrm:
    paks = {}        # path -> nd_tstrm_tex.Pak
    ids = {}         # texture ID -> pak path
    catalog = []     # rows from TextureDictionaries.csv / PAK headers

    @staticmethod
    def tex():
        return studio().tex_backend()

    @classmethod
    def summary(cls, errors=()):
        return {'sources': list(cls.paks), 'textures': len(cls.ids), 'errors': list(errors)}

    @classmethod
    def add(cls, paths):
        tex = cls.tex()
        errors, added = [], 0
        for value in paths:
            path = Path(value).expanduser()
            try:
                path = path.resolve()
            except OSError:
                continue
            if path.suffix.lower() != '.pak' or not path.is_file() or str(path) in cls.paks:
                continue
            try:
                pak = tex.Pak(path)
            except Exception as exc:
                errors.append(f'{path.name}: {exc}')
                continue
            cls.paks[str(path)] = pak
            added += 1
            for t in pak.textures:
                cls.ids.setdefault(t.ident, str(path))
        result = cls.summary(errors)
        result['added'] = added
        try:
            found = studio().tstrm_backend().find_dictionary_near(list(cls.paks)) if cls.paks else None
            result['dictionary_near'] = str(found) if found else ''
        except Exception:
            result['dictionary_near'] = ''
        return result

    @classmethod
    def rebuild_ids(cls):
        cls.ids = {}
        for path, pak in cls.paks.items():
            for t in pak.textures:
                cls.ids.setdefault(t.ident, path)


def m_tstrm_add(p):
    return Tstrm.add(p.get('paths') or [])


def m_tstrm_add_folder(p):
    folder = Path(p['folder']).expanduser()
    paths = sorted(x for x in folder.rglob('*.pak') if studio().is_ps4_stream(x))
    result = Tstrm.add(paths)
    result['scanned'] = len(paths)
    return result


def m_tstrm_remove(p):
    for path in p.get('paths') or []:
        Tstrm.paks.pop(str(path), None)
    Tstrm.rebuild_ids()
    return Tstrm.summary()


def m_tstrm_clear(p):
    Tstrm.paks.clear()
    Tstrm.ids.clear()
    return Tstrm.summary()


def m_tstrm_catalog(p):
    from Uncharted_PS4_Texture_Catalog import load_dictionary
    tex = Tstrm.tex()
    path = (p.get('dictionary') or '').strip()
    rows, error = [], ''
    if path:
        try:
            rows = load_dictionary(path)
        except Exception as exc:
            error = _('CSV недоступний: ', 'CSV unavailable: ') + str(exc)
    if not rows and Tstrm.paks:
        try:
            rows = tex.catalog_rows_from_paks(list(Tstrm.paks))
        except Exception as exc:
            error = (error + '; ' if error else '') + _('Каталог із PAK: ', 'Catalog from PAK: ') + str(exc)
    Tstrm.catalog = rows
    out = []
    for r in rows:
        ident = tex.ident_from_path(r['path']) or ''
        out.append([r.get('dictionary', ''), r.get('source', ''), r.get('width', 0), r.get('height', 0),
                    r.get('format', ''), r.get('size', 0), r.get('mipCount', 0), ident,
                    1 if tex.is_text_candidate(r) else 0, r.get('type', '')])
    return {'rows': out, 'error': error, 'loaded': list(Tstrm.ids)}


def m_tstrm_states(p):
    tex = Tstrm.tex()
    states = tex.export_status(p['output'])
    out, modified = {}, 0
    for ident, info in states.items():
        if info.get('modified'):
            out[ident] = ['змінено', info.get('png') or info.get('dds')]
            modified += 1
        else:
            out[ident] = ['PNG' if info.get('png') else 'DDS', info.get('png') or info.get('dds')]
    return {'states': out, 'modified': modified}


def m_tstrm_preview(p):
    ident = p['id']
    path = Tstrm.ids.get(ident)
    if not path:
        return {'error': _('Цієї текстури нема в доданих PAK', 'This texture is not in the added PAKs') if Tstrm.ids
                else _('Додай *-tstrm.pak, щоб бачити прев’ю', 'Add *-tstrm.pak files to see previews')}
    pak = Tstrm.paks[path]
    t = pak.by_id(ident)
    img = Tstrm.tex().preview_image(pak, t, max_px=512)
    return {'image': image_data_url(img.convert('RGBA')), 'pak': Path(path).name}


def m_tstrm_probe(p):
    lines = []
    for path in Tstrm.paks:
        try:
            x = studio().tstrm_backend().preview_one(path)
            lines.append(f'{x["file"]}: {x["size"]:,} {_("Б", "B")} · {x["profile"]}\n  {x["first_32_hex"]}')
        except Exception as exc:
            lines.append(Path(path).name + ': ' + str(exc))
    return {'lines': lines}


def m_tstrm_save_manifest(p):
    import csv
    from Uncharted_PS4_Texture_Catalog import COLUMNS
    indices = p.get('indices') or []
    rows = [Tstrm.catalog[i] for i in indices if 0 <= i < len(Tstrm.catalog)]
    with open(p['target'], 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)
    return {'saved': len(rows), 'target': p['target']}


def m_tstrm_modified(p):
    return {'files': [str(x) for x in Tstrm.tex().modified_images(p['output'])]}


def m_tstrm_collect(p):
    return {'files': [str(x) for x in Tstrm.tex().collect_image_files([p['folder']])]}


def m_tstrm_original_for(p):
    """Original PAK to compare a rebuilt one against (same name in the list or <name>.orig)."""
    path = Path(p['path'])
    name = path.name.casefold()
    for src in Tstrm.paks:
        if Path(src).name.casefold() == name and Path(src).resolve() != path.resolve():
            return {'original': src}
    orig = path.with_name(path.name + '.orig')
    return {'original': str(orig) if orig.is_file() else ''}


def j_tstrm_index(p, job):
    return Tstrm.tex().write_index_csv(list(Tstrm.paks), p['output'])


def j_tstrm_extract(p, job):
    if not Tstrm.paks:
        raise ValueError(_('Додай оригінальні файли *-tstrm.pak.', 'Add the original *-tstrm.pak files.'))
    return Tstrm.tex().extract_paks(list(Tstrm.paks), p['output'], ids=p.get('ids'), png=p.get('png', True),
                                    dds=p.get('dds', True), progress=job.progress, cancelled=job.cancelled)


def j_tstrm_inject(p, job):
    if not Tstrm.paks:
        raise ValueError(_('Спершу додай оригінальні *-tstrm.pak, у які вставляти.', 'First add the original *-tstrm.pak files to insert into.'))
    files = p.get('files') or []
    if not files:
        raise ValueError(_('Немає файлів для вставлення.', 'No files to insert.'))
    return Tstrm.tex().inject_paks(list(Tstrm.paks), files, out_root=p['output'], inplace=bool(p.get('inplace')),
                                   fast=bool(p.get('fast')), allow_resize=bool(p.get('resize')),
                                   fresh_copy=bool(p.get('fresh')), progress=job.progress, cancelled=job.cancelled)


def j_tstrm_verify(p, job):
    path = p['path']
    original = p.get('original') or m_tstrm_original_for({'path': path})['original'] or None
    r = Tstrm.tex().verify_pak(path, original, progress=job.progress)
    if not r['ok']:
        r['message'] += _('  ⚠ Не копіюй у гру. Проблеми — у журналі.', '  ⚠ Do not copy it into the game. See the log for the problems.')
    elif original:
        r['message'] += _('  Порівняно з ', '  Compared with ') + Path(original).name + '.'
    else:
        r['message'] += _('  (Оригінал для порівняння не знайдено: додай його до списку PAK.)', '  (No original to compare with: add it to the PAK list.)')
    return r


def j_tstrm_diagnostic(p, job):
    return studio().run_tstrm_diagnostic(list(Tstrm.paks), p['output'], (p.get('dictionary') or '').strip())


# ------------------------------------------------------------------- PS3 PAK
PAK_SNAPSHOT = {}


def j_pak_inspect(p, job):
    global PAK_SNAPSHOT
    result = studio().pak_inspect(p['source'])
    PAK_SNAPSHOT = result
    return result


def m_pak_preview(p):
    snap = PAK_SNAPSHOT
    if not snap or snap.get('pak_source') != p.get('source'):
        return {'error': _('Натисни «Переглянути склад»', 'Click “List contents”')}
    row = snap['pak_rows'][int(p['index'])]
    backend = studio().pak_backend()
    if backend.Image is None:
        return {'error': _('Для перегляду встанови Pillow.', 'Install Pillow to see previews.')}
    raw = snap['pak_buffer'][row['vram_absolute_offset']:row['vram_absolute_offset'] + row['estimated_top_mip_bytes']]
    layout = p.get('layout') or 'morton'

    def render(mode):
        return backend.png_decode(row['width'], row['height'], raw, int(row['format_code'], 16), mode)

    if layout == 'compare':
        lin, mort = render('linear').convert('RGBA'), render('morton').convert('RGBA')
        image = backend.Image.new('RGBA', (lin.width * 2 + 8, max(lin.height, mort.height)), (0, 0, 0, 0))
        image.paste(lin, (0, 0))
        image.paste(mort, (lin.width + 8, 0))
    else:
        image = render(layout).convert('RGBA')
    details = (f"{row['width']}×{row['height']} · {row['compression']} · VRAM 0x{row['vram_offset']:08X} · "
               + _('займає', 'occupies') + f" {row['vram_allocation']:,} " + _('Б', 'B'))
    return {'image': image_data_url(image), 'details': details}


def j_pak_export_all(p, job):
    return studio().pak_export_all(p['paths'], p['output'], bool(p.get('ram')), p.get('layout') or 'morton')


def j_pak_export_one(p, job):
    return studio().pak_export_one(p['source'], p['output'], p['name'], p.get('layout') or 'morton')


# ------------------------------------------------------------- text / fonts
def game(p):
    return int(p.get('game') or 1)


def m_defaults(p):
    s = studio()
    output = p.get('output') or str(STUDIO_DIR / 'Uncharted-Output')
    game_dir = s.DEFAULT_WINDOWS_GAME if sys.platform == 'win32' else str(STUDIO_DIR)
    return {'output': output, 'gameDir': game_dir,
            'translations': {str(g): str(s.game_workspace(output, g) / 'translations') for g in s.GAME_LABELS},
            'games': {str(k): v for k, v in s.GAME_LABELS.items()},
            'dictionary': str(STUDIO_DIR / 'TextureDictionaries.csv') if (STUDIO_DIR / 'TextureDictionaries.csv').is_file() else ''}


def m_translations_dir(p):
    return {'path': str(studio().game_workspace(p['output'], game(p)) / 'translations')}


def m_resolve_archive(p):
    s = studio()
    kind = p.get('kind') or 'core.psarc'
    try:
        return {'path': str(s.resolve_game_archive(p['location'], game(p), kind))}
    except Exception as exc:
        base = Path(p['location']).expanduser()
        guess = base / s.game_data_dir(game(p)) / ('build/main/core.psarc' if kind == 'core.psarc' else 'data.psarc')
        return {'path': str(guess), 'error': str(exc)}


def m_scan_psarc(p):
    s = studio()
    paths = s.game_psarc_files(p['location'], game(p))
    if not paths:
        raise ValueError(_('У папці вибраної гри не знайдено .psarc', 'No .psarc files found in the selected game folder'))
    mapping = {}
    for path in paths:
        parts = path.parts
        pos = next((i for i, x in enumerate(parts) if x.casefold() == s.game_data_dir(game(p))), None)
        label = '/'.join(parts[pos + 1:]) if pos is not None else path.name
        if label in mapping:
            label = str(path)
        mapping[label] = str(path)
    return {'archives': mapping}


def m_scan_fonts(p):
    s = studio()
    data = s.resolve_game_archive(p['location'], game(p), 'data.psarc')
    choices = s.font_pairs(data)
    if not choices:
        raise ValueError(_('У data.psarc не знайдено жодної пари FNT + _00.tga', 'No FNT + _00.tga pair found in data.psarc'))
    return {'fonts': list(choices)}


def m_text_files(p):
    """Translation files in the folder and how much of each is translated."""
    s = studio()
    folder = Path(p['folder']).expanduser()
    if not folder.is_dir():
        return {'files': [], 'exists': False}
    files = []
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() not in ('.txt', '.json') or not path.is_file():
            continue
        item = {'name': path.name, 'path': str(path), 'size': path.stat().st_size,
                'mtime': path.stat().st_mtime}
        try:
            doc = s.read_translation_document(path)
            entries = doc.get('entries') or []
            item['entries'] = len(entries)
            item['translated'] = sum(1 for r in entries if (r.get('uk') or '').strip())
            item['source'] = doc.get('source_file', '')
        except Exception as exc:
            item['error'] = str(exc).split('\n')[0][:200]
        files.append(item)
    return {'files': files, 'exists': True}


def j_text_export(p, job):
    s = studio()
    core = s.resolve_game_archive(p['location'], game(p), 'core.psarc')
    return s.export_translations(core, p['folder'], str(p.get('lang') or '7'))


def j_text_build(p, job):
    s = studio()
    core = s.resolve_game_archive(p['location'], game(p), 'core.psarc')
    workspace = s.game_workspace(p['output'], game(p))
    destination = core.parent if p.get('install') else None
    result = s.build_translations(core, p['folder'], workspace, str(p.get('lang') or '7'), bool(p.get('strict')),
                                  install_to=destination, latin_lookalikes=bool(p.get('lookalikes', True)))
    result['game'] = game(p)
    return result


def j_font_build(p, job):
    s = studio()
    result = s.build_game_font(p['location'], game(p), p['source'], p['output'], p.get('translations'),
                               str(p.get('lang') or '7'), p.get('mode') or 'ttf', int(p.get('size') or 34),
                               bool(p.get('fit', True)), p.get('pak') or None, p.get('fontName') or 'main',
                               bool(p.get('install')))
    if result.get('preview'):
        try:
            result['preview_image'] = file_data_url(result['preview'])
        except Exception as exc:
            print(_('Прев’ю: ', 'Preview: ') + str(exc))
    return result


# ----------------------------------------------------------------- archives
def j_archive_list(p, job):
    s = studio()
    return s.asset_workflow(s.verify_psarc_game(p['path'], game(p)), None, None, 'list')


def j_archive_run(p, job):
    s = studio()
    out = s.game_workspace(p['output'], game(p))
    mode = 'extract' if p.get('mode') == 'extract' else 'repack'
    return s.asset_workflow(s.verify_psarc_game(p['path'], game(p)), p.get('folder') or None, out, mode,
                            textures_only=bool(p.get('texturesOnly')))


def j_archive_extract_all(p, job):
    s = studio()
    return s.extract_assets_psarc(s.verify_psarc_game(p['path'], game(p)), s.game_workspace(p['output'], game(p)), False, None)


def j_archive_extract_one(p, job):
    s = studio()
    return s.extract_assets_psarc(s.verify_psarc_game(p['path'], game(p)), s.game_workspace(p['output'], game(p)), False, p['name'])


# ------------------------------------------------------------ Golden Abyss
class GA:
    mods = None
    error = None

    @classmethod
    def folder(cls):
        return STUDIO_DIR / 'games' / 'golden_abyss' if STUDIO_DIR else None

    @classmethod
    def load(cls):
        if cls.mods is not None:
            return cls.mods
        folder = cls.folder()
        if folder is None or not folder.is_dir():
            raise FileNotFoundError(_('Немає папки games/golden_abyss поруч зі Studio: ', 'No games/golden_abyss folder next to Studio: ') + str(folder))
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
        mods = {
            'lab': importlib.import_module('nativ_font_lab'),
            'prior': importlib.import_module('NATIV_INSTALL_UA_v25'),
            'hg2': importlib.import_module('core.hg2_core'),
            'font_core': importlib.import_module('core.font_core'),
            'payload': importlib.import_module('live_payload'),
        }
        try:
            mods['delta'] = importlib.import_module('ga_nativ_delta')
        except Exception:
            mods['delta'] = None
        live = importlib.import_module('NATIV_INSTALL_UA_LIVE')
        mods['install_live'], mods['restore_live'] = live.install_live, live.restore_live
        cls.mods = mods
        return mods


def ga_candidates(found):
    """Nativ makes recomp/fs/app0 a junction to decrypted/<title>/app0, so one gamedata.bin is found twice:
    keep each real file once; if there really are separate copies, the game reads recomp/fs/app0 (runtime io.c)."""
    real = []
    for x in found:
        r = os.path.realpath(str(x))
        if r.casefold() not in [y.casefold() for y in real]:
            real.append(r)
    runtime = [x for x in real if 'recomp/fs/app0/' in x.replace('\\', '/').casefold()]
    return runtime or real


def ga_info_dict(info):
    keys = ('records', 'translatable', 'translated', 'bsp_count', 'bsp_complete', 'bsp_total', 'new', 'edited', 'sha256')
    return {k: info.get(k) for k in keys if k in info}


def m_ga_defaults(p):
    m = GA.load()
    values = dict(m['lab'].app_defaults())
    if p.get('output'):
        values['output'] = str(Path(p['output']) / 'golden_abyss')
    values['txt'] = str(GA.folder() / 'all_text.txt')
    values['bold'] = str(m['font_core'].BOLD_STROKE_PX)
    found = ga_candidates(m['prior'].find_candidates())
    values['target'] = found[0] if len(found) == 1 else ''
    return {'values': values, 'candidates': found,
            'library': str(m['prior'].library_root()), 'release': m['delta'] is not None}


def ga_need_payload():
    """The original-text payload is extracted from the player's own game and is not distributed."""
    payload = GA.folder() / 'payload'
    missing = [n for n in ('all_text.txt', 'all_text_sources.json', 'all_text_index.tsv') if not (payload / n).is_file()]
    if missing:
        raise FileNotFoundError(_('Немає вихідного тексту гри (payload): ', 'The original game text (payload) is missing: ')
                                + ', '.join(missing) + _(f'\nПоклади ці файли в {payload}', f'\nPut these files into {payload}'))


def m_ga_analyze(p):
    m = GA.load()
    ga_need_payload()
    return ga_info_dict(m['payload'].analyze_txt(p['txt']))


def m_ga_find(p):
    m = GA.load()
    return {'candidates': ga_candidates(m['prior'].find_candidates()), 'library': str(m['prior'].library_root())}


def j_ga(p, job):
    """Same steps as the Golden Abyss panel's worker in NATIV_INSTALL_UA_LIVE.py."""
    m = GA.load()
    mode = p['mode']
    values = p.get('values') or {}
    target = (p.get('target') or '').strip()
    try:
        m['font_core'].BOLD_STROKE_PX = max(0.0, min(2.0, float(str(values.get('bold', '0.25')).replace(',', '.'))))
    except ValueError:
        pass
    if mode == 'restore':
        return {'message': m['restore_live'](target), 'output': str(Path(target).parent)}
    ga_need_payload()
    if mode == 'check':
        info = m['payload'].analyze_txt(values['txt'])
        return {'message': _(f'TXT ПРИЙНЯТО: {info["records"]} записів, {info["translated"]} перекладених, '
                             f'{info["bsp_count"]} BSP. Нових проти v25: {info["new"]}; змінено попередніх: {info["edited"]}.\n'
                             f'SHA256: {info["sha256"]}\nСтруктура PASS; у грі НЕ перевірено.',
                             f'TXT ACCEPTED: {info["records"]} records, {info["translated"]} translated, '
                             f'{info["bsp_count"]} BSP. New since v25: {info["new"]}; earlier lines changed: {info["edited"]}.\n'
                             f'SHA256: {info["sha256"]}\nStructure PASS; NOT tested in game.'),
                'output': str(Path(values['txt']).parent), 'ga': ga_info_dict(info)}
    with m['payload'].ActivePayload(values['txt']) as info:
        print(_('Етап 1/2: збірка шрифтів, BSP та патча…', 'Step 1/2: building fonts, BSP and the patch…'))
        built = m['lab'].perform('full', *(values[k] for k in ('font_dir', 'game_root', 'ttf', 'output')))
        report, dest = built['report'], Path(built['destination'])
        if mode == 'build':
            archive = report.get('archive', {})
            m['payload'].remember_successful_txt(values['txt'])
            return {'message': (_(f'Збірку виконано: {info["translated"]} UA у {info["bsp_count"]} BSP.\n',
                                  f'Build finished: {info["translated"]} UA lines in {info["bsp_count"]} BSP.\n')
                                + f'PATCH_FILES: {dest / "PATCH_FILES"}\n'
                                'HG2: ' + str(archive.get('output', archive.get('error', archive.get('reason', _('не створено', 'not created')))))),
                    'output': str(dest), 'ga': ga_info_dict(info)}
        if mode == 'release':
            delta = m['delta']
            if delta is None:
                raise FileNotFoundError(_('Для релізу потрібен ga_nativ_delta.py у games/golden_abyss (є в оновленні Studio).',
                                          'A release needs ga_nativ_delta.py in games/golden_abyss (included in the Studio update).'))
            print(_('Створення релізу: чистий HG2 → локалізований HG2 → патч-різниця → перевірка…',
                    'Creating the release: clean HG2 → localized HG2 → binary delta → verification…'))
            if not target:
                found = ga_candidates(m['prior'].find_candidates())
                if not found:
                    raise ValueError(_('Для релізу потрібен оригінальний gamedata.bin з Nativ: вкажи його в «Додаткових налаштуваннях».',
                                       'A release needs the original gamedata.bin from Nativ: set it in “Advanced settings”.'))
                target = found[0]
            # NATIV_INSTALL_UA_v25 works with Path objects (target.with_name(...)).
            pristine, checks = m['prior'].choose_clean_archive(Path(target).expanduser().resolve(), values['font_dir'], values['game_root'])
            with tempfile.TemporaryDirectory(prefix='ga_nativ_release_build_') as tmp:
                patched = Path(tmp) / 'gamedata.bin'
                m['hg2'].repack(pristine, dest / 'PATCH_FILES', patched, permit_growth=True)
                verified = m['prior']._verify_replacements(patched, dest / 'PATCH_FILES')
                release = delta.create_release_package(
                    pristine, patched, dest / 'RELEASE', version='TXT_' + info['sha256'][:12],
                    metadata={'text_sha256': info['sha256'], 'translated': info['translated'],
                              'bsp_count': info['bsp_count'], 'verified_replacements': verified})
            m['payload'].remember_successful_txt(values['txt'])
            size = release["release_bytes"] / 2 ** 20
            return {'message': _('Реліз для гравців готовий:\n' + release['archive'] + '\n'
                                 f'Розмір ZIP: {size:.1f} МіБ · інсталятор: {release.get("installer", "—")}\n'
                                 'Відновлення та CRC: PASS. Перевір установлення в Nativ.',
                                 'The player release is ready:\n' + release['archive'] + '\n'
                                 f'ZIP size: {size:.1f} MiB · installer: {release.get("installer", "—")}\n'
                                 'Restore and CRC: PASS. Check the installation in Nativ.'),
                    'output': str(Path(release['archive']).parent), 'ga': ga_info_dict(info), 'release': release}
        print(_('Етап 2/2: встановлення в Nativ (резервна копія + перевірка)…', 'Step 2/2: installing into Nativ (backup + verification)…'))
        installed = m['install_live'](target, dest / 'PATCH_FILES', dest, values['font_dir'], values['game_root'], info)
        m['payload'].remember_successful_txt(values['txt'])
        return {'message': _(f'Встановлено {info["translated"]} перекладених рядків у Nativ.\n'
                             'Резервна копія: ' + installed['entry']['previous_backup'] + '\n'
                             'Встановлено: ' + str(target) + '\nПеревірка в самій грі ще потрібна.',
                             f'Installed {info["translated"]} translated lines into Nativ.\n'
                             'Backup: ' + installed['entry']['previous_backup'] + '\n'
                             'Installed to: ' + str(target) + '\nIt still needs checking in the game itself.'),
                'output': str(Path(target).parent), 'ga': ga_info_dict(info)}


# -------------------------------------------------------------------- info
def m_info(p):
    texconv = False
    if STUDIO_DIR:
        texconv = any((STUDIO_DIR / n).is_file() for n in ('texconv.exe', 'texconv'))
    ga_dir = GA.folder()
    return {
        'python': sys.version.split()[0], 'executable': sys.executable, 'platform': sys.platform,
        'studioDir': str(STUDIO_DIR or ''), 'studioMain': str(STUDIO_MAIN or ''),
        'loaded': S is not None, 'error': LOAD_ERROR,
        'deps': {'Pillow': has_module('PIL'), 'fontTools': has_module('fontTools'),
                 'uharfbuzz': has_module('uharfbuzz'), 'texconv': texconv},
        'ga': bool(ga_dir and ga_dir.is_dir()),
        'gaRelease': bool(ga_dir and (ga_dir / 'ga_nativ_delta.py').is_file()),
    }


METHODS = {
    'info': m_info, 'defaults': m_defaults, 'translationsDir': m_translations_dir,
    'resolveArchive': m_resolve_archive, 'scanPsarc': m_scan_psarc, 'scanFonts': m_scan_fonts,
    'textFiles': m_text_files,
    'tstrm.add': m_tstrm_add, 'tstrm.addFolder': m_tstrm_add_folder, 'tstrm.remove': m_tstrm_remove,
    'tstrm.clear': m_tstrm_clear, 'tstrm.catalog': m_tstrm_catalog, 'tstrm.states': m_tstrm_states,
    'tstrm.preview': m_tstrm_preview, 'tstrm.probe': m_tstrm_probe, 'tstrm.saveManifest': m_tstrm_save_manifest,
    'tstrm.modified': m_tstrm_modified, 'tstrm.collect': m_tstrm_collect, 'tstrm.originalFor': m_tstrm_original_for,
    'pak.preview': m_pak_preview,
    'ga.defaults': m_ga_defaults, 'ga.analyze': m_ga_analyze, 'ga.find': m_ga_find,
}

JOBS = {
    'text.export': j_text_export, 'text.build': j_text_build, 'font.build': j_font_build,
    'archive.list': j_archive_list, 'archive.run': j_archive_run,
    'archive.extractAll': j_archive_extract_all, 'archive.extractOne': j_archive_extract_one,
    'pak.inspect': j_pak_inspect, 'pak.exportAll': j_pak_export_all, 'pak.exportOne': j_pak_export_one,
    'tstrm.index': j_tstrm_index, 'tstrm.extract': j_tstrm_extract, 'tstrm.inject': j_tstrm_inject,
    'tstrm.verify': j_tstrm_verify, 'tstrm.diagnostic': j_tstrm_diagnostic,
    'ga': j_ga,
}


def run_job(job):
    params = job.params
    send({'event': 'job', 'job': job.id, 'state': 'start', 'kind': job.kind})
    try:
        result = JOBS[job.kind](params, job)
        sys.stdout.flush()
        send({'event': 'job', 'job': job.id, 'state': 'done', 'kind': job.kind, 'result': clean_result(result)})
    except BaseException as exc:
        sys.stdout.flush()
        send({'event': 'job', 'job': job.id, 'state': 'error', 'kind': job.kind,
              'error': str(exc) or exc.__class__.__name__, 'trace': traceback.format_exc()})
    finally:
        with Job.lock:
            Job.current = None


def handle(message):
    rid = message.get('id')
    method = message.get('method')
    params = message.get('params') or {}
    try:
        if method == 'job.start':
            kind = params.get('kind')
            if kind not in JOBS:
                raise ValueError(_('Невідома операція: ', 'Unknown operation: ') + str(kind))
            with Job.lock:
                if Job.current is not None:
                    raise RuntimeError(_('Уже триває інша операція. Дочекайся її завершення.', 'Another operation is already running. Wait for it to finish.'))
                job = Job(rid, kind)
                job.params = params.get('params') or {}
                Job.current = job
            threading.Thread(target=run_job, args=(job,), daemon=True).start()
            send({'id': rid, 'ok': True, 'result': {'job': job.id}})
            return
        if method == 'job.cancel':
            with Job.lock:
                if Job.current is not None:
                    Job.current.cancel.set()
            send({'id': rid, 'ok': True, 'result': True})
            return
        if method not in METHODS:
            raise ValueError(_('Невідомий метод: ', 'Unknown method: ') + str(method))
        result = METHODS[method](params)
        sys.stdout.flush()
        send({'id': rid, 'ok': True, 'result': clean_result(result)})
    except BaseException as exc:
        sys.stdout.flush()
        send({'id': rid, 'ok': False, 'error': str(exc) or exc.__class__.__name__, 'trace': traceback.format_exc()})


def main():
    setup_channel()
    parser = argparse.ArgumentParser()
    parser.add_argument('--studio', required=True)
    parser.add_argument('--lang', default='uk')
    args = parser.parse_args()
    global LANG
    LANG = 'en' if args.lang == 'en' else 'uk'
    load_studio(args.studio)
    send({'event': 'ready', 'info': m_info({})})
    stdin = io.TextIOWrapper(sys.stdin.buffer, encoding='utf-8')
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        # Previews and catalog loads may take a moment: never block the reader.
        threading.Thread(target=handle, args=(message,), daemon=True).start()


if __name__ == '__main__':
    import multiprocessing
    multiprocessing.freeze_support()
    main()
