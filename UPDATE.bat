@echo off
rem colibri: double-click to update. In a git clone it first takes this repository's reviewed changes; an unzipped
rem copy is updated by unzipping the newer one over it. Then this copy's app is installed again, and the engine of
rem the release it approves (colibri update).
setlocal
set "c=%LOCALAPPDATA%\colibri\bin\colibri.cmd"
if not exist "%c%" (
  echo colibri is not installed yet: double-click START-HERE.bat first.
  pause
  exit /b 1
)
if exist "%~dp0.git" if not "%~1"=="pulled" (
  git -C "%~dp0." pull --ff-only
  if errorlevel 1 goto :failed
  rem the pull may have changed this very file: the rest runs from the new one
  call "%~f0" pulled
  exit /b
)
call "%c%" stop
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -NoLaunch
if errorlevel 1 goto :failed
call "%c%" update
pause
exit /b
:failed
echo colibri was not updated: the lines above say why.
pause
