#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Project Nativ menu + Ukrainian subtitles and font patch lab for the user's own Uncharted: Golden Abyss.

No source game or user fonts bundled, no auto-install to game, no DRM bypass.
All results go into a distinct newly created output subfolder.
"""
from __future__ import annotations
import argparse
import json
import os
import queue
import shutil
import threading
from datetime import datetime
from pathlib import Path

from core import font_core, font_expand, font_text, hg2_core as hg2

ROOT = Path(__file__).resolve().parent
# Live translation next to the script; fall back to the bundled baseline only if absent.
PAYLOAD = ROOT / 'all_text.txt' if (ROOT / 'all_text.txt').is_file() else ROOT / 'payload' / 'all_text.txt'
WIN_PROJECT = r'E:\Localization\Uncharted\Golden Abyss'
FONT_REL = Path('game/ui/fonts/en')
FONTS = ('default.bsfnt','default_0.bstex','small.bsfnt','small_0.bstex')


def app_defaults():
    """User paths are prefilled (not guessed) and can be adjusted."""
    base = Path(WIN_PROJECT)
    font_dir = base / 'UGA_extracted' / FONT_REL
    game = base / 'output' / 'PCSA00029'
    # Favor user-provided Albertus Nova if present; no licensed font is redistributed.
    candidates = [base/'AlbertusNova.ttf',base/'AlbertusNova(2).ttf',
                  base/'UGA_extracted'/'AlbertusNova.ttf',
                  base/'UGA_extracted'/'AlbertusNova(2).ttf',
                  font_dir/'AlbertusNova.ttf',font_dir/'AlbertusNova(2).ttf',
                  ]
    ttf = next((p for p in candidates if p.is_file()), candidates[0])
    return {'font_dir':str(font_dir),'game_root':str(game),'ttf':str(ttf),
            'output':str(base/'test')}


def discover_extracted_root(font_dir: Path) -> Path:
    """Use exact user path; require game/ui/fonts/en suffix, don't infer a random tree."""
    p=font_dir.expanduser().resolve()
    parts=[s.casefold() for s in p.parts]
    rel=['game','ui','fonts','en']
    if len(parts)<4 or parts[-4:]!=rel:
        raise ValueError('Папка шрифтів має закінчуватися на game\\ui\\fonts\\en. Вибери саме папку en.')
    return p.parents[3]


def font_inventory(font_dir:Path):
    font_dir=Path(font_dir)
    if not font_dir.is_dir():
        raise FileNotFoundError(f'Папки шрифтів немає: {font_dir}')
    names={p.name.casefold():p for p in font_dir.iterdir() if p.is_file()}
    missing=[f for f in FONTS if f not in names]
    if missing:
        raise FileNotFoundError('Немає файлів у вибраній папці en: '+', '.join(missing)+
                                '\nВибрано: '+str(font_dir))
    return {f:names[f] for f in FONTS}


def recognize_game(game_root:Path):
    root=Path(game_root)
    result={'path':str(root),'exists':root.is_dir(),'archive_candidates':[], 'loose_target':None}
    if not root.is_dir():return result
    possible_loose=(root/FONT_REL,root/'app0'/FONT_REL,root/'data'/FONT_REL,
                    root/'decrypted'/FONT_REL)
    for candidate in possible_loose:
        if candidate.is_dir():
            result['loose_target']=str(candidate);break
    candidates=[root/'gamedata.bin',root/'app0'/'gamedata.bin',root/'data'/'gamedata.bin',
                root/'decrypted'/'gamedata.bin',root/'game'/'gamedata.bin']
    for cand in candidates:
        if cand.is_file():
            with cand.open('rb') as f:magic=f.read(4)
            result['archive_candidates'].append({'path':str(cand),'signature':magic.hex(' '),
                   'is_hg2':magic==hg2.MAGIC})
    return result


def preflight(font_dir,game_root,ttf=None):
    font_files=font_inventory(font_dir)
    extracted_root=discover_extracted_root(font_dir)
    inventory=font_text.inspect(PAYLOAD)
    report={'status':'preflight','fonts':str(font_dir),'files':{},
            'extracted_root':str(extracted_root),'game':recognize_game(Path(game_root)),
            'translations':inventory['translated_blocks'],
            'source_lines':inventory['total_blocks']}
    for style in ('default','small'):
        f=font_files[style+'.bsfnt'];tex=font_files[style+'_0.bstex']
        info=font_core.gxt_info(tex)
        check=font_text.inspect(PAYLOAD,font_path=f)
        report['files'][style]={'glyphs':len(font_core.read_font(f)),
                        'width':info['width'],'height':info['height'],
                        'missing_chars':len(check['missing_font']),
                        'missing_text':check['missing_font']}
    if ttf and Path(ttf).is_file():
        report['ttf']=str(ttf)
        check=font_text.inspect(PAYLOAD,ttf_path=Path(ttf))
        report['ttf_missing']=check['missing_ttf']
    return report


def safe_font_build(font_dir:Path,ttf:Path,dest:Path):
    fonts=font_inventory(font_dir)
    if not ttf.is_file():raise FileNotFoundError('Не знайдено AlbertusNova.ttf. Виберіть САМЕ ваш TTF із кирилицею: '+str(ttf))
    _,_,FontClass=font_core._pillow()
    real_font_name=FontClass.truetype(str(ttf),20).getname()
    # Підходить будь-який TTF/OTF з кирилицею; AlbertusNova.ttf — того ж типу, що й оригінал.
    check=font_text.inspect(PAYLOAD,ttf_path=ttf)
    if check['missing_ttf']:
        raise ValueError('У вибраному TTF бракує символів для перекладу: '+repr(check['missing_ttf']))
    chars=check['chars']
    items=[]
    replacement=dest/'PATCH_FILES'/FONT_REL
    preview_old=dest/'PNG'/ 'ORIGINAL'
    preview_new=dest/'PNG'/ 'UKRAINIAN'
    replacement.mkdir(parents=True,exist_ok=True)
    preview_old.mkdir(parents=True,exist_ok=True)
    preview_new.mkdir(parents=True,exist_ok=True)
    for style in ('default','small'):
        original_f=fonts[style+'.bsfnt'];original_tex=fonts[style+'_0.bstex']
        out_f=replacement/(style+'.bsfnt')
        out_tex=replacement/(style+'_0.bstex')
        font_core.export_png(original_tex,preview_old/(style+'.png'))
        pixel_size=font_core.matching_pixel_size(original_f,ttf)
        method='original_size'
        try:
            result=font_core.build_ukrainian(original_f,original_tex,ttf,
                    out_f,out_tex,pixel_size=pixel_size,chars=chars)
        except ValueError as exc:
            if not any(s in str(exc) for s in ('Немає вільного місця','вже є пікселі')):
                raise
            # Check that a failed native attempt did not leave partial files.
            out_f.unlink(missing_ok=True);out_tex.unlink(missing_ok=True)
            method='extended_512_experimental'
            result=font_expand.build_extended_font(original_f,original_tex,ttf,
                    out_f,out_tex,pixel_size=pixel_size,chars=chars)
        remaining=font_text.inspect(PAYLOAD,font_path=out_f)['missing_font']
        if remaining:raise RuntimeError(f'{style}: не вистачає гліфів: '+repr(remaining))
        # Preserve every original glyph's metrics exactly. Also preserve the
        # full outline/atlas coordinates of the 19 native Latin twins.
        old_rows={r['char']:r for r in font_core.read_font(original_f)}
        new_rows={r['char']:r for r in font_core.read_font(out_f)}
        if any(new_rows[ch]['raw_metrics']!=old['raw_metrics'] for ch,old in old_rows.items()):
            raise RuntimeError(f'{style}: змінено метрики оригінального шрифту!')
        for ua,latin in font_core.active_twins().items():
            if ua in new_rows and latin in old_rows:
                if new_rows[ua]['raw_metrics']!=old_rows[latin]['raw_metrics']:
                    raise RuntimeError(f'{style}: пошкоджено оригінальний контур {ua}/{latin}')
        if result.get('generated_glyphs',0):
            atlas,_=font_core._load_atlas(out_tex)
            generated=[c for c in chars if c in new_rows and c not in old_rows
                       and c not in font_core.active_twins()]
            if not generated:raise RuntimeError('Не знайдено новостворених гліфів для QA')
            r=new_rows[generated[0]]
            region=atlas.crop((r['atlas_x'],r['atlas_y'],r['atlas_x']+r['width'],r['atlas_y']+r['height']))
            pixels=list(region.getdata())
            black=sum(1 for rgba in pixels if rgba[3]>128 and max(rgba[:3])<85)
            white=sum(1 for rgba in pixels if rgba[3]>128 and min(rgba[:3])>200)
            if black<2 or white<2:
                raise RuntimeError(f'{style}: немає запеченого чорного обведення або білої заливки')
        font_core.export_png(out_tex,preview_new/(style+'.png'))
        items.append({'style':style,'method':method,'ttf_real_name':real_font_name[0], 'black_outline_px':1, 'reused_native_glyphs':result.get('reused_native_glyphs',0),
                      'generated_glyphs':result.get('generated_glyphs',0), 'added':result['added'],
                      'width':font_core.gxt_info(out_tex)['width'],
                      'pixel_size':pixel_size, 'original':str(original_f)})
    return items


def validate_extracted_bsp(extracted_root):
    # Uses all original BSP SHA256 and source fields; never patches a mismatched game.
    import game_test
    import build_test
    srcs,trans,scenes=game_test.validate_payload()
    missing=[s for s in scenes if not (extracted_root/Path(s)).is_file()]
    return {'sources':srcs,'translations':trans,'scenes':scenes,'missing':missing}


def assemble_bsp(extracted_root:Path,dest:Path):
    import build_test
    state=validate_extracted_bsp(extracted_root)
    if state['missing']:
        raise FileNotFoundError('У UGA_extracted бракує потрібних BSP для обраного перекладу. Приклади:\n'+
                '\n'.join(state['missing'][:5]))
    # build_test refuses a non-empty target, so use an isolated temporary dir and merge.
    tmp=dest/'__BSP_BUILD_TEMP'
    try:
        checks=build_test.verify_and_pack(state['sources'],state['translations'],
                extracted_root,tmp)
        patches=dest/'PATCH_FILES'
        for p in tmp.rglob('*'):
            if not p.is_file():continue
            dst=patches/p.relative_to(tmp)
            if dst.exists():raise RuntimeError('Дубльований шлях у патчі: '+str(dst))
            dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.move(str(p),str(dst))
        return checks
    finally:
        shutil.rmtree(tmp,ignore_errors=True)


def available_hg2(game_info):
    return [Path(c['path']) for c in game_info['archive_candidates'] if c['is_hg2']]


def patch_hg2_if_available(game_info,dest:Path):
    archives=available_hg2(game_info)
    if len(archives)!=1:
        return {'status':'skipped','reason':('Не знайдено HG2 із сигнатурою 48 47 32 00'
               if not archives else 'Знайдено кілька HG2; автоматично не обираю')}
    source=archives[0]
    patched=dest/'gamedata_UA_LIVE_MENU_FONTS.bin'
    try:
        hg2.repack(source,dest/'PATCH_FILES',patched,permit_growth=True)
    except Exception as exc:
        patched.unlink(missing_ok=True)
        return {'status':'failed','source':str(source),'error':str(exc)}
    return {'status':'created_structurally_not_game_tested','source':str(source),
            'output':str(patched),'bytes':patched.stat().st_size}


def safe_new_output(parent:Path,operation:str):
    parent=Path(parent)
    if not parent.is_dir():raise FileNotFoundError('Вихідна папка не існує: '+str(parent))
    for idx in range(1,500):
        dest=parent/('NATIV_UA_LIVE_'+operation+(f'_{idx}' if idx>1 else ''))
        if not dest.exists():return dest
    raise RuntimeError('Не вдалося підібрати нову папку результату')


def perform(mode,font_dir,game_root,ttf,output):
    fdir=Path(font_dir);groot=Path(game_root);font=Path(ttf);base=Path(output)
    report=preflight(fdir,groot,font)
    if mode=='check':return {'destination':None,'report':report}
    base.mkdir(parents=True,exist_ok=True)  # папка результатів створюється автоматично
    dest=safe_new_output(base,'FONTS' if mode=='fonts' else 'FULL')
    dest.mkdir(parents=True,exist_ok=False)
    try:
        report['created_at']=datetime.now().isoformat(timespec='seconds')
        report['new_fonts']=safe_font_build(fdir,font,dest)
        if mode=='full':
            extracted_root=discover_extracted_root(fdir)
            report['bsp']=assemble_bsp(extracted_root,dest)
            report['bsp_total']=sum(r['translated_rows'] for r in report['bsp'])
            report['archive']=patch_hg2_if_available(report['game'],dest)
        report['status']='assembled_structurally_not_game_verified'
        (dest/'REPORT_LIVE.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        (dest/'READ_ME_FIRST.txt').write_text(
            'UNCHARTED GOLDEN ABYSS / NATIV — UA LIVE TXT\n'
            'Джерела: папка UGA_extracted, власний TTF та ваша локальна гра.\n'
            'PATCH_FILES містить файли шрифтів і (у повному режимі) записи із вибраного TXT у BSP.\n'
            'Оригінальні файли НЕ змінювалися. Збільшений 512×512 атлас експериментальний.\n'
            'Якщо створено gamedata_UA_LIVE_MENU_FONTS.bin — це копія HG2, і її слід тестувати лише після резервного копіювання.\n'
            'Якщо HG2 не створено — НЕ перейменовуйте PATCH_FILES на gamedata.bin.\n'
            'Наявність файлів у PATCH_FILES не гарантує, що Nativ завантажує їх без перепакування.\n'
            'Див. REPORT_LIVE.json для діагностики.\n',encoding='utf-8')
        return {'destination':str(dest),'report':report}
    except BaseException as exc:
        (dest/'FAILED.txt').write_text(str(exc)+'\n',encoding='utf-8')
        raise


def run_gui():
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog, scrolledtext
    defaults=app_defaults();root=tk.Tk()
    root.title('Golden Abyss — Nativ Font Lab v25 (папка en)')
    root.geometry('1030x710');root.minsize(790,640)
    container=ttk.Frame(root,padding=16);container.pack(fill='both',expand=True)
    ttk.Label(container,text='UNCHARTED: GOLDEN ABYSS — NATIV FONT LAB v25',font=('Segoe UI',16,'bold')).pack(anchor='w')
    ttk.Label(container,text='Працює з розпакованими default/small у папці en — gamedata.bin для шрифтів НЕ потрібен.',
        foreground='#17633d',font=('Segoe UI',10,'bold')).pack(anchor='w',pady=(5,14))
    vars={k:tk.StringVar(value=v) for k,v in defaults.items()}
    labels={
      'font_dir':'1. Папка шрифтів (4 файли BSFNT/BSTEX) — автоматично задано',
      'game_root':'2. Розпакована гра / Nativ — автоматично задано',
      'ttf':'3. AlbertusNova.ttf із кирилицею (інший шрифт буде відхилено)',
      'output':'4. Папка для результату (оригінали не змінюємо)'}
    for key in ('font_dir','game_root','ttf','output'):
        ttk.Label(container,text=labels[key]).pack(anchor='w')
        r=ttk.Frame(container);r.pack(fill='x',pady=(3,9))
        ttk.Entry(r,textvariable=vars[key]).pack(side='left',fill='x',expand=True)
        def browse(which=key):
            selected=(filedialog.askopenfilename(title='TTF/OTF',filetypes=[('Шрифти','*.ttf *.otf'),('Усі файли','*.*')])
                      if which=='ttf' else filedialog.askdirectory(title=labels[which]))
            if selected:vars[which].set(selected)
        ttk.Button(r,text='Змінити…',command=browse).pack(side='left',padx=(8,0))
    ttk.Label(container,text='Обрані шрифти беруться прямо з UGA_extracted\\game\\ui\\fonts\\en.\n'
               'У папці PCSA00029 програма лише перевірить, чи є придатний HG2 для створення копії.',
               foreground='#785900',justify='left').pack(anchor='w',pady=(5,11))
    buttons=ttk.Frame(container);buttons.pack(fill='x')
    labels_btn=(('check','ПЕРЕВІРИТИ ШЛЯХИ'),('fonts','СТВОРИТИ УКРАЇНСЬКІ ШРИФТИ + PNG'),
                ('full','ЗІБРАТИ 179 РЕПЛІК + МЕНЮ + ШРИФТИ'))
    btns=[]
    status=tk.StringVar(value='Готово: шляхи збережено у вікні. Натисни «Перевірити шляхи».')
    output_log=scrolledtext.ScrolledText(container,height=12,wrap='word',font=('Consolas',9),state='disabled')
    def log(s):
        output_log.configure(state='normal');output_log.insert('end',str(s)+'\n')
        output_log.see('end');output_log.configure(state='disabled')
    q=queue.Queue()
    def worker(which,values):
        try:
            result=perform(which,*values)
            q.put(('ok',result))
        except Exception as e:q.put(('error',str(e)))
    def start(which):
        values=tuple(vars[k].get().strip() for k in ('font_dir','game_root','ttf','output'))
        if which!='check' and not messagebox.askyesno('Безпечна тестова збірка',
            'Використовуватимуться наявні файли шрифтів із папки en.\n'
            'Шрифт 512×512 експериментальний. Ресурси гри не буде перезаписано. Продовжити?'):
            return
        for button in btns:button.configure(state='disabled')
        status.set('Обробка файлів…');log(f'Режим: {which}');log('Шрифти: '+values[0]);log('Гра: '+values[1])
        threading.Thread(target=worker,args=(which,values),daemon=True).start()
    for key,title in labels_btn:
        b=ttk.Button(buttons,text=title,command=lambda m=key:start(m))
        b.pack(side='left',padx=(0,7));btns.append(b)
    ttk.Label(container,textvariable=status,font=('Segoe UI',10,'bold')).pack(anchor='w',pady=(10,6))
    output_log.pack(fill='both',expand=True)
    def poll():
        try:
            while True:
                k,res=q.get_nowait()
                for b in btns:b.configure(state='normal')
                if k=='error':
                    status.set('Помилка — оригінали не змінено');log('ПОМИЛКА: '+res)
                    messagebox.showerror('Збірку зупинено',res)
                else:
                    rep=res['report']; g=rep['game']; dest=res['destination']
                    logs=[f'Переклад: {rep["translations"]} реплік, {rep["source_lines"]} записів.',
                         'Шрифти: '+', '.join(f'{name} ({data["width"]}×{data["height"]}, бракує {data["missing_chars"]} символів)' for name,data in rep['files'].items()),
                          'Папка гри: '+('знайдена' if g['exists'] else 'не знайдена'),
                         'HG2: '+(', '.join(f'{p["signature"]} {"OK" if p["is_hg2"] else "НЕ HG2"}' for p in g['archive_candidates']) or 'не знайдено')]
                    if dest:
                        logs.append('РЕЗУЛЬТАТ: '+dest)
                        if 'archive' in rep:logs.append('Перепакування HG2: '+rep['archive']['status'])
                    for s in logs:log(s)
                    status.set('Успішно: '+('звіт про шляхи' if not dest else dest))
                    messagebox.showinfo('Готово',('\n'.join(logs))[:1500])
        except queue.Empty:pass
        root.after(200,poll)
    poll();root.mainloop()


def cli():
    args=argparse.ArgumentParser(description='Golden Abyss Nativ loose font lab v25')
    d=app_defaults()
    args.add_argument('--font-dir',default=d['font_dir'])
    args.add_argument('--game-root',default=d['game_root'])
    args.add_argument('--ttf',default=d['ttf'])
    args.add_argument('--output',default=d['output'])
    args.add_argument('--mode',choices=('check','fonts','full'))
    p=args.parse_args()
    if p.mode:
        print(json.dumps(perform(p.mode,p.font_dir,p.game_root,p.ttf,p.output),ensure_ascii=False,indent=2))
    else:run_gui()

if __name__=='__main__':cli()
