
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Uncharted PS4 TSTRM (0x00010A79) extractor with READY export.

Indexes embedded .ndb descriptors in the TSTRM header, resolves stored texture
block offsets/allocations, and can export:
- RAW stored bytes
- DDS files with proper headers
- PNG previews decoded from the top mip level for common codecs

Supported preview codecs: DXT1, DXT3, DXT5, BC4, BC5, RGBA.
The original game archives are never modified.
"""
from __future__ import annotations
import csv, hashlib, json, re, shutil, os, struct, math
from pathlib import Path

MAGIC=0x00010A79
PREFIX=b'd:/dev/CP9/Data/U1/CookData/ND/build/texture2/'
PATTERN=re.compile(re.escape(PREFIX)+rb'[^\x00]{1,500}\.ndb\x00',re.I)
FIELDS=('pak','dictionary','source','path','offset','allocated_size','format','width','height','mips','catalog_size','type','status')


def _num(b,p,fmt):
    return struct.unpack_from(fmt,b,p)[0]


def _load_dictionary(csv_file):
    if not csv_file:
        return {}
    p=Path(csv_file)
    if not p.is_file():
        raise FileNotFoundError(f'Не знайдено каталог: {p}')
    with p.open('r',encoding='utf-8-sig',newline='') as f:
        return {row['path'].strip().lower():row for row in csv.DictReader(f,skipinitialspace=True) if row.get('path')}


def index_one(path,catalog=None):
    p=Path(path)
    if not p.is_file(): raise FileNotFoundError(str(p))
    size=p.stat().st_size
    with p.open('rb') as f:
        header=f.read(80)
        if len(header)<80 or _num(header,0,'<I')!=MAGIC:
            raise ValueError(f'{p.name}: не формат PS4 TSTRM (очікується 0x00010A79).')
        declared=_num(header,0x40,'<I')
        metadata_end=_num(header,0x0C,'<I')
        estimate=max(2*1024*1024, min(32*1024*1024,
             max(metadata_end+65536, _num(header,0x30,'<I')+declared*430)))
        f.seek(0);b=f.read(min(size,estimate))
    catalog = catalog or {}
    rows=[];seen=set()
    for m in PATTERN.finditer(b):
        s=m.start();rawname=m.group(0)[:-5].decode('utf-8','replace')
        pathkey=rawname.lower()
        if pathkey in seen: continue
        seen.add(pathkey)
        pos=s-0x38
        if pos<0:continue
        off=_num(b,pos,'<Q');allocation=_num(b,pos+8,'<I');code=_num(b,s-0x24,'<I')
        width=_num(b,s-0x18,'<I');height=_num(b,s-0x14,'<I')
        item=catalog.get(pathkey,{})
        src=item.get('source') or rawname.split('/texture2/',1)[-1].rsplit('/',1)[0]
        fmt=(item.get('format') or f'0x{code:X}').strip()
        if not(0<width<=32768 and 0<height<=32768 and 0<allocation<=536870912):
            continue
        status=('OK' if 0<off<size and off+allocation<=size else 'ZERO_OFFSET' if off==0 else 'OUT_OF_BOUNDS')
        rows.append({'pak':p.name,'dictionary':item.get('dictionary',''),'source':src,
            'path':rawname,'offset':off,'allocated_size':allocation,'format':fmt,
            'width':width,'height':height,'mips':item.get('mipCount',''),
            'catalog_size':item.get('size',''),'type':item.get('type',''),
            'status':status,'format_code':code})
    return rows


def scan(sources,dictionary=None):
    cat=_load_dictionary(dictionary)
    rows=[]
    for src in sources:
        rows.extend(index_one(src,cat))
    return rows


def _out_csv(rows,target):
    target=Path(target);target.parent.mkdir(parents=True,exist_ok=True)
    with target.open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=FIELDS,extrasaction='ignore')
        writer.writeheader();writer.writerows(rows)


def write_index(sources,dictionary,out):
    rows=scan(sources,dictionary)
    root=Path(out)/'PS4_TSTRM_EXTRACTED';root.mkdir(parents=True,exist_ok=True)
    target=root/'TSTRM_INDEX.csv';_out_csv(rows,target)
    return {'output':str(root),'index':str(target),'count':len(rows),
            'message':f'Індекс PS4 TSTRM: {len(rows)} записів, {sum(x["status"]=="OK" for x in rows)} із фізичними блоками. CSV: {target}'}


TEXT_ASSET_TERMS=(
    'sign','text','letter','poster','plaque','notice','label','decal',
    'writing','inscription','graffiti','billboard','banner','panel',
    'print','font','glyph','title','logo','intro','splash','menu',
    'subtitle','typography','card','sticker','advert','warning')


def is_text_candidate(row):
    logical=str(row.get('source') or row.get('path') or '').lower()
    return any(x in logical for x in TEXT_ASSET_TERMS)


def _safe_directory(row):
    parts=str(row['path']).split('/texture2/',1)[-1].replace('\\','/').split('/')
    output=[]
    for item in parts[:-2]:
        if item in ('','.','..'): continue
        item=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',item).rstrip('. ')
        if item.upper().split('.')[0] in ('CON','PRN','AUX','NUL','COM1','LPT1'):
            item='_'+item
        output.append(item[:100])
    return output or ['unknown']


def _file_stem(row):
    parts=str(row['path']).split('/texture2/',1)[-1].split('/')
    logical=parts[-2] if len(parts)>1 else 'unnamed'
    ident=parts[-1] if parts else 'unknown'
    logical=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',logical).rstrip('. ')[:100]
    ident=re.sub(r'[^A-Za-z0-9_-]','_',ident).rstrip('. ')[:40]
    if not logical:logical='unnamed'
    if not ident:ident='unknown'
    return f'{logical}__{ident}'


def _base_path(root, row):
    result=root.joinpath(*_safe_directory(row), _file_stem(row))
    if os.name=='nt' and len(str(result))>235:
        digest=hashlib.sha1(row['path'].encode('utf-8')).hexdigest()[:12]
        result=root/'_LONG_PATHS'/f'{_file_stem(row)[:60]}_{digest}'
    return result


def _write_manifest(records, path):
    fields=list(FIELDS)+['result','raw_path','dds_path','png_path','sha256','error']
    with Path(path).open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore')
        writer.writeheader();writer.writerows(records)


def _mip_chain_size(width,height,fmt):
    fmt=fmt.upper()
    if fmt in ('DXT1','BC1','BC4'):
        bpb=8
    elif fmt in ('DXT3','BC2','DXT5','BC3','BC5'):
        bpb=16
    elif fmt == 'RGBA':
        bpb=None
    else:
        raise ValueError(f'Непідтримуваний формат: {fmt}')
    size=0; w=width; h=height
    while True:
        if bpb is None:
            size += w*h*4
        else:
            size += max(1,(w+3)//4)*max(1,(h+3)//4)*bpb
        if w==1 and h==1:
            break
        w=max(1,w//2); h=max(1,h//2)
    return size


def _top_mip_size(width,height,fmt):
    fmt=fmt.upper()
    if fmt in ('DXT1','BC1','BC4'):
        return max(1,(width+3)//4)*max(1,(height+3)//4)*8
    if fmt in ('DXT3','BC2','DXT5','BC3','BC5'):
        return max(1,(width+3)//4)*max(1,(height+3)//4)*16
    if fmt=='RGBA':
        return width*height*4
    raise ValueError(f'Непідтримуваний формат: {fmt}')


def _pack565(v):
    r=((v>>11)&31)*255//31
    g=((v>>5)&63)*255//63
    b=(v&31)*255//31
    return (r,g,b,255)


def _alpha_table(a0,a1):
    if a0>a1:
        vals=[a0,a1]
        vals += [((6-i)*a0+(1+i)*a1)//7 for i in range(6)]
        return vals
    vals=[a0,a1]
    vals += [((4-i)*a0+(1+i)*a1)//5 for i in range(4)]
    vals += [0,255]
    return vals


def _decode_bc1(data,width,height):
    out=bytearray(width*height*4)
    bw=max(1,(width+3)//4); bh=max(1,(height+3)//4)
    pos=0
    for by in range(bh):
        for bx in range(bw):
            c0,c1,bits=struct.unpack_from('<HHI',data,pos); pos+=8
            col0=_pack565(c0); col1=_pack565(c1)
            table=[col0,col1]
            if c0>c1:
                table.append(tuple((2*a+b)//3 for a,b in zip(col0,col1)))
                table.append(tuple((a+2*b)//3 for a,b in zip(col0,col1)))
            else:
                table.append(tuple((a+b)//2 for a,b in zip(col0,col1)))
                table.append((0,0,0,0))
            for py in range(4):
                for px in range(4):
                    x=bx*4+px; y=by*4+py
                    if x>=width or y>=height: continue
                    idx=(bits>>(2*(4*py+px)))&0x3
                    off=(y*width+x)*4; out[off:off+4]=bytes(table[idx])
    return bytes(out)


def _decode_bc2(data,width,height):
    out=bytearray(width*height*4)
    bw=max(1,(width+3)//4); bh=max(1,(height+3)//4)
    pos=0
    for by in range(bh):
        for bx in range(bw):
            alpha=data[pos:pos+8]; pos+=8
            c0,c1,bits=struct.unpack_from('<HHI',data,pos); pos+=8
            col0=_pack565(c0); col1=_pack565(c1)
            table=[col0,col1,
                   tuple((2*a+b)//3 for a,b in zip(col0,col1)),
                   tuple((a+2*b)//3 for a,b in zip(col0,col1))]
            alpha64=int.from_bytes(alpha,'little')
            for py in range(4):
                for px in range(4):
                    x=bx*4+px; y=by*4+py
                    if x>=width or y>=height: continue
                    ci=(bits>>(2*(4*py+px)))&0x3
                    a=((alpha64>>(4*(4*py+px)))&0xF)*17
                    r,g,b,_=table[ci]
                    off=(y*width+x)*4; out[off:off+4]=bytes((r,g,b,a))
    return bytes(out)


def _decode_bc3(data,width,height):
    out=bytearray(width*height*4)
    bw=max(1,(width+3)//4); bh=max(1,(height+3)//4)
    pos=0
    for by in range(bh):
        for bx in range(bw):
            a0,a1=data[pos],data[pos+1]
            abits=int.from_bytes(data[pos+2:pos+8],'little'); pos+=8
            c0,c1,bits=struct.unpack_from('<HHI',data,pos); pos+=8
            atable=_alpha_table(a0,a1)
            col0=_pack565(c0); col1=_pack565(c1)
            table=[col0,col1,
                   tuple((2*a+b)//3 for a,b in zip(col0,col1)),
                   tuple((a+2*b)//3 for a,b in zip(col0,col1))]
            for py in range(4):
                for px in range(4):
                    x=bx*4+px; y=by*4+py
                    if x>=width or y>=height: continue
                    ai=(abits>>(3*(4*py+px)))&0x7
                    ci=(bits>>(2*(4*py+px)))&0x3
                    r,g,b,_=table[ci]
                    a=atable[ai]
                    off=(y*width+x)*4; out[off:off+4]=bytes((r,g,b,a))
    return bytes(out)


def _decode_bc4_values(block):
    a0,a1=block[0],block[1]
    bits=int.from_bytes(block[2:8],'little')
    table=_alpha_table(a0,a1)
    vals=[]
    for i in range(16):
        vals.append(table[(bits>>(3*i))&0x7])
    return vals


def _decode_bc4(data,width,height):
    out=bytearray(width*height)
    bw=max(1,(width+3)//4); bh=max(1,(height+3)//4)
    pos=0
    for by in range(bh):
        for bx in range(bw):
            vals=_decode_bc4_values(data[pos:pos+8]); pos+=8
            for py in range(4):
                for px in range(4):
                    x=bx*4+px; y=by*4+py
                    if x>=width or y>=height: continue
                    out[y*width+x]=vals[4*py+px]
    return bytes(out)


def _decode_bc5(data,width,height):
    out=bytearray(width*height*4)
    bw=max(1,(width+3)//4); bh=max(1,(height+3)//4)
    pos=0
    for by in range(bh):
        for bx in range(bw):
            rvals=_decode_bc4_values(data[pos:pos+8]); gvals=_decode_bc4_values(data[pos+8:pos+16]); pos+=16
            for py in range(4):
                for px in range(4):
                    x=bx*4+px; y=by*4+py
                    if x>=width or y>=height: continue
                    rv=rvals[4*py+px]; gv=gvals[4*py+px]
                    nx=rv/127.5-1.0; ny=gv/127.5-1.0; nz=max(0.0,1.0-nx*nx-ny*ny)**0.5
                    b=int(round((nz+1.0)*127.5))
                    off=(y*width+x)*4; out[off:off+4]=bytes((rv,gv,b,255))
    return bytes(out)


def decode_top_mip_to_image(raw,width,height,fmt):
    from PIL import Image
    fmt=fmt.upper()
    top=raw[:_top_mip_size(width,height,fmt)]
    if fmt in ('DXT1','BC1'):
        return Image.frombytes('RGBA',(width,height),_decode_bc1(top,width,height))
    if fmt in ('DXT3','BC2'):
        return Image.frombytes('RGBA',(width,height),_decode_bc2(top,width,height))
    if fmt in ('DXT5','BC3'):
        return Image.frombytes('RGBA',(width,height),_decode_bc3(top,width,height))
    if fmt=='BC4':
        return Image.frombytes('L',(width,height),_decode_bc4(top,width,height))
    if fmt=='BC5':
        return Image.frombytes('RGBA',(width,height),_decode_bc5(top,width,height))
    if fmt=='RGBA':
        return Image.frombytes('RGBA',(width,height),top)
    raise ValueError(f'PNG preview not supported: {fmt}')


def _dds_header_bc(width,height,mips,fourcc,linear_size):
    flags=0x0002100F
    caps=0x401008
    pf_flags=0x4
    header=struct.pack('<I',124)
    header+=struct.pack('<I',flags)
    header+=struct.pack('<I',height)
    header+=struct.pack('<I',width)
    header+=struct.pack('<I',linear_size)
    header+=struct.pack('<I',0)
    header+=struct.pack('<I',mips)
    header+=b'\x00'*44
    header+=struct.pack('<I',32)
    header+=struct.pack('<I',pf_flags)
    header+=fourcc
    header+=struct.pack('<I',0)*5
    header+=struct.pack('<I',caps)
    header+=struct.pack('<I',0)*4
    return b'DDS '+header


def _dds_header_rgba(width,height,mips):
    flags=0x0002100F
    caps=0x401008
    pf_flags=0x41
    pitch=width*4
    header=struct.pack('<I',124)
    header+=struct.pack('<I',flags)
    header+=struct.pack('<I',height)
    header+=struct.pack('<I',width)
    header+=struct.pack('<I',pitch)
    header+=struct.pack('<I',0)
    header+=struct.pack('<I',mips)
    header+=b'\x00'*44
    header+=struct.pack('<I',32)
    header+=struct.pack('<I',pf_flags)
    header+=struct.pack('<I',0)
    header+=struct.pack('<I',32)
    header+=struct.pack('<I',0x00FF0000)
    header+=struct.pack('<I',0x0000FF00)
    header+=struct.pack('<I',0x000000FF)
    header+=struct.pack('<I',0xFF000000)
    header+=struct.pack('<I',caps)
    header+=struct.pack('<I',0)*4
    return b'DDS '+header


def build_dds(raw,width,height,fmt,mips=0):
    fmt=fmt.upper()
    mips=max(1,int(mips or 1))
    if fmt in ('DXT1','BC1'):
        return _dds_header_bc(width,height,mips,b'DXT1',max(1,(width+3)//4)*8)+raw
    if fmt in ('DXT3','BC2'):
        return _dds_header_bc(width,height,mips,b'DXT3',max(1,(width+3)//4)*16)+raw
    if fmt in ('DXT5','BC3'):
        return _dds_header_bc(width,height,mips,b'DXT5',max(1,(width+3)//4)*16)+raw
    if fmt=='BC4':
        return _dds_header_bc(width,height,mips,b'ATI1',max(1,(width+3)//4)*8)+raw
    if fmt=='BC5':
        return _dds_header_bc(width,height,mips,b'ATI2',max(1,(width+3)//4)*16)+raw
    if fmt=='RGBA':
        return _dds_header_rgba(width,height,mips)+raw
    raise ValueError(f'Непідтримуваний формат для DDS: {fmt}')


def _estimate_ready_bytes(rows, include_raw):
    total=0
    for r in rows:
        total += r['allocated_size']  # dds payload roughly same size + tiny header
        total += 256
        fmt=str(r['format']).upper()
        if fmt=='BC4':
            total += r['width']*r['height']
        else:
            total += r['width']*r['height']*4
        if include_raw:
            total += r['allocated_size']
    return total


def extract_all(sources, dictionary, out, requested_paths=None, progress=None,
                cancelled=None, overwrite=False, mode='raw', include_raw=None):
    sources=[Path(p).resolve() for p in sources]
    if not sources: raise ValueError('Додай хоча б один PS4 TSTRM PAK.')
    for p in sources:
        if not p.is_file(): raise FileNotFoundError(str(p))
    if len({p.name.casefold() for p in sources})!=len(sources):
        raise ValueError('Серед доданих PAK є однакові назви з різних тек. Обери один комплект архівів.')
    wanted=None if requested_paths is None else {str(x).strip().lower().removesuffix('.ndb') for x in requested_paths if str(x).strip()}
    if wanted is not None and not wanted:
        raise ValueError('Вибери хоча б один ресурс у каталозі.')
    cat=_load_dictionary(dictionary)
    rows=[]; archive_errors=[]
    for source in sources:
        try: rows.extend(index_one(source,cat))
        except Exception as exc: archive_errors.append({'pak':source.name,'error':str(exc)})
    if not rows:
        raise ValueError('Не знайдено жодного текстурного дескриптора. Перевір PAK і формат; помилки: '+repr(archive_errors[:4]))
    root=Path(out).expanduser().resolve()/('PS4_TSTRM_READY' if mode=='ready' else 'PS4_TSTRM_EXTRACTED')
    root.mkdir(parents=True,exist_ok=True)
    index=root/'TSTRM_INDEX.csv'; _out_csv(rows,index)
    candidates=root/'POSSIBLE_TEXT_SIGN_ASSETS.csv'; _out_csv([x for x in rows if is_text_candidate(x)], candidates)
    selected=[row.copy() for row in rows if wanted is None or row['path'].lower() in wanted]
    manifest=root/'TSTRM_EXPORT_MANIFEST.csv'
    pending=[r for r in selected if r['status']=='OK']
    total=len(pending)
    if mode=='ready' and include_raw is None:
        include_raw=False
    elif include_raw is None:
        include_raw=True
    remaining_bytes = _estimate_ready_bytes(pending, include_raw) if mode=='ready' else sum(r['allocated_size'] for r in pending)
    free=shutil.disk_usage(root).free; safety=64*1024*1024
    if free < remaining_bytes+safety:
        gib=lambda v:f'{v/(1024**3):.2f} ГіБ'
        raise OSError('Для експорту бракує місця на диску: потрібно приблизно '
                      f'{gib(remaining_bytes)} (+64 МіБ запасу), вільно {gib(free)}.')
    records=[]; completed=0; saved=0; skipped=0; failed=0; cancelled_flag=False
    by_file={p.name:[] for p in sources}
    for row in selected: by_file.setdefault(row['pak'],[]).append(row)
    for source in sources:
        if cancelled and cancelled(): cancelled_flag=True; break
        if not by_file.get(source.name): continue
        with source.open('rb') as stream:
            for row in by_file[source.name]:
                if cancelled and cancelled(): cancelled_flag=True; break
                row.update(result='',raw_path='',dds_path='',png_path='',sha256='',error='')
                if row['status']!='OK':
                    row.update(result='invalid_address',error=row['status']); records.append(row); failed+=1; continue
                base=_base_path(root/Path(source.name).stem,row)
                raw_path=Path(str(base)+'.raw')
                dds_path=Path(str(base)+'.dds')
                png_path=Path(str(base)+'.png')
                try:
                    base.parent.mkdir(parents=True,exist_ok=True)
                    stream.seek(row['offset'])
                    raw=stream.read(row['allocated_size'])
                    if len(raw)!=row['allocated_size']:
                        raise IOError('Даних у PAK менше, ніж заявлено в індексі')
                    row['sha256']=hashlib.sha256(raw).hexdigest()
                    if mode=='raw':
                        if overwrite or not raw_path.exists():
                            raw_path.write_bytes(raw); saved+=1
                        else: skipped+=1
                        row.update(result='exported',raw_path=str(raw_path.relative_to(root)))
                    else:
                        fmt=str(row['format']).strip().upper()
                        expected=_mip_chain_size(int(row['width']),int(row['height']),fmt)
                        if expected!=len(raw):
                            raise ValueError(f'Розмір блоку {len(raw)} не збігається з очікуваним {expected} для {fmt} {row["width"]}x{row["height"]}')
                        if include_raw and (overwrite or not raw_path.exists()):
                            raw_path.write_bytes(raw)
                            row['raw_path']=str(raw_path.relative_to(root))
                        elif include_raw and raw_path.exists():
                            row['raw_path']=str(raw_path.relative_to(root))
                        dds=build_dds(raw,int(row['width']),int(row['height']),fmt,row.get('mips') or 0)
                        if overwrite or not dds_path.exists():
                            dds_path.write_bytes(dds)
                        row['dds_path']=str(dds_path.relative_to(root))
                        try:
                            img=decode_top_mip_to_image(raw,int(row['width']),int(row['height']),fmt)
                            img.save(png_path)
                            row['png_path']=str(png_path.relative_to(root))
                            row['result']='ready'
                        except Exception as dec:
                            row['result']='dds_only'
                            row['error']=f'PNG: {dec}'[:500]
                        saved+=1
                except Exception as e:
                    row.update(result='error',error=str(e)[:500]); failed+=1
                records.append(row); completed+=1
                if progress and (completed==1 or completed%20==0 or completed==total):
                    progress(completed,total,source.name)
            if cancelled_flag: break
        _write_manifest(records,manifest)
    _write_manifest(records,manifest)
    observed={r['path'].lower() for r in selected}
    missing=sorted(wanted-observed) if wanted is not None else []
    summary={
        'archives':len(sources),'archive_errors':archive_errors,'indexed':len(rows),'matched':len(selected),
        'valid':total,'exported':saved,'skipped':skipped,'invalid_or_failed':failed,'cancelled':cancelled_flag,
        'dictionary_entries':len(cat),'missing_requested':missing,'manifest':str(manifest),'index':str(index),
        'candidates':str(candidates),'mode':mode,'include_raw':include_raw}
    summary_path=root/'TSTRM_SUMMARY.json'
    summary_path.write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    end_text=('Зупинено користувачем. ' if cancelled_flag else 'Готово. ')
    if mode=='ready':
        msg=(f'{end_text}PS4 TSTRM: {saved} ресурсів експортовано у DDS/PNG, '
             f'{failed} з помилками. Індекс: {len(rows)} записів із {len(sources)} PAK. '
             'PNG — це прев’ю верхнього mip-рівня; DDS зберігає повний блок текстури.')
    else:
        msg=(f'{end_text}PS4 TSTRM: {saved} RAW-файлів витягнуто, {failed} пропущено/з помилкою. '
             f'Індекс: {len(rows)} записів із {len(sources)} PAK. Це RAW, не готові PNG/DDS.')
    summary.update(output=str(root),message=msg)
    return summary


def extract(sources, dictionary, out, requested_paths, max_files=None, **kwargs):
    return extract_all(sources,dictionary,out,requested_paths=requested_paths,**kwargs)


def extract_ready_all(sources, dictionary, out, requested_paths=None, progress=None, cancelled=None,
                      overwrite=False, include_raw=False):
    return extract_all(sources,dictionary,out,requested_paths=requested_paths,progress=progress,
                       cancelled=cancelled,overwrite=overwrite,mode='ready',include_raw=include_raw)


def report_diagnostic_zip(path,out):
    import zipfile, io
    with zipfile.ZipFile(path) as z:
        report=json.loads(z.read('REPORT.json'))
        cat={}
        content_names=z.namelist()
        if 'DICTIONARY/TextureDictionaries_FIRST_256KB.bin' in content_names:
            b=z.read('DICTIONARY/TextureDictionaries_FIRST_256KB.bin').decode('utf-8-sig','replace')
            reader=csv.DictReader(io.StringIO(b),skipinitialspace=True)
            for x in reader:
                if x.get('path'):cat[x['path'].lower()]=x
        rows=[]
        for a in report['archives']:
            sub=f'SAMPLES/{a["file"]}/head_0x0.bin'
            if sub not in content_names:continue
            b=z.read(sub)
            for m in PATTERN.finditer(b):
                s=m.start();name=m.group(0)[:-5].decode('utf-8','replace')
                o=_num(b,s-0x38,'<Q');length=_num(b,s-0x30,'<I');fmt=_num(b,s-0x24,'<I')
                w=_num(b,s-0x18,'<I');h=_num(b,s-0x14,'<I')
                d=cat.get(name.lower(),{})
                rows.append({'pak':a['file'],'dictionary':d.get('dictionary',''),
                    'path':name,'source':d.get('source',''), 'offset':o,'allocated_size':length,
                    'format':d.get('format',f'0x{fmt:X}'),'width':w,'height':h,
                    'mips':d.get('mipCount',''),'catalog_size':d.get('size',''),'type':d.get('type',''),
                    'status':'OK' if 0<o and o+length<=a['size'] else 'ZERO_OFFSET' if o==0 else 'OUT_OF_BOUNDS'})
        _out_csv(rows,out)
        return rows

if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(description='Uncharted PS4 TSTRM extraction')
    p.add_argument('paks',nargs='+')
    p.add_argument('--dictionary',required=True)
    p.add_argument('--out',default='Uncharted-Output')
    p.add_argument('--index-only',action='store_true')
    p.add_argument('--all',action='store_true',help='Витягти всі доступні RAW з усіх PAK')
    p.add_argument('--ready-all',action='store_true',help='Експортувати всі доступні DDS/PNG з усіх PAK')
    p.add_argument('--overwrite',action='store_true')
    p.add_argument('--path',action='append',default=[],help='Exact CSV path (repeatable)')
    args=p.parse_args()
    if args.index_only:
        print(write_index(args.paks,args.dictionary,args.out)['message'])
    elif args.ready_all:
        print(extract_ready_all(args.paks,args.dictionary,args.out,overwrite=args.overwrite)['message'])
    elif args.all:
        print(extract_all(args.paks,args.dictionary,args.out,overwrite=args.overwrite)['message'])
    else:
        print(extract(args.paks,args.dictionary,args.out,args.path,overwrite=args.overwrite)['message'])
