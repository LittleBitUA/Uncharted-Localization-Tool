#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Plain-text translation blocks in the style of 7.common.txt.

The 8-digit hexadecimal ID is the existing 16-bit BSP numeric ID, padded to 8
places; it is NOT a newly calculated 32-bit hash. All source metadata is checked
against the opened BSP when importing. Never stores or embeds game text.
"""
from __future__ import annotations
import re
from pathlib import Path
from . import bsp_core as bsp

HEADER = re.compile(r'^### (?P<id>[0-9A-Fa-f]{8}) - (?P<filename>.+?) - рядок (?P<index>[1-9][0-9]*) - (?P<english>.*)$')
HEX = '0123456789abcdefABCDEF'

def encode_line(value: str) -> str:
    """Keep text on one physical line while representing CR/LF literally."""
    chunks=[]
    for c in value:
        if c=='\\':chunks.append('\\\\')
        elif c=='\n':chunks.append('\\n')
        elif c=='\r':chunks.append('\\r')
        elif c=='\t':chunks.append('\\t')
        elif ord(c)<32 or ord(c)==127:chunks.append('\\u%04X'%ord(c))
        else:chunks.append(c)
    return ''.join(chunks)

def decode_line(value: str, row_number: int) -> str:
    chunks=[];i=0
    while i<len(value):
        c=value[i]
        if c!='\\':chunks.append(c);i+=1;continue
        if i+1==len(value):
            raise bsp.BSPError('Рядок %d: самотня зворотна скісна риска \\ наприкінці'%row_number)
        e=value[i+1]
        if e=='n':chunks.append('\n');i+=2
        elif e=='r':chunks.append('\r');i+=2
        elif e=='t':chunks.append('\t');i+=2
        elif e=='\\':chunks.append('\\');i+=2
        elif e=='u':
            value_hex=value[i+2:i+6]
            if len(value_hex)!=4 or any(ch not in HEX for ch in value_hex):
                raise bsp.BSPError('Рядок %d: некоректний \\uXXXX'%row_number)
            chunks.append(chr(int(value_hex,16)));i+=6
        else:
            raise bsp.BSPError('Рядок %d: невідомий текстовий маркер \\%s. Для звичайного \\ використайте \\\\'%(row_number,e))
    return ''.join(chunks)

def export_txt(rows: list[dict], source_filename: str, destination: Path, use_original_for_empty: bool=False) -> int:
    """Export all records, including empty ones, into the exact header + UA layout."""
    source_filename=Path(source_filename).name
    if '\n' in source_filename or '\r' in source_filename or ' - рядок ' in source_filename:
        raise bsp.BSPError('Небезпечне ім’я файлу для TXT-заголовків')
    destination=Path(destination)
    output=[]
    for r in rows:
        i=r['index'];ident=r['id']
        if not (0<=ident<=0xFFFFFFFF):
            raise bsp.BSPError('ID поза діапазоном 8 цифр: запис '+str(i))
        original=encode_line(r['original'])
        translation=r.get('translation','')
        if translation=='' and use_original_for_empty:
            translation=r['original']
        ua=encode_line(translation)
        output.append('### %08X - %s - рядок %d - %s\n%s\n\n'%(ident,source_filename,i,original,ua))
    destination.parent.mkdir(parents=True,exist_ok=True)
    with destination.open('w',encoding='utf-8',newline='\n') as f:
        f.write(''.join(output))
    return len(rows)

def import_txt(source: Path, rows: list[dict], source_filename: str, allow_newline_change: bool=False) -> list[str]:
    """Validate every block and return translations without mutating rows.

    Reject missing, duplicated, reordered records, unexpected metadata or source
    English edits. Entire import is atomic in the caller.
    """
    source_filename=Path(source_filename).name
    # Universal newline translation permits both CRLF and LF files.
    with Path(source).open('r',encoding='utf-8-sig',newline=None) as f:
        text=f.read()
    # Strip at most one terminal newline which follows the last separator.
    lines=text.split('\n')
    if lines and lines[-1]=='':lines.pop()
    pos=0;edits=[]
    for original in rows:
        i=original['index']
        if pos>=len(lines):
            raise bsp.BSPError('TXT обірваний: бракує запису №%d'%i)
        header=lines[pos];pos+=1
        m=HEADER.fullmatch(header)
        if not m:
            raise bsp.BSPError('Некоректний заголовок у рядку TXT %d (очікується запис №%d)'%(pos,i))
        if int(m['id'],16)!=original['id'] or int(m['index'])!=i or m['filename']!=source_filename:
            raise bsp.BSPError('Не збігається ID / ім’я BSP / номер запису №%d. Заголовки змінювати не можна.'%i)
        en=decode_line(m['english'],pos)
        if en!=original['original']:
            raise bsp.BSPError('Змінено англійський оригінал у заголовку запису №%d'%i)
        if pos>=len(lines):
            raise bsp.BSPError('Відсутній український рядок після заголовка №%d'%i)
        ua=decode_line(lines[pos],pos+1);pos+=1
        # Exactly one empty line must separate records (including empty UA).
        if pos>=len(lines) or lines[pos]!='':
            raise bsp.BSPError('Після перекладу запису №%d потрібен порожній рядок-роздільник'%i)
        pos+=1
        obj=bsp.to_editor(original)
        obj['translation']=ua
        bsp.validate_one(original,obj,allow_newline_change)
        edits.append(ua)
    if pos!=len(lines):
        raise bsp.BSPError('У TXT залишилися зайві записи або рядки після №%d'%len(rows))
    return edits
