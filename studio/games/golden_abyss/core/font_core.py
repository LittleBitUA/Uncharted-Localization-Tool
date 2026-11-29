#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Safe FNT0/PSP2TX02 tools for the Golden Abyss localization project.

FNT0 metrics and codepoint table; lossless GXT wrapper operations; optional
Pillow-based PNG conversion and Cyrillic atlas builder for BC3 GXT, including
PS Vita swizzle ordering and validated mipmap chains.
Unsupported formats are rejected rather than written speculatively.
"""
from __future__ import annotations
import csv
import math
import struct
from pathlib import Path

class Cancelled(Exception):
    """User cancelled a long texture operation."""


def _cancelled(event):
    if event is not None and event.is_set():
        raise Cancelled()


# Only visually identical Latin/Cyrillic forms can reuse original glyph
# coordinates and metrics exactly, including original black outline and kerning.
# This is more faithful than regenerating a similar shape from any TTF.
# NOT included: У/у. Cyrillic У/у differ from Latin Y/y in Albertus Nova
# (asymmetric arms, different tail), so they must be rendered from the TTF.
CYRILLIC_IDENTICAL_TO_LATIN = {
    'А':'A','В':'B','Е':'E','І':'I','К':'K','М':'M','Н':'H',
    'О':'O','Р':'P','С':'C','Т':'T','Х':'X',
    'а':'a','е':'e','і':'i','о':'o','р':'p','с':'c','х':'x',
}


# False (default): EVERY Ukrainian glyph is rendered from the user's TTF with the
# baked black outline, so the whole Cyrillic set has one consistent style.
# True: old behaviour, copy original Latin bitmaps for visually identical letters.
USE_ORIGINAL_LATIN_TWINS = False


# Pixels subtracted from the 'A'-derived baseline. 'A' bottom already includes the
# baked 1px outline; if generated glyphs sit 1px lower than Latin ones in
# PNG/UKRAINIAN, set this to 1.
BASELINE_OUTLINE_ADJUST = 0


def active_twins():
    return CYRILLIC_IDENTICAL_TO_LATIN if USE_ORIGINAL_LATIN_TWINS else {}


def split_native_twins(chars, sample_by_cp):
    # Return alias FNT0 entries and genuinely new TTF glyph names.
    reused=[];generated=[]
    if not USE_ORIGINAL_LATIN_TWINS:
        return reused,list(chars)
    for ch in chars:
        other=CYRILLIC_IDENTICAL_TO_LATIN.get(ch)
        original=sample_by_cp.get(ord(other)) if other else None
        if original is None:generated.append(ch)
        else:reused.append((ord(ch),bytearray(original)))
    return reused,generated

UKRAINIAN = ('АБВГҐДЕЄЖЗИІЇЙКЛМНОПРСТУФХЦЧШЩЬЮЯ'
             'абвгґдеєжзиіїйклмнопрстуфхцчшщьюя'
             '’ʼ«»„“—–…№₴')


def _pillow():
    try:
        from PIL import Image, ImageDraw, ImageFont
        return Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise RuntimeError('Для PNG і генерації українських гліфів потрібен Pillow. '
                           'Встановіть: py -3 -m pip install Pillow') from exc


def _validate_cp(cp):
    if not (0 <= cp <= 0x10ffff) or 0xd800 <= cp <= 0xdfff:
        raise ValueError(f'Некоректний Unicode: {cp:#x}')


def _font_parts(buf):
    if len(buf)<0x30 or buf[:4]!=b'FNT0':
        raise ValueError('Файл не містить заголовка FNT0')
    count=struct.unpack_from('<H',buf,6)[0]
    if not count or len(buf)!=0x30+count*14:
        raise ValueError('Непідтримувана структура FNT0 або невідповідна кількість записів')
    metrics=[bytearray(buf[0x30+i*10:0x30+(i+1)*10]) for i in range(count)]
    cps=list(struct.unpack_from('<%dI'%count,buf,0x30+count*10))
    for cp in cps:_validate_cp(cp)
    if len(set(cps))!=len(cps):
        raise ValueError('FNT0 містить повторні Unicode-коди: потрібна ручна перевірка')
    return buf[:0x30],metrics,cps


def read_font(path):
    _,metrics,cps=_font_parts(Path(path).read_bytes())
    rows=[]
    for i,(a,cp) in enumerate(zip(metrics,cps)):
        rows.append(dict(index=i,unicode='U+%04X'%cp,char=chr(cp),width=a[1],height=a[2],
            bearing_x=struct.unpack('b',a[3:4])[0],bearing_y=struct.unpack('b',a[4:5])[0],
            advance=a[5],atlas_x=struct.unpack_from('<H',a,6)[0],
            atlas_y=struct.unpack_from('<H',a,8)[0],raw_metrics=a.hex()))
    return rows


def coverage(font_path,chars=UKRAINIAN):
    rows=read_font(font_path);present={ord(r['char']) for r in rows}
    unique=''.join(dict.fromkeys(chars))
    missing=''.join(c for c in unique if ord(c) not in present)
    return {'total':len(rows),'required':len(unique),'present':len(unique)-len(missing),
            'missing':missing, 'codepoints':present}


def _write_fnt(header, metrics, cps, output):
    if not metrics or len(metrics)!=len(cps) or len(cps)>65535:
        raise ValueError('Некоректна кількість гліфів FNT0')
    if len(set(cps))!=len(cps):raise ValueError('Повторні Unicode-коди гліфів')
    for cp in cps:_validate_cp(cp)
    for a in metrics:
        if len(a)!=10:raise ValueError('Кожен гліф FNT0 повинен мати 10 байтів метрик')
    buf=bytearray(header)
    struct.pack_into('<H',buf,6,len(cps))
    for a in metrics:buf.extend(a)
    for cp in cps:buf.extend(struct.pack('<I',cp))
    out=Path(output);out.parent.mkdir(parents=True,exist_ok=True)
    if out.exists():raise FileExistsError(f'Вихідний шрифт уже існує: {out}')
    out.write_bytes(buf)
    # Prove exact structural round-trip for the created file.
    assert _font_parts(out.read_bytes())[2]==cps
    return out


def glyph_csv(font_path, csv_path):
    rows=read_font(font_path)
    out=Path(csv_path);out.parent.mkdir(parents=True,exist_ok=True)
    with out.open('w',encoding='utf-8-sig',newline='') as fp:
        writer=csv.DictWriter(fp,fieldnames=list(rows[0]))
        writer.writeheader();writer.writerows(rows)
    return len(rows)


def import_glyph_csv(font_path,csv_path,output):
    header,old_metrics,old_cps=_font_parts(Path(font_path).read_bytes())
    with Path(csv_path).open('r',encoding='utf-8-sig',newline='') as fp:
        rows=list(csv.DictReader(fp))
    if len(rows)!=len(old_cps):
        raise ValueError('CSV повинен містити стільки ж записів і в тому самому порядку, що й FNT0')
    metrics=[];cps=[]
    for i,row in enumerate(rows):
        if int(row['index'])!=i:raise ValueError(f'Змінено порядок рядків CSV: {i}')
        base=bytearray(old_metrics[i]);raw=bytes.fromhex(row['raw_metrics'])
        if raw!=bytes(base):raise ValueError('raw_metrics не можна змінювати в CSV')
        u=row['unicode'].strip();cp=int(u[2:],16) if u.lower().startswith('u+') else int(u,16)
        _validate_cp(cp)
        if row['char']!=chr(cp):raise ValueError(f'У рядку {i} символ не відповідає Unicode')
        for key,offset,minimum,maximum in [('width',1,0,255),('height',2,0,255),
                                           ('advance',5,0,255)]:
            n=int(row[key]);
            if not minimum<=n<=maximum:raise ValueError(f'{key}: вихід за межі')
            base[offset]=n
        for key,offset in [('bearing_x',3),('bearing_y',4)]:
            n=int(row[key]);
            if not -128<=n<=127:raise ValueError(f'{key}: вихід за межі')
            struct.pack_into('<b',base,offset,n)
        for key,offset in [('atlas_x',6),('atlas_y',8)]:
            n=int(row[key]);
            if not 0<=n<=65535:raise ValueError(f'{key}: вихід за межі')
            struct.pack_into('<H',base,offset,n)
        metrics.append(base);cps.append(cp)
    return _write_fnt(header,metrics,cps,output)


def _wrapped(path):
    b=Path(path).read_bytes()
    if len(b)<96 or b[:8]!=b'PSP2TX02' or b[32:36]!=b'GXT\0':
        raise ValueError('Очікується BSTEX (PSP2TX02) із GXT на зміщенні 32')
    return b


def extract(bstex,outfile):
    b=_wrapped(bstex)
    out=Path(outfile)
    if out.exists():raise FileExistsError(f'Вихідний файл уже існує: {out}')
    out.parent.mkdir(exist_ok=True,parents=True)
    out.write_bytes(b[32:]);return out


def repack(original,edited,outfile):
    src=_wrapped(original);new=Path(edited).read_bytes()
    if new[:4]!=b'GXT\0':raise ValueError('Змінений файл не є GXT')
    if len(new)!=len(src)-32:
        raise ValueError('Розмір GXT змінився: цей режим вимагає ідентичної довжини')
    # Validate the entire metadata region, not only the first 64 bytes.
    header_size=struct.unpack_from('<I',src,32+0x0c)[0]
    if not 0x40<=header_size<=len(new):raise ValueError('Непідтримуваний заголовок GXT')
    if new[:header_size]!=src[32:32+header_size]:
        raise ValueError('Змінена метаінформація GXT: дозволено змінювати лише текстурні байти')
    out=Path(outfile)
    if out.resolve()==Path(original).resolve():raise ValueError('Не можна перезаписати оригінал')
    if out.exists():raise FileExistsError(f'Вихідний файл уже існує: {out}')
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_bytes(src[:32]+new)
    return out


def gxt_info(bstex):
    src=_wrapped(bstex);gxt=src[32:]
    n,datastart,datasize=struct.unpack_from('<III',gxt,8)
    if n!=1:raise ValueError('PNG підтримується тільки для GXT з однією текстурою')
    if len(gxt)<0x40 or not (0x40<=datastart<=len(gxt)):
        raise ValueError('Пошкоджений GXT')
    offset,size,_,_,ttype,fmt=struct.unpack_from('<IIIIII',gxt,0x20)
    w,h=struct.unpack_from('<HH',gxt,0x38)
    mips=gxt[0x3c]
    if (fmt&0xff000000)!=0x87000000:
        raise ValueError('PNG-редактор підтримує лише BC3/DXT5 (0x87). Цей GXT має формат '+hex(fmt))
    if ttype not in (0,0x60):
        raise ValueError('Непідтримуваний тип текстури (SWIZZLED 0 або LINEAR 0x60)')
    if w<4 or h<4 or w%4 or h%4 or w>4096 or h>4096:
        raise ValueError('Непідтримувані розміри текстури GXT')
    if ttype==0 and ((w&(w-1)) or (h&(h-1))):
        raise ValueError('SWIZZLED GXT: підтримуються лише степеневі розміри 2')
    if not (1<=mips<=16):
        raise ValueError('Некоректна кількість mip-рівнів GXT')
    levels=[]; cursor=offset
    for i in range(mips):
        mw=max(1,w>>i);mh=max(1,h>>i)
        bw=max(1,(mw+3)//4);bh=max(1,(mh+3)//4)
        length=bw*bh*16
        levels.append(dict(level=i,width=mw,height=mh,offset=32+cursor,
                           size=length,block_width=bw,block_height=bh))
        cursor+=length
    if offset<datastart or offset+size>len(gxt) or size!=sum(l['size'] for l in levels) or cursor!=offset+size:
        raise ValueError('Некоректний розмір BC3 або невідома схема mip-рівнів: запис скасовано')
    return dict(width=w,height=h,offset=32+offset,size=levels[0]['size'],
                total_size=size,mips=mips,mip_levels=levels,format=fmt,type=ttype,
                block_width=w//4,block_height=h//4)

def _morton(x,y):
    out=0;bit=0
    while x or y:
        out|=(x&1)<<(2*bit)
        out|=(y&1)<<(2*bit+1)
        x>>=1;y>>=1;bit+=1
    return out


def _index(x,y,bw,bh,ttype):
    if ttype==0x60:return y*bw+x
    # Golden Abyss PS Vita BC3: Y bits precede X bits in the swizzled block index.
    # The older X-first version visibly scrambled both original font atlases.
    s=min(bw,bh)
    if bw>=bh:return (x//s)*s*s+_morton(y,x%s)
    return (y//s)*s*s+_morton(y%s,x)

def _rgb565(v):
    return (((v>>11)&31)*255//31,((v>>5)&63)*255//63,(v&31)*255//31)


def _bc3_decode(block):
    a0,a1=block[0],block[1]
    if a0>a1:alphas=[a0,a1]+[((7-i)*a0+i*a1)//7 for i in range(1,7)]
    else:alphas=[a0,a1]+[((5-i)*a0+i*a1)//5 for i in range(1,5)]+[0,255]
    abits=int.from_bytes(block[2:8],'little')
    c0,c1=struct.unpack_from('<HH',block,8)
    r0,g0,b0=_rgb565(c0);r1,g1,b1=_rgb565(c1)
    colors=[(r0,g0,b0),(r1,g1,b1),
           ((2*r0+r1)//3,(2*g0+g1)//3,(2*b0+b1)//3),
           ((r0+2*r1)//3,(g0+2*g1)//3,(b0+2*b1)//3)]
    cbits=struct.unpack_from('<I',block,12)[0]
    data=bytearray(64)
    for i in range(16):
        r,g,b=colors[(cbits>>(i*2))&3];a=alphas[(abits>>(i*3))&7]
        data[i*4:i*4+4]=bytes((r,g,b,a))
    return bytes(data)


def _bc3_encode(pixels):
    p=[pixels[i:i+4] for i in range(0,64,4)]
    aa=[v[3] for v in p];a0=max(aa);a1=min(aa)
    if a0>a1:pal=[a0,a1]+[((7-i)*a0+i*a1)//7 for i in range(1,7)]
    else:pal=[a0,a1]+[((5-i)*a0+i*a1)//5 for i in range(1,5)]+[0,255]
    bits=0
    for i,a in enumerate(aa):
        idx=min(range(8),key=lambda j:abs(a-pal[j]));bits|=idx<<(3*i)
    nonzero=[v for v in p if v[3]>=10] or p
    light=max(nonzero,key=lambda v:sum(v[:3]));dark=min(nonzero,key=lambda v:sum(v[:3]))
    def c565(v):return (v[0]*31//255)<<11|(v[1]*63//255)<<5|(v[2]*31//255)
    c0,c1=c565(light),c565(dark)
    if c0<c1:c0,c1=c1,c0
    if c0==c1:
        if c0<65535:c0+=1
        else:c1-=1
    r0,g0,b0=_rgb565(c0);r1,g1,b1=_rgb565(c1)
    cols=[(r0,g0,b0),(r1,g1,b1),
          ((2*r0+r1)//3,(2*g0+g1)//3,(2*b0+b1)//3),
          ((r0+2*r1)//3,(g0+2*g1)//3,(b0+2*b1)//3)]
    cbits=0
    for i,v in enumerate(p):
        idx=min(range(4),key=lambda j:sum((v[c]-cols[j][c])**2 for c in range(3)))
        cbits|=idx<<(i*2)
    return bytes((a0,a1))+bits.to_bytes(6,'little')+struct.pack('<HHI',c0,c1,cbits)


def _load_atlas(bstex,cancel=None):
    Image,_,_=_pillow()
    buf=_wrapped(bstex);info=gxt_info(bstex)
    w,h=info['width'],info['height']; bw=info['block_width'];bh=info['block_height']
    data=bytearray(w*h*4)
    for y in range(bh):
        _cancelled(cancel)
        for x in range(bw):
            off=info['offset']+_index(x,y,bw,bh,info['type'])*16
            tile=_bc3_decode(buf[off:off+16]);pixelx=x*4;pixely=y*4
            for row in range(4):
                start=((pixely+row)*w+pixelx)*4
                data[start:start+16]=tile[row*16:row*16+16]
    return Image.frombytes('RGBA',(w,h),bytes(data)),info


def export_png(bstex,png_path,cancel=None):
    im,info=_load_atlas(bstex,cancel)
    _cancelled(cancel)
    out=Path(png_path)
    if out.exists():raise FileExistsError(f'PNG уже існує: {out}')
    out.parent.mkdir(parents=True,exist_ok=True)
    im.save(out)
    return info


def _read_mip(src, level, ttype):
    Image,_,_=_pillow()
    mw,mh=level['width'],level['height']
    bw,bh=level['block_width'],level['block_height']
    data=bytearray(bw*bh*64)
    rw=bw*4
    for y in range(bh):
        for x in range(bw):
            off=level['offset']+_index(x,y,bw,bh,ttype)*16
            tile=_bc3_decode(src[off:off+16])
            for row in range(4):
                start=((y*4+row)*rw+x*4)*4
                data[start:start+16]=tile[row*16:row*16+16]
    return Image.frombytes('RGBA',(rw,bh*4),bytes(data)).crop((0,0,mw,mh))


def _patch_level(src,level,ttype,old_image,new_image,cancel=None):
    w,h=level['width'],level['height']
    bw,bh=level['block_width'],level['block_height']
    old=old_image.tobytes();new=new_image.tobytes();changed=0
    for by in range(bh):
        _cancelled(cancel)
        for bx in range(bw):
            o=bytearray();n=bytearray()
            for dy in range(4):
                y=by*4+dy
                for dx in range(4):
                    x=bx*4+dx
                    k=(y*w+x)*4 if x<w and y<h else None
                    o.extend(old[k:k+4] if k is not None else b'\0'*4)
                    n.extend(new[k:k+4] if k is not None else b'\0'*4)
            if o==n:continue
            off=level['offset']+_index(bx,by,bw,bh,ttype)*16
            src[off:off+16]=_bc3_encode(n)
            changed+=1
    return changed


def _write_atlas(bstex,edited_png,dest,cancel=None):
    Image,_,_=_pillow()
    original,info=_load_atlas(bstex,cancel)
    edited=Image.open(edited_png).convert('RGBA') if isinstance(edited_png,(str,Path)) else edited_png.convert('RGBA')
    if edited.size!=original.size:
        raise ValueError('PNG повинен мати той самий розмір, що й оригінальний GXT')
    src=bytearray(_wrapped(bstex));ttype=info['type']
    changed=_patch_level(src,info['mip_levels'][0],ttype,original,edited,cancel)
    if changed and info['mips']>1:
        # Preserve all untouched compressed mip blocks byte-for-byte. Regenerate only
        # regions that differ after BOX downscaling from the original/edited base.
        for level in info['mip_levels'][1:]:
            _cancelled(cancel)
            dim=(level['width'],level['height'])
            down_old=original.resize(dim,Image.Resampling.BOX)
            down_new=edited.resize(dim,Image.Resampling.BOX)
            if down_old.tobytes()==down_new.tobytes():continue
            previous=_read_mip(src,level,ttype)
            # No mandatory numpy dependency: modify pixels through Pillow directly.
            a=previous.load();o=down_old.load();n=down_new.load()
            for y in range(dim[1]):
                for x in range(dim[0]):
                    if o[x,y]!=n[x,y]:
                        a[x,y]=tuple(max(0,min(255,a[x,y][c]+n[x,y][c]-o[x,y][c])) for c in range(4))
            changed+=_patch_level(src,level,ttype,_read_mip(_wrapped(bstex),level,ttype),previous,cancel)
    _cancelled(cancel)
    out=Path(dest)
    if out.resolve()==Path(bstex).resolve():raise ValueError('Не можна перезаписати оригінал')
    if out.exists():raise FileExistsError(f'Вихідний BSTEX уже існує: {out}')
    out.parent.mkdir(parents=True,exist_ok=True)
    out.write_bytes(src)
    if gxt_info(out)!=info:raise RuntimeError('Метадані GXT змінилися після запису')
    return changed

def import_png(bstex,png_path,dest,cancel=None):
    return _write_atlas(bstex,png_path,dest,cancel)


def matching_pixel_size(font_path, ttf_path):
    """Fit the selected TTF to the original glyph boxes.

    Calibrates against the glyphs exactly as they will be rendered (emboldening and
    baked 1px outline included), not against raw TTF bboxes; the old bbox+2 formula
    produced letters ~1-2px taller than the originals.
    """
    _, _, ImageFont = _pillow()
    rows = {r['char']: r for r in read_font(font_path)}
    checks = 'AEHMOTVZaceghnosx0358'
    chars = [ch for ch in checks if ch in rows]
    if len(chars) < 8:
        raise ValueError('Недостатньо опорних оригінальних символів для калібрування TTF')
    sizes = []
    for size in range(12, 45):
        font = ImageFont.truetype(str(ttf_path), size)
        height_diff = 0.0
        width_diff = 0.0
        used = 0
        for ch in chars:
            try:
                glyph, _, _ = render_native_glyph(font, ch, 0, size)
            except ValueError:
                continue
            height_diff += abs(glyph.height - rows[ch]['height'])
            width_diff += abs(glyph.width - rows[ch]['width'])
            used += 1
        if used < 8:
            continue
        # Height is critical to match the atlas style, then widths.
        sizes.append((height_diff / used, size))
    if not sizes:
        raise ValueError('Не вдалося підібрати розмір TTF')
    return min(sizes)[1]


def native_advance_scale(metrics, cps, font):
    """Read authentic FNT0 Latin spacing, rather than invent Cyrillic advances."""
    from statistics import median
    by_cp = {cp:a for cp,a in zip(cps,metrics)}
    anchors='ABCEHIMNOSTUVWXYZabcdefghijklnopqrstuvwxyz0123456789'
    ratios=[]
    for ch in anchors:
        entry=by_cp.get(ord(ch))
        if entry is None: continue
        measured=font.getlength(ch)
        if measured > 0.5 and entry[5] > 0:
            ratios.append(entry[5]/measured)
    return min(1.28,max(0.6,median(ratios) if ratios else 1.0))


# Stem emboldening in pixels added on EACH side of every stroke; fractions allowed
# (rendered 4x supersampled). 0 = TTF as designed; v30 used 1.0 (far too heavy),
# v31 used 0 (too thin vs. the game's bold face). Tunable from the Studio tab.
BOLD_STROKE_PX = 0.25
# Alpha cut-off for crisp (non-blurred) edges like the original pixel-hard outline.
EDGE_THRESHOLD = 128
# Width (in alpha units) of the soft ramp around the threshold. 0 = hard binary edges
# (jagged), ~48 = ~1px antialiasing like the original atlas glyph fills.
EDGE_SOFT = 128
# Opacity of the baked black outline (the game's face shows a subtle, smooth outline).
OUTLINE_ALPHA = 0.65
SUPERSAMPLE = 4


def render_native_glyph(font, char, baseline, pixel_size, outline_px=1, font_weight=None, x_scale=1.0):
    """Rasterize TTF into original Golden Abyss's RGBA glyph style.

    Original BSTEX glyphs contain an opaque *black* 1px outline AND white fill,
    both baked into the texture RGB. The glyph is drawn 4x supersampled so that
    sub-pixel emboldening (BOLD_STROKE_PX) is possible, then reduced and
    thresholded to crisp pixels. Returns glyph pixels and baseline-relative bearings.
    """
    from PIL import ImageFilter
    Image,ImageDraw,_ = _pillow()
    if outline_px != 1:
        raise ValueError('Перевірене оригінальне обведення: 1 px')
    ss=SUPERSAMPLE
    big=font.font_variant(size=pixel_size*ss)
    stroke=max(0,round(BOLD_STROKE_PX*ss))
    W=pixel_size*5+32;H=pixel_size*5+32
    ox=pixel_size+16;oy=pixel_size*3
    scratch=Image.new('L',(W*ss,H*ss),0)
    ImageDraw.Draw(scratch).text((ox*ss,oy*ss),char,font=big,fill=255,anchor='ls',
                                 stroke_width=stroke,stroke_fill=255)
    small=scratch.resize((W,H),Image.BOX)
    content=small.getbbox()
    if not content:raise ValueError('Порожній символ у TTF: '+repr(char))
    tight=small.crop(content)
    padding=3
    # Horizontal fit to the original proportions; height is NOT touched.
    if abs(x_scale-1.0)>0.02:
        tight=tight.resize((max(1,round(tight.width*x_scale)),tight.height),Image.LANCZOS)
    mask=Image.new('L',(tight.width+2*padding,tight.height+2*padding),0)
    mask.paste(tight,(padding,padding))
    lo=EDGE_THRESHOLD-EDGE_SOFT;hi=EDGE_THRESHOLD+EDGE_SOFT
    if EDGE_SOFT>0:
        white=mask.point(lambda v:0 if v<=lo else 255 if v>=hi else int((v-lo)*255/(hi-lo)))
    else:
        white=mask.point(lambda v:255 if v>=EDGE_THRESHOLD else 0)
    # Outline: any pixel touching coverage becomes solid black (crisp 1px ring).
    halo=white.filter(ImageFilter.MaxFilter(3)).point(lambda v:int(min(255,v*3)*OUTLINE_ALPHA))
    result=Image.new('RGBA',mask.size,(0,0,0,0))
    result.paste((0,0,0,255),(0,0,mask.width,mask.height),halo)
    face=Image.new('RGBA',mask.size,(255,255,255,0));face.putalpha(white)
    result.alpha_composite(face)
    outline_box=result.getbbox()
    if not outline_box:raise ValueError('Контур TTF порожній: '+repr(char))
    bearing_x=round((content[0]-ox)*x_scale)-padding+outline_box[0]
    bearing_y=baseline+(content[1]-oy)-padding+outline_box[1]
    glyph=result.crop(outline_box)
    if not (0<glyph.width<=255 and 0<glyph.height<=255):
        raise ValueError('Гліф виходить за допустимий діапазон BSFNT: '+char)
    if not -128<=bearing_x<=127 or not -128<=bearing_y<=127:
        raise ValueError('Зміщення гліфа не вміщуються у FNT0: '+char)
    return glyph,bearing_x,bearing_y


def build_ukrainian(font_path,bstex,ttf_path,out_font,out_tex,pixel_size=24,chars=UKRAINIAN,cancel=None):
    """Add missing chars using a user-supplied TTF into demonstrably empty atlas rows.

    This modifies texture/metrics, NOT the game's font renderer. Console acceptance
    is unverified, so files are written only to fresh destination paths.
    """
    Image,ImageDraw,ImageFont=_pillow()
    out_font=Path(out_font);out_tex=Path(out_tex)
    if out_font.resolve()==Path(font_path).resolve() or out_tex.resolve()==Path(bstex).resolve():
        raise ValueError('Не можна перезаписати оригінальні файли')
    if out_font.exists() or out_tex.exists():
        raise FileExistsError('Вихідні файли вже існують; оберіть порожню папку')
    if not 8<=pixel_size<=80:raise ValueError('Розмір TTF: 8–80 пікселів')
    header,metrics,cps=_font_parts(Path(font_path).read_bytes())
    image,info=_load_atlas(bstex,cancel);w,h=image.size
    for a in metrics:
        gx,gy=struct.unpack_from('<HH',a,6)
        if gx+a[1]>w or gy+a[2]>h:
            raise ValueError('Метрики існуючих гліфів виходять за межі текстури')
    cps_set=set(cps)
    wanted=[c for c in dict.fromkeys(chars) if ord(c) not in cps_set]
    if not wanted:return {'added':0,'missing':''}
    try:ttf=ImageFont.truetype(str(ttf_path),pixel_size)
    except OSError as exc:raise ValueError('Не вдалося відкрити TTF/OTF') from exc
    # Allocate only below original glyph rectangles. Never touch original pixels.
    y=(max(struct.unpack_from('<H',a,8)[0]+a[2]+2 for a in metrics)+3)//4*4
    x=2;row_h=0;placements=[]
    sample_by_cp={cp:bytearray(a) for cp,a in zip(cps,metrics)}
    reused, wanted = split_native_twins(wanted, sample_by_cp)
    # FNT0 bearing_y is measured down from the line top. Use TTF's actual
    # baseline-relative bbox, not the position of an unrelated A/a glyph.
    baseline_anchor = sample_by_cp.get(ord('A')) or sample_by_cp.get(ord('a'))
    baseline = (struct.unpack('b',baseline_anchor[4:5])[0] + baseline_anchor[2]) if baseline_anchor else 0
    baseline -= BASELINE_OUTLINE_ADJUST
    missing_glyph=ttf.getmask('\u0378')
    spacing_scale=native_advance_scale(metrics,cps,ttf)
    for ch in wanted:
        _cancelled(cancel)
        char_mask=ttf.getmask(ch)
        if char_mask.size==missing_glyph.size and bytes(char_mask)==bytes(missing_glyph):
            raise ValueError(f'TTF не містить українського символу {ch!r}')
        glyph,bx,by=render_native_glyph(ttf,ch,baseline,pixel_size,x_scale=min(1.1,max(0.6,spacing_scale)))
        gw,gh=glyph.size
        needw=gw+4;needh=gh+4
        if x+needw>w:x=2;y+=row_h;row_h=0
        if y+needh>h:raise ValueError(f'Немає вільного місця для {ch}: потрібен більший атлас. '
                                       'Додавання скасоване; оригінали не змінено.')
        region=image.crop((x,y,x+needw,y+needh)).getchannel('A')
        if region.getextrema()[1]>6:
            raise ValueError('У запланованій ділянці атласу вже є пікселі. '
                             'Автоматичне малювання скасовано, щоб їх не пошкодити.')
        placements.append((ch,x+2,y+2,glyph,gw,gh,bx,by))
        x+=needw;row_h=max(row_h,needh)
    image=image.copy()
    for ch,gx,gy,glyph,gw,gh,bx,by in placements:
        _cancelled(cancel)
        image.alpha_composite(glyph,(gx,gy))
        cp=ord(ch)
        fallback=sample_by_cp.get(ord('a' if ch.islower() else 'A'),metrics[0])
        entry=bytearray(fallback)
        entry[1]=gw;entry[2]=gh
        struct.pack_into('<bb',entry,3,bx,by)
        entry[5]=min(255,max(1,round(ttf.getlength(ch)*spacing_scale)))
        struct.pack_into('<HH',entry,6,gx,gy)
        metrics.append(entry);cps.append(cp)
    for cp,entry in reused:
        cps.append(cp);metrics.append(entry)
    # Original FNT0 entries are strictly ordered by codepoint; preserve this
    # invariant because the game's lookup implementation is not yet verified.
    sorted_pairs=sorted(zip(cps,metrics),key=lambda pair:pair[0])
    cps=[cp for cp,_ in sorted_pairs]
    metrics=[met for _,met in sorted_pairs]
    # Prepare all output bytes first; only then create files.
    out_font.parent.mkdir(parents=True,exist_ok=True)
    out_tex.parent.mkdir(parents=True,exist_ok=True)
    try:
        # Texture first; if font writing fails clean it up.
        changed=_write_atlas(bstex,image,out_tex,cancel)
        try:_write_fnt(header,metrics,cps,out_font)
        except BaseException:
            out_tex.unlink(missing_ok=True)
            raise
    except BaseException:
        out_font.unlink(missing_ok=True)
        out_tex.unlink(missing_ok=True)
        raise
    return {'added':len(placements)+len(reused),'reused_native_glyphs':len(reused),'generated_glyphs':len(placements),
            'changed_blocks':changed,'total':len(cps),
            'missing':'','width':w,'height':h}
