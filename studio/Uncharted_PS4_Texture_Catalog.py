#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Browse Uncharted PS4 TextureDictionaries metadata. Does NOT decode TSTRM.

Read-only: use the CSV for searching paths/metadata, not as an offset index.
No external dependencies beyond standard Python + Tkinter.
"""
from __future__ import annotations
import csv
import collections
from pathlib import Path

COLUMNS = ('dictionary','path','source','type','size','width','height','depth','slices','mipCount','format')


def load_dictionary(path):
    path=Path(path)
    if not path.is_file():
        raise ValueError('Словник не знайдено: '+str(path))
    if path.stat().st_size > 100_000_000:
        raise ValueError('CSV завеликий (обмеження 100 МБ).')
    with path.open('r',encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f,skipinitialspace=True)
        if not reader.fieldnames or not set(COLUMNS).issubset(set(reader.fieldnames)):
            raise ValueError('Неправильні стовпці TextureDictionaries.csv; потрібні '+', '.join(COLUMNS))
        result=[]
        for number,row in enumerate(reader,2):
            if not row.get('source') or not row.get('dictionary'):
                continue
            for key in ['width','height','size','mipCount','depth','slices']:
                try: row[key] = int(row[key])
                except (ValueError,TypeError): row[key]=0
            row['_row_number']=number
            result.append(row)
            if len(result)>250_000:
                raise ValueError('Забагато записів у словнику (обмеження 250 000).')
    return result


def likely_logo(r):
    # Intentionally narrow; this is a shortlist of likely title/menu assets, not generic decals.
    s=r['source'].lower()
    return (s.startswith('art/general/menu/logo') or
            s.startswith('art/general/menu/bootloader/ucclogo'))


def summary(rows):
    return {'total':len(rows),
            'dictionaries':dict(collections.Counter(r['dictionary'] for r in rows)),
            'formats':dict(collections.Counter(r['format'] for r in rows)),
            'logo_candidates':sum(likely_logo(r) for r in rows)}


def make_window(parent, csv_path, focus_logos=False):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    rows=load_dictionary(csv_path)
    win=tk.Toplevel(parent)
    win.title('Uncharted Studio — каталог текстур PS4 (лише метадані)')
    win.geometry('1100x710')
    win.minsize(800,520)
    host=ttk.Frame(win,padding=13);host.pack(fill='both',expand=True)
    ttk.Label(host,text='Каталог текстур PS4 · '+str(len(rows))+' ресурсів',font=('Arial',13,'bold')).pack(anchor='w',pady=(0,3))
    ttk.Label(host,text='Це назви та характеристики з CSV, не розпаковані PNG/DDS. '
        'Для витягання потрібні байти TSTRM.',wraplength=1000).pack(anchor='w',pady=(0,10))
    ctr=ttk.Frame(host);ctr.pack(fill='x',pady=(0,9))
    search=tk.StringVar()
    group=tk.StringVar(value='Усі')
    logos=tk.BooleanVar(value=bool(focus_logos))
    ttk.Label(ctr,text='Пошук:').pack(side='left')
    se=ttk.Entry(ctr,textvariable=search,width=38);se.pack(side='left',fill='x',expand=True,padx=(6,12))
    ttk.Label(ctr,text='Архів:').pack(side='left')
    choices=['Усі']+sorted(set(r['dictionary'] for r in rows))
    co=ttk.Combobox(ctr,textvariable=group,values=choices,state='readonly',width=13);co.pack(side='left',padx=(6,12))
    ttk.Checkbutton(ctr,text='Логотипи / вступ',variable=logos).pack(side='left')
    holder=ttk.Frame(host);holder.pack(fill='both',expand=True)
    names=('dictionary','source','dimension','format','size','mips')
    tree=ttk.Treeview(holder,columns=names,show='headings',selectmode='extended')
    for name,label,width,stretch in [('dictionary','Архів',85,False),('source','Оригінальний шлях текстури',560,True),('dimension','Розмір',115,False),('format','Формат',70,False),('size','Байтів',110,False),('mips','Mip',55,False)]:
        tree.heading(name,text=label);tree.column(name,width=width,minwidth=50,stretch=stretch)
    vs=ttk.Scrollbar(holder,orient='vertical',command=tree.yview);hs=ttk.Scrollbar(holder,orient='horizontal',command=tree.xview)
    tree.configure(yscrollcommand=vs.set,xscrollcommand=hs.set)
    tree.grid(row=0,column=0,sticky='nsew');vs.grid(row=0,column=1,sticky='ns');hs.grid(row=1,column=0,sticky='ew')
    holder.rowconfigure(0,weight=1);holder.columnconfigure(0,weight=1)
    status=tk.StringVar();ttk.Label(host,textvariable=status).pack(anchor='w',pady=(6,3))
    details=tk.StringVar(value='Вибери текстуру. Повний внутрішній шлях і хеш з CSV буде показано тут.')
    ttk.Label(host,textvariable=details,wraplength=1020).pack(fill='x',pady=(2,8))
    buttons=ttk.Frame(host);buttons.pack(fill='x')
    matched=[]
    def refresh(*_):
        needle=search.get().strip().casefold()
        selected=group.get()
        matches=[]
        for r in rows:
            if selected!='Усі' and r['dictionary']!=selected:continue
            if logos.get() and not likely_logo(r):continue
            if needle and needle not in r['source'].casefold() and needle not in r['path'].casefold() and needle not in r['type'].casefold():continue
            matches.append(r)
        tree.delete(*tree.get_children())
        matched.clear();matched.extend(matches)
        for i,r in enumerate(matches):
            tree.insert('','end',iid=str(i),values=(r['dictionary'],r['source'],f'{r["width"]}×{r["height"]}',r['format'],f'{r["size"]:,}',r['mipCount']))
        status.set(f'Показано {len(matches):,} із {len(rows):,}. Це метадані; зміщення текстур у TSTRM тут НЕ вказані.')
        details.set('Вибери ресурс, щоб побачити повний шлях та ідентифікатор.')
    def selected_rows():
        return [matched[int(s)] for s in tree.selection() if s.isdigit() and int(s)<len(matched)]
    def change_selection(_event=None):
        items=selected_rows()
        if not items:return
        r=items[0]
        details.set(f'Повний шлях: {r["path"]}\nДжерело: {r["source"]} | тип: {r["type"]} | '
                    f'{r["width"]}×{r["height"]} | {r["format"]} | шарів: {r["slices"]} | mip: {r["mipCount"]}')
    def copy_selected():
        items=selected_rows()
        if not items:messagebox.showinfo('Каталог','Виділи хоча б один ресурс.',parent=win);return
        win.clipboard_clear();win.clipboard_append('\n'.join(r['source'] for r in items))
    def save_manifest():
        items=selected_rows() or matched
        target=filedialog.asksaveasfilename(parent=win,title='Експорт списку (без даних текстур)',
               initialfile='Uncharted_PS4_Texture_Manifest.txt',defaultextension='.txt',filetypes=[('Текстовий файл','*.txt')])
        if not target:return
        with open(target,'w',encoding='utf-8-sig',newline='') as f:
            f.write('Uncharted PS4 — КАТАЛОГ ТЕКСТУР. Лише метадані з CSV, НЕ витягнуті зображення.\n')
            f.write(f'Кількість: {len(items)}\n\n')
            for r in items:
                f.write(f'{r["dictionary"]} | {r["source"]} | {r["width"]}×{r["height"]} | '
                        f'{r["format"]} | {r["size"]} байт | mip={r["mipCount"]} | ID={r["path"]}\n')
        messagebox.showinfo('Готово','Список збережено: '+target,parent=win)
    ttk.Button(buttons,text='Копіювати назви виділених',command=copy_selected).pack(side='left',padx=(0,9))
    ttk.Button(buttons,text='Зберегти список TXT',command=save_manifest).pack(side='left')
    ttk.Button(buttons,text='Закрити',command=win.destroy).pack(side='right')
    delayed=[None]
    def schedule(*args):
        if delayed[0]:win.after_cancel(delayed[0])
        delayed[0]=win.after(180,refresh)
    search.trace_add('write',schedule);group.trace_add('write',schedule);logos.trace_add('write',schedule)
    tree.bind('<<TreeviewSelect>>',change_selection)
    refresh()
    se.focus_set()
    return win

if __name__=='__main__':
    import sys
    print(summary(load_dictionary(sys.argv[1])))
