@echo off
setlocal
chcp 65001 >nul
echo Education Knowledge Base - Connect your chat app
echo 1. WorkBuddy
echo 2. DeepSeek Harness
echo 3. Exit
choice /c 123 /n /m "Select: "
if errorlevel 3 exit /b 0
if errorlevel 2 (set "kbClient=DSH") else (set "kbClient=WorkBuddy")
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Connect.ps1" -Client "%kbClient%" -HumanReadable
set "kbResult=%errorlevel%"
pause
exit /b %kbResult%
