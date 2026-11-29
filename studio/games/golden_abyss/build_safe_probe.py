#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Diagnose which Uncharted: Golden Abyss subtitle resources the game really loads.

Copies the user's ORIGINAL HG2, packs the 114 existing Ukrainian story translations,
and adds five ASCII diagnostic markers for the exact screenshots. Fonts untouched.
All outputs are explicitly test-only. Never overwrites the source archive.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path
from core import bsp_core as bsp, hg2_core as hg2
import build_test as previous

PROBES = {
    'game/strings/onscreen.en.strings.bsp': {
        169: ('I can assure you that in reality, Friar Marcos has', 'UA TEST ONSCREEN A'),
        170: ('not told the truth in a single thing he has said.', 'UA TEST ONSCREEN B'),
    },
    'game/audio/vo/banks/en/igc/igc_jun_snake_room_start_new.bsp': {
        2: ('I got a report that shots were fired by the river.', 'UA TEST IGC NEW'),
    },
    'game/audio/vo/banks/en/igc/igc_jun_temple_snake_room_start.bsp': {
        2: ('I got a report that shots were fired by the river.', 'UA TEST IGC TEMPLE'),
    },
    'game/audio/vo/banks/en/vo_script.bsp': {
        631: ('I got a report that shots were fired by the river.', 'UA TEST VO SCRIPT'),
    },
}

class ProbeError(RuntimeError): pass

def sha256(b): return hashlib.sha256(b).hexdigest()

def patch_probes(srcs, extracted:Path, replacements:Path):
    checks=[]
    for rel,changes in PROBES.items():
        original=hg2.path_in(extracted,rel)
        raw=original.read_bytes()
        assert sha256(raw)==srcs[rel]['sha256'], 'SHA-256 mismatch: '+rel
        header,rows=bsp.parse(raw)
        if len(rows)!=srcs[rel]['rows']:raise ProbeError('Row count changed: '+rel)
        edited=[]
        for r in rows:
            obj=bsp.to_editor(r)
            if r['index'] in changes:
                expected,marker=changes[r['index']]
                if r['original']!=expected:
                    raise ProbeError('English source mismatch: '+rel+' #'+str(r['index'])+' '+repr(r['original']))
                obj['translation']=marker
                bsp.validate_one(r,obj)
            edited.append(obj)
        with tempfile.TemporaryDirectory(prefix='uga_probe_jsonl_') as td:
            temp=Path(td)/'edits.jsonl'
            with temp.open('w',encoding='utf-8',newline='\n') as f:
                for row in edited:f.write(json.dumps(row,ensure_ascii=False)+'\n')
            target=hg2.path_in(replacements,rel)
            bsp.pack_bsp(original,temp,target)
        packed_header,packed_rows=bsp.parse(target.read_bytes())
        if header!=packed_header or len(rows)!=len(packed_rows):
            raise ProbeError('Header/record count changed: '+rel)
        for old,new in zip(rows,packed_rows):
            target_text=changes[old['index']][1] if old['index'] in changes else old['original']
            if new['original']!=target_text:
                raise ProbeError('Round-trip probe mismatch: '+rel+' #'+str(old['index']))
        checks.append({'source':rel,'markers':len(changes),'original_sha256':sha256(raw),
                       'output_sha256':sha256(target.read_bytes())})
    return checks

def verify_font_bytes_same(original_hg2:Path, output_hg2:Path):
    before=hg2.read_index(original_hg2)
    after=hg2.read_index(output_hg2)
    if len(before)!=len(after):raise ProbeError('HG2 record count mismatch')
    font_exts=('.bsfnt','.bstex')
    matching=[(b,a) for b,a in zip(before,after)
              if b['name'].replace('\\','/').lower().endswith(font_exts)]
    with original_hg2.open('rb') as fo,output_hg2.open('rb') as fn:
        for b,a in matching:
            if b['name']!=a['name'] or b['size']!=a['size']:
                raise ProbeError('Font metadata differs: '+b['name'])
            fo.seek(b['offset']);fn.seek(a['offset'])
            if fo.read(b['size'])!=fn.read(a['size']):
                raise ProbeError('Font data changed: '+b['name'])
    return len(matching)

def perform(archive:Path, out:Path, repack=True):
    archive=archive.expanduser().resolve();out=out.expanduser().resolve()
    if not archive.is_file():raise ProbeError('Original decrypted gamedata.bin not found')
    if out.exists() and any(out.iterdir()):raise ProbeError('Output folder must be EMPTY')
    out.mkdir(parents=True,exist_ok=True)
    srcs,translations=previous.read_payload()
    selected=list(previous.SCENES)+list(PROBES)
    records=hg2.read_index(archive)
    by_key={r['name'].replace('\\','/').casefold():r for r in records}
    for name in selected:
        if name.casefold() not in by_key:raise ProbeError('Resource missing from HG2: '+name)
    with tempfile.TemporaryDirectory(prefix='uga_original_',dir=out) as td:
        temp=Path(td)
        hg2.extract(archive,temp,records=records,
                    selection=[by_key[k.casefold()]['index'] for k in selected])
        dest=out/'replacements'
        print('Packing 114 story lines; no font modification',flush=True)
        story=previous.verify_and_pack(srcs,translations,temp,dest)
        print('Packing five ASCII diagnostic markers',flush=True)
        diagnostic=patch_probes(srcs,temp,dest)
        output_archive=None
        verified_fonts=None
        if repack:
            output_archive=out/'gamedata_PROBE.bin'
            print('Repacking COPY of original HG2 (can be large)',flush=True)
            hg2.repack(archive,dest,output_archive,permit_growth=True)
            verified_fonts=verify_font_bytes_same(archive,output_archive)
            print('PASS: original font resources unchanged:',verified_fonts,flush=True)
    result={'type':'diagnostic_not_release','source_archive':str(archive),
            'base_story_translations':114,'original_font_files_unchanged':verified_fonts,
            'probe_count':5,'probe_bsp_count':len(PROBES),
            'story_bsp_count':len(story),'story':story,'probes':diagnostic,
            'output_archive':str(output_archive) if output_archive else None}
    (out/'RESULTS_DIAGNOSTIC.json').write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    print('PASS: diagnostic files created; in-game behavior is NOT verified',flush=True)
    print('Output:',out,flush=True)

def pick_gui():
    from tkinter import Tk,filedialog
    root=Tk();root.withdraw();root.attributes('-topmost',True)
    archive=filedialog.askopenfilename(parent=root,title='Select CLEAN ORIGINAL decrypted gamedata.bin',
             filetypes=[('Game archive','*.bin'),('All files','*.*')])
    if not archive:root.destroy();return None
    out=filedialog.askdirectory(parent=root,title='Select an EMPTY output directory')
    root.destroy()
    if not out:return None
    return Path(archive),Path(out)

def main():
    p=argparse.ArgumentParser(description='Golden Abyss: 114 subtitle lines + 5 ASCII test markers, preserve ALL original fonts')
    p.add_argument('--archive',help='Clean original decrypted gamedata.bin')
    p.add_argument('--out',help='Empty output folder')
    p.add_argument('--only-files',action='store_true',help='Skip repacking multi-GB HG2; leave BSP replacements only')
    args=p.parse_args()
    if bool(args.archive)!=bool(args.out):p.error('--archive and --out must be specified together')
    pair=(Path(args.archive),Path(args.out)) if args.archive else pick_gui()
    if pair is None:print('Cancelled');return 0
    try:perform(*pair,repack=not args.only_files)
    except Exception as e:
        print('ERROR:',e,flush=True)
        return 2
    return 0

if __name__=='__main__':sys.exit(main())
