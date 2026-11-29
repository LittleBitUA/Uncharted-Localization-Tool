@echo off
rem Перезбирає GA_UA_Installer.exe з installer_src. Потрібен .NET SDK 10+.
cd /d "%~dp0installer_src"
dotnet publish -c Release -r win-x64 -o ..\_publish || exit /b 1
copy /y ..\_publish\GA_UA_Installer.exe ..\GA_UA_Installer.exe >nul
rmdir /s /q ..\_publish bin obj 2>nul
echo Готово: %~dp0GA_UA_Installer.exe
