#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Uncharted: Golden Abyss in-game test kit, current Ukrainian v20 + menu test v25.

Build from user's OWN clean decrypted game archive only. Never overwrites source.
Tested structurally with fixture data, not on PS Vita.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import queue
import re
import shutil
import sys
import tempfile
import threading
import traceback
from pathlib import Path

import build_test as old
import build_safe_probe as probe
from core import hg2_core as hg2, bsp_core as bsp, txt_format as txt

HERE=Path(__file__).resolve().parent
PAYLOAD=HERE/'payload'
RECORDS=10602
TRANSLATIONS=679

class TestError(Exception): pass

def log(*args):
    print(*args,flush=True)

def validate_payload():
    """Full 10,602-record check, no deduplicating repeated English source text."""
    p=PAYLOAD/'all_text.txt'
    manifest=json.loads((PAYLOAD/'all_text_sources.json').read_text('utf-8'))
    if manifest.get('version')!=2 or len(manifest.get('sources',[]))!=191:
        raise TestError('Маніфест all_text_sources.json має бути v2, на 191 BSP.')
    targets=[]; changed=0; total=0
    with p.open(encoding='utf-8-sig',newline=None) as handle:
        for src in manifest['sources']:
            name=src['path']; has=False
            for i in range(1,src['rows']+1):
                a=handle.readline();b=handle.readline();c=handle.readline(); total+=1
                if not a or not b or c!='\n':
                    raise TestError(f'Пошкоджений блок запису {total}, очікувався порожній рядок.')
                h=txt.HEADER.fullmatch(a.rstrip('\n'))
                if not h or h['filename']!=name or int(h['index'])!=i:
                    raise TestError(f'Невідповідність заголовка #{total}.')
                ua=txt.decode_line(b.rstrip('\n'),total*3-1)
                en=txt.decode_line(h['english'],total*3-2)
                if ua:
                    if en in ('','**'):
                        raise TestError(f'Заборонений переклад службового рядка {name} #{i}')
                    has=True;changed+=1
            if has:targets.append(name)
        if handle.read(1):raise TestError('Зайвий текст після останнього блока all_text.txt')
    if total!=RECORDS or changed!=TRANSLATIONS:
        raise TestError(f'Перевірка перекладу не пройдена: {total}/{RECORDS} записів, {changed}/{TRANSLATIONS} UA.')
    old.PAYLOAD=PAYLOAD
    old.SCENES=tuple(targets)
    old.EXPECTED_TRANSLATIONS=TRANSLATIONS
    old.EXPECTED_RECORDS=RECORDS
    sources,translations=old.read_payload()
    return sources,translations,targets

def safe_generate_fonts(ttf:Path, extracted:Path, replacements:Path, groups:list):
    """No old small-in-default fallback. Refuse insufficient native atlas."""
    from core import font_core, font_text, font_expand
    if not ttf.is_file():raise TestError('Не знайдено TTF: '+str(ttf))
    if not groups:raise TestError('Не вибрано повного набору шрифтів у HG2.')
    inventory=font_text.inspect(PAYLOAD/'all_text.txt',ttf_path=ttf)
    missing=inventory.get('missing_ttf')
    if missing:
        raise TestError('Зовнішньому TTF бракує символів: '+str(missing))
    chars=inventory['chars']
    results=[]
    for group in groups:
        paths=group['paths'];label=group['folder']
        log('Генерація шрифтів:',label)
        for name in ('default','small'):
            fnt=hg2.path_in(extracted,paths[name+'.bsfnt'])
            tex=hg2.path_in(extracted,paths[name+'_0.bstex'])
            output_fnt=hg2.path_in(replacements,paths[name+'.bsfnt'])
            output_tex=hg2.path_in(replacements,paths[name+'_0.bstex'])
            output_fnt.parent.mkdir(parents=True,exist_ok=True)
            output_tex.parent.mkdir(parents=True,exist_ok=True)
            pixel_size=font_core.matching_pixel_size(fnt,ttf)
            try:
                # Preserve original geometry where native 256x256 fit is proven;
                # otherwise build an isolated 512x512 experimental atlas.
                try:
                    result=font_core.build_ukrainian(fnt,tex,ttf,output_fnt,output_tex,
                        pixel_size=pixel_size,chars=chars)
                except ValueError as no_space:
                    if 'Немає вільного місця' not in str(no_space):raise
                    log('Атлас 256×256 замалий для',name,'— розширюю до 512×512 (ЕКСПЕРИМЕНТ Nativ).')
                    result=font_expand.build_extended_font(fnt,tex,ttf,output_fnt,output_tex,
                        pixel_size=pixel_size,chars=chars,
                        preview_png=output_tex.with_suffix('.png'))
            except Exception as e:
                raise TestError(
                    f'Не вдалося створити власний український {name}-атлас у папці {label}. '
                    'МАЛИЙ шрифт не підставляється замість default, бо це псувало відображення. '
                    'Спробуйте режим без зміни шрифтів або інший сумісний TTF. '\
                    +str(e)) from e
            coverage=font_text.inspect(PAYLOAD/'all_text.txt',font_path=output_fnt)
            if coverage.get('missing_font'):
                raise TestError('Готовому шрифту бракує символів '+str(coverage['missing_font']))
            font_core.gxt_info(output_tex)
            results.append({'folder':label,'style':name,'new_glyphs':result['added'],
                            'pixel_size':pixel_size})
            log(f'PASS: {name}: нових знаків {result["added"]}; атлас {result.get("dimensions", "256×256")}')
    return results

def untouched_fonts(source,output):
    return probe.verify_font_bytes_same(source,output)

def build(archive:Path,out:Path,mode='ua',ttf:Path|None=None,font_group=None,only_bsp=False):
    archive=archive.expanduser().resolve()
    out=out.expanduser().resolve()
    if mode not in ('ua','probe','both'):raise TestError('Невідомий режим.')
    if not archive.is_file():raise TestError('Не знайдено оригінальний gamedata.bin.')
    if out.exists() and any(out.iterdir()):
        raise TestError('Вихідна папка не порожня. Створіть нову.')
    if archive==out or archive in out.parents:
        raise TestError('Папка результату не може бути вкладена в оригінальний файл.')
    srcs,trans,scenes=validate_payload()
    log(f'Перевірено {RECORDS} оригінальних записів; {TRANSLATIONS} UA у {len(scenes)} файлах BSP')
    records=hg2.read_index(archive)
    lookup={r['name'].replace('\\','/').casefold():r for r in records}
    selected=set(scenes if mode in ('ua','both') else [])
    if mode in ('probe','both'):
        selected.update(probe.PROBES)
    missing=[x for x in sorted(selected) if x.casefold() not in lookup]
    if missing:raise TestError('У gamedata.bin відсутні потрібні BSP: '+', '.join(missing[:5]))
    # Probes are always independent of current translated records.
    if mode=='both':
        overlap={(rel,row) for (rel,row) in trans if rel in probe.PROBES and row in probe.PROBES[rel]}
        if overlap: raise TestError('ASCII-позначки перезаписали б переклад: '+repr(overlap))
    groups=[]
    if ttf:
        all_groups=old.font_groups_in_hg2(records)
        if font_group:
            groups=old.resolve_font_groups(records,[font_group],True)
        elif len(all_groups)==1:
            groups=all_groups
        else:
            raise TestError('Потрібно вибрати папку шрифтів у HG2. Доступні: '+
                            ', '.join(g['folder'] for g in all_groups) if all_groups else 'В архіві немає повного набору шрифтів.')
        for g in groups:selected.update(g['paths'].values())
    out.mkdir(parents=True,exist_ok=True)
    checks=[]; diag=[];font_checks=[]; archive_new=None;unchanged=None
    with tempfile.TemporaryDirectory(prefix='uga_v20_',dir=out) as td:
        extracted=Path(td)
        indexes=[lookup[x.casefold()]['index'] for x in sorted(selected)]
        log(f'Витягую {len(indexes)} ресурсів із чистого HG2…')
        hg2.extract(archive,extracted,records=records,selection=indexes)
        replacements=out/'replacements'
        replacements.mkdir(parents=True,exist_ok=True)
        if mode in ('ua','both'):
            log(f'Збираю {TRANSLATIONS} українських реплік…')
            checks=old.verify_and_pack(srcs,trans,extracted,replacements)
        if mode in ('probe','both'):
            log('Додаю 5 тестових ASCII-позначок у 5 окремих BSP…')
            diag=probe.patch_probes(srcs,extracted,replacements)
        if ttf:
            log('Спроба побудувати рідні атласи кирилиці (без підміни default → small)…')
            font_checks=safe_generate_fonts(ttf,extracted,replacements,groups)
        if not only_bsp:
            filename={'ua':'gamedata_UA180_MENU_TEST.bin','probe':'gamedata_ASCII_PROBE.bin',
                      'both':'gamedata_UA180_MENU_PLUS_PROBE.bin'}[mode]
            archive_new=out/filename
            log('Перепаковую КОПІЮ HG2. Оригінал НЕ змінюється…')
            hg2.repack(archive,replacements,archive_new,permit_growth=True)
            if not ttf:
                log('Перевіряю побайтову незмінність ВСІХ шрифтових ресурсів…')
                unchanged=untouched_fonts(archive,archive_new)
                log('PASS: шрифти незмінні:',unchanged)
    report={'status':'structural_only_NOT_tested_on_Vita',
            'source_file':str(archive),'mode':mode,'translations':sum(c['translated_rows'] for c in checks),
            'translated_bsp':len(checks),'records':RECORDS,'ascii_probes':sum(len(p['markers']) if isinstance(p.get('markers'),list) else p['markers'] for p in diag),
            'probe_bsp':len(diag),'original_fonts_unchanged_count':unchanged,
            'generated_fonts':font_checks,'font_warning':('UNCHANGED: Ukrainian glyphs may not render without a working Cyrillic font' if not ttf else 'Experimental Cyrillic fonts: in-game validation required'),
            'output_archive':str(archive_new) if archive_new else None,
            'files':checks,'probes':diag}
    (out/'RESULTS_TEST.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n','utf-8')
    (out/'README_RESULT_UA.txt').write_text(
        f'Uncharted: Golden Abyss — тестова збірка v20\n'
        f'Перекладених реплік: {report["translations"]}\n'
        f'Діагностичних ASCII-позначок: {report["ascii_probes"]}\n'
        f'Вихідний файл: {str(archive_new) if archive_new else "Лише окремі BSP у replacements"}\n'
        'Це експериментальна збірка; робота на PS Vita не підтверджена.\n'
        'Відновіть резервну копію оригіналу після тестування.\n',encoding='utf-8')
    log('ГОТОВО:',out)
    return report

def gui():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, scrolledtext
    root=tk.Tk();root.title('Uncharted: Golden Abyss — Project Nativ Font + UA Test v21')
    root.geometry('835x680');root.minsize(750,590)
    outer=ttk.Frame(root,padding=15);outer.pack(fill='both',expand=True)
    ttk.Label(outer,text='UNCHARTED: GOLDEN ABYSS · PROJECT NATIV · FONT TEST v21',font=('Segoe UI',16,'bold')).pack(anchor='w',pady=(0,5))
    ttk.Label(outer,text='US PCSA00029 v1.00 • кириличні шрифти + 179 субтитрів і пункт меню • Python 3.10+',foreground='#555').pack(anchor='w',pady=(0,14))
    archive=tk.StringVar();dest=tk.StringVar();ttf=tk.StringVar();group=tk.StringVar()
    mode=tk.StringVar(value='ua');bsp_only=tk.BooleanVar(value=False);messages=queue.Queue()
    def browse_archive():
        f=filedialog.askopenfilename(title='Виберіть ЧИСТИЙ розшифрований gamedata.bin',filetypes=[('BIN archive','*.bin'),('All files','*.*')]);
        if f:archive.set(f)
    def browse_dest():
        f=filedialog.askdirectory(title='Виберіть папку, де буде створено НОВУ підпапку результату');
        if f:dest.set(f)
    def browse_ttf():
        f=filedialog.askopenfilename(title='Власний шрифт TTF із кирилицею, необов’язково',filetypes=[('TTF font','*.ttf'),('OTF font','*.otf'),('All files','*.*')]);
        if f:ttf.set(f)
    for label,var,cb in [
        ('1. Чистий розшифрований gamedata.bin',archive,browse_archive),
        ('2. Папка, у якій створиться нова збірка',dest,browse_dest),
        ('3. TTF із кирилицею (ОБОВ’ЯЗКОВО для тесту шрифтів)',ttf,browse_ttf)]:
        ttk.Label(outer,text=label).pack(anchor='w')
        r=ttk.Frame(outer);r.pack(fill='x',pady=(3,10))
        ttk.Entry(r,textvariable=var).pack(side='left',fill='x',expand=True)
        ttk.Button(r,text='Обрати…',command=cb).pack(side='left',padx=(7,0))
    ttk.Label(outer,text='Папка шрифтів усередині HG2 (заповнюйте лише якщо декілька наборів)').pack(anchor='w')
    ttk.Entry(outer,textvariable=group).pack(fill='x',pady=(3,10))
    ttk.Label(outer,text='Режим перевірки').pack(anchor='w')
    for value,text in [
        ('ua','179 реплік + меню (без діагностичних написів)'),
        ('both','180 перекладених рядків + 5 латинських ASCII-позначок'),
        ('probe','Лише 5 ASCII-позначок (діагностика без кирилиці)')]:
        ttk.Radiobutton(outer,text=text,variable=mode,value=value).pack(anchor='w',pady=2)
    ttk.Checkbutton(outer,text='Тільки BSP (не збирати нову копію gamedata.bin)',variable=bsp_only).pack(anchor='w',pady=(7,7))
    notice=('УВАГА: без власного українського шрифту кирилиця може відображатися неправильно. '
        'Якщо вказано TTF, генерація атласів експериментальна: за браком місця атлас буде розширено до 512×512 (сумісність перевіряє користувач у Nativ), '
        'а не підмінено default на small. Оригінал завжди залишається без змін.')
    ttk.Label(outer,text=notice,wraplength=785,foreground='#8a4100').pack(anchor='w',pady=(5,8))
    bar=ttk.Frame(outer);bar.pack(fill='x')
    start=ttk.Button(bar,text='СТВОРИТИ ТЕСТОВУ ЗБІРКУ');start.pack(side='left')
    status=tk.StringVar(value='Готово до запуску');ttk.Label(bar,textvariable=status).pack(side='left',padx=12)
    pane=scrolledtext.ScrolledText(outer,height=12,font=('Consolas',9),state='disabled',wrap='word');pane.pack(fill='both',expand=True,pady=(12,0))
    def emit(line):messages.put(('line',line))
    def worker(a,o,m,font,fg,bsp):
        import builtins
        original=old.report
        old.report=lambda message:emit(message)
        try:
            with intercept():
                report=build(Path(a),Path(o),m,Path(font) if font else None,fg or None,bsp)
            messages.put(('ok',report))
        except Exception as exc:
            messages.put(('error',str(exc)))
        finally:old.report=original
    # Background thread stdout redirection is unsafe for concurrent windows; capture explicit log messages.
    class intercept:
        def __enter__(self):
            global log
            self.old=log
            log=lambda *args:emit(' '.join(map(str,args)))
        def __exit__(self,*exc):
            global log
            log=self.old
    def start_job():
        if not archive.get() or not dest.get():
            messagebox.showerror('Бракує даних','Виберіть оригінальний gamedata.bin та папку результату.');return
        if ttf.get() and not messagebox.askyesno('Експериментальні шрифти',
              'Українські шрифти створюються експериментально, але без небезпечної підміни default на small. Продовжити?'):return
        parent=Path(dest.get());out=parent/'UGA_NATIV_FONT_UA180_MENU_v25'
        if out.exists():
            k=2
            while (parent/f'UGA_NATIV_FONT_UA180_MENU_v25_{k}').exists():k+=1
            out=parent/f'UGA_NATIV_FONT_UA180_MENU_v25_{k}'
        pane.configure(state='normal');pane.delete('1.0','end');pane.configure(state='disabled')
        status.set('Збирання…');start.configure(state='disabled')
        threading.Thread(target=worker,args=(archive.get(),str(out),mode.get(),ttf.get(),group.get().strip(),bsp_only.get()),daemon=True).start()
    start.configure(command=start_job)
    def poll():
        try:
            while True:
                kind,item=messages.get_nowait()
                if kind=='line':
                    pane.configure(state='normal');pane.insert('end',item+'\n');pane.see('end');pane.configure(state='disabled')
                else:
                    start.configure(state='normal')
                    if kind=='ok':
                        status.set('Збірку створено')
                        messagebox.showinfo('Готово','Тестовий комплект створено.\n\n'+str(item['output_archive'] or 'Окремі BSP')+'\n\nЗбережіть оригінал перед грою.')
                    else:
                        status.set('Помилка');messagebox.showerror('Збірку зупинено',str(item))
        except queue.Empty:pass
        root.after(100,poll)
    poll();root.mainloop()

def main():
    p=argparse.ArgumentParser(description='Golden Abyss: in-game test builder v25 (180 independent UA records)')
    p.add_argument('--archive',help='Clean decrypted gamedata.bin')
    p.add_argument('--out',help='NEW EMPTY output folder')
    p.add_argument('--mode',choices=['ua','probe','both'],default='ua')
    p.add_argument('--ttf',help='Optional OWN font with Cyrillic glyphs; no font files bundled')
    p.add_argument('--font-group',help='Exact folder of font set in HG2 (if multiple)')
    p.add_argument('--only-bsp',action='store_true')
    p.add_argument('--self-check',action='store_true')
    args=p.parse_args()
    try:
        if args.self_check:
            sources,changes,scenes=validate_payload()
            print(f'PASS: {RECORDS} rows; {len(changes)} independent translated records in {len(scenes)} BSP')
            return 0
        if args.archive and args.out:
            build(Path(args.archive),Path(args.out),args.mode,
                  Path(args.ttf) if args.ttf else None,args.font_group,args.only_bsp)
        elif args.archive or args.out:
            p.error('--archive and --out must be given together')
        else:gui()
    except (TestError,old.TestBuildError,hg2.HG2Error,bsp.BSPError,OSError,ValueError,RuntimeError) as e:
        print('ПОМИЛКА:',str(e),file=sys.stderr);return 2
    return 0

if __name__=='__main__':sys.exit(main())
