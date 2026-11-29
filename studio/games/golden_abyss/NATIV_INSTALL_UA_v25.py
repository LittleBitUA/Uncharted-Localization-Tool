#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build and optionally install a user-derived UA mod into Nativ with safety checks.

Does not bundle game data or a proprietary TTF. Requires the user's own decrypted
resources and an explicit install confirmation. A separate backup enables rollback.
"""
from __future__ import annotations
import hashlib, json, os, queue, shutil, threading, datetime
from pathlib import Path
import nativ_font_lab as lab
from core import hg2_core as hg2

FONT_REL='game/ui/fonts/en'
FONT_NAMES=('default.bsfnt','default_0.bstex','small.bsfnt','small_0.bstex')
TITLE='PCSA00029'

def library_root():
    custom=os.getenv('ATIV_DUMP','').strip()
    if custom: return Path(custom)
    local=os.getenv('LOCALAPPDATA','').strip()
    if local: return Path(local)/'ProjectNativ'/'Nativ'/'library'
    return Path.home()/'AppData'/'Local'/'ProjectNativ'/'Nativ'/'library'

def find_candidates():
    base=library_root()/'decrypted'/TITLE
    if not base.is_dir(): return []
    result=[]
    for file in base.rglob('gamedata.bin'):
        if not file.is_file(): continue
        try:
            if hg2.signature(file)==hg2.MAGIC: result.append(file)
        except OSError: pass
    return sorted(result)

def digest_reader(stream,size):
    hasher=hashlib.sha256()
    remaining=size
    while remaining:
        chunk=stream.read(min(2**20,remaining))
        if not chunk:raise ValueError('Передчасний кінець HG2')
        hasher.update(chunk);remaining-=len(chunk)
    return hasher.hexdigest()

def check_target(target,source_fonts):
    # Inspect the actual archive Nativ will load; don't conflate it with output/PCSA00029.
    from game_test import validate_payload
    from core import hg2_core as hg
    sources,trans,scenes=validate_payload()
    records=hg.read_index(target)
    record_by_name={r['name'].replace('\\','/').casefold():r for r in records}
    wanted=list(scenes)+[FONT_REL+'/'+fn for fn in FONT_NAMES]
    missing=[p for p in wanted if p.casefold() not in record_by_name]
    if missing: raise ValueError('В обраному HG2 немає необхідних ресурсів: '+', '.join(missing[:5]))
    # Verify all nine unchanged BSP are a byte-exact match to the authored translation.
    with open(target,'rb') as f:
        for rel in scenes:
            r=record_by_name[rel.casefold()];f.seek(r['offset'])
            found=digest_reader(f,r['size'])
            expected=sources[rel]['sha256']
            if found!=expected:raise ValueError('Відмінна версія BSP у Nativ: '+rel+'\nНе встановлено — спершу потрібно звірити версію гри.')
        for fn in FONT_NAMES:
            name=FONT_REL+'/'+fn;r=record_by_name[name.casefold()];f.seek(r['offset'])
            hash_in_hg2=digest_reader(f,r['size'])
            hash_on_disk=hashlib.sha256((Path(source_fonts)/fn).read_bytes()).hexdigest()
            if hash_in_hg2!=hash_on_disk:
                raise ValueError('Шрифт у HG2 Nativ відрізняється від вихідного: '+name+'\nНе встановлено, щоб не пошкодити інший набір ресурсів.')
    return {'bsp_count':len(scenes),'font_count':len(FONT_NAMES),'index_entries':len(records)}

def file_hash(path):
    h=hashlib.sha256()
    with open(path,'rb') as f:
        while True:
            data=f.read(4*1024*1024)
            if not data: break
            h.update(data)
    return h.hexdigest()

def candidate_pristine_archives(target, game_root):
    """Look for a verified clean HG2, never patch on top of a patched BSP."""
    candidates=[target]
    # Backups produced by earlier official program versions, if present.
    for ver in ('v24','v23','v22'):
        candidates.append(target.with_name(f'gamedata.bin.UA_{ver}_ORIGINAL.bak'))
    game_info=lab.recognize_game(Path(game_root))
    candidates.extend(Path(item['path']) for item in game_info['archive_candidates'] if item['is_hg2'])
    seen=set()
    for p in candidates:
        p=Path(p)
        try:
            resolved=p.resolve()
        except OSError:
            continue
        if resolved in seen or not p.is_file() or p.is_symlink():continue
        seen.add(resolved)
        yield p

def choose_clean_archive(target, font_dir, game_root):
    errors=[]
    for candidate in candidate_pristine_archives(target,game_root):
        try:
            if hg2.signature(candidate)!=hg2.MAGIC:
                errors.append(str(candidate)+': не HG2')
                continue
            info=check_target(candidate,font_dir)
            return candidate,info
        except Exception as exc:
            errors.append(str(candidate)+': '+str(exc).split('\n')[0])
    raise ValueError(
        'Не знайдено чистого gamedata.bin тієї самої версії гри.\n'
        'Поточний HG2 міг бути змінений українським патчем v24.\n'
        'Вкажіть оригінал у output\\PCSA00029 або перевірте резервну копію\n'
        'gamedata.bin.UA_v24_ORIGINAL.bak поруч з архівом Nativ.\n'
        'Нічого не змінено. Перевірені кандидати:\n'+ '\n'.join(errors[:10]))

def _verify_replacements(archive,patch_files):
    """Ensure repacked HG2 contains byte-for-byte every newly generated BSP/font."""
    index=hg2.read_index(archive)
    records={r['name'].replace('\\','/').casefold():r for r in index}
    items=sorted(p for p in Path(patch_files).rglob('*') if p.is_file())
    with open(archive,'rb') as f:
        for src in items:
            rel=src.relative_to(patch_files).as_posix()
            entry=records.get(rel.casefold())
            if entry is None:
                raise ValueError('Зібраний архів не містить ресурсу '+rel)
            f.seek(entry['offset'])
            if entry['size']!=src.stat().st_size or digest_reader(f,entry['size'])!=file_hash(src):
                raise ValueError('Перевірка бінарного патча не пройшла: '+rel)
    return len(items)

def install_into_nativ(target,patch_files,output,source_fonts,game_root):
    target=Path(target).resolve();patch_files=Path(patch_files).resolve()
    if patch_files.is_symlink():raise ValueError('Не можна встановлювати із символічної папки')
    if not target.is_file():raise FileNotFoundError('Файл гри не знайдено: '+str(target))
    if target.name.casefold()!='gamedata.bin':raise ValueError('Замінювати можна лише gamedata.bin')
    if target.is_symlink():raise ValueError('Не можна встановлювати через символічне посилання')
    if hg2.signature(target)!=hg2.MAGIC:raise ValueError('Поточний gamedata.bin не HG2')
    source,coverage=choose_clean_archive(target,source_fonts,game_root)
    backup=target.with_name(target.name+'.UA_v25_PREVIOUS.bak')
    temporary=target.with_name(target.name+'.UA_v25_INSTALL.tmp')
    if backup.exists() or temporary.exists():
        raise FileExistsError('Уже існує резервна або тимчасова копія v25:\n'+str(backup)+
                              '\nПовторно не перезаписую. Відновіть попередній стан кнопкою відкату.')
    usage=shutil.disk_usage(target.parent)
    needed=target.stat().st_size+source.stat().st_size+128*1024**2
    if usage.free<needed:
        raise OSError(f'Замало вільного місця: потрібно приблизно {needed/1024**3:.2f} ГіБ')
    # Build from pristine source (possibly preserved by v24), not on top of v24.
    repacked=hg2.repack(source,patch_files,temporary,permit_growth=True)
    installed=False
    try:
        count=_verify_replacements(temporary,patch_files)
        shutil.copy2(target,backup)
        if file_hash(target)!=file_hash(backup):
            raise IOError('Резервна копія поточної гри не збігається з нею')
        os.replace(temporary,target)
        installed=True
        report={'status':'installed_unverified_in_game',
                'installed_archive':str(target),'base_archive':str(source),
                'previous_version_backup':str(backup),
                'bsp_count':coverage['bsp_count'],'font_count':coverage['font_count'],
                'patch_count':repacked['replaced'],'patch_resources_verified':count,
                'archive_size':target.stat().st_size,
                'note':'Відкат v25 повертає ПОПЕРЕДНІЙ файл (можливо v24); оригінальна копія v24 не змінюється.'}
        (Path(output)/'NATIV_INSTALL_REPORT_v25.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        return report
    finally:
        if temporary.exists():
            try:temporary.unlink()
            except OSError:pass
        if not installed and backup.exists():
            pass

def restore_original(target):
    """Undo v25 only; if prior state is v24, restore v24 intact."""
    target=Path(target).resolve()
    backup=target.with_name(target.name+'.UA_v25_PREVIOUS.bak')
    if not backup.is_file():raise FileNotFoundError('Резервну копію v25 не знайдено: '+str(backup))
    if hg2.signature(backup)!=hg2.MAGIC:raise ValueError('Резервна копія не HG2')
    if not target.is_file():
        os.replace(backup,target)
        return 'Попередню версію відновлено.'
    if hg2.signature(target)!=hg2.MAGIC:raise ValueError('Поточний файл не HG2 — відкат зупинено')
    patched=target.with_name(target.name+'.UA_v25_PATCHED.bak')
    if patched.exists():raise FileExistsError('Вже існує копія зміненого файла: '+str(patched))
    os.replace(target,patched)
    try:os.replace(backup,target)
    except BaseException:
        os.replace(patched,target)
        raise
    return 'Попередню версію повернуто. Патч v25 збережено у '+str(patched)

def main():
    import tkinter as tk
    from tkinter import ttk,messagebox,filedialog,scrolledtext
    root=tk.Tk();root.title('Uncharted: Golden Abyss — Nativ Український тест v25');root.geometry('1110x670');root.minsize(830,620)
    frame=ttk.Frame(root,padding=16);frame.pack(fill='both',expand=True)
    ttk.Label(frame,text='GOLDEN ABYSS — NATIV UA INSTALLER v25',font=('Segoe UI',17,'bold')).pack(anchor='w')
    ttk.Label(frame,text='179 сюжетних реплік + 500 рядків інтерфейсу. Є резервна копія та відкат до попередньої версії.',foreground='#165b38').pack(anchor='w',pady=(4,14))
    d=lab.app_defaults(); found=find_candidates()
    target_default=str(found[0]) if len(found)==1 else ''
    vars={k:tk.StringVar(value=v) for k,v in d.items()}
    target=tk.StringVar(value=target_default)
    captions={'font_dir':'Оригінальні BSFNT/BSTEX з UGA_extracted (папка en)',
              'game_root':'Папка вашого дампа PCSA00029 (джерело HG2 для збірки)',
              'ttf':'TTF із кирилицею (на вашому ПК)',
              'output':'Папка результату (test)'}
    for k in ('font_dir','game_root','ttf','output'):
        ttk.Label(frame,text=captions[k]).pack(anchor='w')
        line=ttk.Frame(frame);line.pack(fill='x',pady=(2,7))
        ttk.Entry(line,textvariable=vars[k]).pack(side='left',fill='x',expand=True)
        def pick(key=k):
            choice=filedialog.askopenfilename(filetypes=[('Шрифт','*.ttf *.otf')]) if key=='ttf' else filedialog.askdirectory()
            if choice:vars[key].set(choice)
        ttk.Button(line,text='Огляд',command=pick).pack(side='left',padx=(7,0))
    ttk.Label(frame,text='Дійсний gamedata.bin, який використовує Nativ (не обов’язково той самий, що у output\\PCSA00029)').pack(anchor='w')
    row=ttk.Frame(frame);row.pack(fill='x',pady=(2,12))
    ttk.Entry(row,textvariable=target).pack(side='left',fill='x',expand=True)
    def browse_target():
        p=filedialog.askopenfilename(title='Вкажіть gamedata.bin у бібліотеці Nativ',filetypes=[('BIN','gamedata.bin'),('Усі файли','*.*')]);
        if p:target.set(p)
    ttk.Button(row,text='Огляд',command=browse_target).pack(side='left',padx=(7,0))
    def auto_find():
        found=find_candidates()
        if len(found)==1:target.set(str(found[0]));messagebox.showinfo('Nativ','Знайдено одну придатну копію HG2:\n'+str(found[0]))
        elif found:messagebox.showwarning('Неоднозначно','Знайдено декілька gamedata.bin. Обери вручну:\n'+'\n'.join(str(p) for p in found[:5]))
        else:messagebox.showwarning('Немає HG2', 'Не вдалося знайти gamedata.bin в '+str(library_root())+'\nСпробуй «Огляд».')
    ttk.Button(row,text='Знайти в Nativ',command=auto_find).pack(side='left',padx=(7,0))
    line=ttk.Frame(frame);line.pack(fill='x')
    buttons=[];status=tk.StringVar(value='Для перевірки в грі потрібно встановити FULL-патч у Nativ, а не лише FONTS.')
    logbox=scrolledtext.ScrolledText(frame,wrap='word',font=('Consolas',10),height=11,state='disabled')
    def log(msg):
        logbox.configure(state='normal');logbox.insert('end',str(msg)+'\n');logbox.see('end');logbox.configure(state='disabled')
    events=queue.Queue()
    def job(mode,vals,tgt):
        try:
            if mode=='restore':
                events.put(('ok',restore_original(tgt)));return
            result=lab.perform('full',*(vals[k] for k in ('font_dir','game_root','ttf','output')))
            dest=Path(result['destination']); rep=result['report']; archive=rep.get('archive',{})
            message=f'Зібрано PATCH_FILES: {dest}. HG2: {archive.get("status","не створено")}. '
            if mode=='build':
                
                if archive.get('status')=='created_structurally_not_game_tested':
                    message+='\nГотовий HG2 для ручного встановлення: '+str(dest/'gamedata_UA679_MENU_FONTS_v25.bin')
                else:
                    message+='\nУВАГА: повний HG2 не створено. Причина: '+str(archive.get('error',archive.get('reason','невідомо')))+'\nДоступні лише PATCH_FILES.'
                events.put(('ok',message));return
            installed=install_into_nativ(tgt,dest/'PATCH_FILES',dest,vals['font_dir'],vals['game_root'])
            events.put(('ok','Патч встановлено у Nativ:\n'+installed['installed_archive']+'\nПопередню версію збережено:\n'+installed['previous_version_backup']+'\nЗбірка: '+str(dest)))
        except BaseException as e:events.put(('error',str(e)))
    def dispatch(mode):
        tgt=target.get().strip(); values={k:v.get().strip() for k,v in vars.items()}
        if mode in ('install','restore'):
            if not tgt or not Path(tgt).is_file():
                messagebox.showerror('Немає файла','Спочатку знайди або вибери дійсний gamedata.bin у бібліотеці Nativ.');return
            if mode=='install':
                lib=library_root().resolve()
                t=Path(tgt).resolve()
                warning='\n\nУВАГА: цей файл поза типовою бібліотекою Nativ!' if lib not in t.parents else ''
                if not messagebox.askyesno('Встановити у Nativ?',f'Гру потрібно закрити перед заміною.\n\nФайл:\n{t}\n\nЗібрати ПОВНИЙ UA-патч (179 реплік + 500 рядків інтерфейсу), зберегти попередній HG2 й замінити файл?{warning}'):
                    return
            elif not messagebox.askyesno('Відкотити v25?',f'Повернути попередній gamedata.bin (можливо v24) з резервної копії?\n{tgt}'):
                return
        for b in buttons:b.configure(state='disabled')
        log('Дія: '+mode);status.set('Виконання...')
        threading.Thread(target=job,args=(mode,values,tgt),daemon=True).start()
    for mode,title in [('build','1. СТВОРИТИ ПОВНИЙ ПАТЧ'),('install','2. ЗІБРАТИ І ВСТАНОВИТИ У NATIV'),('restore','ВІДКОТИТИ v25')]:
        b=ttk.Button(line,text=title,command=lambda m=mode:dispatch(m));b.pack(side='left',padx=(0,9));buttons.append(b)
    ttk.Label(frame,textvariable=status,font=('Segoe UI',10,'bold')).pack(anchor='w',pady=(12,6))
    logbox.pack(fill='both',expand=True)
    ttk.Label(frame,text='ПРИМІТКА: 179 сюжетних + 500 інтерфейсних рядків (679 у 10 BSP). Інші рядки, зокрема про постріли біля річки, ще англійською.',foreground='#705500').pack(anchor='w',pady=(8,0))
    def poll():
        try:
            while True:
                kind,msg=events.get_nowait()
                for b in buttons:b.configure(state='normal')
                log(msg);status.set('Готово' if kind=='ok' else 'Помилка: перевірте повідомлення; файл не замінено')
                (messagebox.showinfo if kind=='ok' else messagebox.showerror)('Результат',msg)
        except queue.Empty:pass
        root.after(220,poll)
    poll();root.mainloop()

if __name__=='__main__':main()
