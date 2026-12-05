@echo off
rem Double-click this to open the release desk on Windows (docs/32-updates.md, "The release desk"). The desk
rem opens in your browser; closing this window, or the desk's own Close button, stops it.
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 desk.py %*
) else (
  python desk.py %*
)
if errorlevel 1 (
  echo.
  echo The release desk stopped with a problem ^(shown above^).
  pause
)
