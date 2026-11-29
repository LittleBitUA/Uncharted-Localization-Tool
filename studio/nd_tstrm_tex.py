#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nd_tstrm_tex.py — текстури Uncharted: The Nathan Drake Collection (PS4), файли *-tstrm.pak.

Формат (визначено емпірично на chunk-2-tstrm.pak):
  * заголовок PAK 0x00010A79, одна сторінка з об'єктами VRAM_DESC (по одному на текстуру);
  * у кожному VRAM_DESC: зміщення й розмір блоку в потоці, DXGI-формат (71=BC1, 72=BC1 sRGB,
    80=BC4, 83=BC5, 28/29=RGBA8), кількість мипів, ширина, висота, шлях до .ndb;
  * дані потоку йдуть одразу після сторінки; кожен мип зберігається у PS4-тайлінгу
    Thin_1D: мікроплитки 8×8 блоків у порядку Morton, крок (pitch) і висота мипа
    округлені вгору до 8 блоків.

Команди:
  list       <pak> [--filter РЯДОК]
  extract    <pak> [-o ТЕКА] [--filter РЯДОК] [--no-png] [--no-dds] [--no-flip]
  inject     <pak> <png|dds> [...] [-o НОВИЙ.pak | --inplace] [--id ID] [--no-flip] [--fast] [--resize]
  inject-dir <pak> <тека> [-o НОВИЙ.pak | --inplace] [--no-flip] [--fast] [--resize]
  verify     <pak> [--original ОРИГІНАЛ.pak]

PNG експортуються/імпортуються з вертикальним переворотом (у PAK дані лежать як у TGA, знизу-вгору),
тому текст у PNG читається нормально. DDS зберігаються як у PAK, без перевороту.
Ідентифікатор текстури — 16 шістнадцяткових символів з назви .ndb (наприклад 36A78DDE44086453);
під час inject він береться з імені файлу зображення (як його створює extract) або з --id.
Потрібен лише Pillow (pip install Pillow). Кодування BCn іде паралельно на всіх ядрах;
за наявності texconv.exe (DirectXTex) поруч зі скриптом або в PATH використовується він.
"""
from __future__ import annotations
import argparse, atexit, io, json, multiprocessing, os, re, shutil, struct, subprocess, sys, tempfile, time
from pathlib import Path

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    print('Потрібен Pillow: pip install Pillow', file=sys.stderr); sys.exit(2)

PAK_MAGIC = 0x00010A79
MARKER = 0x12345
ID_RE = re.compile(r'([0-9A-Fa-f]{16})')
STREAM_ALIGN = 0x8000          # оригінальний потік кратний 32 КіБ

# DXGI_FORMAT -> (клас, байт на блок/піксель, розмір блоку в пікселях, sRGB, fourcc для DDS)
FORMATS = {
    71: ('BC1', 8, 4, False, b'DXT1'),
    72: ('BC1', 8, 4, True,  b'DXT1'),
    74: ('BC2', 16, 4, False, b'DXT3'),
    75: ('BC2', 16, 4, True,  b'DXT3'),
    77: ('BC3', 16, 4, False, b'DXT5'),
    78: ('BC3', 16, 4, True,  b'DXT5'),
    80: ('BC4', 8, 4, False, b'ATI1'),
    83: ('BC5', 16, 4, False, b'ATI2'),
    28: ('RGBA8', 4, 1, False, None),
    29: ('RGBA8', 4, 1, True,  None),
}
DXGI_NAMES = {71: 'BC1_UNORM', 72: 'BC1_UNORM_SRGB', 74: 'BC2_UNORM', 75: 'BC2_UNORM_SRGB', 77: 'BC3_UNORM',
              78: 'BC3_UNORM_SRGB', 80: 'BC4_UNORM', 83: 'BC5_UNORM', 28: 'R8G8B8A8_UNORM', 29: 'R8G8B8A8_UNORM_SRGB'}
FOURCC_TO_CLASS = {b'DXT1': 'BC1', b'DXT3': 'BC2', b'DXT5': 'BC3', b'ATI1': 'BC4', b'BC4U': 'BC4',
                   b'ATI2': 'BC5', b'BC5U': 'BC5'}
DXGI_TO_CLASS = {k: v[0] for k, v in FORMATS.items()}
DXGI_TO_CLASS.update({70: 'BC1', 73: 'BC2', 76: 'BC3', 79: 'BC4', 82: 'BC5', 27: 'RGBA8'})
IMAGE_SUFFIXES = ('.png', '.dds', '.tga', '.bmp', '.jpg', '.jpeg')
TEXT_ASSET_TERMS = ('sign', 'text', 'letter', 'poster', 'plaque', 'notice', 'label', 'decal', 'writing',
                    'inscription', 'graffiti', 'billboard', 'banner', 'panel', 'print', 'font', 'glyph',
                    'title', 'logo', 'intro', 'splash', 'menu', 'subtitle', 'typography', 'card', 'sticker',
                    'advert', 'warning', 'map', 'book', 'paper', 'newspaper', 'journal', 'note')
READY_DIR = 'PS4_TSTRM_READY'
MOD_DIR = 'PS4_TSTRM_MOD'


def fmt_name(code):
    f = FORMATS.get(code)
    return (f[0] + ('_SRGB' if f[3] else '')) if f else f'DXGI_{code}'


# ----------------------------------------------------------------------------- PAK
class TexRec:
    __slots__ = ('name', 'ident', 'src', 'off', 'size', 'fmt', 'mips', 'w', 'h', 'rec_off', 'hash')

    def copy(self):
        n = TexRec()
        for k in TexRec.__slots__:
            setattr(n, k, getattr(self, k))
        return n

    def __repr__(self):
        return f'{self.ident} {self.src} {self.w}x{self.h} mips={self.mips} fmt={fmt_name(self.fmt)}'


class Pak:
    def __init__(self, path):
        self.path = Path(path)
        self.size = self.path.stat().st_size
        with self.path.open('rb') as f:
            head = f.read(0x40)
            if len(head) < 0x40 or struct.unpack_from('<I', head)[0] != PAK_MAGIC:
                raise ValueError(f'{self.path.name}: не PS4 TSTRM PAK (магія 0x00010A79 не знайдена)')
            self.data_size = struct.unpack_from('<I', head, 0x20)[0]
            self.page = struct.unpack_from('<I', head, 0x2c)[0]
            self.page_size = struct.unpack_from('<I', head, 0x30)[0]
            f.seek(0)
            self.header = f.read(self.page + self.page_size)
        self.data_base = self.page + self.page_size
        if self.data_base + self.data_size != self.size:
            raise ValueError(f'{self.path.name}: розмір потоку не збігається '
                             f'(очікувано {self.data_base + self.data_size}, файл {self.size})')
        self.textures = self._parse()
        self._by_id = {t.ident: t for t in self.textures}

    def _u32(self, o): return struct.unpack_from('<I', self.header, o)[0]
    def _u64(self, o): return struct.unpack_from('<Q', self.header, o)[0]

    def _cstr(self, o):
        e = self.header.index(b'\0', o)
        return self.header[o:e].decode('utf-8', 'replace')

    def _parse(self):
        page = self.page
        recs = []
        o = page + 0x14
        while o + 16 <= page + self.page_size:
            name_ptr, obj_off, marker = struct.unpack_from('<QII', self.header, o)
            if marker != MARKER:
                break
            o += 16
            r = page + obj_off
            if r + 0x60 > len(self.header):
                continue
            type_ptr = self._u64(r + 8)
            if type_ptr == 0 or page + type_ptr >= len(self.header):
                continue
            if self._cstr(page + type_ptr) != 'VRAM_DESC':
                continue
            t = TexRec()
            t.rec_off = r
            t.off = self._u64(r + 0x28)
            t.size = self._u32(r + 0x30)
            t.hash = self._u32(r + 0x34)
            t.fmt = self._u32(r + 0x3c)
            t.mips = self._u32(r + 0x44)
            t.w = self._u32(r + 0x48)
            t.h = self._u32(r + 0x4c)
            t.name = self._cstr(page + self._u64(r + 0x58))
            m = re.search(r'texture2/(.+)/([0-9A-Fa-f]{16})\.ndb$', t.name)
            if m:
                t.src, t.ident = m.group(1), m.group(2).upper()
            else:
                t.src, t.ident = t.name, f'{t.hash:08X}{t.rec_off:08X}'
            if t.fmt not in FORMATS:
                print(f'[!] {t.ident}: невідомий формат DXGI {t.fmt}, пропускаю', file=sys.stderr)
                continue
            recs.append(t)
        if not recs:
            raise ValueError('У сторінці не знайдено жодного VRAM_DESC')
        return recs

    def by_id(self, ident):
        return self._by_id.get(str(ident).upper())

    def read(self, t: TexRec, offset=0, length=None) -> bytes:
        with self.path.open('rb') as f:
            f.seek(self.data_base + t.off + offset)
            return f.read(t.size - offset if length is None else length)

    def rebuild(self, target, replacements: dict, progress=None):
        """Перебудувати PAK: replacements = {ident: (TexRec з новими розмірами, bytes тайлованих даних)}.
        Записи VRAM_DESC (offset/size/w/h/mips) і розмір потоку в заголовку оновлюються; порядок даних зберігається.
        Потрібно лише коли змінюється розмір текстури; при тому ж розмірі дані пишуться на місце."""
        target = Path(target)
        hdr = bytearray(self.header)
        order = sorted(self.textures, key=lambda t: t.off)
        tmp = target.with_name(target.name + '.part')
        with self.path.open('rb') as src, tmp.open('wb') as dst:
            dst.write(hdr)                       # заголовок перепишемо наприкінці
            pos = 0
            for i, t in enumerate(order):
                if t.ident in replacements:
                    nt, blob = replacements[t.ident]
                    if len(blob) != nt.size:
                        raise RuntimeError(f'{t.ident}: {len(blob)} байт != алокації {nt.size}')
                    dst.write(blob)
                    struct.pack_into('<I', hdr, t.rec_off + 0x30, nt.size)
                    struct.pack_into('<I', hdr, t.rec_off + 0x44, nt.mips)
                    struct.pack_into('<I', hdr, t.rec_off + 0x48, nt.w)
                    struct.pack_into('<I', hdr, t.rec_off + 0x4c, nt.h)
                    size = nt.size
                else:
                    src.seek(self.data_base + t.off)
                    remaining = t.size
                    while remaining:
                        chunk = src.read(min(remaining, 8 << 20))
                        if not chunk:
                            raise IOError('PAK обірваний')
                        dst.write(chunk); remaining -= len(chunk)
                    size = t.size
                struct.pack_into('<Q', hdr, t.rec_off + 0x28, pos)
                pos += size
                if progress:
                    progress(i + 1, len(order), t.ident)
            pad = (-pos) % STREAM_ALIGN
            dst.write(b'\0' * pad); pos += pad
            struct.pack_into('<I', hdr, 0x20, pos)
            dst.seek(0); dst.write(hdr)
        if target.exists():
            target.unlink()
        tmp.rename(target)
        return target


# ----------------------------------------------------------------------------- тайлінг
def _morton8():
    tbl = []
    for y in range(8):
        for x in range(8):
            m = 0
            for b in range(3):
                m |= ((x >> b) & 1) << (2 * b)
                m |= ((y >> b) & 1) << (2 * b + 1)
            tbl.append(m)
    return tbl  # index: y*8+x -> morton index


MORTON8 = _morton8()


def mip_dims(w, h, blk, level):
    mw, mh = max(1, w >> level), max(1, h >> level)
    bw, bh = (mw + blk - 1) // blk, (mh + blk - 1) // blk      # блоки у мипі
    pw, ph = (bw + 7) // 8 * 8, (bh + 7) // 8 * 8                # з вирівнюванням до мікроплитки
    return mw, mh, bw, bh, pw, ph


def chain_layout(t: TexRec):
    """[(offset_in_alloc, mw, mh, bw, bh, pw, ph)] для кожного мипа, і сумарний розмір."""
    _, eb, blk, _, _ = FORMATS[t.fmt]
    out, off = [], 0
    for lvl in range(t.mips):
        mw, mh, bw, bh, pw, ph = mip_dims(t.w, t.h, blk, lvl)
        out.append((off, mw, mh, bw, bh, pw, ph))
        off += pw * ph * eb
    return out, off


def untile_mip(data, bw, bh, pw, ph, eb):
    """Thin_1D → лінійні блоки (bw*bh*eb байт)."""
    out = bytearray(bw * bh * eb)
    tiles_per_row = pw >> 3
    mv = memoryview(data)
    for y in range(bh):
        ty, iy = y >> 3, (y & 7) << 3
        row_base = ty * tiles_per_row
        dst = y * bw * eb
        for x in range(bw):
            src = ((row_base + (x >> 3)) * 64 + MORTON8[iy | (x & 7)]) * eb
            out[dst:dst + eb] = mv[src:src + eb]
            dst += eb
    return bytes(out)


def tile_mip(linear, bw, bh, pw, ph, eb):
    """лінійні блоки → Thin_1D (pw*ph*eb байт, доповнення нулями)."""
    out = bytearray(pw * ph * eb)
    tiles_per_row = pw >> 3
    mv = memoryview(linear)
    for y in range(bh):
        ty, iy = y >> 3, (y & 7) << 3
        row_base = ty * tiles_per_row
        src = y * bw * eb
        for x in range(bw):
            dst = ((row_base + (x >> 3)) * 64 + MORTON8[iy | (x & 7)]) * eb
            out[dst:dst + eb] = mv[src:src + eb]
            src += eb
    return bytes(out)


# ----------------------------------------------------------------------------- DDS
def dds_bytes(t: TexRec, mips_linear, dx10=False):
    name, eb, blk, srgb, fourcc = FORMATS[t.fmt]
    flags = 0x1 | 0x2 | 0x4 | 0x1000 | 0x20000 | 0x80000
    caps = 0x1000 | 0x8 | 0x400000
    hdr = bytearray(b'DDS ')
    hdr += struct.pack('<7I', 124, flags, t.h, t.w, len(mips_linear[0]), 0, len(mips_linear))
    hdr += b'\0' * 44
    if name == 'RGBA8':
        hdr += struct.pack('<II4s5I', 32, 0x41, b'', 32, 0xff, 0xff00, 0xff0000, 0xff000000)
    elif dx10:
        hdr += struct.pack('<II4s5I', 32, 0x4, b'DX10', 0, 0, 0, 0, 0)
    else:
        hdr += struct.pack('<II4s5I', 32, 0x4, fourcc, 0, 0, 0, 0, 0)
    hdr += struct.pack('<5I', caps, 0, 0, 0, 0)
    if dx10 and name != 'RGBA8':
        hdr += struct.pack('<5I', t.fmt, 3, 0, 1, 0)
    return bytes(hdr) + b''.join(mips_linear)


def parse_dds(buf):
    if buf[:4] != b'DDS ' or len(buf) < 128:
        raise ValueError('не DDS')
    h, w, _, _, mips = struct.unpack_from('<5I', buf, 12)
    pf_flags, fourcc = struct.unpack_from('<I4s', buf, 80)
    pos = 128
    if fourcc == b'DX10':
        dxgi = struct.unpack_from('<I', buf, 128)[0]
        cls = DXGI_TO_CLASS.get(dxgi)
        pos = 148
    elif pf_flags & 0x4:
        cls = FOURCC_TO_CLASS.get(fourcc)
    else:
        bitcount = struct.unpack_from('<I', buf, 88)[0]
        cls = 'RGBA8' if bitcount == 32 else None
    if cls is None:
        raise ValueError(f'непідтримуваний формат DDS (fourcc {fourcc!r})')
    return cls, w, h, max(1, mips), buf[pos:]


def decode_linear(fmt, w, h, linear) -> Image.Image:
    """Лінійні блоки одного мипа → зображення (C-декодер BCn із Pillow)."""
    name, eb, blk, srgb, fourcc = FORMATS[fmt]
    if name == 'RGBA8':
        return Image.frombytes('RGBA', (w, h), linear)
    fake = TexRec()
    fake.w, fake.h, fake.mips, fake.fmt = w, h, 1, fmt
    img = Image.open(io.BytesIO(dds_bytes(fake, [linear])))
    img.load()
    if name == 'BC4':
        img = img.convert('L')
    elif name == 'BC5':
        r, g = img.split()[:2]
        img = Image.merge('RGB', (r, g, Image.new('L', img.size, 255)))
    else:
        img = img.convert('RGBA')
    return img


def decode_to_image(t: TexRec, mip0_linear) -> Image.Image:
    return decode_linear(t.fmt, t.w, t.h, mip0_linear)


# ----------------------------------------------------------------------------- кодування BCn
def _c565(r, g, b):
    return ((r * 31 + 127) // 255 << 11) | ((g * 63 + 127) // 255 << 5) | (b * 31 + 127) // 255


def _from565(v):
    r = (v >> 11) & 31; g = (v >> 5) & 63; b = v & 31
    return ((r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2))


def _axis(colors):
    n = len(colors)
    mr = sum(c[0] for c in colors) / n; mg = sum(c[1] for c in colors) / n; mb = sum(c[2] for c in colors) / n
    crr = crg = crb = cgg = cgb = cbb = 0.0
    for r, g, b in colors:
        dr, dg, db = r - mr, g - mg, b - mb
        crr += dr * dr; crg += dr * dg; crb += dr * db; cgg += dg * dg; cgb += dg * db; cbb += db * db
    vx, vy, vz = 1.0, 1.0, 1.0
    for _ in range(6):
        nx = crr * vx + crg * vy + crb * vz
        ny = crg * vx + cgg * vy + cgb * vz
        nz = crb * vx + cgb * vy + cbb * vz
        ln = (nx * nx + ny * ny + nz * nz) ** 0.5
        if ln < 1e-9:
            break
        vx, vy, vz = nx / ln, ny / ln, nz / ln
    return (mr, mg, mb), (vx, vy, vz)


def _clamp8(v):
    return 0 if v < 0 else 255 if v > 255 else int(v + 0.5)


def _palette(q0, q1, ncol):
    p0, p1 = _from565(q0), _from565(q1)
    if ncol == 4:
        return [p0, p1, ((2 * p0[0] + p1[0]) // 3, (2 * p0[1] + p1[1]) // 3, (2 * p0[2] + p1[2]) // 3),
                ((p0[0] + 2 * p1[0]) // 3, (p0[1] + 2 * p1[1]) // 3, (p0[2] + 2 * p1[2]) // 3)]
    return [p0, p1, ((p0[0] + p1[0]) // 2, (p0[1] + p1[1]) // 2, (p0[2] + p1[2]) // 2)]


def _assign(colors, pal):
    idx = []
    for r, g, b in colors:
        best, bi = 1 << 30, 0
        for i, (pr, pg, pb) in enumerate(pal):
            d = (r - pr) * (r - pr) + (g - pg) * (g - pg) + (b - pb) * (b - pb)
            if d < best:
                best, bi = d, i
                if d == 0:
                    break
        idx.append(bi)
    return idx


_W4 = (1.0, 0.0, 2 / 3, 1 / 3)
_W3 = (1.0, 0.0, 0.5)


def encode_bc1_block(px, refine=3):
    """px: 16 кортежів (r,g,b,a). Повертає 8 байтів."""
    alpha_mode = any(p[3] < 128 for p in px)
    opaque = [p for p in px if p[3] >= 128]
    if not opaque:
        return b'\x00\x00\x00\x00\xff\xff\xff\xff'
    colors = [(p[0], p[1], p[2]) for p in opaque]
    first = colors[0]
    if all(c == first for c in colors):          # однотонний блок: без PCA
        q = _c565(*first)
        if alpha_mode:
            bits = 0
            for n, p in enumerate(px):
                if p[3] < 128:
                    bits |= 3 << (2 * n)
            return struct.pack('<HHI', q, q, bits)
        return struct.pack('<HHI', q, q, 0)
    (mr, mg, mb), (ax, ay, az) = _axis(colors)
    ts = [(c[0] - mr) * ax + (c[1] - mg) * ay + (c[2] - mb) * az for c in colors]
    tmin, tmax = min(ts), max(ts)
    c_lo = (_clamp8(mr + ax * tmin), _clamp8(mg + ay * tmin), _clamp8(mb + az * tmin))
    c_hi = (_clamp8(mr + ax * tmax), _clamp8(mg + ay * tmax), _clamp8(mb + az * tmax))
    q0, q1 = _c565(*c_hi), _c565(*c_lo)
    ncol = 3 if alpha_mode else 4
    weights = _W3 if alpha_mode else _W4
    idx = _assign(colors, _palette(q0, q1, ncol))
    for _ in range(refine):
        a2 = b2 = ab = 0.0; ar = ag = abl = br = bg = bb = 0.0
        for c, i in zip(colors, idx):
            wa = weights[i]; wb = 1.0 - wa
            a2 += wa * wa; b2 += wb * wb; ab += wa * wb
            ar += wa * c[0]; ag += wa * c[1]; abl += wa * c[2]
            br += wb * c[0]; bg += wb * c[1]; bb += wb * c[2]
        det = a2 * b2 - ab * ab
        if abs(det) < 1e-6:
            break
        n0 = _c565(_clamp8((ar * b2 - br * ab) / det), _clamp8((ag * b2 - bg * ab) / det), _clamp8((abl * b2 - bb * ab) / det))
        n1 = _c565(_clamp8((br * a2 - ar * ab) / det), _clamp8((bg * a2 - ag * ab) / det), _clamp8((bb * a2 - abl * ab) / det))
        if (n0, n1) == (q0, q1):
            break
        q0, q1 = n0, n1
        idx = _assign(colors, _palette(q0, q1, ncol))
    if ncol == 4:
        if q0 == q1:
            idx = [0] * len(idx)
        elif q0 < q1:
            q0, q1 = q1, q0
            idx = [(1, 0, 3, 2)[i] for i in idx]
    else:
        if q0 > q1:
            q0, q1 = q1, q0
            idx = [(1, 0, 2)[i] for i in idx]
    bits = 0; k = 0
    for n, p in enumerate(px):
        if p[3] < 128:
            v = 3
        else:
            v = idx[k]; k += 1
        bits |= v << (2 * n)
    return struct.pack('<HHI', q0, q1, bits)


def encode_bc4_block(vals):
    """vals: 16 значень 0..255. 8 байтів BC4 (режим 8 рівнів)."""
    lo, hi = min(vals), max(vals)
    if lo == hi:
        return struct.pack('<BB', lo, lo) + b'\0' * 6
    a0, a1 = hi, lo
    pal = [a0, a1] + [((7 - i) * a0 + i * a1) // 7 for i in range(1, 7)]
    bits = 0
    for n, v in enumerate(vals):
        best, bi = 1 << 30, 0
        for i, p in enumerate(pal):
            d = abs(v - p)
            if d < best:
                best, bi = d, i
                if d == 0:
                    break
        bits |= bi << (3 * n)
    return struct.pack('<BB', a0, a1) + bits.to_bytes(6, 'little')


def encode_bc2_alpha(px):
    bits = 0
    for n, p in enumerate(px):
        bits |= ((p[3] * 15 + 127) // 255) << (4 * n)
    return bits.to_bytes(8, 'little')


def _encode_rows(task):
    """Воркер: (cls, refine, raw_bytes, nch, pw_px, rows_blocks) → байти блоків для цих рядків блоків."""
    cls, refine, raw, nch, pw, rows = task
    bw = pw // 4
    out = bytearray()
    stride = pw * nch
    for by in range(rows):
        base = by * 4 * stride
        for bx in range(bw):
            px = []
            for i in range(16):
                o = base + (i >> 2) * stride + (bx * 4 + (i & 3)) * nch
                if nch == 4:
                    px.append((raw[o], raw[o + 1], raw[o + 2], raw[o + 3]))
                elif nch == 3:
                    px.append((raw[o], raw[o + 1], raw[o + 2], 255))
                else:
                    px.append(raw[o])
            if cls == 'BC1':
                out += encode_bc1_block(px, refine)
            elif cls == 'BC2':
                out += encode_bc2_alpha(px) + encode_bc1_block([(p[0], p[1], p[2], 255) for p in px], refine)
            elif cls == 'BC3':
                out += encode_bc4_block([p[3] for p in px]) + encode_bc1_block([(p[0], p[1], p[2], 255) for p in px], refine)
            elif cls == 'BC4':
                out += encode_bc4_block(px)
            elif cls == 'BC5':
                out += encode_bc4_block([p[0] for p in px]) + encode_bc4_block([p[1] for p in px])
    return bytes(out)


_POOL = None
_POOL_SIZE = 0


def worker_count():
    env = os.environ.get('NDTEX_WORKERS')
    if env and env.isdigit():
        return max(1, int(env))
    return max(1, min(8, (os.cpu_count() or 2) - 1))


def _get_pool(n):
    global _POOL, _POOL_SIZE
    if _POOL is not None and _POOL_SIZE == n:
        return _POOL
    close_pool()
    ctx = multiprocessing.get_context('spawn')
    _POOL = ctx.Pool(n); _POOL_SIZE = n
    return _POOL


def close_pool():
    global _POOL
    if _POOL is not None:
        _POOL.close(); _POOL.join(); _POOL = None


atexit.register(close_pool)


def encode_image(img: Image.Image, cls: str, refine=3, workers=None) -> bytes:
    """Кодує одне зображення (один мип) у лінійні блоки класу cls; великі мипи — паралельно."""
    w, h = img.size
    if cls == 'RGBA8':
        return img.convert('RGBA').tobytes()
    bw, bh = (w + 3) // 4, (h + 3) // 4
    pw, ph = bw * 4, bh * 4
    src = img.convert('L' if cls == 'BC4' else 'RGB' if cls == 'BC5' else 'RGBA')
    if (pw, ph) != (w, h):   # доповнити до кратного 4 повторенням краю
        canvas = Image.new(src.mode, (pw, ph))
        canvas.paste(src, (0, 0))
        for x in range(w, pw):
            canvas.paste(src.crop((w - 1, 0, w, h)), (x, 0))
        for y in range(h, ph):
            canvas.paste(canvas.crop((0, h - 1, pw, h)), (0, y))
        src = canvas
    nch = len(src.mode)
    raw = src.tobytes()
    stride = pw * nch
    n = workers if workers else worker_count()
    if n <= 1 or bw * bh < 4096:
        return _encode_rows((cls, refine, raw, nch, pw, bh))
    chunk = max(4, (bh + n * 3 - 1) // (n * 3))        # ~3 завдання на воркер
    tasks = []
    for by in range(0, bh, chunk):
        rows = min(chunk, bh - by)
        tasks.append((cls, refine, raw[by * 4 * stride:(by + rows) * 4 * stride], nch, pw, rows))
    try:
        parts = _get_pool(n).map(_encode_rows, tasks)
    except Exception as e:                             # нема права на процеси тощо → послідовно
        print(f'    [i] паралельне кодування недоступне ({e}), кодую в одному процесі')
        parts = [_encode_rows(t) for t in tasks]
    return b''.join(parts)


# ----------------------------------------------------------------------------- texconv
_TEXCONV = None


def find_texconv():
    """texconv.exe (DirectXTex) поруч зі скриптом або в PATH: якісніше й швидше кодування BCn на Windows."""
    global _TEXCONV
    if _TEXCONV is None:
        here = Path(__file__).resolve().parent
        cands = [here / 'texconv.exe', here / 'texconv', here / 'tools' / 'texconv.exe']
        found = next((str(c) for c in cands if c.is_file()), None) or shutil.which('texconv')
        _TEXCONV = found or ''
    return _TEXCONV or None


def encode_with_texconv(img: Image.Image, t: TexRec):
    """PNG → повний ланцюжок мипів через texconv. Повертає список лінійних мипів або None."""
    exe = find_texconv()
    if not exe or t.fmt not in DXGI_NAMES:
        return None
    cls, eb, blk, srgb, fourcc = FORMATS[t.fmt]
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / 'in.png'
        img.save(src)
        cmd = [exe, '-nologo', '-y', '-dx10', '-ft', 'dds', '-f', DXGI_NAMES[t.fmt], '-m', str(t.mips),
               '-w', str(t.w), '-h', str(t.h), '-o', td]
        if srgb:
            cmd += ['-srgb']
        cmd.append(str(src))
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        except Exception as e:
            print(f'    [i] texconv не запустився ({e}), кодую вбудованим кодером')
            return None
        out = Path(td) / 'in.dds'
        if r.returncode != 0 or not out.is_file():
            print(f'    [i] texconv повернув помилку, кодую вбудованим кодером: {(r.stderr or r.stdout).strip()[:200]}')
            return None
        dcls, w, h, mips, body = parse_dds(out.read_bytes())
        if (dcls, w, h) != (cls, t.w, t.h) or mips < t.mips:
            print(f'    [i] texconv дав {dcls} {w}x{h} mips={mips}, очікувано {cls} {t.w}x{t.h} mips={t.mips}; кодую вбудованим')
            return None
        layout, _ = chain_layout(t)
        res, pos = [], 0
        for (off, mw, mh, bw, bh, pw, ph) in layout:
            n = bw * bh * eb
            res.append(body[pos:pos + n]); pos += n
        print('    texconv: ок')
        return res


# ----------------------------------------------------------------------------- мипи / заміна
def full_mip_count(w, h):
    """Конвенція гри: ланцюжок до 1×1 (1024×32 → 11, 16×128 → 8)."""
    return max(w, h).bit_length()


def resized_record(t: TexRec, w, h) -> TexRec:
    """Копія запису з новими розмірами, повним ланцюжком мипів і перерахованою алокацією."""
    if w <= 0 or h <= 0 or (w & (w - 1)) or (h & (h - 1)):
        raise ValueError(f'новий розмір {w}x{h} має бути степенем двійки (гра/тайлінг цього вимагають)')
    n = t.copy()
    n.w, n.h, n.mips = w, h, full_mip_count(w, h)
    _, n.size = chain_layout(n)
    return n


def build_mips(img: Image.Image, t: TexRec):
    """Список зображень мипів 0..mips-1 розмірів, що відповідають запису."""
    if img.size != (t.w, t.h):
        img = img.resize((t.w, t.h), Image.LANCZOS)
    mips, cur = [img], img
    for lvl in range(1, t.mips):
        cur = cur.resize((max(1, t.w >> lvl), max(1, t.h >> lvl)), Image.BOX)
        mips.append(cur)
    return mips


def image_size_of(path: Path):
    """(w, h) зображення без повного декодування."""
    with open(path, 'rb') as f:
        buf = f.read(148)
    if buf[:4] == b'DDS ':
        h, w = struct.unpack_from('<2I', buf, 12)
        return w, h
    with Image.open(path) as im:
        return im.size


def load_replacement(path: Path, t: TexRec, flip: bool, refine: int, use_texconv: bool = True):
    """Повертає список лінійних мипів для запису t з PNG/DDS (t уже може мати нові розміри)."""
    cls, eb, blk, srgb, fourcc = FORMATS[t.fmt]
    layout, total = chain_layout(t)
    buf = path.read_bytes()
    if buf[:4] == b'DDS ':
        dcls, w, h, mips, body = parse_dds(buf)
        flip = False   # DDS завжди зберігається/читається «як у PAK», без перевороту
        if (w, h) == (t.w, t.h) and dcls == cls and mips >= t.mips:
            out, pos = [], 0
            for (off, mw, mh, bw, bh, pw, ph) in layout:
                n = bw * bh * eb
                out.append(body[pos:pos + n]); pos += n
            if len(out[-1]) != layout[-1][3] * layout[-1][4] * eb:
                raise ValueError('DDS закоротке для повного ланцюжка мипів')
            print(f'    DDS {dcls} {w}x{h} mips={mips}: беру блоки як є')
            return out
        print(f'    DDS {dcls} {w}x{h} mips={mips} не збігається з {cls} {t.w}x{t.h} mips={t.mips}: перекодовую')
        img = Image.open(io.BytesIO(buf)); img.load()
    else:
        img = Image.open(path); img.load()
    if flip:   # PNG редагують у «нормальній» орієнтації; у PAK дані лежать перевернуті
        img = img.transpose(Image.FLIP_TOP_BOTTOM)
    if cls == 'BC4' and img.mode != 'L':
        img = img.convert('L')
    elif cls in ('BC1', 'BC2', 'BC3', 'RGBA8'):
        img = img.convert('RGBA')
    elif cls == 'BC5':
        img = img.convert('RGB')
    if img.size != (t.w, t.h):
        print(f'    [i] зображення {img.size[0]}x{img.size[1]} масштабую до {t.w}x{t.h}')
        img = img.resize((t.w, t.h), Image.LANCZOS)
    if use_texconv and cls != 'RGBA8':
        res = encode_with_texconv(img, t)
        if res is not None:
            return res
    return [encode_image(m, cls, refine) for m in build_mips(img, t)]


def build_blob(t: TexRec, img_path: Path, flip: bool, refine: int, allow_resize: bool):
    """(TexRec для запису, тайловані байти). При allow_resize запис може отримати нові розміри."""
    nt = t
    if allow_resize:
        w, h = image_size_of(img_path)
        if (w, h) != (t.w, t.h):
            nt = resized_record(t, w, h)
            print(f'    [i] ЗМІНА РОЗМІРУ {t.w}x{t.h} → {w}x{h}, mips {t.mips} → {nt.mips}, {t.size} → {nt.size} байт')
    mips_linear = load_replacement(img_path, nt, flip, refine)
    cls, eb, blk, srgb, fourcc = FORMATS[nt.fmt]
    layout, total = chain_layout(nt)
    blob = bytearray()
    for (off, mw, mh, bw, bh, pw, ph), lin in zip(layout, mips_linear):
        if len(lin) != bw * bh * eb:
            raise RuntimeError(f'внутрішня помилка: мип {mw}x{mh} має {len(lin)} байт, очікувано {bw * bh * eb}')
        blob += tile_mip(lin, bw, bh, pw, ph, eb)
    if len(blob) != nt.size:
        raise RuntimeError(f'розмір {len(blob)} != алокації {nt.size}')
    return nt, bytes(blob)


# ----------------------------------------------------------------------------- назви файлів
def safe_dir(src):
    parts = []
    for p in src.replace('\\', '/').split('/')[:-1]:
        p = re.sub(r'[<>:"|?*\x00-\x1f]', '_', p).strip('. ')
        if p and p not in ('.', '..'):
            parts.append(p[:100])
    return parts


def file_stem(t: TexRec):
    base = t.src.replace('\\', '/').split('/')[-1]
    base = re.sub(r'\.(tga|dds|png|tif|tiff|psd|bmp)$', '', base, flags=re.I)
    base = re.sub(r'[<>:"|?*\x00-\x1f.]', '_', base).strip('_ ')[:100] or 'texture'
    return f'{base}__{t.ident}'


def target_stem(base_dir: Path, t: TexRec, mkdir=True) -> str:
    """Шлях без розширення; на Windows уникаємо MAX_PATH (260) через коротку теку _LONG."""
    stem = base_dir.joinpath(*safe_dir(t.src)) / file_stem(t)
    if os.name == 'nt' and len(str(stem)) > 225:
        stem = base_dir / '_LONG' / file_stem(t)
    if mkdir:
        stem.parent.mkdir(parents=True, exist_ok=True)
    return str(stem)


def is_text_candidate(row):
    logical = str(row.get('source') or row.get('path') or '').lower()
    return any(x in logical for x in TEXT_ASSET_TERMS)


def ident_from_path(value):
    """ID текстури з CSV-шляху (…/name.tga/ID), з .ndb-шляху або з назви файлу."""
    m = re.search(r'([0-9A-Fa-f]{16})(?:\.ndb)?$', str(value).strip())
    if m:
        return m.group(1).upper()
    m = ID_RE.search(Path(str(value)).stem)
    return m.group(1).upper() if m else None


def collect_image_files(paths):
    """Файли/теки → список зображень з ID у назві; для одного ID PNG має пріоритет над DDS."""
    chosen = {}
    for item in paths:
        item = Path(item)
        files = sorted(x for x in item.rglob('*') if x.suffix.lower() in IMAGE_SUFFIXES) if item.is_dir() else [item]
        for f in files:
            k = ident_from_path(f.name)
            if not k:
                continue
            if k not in chosen or (f.suffix.lower() == '.png' and chosen[k].suffix.lower() != '.png'):
                chosen[k] = f
    return list(chosen.values())


# ----------------------------------------------------------------------------- API (GUI + CLI)
def open_paks(sources):
    paks = [p if isinstance(p, Pak) else Pak(p) for p in sources]
    if not paks:
        raise ValueError('Додай хоча б один PS4 *-tstrm.pak.')
    return paks


def catalog_rows_from_paks(sources):
    """Рядки у форматі TextureDictionaries.csv, але з реальних PAK (для каталогу в GUI)."""
    rows = []
    for pak in open_paks(sources):
        for t in pak.textures:
            rows.append({'dictionary': pak.path.stem.replace('-tstrm', ''), 'path': t.name.split('/texture2/', 1)[-1],
                         'source': t.src, 'type': '', 'size': t.size, 'width': t.w, 'height': t.h, 'depth': 1,
                         'slices': 1, 'mipCount': t.mips, 'format': fmt_name(t.fmt), '_pak': str(pak.path)})
    return rows


def preview_image(pak: Pak, t: TexRec, max_px=256, flip=True) -> Image.Image:
    """Швидке прев'ю: читає з PAK лише один мип (≤ max_px) і декодує його."""
    layout, _ = chain_layout(t)
    eb = FORMATS[t.fmt][1]
    level = 0
    for i, (off, mw, mh, bw, bh, pw, ph) in enumerate(layout):
        level = i
        if max(mw, mh) <= max_px:
            break
    off, mw, mh, bw, bh, pw, ph = layout[level]
    raw = pak.read(t, off, pw * ph * eb)
    img = decode_linear(t.fmt, mw, mh, untile_mip(raw, bw, bh, pw, ph, eb))
    if flip:
        img = img.transpose(Image.FLIP_TOP_BOTTOM)
    return img


def write_index_csv(sources, out_root):
    import csv
    root = Path(out_root).expanduser() / READY_DIR
    root.mkdir(parents=True, exist_ok=True)
    target = root / 'TSTRM_INDEX.csv'
    n = 0
    with target.open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['pak', 'id', 'source', 'format', 'dxgi', 'width', 'height', 'mips', 'offset', 'size', 'text_candidate'])
        for pak in open_paks(sources):
            for t in pak.textures:
                w.writerow([pak.path.name, t.ident, t.src, fmt_name(t.fmt), t.fmt, t.w, t.h, t.mips,
                            pak.data_base + t.off, t.size, int(is_text_candidate({'source': t.src}))])
                n += 1
    return {'message': f'Індекс PS4 TSTRM: {n} текстур із {len(sources)} PAK → {target.name}',
            'output': str(root), 'index': str(target), 'count': n}


def _merge_manifest(root: Path, records):
    """manifest.json у root доповнюється новими записами (ключ — ID), старі лишаються."""
    path = root / 'manifest.json'
    old = {}
    if path.is_file():
        try:
            old = {r['id']: r for r in json.loads(path.read_text(encoding='utf-8'))}
        except Exception:
            old = {}
    for r in records:
        old[r['id']] = r
    path.write_text(json.dumps(list(old.values()), ensure_ascii=False, indent=1), encoding='utf-8')
    return path


def extract_paks(sources, out_root, ids=None, png=True, dds=True, flip=True, progress=None, cancelled=None,
                 nested=True):
    """Розпакувати текстури з кількох PAK. ids — множина ID (None = усі).
    nested=True: out_root/PS4_TSTRM_READY/<pak>/<шлях>/ (Studio); False: out_root/<шлях>/ (консоль)."""
    paks = open_paks(sources)
    wanted = {str(x).upper() for x in ids} if ids is not None else None
    if wanted is not None and not wanted:
        raise ValueError('Вибери хоча б одну текстуру в каталозі.')
    root = Path(out_root).expanduser() / READY_DIR if nested else Path(out_root).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    jobs = [(pak, t) for pak in paks for t in pak.textures if wanted is None or t.ident in wanted]
    total = len(jobs)
    manifest, failed, done, stopped = [], 0, 0, False
    t0 = time.time()
    for pak, t in jobs:
        if cancelled and cancelled():
            stopped = True
            break
        rec = {'id': t.ident, 'pak': pak.path.name, 'source': t.src, 'format': fmt_name(t.fmt), 'dxgi': t.fmt,
               'width': t.w, 'height': t.h, 'mips': t.mips, 'offset': pak.data_base + t.off, 'size': t.size,
               'time': time.time()}
        try:
            eb = FORMATS[t.fmt][1]
            layout, chain = chain_layout(t)
            if chain != t.size:
                raise ValueError(f'розмір ланцюжка {chain} != алокації {t.size}')
            raw = pak.read(t)
            mips_linear = [untile_mip(raw[off:off + pw * ph * eb], bw, bh, pw, ph, eb)
                           for (off, mw, mh, bw, bh, pw, ph) in layout]
            stem = target_stem(root / pak.path.stem if nested else root, t)
            if dds:
                Path(stem + '.dds').write_bytes(dds_bytes(t, mips_linear)); rec['dds'] = stem + '.dds'
            if png:
                img = decode_to_image(t, mips_linear[0])
                if flip:
                    img = img.transpose(Image.FLIP_TOP_BOTTOM)
                img.save(stem + '.png'); rec['png'] = stem + '.png'
            rec['time'] = time.time()
            rec['result'] = 'ok'
        except Exception as e:
            rec['result'] = 'error'; rec['error'] = str(e); failed += 1
            print(f'[!] {t.ident} {t.src}: {e}')
        manifest.append(rec)
        done += 1
        if progress and (done == 1 or done % 10 == 0 or done == total):
            progress(done, total, pak.path.name)
    _merge_manifest(root, manifest)
    missing = sorted(wanted - {t.ident for _, t in jobs}) if wanted is not None else []
    msg = ('Зупинено. ' if stopped else 'Готово. ') + \
          f'PS4 TSTRM: {done - failed} текстур → {"PNG + DDS" if png and dds else "PNG" if png else "DDS"}, ' \
          f'{failed} з помилками, {time.time() - t0:.0f} с.'
    if missing:
        msg += f' Не знайдено в доданих PAK: {len(missing)} (ID у журналі).'
        print('Не знайдено:', ', '.join(missing))
    return {'message': msg, 'output': str(root), 'exported': done - failed, 'failed': failed,
            'cancelled': stopped, 'missing': missing}


def export_status(out_root):
    """{ID: {'png','dds','time','modified'}} за manifest.json у Результати/PS4_TSTRM_READY."""
    path = Path(out_root).expanduser() / READY_DIR / 'manifest.json'
    status = {}
    if not path.is_file():
        return status
    try:
        records = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return status
    for r in records:
        png = r.get('png'); dds = r.get('dds'); ts = float(r.get('time') or 0)
        info = {'png': png if png and Path(png).is_file() else None,
                'dds': dds if dds and Path(dds).is_file() else None, 'time': ts, 'modified': False}
        for p in (info['png'], info['dds']):
            if p and Path(p).stat().st_mtime > ts + 2:
                info['modified'] = True
        if info['png'] or info['dds']:
            status[r['id']] = info
    return status


def modified_images(out_root):
    """Шляхи PNG/DDS, змінені після витягання (PNG має пріоритет)."""
    out = []
    for ident, info in export_status(out_root).items():
        if info['modified']:
            out.append(info['png'] or info['dds'])
    return out


def backup_original(path: Path):
    """Одноразова копія <назва>.pak.orig поруч з оригіналом (якщо її ще нема)."""
    path = Path(path)
    orig = path.with_name(path.name + '.orig')
    if not orig.is_file():
        print(f'Резервна копія: {orig.name}')
        shutil.copyfile(path, orig)
    return orig


def inject_paks(sources, files, out_root=None, inplace=False, flip=True, fast=False, progress=None, cancelled=None,
                allow_resize=False, fresh_copy=False, backup=True, target_path=None):
    """Вставити PNG/DDS (ID у назві файлу) у відповідні PAK.
    Копії → out_root/PS4_TSTRM_MOD/<назва>.pak (або target_path для одного PAK); inplace — в оригінал
    (з одноразовим бекапом .orig, якщо backup). fresh_copy — почати копію заново з оригіналу.
    allow_resize: зображення іншого розміру змінює розмір текстури (PAK перебудовується) — експериментально."""
    paks = open_paks(sources)
    if find_texconv():
        print('Кодування BCn: texconv (' + find_texconv() + ')')
    else:
        print(f'Кодування BCn: вбудований кодер, процесів: {worker_count()} '
              '(для якіснішого поклади texconv.exe поруч зі скриптом)')
    by_id = {}
    for pak in paks:
        for t in pak.textures:
            by_id.setdefault(t.ident, (pak, t))
    jobs, unknown = {}, []
    for fpath in files:
        fpath = Path(fpath)
        ident = ident_from_path(fpath.name)
        if not ident or ident not in by_id:
            unknown.append(fpath.name); continue
        pak, t = by_id[ident]
        jobs.setdefault(str(pak.path), []).append((t, fpath))
    if not jobs:
        raise ValueError('Серед вибраних файлів немає жодного з ID текстури з доданих PAK '
                         '(назва має містити 16 символів ID, як після розпакування).')
    total = sum(len(v) for v in jobs.values())
    done, ok, stopped, targets, resized_total = 0, 0, False, [], 0
    for pak in paks:
        plan = jobs.get(str(pak.path))
        if not plan:
            continue
        if inplace:
            target = pak.path
            if backup:
                backup_original(pak.path)
        elif target_path:
            target = Path(target_path)
        else:
            mod_dir = Path(out_root).expanduser() / MOD_DIR
            mod_dir.mkdir(parents=True, exist_ok=True)
            target = mod_dir / pak.path.name
        same_size, resized = {}, {}
        for t, img_path in plan:
            if cancelled and cancelled():
                stopped = True; break
            print(f'→ {t.ident} {t.w}x{t.h} {fmt_name(t.fmt)} mips={t.mips} ← {img_path.name}')
            t0 = time.time()
            try:
                nt, blob = build_blob(t, img_path, flip, 0 if fast else 3, allow_resize)
                (resized if nt.size != t.size or (nt.w, nt.h) != (t.w, t.h) else same_size)[t.ident] = (nt, blob)
                ok += 1
                print(f'    закодовано {len(blob)} байт ({time.time() - t0:.1f} с)')
            except Exception as e:
                print(f'    [!] {img_path.name}: {e}')
            done += 1
            if progress:
                progress(done, total, img_path.name)
        if not same_size and not resized:
            continue
        targets.append(str(target))
        if resized:
            resized_total += len(resized)
            print(f'Перебудовую {target.name}: {len(resized)} текстур зі зміненим розміром (ЕКСПЕРИМЕНТ)')
            allrep = dict(same_size); allrep.update(resized)
            pak.rebuild(target, allrep, progress=lambda i, n, ident: progress and progress(i, n, 'перебудова ' + ident))
        else:
            if target.resolve() != pak.path.resolve():
                reuse = target.is_file() and target.stat().st_size == pak.size and not fresh_copy
                if reuse:
                    print(f'Доповнюю наявну копію {target}')
                else:
                    print(f'Копіюю {pak.path.name} → {target}')
                    shutil.copyfile(pak.path, target)
            with target.open('r+b') as f:
                for ident, (nt, blob) in same_size.items():
                    t = pak.by_id(ident)
                    f.seek(pak.data_base + t.off); f.write(blob)
        if stopped:
            break
    msg = ('Зупинено. ' if stopped else 'Готово. ') + f'Замінено {ok} з {total} текстур у {len(targets)} PAK.'
    if unknown:
        msg += f' Пропущено файлів без відомого ID: {len(unknown)}.'
        print('Без ID / не з цих PAK:', ', '.join(unknown[:20]))
    if not inplace and targets:
        msg += ' Готові PAK: ' + '; '.join(Path(x).name for x in targets) + ' (скопіюй у гру замість оригіналів).'
    if resized_total:
        msg += f' Змінено розмір {resized_total} текстур — експеримент, перевір у грі спочатку з однією.'
    out = str(Path(targets[0]).parent) if targets else str(out_root or '.')
    return {'message': msg, 'output': out, 'replaced': ok, 'total': total, 'targets': targets, 'unknown': unknown}


def verify_pak(path, original=None, progress=None):
    """Перевірка PAK перед копіюванням у гру: структура, ланцюжки мипів, межі; порівняння з оригіналом."""
    path = Path(path)
    problems, notes = [], []
    pak = Pak(path)                                   # кидає ValueError, якщо заголовок/розмір не сходяться
    order = sorted(pak.textures, key=lambda t: t.off)
    pos = 0
    for t in order:
        _, chain = chain_layout(t)
        if chain != t.size:
            problems.append(f'{t.ident}: ланцюжок мипів {chain} != алокації {t.size}')
        if t.off != pos:
            problems.append(f'{t.ident}: зміщення {t.off:#x}, очікувано {pos:#x} (дірка або накладання)')
        if t.off + t.size > pak.data_size:
            problems.append(f'{t.ident}: виходить за межі потоку')
        if t.w & (t.w - 1) or t.h & (t.h - 1):
            problems.append(f'{t.ident}: розмір {t.w}x{t.h} не степінь двійки')
        if t.mips != full_mip_count(t.w, t.h):
            notes.append(f'{t.ident}: mips={t.mips}, повний ланцюжок був би {full_mip_count(t.w, t.h)}')
        pos = t.off + t.size
    if pak.data_size - pos >= STREAM_ALIGN or pak.data_size < pos:
        problems.append(f'хвіст потоку {pak.data_size - pos} байт (очікувано < {STREAM_ALIGN})')
    changed, resized = [], []
    if original:
        orig = Pak(original)
        ids_o, ids_n = {t.ident for t in orig.textures}, {t.ident for t in pak.textures}
        if ids_o != ids_n:
            problems.append(f'набір текстур відрізняється: +{len(ids_n - ids_o)} / -{len(ids_o - ids_n)}')
        total = len(orig.textures)
        for i, to in enumerate(orig.textures):
            tn = pak.by_id(to.ident)
            if not tn:
                continue
            if tn.fmt != to.fmt:
                problems.append(f'{to.ident}: формат {fmt_name(to.fmt)} → {fmt_name(tn.fmt)}')
            if (tn.w, tn.h, tn.mips) != (to.w, to.h, to.mips):
                resized.append(f'{to.ident} {to.w}x{to.h} → {tn.w}x{tn.h} ({to.src})')
            elif pak.read(tn) != orig.read(to):
                changed.append(f'{to.ident} ({to.src})')
            if progress and (i % 25 == 0 or i == total - 1):
                progress(i + 1, total, path.name)
    ok = not problems
    msg = (f'{path.name}: {"OK" if ok else "Є ПРОБЛЕМИ"} · {len(pak.textures)} текстур, потік {pak.data_size:,} байт')
    if original:
        msg += f' · замінено {len(changed)}, змінено розмір {len(resized)}'
    if problems:
        msg += f' · проблем: {len(problems)}'
    for line in problems + [f'  змінено розмір: {x}' for x in resized] + [f'  замінено: {x}' for x in changed]:
        print(line)
    return {'message': msg, 'output': str(path.parent), 'ok': ok, 'problems': problems, 'notes': notes,
            'changed': changed, 'resized': resized, 'count': len(pak.textures)}


# ----------------------------------------------------------------------------- CLI
def _filter_ids(pak: Pak, flt):
    flt = (flt or '').lower()
    return None if not flt else [t.ident for t in pak.textures if flt in t.src.lower() or flt in t.ident.lower()]


def cmd_list(args):
    pak = Pak(args.pak)
    ids = _filter_ids(pak, args.filter)
    n = 0
    for t in pak.textures:
        if ids is not None and t.ident not in ids:
            continue
        n += 1
        print(f'{t.ident}  {t.w:5d}x{t.h:<5d} mips={t.mips:2d} {fmt_name(t.fmt):9s} {t.size:9d}  {t.src}')
    print(f'— {n} з {len(pak.textures)} текстур; дані з {pak.data_base:#x}, {pak.data_size} байт')


def cmd_extract(args):
    pak = Pak(args.pak)
    out = args.out or (pak.path.with_suffix('').name + '_textures')
    r = extract_paks([pak], out, ids=_filter_ids(pak, args.filter), png=not args.no_png, dds=not args.no_dds,
                     flip=not args.no_flip, nested=False,
                     progress=lambda d, n, name: print(f'[{d}/{n}] {name}', end='\r'))
    print(r['message'], '→', r['output'])


def _out_pak_path(args, pak):
    if args.inplace:
        return None
    return Path(args.out) if args.out else pak.path.with_name(pak.path.stem + '_mod.pak')


def cmd_inject(args):
    pak = Pak(args.pak)
    files = [Path(f) for f in args.images]
    if args.id:
        if len(files) != 1:
            sys.exit('--id можна вказати лише для одного зображення')
        if not ident_from_path(files[0].name):
            # зображення без ID у назві: підкладаємо тимчасову копію з ID
            tmp = Path(tempfile.mkdtemp()) / f'{files[0].stem}__{args.id.upper()}{files[0].suffix}'
            shutil.copyfile(files[0], tmp); files = [tmp]
    r = inject_paks([pak], files, inplace=args.inplace, flip=not args.no_flip, fast=args.fast,
                    allow_resize=args.resize, target_path=_out_pak_path(args, pak))
    print(r['message'])


def cmd_inject_dir(args):
    pak = Pak(args.pak)
    files = collect_image_files([args.dir])
    if not files:
        sys.exit('У теці немає файлів з ID текстур')
    r = inject_paks([pak], files, inplace=args.inplace, flip=not args.no_flip, fast=args.fast,
                    allow_resize=args.resize, target_path=_out_pak_path(args, pak))
    print(r['message'])


def cmd_verify(args):
    r = verify_pak(args.pak, args.original)
    print(r['message'])
    sys.exit(0 if r['ok'] else 1)


def main():
    for stream in (sys.stdout, sys.stderr):   # Windows-консоль із legacy-кодуванням не має падати на кирилиці
        try:
            stream.reconfigure(errors='replace')
        except Exception:
            pass
    ap = argparse.ArgumentParser(description='Текстури Uncharted NDC PS4 (*-tstrm.pak): розпакування та заміна',
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('list', help='перелік текстур'); p.add_argument('pak'); p.add_argument('--filter')
    p.set_defaults(fn=cmd_list)
    p = sub.add_parser('extract', help='розпакувати в DDS + PNG'); p.add_argument('pak'); p.add_argument('-o', '--out')
    p.add_argument('--filter'); p.add_argument('--no-png', action='store_true'); p.add_argument('--no-dds', action='store_true')
    p.add_argument('--no-flip', action='store_true', help='не перевертати PNG (зберегти як у PAK, текст буде догори дриґом)')
    p.set_defaults(fn=cmd_extract)
    for name, fn in (('inject', cmd_inject), ('inject-dir', cmd_inject_dir)):
        p = sub.add_parser(name, help='вставити PNG/DDS у PAK' if name == 'inject' else 'вставити всі PNG/DDS з теки (за ID у назві)')
        p.add_argument('pak')
        if name == 'inject':
            p.add_argument('images', nargs='+'); p.add_argument('--id', help='ID текстури, якщо його нема в назві файлу')
        else:
            p.add_argument('dir')
        p.add_argument('-o', '--out', help='новий PAK (типово <назва>_mod.pak поруч)')
        p.add_argument('--inplace', action='store_true', help='писати в оригінал (з бекапом .orig)')
        p.add_argument('--no-flip', action='store_true', help='не перевертати PNG (пара до extract --no-flip)')
        p.add_argument('--fast', action='store_true', help='швидше кодування BC1 без уточнення')
        p.add_argument('--resize', action='store_true', help='ЕКСПЕРИМЕНТ: дозволити інший розмір текстури (PAK перебудовується)')
        p.set_defaults(fn=fn)
    p = sub.add_parser('verify', help='перевірити PAK (структура, мипи; порівняння з оригіналом)')
    p.add_argument('pak'); p.add_argument('--original', help='оригінальний PAK для порівняння')
    p.set_defaults(fn=cmd_verify)
    args = ap.parse_args()
    args.fn(args)


if __name__ == '__main__':
    multiprocessing.freeze_support()
    main()
