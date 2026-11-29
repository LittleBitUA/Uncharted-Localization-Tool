@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
  py -3 Uncharted_Studio_Collection_v2.1_PS4_TSTRM_BULK.py
) else (
  python Uncharted_Studio_Collection_v2.1_PS4_TSTRM_BULK.py
)
if errorlevel 1 pause
