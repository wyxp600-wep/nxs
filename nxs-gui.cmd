@echo off
rem 双击启动 nxs 桌面工作台；参数会原样传给 nxs.py。
cd /d "%~dp0"
python nxs.py --gui %*
if errorlevel 1 pause
