@echo off
rem Abre o app completo do Jarvis (ele precisa estar rodando; se nao estiver, liga primeiro).
cd /d "%~dp0"
type nul > ABRIR_APP
tasklist /FI "IMAGENAME eq python.exe" /V 2>nul | find /I "Jarvis" >nul
if errorlevel 1 start "" wscript.exe "%~dp0Iniciar_Jarvis.vbs"
