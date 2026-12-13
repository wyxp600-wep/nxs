@echo off
setlocal
python "%~dp0nxs_entry.py" %*
if errorlevel 9009 exit /b 127
exit /b %errorlevel%
