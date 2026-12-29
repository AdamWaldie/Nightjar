@echo off
rem colibri for Windows: double-click. The first run installs the colibri command (with a Python of its own, no
rem administrator rights, nothing compiled) and starts `colibri launch`; later runs just start `colibri launch`.
rem Words after it go to colibri launch:  START-HERE.bat qwen4   START-HERE.bat glm-5.3-flash UD-IQ2_XXS
setlocal
title Nightjar
set "here=%~dp0"
if defined COLI_SETUP_HOME (set "home=%COLI_SETUP_HOME%") else (set "home=%LOCALAPPDATA%\colibri")
if exist "%home%\bin\colibri.cmd" goto :launch
set "feedarg="
if exist "%here%feed\colibri-components.json" set "feedarg=-Feed "%here%feed""
powershell -NoProfile -ExecutionPolicy Bypass -File "%here%install.ps1" -NoLaunch %feedarg%
if not exist "%home%\bin\colibri.cmd" goto :failed
:launch
call "%home%\bin\colibri.cmd" launch %*
if errorlevel 1 pause
exit /b
:failed
echo colibri was not installed: the lines above say why.
pause
exit /b 1
