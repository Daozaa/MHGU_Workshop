@echo off
cd /d "%~dp0"
py -3 MHGUWorkshop.py %*
if errorlevel 1 pause
