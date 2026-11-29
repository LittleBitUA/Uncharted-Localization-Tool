#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Validate an editable external all_text.txt against the original manifest and
embedded baseline, then bind it to the existing, proven BSP/HG2/font pipeline.
No game files touched by validation. Only translation lines may differ.
"""
from __future__ import annotations
from pathlib import Path
import hashlib, shutil, tempfile
from core.txt_format import HEADER, decode_line

ROOT = Path(__file__).resolve().parent
BASE = ROOT/'payload'/'all_text.txt'
MANIFEST = ROOT/'payload'/'all_text_sources.json'
INDEX = ROOT/'payload'/'all_text_index.tsv'
SNAPSHOT = ROOT/'payload'/'last_approved_all_text.txt'


class InputError(ValueError): pass

def _file_blocks(path):
    with Path(path).open('r',encoding='utf-8-sig',newline=None) as f:
        while True:
            a=f.readline()
            if not a:
                return
            b=f.readline();c=f.readline()
            if not b or not c or c!='\n':
                raise InputError('Неповний блок або немає порожнього рядка-роздільника у '+str(path))
            if not a.endswith('\n') or not b.endswith('\n'):
                raise InputError('Пошкоджені переноси фізичних рядків')
            h=HEADER.fullmatch(a[:-1])
            if not h:
                raise InputError('Порушено формат заголовка: '+repr(a[:120]))
            yield a[:-1],b[:-1],h

def analyze_txt(path):
    path=Path(path).expanduser().resolve()
    if not path.is_file(): raise InputError('Не знайдено TXT: '+str(path))
    if path.stat().st_size > 64*1024*1024:raise InputError('TXT завеликий (понад 64 МіБ).')
    originals=_file_blocks(BASE); revisions=_file_blocks(path)
    total=0;translated=0;baseline=0;new=0;modified=0;active=set();lost=[]
    translatable=0;per_total={};per_done={}
    for first,second in zip(originals,revisions):
        orig_header,orig_ua,orig=first
        new_header,new_ua,cur=second
        total+=1
        fname=cur['filename']
        if cur['english'] not in ('','**'):
            translatable+=1;per_total[fname]=per_total.get(fname,0)+1
            if new_ua:per_done[fname]=per_done.get(fname,0)+1
        if new_header != orig_header:
            raise InputError('TXT не належить до цього дампа гри: заголовок відрізняється у записі '+str(total)+
                '\nОчікується: '+orig_header[:220]+'\nЗнайдено: '+new_header[:220])
        if orig_ua: baseline+=1
        if orig_ua and not new_ua:lost.append((cur['filename'],cur['index']))
        if new_ua:
            translated+=1;active.add(cur['filename'])
            if not orig_ua:new+=1
            elif orig_ua!=new_ua:modified+=1
            english=decode_line(cur['english'],total*3-2)
            translation=decode_line(new_ua,total*3-1)
            if english in ('','**'):
                raise InputError(f'Службовий запис не можна перекладати: {cur["filename"]} #{cur["index"]}')
            # Key placeholders and target-side control tokens must survive a translation.
            import re
            tokens=re.findall(r'(?:%[A-Za-z0-9_.]+|@[A-Za-z0-9_]+@|\{[0-9]+\}|\|(?:A|LA|S|T|C|X|L1|R1|D-PAD-LR|SELECT)\|)',english)
            missing=[tok for tok in tokens if translation.count(tok)<tokens.count(tok)]
            if missing:
                raise InputError('Відсутній службовий токен у '+cur['filename']+' #'+cur['index']+': '+', '.join(missing))
    try:next(originals)
    except StopIteration:pass
    else:raise InputError('Зовнішній TXT має менше записів, ніж оригінал.')
    try:next(revisions)
    except StopIteration:pass
    else:raise InputError('Зовнішній TXT має зайві записи.')
    if lost:
        raise InputError('Зникли раніше затверджені переклади: '+', '.join(f'{a} #{b}' for a,b in lost[:6])+'. Встановлення зупинено.')
    if total!=10602:
        raise InputError(f'Кількість записів не збігається: {total} замість 10 602.')
    if baseline!=679:
        raise InputError(f'Пошкоджений контрольний TXT у пакеті: {baseline} замість 679.')
    if SNAPSHOT.exists() and SNAPSHOT.resolve()!=path:
        for n,(approved,current) in enumerate(zip(_file_blocks(SNAPSHOT),_file_blocks(path)),1):
            if approved[1] and not current[1]:
                raise InputError(f'У TXT втрачено переклад, уже прийнятий попередньою збіркою: запис #{n}.')
    return {'file':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
            'records':total,'previous':baseline,'new':new,'edited':modified,
            'translated':translated,'bsp_count':len(active),
            'translatable':translatable,'bsp_total':len(per_total),
            'bsp_complete':sum(1 for k,v in per_total.items() if per_done.get(k,0)==v),
            'status':'TEXT-STRUCTURE-PASS / NOT-GAME-TESTED'}

class ActivePayload:
    """A temporary, isolated manifest folder for existing packers; never edits bundled base."""
    def __init__(self,file):self.file=Path(file);self.temp=None
    def __enter__(self):
        result=analyze_txt(self.file)
        self.temp=tempfile.TemporaryDirectory(prefix='uga_live_input_')
        root=Path(self.temp.name)
        shutil.copyfile(self.file,root/'all_text.txt')
        shutil.copyfile(MANIFEST,root/'all_text_sources.json')
        shutil.copyfile(INDEX,root/'all_text_index.tsv')
        import game_test,build_test,nativ_font_lab
        self.previous=(game_test.PAYLOAD,game_test.TRANSLATIONS,
                       build_test.PAYLOAD,nativ_font_lab.PAYLOAD)
        game_test.PAYLOAD=root
        game_test.TRANSLATIONS=result['translated']
        build_test.PAYLOAD=root
        nativ_font_lab.PAYLOAD=root/'all_text.txt'
        self.result=result
        return result
    def __exit__(self,*exc):
        import game_test,build_test,nativ_font_lab
        if hasattr(self,'previous'):
            game_test.PAYLOAD,game_test.TRANSLATIONS,build_test.PAYLOAD,nativ_font_lab.PAYLOAD=self.previous
        if self.temp:self.temp.cleanup()

def remember_successful_txt(path):
    """Protect all translations used in a successfully built patch against future accidental loss."""
    path=Path(path).resolve()
    analyze_txt(path)
    if path==SNAPSHOT.resolve():return
    staging=SNAPSHOT.with_name(SNAPSHOT.name+'.tmp')
    if staging.exists():raise InputError('Знайдено незавершене збереження еталону TXT: '+str(staging))
    try:
        shutil.copyfile(path,staging)
        staging.replace(SNAPSHOT)
    finally:
        if staging.exists():staging.unlink()
