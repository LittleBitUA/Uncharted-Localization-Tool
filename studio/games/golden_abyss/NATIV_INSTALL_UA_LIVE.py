#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""User-owned, editable all_text.txt -> safe Ukrainian HG2 patch for Project Nativ.
Builds from clean user game sources. The selected TXT is re-read on every run.
"""
from __future__ import annotations
import hashlib,json,os,queue,shutil,sys,threading,tempfile
from datetime import datetime,timezone
from pathlib import Path
import nativ_font_lab as lab
import NATIV_INSTALL_UA_v25 as prior
from core import hg2_core as hg2
from live_payload import ActivePayload,analyze_txt,remember_successful_txt
import ga_nativ_delta as release_delta

ROOT=Path(__file__).resolve().parent
HISTORY_NAME='NATIV_UA_LIVE_INSTALL_HISTORY.json'

def _history_file(target):
    return Path(target).parent/HISTORY_NAME

def _read_history(path):
    if not path.is_file():return {'format':1,'installations':[]}
    data=json.loads(path.read_text(encoding='utf-8'))
    if data.get('format')!=1 or not isinstance(data.get('installations'),list):
        raise ValueError('Пошкоджена історія встановлень LIVE: '+str(path))
    return data

def _write_history(path,history):
    temp=path.with_name(path.name+'.tmp')
    if temp.exists():raise FileExistsError('Незавершений запис історії: '+str(temp))
    try:
        with temp.open('w',encoding='utf-8',newline='\n') as f:
            json.dump(history,f,ensure_ascii=False,indent=2)
            f.write('\n')
            f.flush();os.fsync(f.fileno())
        os.replace(temp,path)
    finally:
        if temp.exists():temp.unlink()

def install_live(target,patch_files,output,fonts,game_root,text_info):
    target=Path(target).expanduser().resolve()
    patch_files=Path(patch_files).resolve()
    if not target.is_file() or target.name.casefold()!='gamedata.bin' or target.is_symlink():
        raise ValueError('Обрано не справжній файл gamedata.bin у Nativ.')
    if not patch_files.is_dir() or patch_files.is_symlink():raise ValueError('Папки PATCH_FILES немає або вона посилання.')
    if hg2.signature(target)!=hg2.MAGIC:raise ValueError('Файл гри не має сигнатури HG2.')
    # Must find a verified PRISTINE archive, never accumulate edits over a patched one.
    clean,checks=prior.choose_clean_archive(target,fonts,game_root)
    stamp=datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')
    backup=target.with_name(f'{target.name}.UA_LIVE_{stamp}_PREVIOUS.bak')
    temporary=target.with_name(f'{target.name}.UA_LIVE_{stamp}_INSTALL.tmp')
    history_file=_history_file(target)
    history=_read_history(history_file)
    if backup.exists() or temporary.exists():raise FileExistsError('Службова копія LIVE з таким ім’ям уже існує.')
    usage=shutil.disk_usage(target.parent)
    needed=target.stat().st_size+clean.stat().st_size+128*1024**2
    if usage.free<needed:raise OSError(f'Замало вільного місця, потрібно приблизно {needed/1024**3:.2f} ГіБ.')
    old_hash=prior.file_hash(target)
    # All operations before os.replace are non-destructive to the target.
    try:
        outcome=hg2.repack(clean,patch_files,temporary,permit_growth=True)
        count=prior._verify_replacements(temporary,patch_files)
        new_hash=prior.file_hash(temporary)
        shutil.copy2(target,backup)
        if prior.file_hash(backup)!=old_hash:
            raise IOError('Резервна копія попереднього архіву не пройшла SHA256.')
        os.replace(temporary,target)
        entry={'id':stamp,'status':'installed','target':str(target),
               'previous_backup':str(backup),'previous_sha256':old_hash,
               'installed_sha256':new_hash,'text_sha256':text_info['sha256'],
               'translated':text_info['translated'],'bsp_count':checks['bsp_count']}
        history['installations'].append(entry)
        try:
            _write_history(history_file,history)
        except Exception as exc:
            raise RuntimeError('HG2 оновлено, але НЕ вдалося записати журнал відкату. '+
                               'Копія попередньої гри: '+str(backup)+'; помилка: '+str(exc)) from exc
        report={'status':'INSTALLED_BUT_NOT_GAME_TESTED','entry':entry,
                'replaced_resources':outcome['replaced'],'verified_resources':count,
                'base_game':str(clean),'history':str(history_file)}
        (Path(output)/'NATIV_UA_LIVE_INSTALL_REPORT.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        return report
    finally:
        if temporary.exists():temporary.unlink()

def restore_live(target):
    target=Path(target).expanduser().resolve()
    if not target.is_file() or target.is_symlink() or target.name.casefold()!='gamedata.bin':
        raise ValueError('Поточний gamedata.bin не знайдено.')
    history_file=_history_file(target);history=_read_history(history_file)
    matching=[x for x in history['installations'] if x.get('target')==str(target) and x.get('status')=='installed']
    if not matching:raise ValueError('Немає встановлень LIVE, які можна відкотити для цього архіву.')
    last=matching[-1]
    if prior.file_hash(target)!=last['installed_sha256']:
        raise ValueError('З часу встановлення архів змінився. Відкат зупинено, щоб нічого не втратити.')
    backup=Path(last['previous_backup'])
    if not backup.is_file() or backup.is_symlink() or prior.file_hash(backup)!=last['previous_sha256']:
        raise ValueError('Резервна копія відсутня або не збігається за SHA256.')
    if hg2.signature(backup)!=hg2.MAGIC:raise ValueError('Резервний архів не HG2.')
    patched=target.with_name(f'{target.name}.UA_LIVE_{last["id"]}_PATCHED.bak')
    if patched.exists():raise FileExistsError('Копія патча вже існує: '+str(patched))
    os.replace(target,patched)
    try:os.replace(backup,target)
    except BaseException:
        os.replace(patched,target)
        raise
    last['status']='rolled_back';last['patched_backup']=str(patched)
    _write_history(history_file,history)
    return f'Відновлено попередній HG2:\n{target}\nЗнятий патч збережено:\n{patched}'

def build_panel(parent,output_dir=None):
    """Build the Golden Abyss UI inside any Tk container (used by Uncharted Studio)."""
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox,scrolledtext
    root=parent.winfo_toplevel()
    import tkinter.font as tkfont
    from core import font_core
    BG = '#F0F3F8'; WHITE = '#FFFFFF'; INK = '#172944'
    MUTED = '#697B93'; EDGE = '#DDE5EF'; BLUE = '#285CE0'
    style=ttk.Style(root)
    style.configure('GA.Horizontal.TProgressbar',thickness=9,troughcolor='#E6EDF7',
                    background=BLUE,bordercolor='#E6EDF7')
    style.configure('GAbusy.Horizontal.TProgressbar',thickness=6,
                    troughcolor='#E6EDF7',background=BLUE)
    # Scrollable work area: small displays never crop advanced options or actions.
    holder=ttk.Frame(parent);holder.pack(fill='both',expand=True)
    actions_area=ttk.Frame(holder);actions_area.pack(side='bottom',fill='x',pady=(2,0))
    canvas=tk.Canvas(holder,background=BG,highlightthickness=0,borderwidth=0)
    scrollbar=ttk.Scrollbar(holder,orient='vertical',command=canvas.yview)
    scrollbar.pack(side='right',fill='y')
    canvas.pack(side='left',fill='both',expand=True)
    canvas.configure(yscrollcommand=scrollbar.set)
    box=ttk.Frame(canvas,padding=(5,3,12,8))
    item=canvas.create_window((0,0),window=box,anchor='nw')
    box.bind('<Configure>',lambda e:canvas.configure(scrollregion=canvas.bbox('all')))
    canvas.bind('<Configure>',lambda e:canvas.itemconfigure(item,width=e.width))
    def _wheel(e):
        current=e.widget
        while current is not None and current is not box and current is not canvas:
            current=getattr(current,'master',None)
        if current is not None and box.winfo_viewable():
            if getattr(e,'num',None)==4:amount=-3
            elif getattr(e,'num',None)==5:amount=3
            elif sys.platform=='win32':amount=-int(e.delta / 120)
            else:amount=-1 if e.delta>0 else 1
            if amount:canvas.yview_scroll(amount,'units');return 'break'
        return None
    root.bind_all('<MouseWheel>',_wheel,add='+')
    root.bind_all('<Button-4>',_wheel,add='+')
    root.bind_all('<Button-5>',_wheel,add='+')
    base_font=tkfont.nametofont('TkDefaultFont')
    big=base_font.copy();big.configure(size=20,weight='bold')
    bold_f=base_font.copy();bold_f.configure(size=11,weight='bold')
    head=ttk.Frame(box);head.pack(fill='x',pady=(0,9))
    ttk.Label(head,text='Golden Abyss',style='Heading.TLabel').pack(side='left')
    ttk.Label(head,text='PS VITA  /  PROJECT NATIV',style='Muted.TLabel').pack(side='right',pady=(4,0))
    defaults=lab.app_defaults()
    if output_dir:defaults['output']=str(output_dir)
    vars={k:tk.StringVar(value=v) for k,v in defaults.items()}
    vars['txt']=tk.StringVar(value=str(ROOT/'all_text.txt'))
    target_found=prior.find_candidates()
    target=tk.StringVar(value=str(target_found[0]) if len(target_found)==1 else '')
    buttons=[]
    # Progress summary in a compact, white card.
    top=tk.Frame(box,bg=WHITE,highlightbackground=EDGE,highlightthickness=1,
                 bd=0,padx=14,pady=7)
    top.pack(fill='x',pady=(0,10))
    top.grid_columnconfigure(0,weight=1)
    summary=tk.Frame(top,bg=WHITE);summary.grid(row=0,column=0,sticky='ew',padx=(0,15))
    line=tk.Frame(summary,bg=WHITE);line.pack(fill='x')
    pct_var=tk.StringVar(value='…');ready_var=tk.StringVar(value='Перевіряю переклад…')
    tk.Label(line,textvariable=pct_var,bg=WHITE,fg=INK,font=big).pack(side='left')
    tk.Label(line,textvariable=ready_var,bg=WHITE,fg=MUTED,font=(base_font.actual('family'),9),
             anchor='w').pack(side='left',padx=(12,0))
    ready_bar=ttk.Progressbar(summary,maximum=100,style='GA.Horizontal.TProgressbar')
    ready_bar.pack(fill='x',pady=(5,6))
    tiles={}
    trow=tk.Frame(summary,bg=WHITE);trow.pack(fill='x')
    for i,(key,caption) in enumerate((('done','Перекладено'),('left','Залишилося'),('bsp','Готові BSP'))):
        trow.columnconfigure(i,weight=1)
        cell=tk.Frame(trow,bg=WHITE);cell.grid(row=0,column=i,sticky='w')
        tiles[key]=tk.StringVar(value='—')
        tk.Label(cell,textvariable=tiles[key],bg=WHITE,fg=INK,font=bold_f).pack(side='left')
        tk.Label(cell,text=caption,bg=WHITE,fg=MUTED,font=(base_font.actual('family'),9)).pack(side='left',padx=(7,0))
    allb=ttk.Button(top,text='Зібрати й встановити',style='Accent.TButton',
                    command=lambda:dispatch('all'))
    allb.grid(row=0,column=1,sticky='ns',padx=(4,0));buttons.append(allb)

    # Inputs are grouped as a separate white surface, not stretched across screen.
    files=tk.Frame(box,bg=WHITE,highlightbackground=EDGE,highlightthickness=1,
                   padx=16,pady=12)
    files.pack(fill='x',pady=(0,10))
    files.grid_columnconfigure(1,weight=1)
    tk.Label(files,text='Файли локалізації',font=(base_font.actual('family'),11,'bold'),
             bg=WHITE,fg=INK).grid(row=0,column=0,columnspan=3,sticky='w',pady=(0,8))
    def pick_for(which,kind):
        def pick():
            if kind=='file':
                chosen=filedialog.askopenfilename(title='Виберіть файл',
                       filetypes=[('Файл перекладу','*.txt')] if which=='txt' else [('Шрифт','*.ttf *.otf'),('Усі','*.*')])
            else:chosen=filedialog.askdirectory()
            if chosen:vars[which].set(chosen)
        return pick
    def path_line(parent,i,key,label,kind):
        parent.grid_columnconfigure(1,weight=1)
        tk.Label(parent,text=label,bg=WHITE,fg='#40536F',
                 anchor='w',width=16,font=(base_font.actual('family'),9)).grid(
                 row=i,column=0,sticky='w',pady=4,padx=(0,10))
        ttk.Entry(parent,textvariable=vars[key]).grid(row=i,column=1,sticky='ew',pady=4,padx=(0,8))
        ttk.Button(parent,text='Огляд…',command=pick_for(key,kind)).grid(row=i,column=2,pady=4,sticky='ew')
    path_line(files,1,'txt','Переклад TXT','file')
    path_line(files,2,'ttf','Шрифт TTF','file')
    vars['bold']=tk.StringVar(value=str(font_core.BOLD_STROKE_PX))
    tk.Label(files,text='Товщина шрифту',bg=WHITE,fg='#40536F',
             anchor='w',font=(base_font.actual('family'),9)).grid(row=3,column=0,sticky='w',pady=(5,3))
    bw=tk.Frame(files,bg=WHITE);bw.grid(row=3,column=1,columnspan=2,sticky='w',pady=(5,3))
    ttk.Spinbox(bw,from_=0.0,to=1.5,increment=0.25,textvariable=vars['bold'],width=6).pack(side='left')
    tk.Label(bw,text='px  ·  0 — оригінал    0.25 — рекомендовано',
             bg=WHITE,fg=MUTED,font=(base_font.actual('family'),9)).pack(side='left',padx=(11,0))
    adv=tk.Frame(files,bg=WHITE);adv.grid_columnconfigure(1,weight=1)
    path_line(adv,0,'font_dir','Шрифти гри (EN)','dir')
    path_line(adv,1,'game_root','Чиста гра','dir')
    path_line(adv,2,'output','Результати','dir')
    tk.Label(adv,text='gamedata.bin',bg=WHITE,fg='#40536F',
             anchor='w',font=(base_font.actual('family'),9)).grid(row=3,column=0,sticky='w',pady=4,padx=(0,10))
    ttk.Entry(adv,textvariable=target).grid(row=3,column=1,sticky='ew',pady=4,padx=(0,8))
    tbtn=ttk.Frame(adv);tbtn.grid(row=3,column=2,pady=4,sticky='ew')
    def choose_target():
        choice=filedialog.askopenfilename(title='Архів Project Nativ',filetypes=[('BIN','*.bin'),('Усі','*.*')])
        if choice:target.set(choice)
    def auto_target():
        found=prior.find_candidates()
        if len(found)==1:target.set(str(found[0]))
        else:messagebox.showwarning('Nativ','Знайдено '+str(len(found))+' кандидатів. Виберіть gamedata.bin вручну.')
    ttk.Button(tbtn,text='Огляд…',command=choose_target).pack(side='left')
    ttk.Button(tbtn,text='Знайти',command=auto_target).pack(side='left',padx=(4,0))
    adv_btn=ttk.Button(files,text='Додаткові налаштування  ▸')
    adv_btn.grid(row=4,column=0,columnspan=3,sticky='w',pady=(7,0))
    def toggle_adv():
        if adv.winfo_manager():
            adv.grid_remove();adv_btn.configure(text='Додаткові налаштування  ▸')
        else:
            adv.grid(row=5,column=0,columnspan=3,sticky='ew',pady=(5,0))
            adv_btn.configure(text='Додаткові налаштування  ▾')
    adv_btn.configure(command=toggle_adv)
    box.set_output=lambda path:vars['output'].set(str(path))
    def show_ready(info):
        done=info['translated'];tot=info['translatable'] or info['records'];pct=100*done/tot
        ready_bar['value']=pct;pct_var.set(f'{pct:.1f}%')
        ready_var.set(f'готовності перекладу · {done} з {tot} рядків')
        tiles['done'].set(f'{done:,}'.replace(',',' '));tiles['left'].set(f'{tot-done:,}'.replace(',',' '))
        tiles['bsp'].set(f'{info["bsp_complete"]} з {info["bsp_total"]}')
    def refresh_ready():
        try:show_ready(analyze_txt(vars['txt'].get().strip()))
        except Exception as e:
            ready_bar['value']=0;pct_var.set('—');ready_var.set('TXT не пройшов перевірку: '+str(e).split('\n')[0][:90])
            for v in tiles.values():v.set('—')
    # Clear, single-row actions. Progress and logs remain secondary.
    operations=tk.Frame(actions_area,bg=WHITE,highlightbackground=EDGE,highlightthickness=1,
                        padx=12,pady=7)
    operations.pack(fill='x',pady=(0,8))
    tk.Label(operations,text='Дії',font=(base_font.actual('family'),11,'bold'),
             bg=WHITE,fg=INK).pack(anchor='w',pady=(0,5))
    row=ttk.Frame(operations,style='Surface.TFrame');row.pack(fill='x')
    for i,(name,title) in enumerate((('check','Перевірити TXT'),('build','Зібрати патч'),
                                     ('release','ZIP для поширення'),('install','Встановити в Nativ'))):
        row.columnconfigure(i,weight=1)
        b=ttk.Button(row,text=title,style='Accent.TButton' if name=='release' else 'TButton',
                     command=lambda m=name:dispatch(m))
        b.grid(row=0,column=i,sticky='ew',padx=(0 if i==0 else 4,4));buttons.append(b)
    row.columnconfigure(4,weight=1)
    rb=ttk.Button(row,text='Відкотити',style='Danger.TButton',command=lambda:dispatch('restore'))
    rb.grid(row=0,column=4,sticky='ew',padx=(4,0));buttons.append(rb)
    status=tk.StringVar(value='Готово до роботи. Перед установленням закрийте гру й Project Nativ.')
    status_frame=ttk.Frame(actions_area);status_frame.pack(fill='x',pady=(1,5))
    busy=ttk.Progressbar(status_frame,mode='indeterminate',length=80,
                         style='GAbusy.Horizontal.TProgressbar')
    busy.pack(side='right',padx=(10,0))
    status_lbl=ttk.Label(status_frame,textvariable=status,style='Muted.TLabel',wraplength=790)
    status_lbl.pack(side='left',fill='x',expand=True)
    status_frame.bind('<Configure>',lambda e:status_lbl.configure(wraplength=max(250,e.width-135)))
    logbar=ttk.Frame(actions_area);logbar.pack(fill='x',pady=(3,0))
    logbtn=ttk.Button(logbar,text='Деталі виконання  ▸')
    logbtn.pack(side='left')
    ttk.Label(logbar,text='Журнал прихований, доки не знадобиться',
              style='Muted.TLabel').pack(side='left',padx=(12,0))
    logs=scrolledtext.ScrolledText(actions_area,wrap='word',font=('Consolas',9),height=5,
                                   state='disabled',bg=WHITE,fg=INK,relief='flat',
                                   highlightthickness=1,highlightbackground=EDGE,padx=10,pady=8)
    log_open=False
    def show_log():
        nonlocal log_open
        if not log_open:
            logs.pack(fill='x',pady=(7,2));logbtn.configure(text='Деталі виконання  ▾')
            log_open=True
    def toggle_log():
        nonlocal log_open
        if log_open:
            logs.pack_forget();logbtn.configure(text='Деталі виконання  ▸');log_open=False
        else:show_log()
    logbtn.configure(command=toggle_log)
    events=queue.Queue()
    def write(msg):
        logs.configure(state='normal');logs.insert('end',str(msg)+'\n');logs.see('end');logs.configure(state='disabled')
    def worker(mode,values,tgt):
        try:
            try:font_core.BOLD_STROKE_PX=max(0.0,min(2.0,float(str(values.get('bold','0.5')).replace(',','.'))))
            except ValueError:pass
            if mode=='restore':
                events.put(('ok',restore_live(tgt)));return
            if mode=='check':
                info=analyze_txt(values['txt']);events.put(('ready',info))
                events.put(('ok',f'TXT ПРИЙНЯТО: {info["records"]} записів, {info["translated"]} перекладених, '+
                                f'{info["bsp_count"]} BSP. Нових проти v25: {info["new"]}; змінено попередніх: {info["edited"]}.\n'+
                                f'SHA256: {info["sha256"]}\nСтруктура PASS; у грі НЕ перевірено.'))
                return
            with ActivePayload(values['txt']) as info:
                events.put(('ready',info));events.put(('step','Етап 1/2: збірка шрифтів, BSP та патча…'))
                built=lab.perform('full',*(values[k] for k in ('font_dir','game_root','ttf','output')))
                report=built['report'];dest=Path(built['destination'])
                if mode=='build':
                    archive=report.get('archive',{})
                    remember_successful_txt(values['txt'])
                    events.put(('ok',f'Збірку виконано: {info["translated"]} UA у {info["bsp_count"]} BSP.\n'+
                                     'PATCH_FILES: '+str(dest/'PATCH_FILES')+'\n'+
                                     'HG2: '+str(archive.get('output',archive.get('error',archive.get('reason','не створено'))))));return
                if mode=='release':
                    events.put(('step','Створення ZIP: чистий HG2 → локалізований HG2 → двійкова різниця → перевірка…'))
                    pristine,checks=prior.choose_clean_archive(Path(tgt).expanduser().resolve(), values['font_dir'], values['game_root'])
                    with tempfile.TemporaryDirectory(prefix='ga_nativ_release_build_') as temporary_dir:
                        patched=Path(temporary_dir)/'gamedata.bin'
                        hg2.repack(pristine,dest/'PATCH_FILES',patched,permit_growth=True)
                        verified=prior._verify_replacements(patched,dest/'PATCH_FILES')
                        release=release_delta.create_release_package(
                            pristine,patched,dest/'RELEASE',version='TXT_'+info['sha256'][:12],
                            metadata={'text_sha256':info['sha256'],
                                      'translated':info['translated'],
                                      'bsp_count':info['bsp_count'],
                                      'verified_replacements':verified})
                    remember_successful_txt(values['txt'])
                    events.put(('ok','Готовий ZIP ДЛЯ ПОШИРЕННЯ (без повного gamedata.bin):\n'+
                                    release['archive']+'\n'+
                                    'Розмір ZIP: '+f'{release["release_bytes"]/2**20:.1f}'+' МіБ\n'+
                                    'Базовий SHA256: '+release['base_sha256']+'\n'+
                                    'Відновлення та CRC: PASS. Потрібно перевірити встановлення в Nativ.'))
                    return
                events.put(('step','Етап 2/2: встановлення в Nativ (резервна копія + перевірка)…'))
                installed=install_live(tgt,dest/'PATCH_FILES',dest,values['font_dir'],values['game_root'],info)
                remember_successful_txt(values['txt'])
                events.put(('ok',f'Встановлено {info["translated"]} перекладених рядків у Nativ.\n'+
                                 'Створено резервну копію:\n'+installed['entry']['previous_backup']+'\n'+
                                 'Встановлено: '+str(tgt)+'\nПеревірка в самій грі ще потрібна.'))
        except BaseException as e:events.put(('error',str(e)))
    def dispatch(mode):
        values={k:v.get().strip() for k,v in vars.items()};tgt=target.get().strip()
        if mode=='all':
            try:info=analyze_txt(values['txt'])
            except Exception as e:messagebox.showerror('Некоректний TXT',str(e));return
            show_ready(info)
            if not Path(tgt).is_file():
                found=prior.find_candidates()
                if len(found)==1:tgt=str(found[0]);target.set(tgt)
            if Path(tgt).is_file():
                if not messagebox.askyesno('Усе одним кліком',
                    f'Буде виконано ПОВНИЙ цикл:\n1) перевірка TXT ({info["translated"]} рядків у {info["bsp_count"]} BSP)\n'
                    '2) збірка шрифтів, BSP і патча\n3) резервна копія та встановлення в Nativ\n\n'
                    'Закрийте Project Nativ та гру.\nФайл:\n'+tgt+'\n\nПродовжити?'):return
                mode='install'
            else:
                if not messagebox.askyesno('Усе одним кліком',
                    'Файл gamedata.bin у Nativ не знайдено автоматично, тому буде виконано лише перевірку і ЗБІРКУ патча (без встановлення).\n'
                    'Вкажіть gamedata.bin, якщо потрібне й встановлення.\n\nЗібрати?'):return
                mode='build'
            write('▶ Усе одним кліком: '+('перевірка → збірка → встановлення' if mode=='install' else 'перевірка → збірка'))
            for b in buttons:b.configure(state='disabled')
            status.set('Обробка…');busy.start(12)
            threading.Thread(target=worker,args=(mode,values,tgt),daemon=True).start();return
        if mode in ('install','restore','release') and not Path(tgt).is_file():
            found=prior.find_candidates()
            if len(found)==1:
                tgt=str(found[0]);target.set(tgt)
            else:
                messagebox.showerror('Потрібен HG2','Вкажіть дійсний gamedata.bin з Nativ.');return
        if mode=='release':
            if not messagebox.askyesno('ZIP для поширення',
                'Програма збере локалізований gamedata.bin із чистої гри й перетворить його '
                'на окремий перевірений патч. Повний HG2 у реліз НЕ потрапить.\n\n'
                'Поточний gamedata.bin НЕ буде змінено.\n\n'
                'Вихідний файл для визначення правильної бази:\n'+tgt+'\n\nПочати?'):return
        if mode=='install':
            try:info=analyze_txt(values['txt'])
            except Exception as e:messagebox.showerror('Некоректний TXT',str(e));return
            lib=prior.library_root().resolve()
            if lib not in Path(tgt).resolve().parents and not messagebox.askyesno('Увага: нетиповий шлях',
                'Цей файл знаходиться ПОЗА стандартною бібліотекою Nativ. Ви впевнені, що саме його потрібно замінити?\n'+tgt):return
            if not messagebox.askyesno('Підтвердження встановлення',
                f'Закрийте Project Nativ та гру.\n\nПерекладів: {info["translated"]} у {info["bsp_count"]} BSP.\n'+
                'Буде зібрано новий HG2 з чистого оригіналу, поточний HG2 збережеться у резервній копії.\n'+
                'Встановити до:\n'+tgt+'?'):return
        if mode=='restore' and not messagebox.askyesno('Відкат LIVE?','Відновити останній попередній архів Nativ?\n'+tgt):return
        for b in buttons:b.configure(state='disabled')
        busy.start(12);status.set('Обробка...');write('Запущено: '+mode)
        threading.Thread(target=worker,args=(mode,values,tgt),daemon=True).start()
    def poll():
        try:
            while True:
                kind,msg=events.get_nowait()
                if kind=='ready':show_ready(msg);continue
                if kind=='step':write(msg);status.set(msg);status_lbl.configure(foreground='#2463DC');continue
                busy.stop()
                for b in buttons:b.configure(state='normal')
                if kind=='ok':refresh_ready()
                if kind=='error':show_log()
                write(msg);status.set('Готово.' if kind=='ok' else 'Помилка: '+str(msg).split('\n')[0][:130])
                status_lbl.configure(foreground='#1E7B4B' if kind=='ok' else '#B3261E')
                (messagebox.showinfo if kind=='ok' else messagebox.showerror)('Результат',msg)
        except queue.Empty:pass
        root.after(200,poll)
    refresh_ready();poll()
    return box

def main():
    import tkinter as tk
    root=tk.Tk();root.title('Uncharted: Golden Abyss — NATIV UA LIVE TXT');root.geometry('1050x720');root.minsize(800,580)
    build_panel(root);root.mainloop()

if __name__=='__main__':
    if len(sys.argv)==3 and sys.argv[1]=='--check-txt':
        try:print(json.dumps(analyze_txt(sys.argv[2]),ensure_ascii=False,indent=2))
        except Exception as exc:print('ERROR:',exc,file=sys.stderr);sys.exit(2)
    elif len(sys.argv)!=1:
        print('Usage: python NATIV_INSTALL_UA_LIVE.py [--check-txt PATH]');sys.exit(2)
    else:main()
