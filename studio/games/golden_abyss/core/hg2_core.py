"""HG2 read/extract/repack by overlaying edits on a *copy* of original archive.

Preserves all original bytes except size/offset fields and edited files. Sizes/offsets
in HG2 entries are 32-bit. Repacking is format-level validated, NOT game-tested.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct

MAGIC=b'HG2\x00'
ENTRY_START=0x30
ENTRY_SIZE=12
BUF=4*1024*1024
BAD=re.compile(r'[<>:"|?*\x00-\x1f]')
DEVICES=re.compile(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)', re.I)

class HG2Error(ValueError): pass
class Cancelled(Exception):pass

def require(ok,msg):
    if not ok:raise HG2Error(msg)

def longpath(path):
    s=os.path.abspath(os.fspath(path))
    if os.name=='nt' and not s.startswith('\\\\?\\'):
        if s.startswith('\\\\'): return '\\\\?\\UNC\\'+s[2:]
        return '\\\\?\\'+s
    return s

def parts_for(name):
    name=name.replace('\\','/')
    parts=name.split('/')
    require(bool(name) and not name.startswith('/') and not re.match(r'^[A-Za-z]:',name), 'Заборонений абсолютний шлях: '+repr(name))
    require(all(p and p not in ('.','..') and not BAD.search(p) and not DEVICES.match(p) and not p.endswith((' ','.')) for p in parts),
            'Небезпечний шлях у HG2: '+repr(name))
    return parts

def path_in(root, name):
    return Path(root).joinpath(*parts_for(name))

def no_links(root, rel_parts):
    cur=Path(root)
    for component in rel_parts:
        cur=cur/component
        require(not os.path.islink(longpath(cur)), 'Символічне посилання у вихідному шляху: '+str(cur))

def checked(cancel):
    if cancel is not None and cancel.is_set():raise Cancelled('Операцію скасовано')

def callback(cb,**info):
    if cb: cb(info)

def signature(src):
    with open(longpath(src),'rb') as f: return f.read(4)

def read_index(src, cb=None, cancel=None):
    src=Path(src)
    length=src.stat().st_size
    with open(longpath(src),'rb') as f:
        header=f.read(ENTRY_START)
        require(len(header)==ENTRY_START and header[:4]==MAGIC,
                f'Не HG2: сигнатура {header[:4].hex(" ")} (очікувалося 48 47 32 00). Файл може бути зашифрованим або іншим форматом; перевір джерело.')
        count=struct.unpack_from('<I',header,0x20)[0]
        ptr=struct.unpack_from('<I',header,0x2C)[0]
        require(0<count<=1_000_000,'Некоректна кількість файлів: '+str(count))
        require(ENTRY_START+ENTRY_SIZE*count<=length,'Пошкоджена таблиця записів')
        require(ptr+count*4<=length,'Пошкоджена таблиця імен')
        # Batch metadata and name pointers (greatly faster than separate reads).
        f.seek(ENTRY_START); table=f.read(count*ENTRY_SIZE)
        f.seek(ptr); pointers=f.read(count*4)
        records=[]; names=set()
        for i in range(count):
            checked(cancel)
            unknown,size,offset=struct.unpack_from('<iiI',table,i*ENTRY_SIZE)
            require(size>=0 and offset+size<=length,
                    f'Некоректний діапазон ресурсу #{i+1}: offset={offset}, size={size}')
            name_off=struct.unpack_from('<I',pointers,i*4)[0]
            require(name_off<length,f'Некоректний покажчик імені #{i+1}')
            f.seek(name_off); name_raw=bytearray()
            for _ in range(8192):
                c=f.read(1)
                require(c!=b'',f'Ім’я #{i+1} без завершального NUL')
                if c==b'\0':break
                name_raw+=c
            else: raise HG2Error(f'Ім’я #{i+1} надто довге')
            name=name_raw.decode('utf-8','replace')
            parts_for(name)
            require(name.casefold() not in names,'Дубльований шлях HG2: '+name)
            names.add(name.casefold())
            records.append(dict(index=i,name=name,size=size,offset=offset,unknown=unknown,name_offset=name_off))
            if (i+1)%1000==0: callback(cb,stage='Індексування',current=i+1,total=count)
    callback(cb,stage='Індекс готовий',current=count,total=count)
    return records

def stream_copy(source,target,n, cancel=None):
    left=n
    while left:
        checked(cancel)
        data=source.read(min(BUF,left))
        require(data,'Неочікуваний кінець файла')
        target.write(data);left-=len(data)

def extract(src,dest,records=None,selection=None,overwrite=False,cb=None,cancel=None):
    records=records if records is not None else read_index(src,cb,cancel)
    selected=set(selection) if selection is not None else None
    jobs=[r for r in records if selected is None or r['index'] in selected]
    root=Path(dest);root.mkdir(parents=True,exist_ok=True)
    good=skip=0
    with open(longpath(src),'rb') as f:
        for i,r in enumerate(jobs):
            checked(cancel)
            rel=parts_for(r['name'])
            target=root.joinpath(*rel)
            no_links(root,rel)
            os.makedirs(longpath(target.parent),exist_ok=True)
            try:
                with open(longpath(target),'wb' if overwrite else 'xb') as g:
                    f.seek(r['offset']);stream_copy(f,g,r['size'],cancel)
                good+=1
            except FileExistsError:skip+=1
            if (i+1)%25==0 or i+1==len(jobs):callback(cb,stage='Витягування',current=i+1,total=len(jobs),detail=r['name'])
    return {'extracted':good,'skipped':skip,'total':len(jobs)}

def manifest(src, dest, records=None):
    if records is None:records=read_index(src)
    dest=Path(dest);dest.parent.mkdir(parents=True,exist_ok=True)
    with open(dest,'w',encoding='utf-8-sig',newline='\n') as f:
        f.write('index\tsize\toffset_hex\tname\n')
        for r in records:f.write(f"{r['index']+1}\t{r['size']}\t0x{r['offset']:08X}\t{r['name']}\n")
    return len(records)

def replacements(records, folder):
    root=Path(folder)
    require(root.is_dir(),'Не існує папки замін: '+str(root))
    case_map={}
    for p in root.rglob('*'):
        if p.is_symlink():raise HG2Error('Заборонено символічні посилання у папці замін: '+str(p))
        if not p.is_file():continue
        rel=p.relative_to(root).as_posix().casefold()
        require(rel not in case_map, 'Дубльований файл заміни: '+rel)
        case_map[rel]=p
    entries={r['name'].replace('\\','/').casefold():r for r in records}
    unknown=sorted(set(case_map)-set(entries))
    if unknown:
        raise HG2Error('Знайдено невідомі шляхи, їх немає в HG2 (перші 5): '+', '.join(unknown[:5]))
    return [(entries[k],p) for k,p in case_map.items()]

def copy_archive(src,dst,cb=None,cancel=None):
    size=Path(src).stat().st_size
    with open(longpath(src),'rb') as a,open(longpath(dst),'xb') as b:
        done=0
        while 1:
            checked(cancel)
            chunk=a.read(BUF)
            if not chunk:break
            b.write(chunk); done+=len(chunk)
            if done%(256*1024*1024)<BUF:callback(cb,stage='Копіювання оригіналу',current=done,total=size)

def repack(src, folder, dest, *, permit_growth=False, cb=None,cancel=None):
    src=Path(src);dest=Path(dest)
    require(src.resolve()!=dest.resolve(),'Заборонено перезапис оригінального HG2')
    records=read_index(src,cb,cancel)
    changes=replacements(records,folder)
    require(bool(changes),'Папка замін порожня — нічого пакувати')
    old_len=src.stat().st_size
    with open(longpath(src),'rb') as original: original_header=original.read(ENTRY_START)
    # Validate entire plan BEFORE creating multi-GB output.
    cursor=old_len
    plan=[]
    for r,p in changes:
        size=p.stat().st_size
        require(size<=0x7fffffff,'Файл заміни надто великий для signed 32-bit: '+r['name'])
        if size<=r['size']:
            offset=r['offset'];mode='inplace'
            # Some archives alias several filenames to the same data range.
            # Never patch a shared/overlapping blob in place.
            for other in records:
                if other['index']==r['index'] or not size or not other['size']:continue
                if offset < other['offset']+other['size'] and other['offset'] < offset+size:
                    raise HG2Error('Ресурс має спільну ділянку з '+other['name']+'. Безпечна заміна на місці неможлива: '+r['name'])
        else:
            require(permit_growth,'Збільшено файл '+r['name']+f' ({r["size"]} → {size}). Увімкни експериментальне перенесення файлів або скороти дані.')
            offset=(cursor+15)&~15
            cursor=offset+size
            require(cursor<=0xffffffff,'Переповнення 32-бітних зміщень HG2 (4 ГБ): '+r['name'])
            mode='append'
        plan.append((r,p,size,offset,mode))
    require(dest.parent.is_dir(),'Не існує каталогу призначення')
    # Refuse accidental delete/overwrite: exclusive create, no mutation of input.
    finished=False
    try:
        copy_archive(src,dest,cb,cancel)
        with open(longpath(dest),'r+b') as out:
            for i,(r,p,size,offset,mode) in enumerate(plan):
                checked(cancel)
                out.seek(offset)
                with open(longpath(p),'rb') as f:stream_copy(f,out,size,cancel)
                # first dword of metadata retained exactly; update size and file offset.
                out.seek(ENTRY_START+r['index']*ENTRY_SIZE+4)
                out.write(struct.pack('<iI',size,offset))
                callback(cb,stage='Запис замін',current=i+1,total=len(plan),detail=r['name'])
            out.flush();os.fsync(out.fileno())
        # Full index parse ensures every data range/filename remains readable.
        fresh=read_index(dest,cb,cancel)
        for r,p,size,off,mode in plan:
            found=fresh[r['index']]
            require(found['name']==r['name'] and found['size']==size and found['offset']==off,
                    'Перевірка запису не пройшла: '+r['name'])
            with open(longpath(dest),'rb') as out,open(longpath(p),'rb') as inp:
                out.seek(off)
                while True:
                    checked(cancel)
                    a=inp.read(BUF)
                    if not a:break
                    require(out.read(len(a))==a,'Невідповідність байтів: '+r['name'])
        with open(longpath(dest),'rb') as fo:
            require(fo.read(ENTRY_START)==original_header,'Пошкоджено заголовок HG2')
        finished=True
    finally:
        if not finished and dest.exists():
            try:os.remove(longpath(dest))
            except OSError:pass
    return {'replaced':len(plan),'grown':sum(x[-1]=='append' for x in plan),'size':dest.stat().st_size,
            'note':'Побайтову перевірку замін виконано; сумісність із рушієм PS Vita невідома.'}
