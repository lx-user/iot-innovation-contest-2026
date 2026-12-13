@echo off
chcp 65001 >nul
cd /d %~dp0
python judge_server.py
pause
