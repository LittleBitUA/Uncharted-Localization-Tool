#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Uncharted: Golden Abyss (PS Vita) UI and dialogue BSP files.
Non-destructive text exporter, repacker, and format validator.
Supports verified field layouts 0x4B (UI) and 0x4A (story dialogue).
Python >=3.9 stdlib only.
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

SIGNATURE = 0x4B
DIALOGUE_SIGNATURE = 0x4A
HEADER_LEN = 16
FIELD_TAGS = (1, 2, 3, 4, 5)
DIALOGUE_FIELD_TAGS = tuple(range(1, 17))
TOKEN_RE = re.compile(r'%(?:[A-Za-z_][\w.\-/:]*|[0-9]+(?:\$[sdifuxX])?)|\{[^{}\n]+\}|<[^<>\n]+>')

class BSPError(ValueError):
    pass

def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def get_size(data: bytes, offset: int, limit: int) -> tuple[int, int]:
    if offset >= limit: raise BSPError(f'Truncated length at 0x{offset:X}')
    first = data[offset]
    if first < 0x80:
        return first, offset + 1
    if offset + 1 >= limit: raise BSPError(f'Truncated extended length at 0x{offset:X}')
    return ((first & 0x7f) << 8) | data[offset + 1], offset + 2

def put_size(n: int) -> bytes:
    if n < 0 or n > 32767:
        raise BSPError(f'Encoded field/record is too large ({n} bytes, max 32767)')
    return bytes((n,)) if n < 0x80 else bytes((0x80 | (n >> 8), n & 0xff))

def encode_record(fields: list[tuple[int, bytes]], signature: int = SIGNATURE) -> bytes:
    if signature not in (SIGNATURE, DIALOGUE_SIGNATURE):
        raise BSPError(f'Unsupported BSP record signature: 0x{signature:02X}')
    body = b''.join(bytes([k]) + put_size(len(v)) + v for k, v in fields)
    return bytes((signature,)) + put_size(len(body)) + body

def _text_field(value: bytes, tag: int, pos: int, *, allow_empty: bool = False) -> str:
    if not value and allow_empty:
        return ''
    if not value.endswith(b'\0') or b'\0' in value[:-1]:
        raise BSPError(f'Invalid UTF-8 NUL string in field {tag} at 0x{pos:X}')
    return value[:-1].decode('utf-8')


def parse(data: bytes) -> tuple[bytes, list[dict]]:
    """Parse only verified text record layouts; never guess at arbitrary binary fields."""
    if len(data) < HEADER_LEN:
        raise BSPError('File too short')
    header = data[:HEADER_LEN]
    pos = HEADER_LEN
    rows = []
    while pos < len(data):
        start = pos
        signature = data[pos]
        if signature not in (SIGNATURE, DIALOGUE_SIGNATURE):
            raise BSPError(f'Unknown BSP record marker at 0x{pos:X}: {signature:02X}')
        size, pos = get_size(data, pos + 1, len(data))
        end = pos + size
        if end > len(data):
            raise BSPError(f'Record at 0x{start:X} runs past EOF')
        fields = []
        while pos < end:
            tag = data[pos]
            length, bodypos = get_size(data, pos + 1, end)
            if bodypos + length > end:
                raise BSPError(f'Field {tag} at 0x{start:X} exceeds record boundary')
            fields.append((tag, data[bodypos:bodypos + length]))
            pos = bodypos + length
        layout = tuple(k for k, _ in fields)
        required = FIELD_TAGS if signature == SIGNATURE else DIALOGUE_FIELD_TAGS
        if layout != required:
            raise BSPError(f'Unknown BSP field layout at 0x{start:X}: {layout}')
        d = dict(fields)
        if len(d[1]) != 2:
            raise BSPError(f'Invalid 16-bit ID at 0x{start:X}')
        ident = int.from_bytes(d[1], 'big')
        if signature == SIGNATURE:
            domain = _text_field(d[2], 2, start)
            group = _text_field(d[3], 3, start)
            key = _text_field(d[4], 4, start)
            original = _text_field(d[5], 5, start, allow_empty=True)
            kind, speaker, chapter, text_tag = 'onscreen', '', '', 5
        else:
            domain = _text_field(d[2], 2, start)
            group = _text_field(d[3], 3, start)
            chapter = _text_field(d[4], 4, start)
            key = _text_field(d[5], 5, start)
            speaker = _text_field(d[6], 6, start, allow_empty=True)
            original = _text_field(d[7], 7, start, allow_empty=True)
            kind, text_tag = 'dialogue', 7
        rows.append(dict(index=len(rows) + 1, id=ident,
                         domain=domain, group=group, key=key,
                         chapter=chapter, speaker=speaker, kind=kind,
                         original=original, fields=fields, signature=signature,
                         text_tag=text_tag, offset=start, record=data[start:end]))
    if len({r['id'] for r in rows}) != len(rows):
        raise BSPError('Duplicate numeric IDs inside one BSP')
    return header, rows

def to_editor(row: dict) -> dict:
    result = {k: row[k] for k in ('index', 'id', 'domain', 'group', 'key', 'original')}
    if row.get('kind') == 'dialogue':
        result.update(kind='dialogue', chapter=row['chapter'], speaker=row['speaker'])
    result['translation'] = ''
    return result

def export_bsp(src:Path, dst:Path):
    data=src.read_bytes();hdr,rows=parse(data)
    dst.mkdir(parents=True, exist_ok=True)
    stem = 'onscreen' if rows[0]['kind'] == 'onscreen' else src.stem
    target=dst/(stem+'_UA_EDIT.jsonl')
    with target.open('w',encoding='utf-8',newline='\n') as f:
        for row in rows:
            f.write(json.dumps(to_editor(row),ensure_ascii=False)+'\n')
    with (dst/(stem+'_EN_reference.tsv')).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f,delimiter='\t',lineterminator='\r\n')
        w.writerow(['index','ID','domain','group','key','EN (\\n = newline)'])
        for r in rows:
            # json string escaping, without the outer quotes, so row remains single-line
            escaped=json.dumps(r['original'],ensure_ascii=False)[1:-1]
            w.writerow([r['index'],r['id'],r['domain'],r['group'],r['key'],escaped])
    with (dst/(stem+'_EN_readable.txt')).open('w',encoding='utf-8-sig',newline='\r\n') as f:
        for r in rows:
            en = json.dumps(r['original'],ensure_ascii=False)[1:-1]
            f.write(f"### {r['id']} - {r['domain']} / {r['group']} / {r['key']} - запис {r['index']}\n{en}\n\n")
    meta=dict(source_file=src.name,sha256=sha256(data),size=len(data),header_hex=hdr.hex(),
              entries=len(rows),empty_english=sum(not r['original'] for r in rows),
              sections=dict(Counter(r['domain'] for r in rows)),groups=dict(Counter(r['group'] for r in rows)),
              status='Binary parser complete; game-side repack compatibility not yet verified.')
    (dst/'SOURCE_INFO.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(f'Exported {len(rows)} records to {target}')
    print(f'Original: SHA-256 {sha256(data)}')
    return target

def load_editor(path:Path) -> list[dict]:
    rows=[]
    with path.open('r',encoding='utf-8-sig') as f:
        for line_no,line in enumerate(f,1):
            if not line.strip():continue
            try: d=json.loads(line)
            except Exception as e:raise BSPError(f'JSONL error on line {line_no}: {e}') from e
            if not isinstance(d,dict):raise BSPError(f'JSONL line {line_no} must contain an object')
            rows.append(d)
    return rows

def validate_one(original:dict,editor:dict,allow_newline_change:bool=False):
    keys=['index','id','domain','group','key','original']
    for name in keys:
        if original[name]!=editor.get(name):
            raise BSPError(f"Original metadata changed for row {original['index']}: {name}. Only 'translation' may change")
    if original.get('kind') == 'dialogue':
        for name in ('kind', 'chapter', 'speaker'):
            if original[name] != editor.get(name):
                raise BSPError(f"Dialogue metadata changed in row {original['index']}: {name}")
    t=editor.get('translation','')
    if not isinstance(t,str):raise BSPError(f"Translation must be a string at row {original['index']}")
    if '\x00' in t:raise BSPError(f"NUL inside translation at row {original['index']}")
    if not t or t=='__CLEAR__':return
    if not allow_newline_change:
        if t.count('\n')!=original['original'].count('\n') or t.count('\r')!=original['original'].count('\r'):
            raise BSPError(f"Different newline count for ID {original['id']} ({original['key']}). Preserve original \\n / \\r or use --allow-newline-change")
    old_tokens=Counter(TOKEN_RE.findall(original['original']))
    new_tokens=Counter(TOKEN_RE.findall(t))
    if old_tokens!=new_tokens:
        raise BSPError(f"Token mismatch ID {original['id']} ({original['key']}): EN={dict(old_tokens)} UA={dict(new_tokens)}")

def pack_bsp(src:Path,editor_path:Path,out:Path,allow_newline_change:bool=False):
    if src.resolve()==out.resolve():raise BSPError('Refusing to overwrite original BSP')
    data=src.read_bytes();header,rows=parse(data);edited=load_editor(editor_path)
    if len(rows)!=len(edited):raise BSPError(f'Row count mismatch: original {len(rows)}, editor {len(edited)}')
    parts=[header];changed=[]
    for original,editor in zip(rows,edited):
        validate_one(original,editor,allow_newline_change)
        t=editor.get('translation','')
        if not t or t==original['original']:
            parts.append(original['record']);continue
        byte_value = b'' if t=='__CLEAR__' else t.encode('utf-8')+b'\x00'
        fields=[(k,byte_value if k==original['text_tag'] else v) for k,v in original['fields']]
        new_record=encode_record(fields,original['signature'])
        parts.append(new_record)
        changed.append(original['id'])
    binary=b''.join(parts)
    # Ensure parser can read the new BSP without dropping data.
    new_header,new_rows=parse(binary)
    if new_header!=header or len(new_rows)!=len(rows):raise BSPError('Internal post-pack validation failed')
    if not changed and binary!=data:raise BSPError('Byte-for-byte no-edit test FAILED')
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_bytes(binary)
    print(f'Packed: {out} / {len(rows)} records / edited {len(changed)} / {len(binary):,} bytes')
    print('Original SHA-256:',sha256(data))
    print('Output   SHA-256:',sha256(binary))
    if not changed:print('PASS: unchanged editor reproduced original BSP byte-for-byte')
    else:print('WARNING: needs testing in game; no game-side verification performed')

def verify(path:Path):
    b=path.read_bytes();header,rows=parse(b)
    unchanged=header+b''.join(encode_record(r['fields'], r['signature']) for r in rows)
    print(f'File: {path.name}, {len(b):,} bytes / {len(rows)} records')
    print('Header:',header.hex(' '))
    print('SHA-256:',sha256(b))
    print('Round-trip:', 'IDENTICAL' if b==unchanged else 'DIFFERS (non-canonical original encoding)')
    print('Empty strings:',sum(not r['original'] for r in rows))
    print('Sections:',dict(Counter(r['domain'] for r in rows)))
    if b!=unchanged:raise BSPError('Round-trip verification failed')

def gui():
    try:
        import tkinter as tk
        from tkinter import filedialog,messagebox
    except ImportError:
        print('tkinter is unavailable, use command line mode.');return
    root=tk.Tk(); root.title('Uncharted Golden Abyss — BSP Text Tool');root.geometry('640x315')
    root.columnconfigure(1,weight=1)
    original=tk.StringVar();editor=tk.StringVar();dest=tk.StringVar()
    def browse(widget,typ):
        v={'bsp': [('BSP files','*.bsp'),('All','*.*')], 'jsonl':[('JSONL files','*.jsonl'),('All','*.*')]}
        p=filedialog.askopenfilename(filetypes=v[typ]);
        if p:widget.set(p)
    def folder():
        p=filedialog.askdirectory()
        if p:dest.set(p)
    def export_cb():
        try:
            if not original.get():raise BSPError('Choose source BSP first')
            d=Path(dest.get()) if dest.get() else Path(original.get()).with_name('BSP_export')
            ed=export_bsp(Path(original.get()),d);editor.set(str(ed));dest.set(str(d))
            messagebox.showinfo('Done',f'Export complete: {ed}')
        except Exception as e: messagebox.showerror('Export failed',str(e))
    def pack_cb():
        try:
            if not original.get() or not editor.get():raise BSPError('Choose BSP and JSONL first')
            d=Path(dest.get()) if dest.get() else Path(original.get()).parent
            o=d/'BSP_packed'/Path(original.get()).name;pack_bsp(Path(original.get()),Path(editor.get()),o)
            messagebox.showinfo('Done',f'Saved: {o}\nVerify in game before deployment.')
        except Exception as e:messagebox.showerror('Pack failed',str(e))
    tk.Label(root,text='BSP original:').grid(row=0,column=0,sticky='w',padx=8,pady=8)
    tk.Entry(root,textvariable=original).grid(row=0,column=1,sticky='ew',padx=8)
    tk.Button(root,text='Browse',command=lambda:browse(original,'bsp')).grid(row=0,column=2,padx=8)
    tk.Label(root,text='UA JSONL editor:').grid(row=1,column=0,sticky='w',padx=8,pady=8)
    tk.Entry(root,textvariable=editor).grid(row=1,column=1,sticky='ew',padx=8)
    tk.Button(root,text='Browse',command=lambda:browse(editor,'jsonl')).grid(row=1,column=2,padx=8)
    tk.Label(root,text='Output folder:').grid(row=2,column=0,sticky='w',padx=8,pady=8)
    tk.Entry(root,textvariable=dest).grid(row=2,column=1,sticky='ew',padx=8)
    tk.Button(root,text='Browse',command=folder).grid(row=2,column=2,padx=8)
    tk.Button(root,text='1. EXPORT EN + UA TEMPLATE',command=export_cb).grid(row=3,column=0,columnspan=3,pady=12)
    tk.Button(root,text='2. BUILD modified BSP (English slot)',command=pack_cb).grid(row=4,column=0,columnspan=3,pady=4)
    tk.Label(root,text='Never overwrites your original BSP. An empty translation leaves EN unchanged.\nKeep text tags and line breaks unchanged. Round-trip verified, game runtime still untested.',justify='center',wraplength=570).grid(row=5,column=0,columnspan=3,padx=12,pady=10)
    root.mainloop()

def main():
    ap=argparse.ArgumentParser(description='Uncharted Golden Abyss BSP text tool')
    sub=ap.add_subparsers(dest='command',required=True)
    ex=sub.add_parser('export');ex.add_argument('bsp',type=Path);ex.add_argument('--out',type=Path,default=Path('BSP_export'))
    pk=sub.add_parser('pack');pk.add_argument('bsp',type=Path);pk.add_argument('editor',type=Path);pk.add_argument('--out',type=Path,required=True);pk.add_argument('--allow-newline-change',action='store_true')
    ve=sub.add_parser('verify');ve.add_argument('bsp',type=Path)
    sub.add_parser('gui')
    args=ap.parse_args()
    try:
        if args.command=='gui':gui()
        elif args.command=='export':export_bsp(args.bsp,args.out)
        elif args.command=='pack':pack_bsp(args.bsp,args.editor,args.out,args.allow_newline_change)
        elif args.command=='verify':verify(args.bsp)
    except (BSPError,UnicodeError,OSError) as e:
        print('ERROR:',str(e),file=sys.stderr);return 2
    return 0

if __name__=='__main__':sys.exit(main())
