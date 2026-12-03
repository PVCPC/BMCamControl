@echo off
title Camera Control
cd /d "%~dp0"
python camcontrol.py %*
pause
