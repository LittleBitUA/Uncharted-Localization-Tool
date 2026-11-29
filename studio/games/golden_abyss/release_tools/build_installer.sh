#!/bin/sh
# Перезбирає GA_UA_Installer.exe (Windows x64, один файл, без залежностей) з installer_src.
# Потрібен .NET SDK 10+ (працює на macOS, Linux і Windows).
set -e
cd "$(dirname "$0")/installer_src"
dotnet publish -c Release -r win-x64 -o ../_publish
cp ../_publish/GA_UA_Installer.exe ../GA_UA_Installer.exe
rm -rf ../_publish bin obj
echo "Готово: $(cd .. && pwd)/GA_UA_Installer.exe"
