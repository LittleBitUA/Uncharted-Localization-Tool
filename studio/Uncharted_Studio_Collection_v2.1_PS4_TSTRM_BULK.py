#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Uncharted Studio v2.3: desktop tool for Uncharted localization, archives and PS4 TSTRM texture round-trip.

Run without arguments for the GUI. Run --help for optional automation commands.
Text/archive features use only the Python standard library + tkinter.
Font generation: pip install Pillow fonttools uharfbuzz
"""
from __future__ import annotations
import argparse
import contextlib
import datetime
import hashlib
import io
import json
import math
import os
from pathlib import Path, PurePosixPath
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
import zlib


def font_dependencies():
    global Image, ImageDraw, ImageFont, TTFont, hb
    try:
        from PIL import Image, ImageDraw, ImageFont
        from fontTools.ttLib import TTFont
        import uharfbuzz as hb
    except ImportError as exc:
        raise ValueError('Для шрифтів установи модулі цим Python:\n'
                         + '"'+sys.executable+'" -m pip install Pillow fonttools uharfbuzz') from exc


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Psarc:
    def __init__(self, data):
        self.data = data
        require(len(data) >= 32, 'Truncated PSARC header')
        self.header = struct.unpack('>4sI4sIIIII', data[:32])
        magic, version, codec, toc, stride, count, block, flags = self.header
        require((magic, version, codec, stride, block, flags) ==
                (b'PSAR', 0x10004, b'zlib', 30, 65536, 0),
                'Supported PSARC profile: version 1.4, zlib, block 65536, flags 0')
        end = 32 + count * stride
        require(count > 0 and end <= toc <= len(data) and (toc-end) % 2 == 0,
                'Invalid PSARC table')
        self.block = block
        self.entries = []
        for i in range(count):
            row = data[32+i*stride:32+(i+1)*stride]
            self.entries.append((row[:16], int.from_bytes(row[16:20], 'big'),
                                 int.from_bytes(row[20:25], 'big'),
                                 int.from_bytes(row[25:30], 'big')))
        self.sizes = [int.from_bytes(data[j:j+2], 'big')
                      for j in range(end, toc, 2)]
        self.names = [''] + self.extract(0).decode('utf-8').splitlines()
        require(len(self.names) == count and len(set(self.names)) == count,
                'Invalid manifest')

    def blocks(self, index):
        _, first, length, offset = self.entries[index]
        count = (length+self.block-1)//self.block
        require(first+count <= len(self.sizes), 'Invalid block index')
        require(self.header[3] <= offset <= len(self.data), 'Invalid data offset')
        parts = []
        for i, stored in enumerate(self.sizes[first:first+count]):
            size = stored or min(self.block, length-i*self.block)
            part = self.data[offset:offset+size]
            require(len(part) == size, 'Truncated data block')
            parts.append(part)
            offset += size
        return parts

    def extract(self, index):
        remaining = self.entries[index][2]
        output = []
        for part in self.blocks(index):
            expected = min(remaining, self.block)
            decoded = part if len(part) == expected else zlib.decompress(part)
            require(len(decoded) == expected, 'Invalid decompressed length')
            output.append(decoded)
            remaining -= expected
        require(remaining == 0, 'Incomplete entry')
        return b''.join(output)

    def replace(self, replacements):
        require(set(replacements) <= set(self.names)-{''}, 'Replacement path missing from archive')
        blocks, rows = [], []
        for i, name in enumerate(self.names):
            if name in replacements:
                data = replacements[name]
                parts = []
                for j in range(0, len(data), self.block):
                    raw = data[j:j+self.block]
                    compressed = zlib.compress(raw, 9)
                    parts.append(compressed if len(compressed) < len(raw) else raw)
                length = len(data)
            else:
                parts, length = self.blocks(i), self.entries[i][2]
            rows.append((self.entries[i][0], len(blocks), length, parts))
            blocks.extend(parts)
        header = list(self.header)
        header[3] = 32 + 30*len(rows) + 2*len(blocks)
        result = bytearray(struct.pack('>4sI4sIIIII', *header))
        offset = header[3]
        for digest, first, length, parts in rows:
            result += digest + struct.pack('>I', first) + length.to_bytes(5, 'big') + offset.to_bytes(5, 'big')
            offset += sum(map(len, parts))
        for part in blocks:
            result += (len(part) % self.block).to_bytes(2, 'big')
        result += b''.join(blocks)
        return bytes(result)


def patch(source, destination, replacements, force=False):
    source, destination = Path(source), Path(destination)
    require(source.resolve() != destination.resolve(), 'Input and output archive must differ')
    require(force or not destination.exists(), 'Output exists; use --force or choose another path')
    archive = Psarc(source.read_bytes())
    result = archive.replace(replacements)
    rebuilt = Psarc(result)
    require(rebuilt.names == archive.names, 'Manifest changed')
    for i, name in enumerate(archive.names):
        expected = replacements[name] if name in replacements else archive.extract(i)
        require(rebuilt.extract(i) == expected, 'Verification failed: '+name)
        require(rebuilt.entries[i][0] == archive.entries[i][0], 'Entry hash changed')
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation by default protects an existing output.
    with destination.open('wb' if force else 'xb') as stream:
        stream.write(result)
    require(destination.read_bytes() == result, 'Written archive differs')
    return {'verified_files': len(archive.names)-1, 'replaced': list(replacements),
            'sha256': hashlib.sha256(result).hexdigest(), 'bytes': len(result)}


def decode_string_file(path):
    raw = path.read_bytes()
    if len(raw) < 4:
        raise ValueError('Invalid localization file: too small')
    n = int.from_bytes(raw[:4],'big')
    if n > 1000000 or 4+8*n > len(raw):
        raise ValueError('Invalid localization file: header/count')
    pool = raw[4+8*n:]
    if not pool.endswith(b'\0'):
        raise ValueError('Invalid localization file: unterminated pool')
    pairs = [struct.unpack_from('>II',raw,4+8*i) for i in range(n)]
    keys = [h for h, off in pairs]
    if len(keys)!=len(set(keys)):
        raise ValueError('Duplicate text IDs')
    starts = {i+1 for i,b in enumerate(pool) if b == 0 and i+1<len(pool)}
    offset_map = {offset: key for key, offset in pairs}
    if len(offset_map) != n or set(offset_map) != starts:
        raise ValueError('String pool offsets do not match records')
    first=min(starts) if starts else len(pool)
    sentinel=pool[:first]
    if not sentinel.endswith(b'\0'):
        raise ValueError('Missing initial sentinel')
    rows=[]
    for offset in sorted(starts):
        end=pool.index(0,offset)
        value=pool[offset:end].decode('utf-8')
        rows.append({'id':f'{offset_map[offset]:08X}', 'text':value})
    return sentinel, pairs, rows


def save_json(dest, payload):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open('w', encoding='utf-8', newline='\n') as f:
        json.dump(payload,f,ensure_ascii=False,indent=2)
        f.write('\n')
    print('SAVED:',dest.resolve())


def export_text(src, output, template=False):
    sentinel, pairs, rows = decode_string_file(src)
    if template:
        # Choose this format for an EN -> UK translation. Empty 'uk' means
        # "not translated yet", thus fall back to the exact source text.
        rows = [{'id': r['id'], 'en': r['text'], 'uk': ''} for r in rows]
    save_json(output, {'format':'UNCHARTED_TEXT_V1', 'source_file':src.name, 'type':'uk_template' if template else 'edit', 'count':len(rows),'entries':rows})


def escape_translation_text(text):
    # Keep real line breaks distinguishable from record separators. Literal
    # backslashes are escaped first; game markup such as <cf> stays untouched.
    value=text.replace('\\','\\\\').replace('\r','\\r').replace('\n','\\n')
    if value.startswith('###'):value='\\'+value
    return value


def unescape_translation_text(text):
    output=[];i=0
    codes={'n':'\n','r':'\r','\\':'\\','#':'#'}
    while i<len(text):
        if text[i]=='\\' and i+1<len(text) and text[i+1] in codes:
            output.append(codes[text[i+1]]);i+=2
        else:output.append(text[i]);i+=1
    return ''.join(output)


def serialize_translation_txt(document):
    require(document.get('type')=='uk_template','TXT export requires an EN/UK template')
    base=document['source_file']+'.txt'
    blocks=[]
    for row_no,row in enumerate(document['entries'],1):
        require(re.fullmatch(r'[0-9A-Fa-f]{8}',row['id']) is not None,'Invalid text ID')
        blocks.append(f"### {row['id'].upper()} - {base} - рядок {row_no} - {escape_translation_text(row['en'])}\n"
                      +escape_translation_text(row.get('uk',''))+'\n\n')
    return ''.join(blocks)


TXT_HEADER=re.compile(r'^###\s+([0-9A-Fa-f]{8})\s+[-—·]\s+(\d+\.(?:common|subtitles|credits)\.txt)\s+[-—·]\s+рядок\s+(\d+)\s+[-—·] (.*)$')


def read_translation_document(path):
    path=Path(path)
    if path.suffix.lower()!='.txt':
        return json.loads(path.read_text(encoding='utf-8-sig'))
    text=path.read_text(encoding='utf-8-sig')
    lines=text.split('\n')
    rows=[];source=None;current=None;body=[];seen=set()
    def finish():
        if current is None:return
        # Blank lines at the end of a record are separators. For a deliberate
        # trailing line break, use the visible escape \n. Interior lines survive.
        translation=unescape_translation_text('\n'.join(body).rstrip('\n'))
        require('\x00' not in translation,'NUL у перекладі ID '+current['id'])
        rows.append(dict(current,uk=translation))
    for number,line in enumerate(lines,1):
        if line.startswith('###'):
            match=TXT_HEADER.fullmatch(line)
            require(match is not None,f'Некоректний заголовок TXT, рядок {number}: {line[:100]}')
            finish()
            key,filename,row_number,english=match.groups();key=key.upper()
            require(key not in seen,'Повторний ID у TXT: '+key);seen.add(key)
            require(int(row_number)>0,'Номер рядка має бути більшим за нуль')
            base=filename[:-4]
            require(source is None or source==base,'Один TXT має містити лише один ресурс')
            source=base
            current={'id':key,'en':unescape_translation_text(english)}
            body=[]
        else:
            require(current is not None or not line.strip(),f'Текст перед першим заголовком у рядку {number}')
            if current is not None:body.append(line)
    finish()
    require(source is not None and rows,'У TXT немає блоків ### ID - файл.txt - рядок - текст')
    return {'format':'UNCHARTED_TEXT_V1','source_file':source,'type':'uk_template','count':len(rows),'entries':rows}


def import_text(original, edited, target, strict=False, latin_lookalikes=False):
    sentinel, oldpairs, oldrows = decode_string_file(original)
    document=read_translation_document(edited)
    if document.get('format')!='UNCHARTED_TEXT_V1' or document.get('source_file')!=original.name:
        raise ValueError('JSON format or source filename mismatch')
    items=document['entries']
    old={item['id']:item['text'] for item in oldrows}
    if len(items)!=len(old) or {r['id'] for r in items}!=set(old):
        raise ValueError('Text IDs/count do not match the reference binary file')
    if len({r['id'] for r in items})!=len(items):
        raise ValueError('Duplicate text IDs in JSON')
    updated={}
    missing=0
    replacements=saved_bytes=0
    for r in items:
        k=r['id']
        if document.get('type')=='uk_template':
            # IDs are the stable keys. 'en' may describe an earlier English
            # base while the selected archive already contains Ukrainian.
            if not isinstance(r.get('en'), str):
                raise ValueError(f'Invalid source text at ID {k}')
            text=r.get('uk', '')
            if not isinstance(text,str):
                raise ValueError(f'Non-string translation ID {k}')
            if text=='':
                missing+=1
                text=old[k]
        else:
            text=r.get('text')
            if not isinstance(text,str):
                raise ValueError(f'Non-string text ID {k}')
        if '\x00' in text:
            raise ValueError(f'Embedded NUL not permitted in text ID {k}')
        if latin_lookalikes:
            converted=convert_lookalikes(text)
            replacements+=sum(a!=b for a,b in zip(text,converted))
            saved_bytes+=len(text.encode('utf-8'))-len(converted.encode('utf-8'))
            text=converted
        updated[k]=text
    if missing and strict:
        raise ValueError(f'{missing} strings are untranslated, strict mode blocks import')
    # Empty uk preserves the selected archive's current text, even when en
    # comes from an earlier English base. Never revert existing translations.
    # Preserve the original physical string order in the pool, even if the
    # hash table is in a different order, and preserve every ID unchanged.
    blob=bytearray(sentinel)
    offset_by_id={}
    for item in oldrows:
        k=item['id']
        offset_by_id[k]=len(blob)
        blob.extend(updated[k].encode('utf-8'))
        blob.append(0)
    out=bytearray(len(oldpairs).to_bytes(4,'big'))
    for key, _ in oldpairs:
        out.extend(key.to_bytes(4,'big'))
        out.extend(offset_by_id[f'{key:08X}'].to_bytes(4,'big'))
    out.extend(blob)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(out)
    # Invariant: no-op roundtrip must produce bit-identical bytes.
    if all(updated[k]==old[k] for k in old):
        if original.read_bytes()!=out:
            target.unlink(missing_ok=True)
            raise ValueError('No-op binary roundtrip was not byte-identical')
    else:
        rebuilt={r['id']:r['text'] for r in decode_string_file(target)[2]}
        if rebuilt != updated:
            target.unlink(missing_ok=True)
            raise ValueError('Rebuilt strings differ from source JSON')
    print(f'IMPORTED {len(old)} strings; untranslated={missing}; verified. {target.resolve()}')
    return {'latin_replacements':replacements,'saved_utf8_bytes':saved_bytes}



UA = 'АБВГҐДЕЄЖЗИІЇЙКЛМНОПРСТУФХЦЧШЩЬЮЯабвгґдеєжзиіїйклмнопрстуфхцчшщьюя'
LATIN_LOOKALIKES = dict(zip('ЕеОоРрСсВАНХхІіКМ','EeOoPpCcBAHXxIiKM'))
LATIN_TRANSLATION = str.maketrans(LATIN_LOOKALIKES)


def convert_lookalikes(text):
    return text.translate(LATIN_TRANSLATION)

# Required Ukrainian alphabet and explicitly requested symbols. Other glyphs
# come from the actual current game strings and pending translation edits.
ANSI_ALIASES = {}
for _byte in range(128,160):
    try: ANSI_ALIASES[_byte] = ord(bytes([_byte]).decode('cp1252'))
    except UnicodeDecodeError: pass
EXTRA_SYMBOLS = ' ™®«»—'
DEFAULT_CHARS = ''.join(sorted(set(convert_lookalikes(UA + EXTRA_SYMBOLS))))
CHANNELS = {1: 'B', 2: 'G', 4: 'R', 8: 'A'}  # Alpha is used by the original U2 main font
PREFIX = 'art/general/textures/font/ps4/'
GAME_ATLAS_SIZE = (256,128)


def validate_game_atlas(fnt_path, expected_size=GAME_ATLAS_SIZE):
    common,glyphs,kernings,image=validate(fnt_path)
    require(image.size==expected_size,
            f'Розмір атласу має збігатися з оригіналом: {expected_size[0]}×{expected_size[1]}. '
            f'Отримано {image.width}×{image.height}.')
    return common,glyphs,kernings,image


def rnd(value):
    return int(math.copysign(math.floor(abs(value)+0.5), value))


def fields(line):
    return {k: int(v) for k, v in re.findall(r'(\w+)=\s*(-?\d+)', line)}


def read_fnt(path):
    text = Path(path).read_text(encoding='utf-8-sig')
    common, glyphs, kernings, page = {}, {}, {}, None
    declared = declared_kernings = None
    for line in text.splitlines():
        if line.startswith('common '):
            common = fields(line)
        elif line.startswith('page '):
            match = re.search(r'file="([^"]+)"', line)
            require(match is not None and fields(line).get('id') == 0 and page is None, 'Expected one page, id=0')
            page = match.group(1)
        elif line.startswith('chars '):
            declared = fields(line)['count']
        elif line.startswith('char '):
            g = fields(line)
            require(g['id'] not in glyphs, 'Duplicate character ID')
            glyphs[g['id']] = g
        elif line.startswith('kernings '):
            declared_kernings = fields(line)['count']
        elif line.startswith('kerning '):
            k = fields(line)
            key = (k['first'], k['second'])
            require(key not in kernings, 'Duplicate kerning pair')
            kernings[key] = k['amount']
    require(common and page and declared == len(glyphs), 'Invalid FNT header or character count')
    require(declared_kernings is None or declared_kernings == len(kernings), 'Invalid kerning count')
    require(Path(page).name == page and '/' not in page and '\\' not in page, 'Unsafe page filename')
    return common, glyphs, kernings, page


def validate(fnt_path):
    common, glyphs, kernings, page = read_fnt(fnt_path)
    image = Image.open(Path(fnt_path).parent/page).convert('RGBA')
    require(image.size == (common['scaleW'], common['scaleH']), 'TGA dimensions differ from FNT')
    require(common['pages'] == 1 and common['packed'] == 1, 'Expected one packed page')
    masks = {c: Image.new('1', image.size) for c in CHANNELS}
    rectangles={}
    for g in glyphs.values():
        require(g['chnl'] in CHANNELS and g['page'] == 0, 'Invalid channel/page')
        x, y, w, h = (g[k] for k in ('x', 'y', 'width', 'height'))
        require(0 <= x <= x+w <= image.width and 0 <= y <= y+h <= image.height, 'Glyph outside atlas')
        mask = masks[g['chnl']]
        rect=(g['chnl'],x,y,w,h)
        previous=rectangles.get(rect)
        alias=(previous is not None and
               (ANSI_ALIASES.get(g['id'])==previous['id'] or ANSI_ALIASES.get(previous['id'])==g['id'])
               and all(g[k]==previous[k] for k in ('xoffset','yoffset','xadvance','page')))
        require(alias or mask.crop((x,y,x+w,y+h)).getbbox() is None, 'Overlapping glyphs in one channel')
        rectangles[rect]=g
        if w and h:
            mask.paste(1, (x,y,x+w,y+h))
    require(all(a in glyphs and b in glyphs for a,b in kernings), 'Kerning references missing glyph')
    return common, glyphs, kernings, image


def pack(glyphs, width, height, gap, channel_ids=(1, 2, 4)):
    """Original MaxRects algorithm, with optional U2 alpha plane."""
    free = [[(0,0,width,height)] for _ in channel_ids]
    positions = {}
    order = sorted(glyphs, key=lambda c: (-max(glyphs[c]['bitmap'].size),
                                        -glyphs[c]['bitmap'].width*glyphs[c]['bitmap'].height, c))
    for cp in order:
        image = glyphs[cp]['bitmap']
        w, h = image.width+gap, image.height+gap
        choices = []
        for channel, rects in enumerate(free):
            for x,y,rw,rh in rects:
                if w <= rw and h <= rh:
                    choices.append((min(rw-w,rh-h), max(rw-w,rh-h), channel,y,x))
        if not choices:
            return None
        _,_,channel,y,x = min(choices)
        positions[cp] = (x,y,channel_ids[channel])
        remaining = []
        for rx,ry,rw,rh in free[channel]:
            if x >= rx+rw or x+w <= rx or y >= ry+rh or y+h <= ry:
                remaining.append((rx,ry,rw,rh))
                continue
            if x > rx: remaining.append((rx,ry,x-rx,rh))
            if x+w < rx+rw: remaining.append((x+w,ry,rx+rw-x-w,rh))
            if y > ry: remaining.append((rx,ry,rw,y-ry))
            if y+h < ry+rh: remaining.append((rx,y+h,rw,ry+rh-y-h))
        unique = sorted(set(remaining))
        free[channel] = [r for r in unique if not any(
            r != s and s[0] <= r[0] and s[1] <= r[1] and
            r[0]+r[2] <= s[0]+s[2] and r[1]+r[3] <= s[1]+s[3] for s in unique)]
    return positions


def rasterize(path, chars, size, padding, aa):
    font = ImageFont.truetype(str(path), size*aa, layout_engine=ImageFont.Layout.BASIC)
    ascent, descent = font.getmetrics()
    base, line_height = math.ceil(ascent/aa), math.ceil((ascent+descent)/aa)
    glyphs = {}
    for cp in chars:
        char = chr(cp)
        left,top,right,bottom = font.getbbox(char, anchor='ls')
        l,t,r,b = math.floor(left/aa),math.floor(top/aa),math.ceil(right/aa),math.ceil(bottom/aa)
        w,h = max(1,r-l)+padding*2,max(1,b-t)+padding*2
        image = Image.new('L',(w*aa,h*aa))
        ImageDraw.Draw(image).text(((padding-l)*aa,(padding-t)*aa),char,font=font,anchor='ls',fill=255)
        if aa > 1:
            image = image.resize((w,h),Image.Resampling.LANCZOS)
        glyphs[cp] = dict(bitmap=image,xoffset=l-padding,yoffset=base+t-padding,
                          xadvance=rnd(font.getlength(char)/aa))
    return glyphs, base, line_height


def get_kernings(tt, path, chars, size):
    # Isolate the kern feature, keeping other positioning identical. BMFont
    # supports integer pair adjustments, not contextual shaping or ligatures.
    font = hb.Font(hb.Face(Path(path).read_bytes()))
    upem = tt['head'].unitsPerEm
    font.scale = (upem, upem)
    pairs = {}
    for a in chars:
        for b in chars:
            advances = []
            for enabled in (False, True):
                buf = hb.Buffer()
                buf.add_str(chr(a)+chr(b))
                buf.guess_segment_properties()
                buf.language = 'uk'
                hb.shape(font, buf, {'kern': enabled, 'liga': False, 'clig': False, 'calt': False})
                advances.append(sum(p.x_advance for p in buf.glyph_positions))
            amount = rnd((advances[1]-advances[0])*size/upem)
            if amount:
                pairs[a,b] = amount
    return pairs, 'HarfBuzz kern feature (GPOS/kern); rounded integer BMFont pairs'


def write_tga(path, image):
    # Match the existing PS4 asset: uncompressed 32-bit BGRA, top-left origin,
    # alpha channel unused. Packed glyphs live independently in B/G/R.
    w,h = image.size
    header = struct.pack('<BBBHHBHHHHBB',0,0,2,0,0,0,0,0,w,h,32,32)
    Path(path).write_bytes(header+image.tobytes('raw','BGRA')+b'\0'*8+b'TRUEVISION-XFILE.\0')


def preview(fnt, output, text):
    common,glyphs,kernings,atlas = validate(fnt)
    lines = text.splitlines()
    margin = 20
    measured = []
    for line in lines:
        pen,prev,minx,maxx = 0,None,0,0
        for char in line:
            cp = ord(char)
            require(cp in glyphs, 'Preview character missing: '+repr(char))
            g = glyphs[cp]
            pen += kernings.get((prev,cp),0)
            minx = min(minx,pen+g['xoffset'])
            maxx = max(maxx,pen+g['xoffset']+g['width'])
            pen += g['xadvance']; prev = cp
        measured.append((minx,max(maxx,pen)))
    step = max(common['lineHeight'], max(g['yoffset']+g['height'] for g in glyphs.values()))+10
    miny = min(0,min(g['yoffset'] for g in glyphs.values()))
    image = Image.new('RGB',(max(1,max(b-a for a,b in measured))+margin*2,
                            step*len(lines)+margin*2-miny),(25,28,33))
    for row,line in enumerate(lines):
        pen,prev = margin-measured[row][0],None
        for char in line:
            cp=ord(char);g=glyphs[cp]
            pen += kernings.get((prev,cp),0)
            x,y,w,h=(g[k] for k in ('x','y','width','height'))
            mask=atlas.getchannel(CHANNELS[g['chnl']]).crop((x,y,x+w,y+h))
            image.paste((240,240,232),(pen+g['xoffset'],margin+row*step+g['yoffset']-miny),mask)
            pen += g['xadvance'];prev=cp
    image.save(output)


def generate(args):
    require(re.fullmatch(r'[A-Za-z0-9_-]+',args.name) is not None, 'Invalid output name')
    require(1 <= args.size <= 256 and 1 <= args.min_size <= args.size, 'Invalid size range')
    require(0 <= args.padding <= 16 and 0 <= args.gap <= 16 and 1 <= args.aa <= 4, 'Invalid padding/gap/AA')
    require((args.width,args.height)==GAME_ATLAS_SIZE or (getattr(args,'verified_source_atlas',False) and (args.width,args.height)==(256,256)),
            'Атлас 256×256 дозволено лише за підтвердженим оригінальним FNT/TGA')
    chars = set(map(ord,DEFAULT_CHARS))
    # Do not grow the repertoire again from a previously generated oversized font.
    source_ids=set(read_fnt(args.charset_from)[1]) if args.charset_from else set()
    if args.chars_file:
        chars |= {ord(c) for c in convert_lookalikes(Path(args.chars_file).read_text(encoding='utf-8-sig')) if c.isprintable() or c == '\u00a0'}
    tt=TTFont(args.font)
    cmap=tt.getBestCmap() or {}
    missing=sorted(chars-set(cmap))
    require(not missing,'Font lacks required characters: '+' '.join(f'{chr(c)!r} U+{c:04X}' for c in missing))
    require(len(chars) <= 4096, 'This single-page tool supports at most 4096 characters')
    chars=sorted(chars)
    output=Path(args.out)
    require(args.force or not output.exists() or not any(output.iterdir()), 'Output directory is not empty; use another directory or --force')
    sizes=range(args.size,args.min_size-1,-1) if args.fit else [args.size]
    for size in sizes:
        glyphs,base,line_height=rasterize(args.font,chars,size,args.padding,args.aa)
        positions=pack(glyphs,args.width,args.height,args.gap,
                       (1,2,4,8) if getattr(args,'use_alpha_plane',False) else (1,2,4))
        if positions is not None: break
    else:
        raise ValueError(f'Символи не вміщаються у {args.width}×{args.height}. Увімкни автопідбір кегля або зменш розмір шрифту.')
    kernings,kerning_mode=({},'disabled') if args.no_kerning else get_kernings(tt,args.font,chars,size)
    # ANSI IDs and Unicode IDs share the same glyph rectangle, without
    # consuming another atlas slot. This retains legacy punctuation lookups.
    aliases={a:u for a,u in ANSI_ALIASES.items() if u in glyphs and a not in glyphs}
    for a,u in aliases.items():
        glyphs[a]=glyphs[u]
        positions[a]=positions[u]
    by_unicode={}
    for a,u in aliases.items():by_unicode.setdefault(u,[]).append(a)
    for (left,right),amount in list(kernings.items()):
        for a in [left]+by_unicode.get(left,[]):
            for b in [right]+by_unicode.get(right,[]):kernings[a,b]=amount
    chars=sorted(glyphs)
    face=tt['name'].getDebugName(1) or Path(args.font).stem
    face=face.replace('"',"'").replace('\r',' ').replace('\n',' ')
    bold=int(bool(tt['head'].macStyle&1));italic=int(bool(tt['head'].macStyle&2))
    planes={c:Image.new('L',(args.width,args.height)) for c in CHANNELS}
    records=[]
    for cp in chars:
        g=glyphs[cp];x,y,channel=positions[cp]
        planes[channel].paste(g['bitmap'],(x,y))
        records.append(dict(id=cp,x=x,y=y,width=g['bitmap'].width,height=g['bitmap'].height,
                            xoffset=g['xoffset'],yoffset=g['yoffset'],xadvance=g['xadvance'],page=0,chnl=channel))
    atlas=Image.merge('RGBA',(planes[4],planes[2],planes[1],planes[8]))
    pad=args.padding
    lines=[f'info face="{face}" size={size} bold={bold} italic={italic} charset="" unicode=1 stretchH=100 smooth=1 aa={args.aa} padding={pad},{pad},{pad},{pad} spacing={args.gap},{args.gap} outline=0',
           f'common lineHeight={args.line_height or line_height} base={base} scaleW={args.width} scaleH={args.height} pages=1 packed=1 alphaChnl=0 redChnl=0 greenChnl=0 blueChnl=0',
           f'page id=0 file="{args.name}_00.tga"',f'chars count={len(records)}']
    lines += ['char '+' '.join(f'{k}={v}' for k,v in g.items()) for g in records]
    lines += [f'kernings count={len(kernings)}']
    lines += [f'kerning first={a} second={b} amount={v}' for (a,b),v in sorted(kernings.items())]
    output.mkdir(parents=True,exist_ok=True)
    fnt=output/(args.name+'.fnt')
    fnt.write_bytes(('\r\n'.join(lines)+'\r\n').encode('utf-8'))
    write_tga(output/(args.name+'_00.tga'),atlas)
    _,decoded,_,loaded=validate(fnt)
    # Compare each stored rectangle/channel to its actual rasterized source.
    for cp,g in decoded.items():
        crop=loaded.getchannel(CHANNELS[g['chnl']]).crop((g['x'],g['y'],g['x']+g['width'],g['y']+g['height']))
        require(crop.tobytes()==glyphs[cp]['bitmap'].tobytes(),'Glyph round-trip failed')
    for channel,label in CHANNELS.items(): planes[channel].save(output/('atlas-'+label+'.png'))
    text='УКРАЇНСЬКА МОВА — «Іі Її Єє Ґґ»\nSÉLECTIONNER LA LANGUE — Français\nEspañol · Português · Deutsch\nÀÁÂÃÄÅ ÆÇ ÈÉÊË ÌÍÎÏ Ñ ÒÓÔÕÖØ ÙÚÛÜ ÝŸ\nàáâãäå æç èéêë ìíîï ñ òóôõöø ùúûü ýÿ\nŒœ Šš Žž\n™ ® © « » — – … ‘ ’ “ ” € №\nABCDEFGHIJKLMNOPQRSTUVWXYZ\nabcdefghijklmnopqrstuvwxyz 0123456789'
    text=convert_lookalikes(text)
    if not all(ord(c) in decoded or c=='\n' for c in text):
        shown=''.join(chr(c) for c in chars if c not in aliases)
        text=convert_lookalikes('труну легендарного мореплавця сера Френсіса Дрейка,\n™ ® « » —\n')
        text=''.join(c for c in text if c=='\n' or ord(c) in decoded)
        text+='\n'.join(shown[i:i+45] for i in range(0,len(shown),45))
    preview(fnt,output/'preview.png',text)
    report={'font':str(Path(args.font).resolve()),'requested_size':args.size,'actual_size':size,
            'atlas':[args.width,args.height],'characters':len(records),'kernings':len(kernings),
            'unicode_characters':len(records)-len(aliases),'ansi_aliases':len(aliases),'charset':'Current game text + pending translations + Ukrainian + requested symbols',
            'omitted_source_ids':[f'U+{cp:04X}' for cp in sorted(source_ids-set(decoded))],
            'kerning_mode':kerning_mode,'line_height':args.line_height or line_height,'base':base,
            'verified':'all glyphs round-tripped through saved TGA/FNT; bounds and overlap checked',
             'target':'Uncharted PS4 linear TGA; no PS3 PAK injection','in_game_tested':False,
             'alpha_channel_used':any(r['chnl']==8 for r in records)}
    (output/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    tt.close()
    print(json.dumps(report,ensure_ascii=False,indent=2))
    print('Saved:',output.resolve())



# --------------------------- Project operations ---------------------------

def safe_rel(name):
    pos = PurePosixPath(name.replace('\\', '/'))
    require(not pos.is_absolute() and '..' not in pos.parts and ':' not in name
            and '\x00' not in name and pos.parts, 'Unsafe archive path: '+repr(name))
    return Path(*pos.parts)


def fresh_build(output):
    root = Path(output).expanduser().resolve()
    stamp = datetime.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')+'_'+uuid.uuid4().hex[:4]
    result = root/'builds'/stamp
    result.mkdir(parents=True, exist_ok=False)
    return result


def load_archive(path):
    path = Path(path).expanduser()
    require(path.is_file(), 'Архів не знайдено: '+str(path))
    return Psarc(path.read_bytes())


DEFAULT_WINDOWS_GAME = r'C:\Games\Uncharted The Nathan Drake Collection\Game'
DEFAULT_WINDOWS_INSTALL = r'D:\Games\Uncharted\CUSA02344\u1data\build\main'
DEFAULT_WINDOWS_FONT_INSTALL = r'D:\Games\Uncharted\CUSA02344\u1data'
TEXT_TYPES = ('common', 'subtitles')

# PS4 Nathan Drake Collection data is divided into independent game trees.
GAME_LABELS = {
    1: 'Uncharted: Drake’s Fortune Remastered',
    2: 'Uncharted 2: Among Thieves Remastered',
    3: 'Uncharted 3: Drake’s Deception Remastered',
}
GAME_SELECT = [f'{i} — {title}' for i, title in GAME_LABELS.items()]
# Golden Abyss (PS Vita): окремий режим вікна «Переклад» (див. set_ga_mode), без PSARC-вкладок.
GA_ENTRY = '4 — Uncharted: Golden Abyss (PS Vita)'


def game_number(value):
    value = str(value).strip().split(' ', 1)[0].removeprefix('u')
    require(value in ('1', '2', '3'), 'Вибери Uncharted 1, 2 або 3')
    return int(value)


def game_data_dir(game):
    return f'u{game_number(game)}data'


def game_workspace(base, game):
    return Path(base).expanduser() / f'u{game_number(game)}'


def _game_marker(path):
    for part in Path(path).parts:
        match = re.fullmatch(r'u([123])data', part, flags=re.IGNORECASE)
        if match:
            return int(match.group(1))
    return None


def resolve_game_archive(location, game, filename):
    """Resolve a selected game's known path; never accidentally use another game's PSARC."""
    game = game_number(game)
    require(filename in ('core.psarc', 'data.psarc'), 'Потрібен core.psarc або data.psarc')
    origin = Path(location).expanduser()
    require(origin.exists(), 'Не знайдено папку або архів: ' + str(origin))
    if origin.is_file():
        require(origin.name.casefold() == filename, 'Очікується файл ' + filename)
        marker = _game_marker(origin)
        require(marker in (None, game), f'Це архів Uncharted {marker}, але вибрано Uncharted {game}')
        return origin.resolve()
    marker = _game_marker(origin)
    require(marker in (None, game), f'Вибрана папка Uncharted {marker}, а не Uncharted {game}')
    subpath = Path('build') / 'main' / filename if filename == 'core.psarc' else Path(filename)
    candidates = []
    if origin.name.casefold() == game_data_dir(game):
        candidates.append(origin / subpath)
    if origin.name.casefold() == 'main' and filename == 'core.psarc':
        candidates.append(origin / filename)
    if origin.name.casefold() == 'main' and filename == 'data.psarc':
        candidates.append(origin.parent.parent / filename)
    if origin.name.casefold() == 'build':
        candidates.append(origin / 'main' / filename if filename == 'core.psarc' else origin.parent / filename)
    candidates.append(origin / game_data_dir(game) / subpath)
    # Accept a folder containing one unpacked collection, not an arbitrary recursive match.
    if marker is None:
        try:
            candidates.extend(child / game_data_dir(game) / subpath for child in origin.iterdir()
                              if child.is_dir() and child.name.casefold() not in ('builds','uncharted-output'))
        except PermissionError: pass
    if game == 1:  # Backward compatible with a standalone, manually selected U1 folder.
        candidates.append(origin / filename)
    matches = list(dict.fromkeys(p.resolve() for p in candidates if p.is_file()))
    require(len(matches) == 1,
            (f'Не знайдено потрібний архів Uncharted {game}: {game_data_dir(game)}/{subpath}'
             if not matches else 'Знайдено кілька збірок. Вибери конкретну папку CUSA, а не їхнього спільного батька:\n'
             + '\n'.join(map(str, matches))))
    return matches[0]


def game_install_dir(location, game, filename):
    return resolve_game_archive(location, game, filename).parent


def text_root(archive, language):
    """Discover the textN/ps4 tree without assuming every game uses text1."""
    language = str(language)
    names = set(archive.names)
    pattern = re.compile(r'^(text\d+/ps4/)' + re.escape(language) + r'\.common$')
    roots = sorted({m.group(1) for name in names if (m := pattern.fullmatch(name))
                    and all(m.group(1) + language + '.' + ext in names for ext in TEXT_TYPES)})
    require(len(roots) == 1,
            (f'Не знайдено обидва текстові ресурси слоту {language} в core.psarc. '
             'Перевір доступні шляхи / мовні слоти.' if not roots
             else f'Кілька текстових директорій для слоту {language}: ' + ', '.join(roots)))
    return roots[0]


def font_resources(archive, name):
    """Find one uniquely named matching FNT/TGA pair in the chosen archive."""
    require(re.fullmatch(r'[A-Za-z0-9_-]+', name) is not None,
            'Некоректне ім’я шрифту')
    names=set(archive.names)
    candidates=sorted((fnt,fnt[:-4]+'_00.tga') for fnt in names
                      if fnt.endswith('/'+name+'.fnt') and fnt[:-4]+'_00.tga' in names)
    require(candidates, f'Не знайдено {name}.fnt та {name}_00.tga в цьому data.psarc')
    require(len(candidates)==1,
            'Шрифт із такою назвою є в кількох папках архіву; обери точний ресурс:\n'
            + '\n'.join(fnt for fnt,_ in candidates))
    return candidates[0]


def font_pairs(data):
    """List available font names, without assuming paths or names across U1–U3."""
    archive=load_archive(data)
    names=set(archive.names)
    return sorted({Path(n).stem for n in names if n.endswith('.fnt')
                   and n[:-4]+'_00.tga' in names})



def default_install_folder(font=False):
    return (DEFAULT_WINDOWS_FONT_INSTALL if font else DEFAULT_WINDOWS_INSTALL) if sys.platform=='win32' else None


def install_core(build, folder):
    return install_archive(build,folder,'core.psarc')


def install_archive(build, folder, filename):
    """Keep the build, back up the installed archive, then replace atomically."""
    require(filename in ('core.psarc','data.psarc'),'Невідомий архів для встановлення')
    source=Path(build)/filename
    folder=Path(folder).expanduser()
    require(folder.is_dir(), 'Папку встановлення не знайдено: '+str(folder))
    target=folder/filename
    require(source.resolve()!=target.resolve(), 'Папка встановлення збігається з папкою збірки')
    expected=hashlib.sha256(source.read_bytes()).hexdigest()
    backup=None
    if target.exists():
        backup=Path(build)/(Path(filename).stem+'.previous.psarc')
        with backup.open('xb') as dst, target.open('rb') as src:
            shutil.copyfileobj(src,dst)
    staged=None
    try:
        with tempfile.NamedTemporaryFile(prefix='.'+Path(filename).stem+'-',suffix='.tmp',dir=folder,delete=False) as dst:
            staged=Path(dst.name)
            with source.open('rb') as src:
                shutil.copyfileobj(src,dst)
            dst.flush()
            os.fsync(dst.fileno())
        require(hashlib.sha256(staged.read_bytes()).hexdigest()==expected, 'Копія '+filename+' не пройшла перевірку')
        os.replace(staged,target)
        require(hashlib.sha256(target.read_bytes()).hexdigest()==expected, 'Встановлений '+filename+' не пройшов перевірку')
    finally:
        if staged is not None and staged.exists():staged.unlink()
    return {'installed_to':str(target.resolve()),'previous_'+Path(filename).stem+'_backup':str(backup.resolve()) if backup else None}


def install_build(report, result, folder, filename):
    try:
        report.update(install_archive(result,folder,filename))
    except Exception as error:
        report['installation_error']=str(error)
        save_json(result/'report.json',report)
        raise RuntimeError(f'Збірка готова: {result / filename}\n'
                           f'Не вдалося скопіювати її до гри: {error}') from error
    report['message']+=' Скопійовано із заміною: '+report['installed_to']
    save_json(result/'report.json',report)


def find_game_archive(root, filename, exclude=()):
    """Prefer the selected directory itself, then one unambiguous nested match."""
    root=Path(root).expanduser()
    if root.is_file():
        if root.name.casefold()==filename.casefold():return root.resolve()
        root=root.parent
    require(root.is_dir(), 'Папку гри не знайдено: '+str(root))
    direct=[p for p in root.iterdir() if p.is_file() and p.name.casefold()==filename.casefold()]
    if len(direct)==1:return direct[0].resolve()
    ignored={'.git','.venv','__pycache__','builds','uncharted-output','patched-ua','ua-build','font-maker'}
    excluded=[Path(p).expanduser().resolve() for p in exclude]
    matches=list(direct)
    for folder,dirs,files in os.walk(root,followlinks=False):
        dirs[:]=[d for d in sorted(dirs) if d.casefold() not in ignored
                 and not any((Path(folder)/d).resolve().is_relative_to(p) for p in excluded)]
        if Path(folder)==root:continue
        matches.extend((Path(folder)/n).resolve() for n in files if n.casefold()==filename.casefold())
    if not matches:raise FileNotFoundError('Не знайдено '+filename+' у '+str(root)+' та підпапках')
    require(len(matches)==1, 'Знайдено кілька '+filename+'. Вибери конкретну папку гри:\n'+'\n'.join(map(str,matches)))
    return matches[0]


def translation_archives(game, original=None, exclude=()):
    current=find_game_archive(game,'core.psarc',exclude)
    if original is not None:
        english=find_game_archive(original,'core_original.psarc',exclude)
    else:
        # Original may sit beside the current archive, anywhere under the game
        # root, or beside this portable script.
        english=None
        for root in [current.parent]:
            try:
                english=find_game_archive(root,'core_original.psarc',exclude)
                break
            except FileNotFoundError:pass
        if english is None:
            # Preserve operation without a duplicate archive: use the current core's EN slot 2.
            english=current
    return current,english


def export_translations(core, folder, language='7', original=None, text_format='txt'):
    require(text_format in ('txt','json'),'Невідомий формат експорту')
    require(re.fullmatch(r'\d+', language) is not None, 'Некоректний номер мови')
    folder=Path(folder).expanduser()
    current_path,english_path=translation_archives(core,original,exclude=(folder,))
    current,english=load_archive(current_path),load_archive(english_path)
    current_prefix=text_root(current,language)
    english_prefix=text_root(english,'2')
    pending=[]
    total_imported=total_kept=0
    with tempfile.TemporaryDirectory() as tmp:
        for ext in TEXT_TYPES:
            name=f'{current_prefix}{language}.{ext}'
            english_name=f'{english_prefix}2.{ext}'
            require(english_name in english.names and name in current.names,'Ресурс відсутній в одному з архівів: '+name)
            en_file=Path(tmp)/('en.'+ext);ua_file=Path(tmp)/('ua.'+ext)
            en_file.write_bytes(english.extract(english.names.index(english_name)))
            ua_file.write_bytes(current.extract(current.names.index(name)))
            en_rows=decode_string_file(en_file)[2]
            ua_rows=decode_string_file(ua_file)[2]
            ua={r['id']:r['text'] for r in ua_rows}
            ids={r['id'] for r in en_rows}
            require(ids==set(ua),'ID оригінального та поточного архівів не збігаються: '+name)
            legacy=folder/(Path(name).name+'_UA_template.json')
            dest=folder/(Path(name).name+'.txt') if text_format=='txt' else legacy
            previous=dest if dest.exists() else legacy
            old={}
            if previous.exists():
                document=read_translation_document(previous)
                require(document.get('format')=='UNCHARTED_TEXT_V1' and document.get('type')=='uk_template'
                        and document.get('source_file')==Path(name).name,'Несумісний файл перекладу: '+str(previous))
                old_rows=document['entries']
                old={r['id']:r for r in old_rows}
                require(len(old_rows)==len(old)==len(ids) and set(old)==ids,'ID наявного перекладу не збігаються: '+str(previous))
                require(all(isinstance(r.get('uk',''),str) and '\x00' not in r.get('uk','') for r in old_rows), 'Некоректний uk у '+str(dest))
            rows=[];imported=kept=0
            for row in en_rows:
                key,en=row['id'],row['text']
                uk=old.get(key,{}).get('uk','')
                if uk:kept+=1
                elif ua[key]!=en:uk=ua[key];imported+=1
                rows.append({'id':key,'en':en,'uk':uk})
            document={'format':'UNCHARTED_TEXT_V1','source_file':Path(name).name,
                      'type':'uk_template','count':len(rows),'entries':rows}
            pending.append((dest,document))
            total_imported+=imported;total_kept+=kept
    # Both resources are validated before writing anything. Existing edits win
    # over imported archive strings; previous JSON is backed up when changed.
    folder.mkdir(parents=True,exist_ok=True)
    created=[];updated=[];skipped=[];backup=None
    for dest,document in pending:
        data=(serialize_translation_txt(document) if text_format=='txt' else json.dumps(document,ensure_ascii=False,indent=2)+'\n').encode('utf-8')
        if dest.exists() and read_translation_document(dest)==document:
            skipped.append(dest.name);continue
        if dest.exists():
            if backup is None:
                backup=folder/'.backups'/(datetime.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')+'_'+uuid.uuid4().hex[:4])
                backup.mkdir(parents=True)
            (backup/dest.name).write_bytes(dest.read_bytes());updated.append(dest.name)
        else:created.append(dest.name)
        dest.write_bytes(data)
    return {'output':str(folder.resolve()),'message':f'EN + UK готові. Підставлено перекладів: {total_imported}; збережено ручних правок: {total_kept}.',
            'created':created,'updated':updated,'skipped':skipped,'imported_translations':total_imported,
            'preserved_json_translations':total_kept,'preserved_translations':total_kept,'text_format':text_format,'original_archive':str(english_path),
            'current_archive':str(current_path),'english_from_current_core':english_path==current_path,
            'backup':str(backup) if backup else None}


def select_translation_documents(folder, language, names):
    folder=Path(folder).expanduser()
    require(folder.is_dir(), 'Вибери папку з перекладеними TXT або JSON')
    selected={}
    ranks={}
    documents={}
    # Explicit target-slot files win. For the user's slot 7, old slot-2
    # translations can be retargeted by ID when no slot-7 file is present.
    for file in sorted(folder.glob('*.txt'))+sorted(folder.glob('*.json')):
        if file.suffix.lower()=='.txt':
            if not re.match(r'\d+\.(common|subtitles|credits)',file.name) and not file.read_text(encoding='utf-8-sig').lstrip().startswith('###'):
                continue
        doc=read_translation_document(file)
        if doc.get('format') != 'UNCHARTED_TEXT_V1':continue
        base=doc.get('source_file','')
        parts=base.split('.')
        if len(parts)!=2 or parts[1] not in TEXT_TYPES:continue
        slot,ext=parts
        if slot!=language and not (language=='7' and slot=='2'):continue
        target=f'{language}.{ext}'
        require(target in names,'Переклад посилається на відсутній ресурс: '+target)
        rank=(int(slot==language),int(file.suffix.lower()=='.txt'))
        if target in ranks:
            if rank<ranks[target]:continue
            require(rank!=ranks[target],'Два файли одного формату для ресурсу: '+target)
        ranks[target]=rank
        selected[target]=file
        documents[target]=doc
    return selected,documents


def text_charset(core, folder=None, language='7'):
    core=find_game_archive(core,'core.psarc')
    archive=load_archive(core)
    prefix=text_root(archive,language)
    names={Path(n).name:n for n in archive.names if n.startswith(prefix)}
    selected,documents=select_translation_documents(folder,language,names) if folder and Path(folder).is_dir() else ({},{})
    chars=set()
    resources=[]
    with tempfile.TemporaryDirectory() as tmp:
        for ext in TEXT_TYPES:
            base=f'{language}.{ext}'
            require(base in names,'У core.psarc немає '+base)
            src=Path(tmp)/base
            src.write_bytes(archive.extract(archive.names.index(names[base])))
            if base in selected:
                doc=dict(documents[base],source_file=base)
                edited=Path(tmp)/(base+'.json')
                edited.write_text(json.dumps(doc,ensure_ascii=False),encoding='utf-8')
                dst=Path(tmp)/'edited'/base
                import_text(src,edited,dst)
                src=dst
            for row in decode_string_file(src)[2]:
                chars.update(c for c in convert_lookalikes(row['text']) if c.isprintable() or c=='\u00a0')
            resources.append(names[base])
    return ''.join(sorted(chars)),{'archive':str(core),'slot':int(language),'resources':resources,
                                  'translation_files':[str(p.resolve()) for p in selected.values()],
                                  'text_characters':len(chars),'latin_lookalikes':LATIN_LOOKALIKES}


def separate_script_glyphs(chars, archive):
    """Leave CJK/Hangul language names in the existing dedicated font assets."""
    # U2/U3 may have Kana as well as Han and Hangul in their language names.
    candidates={ord(c) for c in chars if (0x2E80 <= ord(c) <= 0x9FFF
                or 0xAC00 <= ord(c) <= 0xD7AF
                or 0xFF00 <= ord(c) <= 0xFFEF)}
    covered={}
    with tempfile.TemporaryDirectory() as tmp:
        for font in ('chinese','japanese','korean'):
            try:name,_=font_resources(archive,font)
            except ValueError:continue
            path=Path(tmp)/(font+'.fnt')
            path.write_bytes(archive.extract(archive.names.index(name)))
            glyphs=read_fnt(path)[1]
            for cp in candidates & set(glyphs):
                covered.setdefault(cp,[]).append(name)
    return ''.join(c for c in chars if ord(c) not in covered),[
        {'character':chr(cp),'codepoint':f'U+{cp:04X}','fonts':fonts}
        for cp,fonts in sorted(covered.items())]


def build_translations(core, folder, output, language='7', strict=False, install_to=None, latin_lookalikes=True):
    core=find_game_archive(core,'core.psarc',exclude=(output,folder))
    archive=load_archive(core)
    prefix=text_root(archive,language)
    names={Path(n).name:n for n in archive.names if n.startswith(prefix)}
    selected,documents=select_translation_documents(folder,language,names)
    require(selected,'У цій папці немає сумісних TXT або JSON для вибраної мови')
    replacements={}
    translated=0
    source_differences=0
    retargeted=[]
    replacements_count=saved_bytes=0
    with tempfile.TemporaryDirectory() as tmp:
        targets=set(selected)
        if latin_lookalikes:
            targets.update(f'{language}.{ext}' for ext in TEXT_TYPES)
        for base in sorted(targets):
            require(base in names,'У core.psarc немає '+base)
            file=selected.get(base)
            name=names[base]
            src=Path(tmp)/'original'/base
            src.parent.mkdir(exist_ok=True)
            src.write_bytes(archive.extract(archive.names.index(name)))
            dst=Path(tmp)/'rebuilt'/base
            document=documents.get(base)
            if document is None:
                document={'format':'UNCHARTED_TEXT_V1','source_file':base,
                          'entries':decode_string_file(src)[2]}
            import_file=file
            if file is None or document['source_file']!=base:
                if file is not None:
                    retargeted.append({'from':document['source_file'],'to':base,'file':str(file)})
                adapted=dict(document,source_file=base)
                import_file=Path(tmp)/(base+'.json')
                import_file.write_text(json.dumps(adapted,ensure_ascii=False),encoding='utf-8')
            stats=import_text(src,import_file,dst,strict,latin_lookalikes=latin_lookalikes)
            replacements_count+=stats['latin_replacements']
            saved_bytes+=stats['saved_utf8_bytes']
            replacements[name]=dst.read_bytes()
            old={r['id']:r['text'] for r in decode_string_file(src)[2]}
            translated+=sum(r['text']!=old[r['id']] for r in decode_string_file(dst)[2])
            if document.get('type')=='uk_template':
                source_differences+=sum(r.get('en')!=old[r['id']] for r in document['entries'])
    result=fresh_build(output)
    report=patch(core,result/'core.psarc',replacements)
    report.update(output=str(result),message=f'core.psarc готовий. Слот {language}; змінено рядків: {translated}.',
                  target_slot=int(language),retargeted_files=retargeted,
                  latin_lookalikes=LATIN_LOOKALIKES if latin_lookalikes else {},
                  latin_replacements=replacements_count,saved_utf8_bytes=saved_bytes,
                  changed_strings=translated,template_source_differences=source_differences,in_game_tested=False)
    if source_differences:
        report['message']+=' Переклади зіставлено з поточним архівом за ID.'
    if latin_lookalikes:
        report['message']+=f' Замін літер: {replacements_count}; зекономлено UTF-8 байтів: {saved_bytes}.'
    save_json(result/'report.json',report)
    if install_to is not None:
        install_build(report,result,install_to,'core.psarc')
    return report


def texture_from_ps3(pak_path, original_tga):
    pak=Path(pak_path).read_bytes()
    marker=b'z:/big/build/main/texture1/art/missingtexture/5F67024762D02385.ndb'
    require(pak.count(marker)==1, 'У цьому PAK не знайдено підтримуваний дескриптор game3')
    pos=pak.index(marker)
    require(pos >= 48 and len(pak)>=36, 'Пошкоджений PS3 PAK')
    offset,allocated=struct.unpack_from('>II',pak,pos-48)
    w,h=struct.unpack_from('>II',pak,pos-20)
    vram_size=struct.unpack_from('>I',pak,32)[0]
    start=len(pak)-vram_size
    require((w,h,offset,allocated,start)==(256,128,0x14000,0x28000,0x2910),
            'Цей профіль підтримує лише перевірену структуру debugrendering6.pak')
    raw=pak[start+offset:start+offset+w*h*4]
    require(len(raw)==w*h*4,'Обірвана текстура PS3')
    pixels=bytearray(len(raw))
    for y in range(h):
        for x in range(w):
            morton=0;bit_out=0
            for bit in range(max(w,h).bit_length()-1):
                if 1<<bit < w: morton|=((x>>bit)&1)<<bit_out;bit_out+=1
                if 1<<bit < h: morton|=((y>>bit)&1)<<bit_out;bit_out+=1
            dst=((h-1-y)*w+x)*4
            pixels[dst:dst+4]=raw[morton*4:morton*4+4]
    require(original_tga[:3]==b'\0\0\2' and original_tga[16:18]==b'\x20\x20'
            and struct.unpack_from('<HH',original_tga,12)==(w,h)
            and len(original_tga)==18+len(pixels)+26, 'Невідомий формат PS4 TGA')
    return original_tga[:18]+pixels+original_tga[-26:]


def build_font(data_archive, source, output, mode='ttf', size=34, fit=True, pak_path=None, atlas_size='256x128', install_to=None,
               text_core=None, translations=None, language='7', font_name='game3'):
    if mode=='ttf':
        font_dependencies()
    else:
        # Existing FNT/TGA + PS3 PAK processing needs Pillow, not HarfBuzz/TTFont.
        global Image
        try:
            from PIL import Image
        except ImportError as exc:
            raise ValueError('Для обробки FNT/TGA встанови Pillow: python -m pip install Pillow') from exc
    data_archive=find_game_archive(data_archive,'data.psarc',exclude=(output,))
    archive=load_archive(data_archive)
    available_pairs=font_pairs(data_archive)
    if font_name=='auto' or (font_name=='game3' and font_name not in available_pairs):
        font_name=next((name for name in ('main','game3') if name in available_pairs),font_name)
    fnt_name=font_name+'.fnt'
    tga_name=font_name+'_00.tga'
    asset_fnt,asset_tga=font_resources(archive,font_name)
    original_fnt=archive.extract(archive.names.index(asset_fnt))
    original_tga=archive.extract(archive.names.index(asset_tga))
    with tempfile.TemporaryDirectory() as profile_tmp:
        stored_fnt=Path(profile_tmp)/fnt_name
        stored_fnt.write_bytes(original_fnt)
        source_info,source_glyphs,_,source_page=read_fnt(stored_fnt)
    source_atlas=(source_info['scaleW'],source_info['scaleH'])
    require(source_page==tga_name,'У вихідному FNT зазначено неочікувану сторінку текстури')
    require(source_atlas in {(256,128),(256,256)},
            f'Оригінальний атлас {source_atlas}: цей профіль ще не підтримано')
    from PIL import Image as PILImage
    with PILImage.open(io.BytesIO(original_tga)) as image_check:
        require(image_check.size==source_atlas,'Оригінальні FNT і TGA мають різні розміри')
    require(atlas_size in ('auto',f'{source_atlas[0]}x{source_atlas[1]}'),
            f'Не змінюй розмір оригінального атласу {source_atlas[0]}×{source_atlas[1]}')
    source=Path(source).expanduser()
    require(source.is_file(),'Файл шрифту не знайдено: '+str(source))
    result=fresh_build(output)
    assets=result/'font'
    if mode=='ttf':
        atlas_w,atlas_h=source_atlas
        source_charset=result/('archive-'+fnt_name)
        source_charset.write_bytes(archive.extract(archive.names.index(asset_fnt)))
        chars,charset_report=text_charset(text_core or data_archive.parent,translations,language)
        chars,external=separate_script_glyphs(chars,archive)
        charset_report['covered_by_existing_fonts']=external
        charset_file=result/'characters.txt'
        charset_file.write_text(chars,encoding='utf-8')
        args=argparse.Namespace(font=str(source),out=str(assets),name=font_name,size=int(size),width=atlas_w,height=atlas_h,
                                padding=2,gap=1,aa=3,line_height=None,fit=fit,min_size=12,
                                charset_from=str(source_charset),chars_file=str(charset_file),no_kerning=False,force=False,
                                verified_source_atlas=True,use_alpha_plane=any(g['chnl']==8 for g in source_glyphs.values()))
        generate(args)
    else:
        assets.mkdir()
        common,_,_,page=read_fnt(source)
        if mode=='ps3':
            require(pak_path, 'Вибери debugrendering6.pak')
            require(font_name=='game3', 'PS3 PAK режим перевірено тільки для game3')
            texture=texture_from_ps3(pak_path,archive.extract(archive.names.index(asset_tga)))
        else:
            texture=(source.parent/page).read_bytes()
        # Preserve metrics and IDs, changing only the atlas filename when needed.
        fnt=source.read_bytes()
        if page!=tga_name:
            fnt=fnt.replace(('file="'+page+'"').encode('utf-8'),('file="'+tga_name+'"').encode('utf-8'))
        (assets/fnt_name).write_bytes(fnt)
        (assets/tga_name).write_bytes(texture)
        validate_game_atlas(assets/fnt_name,source_atlas)
        preview(assets/fnt_name,assets/'preview.png',convert_lookalikes('УКРАЇНСЬКА МОВА\nІі Її Єє Ґґ\nНейтан Дрейк: Пошуки скарбів'))
    _,glyphs,_,atlas=validate_game_atlas(assets/fnt_name,source_atlas)
    require(all(ord(c) in glyphs for c in convert_lookalikes(UA)),'Шрифт не містить усі літери після заміни на латинські відповідники')
    replacements={asset_fnt:(assets/fnt_name).read_bytes(),asset_tga:(assets/tga_name).read_bytes()}
    report=patch(data_archive,result/'data.psarc',replacements)
    report.update(output=str(result),preview=str(assets/'preview.png'),
                  message=f'Шрифт і data.psarc готові. Атлас {source_atlas[0]}×{source_atlas[1]}. Усі файли архіву перевірено.',
                  atlas=list(atlas.size),characters=len(glyphs),font_asset=font_name,
                  font_resource_paths=[asset_fnt,asset_tga],in_game_tested=False)
    if (assets/'report.json').exists():
        generated=json.loads((assets/'report.json').read_text())
        report['font_size']=generated['actual_size']
        report['message']+=f" Розмір шрифту: {generated['actual_size']} px."
        report['charset_source']=charset_report
        report['unicode_characters']=generated['unicode_characters']
        report['message']+=f" Символів: {generated['unicode_characters']}."
    missing=sorted(set(map(ord,DEFAULT_CHARS))-set(glyphs))
    report['missing_characters']=[{'character':chr(cp),'codepoint':f'U+{cp:04X}'} for cp in missing]
    if missing:
        report['message']+=f' У готовій парі бракує {len(missing)} символів. Для розширення набору використай TTF/OTF.'
    save_json(result/'report.json',report)
    if install_to is not None:
        install_build(report,result,install_to,'data.psarc')
    return report


def archive_action(source, folder, output, mode):
    source=Path(source).expanduser()
    if not source.is_file():
        source=find_game_archive(source.parent,source.name,exclude=(output,))
    archive=load_archive(source)
    result=fresh_build(output)
    if mode=='extract':
        target=result/Path(source).stem
        target.mkdir()
        for i,name in enumerate(archive.names[1:],1):
            dest=target/safe_rel(name)
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(archive.extract(i))
        return {'output':str(target),'message':f'Розпаковано файлів: {len(archive.names)-1}.'}
    folder=Path(folder).expanduser()
    require(folder.is_dir(),'Вибери папку з файлами для заміни')
    replacements={}
    for name in archive.names[1:]:
        candidate=folder/safe_rel(name)
        require(candidate.resolve().is_relative_to(folder.resolve()),'Посилання за межі папки замін')
        if candidate.is_file():replacements[name]=candidate.read_bytes()
    require(replacements,'У папці немає файлів зі шляхами, які збігаються з архівом')
    report=patch(source,result/Path(source).name,replacements)
    report.update(output=str(result),message=f'Архів готовий. Замінено файлів: {len(replacements)}.')
    save_json(result/'report.json',report)
    return report


# ---------------- Arbitrary PSARC asset / texture workflows -------------

TEXTURE_EXTENSIONS = frozenset({'.dds', '.tga', '.png', '.ktx', '.ktx2', '.pvr',
                                '.gnf', '.gxt', '.xtx', '.tex', '.texture', '.astc'})


def texture_resource(name):
    return PurePosixPath(name).suffix.lower() in TEXTURE_EXTENSIONS


def image_signature(data):
    """Report actual formats, never trust an extension alone (some .PNG are raw LUTs)."""
    if data.startswith(b'DDS '):return 'DDS'
    if data.startswith(b'\x89PNG\r\n\x1a\n'):return 'PNG'
    if len(data)>=18 and data[1] in (0, 1) and data[2] in (1, 2, 3, 9, 10, 11):
        w,h=struct.unpack_from('<HH',data,12)
        if 0<w<=16384 and 0<h<=16384 and data[16] in (8, 16, 24, 32):return 'TGA'
    if data.startswith(b'\xabKTX 11\xbb\r\n\x1a\n'):return 'KTX'
    if data.startswith(b'\xabKTX 20\xbb\r\n\x1a\n'):return 'KTX2'
    return 'невизначений / власний формат'


def game_psarc_files(location, game):
    """Only traverse the selected uNdata; ignore symlinked subdirectories."""
    number=game_number(game)
    origin=Path(location).expanduser()
    if origin.is_file():
        require(origin.suffix.lower()=='.psarc','Вибери архів PSARC')
        marker=_game_marker(origin)
        require(marker in (None,number),'Архів належить іншій грі')
        return [origin.resolve()]
    require(origin.is_dir(),'Не знайдено папку збірки: '+str(origin))
    marker=_game_marker(origin)
    require(marker in (None,number),f'Вибрана папка Uncharted {marker}, а не {number}')
    if marker==number:
        basedir=next((x for x in (origin,*origin.parents) if x.name.casefold()==game_data_dir(number)),origin)
    else:
        basedir=origin/game_data_dir(number)
        if not basedir.is_dir():
            candidates=[p/game_data_dir(number) for p in origin.iterdir()
                        if p.is_dir() and not p.is_symlink() and (p/game_data_dir(number)).is_dir()]
            require(len(candidates)==1, 'Не вдалося однозначно знайти u'+str(number)+'data')
            basedir=candidates[0]
    require(basedir.is_dir(), 'Не знайдено '+str(basedir))
    paths=[]
    for folder, dirs, files in os.walk(basedir, followlinks=False):
        dirs[:]=[d for d in sorted(dirs) if not (Path(folder)/d).is_symlink()]
        for name in sorted(files):
            path=Path(folder)/name
            if path.suffix.casefold()=='.psarc' and not path.is_symlink():paths.append(path.resolve())
    return sorted(paths, key=lambda f: str(f).casefold())


def verify_psarc_game(path, game):
    path=Path(path).expanduser()
    require(path.is_file() and path.suffix.casefold()=='.psarc', 'Вибери конкретний файл .psarc')
    marker=_game_marker(path)
    require(marker in (None,game_number(game)),
            f'Це архів Uncharted {marker}, але вибрано Uncharted {game_number(game)}')
    return path.resolve()


def archive_inventory(source, search='', textures_only=False):
    source=Path(source).expanduser()
    archive=load_archive(source)
    q=search.casefold().strip()
    rows=[]
    for i,name in enumerate(archive.names[1:],1):
        if textures_only and not texture_resource(name):continue
        if q and q not in name.casefold():continue
        rows.append({'index':i,'name':name,'bytes':archive.entries[i][2],
                     'kind':PurePosixPath(name).suffix.lower() or '(без розширення)',
                     'texture':texture_resource(name)})
    return {'archive':str(source.resolve()),'total':len(archive.names)-1,
            'textures':sum(texture_resource(n) for n in archive.names[1:]),
            'rows':rows, 'count':len(rows)}


def checked_member_path(folder, name):
    root=Path(folder).resolve()
    target=root/safe_rel(name)
    # Reject Windows-reserved segments even when running on Linux.
    for part in safe_rel(name).parts:
        require(not re.match(r'^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)',part,re.I),
                'Небезпечне ім’я для Windows: '+name)
        require(not part.endswith((' ', '.')),'Шлях не підтримується у Windows: '+name)
        require(not any(c in part for c in '<>"|?*'),'Недопустимі символи в назві: '+name)
    require(target.resolve().is_relative_to(root),'Шлях веде за межі вибраної папки: '+name)
    return target


def validate_member_targets(archive, dest, texture_only=False):
    seen=set()
    members=[]
    for i,name in enumerate(archive.names[1:],1):
        if texture_only and not texture_resource(name):continue
        p=checked_member_path(dest,name)
        normalized=str(p.relative_to(Path(dest).resolve())).casefold()
        require(normalized not in seen,'Колізія шляхів без урахування регістру: '+name)
        seen.add(normalized)
        members.append((i,name,p))
    return members


def extract_assets_psarc(source, output, textures_only=False, single_name=None):
    """Extract raw bytes only, with a separate verification record outside resource tree."""
    source=Path(source).expanduser().resolve()
    archive=load_archive(source)
    if single_name is not None:
        require(single_name in archive.names[1:],'Файлу немає в архіві: '+str(single_name))
    result=fresh_build(output)
    target=result/(source.stem+'_textures' if textures_only else source.stem)
    target.mkdir()
    entries=validate_member_targets(archive,target,textures_only)
    if single_name is not None:entries=[r for r in entries if r[1]==single_name]
    require(entries,'Не знайдено ресурсів для вибраного режиму')
    items=[]
    for i,name,path in entries:
        path.parent.mkdir(parents=True,exist_ok=True)
        raw=archive.extract(i)
        with path.open('xb') as fd:fd.write(raw)
        items.append({'name':name,'size':len(raw),'sha256':hashlib.sha256(raw).hexdigest(),
                      'detected_format':image_signature(raw[:128]) if texture_resource(name) else None})
    note={'source':str(source),'archive_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),
          'source_entries':len(archive.names)-1,'extracted_entries':len(items),
          'textures_only':textures_only,'files':items}
    (result/'EXTRACTION_INFO.json').write_text(json.dumps(note,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return {'output':str(target),'message':f'Витягнуто {len(items)} ресурсів із {source.name} без зміни формату.',
            'manifest':str(result/'EXTRACTION_INFO.json'),'files':len(items)}


def collect_psarc_overrides(archive,folder):
    folder=Path(folder).expanduser().resolve()
    require(folder.is_dir(),'Папку відредагованих ресурсів не знайдено: '+str(folder))
    # Strict on unexpected files: accidental PNG previews or misspelled paths must not be ignored.
    names={str(safe_rel(name)).replace('\\','/'):name for name in archive.names[1:]}
    require(len(names)==len(archive.names)-1,'В архіві є неоднозначні імена ресурсів')
    found={}
    unrecognized=[]
    for path in folder.rglob('*'):
        if path.is_symlink():raise ValueError('Не дозволено символічні посилання в папці замін: '+str(path))
        if not path.is_file():continue
        rel=path.relative_to(folder).as_posix()
        if rel not in names:
            unrecognized.append(rel)
            continue
        found[names[rel]]=path
    require(not unrecognized,'Цих файлів немає в оригінальному PSARC (не будуть запаковані):\n'
            +'\n'.join(unrecognized[:20])+('\n…' if len(unrecognized)>20 else ''))
    require(found,'У папці немає жодного файла з оригінального PSARC')
    changed={};unchanged=[]
    for name,path in sorted(found.items()):
        raw=path.read_bytes()
        idx=archive.names.index(name)
        if len(raw)==archive.entries[idx][2] and raw==archive.extract(idx):unchanged.append(name)
        else:changed[name]=raw
    return changed,unchanged


def repack_assets_psarc(source, folder, output):
    """Overlay edited resource bytes onto original PSARC; preserve untouched compressed blocks."""
    source=Path(source).expanduser().resolve()
    archive=load_archive(source)
    changed,unchanged=collect_psarc_overrides(archive,folder)
    if not changed:
        return {'output':str(Path(folder).resolve()),'message':
                f'Файли не змінено ({len(unchanged)} збігаються з оригіналом). Новий PSARC не створювався.',
                'replaced':[], 'unchanged':len(unchanged)}
    build=fresh_build(output)
    dest=build/source.name
    report=patch(source,dest,changed)
    report.update(output=str(build),source_archive=str(source),unchanged_overlay_files=len(unchanged),
                  message=f'Готово: {source.name}. Змінено: {len(changed)}; без змін: {len(unchanged)}; усього перевірено: {report["verified_files"]}.')
    save_json(build/'report.json',report)
    return report


def asset_workflow(source,folder,output,mode,textures_only=False,single_name=None):
    if mode=='list':
        result=archive_inventory(source)
        result.update({'output':str(Path(source).resolve().parent),
                       'message':f'Знайдено {result["total"]} ресурсів; текстурних кандидатів: {result["textures"]}.'})
        return result
    if mode=='extract':return extract_assets_psarc(source,output,textures_only,single_name)
    if mode=='repack':return repack_assets_psarc(source,folder,output)
    raise ValueError('Невідома дія з архівом: '+str(mode))


# ------------------------ Three-game project routing ----------------------

def export_game_text(location, game, output, language='7', original=None):
    core=resolve_game_archive(location,game,'core.psarc')
    folder=game_workspace(output,game)/'translations'
    english=resolve_game_archive(original,game,'core.psarc') if original else None
    # If an original is supplied, the original function expects core_original.psarc.
    # Usually the current core's separate English-language slot 2 is sufficient.
    require(english is None, 'Для --original використовуй стару команду export з core_original.psarc')
    result=export_translations(core,folder,language)
    result['game']=game_number(game)
    return result


def build_game_text(location,game,translations,output,language='7',strict=False,install=False):
    core=resolve_game_archive(location,game,'core.psarc')
    workspace=game_workspace(output,game)
    destination=core.parent if install else None
    result=build_translations(core,translations,workspace,language,strict,install_to=destination)
    result['game']=game_number(game)
    return result


def build_game_font(location,game,source,output,translations=None,language='7',mode='ttf',
                    size=34,fit=True,pak_path=None,font_name='game3',install=False):
    data=resolve_game_archive(location,game,'data.psarc')
    core=resolve_game_archive(location,game,'core.psarc') if mode=='ttf' else None
    workspace=game_workspace(output,game)
    result=build_font(data,source,workspace,mode,size,fit,pak_path,'auto',
                      install_to=data.parent if install else None,text_core=core,
                      translations=translations,language=language,font_name=font_name)
    result['game']=game_number(game)
    return result


def game_archive_action(location,game,filename,folder,output,mode):
    archive=resolve_game_archive(location,game,filename)
    result=archive_action(archive,folder,game_workspace(output,game),mode)
    result['game']=game_number(game)
    result['source_archive']=str(archive)
    result['archive_name']=filename
    return result


# ----------------------------- Desktop GUI -------------------------------


# Optional companion backend (shipped in the same directory as this GUI).
def tstrm_backend():
    try:
        import Uncharted_PS4_TSTRM_Inspector as backend
        return backend
    except ImportError as exc:
        raise RuntimeError('Не знайдено Uncharted_PS4_TSTRM_Inspector.py поруч із Studio.') from exc


def is_ps4_stream(path):
    return re.search(r'(?:^|-)tstrm(?:-\d+)?\.pak$',Path(path).name,re.I) is not None


def tex_backend():
    """Декодер/кодер текстур PS4 TSTRM (nd_tstrm_tex.py поруч зі Studio)."""
    try:
        import nd_tstrm_tex as backend
        return backend
    except ImportError as exc:
        raise RuntimeError('Не знайдено nd_tstrm_tex.py поруч із Studio (і потрібен Pillow: '
                           '"'+sys.executable+'" -m pip install Pillow).') from exc


def run_tstrm_diagnostic(sources,output_root,dictionary):
    return tstrm_backend().generate_report(sources,output_root,dictionary or None)


def pak_backend():
    try:
        import Uncharted_PS3_PAK_Texture_Extractor_v1 as backend
        return backend
    except ImportError as exc:
        raise RuntimeError(
            'Не знайдено модуль Uncharted_PS3_PAK_Texture_Extractor_v1.py поруч із Uncharted Studio.'
        ) from exc


def pak_inspect(source):
    backend=pak_backend()
    p=Path(source).expanduser().resolve()
    require(p.is_file() and p.suffix.lower()=='.pak', 'Вибери наявний файл із розширенням .pak')
    if is_ps4_stream(p):
        raise ValueError('Це PS4 TSTRM, а не PS3 PAK. Скористайся вкладкою «PS4 TSTRM».')
    raw,blocks,vram=backend.read_pak(p)
    textures=backend.scan_textures(raw,blocks,vram)
    return {
        'message':f'{p.name}: {len(textures)} текстур · {len(blocks)} RAM-блоків · VRAM {vram:,} Б',
        'output':str(p.parent), 'pak_rows':textures, 'pak_source':str(p),
        'pak_buffer':raw, 'pak_vram':vram, 'pak_blocks':blocks,
        'pak_texture_count':len(textures),
    }


def pak_export_one(source, output_root, texture, layout='morton'):
    backend=pak_backend()
    source=Path(source).expanduser().resolve()
    raw,blocks,vram=backend.read_pak(source)
    textures=backend.scan_textures(raw,blocks,vram)
    matches=[r for r in textures if r['resource']==texture]
    require(len(matches)==1, 'Текстуру не знайдено в зазначеному архіві або назва неоднозначна')
    row=matches[0]
    start=row['vram_absolute_offset'];length=row['vram_allocation']
    require(start>=0 and start+length<=len(raw), 'Текстура виходить за межі PAK')
    segment=raw[start:start+length]
    need=row['estimated_top_mip_bytes']
    code=int(row['format_code'],16)
    _,codec,fourcc,unit=backend.TEXTURE_TYPES[code]
    root=Path(output_root).expanduser()/'PS3_PAK'/source.stem/'textures'
    stem=row['relative_base']
    binfile=root/'raw'/f'{stem}.bin';binfile.parent.mkdir(parents=True,exist_ok=True)
    binfile.write_bytes(segment)
    layouts=('linear','morton') if layout=='compare' else (layout,)
    exported=[]
    for chosen in layouts:
        block_data=backend.texture_top_payload(row['width'],row['height'],segment,code,chosen)
        dst=root/(f'dds_{chosen}_DECODED' if chosen=='morton' else f'dds_{chosen}_EXPERIMENTAL')/f'{stem}.dds'
        dst.parent.mkdir(parents=True,exist_ok=True)
        dst.write_bytes(backend.dds_header(row['width'],row['height'],unit,fourcc)+block_data)
        exported.append(str(dst))
        if backend.Image is not None:
            im=backend.png_decode(row['width'],row['height'],segment,code,chosen)
            imagefile=root/(f'png_{chosen}_DECODED' if chosen=='morton' else f'png_{chosen}_EXPERIMENTAL')/f'{stem}.png'
            imagefile.parent.mkdir(parents=True,exist_ok=True);im.save(imagefile)
            exported.append(str(imagefile))
    return {'message':f'Експортовано: {PurePosixPath(texture).parent.name} · RAW + {len(exported)} попередніх PNG/DDS (низькі mip, не повний оригінал)!',
            'output':str(root.parent),'pak_exported':1}



def pak_export_all(sources, output_root, include_ram, layout="morton"):
    backend=pak_backend()
    sources=[Path(x).expanduser().resolve() for x in sources]
    require(sources, 'Спочатку додай хоча б один .pak')
    require(not any(is_ps4_stream(p) for p in sources), 'Потокові PS4 TSTRM аналізуються окремо: вкладка «PS4 TSTRM».')
    require(len({p.stem.casefold() for p in sources})==len(sources),
            'Є архіви з однаковою назвою. Перейменуй один із них перед витяганням, щоб не перезаписати дані.')
    output=Path(output_root).expanduser()/'PS3_PAK'
    counts=[];failures=[]
    for p in sources:
        try:
            report=backend.extract_one(p,output,include_ram,lambda msg:print(msg,flush=True),layout)
            counts.append(report['texture_count'])
        except Exception as exc:
            failures.append(f'{p.name}: {exc}')
            print(f'ПОМИЛКА {p.name}: {exc}',flush=True)
    require(counts, 'Не вдалося розпакувати жоден PAK. '+ '; '.join(failures))
    msg=f'Розпаковано {len(counts)}/{len(sources)} архівів · {sum(counts)} текстур.'
    if failures:msg+=' Помилки: '+ '; '.join(failures)
    return {'message':msg,'output':str(output)}

def launch_gui():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    if sys.platform=='win32':
        # Per-monitor DPI awareness; do not multiply window geometry by display scaling.
        try:
            import ctypes;ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:pass
    UI_FONT='Segoe UI' if sys.platform=='win32' else 'Helvetica Neue' if sys.platform=='darwin' else 'DejaVu Sans'
    MONO_FONT='Consolas' if sys.platform=='win32' else 'Menlo' if sys.platform=='darwin' else 'DejaVu Sans Mono'

    class Tooltip:
        """Delayed hover hint for any widget (ttk has none built in)."""
        def __init__(self,widget,text,delay=550):
            self.widget=widget;self.text=text;self.delay=delay;self.after=None;self.tip=None
            widget.bind('<Enter>',self._schedule,add='+');widget.bind('<Leave>',self._hide,add='+')
            widget.bind('<ButtonPress>',self._hide,add='+')
        def _schedule(self,event=None):
            self._cancel();self.after=self.widget.after(self.delay,self._show)
        def _cancel(self):
            if self.after:
                self.widget.after_cancel(self.after);self.after=None
        def _show(self):
            if self.tip or not self.widget.winfo_viewable():return
            x=self.widget.winfo_rootx()+12;y=self.widget.winfo_rooty()+self.widget.winfo_height()+6
            self.tip=tk.Toplevel(self.widget);self.tip.wm_overrideredirect(True)
            try:self.tip.wm_attributes('-topmost',True)
            except Exception:pass
            self.tip.wm_geometry(f'+{x}+{y}')
            tk.Label(self.tip,text=self.text,justify='left',background='#1F2F45',foreground='#F2F6FB',
                     font=(UI_FONT,9),padx=9,pady=6,wraplength=360).pack()
        def _hide(self,event=None):
            self._cancel()
            if self.tip:
                self.tip.destroy();self.tip=None

    class QueueLog(io.TextIOBase):
        def __init__(self, events): self.events=events
        def write(self, value):
            if value.strip():self.events.put(('log',value.strip()))
            return len(value)
        def flush(self): pass

    class App:
        def __init__(self, root):
            self.root=root;self.events=queue.Queue();self.busy=False;self.last_output=None
            root.title('Uncharted Studio  ·  Little Bit')
            screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
            # The old build scaled the geometry twice on HiDPI and restored a
            # giant saved window. A compact window is always the initial state.
            self.window_max_w = max(720, min(1280, screen_w - 64))
            self.window_max_h = max(560, min(870, screen_h - 88))
            self.window_min_w = min(880, self.window_max_w)
            self.window_min_h = min(600, self.window_max_h)
            root.minsize(self.window_min_w, self.window_min_h)
            root.maxsize(self.window_max_w, self.window_max_h)
            initial_w = min(1120, self.window_max_w)
            initial_h = min(742, self.window_max_h)
            root.geometry(f'{initial_w}x{initial_h}+{max(0,(screen_w-initial_w)//2)}+{max(0,(screen_h-initial_h)//2)}')
            root.configure(background='#0B1623')
            style=ttk.Style(root)
            if 'clam' in style.theme_names(): style.theme_use('clam')
            # Uncharted-inspired palette: deep navy, parchment surfaces and warm gold accents.
            style.configure('.',font=(UI_FONT,10),background='#0B1623',foreground='#F1E9D9')
            style.configure('TFrame',background='#0F1E30')
            style.configure('TLabel',background='#0F1E30',foreground='#E6DED0')
            style.configure('Panel.TFrame',background='#13263B')
            style.configure('Surface.TFrame',background='#F7F2E8')
            style.configure('Surface.TLabel',background='#F7F2E8',foreground='#17293E')
            style.configure('SurfaceMuted.TLabel',background='#F7F2E8',foreground='#6B6A66')
            style.configure('SectionCard.TLabelframe',background='#F7F2E8',bordercolor='#D0B887',relief='flat')
            style.configure('SectionCard.TLabelframe.Label',background='#0F1E30',font=(UI_FONT,10,'bold'),foreground='#C9A96A')
            style.configure('Muted.TLabel',foreground='#B8B0A2')
            style.configure('Title.TLabel',font=(UI_FONT,21,'bold'),foreground='#F3E8D2')
            style.configure('Section.TLabel',font=(UI_FONT,13,'bold'),foreground='#E9D6AB')
            style.configure('Caption.TLabel',font=(UI_FONT,9),foreground='#B6A98F')
            style.configure('Heading.TLabel',font=(UI_FONT,13,'bold'),foreground='#17304B')
            style.configure('Hint.TLabel',font=(UI_FONT,9),foreground='#857965')
            style.configure('TButton',font=(UI_FONT,10),padding=(11,7),relief='flat',borderwidth=1,
                            background='#213754',foreground='#F2E9D7',bordercolor='#4D6585')
            style.map('TButton',background=[('active','#2C476C'),('pressed','#1D314B'),('disabled','#394B61')],
                      foreground=[('disabled','#A8B0BA')])
            style.configure('Accent.TButton',background='#C8A869',foreground='#102235',bordercolor='#D8B97E',
                            padding=(12,8),font=(UI_FONT,10,'bold'))
            style.map('Accent.TButton',background=[('active','#D7B97B'),('pressed','#B8944F'),('disabled','#857458')],
                      foreground=[('disabled','#E9DFCF')])
            style.configure('Danger.TButton',background='#553845',foreground='#F9E7E9',bordercolor='#7C5967')
            style.map('Danger.TButton',background=[('active','#6A4656'),('pressed','#4B3040')])
            style.configure('TEntry',fieldbackground='#FFFDF8',foreground='#15283C',bordercolor='#C9B38D',padding=6,
                            insertcolor='#15283C')
            style.configure('TCombobox',fieldbackground='#FFFDF8',foreground='#15283C',bordercolor='#C9B38D',padding=6,
                            arrowsize=14)
            style.configure('TCheckbutton',background='#13263B',foreground='#E6DED0',font=(UI_FONT,10))
            style.map('TCheckbutton',foreground=[('disabled','#8892A0')],background=[('active','#13263B')])
            style.configure('TNotebook',background='#0F1E30',borderwidth=0,tabmargins=(0,0,0,0))
            style.layout('Hidden.TNotebook.Tab', [])
            style.configure('TNotebook.Tab',padding=(17,11),font=(UI_FONT,10,'bold'),
                            background='#13263B',foreground='#BCA577',borderwidth=0)
            style.map('TNotebook.Tab',background=[('selected','#C8A869'),('active','#1B314C')],
                      foreground=[('selected','#11253A'),('active','#E6D3AA')])
            style.configure('Treeview',font=(UI_FONT,10),rowheight=30,background='#FFFDF9',
                            foreground='#172A44',fieldbackground='#FFFDF9',borderwidth=0)
            style.configure('Treeview.Heading',font=(UI_FONT,9,'bold'),background='#E8DCC4',
                            foreground='#17314E',relief='flat',padding=7)
            style.map('Treeview',background=[('selected','#D8C39B')],foreground=[('selected','#102235')])
            style.configure('TLabelframe',background='#0F1E30',bordercolor='#D0B887')
            style.configure('TLabelframe.Label',font=(UI_FONT,10,'bold'),foreground='#E0C68E')
            home=(Path(sys.executable).resolve().parent if getattr(sys,'frozen',False)
                  else Path(__file__).resolve().parent)
            if not (home/'core.psarc').exists() and (home.parent/'core.psarc').exists():home=home.parent
            game_default=DEFAULT_WINDOWS_GAME if sys.platform=='win32' else str(home)
            self.game=tk.StringVar(value=game_default)
            self.output=tk.StringVar(value=str(home/'Uncharted-Output'))
            self.selected_game=tk.StringVar(value=GAME_SELECT[0])
            self.saved_translations={i:str(game_workspace(self.output.get(),i)/'translations') for i in GAME_LABELS}
            self.jsondir=tk.StringVar(value=self.saved_translations[1])
            self.install=tk.BooleanVar(value=False)
            self.arc_kind=tk.StringVar(value='core.psarc')
            self.font_asset=tk.StringVar(value='game3')
            self.lang=tk.StringVar(value='7');self.strict=tk.BooleanVar(value=False)
            self.source=tk.StringVar();self.ps3pak=tk.StringVar();self.font_mode=tk.StringVar(value='TTF / OTF')
            self.size=tk.IntVar(value=34);self.fit=tk.BooleanVar(value=True);self.atlas=tk.StringVar(value='256x128')
            self.arc=tk.StringVar(value='')
            self.replacements=tk.StringVar();self.arc_mode=tk.StringVar(value='Розпакувати')
            self.arc_textures=tk.BooleanVar(value=False);self.arc_filter=tk.StringVar(value='')
            self.pak_sources=[];self.pak_rows=[];self.pak_snapshot=None
            self.pak_search=tk.StringVar(value='');self.pak_names_only=tk.BooleanVar(value=False)
            self.pak_include_ram=tk.BooleanVar(value=False);self.pak_current=tk.StringVar(value='')
            self.pak_layout=tk.StringVar(value='Morton (PS3 BC-блоки)')
            self.pak_preview_token=0;self.pak_preview_photo=None
            self.tstrm_sources=[];self.tstrm_cancel_event=threading.Event();self.tstrm_dictionary=tk.StringVar(value=str(Path(__file__).with_name("TextureDictionaries.csv")) if Path(__file__).with_name("TextureDictionaries.csv").is_file() else "")
            self.available_psarcs={};self.catalog_rows=[]
            self.status=tk.StringVar(value='Вибери папку гри та потрібну вкладку.')
            self.actions=[]
            shell=ttk.Frame(root,padding=(18,14,18,12),style='TFrame');shell.pack(fill='both',expand=True)
            hero=tk.Frame(shell,bg='#102132',bd=0,highlightthickness=1,highlightbackground='#D0B887',padx=22,pady=16)
            hero.pack(fill='x',pady=(0,12))
            brand=tk.Frame(hero,bg='#102132');brand.pack(side='left',fill='y')
            tk.Label(brand,text='UNCHARTED STUDIO',bg='#102132',fg='#F3E8D2',font=(UI_FONT,19,'bold')).pack(anchor='w')
            tk.Label(brand,text='Локалізація  •  шрифти  •  архіви  •  текстури',bg='#102132',fg='#C6B08A',font=(UI_FONT,10)).pack(anchor='w',pady=(3,0))
            tk.Label(brand,text='Оформлення в дусі серії Uncharted: темна експедиційна панель, теплі акценти й компактні робочі модулі.',bg='#102132',fg='#9FB0C4',font=(UI_FONT,9)).pack(anchor='w',pady=(5,0))
            badge=tk.Frame(hero,bg='#1A3148',highlightthickness=1,highlightbackground='#D0B887',padx=14,pady=9)
            badge.pack(side='right',anchor='n')
            tk.Label(badge,text='Nathan Drake Collection\n+ Golden Abyss',justify='center',bg='#1A3148',fg='#F3E8D2',font=(UI_FONT,10,'bold')).pack()
            tk.Label(badge,text='v2.4 · PS3 / PS4 / PS Vita',bg='#1A3148',fg='#C6B08A',font=(UI_FONT,9)).pack(pady=(4,0))

            body=ttk.Frame(shell,style='TFrame');body.pack(fill='both',expand=True)
            sidebar=ttk.Frame(body,style='Panel.TFrame',padding=(14,14,14,14))
            sidebar.pack(side='left',fill='y',padx=(0,12))
            main=ttk.Frame(body,style='TFrame')
            main.pack(side='left',fill='both',expand=True)
            self.sidebar=sidebar

            project=ttk.Frame(sidebar,style='Surface.TFrame',padding=(14,14,14,14))
            self.project_panel=project
            project.pack(fill='x')
            ttk.Label(project,text='Поточний проєкт',style='Heading.TLabel').pack(anchor='w')
            ttk.Label(project,text='Вибір гри, шляхів і базових параметрів збірки',style='SurfaceMuted.TLabel').pack(anchor='w',pady=(2,10))
            edition=ttk.Frame(project,style='Surface.TFrame');edition.pack(fill='x',pady=(0,6))
            ttk.Label(edition,text='Гра',width=13,style='Surface.TLabel').pack(side='left')
            combo=ttk.Combobox(edition,textvariable=self.selected_game,values=GAME_SELECT+[GA_ENTRY],state='readonly',width=26)
            combo.pack(side='left',fill='x',expand=True)
            combo.bind('<<ComboboxSelected>>',self.edition_changed)
            self.game_row=self.path_row(project,'Папка гри',self.game,'dir')
            self.output_row=self.path_row(project,'Результати',self.output,'dir')
            auto_row=ttk.Frame(project,style='Surface.TFrame');auto_row.pack(fill='x',pady=(8,2))
            ttk.Checkbutton(auto_row,text='Автовстановлення PSARC',variable=self.install).pack(side='left')

            quick=ttk.Frame(sidebar,style='Surface.TFrame',padding=(14,14,14,14))
            quick.pack(fill='x',pady=(12,0))
            ttk.Label(quick,text='Швидкі дії',style='Heading.TLabel').pack(anchor='w')
            ttk.Label(quick,text='Корисні дії, журнал і статус програми',style='SurfaceMuted.TLabel').pack(anchor='w',pady=(2,10))
            self.open_button=ttk.Button(quick,text='Відкрити папку результатів',command=self.open_output,state='disabled')
            self.open_button.pack(fill='x')
            Tooltip(self.open_button,'Відкрити теку з результатом останньої операції (Ctrl+O)')
            self.details_button=ttk.Button(quick,text='Показати журнал  ▸',command=self.toggle_log)
            self.details_button.pack(fill='x',pady=(8,0))
            Tooltip(self.details_button,'Показати або сховати журнал (Ctrl+D)')
            self.copy_log_button=ttk.Button(quick,text='Копіювати журнал',command=self.copy_log)
            self.copy_log_button.pack(fill='x',pady=(8,0))
            ttk.Button(quick,text='Очистити журнал',command=self.clear_log).pack(fill='x',pady=(8,0))

            status_card=ttk.Frame(sidebar,style='Surface.TFrame',padding=(14,14,14,14))
            status_card.pack(fill='x',pady=(12,0))
            ttk.Label(status_card,text='Статус',style='Heading.TLabel').pack(anchor='w')
            self.progress=ttk.Progressbar(status_card,mode='indeterminate',length=180)
            self.progress.pack(fill='x',pady=(10,8))
            self.status_label=ttk.Label(status_card,textvariable=self.status,style='SurfaceMuted.TLabel',wraplength=250,justify='left')
            self.status_label.pack(anchor='w',fill='x')

            nav_card=tk.Frame(main,bg='#13263B',highlightthickness=1,highlightbackground='#D0B887',padx=8,pady=8)
            nav_card.pack(fill='x',pady=(0,8))
            self.navbar=nav_card
            nav_top=tk.Frame(nav_card,bg='#13263B');nav_top.pack(fill='x')
            tk.Label(nav_top,text='РОБОЧІ МОДУЛІ',bg='#13263B',fg='#C9A96A',font=(UI_FONT,9,'bold')).pack(side='left')
            tk.Label(nav_top,text='Переклад, шрифти, архіви та текстури — в одному вікні',bg='#13263B',fg='#8EA0B3',font=(UI_FONT,9)).pack(side='right')
            nav_buttons=tk.Frame(nav_card,bg='#13263B');nav_buttons.pack(fill='x',pady=(8,0))
            tabs=ttk.Notebook(main,style='Hidden.TNotebook');self.tabs=tabs
            tabs.pack(fill='both',expand=True,pady=(0,2))
            self.nav_buttons=[]
            labels=('Переклад','Шрифти','Архіви','PS3 PAK','PS4 TSTRM')
            for ix,label in enumerate(labels):
                button=tk.Button(nav_buttons,text=label,bg='#20354A',fg='#D3C6AD',activebackground='#C8A869',activeforeground='#102235',
                    relief='flat',highlightthickness=1,highlightbackground='#3B536F',highlightcolor='#3B536F',borderwidth=0,
                    font=(UI_FONT,10,'bold'),padx=16,pady=9,cursor='hand2',command=lambda i=ix:tabs.select(i))
                button.pack(side='left',padx=(0,8),pady=2)
                self.nav_buttons.append(button)
            self.log_visible=False
            self.log=tk.Text(main,height=6,font=(MONO_FONT,9),state='disabled',wrap='word',
                             background='#FFFDF8',foreground='#23334C',relief='flat',
                             highlightthickness=1,highlightbackground='#D0B887',padx=10,pady=8)
            def highlight_nav(event=None):
                try:current=tabs.index('current')
                except Exception:return
                if current==4:
                    self.project_panel.pack_forget()
                elif not self.project_panel.winfo_manager():
                    self.project_panel.pack(fill='x',before=quick)
                for i,b in enumerate(self.nav_buttons):
                    selected=i==current
                    b.configure(bg='#C8A869' if selected else '#20354A',fg='#102235' if selected else '#D3C6AD',
                                highlightbackground='#D0B887' if selected else '#3B536F')
            tabs.bind('<<NotebookTabChanged>>',highlight_nav)
            root.after_idle(highlight_nav)
            text=ttk.Frame(tabs,padding=(14,12),style='TFrame');font=ttk.Frame(tabs,padding=(14,12),style='TFrame');arc=ttk.Frame(tabs,style='TFrame');pak=ttk.Frame(tabs,padding=10,style='TFrame');tstrm=ttk.Frame(tabs,padding=(12,10),style='TFrame')
            tabs.add(text,text='Переклад');tabs.add(font,text='Шрифт');tabs.add(arc,text='Архіви');tabs.add(pak,text='PS3 PAK');tabs.add(tstrm,text='PS4 TSTRM')
            # PSARC catalog can be much taller than a laptop window. Keep all
            # buttons and the file browser accessible without enlarging the app.
            arc_scroll=tk.Canvas(arc,highlightthickness=0,bd=0,background='#F3F6FB')
            arc_yscroll=ttk.Scrollbar(arc,orient='vertical',command=arc_scroll.yview)
            arc_yscroll.pack(side='right',fill='y')
            arc_scroll.pack(side='left',fill='both',expand=True)
            arc_scroll.configure(yscrollcommand=arc_yscroll.set)
            arc_content=ttk.Frame(arc_scroll,padding=20)
            arc_window=arc_scroll.create_window((0,0),window=arc_content,anchor='nw')
            arc_content.bind('<Configure>',lambda event:arc_scroll.configure(
                scrollregion=arc_scroll.bbox('all')))
            arc_scroll.bind('<Configure>',lambda event:arc_scroll.itemconfigure(
                arc_window,width=event.width))
            arc_scroll.bind('<MouseWheel>',lambda event:arc_scroll.yview_scroll(
                -int(event.delta / 120) if sys.platform=='win32' else (-1 if event.delta>0 else 1),'units'))
            arc_scroll.bind('<Button-4>',lambda event:arc_scroll.yview_scroll(-3,'units'))
            arc_scroll.bind('<Button-5>',lambda event:arc_scroll.yview_scroll(3,'units'))
            # A scrollable fourth tab prevents the texture preview and export controls
            # from being clipped at 900x700 on typical Windows DPI settings.
            pak_scroll=tk.Canvas(pak,highlightthickness=0,bd=0,background='#F3F6FB')
            pak_scrollbar=ttk.Scrollbar(pak,orient='vertical',command=pak_scroll.yview)
            pak_scrollbar.pack(side='right',fill='y')
            pak_scroll.pack(side='left',fill='both',expand=True)
            pak_scroll.configure(yscrollcommand=pak_scrollbar.set)
            pak_content=ttk.Frame(pak_scroll,padding=12)
            pak_window=pak_scroll.create_window((0,0),window=pak_content,anchor='nw')
            pak_content.bind('<Configure>',lambda event:pak_scroll.configure(scrollregion=pak_scroll.bbox('all')))
            pak_scroll.bind('<Configure>',lambda event:pak_scroll.itemconfigure(pak_window,width=event.width))
            def pak_wheel(event):
                child=event.widget
                while child is not None:
                    if child is pak_content:
                        if getattr(event,'num',None)==4:amount=-3
                        elif getattr(event,'num',None)==5:amount=3
                        elif sys.platform=='win32':amount=-int(event.delta / 120)
                        else:amount=-1 if event.delta>0 else 1
                        pak_scroll.yview_scroll(amount,'units')
                        return 'break'
                    child=getattr(child,'master',None)
                return None
            root.bind_all('<MouseWheel>',pak_wheel,add='+')
            root.bind_all('<Button-4>',pak_wheel,add='+')
            root.bind_all('<Button-5>',pak_wheel,add='+')
            self.ga_mode=False;self.ga_box=None
            self.text_psarc=ttk.Frame(text);self.text_psarc.pack(fill='both',expand=True)
            self.text_ga=ttk.Frame(text)
            self.text_tab(self.text_psarc);self.golden_abyss_panel(self.text_ga);self.font_tab(font);self.archive_tab(arc_content);self.pak_tab(pak_content);self.tstrm_tab(tstrm)
            self.last_game=1
            self.update_archive_path()
            self.game.trace_add('write',lambda *args:self.update_archive_path())
            self.previous_output_root=self.output.get()
            self.output.trace_add('write',self.output_changed)
            for i in range(5):
                for mod in ('Control','Command'):
                    root.bind(f'<{mod}-Key-{i+1}>',lambda e,i=i:None if (self.ga_mode and i) else tabs.select(i))
            for mod in ('Control','Command'):
                root.bind(f'<{mod}-d>',lambda e:self.toggle_log())
                root.bind(f'<{mod}-o>',lambda e:self.open_output())
                root.bind(f'<{mod}-0>',lambda e:self.reset_window_size())
            for b,tip in zip(self.nav_buttons,('Текст гри: отримати TXT і зібрати core.psarc (Ctrl+1)',
                    'Шрифт: TTF/OTF або готовий FNT → data.psarc (Ctrl+2)','Будь-який PSARC: переглянути, витягти, запакувати (Ctrl+3)',
                    'PS3 PAK: перегляд і витягування текстур (Ctrl+4)','PS4 TSTRM: текстури PNG/DDS → правка → назад у PAK (Ctrl+5)')):
                Tooltip(b,tip)
            self.settings_load()
            root.protocol('WM_DELETE_WINDOW',self.close)
            root.after(100,self.poll)

        def golden_abyss_panel(self,parent):
            """Uncharted: Golden Abyss (PS Vita): вміст вікна «Переклад» для цієї гри (games/golden_abyss/)."""
            try:
                folder=(Path(sys.executable).resolve().parent if getattr(sys,'frozen',False)
                        else Path(__file__).resolve().parent)/'games'/'golden_abyss'
                if not folder.is_dir():raise FileNotFoundError('Немає папки games/golden_abyss поруч зі Studio: '+str(folder))
                if str(folder) not in sys.path:sys.path.insert(0,str(folder))
                import NATIV_INSTALL_UA_LIVE as ga_panel
                self.ga_box=ga_panel.build_panel(parent,output_dir=str(Path(self.output.get())/'golden_abyss'))
            except Exception as exc:
                ttk.Label(parent,text='Модуль Golden Abyss не завантажився:\n'+str(exc)+
                          '\n\nПеревір: pip install -r requirements.txt (Pillow, fonttools).',
                          style='Muted.TLabel',wraplength=700,justify='left').pack(anchor='w',pady=10)

        def set_ga_mode(self,on):
            """Golden Abyss: лише вікно «Переклад» (шрифти генеруються автоматично), решта вкладок і «Папка гри» ховаються."""
            self.ga_mode=on
            if on:
                self.navbar.pack_forget()
                self.text_psarc.pack_forget();self.text_ga.pack(fill='both',expand=True)
                self.game_row.pack_forget()
            else:
                if not self.navbar.winfo_manager():
                    self.navbar.pack(fill='x',pady=(0,5),before=self.tabs)
                self.text_ga.pack_forget();self.text_psarc.pack(fill='both',expand=True)
                self.game_row.pack(fill='x',pady=2,before=self.output_row)
            for b in self.nav_buttons:b.pack_forget()
            for i,b in enumerate(self.nav_buttons):
                if on and i:continue
                b.pack(side='left',fill='y',padx=(2,0))
            if on:self.tabs.select(0)

        def reset_window_size(self):
            """Restore a convenient non-maximized desktop size (Ctrl+0)."""
            sw,sh=self.root.winfo_screenwidth(),self.root.winfo_screenheight()
            w=min(1120,self.window_max_w);h=min(742,self.window_max_h)
            self.root.state('normal')
            self.root.geometry(f'{w}x{h}+{max(0,(sw-w)//2)}+{max(0,(sh-h)//2)}')

        def tab_header(self,parent,title,subtitle=None):
            """Єдиний заголовок вкладки: назва ліворуч, короткий опис праворуч."""
            row=ttk.Frame(parent);row.pack(fill='x',pady=(0,8))
            ttk.Label(row,text=title,style='Heading.TLabel').pack(side='left')
            if subtitle:ttk.Label(row,text=subtitle,style='Muted.TLabel',wraplength=560,justify='right').pack(side='right',anchor='s',pady=(4,0))
            return row

        def path_row(self,parent,label,variable,kind,types=None):
            use_surface = (parent is self.project_panel)
            row=ttk.Frame(parent,style='Surface.TFrame' if use_surface else 'TFrame');row.pack(fill='x',pady=3)
            ttk.Label(row,text=label,width=13,style='Surface.TLabel' if use_surface else 'TLabel').pack(side='left')
            ttk.Entry(row,textvariable=variable).pack(side='left',fill='x',expand=True,padx=(0,8))
            def choose():
                if self.busy:return
                if kind=='dir': value=filedialog.askdirectory(parent=self.root,title=label)
                else:value=filedialog.askopenfilename(parent=self.root,title=label,filetypes=types or [('Усі файли','*')])
                if value:variable.set(value)
            ttk.Button(row,text='Вибрати…',command=choose).pack(side='right')
            return row

        def action(self,parent,label,command,tip=None):
            button=ttk.Button(parent,text=label,style='Accent.TButton',command=command)
            button.pack(side='left',padx=(0,10));self.actions.append(button)
            if tip:Tooltip(button,tip)
            return button

        def text_tab(self,frame):
            self.tab_header(frame,'Переклад тексту','1. Отримай TXT → 2. Переклади під заголовком → 3. Збери core.psarc')
            ttk.Label(frame,text='EN зі слоту 2 (із core_original.psarc, якщо він поруч) + UK із вибраної гри.\nЗа відсутності core_original.psarc використовується EN зі слоту 2 поточного core.psarc.',style='Muted.TLabel',wraplength=770).pack(anchor='w',pady=(0,12))
            self.path_row(frame,'Папка перекладу',self.jsondir,'dir')
            row=ttk.Frame(frame);row.pack(fill='x',pady=8)
            ttk.Label(row,text='Слот гри',width=15).pack(side='left')
            ttk.Combobox(row,textvariable=self.lang,values=[str(i) for i in range(2,24)],state='readonly',width=5).pack(side='left')
            ttk.Label(row,text='7 — твоя гра; оригінал EN — слот 2',style='Muted.TLabel').pack(side='left',padx=12)
            ttk.Checkbutton(frame,text='Вимагати переклад кожного рядка',variable=self.strict).pack(anchor='w',pady=10)
            buttons=ttk.Frame(frame);buttons.pack(fill='x',pady=14)
            self.action(buttons,'Отримати TXT: EN + UK',self.export_click,'Витягти текст гри у TXT (англійська + поточна українська) у папку перекладу')
            self.action(buttons,'Зібрати core.psarc',self.text_click,'Підставити переклади з TXT/JSON і зібрати новий core.psarc')
            ttk.Label(frame,text='Під час пакування: ЕеОоРрСсВАНХхІіКМ → EeOoPpCcBAHXxIiKM.\nTXT залишаються українськими. TXT має пріоритет над JSON.',style='Muted.TLabel',wraplength=740).pack(anchor='w')
            ttk.Label(frame,text='За замовчуванням лише окрема збірка в папці вибраної гри; встановлення — прапорець угорі.',
                      style='Muted.TLabel',wraplength=740).pack(anchor='w',pady=(8,0))

        def font_tab(self,frame):
            self.tab_header(frame,'Шрифт','TTF/OTF або готовий FNT + TGA → data.psarc з українськими гліфами')
            row=ttk.Frame(frame);row.pack(fill='x',pady=4)
            ttk.Label(row,text='Джерело',width=15).pack(side='left')
            choice=ttk.Combobox(row,textvariable=self.font_mode,values=['TTF / OTF','Готові FNT + TGA','PS3: FNT + PAK'],state='readonly',width=26)
            choice.pack(side='left');choice.bind('<<ComboboxSelected>>',lambda e:self.font_controls())
            self.path_row(frame,'Файл шрифту',self.source,'file',[('Шрифти','*.ttf *.otf *.fnt'),('Усі файли','*')])
            asset_row=ttk.Frame(frame);asset_row.pack(fill='x',pady=4)
            ttk.Label(asset_row,text='Шрифт гри',width=15).pack(side='left')
            self.font_combo=ttk.Combobox(asset_row,textvariable=self.font_asset,values=['game3','main'],width=23)
            self.font_combo.pack(side='left')
            ttk.Button(asset_row,text='Знайти в data.psarc',command=self.scan_fonts).pack(side='left',padx=8)
            self.options=ttk.Frame(frame)
            ttk.Label(self.options,text='Розмір, px',width=15).pack(side='left')
            ttk.Spinbox(self.options,from_=12,to=128,textvariable=self.size,width=5).pack(side='left')
            ttk.Label(self.options,text='Атлас').pack(side='left',padx=(14,5))
            ttk.Label(self.options,text='За оригіналом: 256×128 або 256×256').pack(side='left')
            ttk.Checkbutton(self.options,text='Автопідбір кегля',variable=self.fit).pack(side='left',padx=12)
            self.pak_row=self.path_row(frame,'PS3 PAK',self.ps3pak,'file',[('PAK','*.pak')])
            self.hint=ttk.Label(frame,style='Muted.TLabel',wraplength=740)
            self.hint.pack(anchor='w',pady=8)
            buttons=ttk.Frame(frame);buttons.pack(fill='x',pady=8)
            self.action(buttons,'Створити шрифт і data.psarc',self.font_click,'Згенерувати атлас шрифту під набір символів перекладу та зібрати data.psarc')
            ttk.Label(frame,text='Шрифт збирається лише для вибраної гри. Атлас має збігатися з оригінальним FNT/TGA.',
                      style='Muted.TLabel',wraplength=740).pack(anchor='w')
            self.preview_label=ttk.Label(frame,text='Тут з’явиться прев’ю з готового FNT/TGA.',style='Muted.TLabel')
            self.preview_label.pack(anchor='w',pady=6)
            self.font_controls()

        def font_controls(self):
            self.options.pack_forget();self.pak_row.pack_forget()
            mode=self.font_mode.get()
            if mode=='TTF / OTF':
                self.options.pack(fill='x',pady=8,before=self.hint)
                self.hint.configure(text='Uncharted 1: game3 (256×128); Uncharted 2: main (256×128); Uncharted 3: main (256×256). Розмір визначається з оригінального FNT/TGA. Перед генерацією шрифту збери core.psarc.')
            elif mode=='PS3: FNT + PAK':
                self.pak_row.pack(fill='x',pady=5,before=self.hint)
                self.hint.configure(text='Вибери game3.fnt та debugrendering6.pak. Підтримано перевірений PS3-профіль; свіззл і орієнтація виправляються автоматично.')
            else:
                self.hint.configure(text='Вибери FNT. Його TGA має лежати поруч, із назвою, вказаною в page. Потрібен готовий лінійний атлас із символами у RGB-каналах.')

        def archive_tab(self,frame):
            self.tab_header(frame,'Архіви PSARC','Перегляд складу, витягнення файлів і пакування із замінами')
            ar=ttk.Frame(frame);ar.pack(fill='x',pady=3)
            ttk.Label(ar,text='Архів гри',width=15).pack(side='left')
            self.arc_combo=ttk.Combobox(ar,textvariable=self.arc_kind,
                values=['core.psarc','data.psarc'],state='readonly',width=43)
            self.arc_combo.pack(side='left',fill='x',expand=True)
            self.arc_combo.bind('<<ComboboxSelected>>',lambda e:self.update_archive_path())
            ttk.Button(ar,text='Знайти всі PSARC',command=self.scan_psarcs).pack(side='left',padx=(6,0))
            self.path_row(frame,'Файл .psarc',self.arc,'file',[('PSARC','*.psarc'),('Усі файли','*')])
            modes=ttk.Frame(frame);modes.pack(fill='x',pady=(6,3))
            ttk.Label(modes,text='Дія',width=15).pack(side='left')
            choice=ttk.Combobox(modes,textvariable=self.arc_mode,
                values=['Розпакувати','Запакувати із замінами'],state='readonly',width=29)
            choice.pack(side='left');self.arc_mode_combo=choice
            self.tex_check=ttk.Checkbutton(modes,text='Витягти лише текстури',variable=self.arc_textures)
            self.tex_check.pack(side='left',padx=12)
            self.replrow=self.path_row(frame,'Файли змін',self.replacements,'dir')
            self.replrow.pack_forget()
            self.archint=ttk.Label(frame,style='Muted.TLabel',wraplength=770,
                text='Витягуються оригінальні файли з повними шляхами; DDS, TGA та інші формати без перекодування.')
            self.archint.pack(anchor='w',pady=4)
            def changed(event=None):
                if self.arc_mode.get()=='Розпакувати':
                    self.replrow.pack_forget();self.tex_check.configure(state='normal')
                    self.archint.configure(text='Усі ресурси або лише текстури — без зміни байтів. Результат окремо для кожної гри.')
                else:
                    self.replrow.pack(fill='x',pady=4,before=self.archint)
                    self.tex_check.configure(state='disabled')
                    self.archint.configure(text='Вкажи розпаковану папку, де ти редагував файли. Заміняться ЛИШЕ змінені ресурси; решта збережеться з оригіналу. Невідомі файли блокують пакування.')
            choice.bind('<<ComboboxSelected>>',changed)
            # Split commands into two rows so the longest captions stay visible
            # on 900px windows, including Windows high-DPI display scaling.
            commands=ttk.Frame(frame);commands.pack(fill='x',pady=(7,0))
            buttons=ttk.Frame(commands);buttons.pack(fill='x')
            self.action(buttons,'Переглянути склад',self.archive_inspect_click,'Показати список ресурсів вибраного PSARC у таблиці нижче')
            self.action(buttons,'Виконати',self.archive_click,'Виконати вибрану дію: розпакувати або запакувати із замінами')
            extracts=ttk.Frame(commands);extracts.pack(fill='x',pady=(7,0))
            self.action(extracts,'Витягти всі файли',self.archive_extract_all_click,'Витягти всі файли вибраного PSARC без перекодування')
            self.action(extracts,'Витягти вибраний файл',self.archive_extract_one_click,'Витягти лише файл, виділений у таблиці')
            ttk.Label(frame,text='«Витягти всі файли» діє лише для вибраного PSARC та ігнорує фільтр текстур. Не кожен .PNG справді є PNG; оригінали гри не змінюються.',
                      style='Muted.TLabel',wraplength=750).pack(anchor='w',pady=(6,0))
            finder=ttk.Frame(frame);finder.pack(fill='x',pady=(6,2))
            ttk.Label(finder,text='Пошук ресурсу',width=15).pack(side='left')
            ttk.Entry(finder,textvariable=self.arc_filter).pack(side='left',fill='x',expand=True)
            self.arc_filter.trace_add('write',lambda *a:self.show_archive_catalog())
            self.arc_count=ttk.Label(finder,text='—',style='Muted.TLabel')
            self.arc_count.pack(side='left',padx=(8,0))
            table_holder=ttk.Frame(frame);table_holder.pack(fill='both',expand=True,pady=4)
            self.arc_table=ttk.Treeview(table_holder,columns=('name','size','kind'),
                                        show='headings',height=7,selectmode='browse')
            self.arc_table.heading('name',text='Шлях усередині PSARC')
            self.arc_table.heading('size',text='Розмір')
            self.arc_table.heading('kind',text='Тип')
            self.arc_table.column('name',width=510,minwidth=260)
            self.arc_table.column('size',width=95,stretch=False,anchor='e')
            self.arc_table.column('kind',width=65,stretch=False)
            self.arc_table.pack(side='left',fill='both',expand=True)
            scrollbar=ttk.Scrollbar(table_holder,orient='vertical',command=self.arc_table.yview)
            scrollbar.pack(side='right',fill='y')
            self.arc_table.configure(yscrollcommand=scrollbar.set)


        # ------------------------------------------------------------------ PS4 TSTRM (nd_tstrm_tex.py)
        SETTINGS_KEYS=('output','game','selected_game','jsondir','lang','strict','install','font_mode','source','font_asset','size','fit',
                       'ps3pak','arc_kind','arc','arc_mode','replacements','arc_textures','pak_layout','pak_include_ram',
                       'tstrm_dictionary','tstrm_quality','tstrm_inplace','tstrm_resize','tstrm_fresh','tstrm_mode')

        def settings_path(self):
            return Path(__file__).resolve().with_name('Uncharted_Studio_settings.json')

        def settings_load(self):
            try:
                data=json.loads(self.settings_path().read_text(encoding='utf-8'))
            except Exception:
                return
            def restore(key):
                var=getattr(self,key,None)
                if var is not None and key in data:
                    try:var.set(data[key])
                    except Exception:pass
            for key in ('output','game','selected_game'):restore(key)
            if 'selected_game' in data:
                try:self.edition_changed()
                except Exception:pass
            for key in self.SETTINGS_KEYS:
                if key not in ('output','game','selected_game'):restore(key)
            try:
                self.font_controls()
                if hasattr(self,'arc_mode_combo'):self.arc_mode_combo.event_generate('<<ComboboxSelected>>')
                if hasattr(self,'pak_layout_changed'):self.pak_layout_changed()
            except Exception:pass
            geometry=str(data.get('geometry',''))
            match=re.fullmatch(r'(\d+)x(\d+)\+(-?\d+)\+(-?\d+)',geometry)
            if match:
                w,h,x,y=map(int,match.groups())
                # Older versions saved huge geometry, sometimes from a zoomed
                # window. Ignore that size and keep a centered compact window.
                if (self.window_min_w <= w <= self.window_max_w and
                        self.window_min_h <= h <= self.window_max_h):
                    sw,sh=self.root.winfo_screenwidth(),self.root.winfo_screenheight()
                    x=max(0,min(x,sw-w));y=max(0,min(y,sh-h))
                    try:self.root.geometry(f'{w}x{h}+{x}+{y}')
                    except Exception:pass
            try:self.root.state('normal')
            except Exception:pass
            paks=[p for p in data.get('tstrm_sources',[]) if Path(p).is_file()]
            if paks:self.tstrm_push(paks,switch=False,quiet=True)
            tab=data.get('tab')
            if isinstance(tab,int) and 0<=tab<5:
                try:self.tabs.select(tab)
                except Exception:pass
            self.status.set('Налаштування відновлено з попереднього запуску.')

        def settings_save(self):
            data={key:getattr(self,key).get() for key in self.SETTINGS_KEYS if getattr(self,key,None) is not None}
            data['tstrm_sources']=list(self.tstrm_sources)
            try:
                geometry=self.root.geometry()
                if self.root.winfo_viewable() and self.root.winfo_width()>=600:data['geometry']=geometry
                data['tab']=self.tabs.index('current')
            except Exception:pass
            try:self.settings_path().write_text(json.dumps(data,ensure_ascii=False,indent=1),encoding='utf-8')
            except Exception as exc:self.append_log('Налаштування не збережено: '+str(exc))

        def tstrm_tab(self,frame):
            self.ps4_subtab=None
            self.tstrm_paks={}          # шлях PAK -> Pak (заголовок у пам'яті, для прев'ю й перевірки)
            self.tstrm_ids={}           # ID текстури -> шлях PAK
            self.ps4_status_cache=None  # ID -> стан витягнутих файлів (manifest.json)
            self.ps4_preview_token=0;self.ps4_preview_photo=None
            self.tstrm_quality=tk.StringVar(value='Звичайна')
            self.tstrm_inplace=tk.BooleanVar(value=False);self.tstrm_resize=tk.BooleanVar(value=False)
            self.tstrm_fresh=tk.BooleanVar(value=False);self.tstrm_mode=tk.StringVar(value='PNG + DDS')
            self.tab_header(frame,'PS4 TSTRM','PAK → PNG/DDS (повні mip, тайлінг знято) → правка → назад у PAK → «Перевірити PAK»')
            self.path_row(frame,'Результати',self.output,'dir')
            shortcuts=ttk.Frame(frame);shortcuts.pack(fill='x',pady=(0,6))
            ttk.Button(shortcuts,text='Каталог текстур',style='Accent.TButton',
                       command=lambda:self.tstrm_catalog_click(False)).pack(side='left',padx=(0,6))
            ttk.Button(shortcuts,text='Знайти написи',command=lambda:self.tstrm_catalog_click(True)).pack(side='left',padx=(0,6))
            ttk.Button(shortcuts,text='Додати PAK…',command=self.tstrm_add).pack(side='left',padx=(0,6))
            ttk.Button(shortcuts,text='Усі PAK із теки…',command=self.tstrm_add_folder).pack(side='left',padx=(0,6))
            b=ttk.Button(shortcuts,text='Перевірити PAK…',command=self.tstrm_verify_click);b.pack(side='left',padx=(0,6))
            Tooltip(b,'Перевірити зібраний PAK перед копіюванням у гру: структура, mip-ланцюжки, що саме змінено')
            self.tstrm_cancel_button=ttk.Button(shortcuts,text='Зупинити',command=self.tstrm_cancel_click,state='disabled')
            self.tstrm_cancel_button.pack(side='right')
            # Row 1: extraction. Row 2: injection. Short labels keep both rows inside 925 px at 125 % DPI.
            ex=ttk.LabelFrame(frame,text='Витягти з PAK',padding=(8,4));ex.pack(fill='x',pady=(0,5))
            self.action(ex,'Усе з доданих PAK',self.tstrm_extract_ready_all_click,'Витягти всі текстури з усіх доданих PAK у Результати/PS4_TSTRM_READY')
            b=ttk.Button(ex,text='Вибране / знайдене в каталозі',command=self.tstrm_extract_ready_selected_click);b.pack(side='left',padx=(0,8))
            Tooltip(b,'Витягти лише виділені рядки каталогу, а без виділення — усе, що відповідає фільтру')
            ttk.Label(ex,text='Формат:').pack(side='left')
            ttk.Combobox(ex,textvariable=self.tstrm_mode,values=('PNG + DDS','лише PNG','лише DDS'),state='readonly',width=11).pack(side='left',padx=(4,10))
            ttk.Button(ex,text='Індексувати (CSV)',command=self.tstrm_index_click).pack(side='left')
            inj=ttk.LabelFrame(frame,text='Назад у PAK',padding=(8,4));inj.pack(fill='x',pady=(0,5))
            self.tstrm_modified_button=ttk.Button(inj,text='Вставити змінені',style='Accent.TButton',command=self.tstrm_inject_modified_click)
            self.tstrm_modified_button.pack(side='left',padx=(0,6));self.actions.append(self.tstrm_modified_button)
            Tooltip(self.tstrm_modified_button,'Вставити у PAK усі PNG/DDS, які редагували після витягання (за manifest.json у Результати/PS4_TSTRM_READY)')
            b=ttk.Button(inj,text='Вибрати PNG/DDS…',command=self.tstrm_inject_files_click);b.pack(side='left',padx=(0,6))
            Tooltip(b,'Вибрати конкретні файли; ID текстури береться з назви файлу')
            b=ttk.Button(inj,text='Усі з теки…',command=self.tstrm_inject_dir_click);b.pack(side='left',padx=(0,10))
            Tooltip(b,'Узяти всі PNG/DDS з теки (рекурсивно); для одного ID PNG має пріоритет над DDS')
            ttk.Label(inj,text='Якість:').pack(side='left')
            ttk.Combobox(inj,textvariable=self.tstrm_quality,values=('Звичайна','Швидка'),state='readonly',width=9).pack(side='left',padx=(4,10))
            ttk.Checkbutton(inj,text='Свіжа копія',variable=self.tstrm_fresh).pack(side='left',padx=(0,8))
            ttk.Checkbutton(inj,text='В оригінальні PAK (бекап .orig)',variable=self.tstrm_inplace).pack(side='left',padx=(0,8))
            ttk.Checkbutton(inj,text='Інший розмір (експеримент)',variable=self.tstrm_resize).pack(side='left')
            ttk.Label(frame,text='PNG витягуються і вставляються з вертикальним переворотом (текст читається нормально); DDS — як у PAK, '
                'тобто догори дриґом. ID (16 символів) має лишатися в назві файлу. Зображення іншого розміру масштабується до оригіналу; '
                'з прапорцем «Інший розмір» текстура отримує нові розміри (степінь двійки) і PAK перебудовується — спершу перевір у грі одну. '
                'Без «В оригінальні PAK» змінені архіви з’являються в Результати/PS4_TSTRM_MOD; «Свіжа копія» починає їх з оригіналу. '
                'texconv.exe поруч зі скриптом вмикає якісніше кодування.',
                style='Muted.TLabel',wraplength=1100).pack(anchor='w',pady=(0,4))
            self.ps4_subtab=ttk.Notebook(frame);self.ps4_subtab.pack(fill='both',expand=True)
            catalog=ttk.Frame(self.ps4_subtab,padding=(6,8))
            sources=ttk.Frame(self.ps4_subtab,padding=(8,9))
            self.ps4_subtab.add(catalog,text='Каталог текстур')
            self.ps4_subtab.add(sources,text='Архіви та діагностика')
            filters=ttk.Frame(catalog);filters.pack(fill='x',pady=(0,6))
            ttk.Label(filters,text='Пошук').pack(side='left',padx=(0,6))
            self.ps4_search=tk.StringVar()
            ttk.Entry(filters,textvariable=self.ps4_search,width=28).pack(side='left',fill='x',expand=True,padx=(0,8))
            ttk.Label(filters,text='Архів').pack(side='left',padx=(0,5))
            self.ps4_archive=tk.StringVar(value='Усі')
            self.ps4_filter_box=ttk.Combobox(filters,textvariable=self.ps4_archive,values=('Усі',),width=14,state='readonly')
            self.ps4_filter_box.pack(side='left',padx=(0,7))
            self.ps4_only_logos=tk.BooleanVar(value=False)
            ttk.Checkbutton(filters,text='Написи / таблички',variable=self.ps4_only_logos).pack(side='left',padx=(0,7))
            self.ps4_only_changed=tk.BooleanVar(value=False)
            ttk.Checkbutton(filters,text='Лише змінені',variable=self.ps4_only_changed).pack(side='left')
            foot=ttk.Frame(catalog);foot.pack(side='bottom',fill='x',pady=(5,0))
            self.ps4_catalog_status=tk.StringVar(value='Завантажую TextureDictionaries.csv…')
            ttk.Label(foot,textvariable=self.ps4_catalog_status,style='Muted.TLabel').pack(side='left',fill='x',expand=True)
            ttk.Button(foot,text='Відкрити PNG / теку',command=self.ps4_open_selected).pack(side='right',padx=(5,0))
            ttk.Button(foot,text='Копіювати шлях',command=self.ps4_copy_paths).pack(side='right',padx=(5,0))
            ttk.Button(foot,text='Зберегти список',command=self.ps4_save_manifest).pack(side='right',padx=(5,0))
            ttk.Button(foot,text='Інший CSV…',command=self.tstrm_choose_dictionary).pack(side='right',padx=(5,0))
            body=ttk.Frame(catalog);body.pack(fill='both',expand=True)
            grid_host=ttk.Frame(body);grid_host.pack(side='left',fill='both',expand=True)
            side=ttk.Frame(body,width=272);side.pack(side='right',fill='y',padx=(8,0));side.pack_propagate(False)
            ttk.Label(side,text='Прев’ю (з PAK, менший mip)',style='Muted.TLabel').pack(anchor='w')
            self.ps4_canvas=tk.Canvas(side,width=264,height=264,bg='#39404b',highlightthickness=0)
            self.ps4_canvas.pack(fill='x',pady=(3,4))
            self.ps4_canvas.create_text(132,132,text='Додай PAK і вибери текстуру',fill='#eeeeee',width=240,justify='center')
            self.ps4_details=tk.StringVar(value='Обери рядок, щоб переглянути назву, формат і метадані ресурсу.')
            ttk.Label(side,textvariable=self.ps4_details,style='Caption.TLabel',wraplength=262,justify='left').pack(anchor='w',fill='x')
            columns=('dictionary','source','dimension','format','size','mips','state')
            self.ps4_tree=ttk.Treeview(grid_host,columns=columns,show='headings',selectmode='extended',height=8)
            for key,title,width,stretch in (
                ('dictionary','Архів',80,False),('source','Шлях текстури',420,True),
                ('dimension','Розмір',95,False),('format','Формат',74,False),
                ('size','Байтів',88,False),('mips','Mip',44,False),('state','Стан',74,False)):
                self.ps4_tree.heading(key,text=title)
                self.ps4_tree.column(key,width=width,minwidth=40,stretch=stretch,anchor='w' if key=='source' else 'center')
            self.ps4_tree.tag_configure('stripe',background='#F4F7FC')
            self.ps4_tree.tag_configure('absent',foreground='#9AA7B8')
            self.ps4_tree.tag_configure('changed',foreground='#A4531B')
            sv=ttk.Scrollbar(grid_host,orient='vertical',command=self.ps4_tree.yview)
            sh=ttk.Scrollbar(grid_host,orient='horizontal',command=self.ps4_tree.xview)
            self.ps4_tree.configure(yscrollcommand=sv.set,xscrollcommand=sh.set)
            grid_host.columnconfigure(0,weight=1);grid_host.rowconfigure(0,weight=1)
            self.ps4_tree.grid(row=0,column=0,sticky='nsew');sv.grid(row=0,column=1,sticky='ns');sh.grid(row=1,column=0,sticky='ew')
            source_toolbar=ttk.Frame(sources);source_toolbar.pack(fill='x',pady=(0,5))
            ttk.Label(source_toolbar,text='Файли TSTRM',style='Section.TLabel').pack(side='left')
            ttk.Button(source_toolbar,text='Додати файли…',command=self.tstrm_add).pack(side='right',padx=(5,0))
            ttk.Button(source_toolbar,text='Додати теку…',command=self.tstrm_add_folder).pack(side='right',padx=(5,0))
            ttk.Button(source_toolbar,text='Очистити',command=self.tstrm_clear).pack(side='right')
            commands=ttk.Frame(sources);commands.pack(side='bottom',fill='x',pady=(6,0))
            ttk.Button(commands,text='Діагностичний ZIP (старий інспектор)',command=self.tstrm_diagnostic_click).pack(side='left',padx=(0,6))
            ttk.Button(commands,text='Перевірити типи PAK',command=self.tstrm_probe_click).pack(side='left')
            self.tstrm_status=tk.StringVar(value='Додай *-tstrm.pak: каталог підтягнеться з CSV або прямо з PAK.')
            ttk.Label(sources,textvariable=self.tstrm_status,style='Muted.TLabel',wraplength=800).pack(side='bottom',fill='x',anchor='w',pady=(3,0))
            dictionary_row=ttk.Frame(sources);dictionary_row.pack(side='bottom',fill='x',pady=(6,0))
            ttk.Label(dictionary_row,text='Словник CSV:').pack(side='left',padx=(0,7))
            ttk.Entry(dictionary_row,textvariable=self.tstrm_dictionary).pack(side='left',fill='x',expand=True)
            ttk.Button(dictionary_row,text='Вибрати…',command=self.tstrm_choose_dictionary).pack(side='right',padx=(6,0))
            listboxframe=ttk.Frame(sources);listboxframe.pack(fill='both',expand=True)
            self.tstrm_list=tk.Listbox(listboxframe,height=3,font=(MONO_FONT,10),exportselection=False,borderwidth=0,
                        highlightthickness=1,highlightbackground='#D2DEED',background='#FFFFFF',foreground='#233C5B',
                        selectbackground='#D8E8FF',selectforeground='#0D315F')
            self.tstrm_list.pack(side='left',fill='both',expand=True)
            sb=ttk.Scrollbar(listboxframe,command=self.tstrm_list.yview)
            sb.pack(side='right',fill='y');self.tstrm_list.configure(yscrollcommand=sb.set)
            self.ps4_catalog_rows=[];self.ps4_filtered=[];self.ps4_filter_after=None
            def debounce(*_):
                if self.ps4_filter_after is not None:self.root.after_cancel(self.ps4_filter_after)
                self.ps4_filter_after=self.root.after(180,self.ps4_refresh)
            for var in (self.ps4_search,self.ps4_archive,self.ps4_only_logos,self.ps4_only_changed):var.trace_add('write',debounce)
            self.ps4_tree.bind('<<TreeviewSelect>>',self.ps4_selected)
            self.ps4_tree.bind('<Double-1>',lambda e:self.ps4_open_selected())
            self.tstrm_dictionary.trace_add('write',self.ps4_dictionary_changed)
            self.output.trace_add('write',lambda *_:self.ps4_update_states(reload=True))
            self.ps4_load_dictionary()

        def ps4_dictionary_changed(self,*unused):
            if hasattr(self,'ps4_tree'):self.ps4_load_dictionary()

        def ps4_load_dictionary(self):
            from Uncharted_PS4_Texture_Catalog import load_dictionary
            path=self.tstrm_dictionary.get().strip()
            try:
                rows=load_dictionary(path) if path else []
            except Exception as exc:
                rows=[]
                if hasattr(self,'ps4_catalog_status'):
                    self.ps4_catalog_status.set('CSV недоступний: '+str(exc))
            if not rows and self.tstrm_sources:
                try:rows=tex_backend().catalog_rows_from_paks(self.tstrm_sources)
                except Exception as exc:self.append_log('Каталог із PAK: '+str(exc))
            self.ps4_catalog_rows=rows
            self.ps4_refresh_archives()
            self.ps4_refresh()

        def ps4_refresh_archives(self):
            opts=['Усі']+(['Додані PAK'] if self.tstrm_ids else [])+sorted({r['dictionary'] for r in self.ps4_catalog_rows})
            self.ps4_filter_box.configure(values=opts)
            if self.ps4_archive.get() not in opts:self.ps4_archive.set('Додані PAK' if self.tstrm_ids else 'Усі')

        def ps4_states(self,reload=False):
            if reload or self.ps4_status_cache is None:
                try:self.ps4_status_cache=tex_backend().export_status(self.output.get())
                except Exception:self.ps4_status_cache={}
            return self.ps4_status_cache

        def ps4_state_of(self,ident):
            info=self.ps4_states().get(ident)
            if not info:return ''
            if info['modified']:return 'змінено'
            return 'PNG' if info['png'] else 'DDS'

        def ps4_update_states(self,reload=True):
            if not hasattr(self,'ps4_tree'):return
            states=self.ps4_states(reload=reload)
            ident=tex_backend().ident_from_path
            changed=0
            for i,r in enumerate(self.ps4_filtered):
                key=ident(r['path'])
                state=self.ps4_state_of(key) if key else ''
                if state=='змінено':changed+=1
                try:self.ps4_tree.set(str(i),'state',state)
                except Exception:pass
            total=sum(1 for v in states.values() if v['modified'])
            self.tstrm_modified_button.configure(text=f'Вставити змінені ({total})' if total else 'Вставити змінені')

        def ps4_refresh(self):
            if self.ps4_filter_after is not None:self.ps4_filter_after=None
            if not hasattr(self,'ps4_tree'):return
            tex=tex_backend();ident=tex.ident_from_path
            needle=self.ps4_search.get().strip().casefold()
            arc=self.ps4_archive.get();logos=self.ps4_only_logos.get();only_changed=self.ps4_only_changed.get()
            matches=[]
            for r in self.ps4_catalog_rows:
                key=ident(r['path'])
                if arc=='Додані PAK':
                    if key not in self.tstrm_ids:continue
                elif arc!='Усі' and r['dictionary']!=arc:continue
                if needle and needle not in r['source'].casefold() and needle not in r['path'].casefold():continue
                if logos and not tex.is_text_candidate(r):continue
                if only_changed and self.ps4_state_of(key)!='змінено':continue
                matches.append(r)
            self.ps4_filtered=matches
            tree=self.ps4_tree
            children=tree.get_children()
            if children:tree.delete(*children)
            for i,r in enumerate(matches):
                key=ident(r['path']);state=self.ps4_state_of(key) if key else ''
                tags=['stripe'] if i%2 else []
                if self.tstrm_ids and key not in self.tstrm_ids:tags.append('absent')
                if state=='змінено':tags.append('changed')
                tree.insert('','end',iid=str(i),values=(r['dictionary'],r['source'],f'{r["width"]}×{r["height"]}',
                            r['format'],f'{r["size"]:,}',r['mipCount'],state),tags=tuple(tags))
            absent=sum(1 for r in matches if self.tstrm_ids and ident(r['path']) not in self.tstrm_ids)
            note=f'  ·  сірим {absent} нема в доданих PAK' if absent else ''
            self.ps4_catalog_status.set(f'Знайдено: {len(matches):,} / {len(self.ps4_catalog_rows):,}{note}')
            self.ps4_update_states(reload=False)

        def ps4_selected(self,event=None):
            selections=self.ps4_tree.selection()
            if not selections:return
            try:r=self.ps4_filtered[int(selections[0])]
            except (IndexError,ValueError):return
            key=tex_backend().ident_from_path(r['path'])
            info=self.ps4_states().get(key) or {}
            where=('PNG: '+Path(info['png']).name) if info.get('png') else ('DDS: '+Path(info['dds']).name) if info.get('dds') else 'ще не витягнуто'
            self.ps4_details.set(f'{r["source"]}\n{r["width"]}×{r["height"]} · {r["format"]} · mip {r["mipCount"]}'
                f'{" · "+r["type"] if r.get("type") else ""}\nID {key}\n{where}')
            self.ps4_preview(key)

        def ps4_preview(self,ident):
            self.ps4_preview_token+=1;token=self.ps4_preview_token
            pak_path=self.tstrm_ids.get(ident)
            if not pak_path:
                self.ps4_show_preview((token,None,'Цієї текстури нема в доданих PAK' if self.tstrm_ids else 'Додай *-tstrm.pak, щоб бачити прев’ю'))
                return
            pak=self.tstrm_paks.get(pak_path);events=self.events
            def work():
                try:
                    from PIL import Image as _Image
                    t=pak.by_id(ident)
                    img=tex_backend().preview_image(pak,t,max_px=256)
                    if img.mode=='RGBA':
                        bg=_Image.new('RGBA',img.size,(57,64,75,255));bg.alpha_composite(img);img=bg
                    img.thumbnail((256,256))
                    events.put(('ps4_preview',(token,img.convert('RGB'),None)))
                except Exception as exc:events.put(('ps4_preview',(token,None,str(exc))))
            threading.Thread(target=work,daemon=True).start()

        def ps4_show_preview(self,payload):
            token,img,error=payload
            if token!=self.ps4_preview_token:return
            self.ps4_canvas.delete('all')
            if error:
                self.ps4_canvas.create_text(132,132,text=error,fill='white',width=240,justify='center');return
            from PIL import ImageTk
            self.ps4_preview_photo=ImageTk.PhotoImage(img,master=self.root)
            self.ps4_canvas.create_image(132,132,image=self.ps4_preview_photo)

        def ps4_open_selected(self):
            selections=self.ps4_tree.selection()
            if not selections:
                messagebox.showinfo('Каталог','Вибери текстуру.',parent=self.root);return
            r=self.ps4_filtered[int(selections[0])]
            info=self.ps4_states().get(tex_backend().ident_from_path(r['path'])) or {}
            target=info.get('png') or info.get('dds')
            if not target:
                messagebox.showinfo('Каталог','Цю текстуру ще не витягнуто.',parent=self.root);return
            self.open_path(target)

        def open_path(self,path):
            path=str(path)
            if sys.platform=='win32':os.startfile(path)
            elif sys.platform=='darwin':subprocess.Popen(['open',path])
            else:subprocess.Popen(['xdg-open',path])

        def ps4_copy_paths(self):
            indexes=self.ps4_tree.selection()
            if not indexes:
                messagebox.showinfo('Каталог','Вибери один або кілька ресурсів.',parent=self.root);return
            paths=[self.ps4_filtered[int(i)]['source'] for i in indexes]
            self.root.clipboard_clear();self.root.clipboard_append('\n'.join(paths))
            self.ps4_catalog_status.set(f'Скопійовано {len(paths)} шляхів.')

        def ps4_save_manifest(self):
            rows=[self.ps4_filtered[int(i)] for i in self.ps4_tree.selection()] or self.ps4_filtered
            if not rows:
                messagebox.showinfo('Каталог','Немає рядків для збереження.',parent=self.root);return
            target=filedialog.asksaveasfilename(parent=self.root,title='Зберегти список ресурсів',
                       initialfile='Uncharted_PS4_Texture_Manifest.csv',defaultextension='.csv',filetypes=[('CSV','*.csv')])
            if not target:return
            import csv
            from Uncharted_PS4_Texture_Catalog import COLUMNS
            with open(target,'w',encoding='utf-8-sig',newline='') as f:
                writer=csv.DictWriter(f,fieldnames=COLUMNS,extrasaction='ignore')
                writer.writeheader();writer.writerows(rows)
            self.ps4_catalog_status.set('Збережено: '+str(target))

        def tstrm_push(self,paths,switch=True,quiet=False):
            existing={str(Path(p).resolve()).casefold() for p in self.tstrm_sources}
            count=0;errors=[]
            for v in paths:
                path=Path(v).expanduser().resolve()
                if path.suffix.lower()!='.pak' or not path.is_file():continue
                if str(path).casefold() in existing:continue
                try:pak=tex_backend().Pak(path)
                except Exception as exc:errors.append(f'{path.name}: {exc}');continue
                self.tstrm_sources.append(str(path));self.tstrm_list.insert('end',str(path));count+=1
                existing.add(str(path).casefold());self.tstrm_paks[str(path)]=pak
                for t in pak.textures:self.tstrm_ids.setdefault(t.ident,str(path))
            if errors:self.append_log('Не PS4 TSTRM:\n'+'\n'.join(errors))
            if count and not self.tstrm_dictionary.get():
                found=tstrm_backend().find_dictionary_near(self.tstrm_sources)
                if found:self.tstrm_dictionary.set(str(found))
            if count:
                if not self.ps4_catalog_rows:self.ps4_load_dictionary()
                else:self.ps4_refresh_archives()
                self.ps4_archive.set('Додані PAK');self.ps4_refresh()
                self.settings_save()
            if switch and count:
                self.tabs.select(4)
                if self.ps4_subtab:self.ps4_subtab.select(0)
            if not quiet:
                self.tstrm_status.set(f'Додано {count}. Усього PS4 PAK: {len(self.tstrm_sources)}, текстур: {len(self.tstrm_ids)}.'
                                      +(f' Пропущено (не TSTRM): {len(errors)}.' if errors else ''))
            return count

        def tstrm_add(self):
            if self.busy:return
            paths=filedialog.askopenfilenames(parent=self.root,title='PS4 TSTRM .pak',filetypes=[('PS4 PAK','*.pak'),('Усі файли','*.*')])
            if paths:self.tstrm_push(paths)

        def tstrm_add_folder(self):
            if self.busy:return
            folder=filedialog.askdirectory(parent=self.root,title='Тека з PS4 TSTRM')
            if not folder:return
            paths=sorted(p for p in Path(folder).rglob('*.pak') if is_ps4_stream(p))
            self.tstrm_push(paths)
            if not paths:messagebox.showinfo('PS4 TSTRM','У цій теці та підтеках немає *-tstrm*.pak.',parent=self.root)

        def tstrm_clear(self):
            if self.busy:return
            self.tstrm_sources.clear();self.tstrm_list.delete(0,'end');self.tstrm_paks.clear();self.tstrm_ids.clear()
            self.ps4_refresh_archives();self.ps4_refresh();self.settings_save()
            self.tstrm_status.set('Список очищено.')

        def tstrm_choose_dictionary(self):
            if self.busy:return
            result=filedialog.askopenfilename(parent=self.root,title='TextureDictionaries.csv',filetypes=[('CSV','*.csv'),('Усі файли','*.*')])
            if result:self.tstrm_dictionary.set(result)

        def tstrm_catalog_click(self,focus_logos=False):
            self.tabs.select(4);self.ps4_subtab.select(0)
            self.ps4_only_logos.set(bool(focus_logos));self.ps4_refresh()
            if not self.ps4_catalog_rows:
                messagebox.showinfo('Каталог PS4','Додай *-tstrm.pak або вибери TextureDictionaries.csv у вкладці «Архіви та діагностика».',parent=self.root)
            else:self.ps4_tree.focus_set()

        def tstrm_index_click(self):
            if not self.tstrm_sources:
                messagebox.showinfo('PS4 TSTRM','Додай оригінальні файли *-tstrm.pak.',parent=self.root);return
            paths=list(self.tstrm_sources);out=self.output.get()
            self.run('Індексую PS4 TSTRM…',lambda:tex_backend().write_index_csv(paths,out))

        def tstrm_cancel_click(self):
            self.tstrm_cancel_event.set()
            self.status.set('Зупиняю після поточної текстури, зберігаю вже готове…')
            self.tstrm_cancel_button.configure(state='disabled')

        def _tstrm_selected_paths(self):
            """ID (16 hex) вибраних або відфільтрованих текстур каталогу."""
            ident=tex_backend().ident_from_path
            selection=self.ps4_tree.selection()
            if selection:rows=[self.ps4_filtered[int(i)] for i in selection]
            elif self.ps4_search.get().strip() or self.ps4_only_logos.get() or self.ps4_only_changed.get() or self.ps4_archive.get()!='Усі':
                rows=list(self.ps4_filtered)
            else:return []
            return [x for x in (ident(r['path']) for r in rows) if x]

        def _tstrm_progress(self,done,total,name):
            self.events.put(('tstrm_progress',(done,total,name)))

        def _tstrm_extract(self,label,ids):
            mode=self.tstrm_mode.get();png=mode!='лише DDS';dds=mode!='лише PNG'
            sources=list(self.tstrm_sources);out=self.output.get()
            self.tstrm_cancel_event.clear();self.tstrm_cancel_button.configure(state='normal')
            self.run(label,lambda:tex_backend().extract_paks(sources,out,ids=ids,png=png,dds=dds,
                        progress=self._tstrm_progress,cancelled=self.tstrm_cancel_event.is_set))

        def _tstrm_inject(self,files):
            if not files:return
            sources=list(self.tstrm_sources);out=self.output.get()
            inplace=self.tstrm_inplace.get();fast=self.tstrm_quality.get()=='Швидка'
            resize=self.tstrm_resize.get();fresh=self.tstrm_fresh.get()
            if inplace and not messagebox.askyesno('PS4 TSTRM',
                    'Записати зміни прямо в оригінальні PAK? Поруч один раз створиться копія <назва>.pak.orig для відкоту.',parent=self.root):
                return
            if resize and not messagebox.askyesno('PS4 TSTRM',
                    'Зміна розміру текстур — експериментальна: запис у PAK і сам потік перебудовуються, '
                    'а головний PAK рівня (не tstrm) може містити власні розміри текстури. Продовжити?',parent=self.root):
                return
            self.tstrm_cancel_event.clear();self.tstrm_cancel_button.configure(state='normal')
            self.run(f'Кодую та вставляю {len(files)} текстур у PAK…',
                lambda:tex_backend().inject_paks(sources,files,out_root=out,inplace=inplace,fast=fast,allow_resize=resize,
                        fresh_copy=fresh,progress=self._tstrm_progress,cancelled=self.tstrm_cancel_event.is_set))

        def _tstrm_need_sources(self):
            if self.tstrm_sources:return True
            messagebox.showinfo('PS4 TSTRM','Спершу додай оригінальні *-tstrm.pak, у які вставляти.',parent=self.root)
            return False

        def tstrm_inject_files_click(self):
            if self.busy or not self._tstrm_need_sources():return
            files=filedialog.askopenfilenames(parent=self.root,title='PNG або DDS з ID текстури в назві',
                  initialdir=str(Path(self.output.get())/'PS4_TSTRM_READY'),
                  filetypes=[('Зображення','*.png *.dds *.tga *.bmp *.jpg'),('Усі файли','*.*')])
            self._tstrm_inject([str(f) for f in files])

        def tstrm_inject_dir_click(self):
            if self.busy or not self._tstrm_need_sources():return
            start=Path(self.output.get())/'PS4_TSTRM_READY'
            folder=filedialog.askdirectory(parent=self.root,title='Тека з відредагованими PNG/DDS',
                   initialdir=str(start if start.is_dir() else self.output.get()))
            if not folder:return
            chosen=tex_backend().collect_image_files([folder])   # PNG має пріоритет над DDS того ж ID
            if not chosen:
                messagebox.showinfo('PS4 TSTRM','У теці немає PNG/DDS з ID текстури в назві.',parent=self.root);return
            if not messagebox.askyesno('PS4 TSTRM',f'Знайдено {len(chosen)} файлів. Вставити всі?',parent=self.root):return
            self._tstrm_inject([str(f) for f in chosen])

        def tstrm_inject_modified_click(self):
            if self.busy or not self._tstrm_need_sources():return
            files=tex_backend().modified_images(self.output.get())
            if not files:
                messagebox.showinfo('PS4 TSTRM','Немає PNG/DDS, змінених після витягання (дивлюсь Результати/PS4_TSTRM_READY).',parent=self.root);return
            if not messagebox.askyesno('PS4 TSTRM',f'Змінених файлів: {len(files)}. Вставити їх у PAK?',parent=self.root):return
            self._tstrm_inject(files)

        def tstrm_verify_click(self):
            if self.busy:return
            start=Path(self.output.get())/'PS4_TSTRM_MOD'
            path=filedialog.askopenfilename(parent=self.root,title='Який PAK перевірити',
                 initialdir=str(start if start.is_dir() else self.output.get()),filetypes=[('PS4 PAK','*.pak'),('Усі файли','*.*')])
            if path:self._tstrm_verify(path)

        def _tstrm_verify(self,path):
            name=Path(path).name.casefold()
            original=next((p for p in self.tstrm_sources if Path(p).name.casefold()==name and Path(p).resolve()!=Path(path).resolve()),None)
            if not original:
                orig=Path(path).with_name(Path(path).name+'.orig')
                if orig.is_file():original=str(orig)
            def work():
                r=tex_backend().verify_pak(path,original,progress=self._tstrm_progress)
                if not r['ok']:r['message']+='  ⚠ Не копіюй у гру. Проблеми — у «Деталі виконання».'
                elif original:r['message']+='  Порівняно з '+Path(original).name+'.'
                else:r['message']+='  (Оригінал для порівняння не знайдено: додай його до списку PAK.)'
                return r
            self.run('Перевіряю PAK…',work)

        def tstrm_probe_click(self):
            if not self.tstrm_sources:
                messagebox.showinfo('PS4 TSTRM','Спершу додай файли.',parent=self.root);return
            lines=[]
            for p in self.tstrm_sources:
                try:
                    x=tstrm_backend().preview_one(p)
                    lines.append(f'{x["file"]}: {x["size"]:,} Б · {x["profile"]}\n  {x["first_32_hex"]}')
                except Exception as exc:lines.append(Path(p).name+': '+str(exc))
            self.tstrm_status.set(f'Проаналізовано файлів: {len(self.tstrm_sources)}. Деталі — у журналі.')
            self.append_log('PS4 TSTRM:\n'+'\n'.join(lines))
            self.toggle_log() if not self.log_visible else None

        def tstrm_diagnostic_click(self):
            if not self.tstrm_sources:
                if self.ps4_subtab:self.ps4_subtab.select(1)
                messagebox.showinfo('PS4 TSTRM','Спершу додай файли.',parent=self.root);return
            paths=list(self.tstrm_sources);folder=self.output.get();dictionary=self.tstrm_dictionary.get().strip()
            self.run('Створюю діагностику потокових PS4 PAK…',lambda:run_tstrm_diagnostic(paths,folder,dictionary))

        def tstrm_extract_ready_all_click(self):
            if self.busy:return
            if not self.tstrm_sources:
                self.tstrm_add_folder()
                if not self.tstrm_sources:return
            self._tstrm_extract('Розпаковую ВСІ TSTRM…',None)

        def tstrm_extract_ready_selected_click(self):
            if self.busy:return
            if not self.tstrm_sources:
                messagebox.showinfo('PS4 TSTRM','Додай оригінальні файли *-tstrm.pak.',parent=self.root);return
            ids=self._tstrm_selected_paths()
            if not ids:
                messagebox.showinfo('PS4 TSTRM','Вибери текстури в каталозі або застосуй фільтр; для всього є «Усе з доданих PAK».',parent=self.root);return
            self._tstrm_extract(f'Витягаю {len(ids)} текстур…',ids)

        def pak_tab(self,frame):
            self.tab_header(frame,'PS3 PAK','Uncharted 1 (PS3): перегляд та витягування текстур із PAK')
            ttk.Label(frame,text='Профіль 0xA79: 0x47/0x48 = BC1, 0x53 = BC5. Рекомендовано Morton. Ці PAK містять переважно зменшені mip (до 64×64); повнорозмірні зображення тут не відновлюються.',
                      style='Muted.TLabel',wraplength=830).pack(anchor='w',pady=(0,8))
            group=ttk.LabelFrame(frame,text='Архіви .pak',padding=7);group.pack(fill='x')
            r=ttk.Frame(group);r.pack(fill='x')
            self.pak_files=tk.Listbox(r,height=3,exportselection=False,font=(MONO_FONT,10))
            self.pak_files.pack(side='left',fill='both',expand=True)
            self.pak_files.bind('<<ListboxSelect>>',self.pak_source_selected)
            sb=ttk.Scrollbar(r,command=self.pak_files.yview);sb.pack(side='right',fill='y')
            self.pak_files.configure(yscrollcommand=sb.set)
            r=ttk.Frame(group);r.pack(fill='x',pady=(6,0))
            ttk.Button(r,text='Додати PAK…',command=self.pak_add).pack(side='left',padx=(0,6))
            ttk.Button(r,text='Вилучити зі списку',command=self.pak_remove).pack(side='left',padx=(0,6))
            self.action(r,'Переглянути склад',self.pak_inspect_click)
            self.action(r,'Витягти всі архіви',self.pak_extract_all_click)
            r=ttk.Frame(frame);r.pack(fill='x',pady=(7,2))
            ttk.Label(r,text='Папка результатів:',width=19).pack(side='left')
            ttk.Entry(r,textvariable=self.output).pack(side='left',fill='x',expand=True,padx=(0,6))
            ttk.Button(r,text='Вибрати…',command=self.pak_pick_folder).pack(side='left')
            ttk.Checkbutton(frame,text='Також зберігати повні RAM/VRAM-дампи (значно більше місця)',
                            variable=self.pak_include_ram).pack(anchor='w',pady=(2,6))
            modes=ttk.Frame(frame);modes.pack(fill='x',pady=(0,5))
            ttk.Label(modes,text='Розкладка BC:',width=19).pack(side='left')
            layout_choice=ttk.Combobox(modes,textvariable=self.pak_layout,state='readonly',width=29,
                values=['Порівняти (обидва)','Лінійна (без swizzle)','Morton (PS3 BC-блоки)'])
            layout_choice.pack(side='left')
            layout_choice.bind('<<ComboboxSelected>>',self.pak_layout_changed)
            ttk.Label(modes,text='Рекомендовано Morton + правильний BC1',style='Muted.TLabel').pack(side='left',padx=12)
            find=ttk.Frame(frame);find.pack(fill='x',pady=(0,4))
            ttk.Label(find,text='Пошук текстур:',width=19).pack(side='left')
            ttk.Entry(find,textvariable=self.pak_search).pack(side='left',fill='x',expand=True)
            self.pak_search.trace_add('write',lambda *args:self.pak_update_table())
            ttk.Checkbutton(find,text='Лише можливі написи',variable=self.pak_names_only,
                            command=self.pak_update_table).pack(side='left',padx=(8,0))
            self.pak_counter=ttk.Label(find,text='0 / 0',style='Muted.TLabel')
            self.pak_counter.pack(side='right',padx=(10,0))
            content=ttk.Frame(frame);content.pack(fill='both',expand=True,pady=(3,0))
            left=ttk.Frame(content);left.pack(side='left',fill='both',expand=True)
            self.pak_table=ttk.Treeview(left,columns=('resource','size','codec'),show='headings',
                                        height=11,selectmode='browse')
            self.pak_table.heading('resource',text='Ресурс (шлях)')
            self.pak_table.heading('size',text='Розмір')
            self.pak_table.heading('codec',text='Формат')
            self.pak_table.column('resource',width=390,minwidth=180)
            self.pak_table.column('size',width=100,minwidth=85,stretch=False,anchor='center')
            self.pak_table.column('codec',width=74,minwidth=60,stretch=False)
            self.pak_table.pack(side='left',fill='both',expand=True)
            sb=ttk.Scrollbar(left,orient='vertical',command=self.pak_table.yview)
            sb.pack(side='right',fill='y');self.pak_table.configure(yscrollcommand=sb.set)
            self.pak_table.bind('<<TreeviewSelect>>',self.pak_selected)
            right=ttk.Frame(content,width=285,height=365);right.pack(side='right',fill='y',padx=(10,0))
            right.pack_propagate(False)
            ttk.Label(right,text='Перегляд текстури',style='Muted.TLabel').pack(anchor='w')
            self.pak_canvas=tk.Canvas(right,width=264,height=226,bg='#39404b',highlightthickness=0)
            self.pak_canvas.pack(fill='x',pady=(4,5))
            self.pak_canvas.create_text(132,113,text='Вибери текстуру зі списку',fill='#eeeeee',tag='notice')
            self.pak_details=ttk.Label(right,text='—',style='Muted.TLabel',wraplength=260,justify='left')
            self.pak_details.pack(anchor='w',fill='x')
            controls=ttk.Frame(frame);controls.pack(fill='x',pady=(8,0))
            self.action(controls,'Витягти вибрану текстуру',self.pak_extract_one_click)
            ttk.Button(controls,text='Відкрити теку PAK',command=self.pak_open_folder).pack(side='left')
            ttk.Label(frame,text='Оригінальні PAK не змінюються. PNG/DDS — декодовані зменшені mip, не повні текстури гри.',
                      style='Muted.TLabel').pack(anchor='w',pady=(5,0))

        def pak_pick_folder(self):
            if self.busy:return
            p=filedialog.askdirectory(parent=self.root,title='Папка результатів PAK')
            if p:self.output.set(p)

        def pak_add(self):
            if self.busy:return
            new=filedialog.askopenfilenames(parent=self.root,title='Вибери один або кілька PAK',
                 filetypes=[('Архіви PAK','*.pak'),('Усі файли','*.*')])
            # PS4 TSTRM is NOT PS3 PAK. Route it before applying the 0xA79 decoder.
            tstrm=[p for p in new if is_ps4_stream(p)]
            if tstrm:
                self.tstrm_push(tstrm)
                messagebox.showinfo('PS4 TSTRM',f'{len(tstrm)} PS4 потокових PAK додано до вкладки «PS4 TSTRM». '
                    'Поточний формат ще не декодовано: спершу створи діагностичний ZIP.',parent=self.root)
            existing={str(Path(p).resolve()).casefold() for p in self.pak_sources}
            for x in new:
                if is_ps4_stream(x):continue
                p=str(Path(x).resolve())
                if p.casefold() not in existing:
                    self.pak_sources.append(p);existing.add(p.casefold());self.pak_files.insert('end',p)
            if self.pak_sources and not self.pak_files.curselection():
                self.pak_files.selection_set(0);self.pak_source_selected()

        def pak_remove(self):
            if self.busy:return
            indices=self.pak_files.curselection()
            if not indices:return
            for i in reversed(indices):
                self.pak_files.delete(i);del self.pak_sources[i]
            self.pak_current.set('');self.pak_reset_catalog()
            if self.pak_sources:
                self.pak_files.selection_set(min(indices[0],len(self.pak_sources)-1))
                self.pak_source_selected()

        def pak_source_selected(self,event=None):
            if self.busy:return
            selection=self.pak_files.curselection()
            if not selection:return
            src=self.pak_sources[selection[0]]
            if self.pak_current.get()!=src:
                self.pak_current.set(src);self.pak_reset_catalog()

        def pak_reset_catalog(self):
            self.pak_rows=[];self.pak_snapshot=None;self.pak_preview_token+=1
            if hasattr(self,'pak_table'):self.pak_update_table()
            if hasattr(self,'pak_canvas'):
                self.pak_canvas.delete('all');self.pak_preview_photo=None
                self.pak_canvas.create_text(132,113,text='Натисни «Переглянути склад»',fill='white')
                self.pak_details.configure(text='—')

        def pak_layout_name(self):
            return {'Порівняти (обидва)':'compare',
                'Лінійна (без swizzle)':'linear',
                'Morton (PS3 BC-блоки)':'morton'}.get(self.pak_layout.get(),'morton')

        def pak_layout_changed(self,event=None):
            if self.pak_table.selection() and self.pak_snapshot:
                self.pak_selected()

        def pak_inspect_click(self):
            source=self.pak_current.get()
            if not source:
                messagebox.showinfo('PS3 PAK','Спочатку додай архів і вибери його зі списку.',parent=self.root);return
            self.run('Читаю таблицю ресурсів PAK…',lambda:pak_inspect(source))

        def pak_extract_all_click(self):
            paths=list(self.pak_sources);output=self.output.get();ram=self.pak_include_ram.get();layout=self.pak_layout_name()
            streamed=[p for p in paths if is_ps4_stream(p)]
            if streamed:
                self.pak_sources=[p for p in self.pak_sources if not is_ps4_stream(p)]
                self.pak_files.delete(0,'end')
                for p in self.pak_sources:self.pak_files.insert('end',p)
                self.tstrm_push(streamed)
                messagebox.showinfo('PS4 TSTRM','Потокові файли перенесено до вкладки «PS4 TSTRM».',parent=self.root)
                return
            if not paths:
                messagebox.showinfo('PS3 PAK','Додай хоча б один PAK.',parent=self.root);return
            self.run('Витягую ресурси PS3 PAK…',lambda:pak_export_all(paths,output,ram,layout))

        def pak_extract_one_click(self):
            selected=self.pak_table.selection()
            if not selected or not self.pak_snapshot:
                messagebox.showinfo('PS3 PAK','Спочатку проаналізуй архів і вибери текстуру.',parent=self.root);return
            row=self.pak_rows[int(selected[0])];src=self.pak_snapshot['pak_source']
            name=row['resource'];out=self.output.get();layout=self.pak_layout_name()
            self.run('Експортую вибрану текстуру…',lambda:pak_export_one(src,out,name,layout))

        def pak_update_table(self):
            if not hasattr(self,'pak_table'):return
            selection=self.pak_table.selection()
            old=int(selection[0]) if selection else None
            self.pak_table.delete(*self.pak_table.get_children())
            q=self.pak_search.get().casefold().strip()
            only=self.pak_names_only.get()
            found=0
            for i,row in enumerate(self.pak_rows):
                if q and q not in row['resource'].casefold():continue
                if only and not re.search(r'(sign|label|logo|title|letter|intro|font|poster|decal|text)',
                                     row['resource'],re.I):continue
                self.pak_table.insert('','end',iid=str(i),values=(
                    row['resource'],f"{row['width']}×{row['height']}",row['compression']))
                found+=1
            self.pak_counter.configure(text=f'{found} / {len(self.pak_rows)}')
            if old is not None and self.pak_table.exists(str(old)):
                self.pak_table.selection_set(str(old))

        def pak_selected(self,event=None):
            if not self.pak_snapshot:return
            selected=self.pak_table.selection()
            if not selected:return
            index=int(selected[0]);row=self.pak_rows[index]
            snap=self.pak_snapshot
            self.pak_details.configure(text=(f"{row['width']}×{row['height']} · {row['compression']}\n"
                f"VRAM: 0x{row['vram_offset']:08X}\n"
                f"Займає: {row['vram_allocation']:,} Б\n"
                f"Morton — рекомендовано; порівняння: зліва лінійна, справа Morton"))
            self.pak_preview_token+=1;token=self.pak_preview_token
            self.pak_canvas.delete('all');self.pak_preview_photo=None
            self.pak_canvas.create_text(132,113,text='Обробляю прев’ю…',fill='white')
            layout=self.pak_layout_name()
            def preview():
                try:
                    backend=pak_backend()
                    if backend.Image is None:raise ValueError('Для PNG-перегляду встанови Pillow.')
                    raw=snap['pak_buffer'];offset=row['vram_absolute_offset']
                    size=row['estimated_top_mip_bytes']
                    raw_img=raw[offset:offset+size]
                    def render(mode):
                        return backend.png_decode(row['width'],row['height'],raw_img,
                                                   int(row['format_code'],16),mode)
                    if layout=='compare':
                        lin=render('linear').convert('RGBA');mort=render('morton').convert('RGBA')
                        sample=backend.Image.new('RGBA',(lin.width*2+8,max(lin.height,mort.height)),(45,45,45,255))
                        sample.paste(lin,(0,0));sample.paste(mort,(lin.width+8,0));image=sample
                    else:
                        image=render(layout)
                    if image.width<254 and image.height<214:
                        factor=min(254/image.width,214/image.height)
                        if factor>1:
                            filt=getattr(backend.Image,'Resampling',backend.Image).NEAREST
                            image=image.resize((max(1,round(image.width*factor)),
                                                max(1,round(image.height*factor))),filt)
                    else:
                        image.thumbnail((254,214))
                    self.events.put(('pak_preview',(token,image,None)))
                except Exception as exc:self.events.put(('pak_preview',(token,None,str(exc))))
            threading.Thread(target=preview,daemon=True).start()

        def pak_show_preview(self,payload):
            token,img,error=payload
            if token!=self.pak_preview_token:return
            self.pak_canvas.delete('all')
            if error:
                self.pak_canvas.create_text(132,113,text=error,fill='white',width=245)
                return
            from PIL import ImageTk
            self.pak_preview_photo=ImageTk.PhotoImage(img,master=self.root)
            self.pak_canvas.create_image(132,113,image=self.pak_preview_photo)

        def pak_open_folder(self):
            path=Path(self.output.get())/'PS3_PAK'
            if not path.is_dir():
                messagebox.showinfo('PS3 PAK','Спершу експортуй текстури.',parent=self.root);return
            if sys.platform=='win32':os.startfile(str(path))
            elif sys.platform=='darwin':subprocess.Popen(['open',str(path)])
            else:subprocess.Popen(['xdg-open',str(path)])

        def scan_psarcs(self):
            try:
                paths=game_psarc_files(self.game.get(),self.edition())
                require(paths,'У папці вибраної гри не знайдено .psarc')
                mapping={}
                for p in paths:
                    segments=p.parts
                    pos=next((i for i,x in enumerate(segments) if x.casefold()==game_data_dir(self.edition())),None)
                    label='/'.join(segments[pos+1:]) if pos is not None else p.name
                    if label in mapping:label=str(p)
                    mapping[label]=p
                self.available_psarcs=mapping
                self.arc_combo.configure(values=list(mapping))
                current=Path(self.arc.get()).expanduser()
                label=next((k for k,p in mapping.items() if p==current.resolve()),None)
                if label is None:label=next(iter(mapping))
                self.arc_kind.set(label)
                self.update_archive_path()
                self.status.set(f'Uncharted {self.edition()}: знайдено {len(mapping)} PSARC.')
            except Exception as exc:
                messagebox.showerror('Пошук PSARC',str(exc),parent=self.root)

        def show_archive_catalog(self):
            if not hasattr(self,'arc_table'):return
            rows=[r for r in self.catalog_rows if self.arc_filter.get().casefold().strip() in r['name'].casefold()]
            self.arc_table.delete(*self.arc_table.get_children())
            for r in rows:
                size=r['bytes']
                display=(f'{size / 1048576:.1f} МіБ' if size>=1048576 else
                         f'{size / 1024:.1f} КіБ' if size>=1024 else str(size)+' Б')
                self.arc_table.insert('', 'end',iid=str(r['index']),
                                      values=(r['name'],display,r['kind']))
            self.arc_count.configure(text=f'{len(rows)} / {len(self.catalog_rows)}')

        def archive_inspect_click(self):
            path=self.arc.get();game=self.edition()
            self.run('Читаю каталог PSARC…',lambda:asset_workflow(
                verify_psarc_game(path,game),None,None,'list'))

        def archive_extract_all_click(self):
            """One-click extraction of every entry from the currently selected PSARC.

            Unlike the generic Execute command, this ignores the texture filter,
            archive table selection and the current extract/repack mode.
            """
            path=self.arc.get();game=self.edition();out=self.output.get()
            self.run('Витягую всі файли вибраного PSARC…',lambda:extract_assets_psarc(
                verify_psarc_game(path,game),game_workspace(out,game),False,None))

        def archive_extract_one_click(self):
            chosen=self.arc_table.selection()
            if not chosen:
                messagebox.showinfo('Ресурс','Спочатку натисни «Переглянути склад» і вибери файл зі списку.',parent=self.root)
                return
            name=self.arc_table.item(chosen[0],'values')[0]
            path=self.arc.get();game=self.edition();out=self.output.get()
            self.run('Витягую один ресурс…',lambda:extract_assets_psarc(
                verify_psarc_game(path,game),game_workspace(out,game),False,name))

        def output_changed(self,*unused):
            root=self.output.get()
            for game in GAME_LABELS:
                old=game_workspace(self.previous_output_root,game)/'translations'
                new=game_workspace(root,game)/'translations'
                if self.saved_translations[game]==str(old):
                    self.saved_translations[game]=str(new)
                    if self.edition()==game and self.jsondir.get()==str(old):
                        self.jsondir.set(str(new))
            self.previous_output_root=root
            if getattr(self,'ga_box',None) is not None and hasattr(self.ga_box,'set_output'):
                self.ga_box.set_output(str(Path(root)/'golden_abyss'))

        def edition(self):
            if self.selected_game.get()==GA_ENTRY:return getattr(self,'last_game',1)
            return game_number(self.selected_game.get())

        def edition_changed(self,event=None):
            if self.selected_game.get()==GA_ENTRY:
                self.set_ga_mode(True)
                self.status.set('Uncharted: Golden Abyss (PS Vita): переклад, автоматичні шрифти, встановлення в Project Nativ.')
                return
            if self.ga_mode:self.set_ga_mode(False)
            previous=getattr(self,'last_game',1)
            self.saved_translations[previous]=self.jsondir.get()
            current=self.edition()
            self.last_game=current
            self.jsondir.set(self.saved_translations[current])
            self.font_asset.set('game3' if current==1 else 'main')
            self.available_psarcs={}
            self.arc_combo.configure(values=['core.psarc','data.psarc'])
            self.arc_kind.set('core.psarc')
            self.update_archive_path()
            self.status.set(GAME_LABELS[current]+': вибрано окремий набір архівів і перекладів.')

        def update_archive_path(self):
            if not hasattr(self,'arc'):return
            game=self.edition()
            selected=self.arc_kind.get()
            if selected in self.available_psarcs:
                path=self.available_psarcs[selected]
            elif selected in ('core.psarc','data.psarc'):
                base=Path(self.game.get()).expanduser()
                path=base/game_data_dir(game)/('build/main/core.psarc' if selected=='core.psarc' else 'data.psarc')
                try:path=resolve_game_archive(base,game,selected)
                except (ValueError,FileNotFoundError,OSError):pass
            else:return
            self.arc.set(str(path))
            self.catalog_rows=[]
            if hasattr(self,'arc_table'):self.show_archive_catalog()

        def scan_fonts(self):
            try:
                data=resolve_game_archive(self.game.get(),self.edition(),'data.psarc')
                choices=font_pairs(data)
                require(choices,'У data.psarc не знайдено жодної пари FNT + _00.tga')
                self.font_combo.configure(values=choices)
                if self.font_asset.get() not in choices:
                    preferred='game3' if self.edition()==1 else 'main'
                    self.font_asset.set(preferred if preferred in choices else choices[0])
                self.status.set(f'Шрифти Uncharted {self.edition()}: '+', '.join(choices))
            except Exception as error:
                messagebox.showerror('Шрифти',str(error),parent=self.root)

        def export_click(self):
            game=self.edition();location=self.game.get();folder=self.jsondir.get();lang=self.lang.get()
            self.run('Зіставляю EN і UK вибраної гри…',lambda:export_translations(
                resolve_game_archive(location,game,'core.psarc'),folder,lang))

        def text_click(self):
            game=self.edition();location=self.game.get();folder=self.jsondir.get();out=self.output.get()
            lang=self.lang.get();strict=self.strict.get();install=self.install.get()
            self.run('Збираю та перевіряю core.psarc…',lambda:build_game_text(location,game,folder,out,lang,strict,install))

        def font_click(self):
            try:size=self.size.get()
            except tk.TclError:messagebox.showerror('Розмір','Введи ціле число.',parent=self.root);return
            location=self.game.get();game=self.edition();source=self.source.get();out=self.output.get()
            fit=self.fit.get();pak=self.ps3pak.get();font_name=self.font_asset.get()
            mode={'TTF / OTF':'ttf','Готові FNT + TGA':'ready','PS3: FNT + PAK':'ps3'}[self.font_mode.get()]
            translations=self.jsondir.get();language=self.lang.get();install=self.install.get()
            self.run('Створюю шрифт лише для вибраної гри…',lambda:build_game_font(
                location,game,source,out,translations,language,mode,size,fit,pak,font_name,install))

        def archive_click(self):
            game=self.edition();source=self.arc.get();folder=self.replacements.get()
            out=game_workspace(self.output.get(),game)
            mode='extract' if self.arc_mode.get()=='Розпакувати' else 'repack'
            only_textures=self.arc_textures.get()
            self.run('Обробляю довільний PSARC вибраної гри…',lambda:asset_workflow(
                verify_psarc_game(source,game),folder,out,mode,textures_only=only_textures))

        def run(self,label,function):
            if self.busy:return
            self.busy=True;self.status.set(label);self.progress.start(15)
            for button in self.actions:button.configure(state='disabled')
            self.open_button.configure(state='disabled')
            def work():
                try:
                    with contextlib.redirect_stdout(QueueLog(self.events)):
                        result=function()
                    self.events.put(('done',result))
                except Exception as error:self.events.put(('error',(str(error),traceback.format_exc())))
            threading.Thread(target=work,daemon=True).start()

        def poll(self):
            try:
                while True:
                    kind,payload=self.events.get_nowait()
                    if kind=='log':self.append_log(payload)
                    elif kind=='tstrm_progress':
                        done,total,pak=payload
                        self.progress.stop()
                        self.progress.configure(mode='determinate',maximum=max(1,total),value=done)
                        self.status.set(f'PS4 TSTRM {done:,} / {total:,} · {pak} · можна зупинити')
                    elif kind=='pak_preview':self.pak_show_preview(payload)
                    elif kind=='ps4_preview':self.ps4_show_preview(payload)
                    elif kind in ('done','error'):
                        self.busy=False;self.progress.stop()
                        self.progress.configure(mode='indeterminate',value=0)
                        self.tstrm_cancel_button.configure(state='disabled')
                        for button in self.actions:button.configure(state='normal')
                        if kind=='error':
                            self.status.set('Не вдалося завершити. Деталі — у повідомленні.')
                            self.append_log(payload[1]);messagebox.showerror('Uncharted Studio',payload[0],parent=self.root)
                        else:
                            self.status.set(payload['message']);self.last_output=payload['output']
                            self.open_button.configure(state='normal');self.append_log(payload['message']+'\n'+self.last_output)
                            if hasattr(self,'ps4_tree'):self.ps4_update_states(reload=True)
                            if payload.get('problems'):
                                self.append_log('\n'.join(payload['problems']))
                                messagebox.showwarning('Перевірка PAK',payload['message'],parent=self.root)
                            if 'pak_rows' in payload:
                                self.pak_rows=payload['pak_rows'];self.pak_snapshot=payload
                                self.pak_current.set(payload['pak_source'])
                                self.pak_update_table()
                            if 'rows' in payload:
                                self.catalog_rows=payload['rows']
                                self.show_archive_catalog()
                            if payload.get('preview'):
                                try:
                                    from PIL import ImageTk
                                    image=Image.open(payload['preview']);image.thumbnail((700,160))
                                    self.preview_image=ImageTk.PhotoImage(image,master=self.root)
                                    self.preview_label.configure(image=self.preview_image,text='')
                                except Exception as error:self.append_log('Прев’ю: '+str(error))
            except queue.Empty:pass
            self.root.after(100,self.poll)

        def append_log(self,text):
            self.log.configure(state='normal');self.log.insert('end',text+'\n');self.log.see('end');self.log.configure(state='disabled')
        def toggle_log(self):
            self.log_visible=not self.log_visible
            if self.log_visible:self.log.pack(side='bottom',fill='x',pady=6,before=self.tabs)
            else:self.log.pack_forget()
            self.details_button.configure(text='Сховати деталі ▾' if self.log_visible else 'Деталі виконання ▸')
        def copy_log(self):
            text=self.log.get('1.0','end').strip()
            self.root.clipboard_clear();self.root.clipboard_append(text)
            self.status.set('Журнал скопійовано в буфер обміну.' if text else 'Журнал порожній.')
        def clear_log(self):
            self.log.configure(state='normal');self.log.delete('1.0','end');self.log.configure(state='disabled')
        def open_output(self):
            if not self.last_output:return
            if sys.platform=='win32':os.startfile(self.last_output)
            elif sys.platform=='darwin':subprocess.Popen(['open',self.last_output])
            else:subprocess.Popen(['xdg-open',self.last_output])
        def close(self):
            if self.busy:
                messagebox.showinfo('Триває операція','Дочекайся завершення поточної операції.',parent=self.root)
                return
            if hasattr(self,'settings_save'):self.settings_save()
            self.root.destroy()

    root=tk.Tk()
    app=App(root)
    # Smoke-test hook: exercises real widgets without modifying game resources.
    if os.environ.get('UNCHARTED_GUI_SMOKE')=='1':
        def smoke():
            app.font_mode.set('PS3: FNT + PAK');app.font_controls()
            app.font_mode.set('TTF / OTF');app.font_controls()
            app.toggle_log();app.toggle_log()
            assert hasattr(app,'pak_table') and hasattr(app,'pak_canvas')
            assert hasattr(app,'ps4_tree') and len(app.ps4_catalog_rows)==6689
            app.tstrm_catalog_click(True)
            assert 0 < len(app.ps4_filtered) < 6689
            app.ps4_archive.set('Усі');app.ps4_search.set('art/general/menu/logo.tga');app.ps4_refresh()
            assert any(x['source']=='art/general/menu/logo.tga' for x in app.ps4_filtered)
            app.ps4_search.set('');app.tstrm_catalog_click(False)
            def walk(widget):
                for child in widget.winfo_children():
                    yield child
                    yield from walk(child)
            for widget in list(walk(root)):
                if isinstance(widget, ttk.Notebook):
                    for tab in widget.tabs():
                        widget.select(tab)
                        root.update_idletasks()
                    widget.select(0)
            if os.environ.get('UNCHARTED_GUI_CAPTURE'):
                from PIL import ImageGrab
                root.geometry('1020x740')
                app.tabs.select(4);app.ps4_subtab.select(0);root.update()
                ImageGrab.grab(bbox=(root.winfo_rootx(),root.winfo_rooty(),
                    root.winfo_rootx()+root.winfo_width(),root.winfo_rooty()+root.winfo_height())).save(
                       os.environ['UNCHARTED_GUI_CAPTURE'])
            # PS4 TSTRM round trip through the real widgets: PAK -> PNG -> preview -> edit -> inject -> verify.
            # Event-driven (no nested root.update(): Apple Tk 8.5 deadlocks on it while a worker thread runs).
            pak=os.environ.get('UNCHARTED_GUI_SMOKE_PAK')
            if pak:
                for name in ('showinfo','showerror','showwarning'):
                    setattr(messagebox,name,lambda *a,**k:print('MESSAGEBOX',a,flush=True))
                messagebox.askyesno=lambda *a,**k:(print('ASKYESNO',a,flush=True) or True)
                st={}
                def step1():
                    app.tstrm_push([pak],switch=True)
                    assert app.tstrm_sources,'PAK не додано'
                    assert 'Додані PAK' in app.ps4_filter_box.cget('values'),app.ps4_filter_box.cget('values')
                    app.ps4_archive.set('Додані PAK')
                    app.ps4_search.set('dialglass-color');app.ps4_refresh()
                    ids=app._tstrm_selected_paths()
                    assert ids==['0FC7C4FCE1D5A65E'],ids
                    app.ps4_tree.selection_set('0');app.ps4_selected()
                    app.tstrm_extract_ready_selected_click()
                    assert app.busy,'extract не запустився'
                def step2():
                    assert app.ps4_preview_photo is not None,'прев’ю не показано'
                    st['png']=Path(app.last_output)/'chunk-2-tstrm'/'art/levels/amazon/uboat/textures/machinerie/meter/dialglass-color__0FC7C4FCE1D5A65E.png'
                    assert st['png'].is_file(),st['png']
                    assert app.ps4_tree.set('0','state')=='PNG',app.ps4_tree.set('0','state')
                    # "редагування": оновити mtime, щоб файл вважався зміненим
                    os.utime(st['png'],(time.time()+30,time.time()+30))
                    app.ps4_update_states(reload=True)
                    assert app.ps4_tree.set('0','state')=='змінено',app.ps4_tree.set('0','state')
                    assert app.tstrm_modified_button.cget('text').endswith('(1)'),app.tstrm_modified_button.cget('text')
                    app.ps4_search.set('')
                    app.tstrm_inject_modified_click()
                    assert app.busy,'inject не запустився'
                def step3():
                    st['mod']=Path(app.last_output)/'chunk-2-tstrm.pak'
                    assert st['mod'].is_file() and st['mod'].stat().st_size==Path(pak).stat().st_size,st['mod']
                    app._tstrm_verify(str(st['mod']))
                    assert app.busy,'verify не запустився'
                def step4():
                    assert 'OK' in app.status.get() and 'замінено 1' in app.status.get(),app.status.get()
                    print('GUI_TSTRM_ROUNDTRIP_OK',st['png'],st['mod'],flush=True)
                    print('GUI_SMOKE_OK',root.winfo_width(),root.winfo_height(),'catalog',len(app.ps4_catalog_rows),flush=True)
                    root.destroy()
                steps=[step1,step2,step3,step4];deadline=[6000]
                def advance():
                    if app.busy:
                        deadline[0]-=1
                        if deadline[0]<=0:print('GUI_SMOKE_TIMEOUT',flush=True);root.destroy();return
                        root.after(100,advance);return
                    try:steps.pop(0)()
                    except Exception:
                        traceback.print_exc();print('GUI_SMOKE_FAIL',flush=True);root.destroy();return
                    if steps:root.after(300,advance)
                root.after(100,advance)
                return
            print('GUI_SMOKE_OK',root.winfo_width(),root.winfo_height(),'catalog',len(app.ps4_catalog_rows),flush=True)
            root.destroy()
        root.after(800,smoke)
    root.mainloop()


def main():
    if len(sys.argv)==1:
        launch_gui();return
    parser=argparse.ArgumentParser(description='Uncharted Studio. Без аргументів — графічний інтерфейс.')
    sub=parser.add_subparsers(dest='command',required=True)
    gui=sub.add_parser('gui',help='Відкрити інтерфейс')
    gen=sub.add_parser('font',help='Створити шрифт і data.psarc')
    gen.add_argument('--archive',type=Path,required=True);gen.add_argument('--source',type=Path,required=True)
    gen.add_argument('--out',type=Path,required=True);gen.add_argument('--mode',choices=['ttf','ready','ps3'],default='ttf')
    gen.add_argument('--pak',type=Path);gen.add_argument('--size',type=int,default=34);gen.add_argument('--no-fit',action='store_true');gen.add_argument('--atlas',choices=['auto','256x128','256x256'],default='auto')
    gen.add_argument('--text-core',type=Path,help='Поточний core.psarc або папка гри для набору символів')
    gen.add_argument('--translations',type=Path,help='Папка TXT/JSON з останніми правками')
    gen.add_argument('--language',default='7')
    gen.add_argument('--install-to',type=Path,default=None,help='Опційно встановити data.psarc у цю папку')
    gen.add_argument('--game',type=int,choices=(1,2,3),help='Номер гри в колекції')
    gen.add_argument('--font-name',default='auto',help='Автоматично: U1=game3, U2/U3=main; або назва пари .fnt / _00.tga')
    exp=sub.add_parser('export',help='Експорт TXT: англійський оригінал + український переклад')
    exp.add_argument('core',type=Path);exp.add_argument('folder',type=Path);exp.add_argument('--language',default='7');exp.add_argument('--original',type=Path,help='core_original.psarc або його папка');exp.add_argument('--format',choices=['txt','json'],default='txt')
    exp.add_argument('--game',type=int,choices=(1,2,3),help='Вибрати u1data/u2data/u3data')
    imp=sub.add_parser('build-text',help='Збірка core.psarc із TXT або JSON')
    imp.add_argument('core',type=Path);imp.add_argument('folder',type=Path);imp.add_argument('out',type=Path)
    imp.add_argument('--language',default='7');imp.add_argument('--strict',action='store_true')
    imp.add_argument('--install-to',type=Path,default=None,help='Опційно встановити core.psarc у цю папку')
    imp.add_argument('--game',type=int,choices=(1,2,3),help='Вибрати u1data/u2data/u3data')
    arc=sub.add_parser('archive',help='Розпакування / перепакування')
    arc.add_argument('mode',choices=['extract','repack']);arc.add_argument('source',type=Path);arc.add_argument('out',type=Path)
    arc.add_argument('--replacements',type=Path,default=Path('.'))
    arc.add_argument('--game',type=int,choices=(1,2,3),help='Вибрати u1data/u2data/u3data')
    arc.add_argument('--kind',choices=['core.psarc','data.psarc'],default='core.psarc')
    assets=sub.add_parser('assets',help='Довільні PSARC: list, extract, repack')
    assets.add_argument('mode',choices=['list','extract','repack'])
    assets.add_argument('source',type=Path)
    assets.add_argument('--out',type=Path,default=Path('Uncharted-Output'))
    assets.add_argument('--edited',type=Path,help='Папка з відредагованими файлами, із внутрішньою структурою')
    assets.add_argument('--textures-only',action='store_true',help='Витягти тільки ресурси, схожі на текстури')
    assets.add_argument('--game',type=int,choices=(1,2,3),help='Перевіряти u1data/u2data/u3data за шляхом')
    pakcli=sub.add_parser('pak',help='PS3 PAK: inspect / extract (тільки читання)')
    pakcli.add_argument('mode',choices=['inspect','extract'])
    pakcli.add_argument('paks',nargs='+',type=Path)
    pakcli.add_argument('--out',type=Path,default=Path('Uncharted-Output'))
    pakcli.add_argument('--with-ram',action='store_true')
    pakcli.add_argument('--layout',choices=('linear','morton','compare'),default='morton')
    rawcli=sub.add_parser('tstrm-raw',help='PS4 TSTRM: індекс та експорт PNG/DDS із реальних PAK')
    rawcli.add_argument('paks',nargs='+',type=Path)
    rawcli.add_argument('--dictionary',type=Path,help='не потрібен; лишено для сумісності')
    rawcli.add_argument('--out',type=Path,default=Path('Uncharted-Output'))
    rawcli.add_argument('--index-only',action='store_true')
    rawcli.add_argument('--all',action='store_true',help='Витягти всі текстури')
    rawcli.add_argument('--no-png',action='store_true',help='Лише DDS')
    rawcli.add_argument('--overwrite',action='store_true',help='(ігнорується, файли завжди перезаписуються)')
    rawcli.add_argument('--path',action='append',default=[],help='ID (16 hex) або CSV-шлях текстури; можна кілька')
    injcli=sub.add_parser('tstrm-inject',help='PS4 TSTRM: вставити PNG/DDS (ID у назві) назад у PAK')
    injcli.add_argument('paks',nargs='+',type=Path)
    injcli.add_argument('--files',nargs='+',type=Path,required=True,help='PNG/DDS або теки з ними')
    injcli.add_argument('--out',type=Path,default=Path('Uncharted-Output'))
    injcli.add_argument('--inplace',action='store_true',help='Писати в оригінальні PAK')
    injcli.add_argument('--fast',action='store_true')
    injcli.add_argument('--resize',action='store_true',help='ЕКСПЕРИМЕНТ: дозволити інший розмір текстури (PAK перебудовується)')
    streamcli=sub.add_parser('tstrm',help='PS4 TSTRM: діагностика заголовків та потоків')
    streamcli.add_argument('paks',nargs='+',type=Path)
    streamcli.add_argument('--dictionary',type=Path)
    streamcli.add_argument('--out',type=Path,default=Path('Uncharted-Output'))
    scan=sub.add_parser('scan',help='Перевірка архівів кожної гри та доступних шрифтів')
    scan.add_argument('collection',type=Path)
    args=parser.parse_args()
    if args.command=='gui':launch_gui()
    elif args.command=='font':
        data=resolve_game_archive(args.archive,args.game,'data.psarc') if args.game else args.archive
        text_core=(resolve_game_archive(args.text_core or args.archive,args.game,'core.psarc')
                   if args.game and args.mode=='ttf' else args.text_core)
        out=game_workspace(args.out,args.game) if args.game else args.out
        build_font(data,args.source,out,args.mode,args.size,not args.no_fit,args.pak,args.atlas,
                   install_to=args.install_to,text_core=text_core,translations=args.translations,
                   language=args.language,font_name=args.font_name)
    elif args.command=='export':
        core=resolve_game_archive(args.core,args.game,'core.psarc') if args.game else args.core
        folder=(game_workspace(args.folder,args.game)/'translations') if args.game else args.folder
        print(export_translations(core,folder,args.language,args.original,args.format))
    elif args.command=='build-text':
        core=resolve_game_archive(args.core,args.game,'core.psarc') if args.game else args.core
        out=game_workspace(args.out,args.game) if args.game else args.out
        build_translations(core,args.folder,out,args.language,args.strict,install_to=args.install_to)
    elif args.command=='archive':
        source=resolve_game_archive(args.source,args.game,args.kind) if args.game else args.source
        out=game_workspace(args.out,args.game) if args.game else args.out
        print(archive_action(source,args.replacements,out,args.mode))
    elif args.command=='assets':
        source=verify_psarc_game(args.source,args.game) if args.game else args.source
        require(args.mode!='repack' or args.edited,'Для repack обов’язковий --edited')
        require(not args.textures_only or args.mode=='extract','--textures-only підтримується лише для extract')
        out=game_workspace(args.out,args.game) if args.game else args.out
        result=asset_workflow(source,args.edited,out,args.mode,textures_only=args.textures_only)
        if args.mode=='list':
            for r in result['rows']:print(r['kind'],r['bytes'],r['name'])
        print(result['message'])
        print('Результат:',result['output'])
    elif args.command=='pak':
        if args.mode=='inspect':
            for p in args.paks:
                r=pak_inspect(p)
                print(r['message'])
                for x in r['pak_rows']:
                    print(x['compression'],f"{x['width']}x{x['height']}",x['resource'])
        else:
            print(pak_export_all(args.paks,args.out,args.with_ram,args.layout)['message'])
    elif args.command=='tstrm-raw':
        tex=tex_backend()
        if args.index_only:print(tex.write_index_csv(args.paks,args.out)['message'])
        else:
            ids=None if args.all or not args.path else [tex.ident_from_path(x) for x in args.path]
            require(args.all or ids,'Вкажи --all або хоча б один --path ID')
            print(tex.extract_paks(args.paks,args.out,ids=ids,png=not args.no_png)['message'])
    elif args.command=='tstrm-inject':
        tex=tex_backend();files=tex.collect_image_files(args.files)
        require(files,'Серед --files немає PNG/DDS з ID текстури в назві')
        print(tex.inject_paks(args.paks,files,out_root=args.out,inplace=args.inplace,fast=args.fast,allow_resize=args.resize)['message'])
    elif args.command=='tstrm':
        print(run_tstrm_diagnostic(args.paks,args.out,args.dictionary)['message'])
    elif args.command=='scan':
        for game in GAME_LABELS:
            print('\n'+GAME_LABELS[game])
            for kind in ('core.psarc','data.psarc'):
                try:
                    path=resolve_game_archive(args.collection,game,kind)
                    print(' ',kind,'->',path)
                    archive=load_archive(path)
                    print('  Ресурсів:',len(archive.names)-1)
                    if kind=='core.psarc':
                        roots=sorted({name.split('/')[0] for name in archive.names
                                     if re.fullmatch(r'text\d+/ps4/\d+\.(common|subtitles)',name)})
                        print('  Каталоги текстів:', ', '.join(roots) or 'не виявлено (інший формат)')
                        for root in roots:
                            slots=sorted({name.rsplit('/',1)[-1].split('.')[0] for name in archive.names
                                          if name.startswith(root+'/ps4/')
                                          and re.fullmatch(r'\d+\.(common|subtitles)',name.rsplit('/',1)[-1])},key=int)
                            print('  ',root,'слоти:',', '.join(slots))
                    else:
                        pairs=font_pairs(path)
                        print('  Шрифти:',', '.join(pairs) or 'не знайдено')
                        for font in pairs:
                            fnt,_=font_resources(archive,font)
                            with tempfile.TemporaryDirectory() as tmp:
                                extracted=Path(tmp)/('font.fnt')
                                extracted.write_bytes(archive.extract(archive.names.index(fnt)))
                                try:
                                    common=read_fnt(extracted)[0]
                                    print('   ',font, 'атлас:', f'{common["scaleW"]}×{common["scaleH"]}', 'ресурс:',fnt)
                                except (ValueError,KeyError,UnicodeError) as e:
                                    print('   ',font,'не вдалося прочитати FNT:',e)
                except (ValueError,OSError) as error:print(' ',kind,':',error)


if __name__=='__main__':
    try:main()
    except (ValueError,OSError,KeyError,UnicodeError,struct.error,TypeError) as error:
        print('Помилка:',error,file=sys.stderr)
        sys.exit(1)
