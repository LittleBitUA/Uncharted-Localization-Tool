#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Experimental GXT/BSFNT glyph augmentation for Golden Abyss / Nativ.

Expands the BC3 256x256 GXT to 512x512 only if required, preserves original
font glyphs, existing metrics and original BC3 blocks when fully contained.
This is a *test* of the game's acceptance of changed atlas dimensions,
NOT a documented or validated Nativ feature.
"""
from __future__ import annotations
import hashlib
import math
import struct
from pathlib import Path
from . import font_core as f

class FontExtensionError(RuntimeError): pass


def _generate_mips(original_path, final_image, target, dimension=512):
    Image,_,_ = f._pillow()
    orig=Path(original_path)
    old=f._wrapped(orig)
    info=f.gxt_info(orig)
    old_gxt=old[32:]
    if not (info['width']==info['height']==256 and info['type']==0):
        raise FontExtensionError('Розширення підтримує лише вихідний SWIZZLED BC3 256×256')
    if dimension not in (512,1024):raise FontExtensionError('Недопустимий розмір атласу')
    if final_image.size!=(dimension,dimension):raise FontExtensionError('Розмір PNG не збігається')
    number=int(math.log2(dimension))+1
    original_blocks={}
    for lv in info['mip_levels']:
        original_blocks[lv['level']]=lv
    body=bytearray()
    for i in range(number):
        w=max(1,dimension>>i);h=w
        bw=max(1,(w+3)//4);bh=bw
        level_img=final_image.resize((w,h),Image.Resampling.BOX) if i else final_image
        rgba=level_img.tobytes()
        blocks=bytearray(bw*bh*16)
        old_lv=original_blocks.get(i)
        old_mw=old_lv['width'] if old_lv else 0
        old_mh=old_lv['height'] if old_lv else 0
        for y in range(bh):
            for x in range(bw):
                new_block_off=f._index(x,y,bw,bh,0)*16
                if old_lv and (x+1)*4<=old_mw and (y+1)*4<=old_mh:
                    old_off=old_lv['offset']+f._index(x,y,old_lv['block_width'],old_lv['block_height'],0)*16
                    block=old[old_off:old_off+16]
                else:
                    pixels=bytearray()
                    for dy in range(4):
                        for dx in range(4):
                            px=x*4+dx;py=y*4+dy
                            if px>=w or py>=h:pixels.extend((0,0,0,0))
                            else:
                                k=(py*w+px)*4
                                pixels.extend(rgba[k:k+4])
                    block=f._bc3_encode(bytes(pixels))
                blocks[new_block_off:new_block_off+16]=block
        body.extend(blocks)
    wrapper=bytearray(old[:32]);gxt=bytearray(old_gxt[:64])
    struct.pack_into('<I',wrapper,8,len(body))
    struct.pack_into('<I',gxt,0x10,len(body))
    struct.pack_into('<I',gxt,0x24,len(body))
    struct.pack_into('<HH',gxt,0x38,dimension,dimension)
    gxt[0x3c]=number
    result=bytes(wrapper)+bytes(gxt)+bytes(body)
    if len(result)!=96+len(body):raise FontExtensionError('Помилкова довжина GXT')
    dest=Path(target)
    if dest.exists():raise FileExistsError(f'Результат уже існує: {dest}')
    dest.parent.mkdir(exist_ok=True,parents=True)
    dest.write_bytes(result)
    try:
        check=f.gxt_info(dest)
        if (check['width'],check['height'],check['mips'])!=(dimension,dimension,number):
            raise FontExtensionError('Невідповідна структура після запису GXT')
        # Proven bit-exact retention of all original BC3 blocks fully contained.
        changed=dest.read_bytes()
        for lv in info['mip_levels']:
            i=lv['level']
            new_lv=check['mip_levels'][i]
            for yy in range(max(1,lv['height']//4) if lv['height']>=4 else 0):
                for xx in range(max(1,lv['width']//4) if lv['width']>=4 else 0):
                    a=lv['offset']+f._index(xx,yy,lv['block_width'],lv['block_height'],0)*16
                    b=new_lv['offset']+f._index(xx,yy,new_lv['block_width'],new_lv['block_height'],0)*16
                    if old[a:a+16]!=changed[b:b+16]:
                        raise FontExtensionError(f'Змінено оригінальний BC3-блок: рівень {i}, {xx},{yy}')
    except BaseException:
        dest.unlink(missing_ok=True);raise
    return check


def build_extended_font(font_path,bstex,ttf_path,out_font,out_tex,
                        pixel_size=24,chars=f.UKRAINIAN,preview_png=None):
    """Grow default atlas for Ukrainian translation, retain all previous glyphs.

    No game runtime hook is made. Native PC compatibility requires testing.
    """
    Image,ImageDraw,ImageFont=f._pillow()
    orig_font=Path(font_path);orig_tex=Path(bstex);out_font=Path(out_font);out_tex=Path(out_tex)
    for src,dst in ((orig_font,out_font),(orig_tex,out_tex)):
        if src.resolve()==dst.resolve():raise FontExtensionError('Не можна перезаписувати вихідні шрифти')
        if dst.exists():raise FileExistsError(f'Вихідний файл уже існує: {dst}')
    header,metrics,cps=f._font_parts(orig_font.read_bytes())
    original,cfg=f._load_atlas(orig_tex)
    if original.size!=(256,256):raise FontExtensionError('Очікується оригінальний атлас 256×256')
    missing=[c for c in dict.fromkeys(chars) if ord(c) not in set(cps)]
    if not missing:
        return {'added':0,'dimensions':original.size,'unchanged':True}
    font=ImageFont.truetype(str(ttf_path),int(pixel_size))
    missing_mask=font.getmask('\u0378')
    new=Image.new('RGBA',(512,512),(0,0,0,0));new.alpha_composite(original,(0,0))
    glyph_samples={cp:bytearray(a) for cp,a in zip(cps,metrics)}
    reused,missing=f.split_native_twins(missing,glyph_samples)
    spacing_scale=f.native_advance_scale(metrics,cps,font)
    anchor=glyph_samples.get(ord('A')) or glyph_samples.get(ord('a'))
    baseline=(struct.unpack('b',anchor[4:5])[0]+anchor[2]) if anchor else 0-f.BASELINE_OUTLINE_ADJUST
    cursor_x=260;cursor_y=4;row_height=0
    placements=[]
    for ch in missing:
        actual_mask=font.getmask(ch)
        if actual_mask.size==missing_mask.size and bytes(actual_mask)==bytes(missing_mask):
            raise FontExtensionError('Відсутній символ у TTF: '+ch)
        glyph,bearing_x,bearing_y=f.render_native_glyph(font,ch,baseline,pixel_size,x_scale=min(1.1,max(0.6,spacing_scale)))
        gw,gh=glyph.size
        needed_width=gw+4;needed_height=gh+4
        if cursor_x+needed_width>508:
            cursor_x=260;cursor_y+=row_height;row_height=0
        if cursor_y+needed_height>508:
            raise FontExtensionError('Атлас 512×512 не вмістив усі символи; збірку скасовано')
        xx=cursor_x+2;yy=cursor_y+2
        new.alpha_composite(glyph,(xx,yy))
        fallback=glyph_samples.get(ord('a' if ch.islower() else 'A')) or metrics[0]
        a=bytearray(fallback)
        a[1]=gw;a[2]=gh
        struct.pack_into('<bb',a,3,bearing_x,bearing_y)
        a[5]=max(1,min(255,round(font.getlength(ch)*spacing_scale)))
        struct.pack_into('<HH',a,6,xx,yy)
        placements.append((ord(ch),a))
        cursor_x+=needed_width;row_height=max(row_height,needed_height)
    combined=sorted(list(zip(cps,metrics))+reused+placements,key=lambda pair:pair[0])
    new_cps=[cp for cp,a in combined];new_metrics=[a for cp,a in combined]
    out_tex.parent.mkdir(parents=True,exist_ok=True)
    try:
        texture_info=_generate_mips(orig_tex,new,out_tex)
        try:
            f._write_fnt(header,new_metrics,new_cps,out_font)
            orig_by_cp={cp:bytes(m) for cp,m in zip(cps,metrics)}
            _,generated_mets,generated_cps=f._font_parts(out_font.read_bytes())
            gen_by_cp={cp:bytes(m) for cp,m in zip(generated_cps,generated_mets)}
            if any(gen_by_cp.get(cp)!=mt for cp,mt in orig_by_cp.items()):
                raise FontExtensionError('Змінено вихідні метрики; результат відкинуто')
        except BaseException:
            out_font.unlink(missing_ok=True);raise
        if preview_png:
            preview=Path(preview_png)
            preview.parent.mkdir(parents=True,exist_ok=True)
            new.save(preview)
    except BaseException:
        out_tex.unlink(missing_ok=True);out_font.unlink(missing_ok=True);raise
    return {'added':len(missing)+len(reused),'reused_native_glyphs':len(reused),
            'generated_glyphs':len(missing),'dimensions':new.size,'glyphs':len(new_cps),
            'font_digest':hashlib.sha256(out_font.read_bytes()).hexdigest(),
            'texture_digest':hashlib.sha256(out_tex.read_bytes()).hexdigest(),
            'mips':texture_info['mips']}
