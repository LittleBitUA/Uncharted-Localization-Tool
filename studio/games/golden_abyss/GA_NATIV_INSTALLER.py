#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""End-user stand-alone installer (Python stdlib only) for GA Nativ delta releases."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ga_nativ_delta import PATCH_NAME, apply_patch, patch_info, sha256_file


def find_gamedata() -> list:
    """Шукає gamedata.bin у бібліотеці Project Nativ (як і GA_UA_Installer.exe)."""
    roots = [os.getenv(k, '').strip() for k in ('NATIV_LIBRARY', 'ATIV_DUMP')]
    local = os.getenv('LOCALAPPDATA', '').strip() or str(Path.home() / 'AppData' / 'Local')
    roots.append(str(Path(local) / 'ProjectNativ' / 'Nativ' / 'library'))
    found = []
    for root in filter(None, roots):
        base = Path(root) / 'decrypted' / 'PCSA00029'
        if not base.is_dir():
            continue
        for file in sorted(base.rglob('gamedata.bin')):
            if file.is_file() and not file.is_symlink() and file.resolve() not in found:
                found.append(file.resolve())   # resolve(): recomp/fs/app0 is a junction to the same app0
    # Separate real copies: the recompiled game reads <recomp>/fs/app0 (Nativ runtime/core/io.c).
    runtime = [f for f in found if 'recomp/fs/app0/' in f.as_posix().casefold()]
    return runtime or found


def install(target: str) -> str:
    current = Path(target).expanduser().resolve()
    if not current.is_file() or current.is_symlink() or current.name.casefold() != 'gamedata.bin':
        raise ValueError('Оберіть справжній файл gamedata.bin з Project Nativ.')
    here = Path(sys.executable if getattr(sys, 'frozen', False) else __file__).resolve().parent
    patch = next((p for p in (here / PATCH_NAME, here.parent / PATCH_NAME) if p.is_file()), here / PATCH_NAME)
    if not patch.is_file():
        raise FileNotFoundError('Патч не знайдено поруч із інсталятором: '+str(patch))
    info = patch_info(patch)
    actual_sha = sha256_file(current)
    if actual_sha == info['patched_sha256']:
        return 'Цей патч уже встановлений. Жодних змін не внесено.'
    if actual_sha != info['base_sha256']:
        raise ValueError('Версія gamedata.bin несумісна з патчем або вже змінена. SHA-256 не збігається — встановлення скасоване.')
    usage = shutil.disk_usage(current.parent)
    required = info['base_bytes'] + info['patched_bytes'] + 128 * 1024 * 1024
    if usage.free < required:
        raise OSError(f'Недостатньо місця для резервної копії та нового архіву: потрібно {required / 2**30:.2f} ГіБ.')
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')
    backup = current.with_name(f'gamedata.bin.UA_PREVIOUS_{stamp}.bak')
    staged = current.with_name(f'gamedata.bin.UA_NEW_{stamp}.tmp')
    if backup.exists() or staged.exists():
        raise FileExistsError('Службові файли з таким ім’ям уже існують.')
    try:
        apply_patch(current, patch, staged)
        with backup.open('xb') as copy, current.open('rb') as original:
            shutil.copyfileobj(original, copy, length=4*1024*1024)
            copy.flush(); os.fsync(copy.fileno())
        if sha256_file(backup) != info['base_sha256']:
            raise IOError('Не вдалося перевірити резервну копію перед заміною.')
        os.replace(staged, current)
        if sha256_file(current) != info['patched_sha256']:
            # Unexpected post-write issue; restore only if the known backup is intact.
            shutil.copy2(backup, current)
            raise IOError('Контрольна перевірка після заміни не пройдена; копію відновлено.')
        return f'Українізатор установлено.\nАрхів: {current}\nРезервна копія: {backup}\nSHA-256: {info["patched_sha256"]}'
    finally:
        staged.unlink(missing_ok=True)


def gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    root = tk.Tk()
    root.title('Uncharted: Golden Abyss — встановлення української локалізації')
    root.geometry('780x230')
    root.minsize(690, 220)
    frame = ttk.Frame(root, padding=18)
    frame.pack(fill='both', expand=True)
    found = find_gamedata()
    path = tk.StringVar(value=str(found[0]) if found else '')
    ttk.Label(frame, text=('Гру знайдено в бібліотеці Project Nativ. Перевірте шлях і натисніть «Встановити».' if found
                           else 'Виберіть gamedata.bin зі своєї бібліотеки Project Nativ.')).pack(anchor='w', pady=(0, 12))
    row = ttk.Frame(frame); row.pack(fill='x')
    ttk.Entry(row, textvariable=path).pack(side='left', fill='x', expand=True)
    def browse():
        selected = filedialog.askopenfilename(title='Файл гри у Nativ', filetypes=[('gamedata.bin', '*.bin'), ('Усі файли', '*.*')])
        if selected: path.set(selected)
    ttk.Button(row, text='Вибрати…', command=browse).pack(side='left', padx=(8, 0))
    ttk.Label(frame, text='Увага: перед установленням закрийте гру та Project Nativ.\nПрограма перевіряє оригінал і робить резервну копію.', wraplength=730).pack(anchor='w', pady=12)
    def go():
        if not messagebox.askyesno('Підтвердження', 'Гру та Project Nativ закрито?\nУстановити українізатор з резервною копією?'):
            return
        root.configure(cursor='watch'); root.update_idletasks()
        try: messagebox.showinfo('Результат', install(path.get()))
        except Exception as exc: messagebox.showerror('Помилка', str(exc))
        finally: root.configure(cursor='')
    ttk.Button(frame, text='Встановити українізатор', command=go).pack(anchor='e', pady=(2, 0))
    root.mainloop()


def main():
    parser = argparse.ArgumentParser(description='Uncharted: Golden Abyss Project Nativ український патч')
    parser.add_argument('gamedata', nargs='?', help='Шлях до gamedata.bin; якщо опущено — графічне вікно')
    args = parser.parse_args()
    if args.gamedata:
        try: print(install(args.gamedata))
        except Exception as exc: print('Помилка:', exc, file=sys.stderr); sys.exit(2)
    else:
        gui()


if __name__ == '__main__':
    main()
