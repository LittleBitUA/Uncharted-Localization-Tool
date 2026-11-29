#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Uncharted 1 PS3 PAK reader / experimental texture extractor (read-only). Python >=3.9, Pillow for PNG.

Inspected against cargo-ship.pak and cargo-ship-ingame.pak from Uncharted 1.
PAK memory block table: magic 0x00000A79; 12-byte descriptors start 0x2c.
Tail VRAM size at 0x20. Paged RAM objects use offsets relative to their segment.
Texture2 VRAM_DESC metadata yields VRAM offsets, allocations, dimensions and codec.
"""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import struct
import sys
import traceback
from typing import Callable

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = ImageDraw = ImageFont = None

TEX_PREFIX = b'd:/dev/CP9/Data/U1/CookData/ND/build/texture2/'
# Verified on actual Uncharted 1 cargo-ship texture payloads: code 0x48 is BC1 (8-byte blocks), NOT BC3.
TEXTURE_TYPES = {0x47:(1,'BC1','DXT1',8), 0x48:(1,'BC1','DXT1',8), 0x53:(5,'BC5','ATI2',16)}
RES_RE = re.compile(rb'[a-zA-Z0-9_.\-]+(?:/[a-zA-Z0-9_.\-]+){1,14}/[0-9A-Fa-f]{16}\.ndb\x00(?:VRAM_DESC|RAW_DATA|GEOMETRY_1)')
BAD_PATH = re.compile(r'[^a-zA-Z0-9_./\-]')


def uint(buf, off): return struct.unpack_from('<I',buf,off)[0]

def dds_header(w,h,bytes_per_block,fourcc):
    # A conservative single-mipmap DDS wrapper over the original top-level BC data.
    linear = ((w+3)//4) * ((h+3)//4)*bytes_per_block
    hdr=bytearray(128);hdr[:4]=b'DDS '
    struct.pack_into('<7I',hdr,4,124,0x81007,h,w,linear,0,1)
    struct.pack_into('<II4s5I',hdr,76,32,4,fourcc.encode('ascii'),0,0,0,0,0)
    struct.pack_into('<I',hdr,108,0x1000)
    return hdr


def safe_rel(path):
    # Preserve the original game path; append the asset hash to prevent collisions.
    if path.startswith('/') or '\\' in path or BAD_PATH.search(path): raise ValueError('Bad game path')
    p=PurePosixPath(path)
    if '..' in p.parts or len(p.parts)<2: raise ValueError('Bad game path')
    orig=p.parent
    if orig.suffix.lower() not in ('.dds','.tga'):raise ValueError('Not texture record')
    return str(orig.with_name(orig.stem+'__'+p.stem)).replace('\\','/')


def read_pak(path):
    data=Path(path).read_bytes()
    if len(data)<0x80 or uint(data,0)!=0xA79: raise ValueError('Not the tested Uncharted 1 PAK (0xA79)')
    count=uint(data,0x10);vram_size=uint(data,0x20)
    if count<1 or count>10000 or 0x2c+count*12>len(data):raise ValueError('Invalid block count')
    blocks=[]
    for i in range(count):
        off,size,res=struct.unpack_from('<III',data,0x2c+i*12)
        if off<0x2c+count*12 or size==0 or off+size>len(data):raise ValueError(f'Invalid RAM block {i}')
        blocks.append({'index':i,'offset':off,'size':size,'reserved':res})
    for a,b in zip(blocks,blocks[1:]):
        if a['offset']+a['size']>b['offset']:raise ValueError('Overlapping blocks')
    end=blocks[-1]['offset']+blocks[-1]['size']
    if vram_size and end != len(data)-vram_size:raise ValueError('VRAM not aligned with RAM blocks')
    if not vram_size and end != len(data):raise ValueError('RAM blocks do not reach file end')
    return data,blocks,vram_size


def scan_textures(data,blocks,vram_size):
    if not vram_size:return []
    tail=len(data)-vram_size
    # Texture tables and VRAM_DESC are stored in the first RAM page, not in VRAM.
    first=data[blocks[0]['offset']:blocks[0]['offset']+blocks[0]['size']]
    results=[]
    for m in re.finditer(re.escape(TEX_PREFIX),first):
        p=m.start();q=first.find(b'\x00',p)
        if q<0 or q-p>512 or first[q+1:q+11]!=b'VRAM_DESC\x00' or p<64:continue
        try: name=first[p+len(TEX_PREFIX):q].decode('ascii')
        except UnicodeDecodeError:continue
        try: rel=safe_rel(name)
        except ValueError:continue
        fields=struct.unpack_from('<16I',first,p-64)
        offset,size,code,w,h=fields[2],fields[4],fields[7],fields[10],fields[11]
        if code not in TEXTURE_TYPES or not (4<=w<=8192 and 4<=h<=8192):continue
        bc_num,codec,fourcc,blocksize=TEXTURE_TYPES[code]
        payload_size=((w+3)//4)*((h+3)//4)*blocksize
        if offset+size>vram_size or payload_size>size: continue
        results.append(dict(resource=name,relative_base=rel,
          memory_record_offset=blocks[0]['offset']+p-64,
          vram_offset=offset,vram_allocation=size,
          width=w,height=h,format_code=f'0x{code:02X}',compression=codec,
          estimated_top_mip_bytes=payload_size,
          vram_absolute_offset=tail+offset,
          mipmaps_reported=fields[9],notes='Resident low-res BC image; code 0x48 corrected to BC1; Morton recommended by visual layout comparison; no in-game validation'))
    return results


def rsx_bc_morton_unswizzle(payload, w, h, block_size):
    """Experimental PS3 RSX Z-order on complete 4x4-texel BC blocks.

    This does NOT assert that a given Uncharted NDB texture actually uses Morton.
    It is provided for direct comparison with linear (GCM compressed often linear).
    Uses compact rectangular Morton indices, not padded full-square ones.
    """
    bw=max(1,(w+3)//4); bh=max(1,(h+3)//4)
    if (bw & (bw-1)) or (bh & (bh-1)):
        raise ValueError('Morton comparison requires power-of-two BC block dimensions')
    n=bw*bh
    if len(payload) < n*block_size:raise ValueError('Truncated BC texture payload')
    bits_x=bw.bit_length()-1;bits_y=bh.bit_length()-1
    def index(x,y):
        out=0; bit=0
        for i in range(max(bits_x,bits_y)):
            if i<bits_x:out|=((x>>i)&1)<<bit;bit+=1
            if i<bits_y:out|=((y>>i)&1)<<bit;bit+=1
        return out
    dst=bytearray(payload[:n*block_size])
    for y in range(bh):
        for x in range(bw):
            i=index(x,y)*block_size; j=(y*bw+x)*block_size
            dst[j:j+block_size]=payload[i:i+block_size]
    return bytes(dst)


def texture_top_payload(w,h,payload,code,layout='morton'):
    """Extract a BC-compressed top-level candidate, with explicit assumed layout."""
    if layout not in ('linear','morton'):raise ValueError('Unknown layout: '+str(layout))
    blocksize=TEXTURE_TYPES[code][3]
    expected=max(1,(w+3)//4)*max(1,(h+3)//4)*blocksize
    if len(payload)<expected:raise ValueError('Top-level BC texture is truncated')
    data=payload[:expected]
    return rsx_bc_morton_unswizzle(data,w,h,blocksize) if layout=='morton' else data


def png_decode(w,h,payload,code,layout='morton'):
    if Image is None:raise ValueError('Для PNG потрібен Pillow')
    payload=texture_top_payload(w,h,payload,code,layout)
    num=TEXTURE_TYPES[code][0]
    if num in (1,3): return Image.frombytes('RGBA',(w,h),payload,'bcn',num)
    if num==5:
        im=Image.frombytes('RGB',(w,h),payload,'bcn',5)
        # BC5 two-channel normal, reconstruct blue (positive hemisphere).
        rgb=[]
        for r,g,_ in im.get_flattened_data() if hasattr(im,'get_flattened_data') else im.getdata():
            x=r/127.5-1.;y=g/127.5-1.
            z=math.sqrt(max(0.,1.-x*x-y*y))
            rgb.append((r,g,round((z+1)*127.5)))
        im.putdata(rgb)
        return im
    raise ValueError('Unsupported format')


def collect_strings(data,block):
    view=data[block['offset']:block['offset']+block['size']]
    all_=[]
    for m in re.finditer(rb'(?<![A-Za-z0-9_.-])[A-Za-z][A-Za-z0-9_./:\- ]{5,150}\x00',view):
        s=m.group()[:-1].decode('ascii','ignore').strip()
        if s and len(s)>=7 and not s.startswith('d:/dev/'):all_.append((block['offset']+m.start(),s))
    return all_


def contact_sheets(previews, output, notify, subgroup='linear'):
    if not previews or Image is None:return 0
    sheets=0
    for start in range(0,len(previews),80):
        selection=previews[start:start+80]
        iw=140;ih=146;cols=8
        canvas=Image.new('RGB',(iw*cols,ih*math.ceil(len(selection)/cols)),(230,230,230))
        draw=ImageDraw.Draw(canvas)
        for i,(name,path) in enumerate(selection):
            try: im=Image.open(path).convert('RGBA')
            except Exception:continue
            im.thumbnail((132,112))
            x=i%cols*iw+int((iw-im.width)/2);y=i//cols*ih
            tile=Image.new('RGB',im.size,'#8e8e8e');tile.paste(im,mask=im.getchannel('A'))
            canvas.paste(tile,(x,y))
            short=Path(name).stem[:19]
            draw.text((i%cols*iw+2,y+114),short,fill=(0,0,0))
            draw.text((i%cols*iw+2,y+128),Path(path).stem[-16:],fill=(60,60,60))
        sheets+=1
        fn=output/'previews'/subgroup/f'INDEX_{sheets:02d}.png'
        fn.parent.mkdir(parents=True,exist_ok=True);canvas.save(fn)
    return sheets


def extract_one(path,output,include_ram=True,notify=lambda msg:None,layout='morton'):
    if layout not in ('linear','morton','compare'):raise ValueError('layout = linear | morton | compare')
    path=Path(path);out=Path(output)/path.stem
    data,blocks,vram=read_pak(path);out.mkdir(parents=True,exist_ok=True)
    notify(f'{path.name}: {len(blocks)} блоків, VRAM {vram:,} байтів')
    tex=scan_textures(data,blocks,vram)
    bnames=[]
    if include_ram:
        ramdir=out/'RAM_blocks';ramdir.mkdir(exist_ok=True)
        (out/'PAK_HEADER.bin').write_bytes(data[:blocks[0]['offset']])
        for x in blocks:
            dst=ramdir/f'block_{x["index"]:02d}_0x{x["offset"]:08X}.bin'
            dst.write_bytes(data[x['offset']:x['offset']+x['size']])
            bnames.append(str(dst.relative_to(out)))
        for j in range(len(blocks)-1):
            pad_start=blocks[j]['offset']+blocks[j]['size']
            pad_end=blocks[j+1]['offset']
            if pad_end>pad_start:
                (ramdir/f'padding_{j:02d}.bin').write_bytes(data[pad_start:pad_end])
        if vram: (out/'VRAM_original.bin').write_bytes(data[-vram:])
    s=collect_strings(data,blocks[0]);
    with (out/'MEMORY_STRINGS.tsv').open('w',encoding='utf-8',newline='') as f:
        w=csv.writer(f,delimiter='\t');w.writerow(['offset_hex','text'])
        for offset,value in s:w.writerow([f'0x{offset:08X}',value])
    images=0;ddss=0;previews_by_layout={'linear':[],'morton':[]}
    for i,x in enumerate(tex):
        rel=x['relative_base'];base=out/'textures'
        raw=(data[x['vram_absolute_offset']:x['vram_absolute_offset']+x['vram_allocation']])
        top=raw[:x['estimated_top_mip_bytes']]
        binpath=base/'raw'/f'{rel}.bin';binpath.parent.mkdir(parents=True,exist_ok=True);binpath.write_bytes(raw)
        x['raw_file']=str(binpath.relative_to(out))
        code=int(x['format_code'],16)
        bc,code_name,fourcc,unit=TEXTURE_TYPES[code]
        layouts=('linear','morton') if layout=='compare' else (layout,)
        for selected_layout in layouts:
            try:
                bc_data=texture_top_payload(x['width'],x['height'],raw,code,selected_layout)
                target=f'{selected_layout}_DECODED' if selected_layout=='morton' else f'{selected_layout}_EXPERIMENTAL'
                dst=base/('dds_'+target)/f'{rel}.dds';dst.parent.mkdir(parents=True,exist_ok=True)
                dst.write_bytes(dds_header(x['width'],x['height'],unit,fourcc)+bc_data)
                x['dds_'+selected_layout]=str(dst.relative_to(out));ddss+=1
                if Image is not None:
                    im=png_decode(x['width'],x['height'],raw,code,selected_layout)
                    imfile=base/('png_'+target)/f'{rel}.png'
                    imfile.parent.mkdir(parents=True,exist_ok=True); im.save(imfile);images+=1
                    x['png_'+selected_layout]=str(imfile.relative_to(out))
                    previews_by_layout[selected_layout].append((PurePosixPath(rel).name,imfile))
            except Exception as e:x['error_'+selected_layout]=str(e)
        if (i+1)%75==0:notify(f'  Витягнуто {i+1}/{len(tex)} текстур')
    sheets=sum(contact_sheets(previews_by_layout[k],out,notify,k) for k in ('linear','morton'))
    priority=[x for x in tex if re.search(r'(^|[-_])(signs?|label|logo|title|letter|intro|font|poster|decal)([-_.]|$)',PurePosixPath(x['resource']).parent.name,re.I)]
    if priority:
        (out/'POSSIBLE_LETTERING.txt').write_text('\n'.join(x['resource']+'\t'+x.get('png_linear','') for x in priority)+'\n',encoding='utf-8')
    manifest=out/'TEXTURES.csv'
    if tex:
        all_columns=list(dict.fromkeys(k for x in tex for k in x))
        with manifest.open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=all_columns);w.writeheader();w.writerows(tex)
    else:manifest.write_text('No VRAM_DESC textures found in this archive.\n',encoding='utf-8')
    report={
      'source_name':path.name,'source_size':len(data),'source_sha256':hashlib.sha256(data).hexdigest(),'pak_version':hex(uint(data,0)),
      'header_end':blocks[0]['offset'], 'blocks':blocks,
      'vram_size':vram,'vram_absolute_offset':len(data)-vram if vram else None,
      'texture_count':len(tex), 'dds_export_count':ddss, 'png_export_count':images,'layout':layout,
      'contact_sheets':sheets,'lettering_candidate_count':len(priority),
      'identified_strings':len(s), 'ram_blocks_exported':len(bnames),
      'caveat':'0x48 fixed to BC1/DXT1; Morton arrangement supported by coherent signs and texture atlas samples. 64px resident mip only. No in-game validation or injection.'}
    (out/'ARCHIVE_INFO.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (out/'README_UA.txt').write_text(
       f'{path.name}\n\nУсього блоків RAM: {len(blocks)}\n'
       f'Текстурних записів VRAM_DESC: {len(tex)}\n'
       f'PNG: {images}; DDS: {ddss}; VRAM байтів: {vram}\n\n'
       'textures/png_morton_DECODED: правильний кодек 0x48→BC1 з Morton-deswizzle. Це низькі mip-рівні.\n'
       'textures/png_linear_EXPERIMENTAL: альтернативні зображення, лише якщо обрано режим порівняння.\n'
       'textures/dds_morton_DECODED: BC1/BC5 з метаданих 0x47, 0x48, 0x53 після Morton-deswizzle.\n'
       'УВАГА: це резидентні mip-рівні, переважно 64x64; вони не дорівнюють повнорозмірним текстурам гри!\n'
       'textures/raw: оригінальні виділені VRAM-ділянки, без втрат.\n'
       'RAM_blocks: незмінені сегменти RAM із PAK, включно з padding.\n'
       'PAK_HEADER.bin: оригінальний заголовок та таблиці PAK.\n'
       'VRAM_original.bin: повний сегмент VRAM без змін.\n'
       'MEMORY_STRINGS.tsv: розпізнані текстові назви та їхні зміщення.\n'
       'POSSIBLE_LETTERING.txt: кандидати на графічні написи.\n'
       'УВАГА: це витягання ресурсів, НЕ пакувальник, гра не змінюється.\n',encoding='utf-8')
    notify(f'Готово {path.name}: {len(tex)} текстур, {images} PNG, {sheets} каталог(ів)')
    return report


def cli():
    ap=argparse.ArgumentParser(description='Uncharted PS3 PAK extraction (read-only)')
    ap.add_argument('paks',nargs='*',help='One or multiple *.pak files')
    ap.add_argument('-o','--output',default='UNCHARTED_EXTRACTED',help='Destination root directory')
    ap.add_argument('--no-ram',action='store_true',help='Skip unchanged original RAM/VRAM blocks (still export texture raw bytes)')
    ap.add_argument('--gui',action='store_true',help='Show simple Windows GUI')
    ap.add_argument('--layout',choices=['compare','linear','morton'],default='morton',help='Two experimental arrangements for compressed blocks')
    a=ap.parse_args()
    if a.gui or not a.paks: gui();return
    for p in a.paks:
        try: extract_one(p,a.output,not a.no_ram,print,a.layout)
        except Exception as e: print(f'ERROR {p}: {e}',file=sys.stderr);raise


def gui():
    import tkinter as tk
    from tkinter import filedialog,messagebox,ttk
    import queue,threading
    root=tk.Tk();root.title('Uncharted PS3 — Розпаковувач PAK');root.geometry('790x500');root.minsize(700,460)
    paths=[];folder=tk.StringVar(value=str(Path.cwd()/'UNCHARTED_EXTRACTED'))
    q=queue.Queue();busy=[False]
    frm=ttk.Frame(root,padding=12);frm.pack(fill='both',expand=True)
    ttk.Label(frm,text='UNCHARTED PS3 / PAK',font=('Segoe UI',15,'bold')).pack(anchor='w')
    ttk.Label(frm,text='Витягування оригінальних RAM/VRAM, DDS та PNG з архівів Uncharted 1 (без змін гри).',wraplength=750).pack(anchor='w',pady=(3,8))
    tree=tk.Listbox(frm,height=7);tree.pack(fill='x',expand=False)
    r=ttk.Frame(frm);r.pack(fill='x',pady=5)
    def choose():
        for fn in filedialog.askopenfilenames(title='Вибери PAK',filetypes=[('PAK','*.pak'),('Усі файли','*.*')]):
            if fn not in paths: paths.append(fn);tree.insert('end',fn)
    def delete():
        for i in reversed(tree.curselection()):paths.pop(i);tree.delete(i)
    ttk.Button(r,text='Додати PAK',command=choose).pack(side='left',padx=(0,5))
    ttk.Button(r,text='Вилучити зі списку',command=delete).pack(side='left')
    ttk.Label(frm,text='Папка результатів:').pack(anchor='w')
    r=ttk.Frame(frm);r.pack(fill='x',pady=4)
    ttk.Entry(r,textvariable=folder).pack(side='left',fill='x',expand=True)
    ttk.Button(r,text='Огляд...',command=lambda: folder.set(filedialog.askdirectory() or folder.get())).pack(side='left',padx=(5,0))
    use_pages=tk.BooleanVar(value=True)
    ttk.Checkbutton(frm,text='Витягти всі оригінальні RAM/VRAM блоки (потребує багато місця)',variable=use_pages).pack(anchor='w',pady=6)
    ttk.Label(frm,text='Перебіг:').pack(anchor='w')
    log=tk.Text(frm,height=9,state='disabled',font=('Consolas',9));log.pack(fill='both',expand=True,pady=(3,6))
    def record(msg):
        log.config(state='normal');log.insert('end',msg+'\n');log.see('end');log.config(state='disabled')
    def process():
        if busy[0] or not paths:return
        if not folder.get(): messagebox.showwarning('Помилка','Вибери папку результатів');return
        busy[0]=True;go.config(state='disabled')
        sources=paths[:];dst=folder.get();copy=use_pages.get()
        def work():
            for path in sources:
                try:extract_one(path,dst,copy,lambda s:q.put(('msg',s)))
                except Exception as e:q.put(('msg','ПОМИЛКА '+path+': '+str(e)))
            q.put(('finished',''))
        threading.Thread(target=work,daemon=True).start()
    go=ttk.Button(frm,text='ВИТЯГТИ ВСЕ',command=process);go.pack(anchor='e')
    def tick():
        try:
            while True:
                kind,msg=q.get_nowait()
                if kind=='msg':record(msg)
                else:
                    busy[0]=False;go.config(state='normal');messagebox.showinfo('Готово','Розпакування завершено. Переглянь журнал та вихідну папку.')
        except queue.Empty:pass
        root.after(120,tick)
    root.after(120,tick);root.mainloop()

if __name__=='__main__':cli()
