#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Uncharted PS4 TSTRM inspector (read only, no claimed texture decoding).

Produces bounded binary samples to establish the streaming container layout, with
optional CSV dictionary previews. Never reads a whole multi-GB .pak into memory.
"""
from __future__ import annotations
import argparse
import csv
import datetime
import hashlib
import io
import json
import re
import struct
import zipfile
from pathlib import Path

SAMPLES = (('head', 0, 65536), ('quarter', .25, 8192),
           ('middle', .50, 16384), ('threequarter', .75, 8192), ('tail', 1, 32768))
KNOWN = (b'DDS ',b'\x89PNG\r\n\x1a\n',b'PSAR',b'PK\x03\x04',b'KTX ',b'\xabKTX 20\xbb',b'\x28\xb5\x2f\xfd')


def guess_profile(name, header):
    """Names are only a hint; an actual format identification needs file bytes."""
    if len(header)>=4 and struct.unpack_from('<I',header)[0]==0xA79:
        return 'PS3_NAUGHTY_PAK_0xA79'
    if re.search(r'(?:^|-)tstrm(?:-\d+)?\.pak$',name,re.I):
        return 'PS4_TSTRM_CANDIDATE_UNVERIFIED'
    if header.startswith(b'PSAR'):
        return 'PSARC_NOT_PAK'
    return 'UNKNOWN_PAK'


def preview_one(path):
    p=Path(path)
    if not p.is_file():raise ValueError('Файл не існує: '+str(p))
    size=p.stat().st_size
    with p.open('rb') as f: header=f.read(256)
    return {'file':p.name,'size':size,'profile':guess_profile(p.name,header),
            'first_32_hex':header[:32].hex(' ').upper(),
            'first_32_ascii':''.join(chr(x) if 32<=x<=126 else '.' for x in header[:32])}


def _samples_for_file(p):
    n=p.stat().st_size
    meta={'file':p.name,'size':n}
    sample_records=[]
    with p.open('rb') as f:
        beginning=f.read(256)
        meta['profile']=guess_profile(p.name,beginning)
        meta['first_64_hex']=beginning[:64].hex(' ').upper()
        meta['first_64_ascii']=''.join(chr(c) if 32<=c<=126 else '.' for c in beginning[:64])
        seen=set()
        for name,where,length in SAMPLES:
            # fractional positions land in the interior; tail is right aligned.
            offset = (max(0,n-length) if where==1 else
                      min(max(0,int(n*where)-(0 if where==0 else length//2)),max(0,n-length)))
            if offset in seen:continue
            seen.add(offset)
            f.seek(offset)
            payload=f.read(min(length,n-offset))
            hits=[]
            for magic in KNOWN:
                begin=payload.find(magic)
                if begin>=0: hits.append({'signature':magic.hex(),'relative_sample_offset':begin,
                                          'absolute_offset':offset+begin})
            sample_records.append((name,offset,payload,hits))
    meta['samples']=[{'name':s,'offset':o,'size':len(b),
                      'sha256':hashlib.sha256(b).hexdigest(),'signatures':hits}
                     for s,o,b,hits in sample_records]
    return meta,sample_records


def dictionary_preview(path):
    p=Path(path)
    if not p.is_file():raise ValueError('Словник не знайдено: '+str(p))
    size=p.stat().st_size
    with p.open('rb') as f:sample=f.read(65536)
    codec='utf-8-sig'
    for candidate in ('utf-8-sig','utf-16','cp1252'):
        try: sample.decode(candidate);codec=candidate;break
        except UnicodeError:continue
    # csv.Sniffer often guesses incorrectly for narrow or technical CSV files.
    first=sample.decode(codec,errors='replace').splitlines()[0] if sample else ''
    delim='\t' if first.count('\t')>max(first.count(','),first.count(';')) else ';' if first.count(';')>first.count(',') else ','
    rows=[];columns=[]
    with p.open('r',encoding=codec,errors='replace',newline='') as f:
        reader=csv.reader(f,delimiter=delim)
        for i,row in enumerate(reader):
            if i==0:columns=row
            elif i<=40:rows.append(row)
            else:break
    return {'file':p.name,'size':size,'encoding_guess':codec,'delimiter':delim,
            'columns':columns,'sample_rows':rows}


def find_dictionary_near(stream_files):
    parents={Path(p).resolve().parent for p in stream_files}
    for parent in sorted(parents):
        for folder in (parent,parent.parent,parent.parent/'texturedict1'/'ps4',parent.parent.parent/'texturedict1'/'ps4'):
            p=folder/'TextureDictionaries.csv'
            if p.is_file():return p
    return None


def generate_report(stream_files, output_root, dictionary=None):
    files=list(dict.fromkeys(str(Path(p).expanduser().resolve()) for p in stream_files))
    if not files:raise ValueError('Додай хоча б один файл tstrm.pak.')
    if len(files)>100:raise ValueError('Можна перевірити до 100 архівів за раз.')
    for p in files:
        if not Path(p).is_file():raise ValueError('Відсутній файл '+str(p))
        if Path(p).suffix.lower()!='.pak':raise ValueError('Очікується .pak: '+str(p))
    candidates={Path(p).name.casefold() for p in files}
    if len(candidates)!=len(files):raise ValueError('Архіви з однаковими назвами: звіт неоднозначний.')
    if dictionary:
        dictionary=Path(dictionary)
        if not dictionary.is_file():raise ValueError('Немає обраного TextureDictionaries.csv')
    else:dictionary=find_dictionary_near(files)
    now=datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    root=Path(output_root).expanduser().resolve()/'PS4_TSTRM_DIAGNOSTICS'
    root.mkdir(parents=True,exist_ok=True)
    destination=root/f'TSTRM_REPORT_{now}.zip'
    if destination.exists():
        n=2
        while destination.with_stem(destination.stem+'_'+str(n)).exists():n+=1
        destination=destination.with_stem(destination.stem+'_'+str(n))
    reports=[]
    with zipfile.ZipFile(destination,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
        for filepath in files:
            p=Path(filepath)
            report,samples=_samples_for_file(p)
            reports.append(report)
            for name,offset,data,_ in samples:
                archive.writestr(f'SAMPLES/{p.name}/{name}_0x{offset:X}.bin',data)
        csv_report=None
        if dictionary:
            csv_report=dictionary_preview(dictionary)
            # Sample, not full CSV: prevents inadvertently packing huge data.
            with dictionary.open('rb') as f:csv_head=f.read(262144)
            archive.writestr('DICTIONARY/TextureDictionaries_FIRST_256KB.bin',csv_head)
        overall={'tool':'Uncharted PS4 TSTRM Inspector v1.7',
                 'purpose':'read-only diagnostic; NOT a TSTRM texture extractor',
                 'utc_created':datetime.datetime.now(datetime.timezone.utc).isoformat(),
                 'format_status':'PS4 TSTRM stream layout not verified against full real archive',
                 'archives':reports,'dictionary':csv_report,
                 'next_step':'Analyze raw stream and dictionary together to identify offsets, block lengths, codecs and swizzle before implementing texture export.'}
        archive.writestr('REPORT.json',json.dumps(overall,ensure_ascii=False,indent=2))
        archive.writestr('README_UA.txt',
          'ДІАГНОСТИКА PS4 TSTRM — UNCHARTED\n\n'
          'ЦЕ НЕ РОЗПАКОВАНІ ТЕКСТУРИ. Модуль лише визначає початкові сигнатури та\n'
          'записує контрольні зразки різних ділянок потокових архівів.\n'
          'Кожен зразок має зміщення в REPORT.json; жодного оригінального PAK не змінено.\n'
          'Щоб створити робочий PS4 декодер, потрібні цей архів і TextureDictionaries.csv\n'
          '(якщо його не було в пакеті). Підміна текстур та збирання PAK не реалізовані.\n')
    return {'message': f'Діагностику створено: {len(files)} PS4/PAK, словник: {"є" if dictionary else "не знайдено"}. Текстури НЕ декодовано.',
            'output':str(root),'archive':str(destination), 'count':len(files), 'dictionary_found':bool(dictionary)}


def main():
    parser=argparse.ArgumentParser(description='PS4 TSTRM read-only diagnostics')
    parser.add_argument('files',nargs='+',help='chunk-*-tstrm.pak / common-tstrm.pak')
    parser.add_argument('--dictionary',help='TextureDictionaries.csv')
    parser.add_argument('--out',default='Uncharted-Output')
    args=parser.parse_args()
    print(json.dumps(generate_report(args.files,args.out,args.dictionary),ensure_ascii=False,indent=2))

if __name__=='__main__':main()
