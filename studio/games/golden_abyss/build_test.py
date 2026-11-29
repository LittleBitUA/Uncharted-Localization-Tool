#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Uncharted Golden Abyss Ukrainian subtitle proof-of-concept test builder.

Build 5 scene BSP replacements from the user's *own* decrypted HG2 gamedata.bin
and optionally produce a separate repacked game archive. No game data is bundled.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

from core import bsp_core as bsp, hg2_core as hg2, txt_format as txt

HERE = Path(__file__).resolve().parent
PAYLOAD = HERE / 'payload'
EXPECTED_TRANSLATIONS = 114
EXPECTED_RECORDS = 10602
SCENES = (
 'game/audio/vo/banks/en/mov/mov_min_game_intro.bsp',
 'game/audio/vo/banks/en/mov/mov_min_gravesite_01.bsp',
 'game/audio/vo/banks/en/mov/mov_min_gravesite_02_a.bsp',
 'game/audio/vo/banks/en/mov/mov_min_gravesite_02_b.bsp',
 'game/audio/vo/banks/en/mov/mov_min_gravesite_03.bsp',
)
FONT_FILE_NAMES = ('default.bsfnt', 'default_0.bstex',
                   'small.bsfnt', 'small_0.bstex')


class TestBuildError(RuntimeError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def report(message):
    print(message, flush=True)


def safe_target(root:Path, name:str)->Path:
    parts=hg2.parts_for(name)
    return root.joinpath(*parts)


def read_payload():
    src=PAYLOAD/'all_text.txt'
    manifest=json.loads((PAYLOAD/'all_text_sources.json').read_text(encoding='utf-8'))
    if manifest.get('version')!=2 or len(manifest.get('sources',[]))!=191:
        raise TestBuildError('Очікується повний маніфест v2 на 191 BSP')
    trans={}; translated=0; physical=0
    with src.open(encoding='utf-8-sig', newline=None) as f:
        for item in manifest['sources']:
            rel=item['path']
            for row in range(1,item['rows']+1):
                head=f.readline();ua=f.readline();separator=f.readline();physical+=1
                if not head or not ua or separator!='\n':
                    raise TestBuildError(f'Пошкоджений текстовий блок {physical}')
                h=txt.HEADER.fullmatch(head.rstrip('\n'))
                if not h or h['filename']!=rel or int(h['index'])!=row:
                    raise TestBuildError(f'Невідповідність заголовка в записі {physical}')
                english=txt.decode_line(h['english'],physical*3-2)
                translation=txt.decode_line(ua.rstrip('\n'),physical*3-1)
                if translation:
                    if english in ('','**'):
                        raise TestBuildError(f'Службовий рядок не можна перекладати: {rel} #{row}')
                    if rel not in SCENES:
                        raise TestBuildError('Несподіваний переклад поза п’ятьма сценами: '+rel)
                    trans[(rel,row)]=(int(h['id'],16),english,translation)
                    translated+=1
        if f.read(1):raise TestBuildError('Зайві символи в кінці all_text.txt')
    if physical!=EXPECTED_RECORDS or translated!=EXPECTED_TRANSLATIONS:
        raise TestBuildError(f'Очікувалося {EXPECTED_RECORDS}/{EXPECTED_TRANSLATIONS}, отримано {physical}/{translated}')
    srcs={x['path']:x for x in manifest['sources']}
    if set(rel for rel,row in trans)!=set(SCENES):
        raise TestBuildError('Не всі п’ять сцен присутні в перекладі')
    report(f'Переклад: {physical} записів, {translated} перекладених, {len(SCENES)} сюжетних BSP')
    return srcs,trans


def font_groups_in_hg2(records):
    """Find *complete* four-resource font groups by exact archive folder."""
    groups={}
    for r in records:
        name=r['name'].replace('\\','/')
        base=name.rsplit('/',1)[-1].casefold()
        if base not in FONT_FILE_NAMES:continue
        folder=name.rsplit('/',1)[0] if '/' in name else ''
        key=folder.casefold()
        group=groups.setdefault(key,{'folder':folder,'paths':{}})
        if base in group['paths']:
            raise TestBuildError('У HG2 знайдено однакове ім’я в одній папці шрифтів: '+folder)
        group['paths'][base]=name
    return sorted((g for g in groups.values() if set(g['paths'])==set(FONT_FILE_NAMES)),
                  key=lambda g:g['folder'].casefold())


def resolve_font_groups(records, selected_groups=(), font_enabled=False):
    groups=font_groups_in_hg2(records)
    choices=list(selected_groups or ())
    if not font_enabled:return []
    if choices:
        matched=[]
        for wanted in choices:
            cleaned=wanted.replace('\\','/').strip('/').casefold()
            if cleaned=='*':
                matched=list(groups)
                break
            item=next((x for x in groups if x['folder'].strip('/').casefold()==cleaned),None)
            if item is None:
                raise TestBuildError('Невідома або неповна папка шрифтів: '+wanted+'\nДоступні повні комплекти: '+(', '.join(x['folder'] for x in groups) or '(немає)'))
            if item not in matched:matched.append(item)
        return matched
    if len(groups)==1:
        report('Шрифти: знайдено єдиний повний комплект: '+groups[0]['folder'])
        return groups
    if len(groups)>1:
        report('УВАГА: є кілька комплектів шрифтів. ЖОДНОГО не вибрано, щоб не пошкодити інші ресурси.')
        for i,g in enumerate(groups,1):report(f'  {i}. {g["folder"]}')
        report('Запустіть через GUI й виберіть потрібні комплекти або задайте --font-group "ПОВНИЙ/ШЛЯХ"')
    else:
        report('УВАГА: у HG2 немає жодного повного комплекту чотирьох шрифтових ресурсів.')
        for basename in FONT_FILE_NAMES:
            paths=[r['name'] for r in records if r['name'].replace('\\','/').rsplit('/',1)[-1].casefold()==basename]
            report('  '+basename+': '+(', '.join(paths[:8]) if paths else '(не знайдено)'))
    return []


def extract_needed_from_hg2(archive:Path, temp:Path, sources, font_enabled=False,selected_groups=()):
    if not archive.is_file():raise TestBuildError('Не знайдено архів: '+str(archive))
    records=hg2.read_index(archive)
    by_key={r['name'].replace('\\','/').casefold():r for r in records}
    selected=[]
    for rel in SCENES:
        r=by_key.get(rel.casefold())
        if r is None:raise TestBuildError('У HG2 відсутній сюжетний BSP: '+rel)
        selected.append(r['index'])
    font_groups=resolve_font_groups(records, selected_groups, font_enabled)
    for group in font_groups:
        for path in group['paths'].values():
            selected.append(by_key[path.casefold()]['index'])
    hg2.extract(archive,temp,records=records,selection=selected,overwrite=False)
    return temp,font_groups


def verify_and_pack(sources, translations, originals:Path, dest:Path):
    if dest.exists() and any(dest.rglob('*')):
        raise TestBuildError('Папка замін не порожня: '+str(dest))
    dest.mkdir(parents=True,exist_ok=True)
    checks=[]
    for rel in SCENES:
        orig=safe_target(originals,rel)
        if not orig.is_file():raise TestBuildError('Бракує оригінального BSP: '+str(orig))
        data=orig.read_bytes(); expected=sources[rel]
        if digest(data)!=expected['sha256']:
            raise TestBuildError('Контрольна сума оригіналу не збігається: '+rel+
                '\nПотрібна та сама версія гри, з якої експортовано all_text.txt.\nОчікується SHA256 '+expected['sha256']+
                '\nОтримано SHA256 '+digest(data))
        header,rows=bsp.parse(data)
        if len(rows)!=expected['rows']:
            raise TestBuildError('Кількість записів BSP змінилася: '+rel)
        edits=[];changed=0
        for r in rows:
            obj=bsp.to_editor(r)
            key=(rel,r['index'])
            if key in translations:
                id_hex,orig_en,ua=translations[key]
                if id_hex!=r['id'] or orig_en!=r['original']:
                    raise TestBuildError('Оригінальний ID/EN не збігається: '+rel+' #'+str(r['index']))
                obj['translation']=ua
                bsp.validate_one(r,obj,allow_newline_change=False)
                changed+=1
            edits.append(obj)
        with tempfile.TemporaryDirectory(prefix='uga_jsonl_') as tmp:
            jsonl=Path(tmp)/'scene.jsonl'
            with jsonl.open('w',encoding='utf-8',newline='\n') as f:
                for o in edits:f.write(json.dumps(o,ensure_ascii=False)+'\n')
            target=safe_target(dest,rel)
            bsp.pack_bsp(orig,jsonl,target)
        h2,rows2=bsp.parse(target.read_bytes())
        if h2!=header or len(rows2)!=len(rows) or any(
                (r['original'] if (rel,r['index']) not in translations else translations[(rel,r['index'])][2])!=r2['original']
                for r,r2 in zip(rows,rows2)):
            raise TestBuildError('Перевірка перекладеного BSP не пройшла: '+rel)
        checks.append({'source':rel,'original_sha256':digest(data),
                       'patched_sha256':digest(target.read_bytes()),
                       'original_bytes':len(data),'patched_bytes':target.stat().st_size,
                       'translated_rows':changed,'records':len(rows)})
    if sum(x['translated_rows'] for x in checks)!=EXPECTED_TRANSLATIONS:
        raise TestBuildError('Зібрано не всі '+str(EXPECTED_TRANSLATIONS)+' рядків')
    report(f'PASS: {len(SCENES)} сюжетних BSP, усі {EXPECTED_TRANSLATIONS} текстів вшито, метадані збережено')
    return checks


def prepare_fonts(font_ttf:Path, extracted:Path, dest:Path, groups:list):
    from core import font_core,font_text
    if not font_ttf.is_file():raise TestBuildError('TTF не знайдено: '+str(font_ttf))
    if not groups:
        report('УВАГА: шрифти не вибрано; українські символи можуть не відобразитися в грі.')
        return {'status':'skipped','reason':'ambiguous or incomplete font resource group'}
    inventory=font_text.inspect(PAYLOAD/'all_text.txt',ttf_path=font_ttf)
    if inventory.get('missing_ttf'):
        raise TestBuildError('Шрифт TTF не містить потрібні знаки: '+inventory['missing_ttf'])
    chars=inventory['chars']
    all_results={}
    for group in groups:
        paths=group['paths']
        if set(paths)!=set(FONT_FILE_NAMES):
            raise TestBuildError('Пошкоджений комплект шрифтів: '+group['folder'])
        work={name:safe_target(extracted,paths[name]) for name in FONT_FILE_NAMES}
        targets={name:safe_target(dest,paths[name]) for name in FONT_FILE_NAMES}
        for t in targets.values():
            if t.exists():raise TestBuildError('Файл шрифту вже існує: '+str(t))
        for t in targets.values():t.parent.mkdir(parents=True,exist_ok=True)
        result={}
        small_px=font_core.matching_pixel_size(work['small.bsfnt'],font_ttf)
        small=font_core.build_ukrainian(work['small.bsfnt'],work['small_0.bstex'],font_ttf,
                                      targets['small.bsfnt'],targets['small_0.bstex'],
                                      pixel_size=small_px,chars=chars)
        result['small']={'status':'generated','pixel_size':small_px,'added':small['added']}
        default_px=font_core.matching_pixel_size(work['default.bsfnt'],font_ttf)
        try:
            big=font_core.build_ukrainian(work['default.bsfnt'],work['default_0.bstex'],font_ttf,
                                         targets['default.bsfnt'],targets['default_0.bstex'],
                                         pixel_size=default_px,chars=chars)
            result['default']={'status':'generated','pixel_size':default_px,'added':big['added']}
        except ValueError as exc:
            # Temporary small-font fallback only for smoke test (NOT release).
            # If any failed partial outputs exist, refuse instead of overwriting.
            if targets['default.bsfnt'].exists() or targets['default_0.bstex'].exists():
                raise TestBuildError('Помилка створення default із частковим виходом: '+str(exc))
            shutil.copy2(targets['small.bsfnt'],targets['default.bsfnt'])
            shutil.copy2(targets['small_0.bstex'],targets['default_0.bstex'])
            result['default']={'status':'test_fallback_small_in_default_slot',
                               'warning':'Тестовий дрібніший шрифт, не релізний; PS Vita не перевірено.',
                               'native_error':str(exc)}
            report('УВАГА: default атлас замалий; використано ТИМЧАСОВИЙ малий шрифт.')
        for name in ('small','default'):
            font=targets[name+'.bsfnt'];tex=targets[name+'_0.bstex']
            rem=font_text.inspect(PAYLOAD/'all_text.txt',font_path=font)
            if rem['missing_font']:
                raise TestBuildError('Шрифту '+name+' бракує символів: '+rem['missing_font'])
            font_core.gxt_info(tex)
        all_results[group['folder']]=result
        report('PASS: шрифтова група '+group['folder']+'; символів: '+str(len(chars)))
    return all_results


def finish(out:Path, replacements:Path,checks:list,archive:Path|None,font_result):
    manifest={'status':'structural_only_not_vita_tested',
              'subtitle_count':EXPECTED_TRANSLATIONS,'bsp_count':len(SCENES),'repeated_auto_applied':0,
              'bsp':checks,'fonts':font_result,
              'archive':str(archive) if archive else None}
    (out/'RESULTS.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    lines=[f'UNCHARTED: GOLDEN ABYSS — ТЕСТОВИЙ ПЕРЕКЛАД ПЕРШИХ {EXPECTED_TRANSLATIONS} РЕПЛІК',
           '', 'Бінарні BSP створено з перевірених оригіналів користувача.',
           f'Кількість сцен: {len(SCENES)}', f'Перекладені репліки: {EXPECTED_TRANSLATIONS}',
           'Решта локалізації залишається англійською.',
           'Файли замін: '+str(replacements),
           'Новий HG2: '+str(archive) if archive else 'Новий HG2: не створювався',
           '', 'ПЕРЕВІРЯЄТЬСЯ ТІЛЬКИ ФОРМАТ. Працездатність PS Vita НЕ підтверджена.',
           'Не замінюйте свій оригінальний gamedata.bin без резервної копії.',
           '', 'Створені BSP:']
    for c in checks:lines.append(f"- {c['source']} ({c['translated_rows']} UA; {c['patched_bytes']} байт)")
    if font_result:
        lines+=['','ШРИФТИ: '+json.dumps(font_result,ensure_ascii=False)]
    (out/'ЗВІТ_ТЕСТОВОЇ_ЗБІРКИ.txt').write_text('\n'.join(lines)+'\n',encoding='utf-8')


def build(args):
    srcs,translations=read_payload()
    out=args.out.expanduser().resolve()
    if out.exists() and any(out.iterdir()):
        raise TestBuildError('Вихідна папка повинна бути порожньою: '+str(out))
    out.mkdir(parents=True,exist_ok=True)
    replacements=out/'replacements'
    ttf=Path(args.ttf).expanduser().resolve() if args.ttf else None
    # All errors are contained in output; the original user's archive is never written.
    with tempfile.TemporaryDirectory(prefix='uga_work_',dir=out) as staging:
        temp=Path(staging)
        if args.archive:
            archive=Path(args.archive).expanduser().resolve()
            original_tree,font_groups=extract_needed_from_hg2(archive,temp,srcs,font_enabled=bool(ttf),selected_groups=args.font_group)
        else:
            original_tree=Path(args.extracted).expanduser().resolve()
            if not original_tree.is_dir():raise TestBuildError('Не знайдено папку розпакованої гри')
            archive=None;font_groups=[]
        checks=verify_and_pack(srcs,translations,original_tree,replacements)
        font_result=None
        if ttf:
            if args.archive:
                font_result=prepare_fonts(ttf,original_tree,replacements,font_groups)
            else:
                report('УВАГА: шрифти можна зібрати з HG2, але не з --extracted у цій версії. BSP готові.')
        modified=None
        if archive and not args.only_bsp:
            dest=out/'gamedata_UA_TEST.bin'
            report('Збирання нової копії HG2, без зміни оригіналу...')
            try:
                hg2.repack(archive,replacements,dest,permit_growth=True)
            except Exception as exc:
                dest.unlink(missing_ok=True)
                report('УВАГА: HG2 не зібрано: '+str(exc))
                report('Зібрані BSP залишилися в папці replacements для ручного пакування.')
            else:
                modified=dest
                report('PASS: новий HG2 створено й перевірено. Оригінал не змінено.')
    finish(out,replacements,checks,modified,font_result)
    report('Готово: '+str(out))
    if archive and not args.only_bsp and modified is None:
        report('НЕ ЗАВЕРШЕНО: бінарні BSP готові, але HG2 потрібно запакувати окремо.')
    return 0


def choose_gui():
    try:
        from tkinter import Tk, Toplevel, Listbox, Button, Label, Frame, Scrollbar, END, EXTENDED
        from tkinter import filedialog, messagebox
        root=Tk();root.withdraw();root.attributes('-topmost',True)
        game=filedialog.askopenfilename(parent=root,title='Виберіть РОЗШИФРОВАНИЙ gamedata.bin (HG2)',filetypes=[('Game archive','*.bin'),('All files','*.*')])
        if not game:root.destroy();return None
        font=filedialog.askopenfilename(parent=root,title='Виберіть AlbertusNova.ttf (Скасувати = лише BSP)',filetypes=[('Font','*.ttf *.otf'),('All files','*.*')])
        selected=[]
        if font:
            groups=font_groups_in_hg2(hg2.read_index(Path(game)))
            if len(groups)==1:
                selected=[groups[0]['folder']]
                messagebox.showinfo('Шрифти', 'Знайдено один повний комплект шрифтів:\n'+groups[0]['folder'],parent=root)
            elif len(groups)>1:
                popup=Toplevel(root);popup.title('Вибір оригінальних шрифтів у HG2');popup.geometry('860x420');popup.attributes('-topmost',True)
                Label(popup, text='Знайдено декілька наборів. Виберіть один або декілька ЛИШЕ якщо знаєте, які використовує гра.',wraplength=800,justify='left').pack(pady=6)
                Label(popup, text='Невибрані набори залишаться без змін. Якщо не впевнені — пропустіть шрифти.').pack(pady=4)
                frame=Frame(popup);frame.pack(fill='both',expand=True)
                lb=Listbox(frame,selectmode=EXTENDED,exportselection=False)
                scroll=Scrollbar(frame,command=lb.yview);lb.configure(yscrollcommand=scroll.set)
                lb.pack(side='left',fill='both',expand=True);scroll.pack(side='right',fill='y')
                for g in groups:lb.insert(END,g['folder'] or '(корінь архіву)')
                selected_indices=[]
                def accept():
                    selected_indices.extend(lb.curselection());popup.destroy()
                def skip():popup.destroy()
                controls=Frame(popup);controls.pack(pady=8)
                Button(controls,text='Використати вибрані',command=accept).pack(side='left',padx=8)
                Button(controls,text='Пропустити шрифти',command=skip).pack(side='left',padx=8)
                popup.protocol('WM_DELETE_WINDOW',skip)
                popup.grab_set();root.wait_window(popup)
                selected=[groups[i]['folder'] for i in selected_indices]
            else:
                messagebox.showwarning('Шрифти','Не знайдено повного комплекту з чотирьох файлів в одній папці HG2. Зберемо лише BSP.',parent=root)
        path=filedialog.askdirectory(parent=root,title='Виберіть ПОРОЖНЮ папку для тестової збірки')
        root.destroy()
        if not path:return None
        return argparse.Namespace(archive=game,extracted=None,out=Path(path),ttf=font or None,
                                  only_bsp=False,font_group=selected)
    except Exception as exc:
        raise TestBuildError('Не вдалося відкрити вікно вибору файлів. Запустіть із --archive та --out: '+str(exc))


def main():
    p=argparse.ArgumentParser(description='Golden Abyss: one-click 114 Ukrainian subtitle BSP/HG2 builder')
    g=p.add_mutually_exclusive_group();g.add_argument('--archive',help='Розшифрований gamedata.bin з HG2');g.add_argument('--extracted',help='Папка UGA_extracted із BSP')
    p.add_argument('--out',type=Path,help='Порожня папка для тестової збірки')
    p.add_argument('--ttf',help='Власний TTF із підтримкою кирилиці (не постачається)')
    p.add_argument('--font-group',action='append',default=[],help='Повний шлях папки зі всіма 4 шрифтами в HG2; можна повторити. * = усі повні групи')
    p.add_argument('--only-bsp',action='store_true',help='Зібрати лише BSP, не копіювати gamedata.bin')
    args=p.parse_args()
    if not args.archive and not args.extracted:
        args=choose_gui()
        if args is None:return 0
    if not args.out:
        p.error('Потрібен --out із порожньою папкою')
    try:return build(args)
    except (TestBuildError,bsp.BSPError,hg2.HG2Error,OSError,ValueError) as exc:
        print('ПОМИЛКА:',str(exc),file=sys.stderr,flush=True)
        return 2

if __name__=='__main__':sys.exit(main())
