@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist ".restart" del ".restart" >nul 2>&1
:start
echo ============================================================
echo  Python Verwaltung wird gestartet...
echo  Neustart jederzeit ueber den Button in der Weboberflaeche.
echo ============================================================
python app.py
if exist ".restart" (
    del ".restart" >nul 2>&1
    echo.
    echo Starte neu...
    timeout /t 1 >nul
    goto start
)
echo.
echo Beendet. Taste druecken zum Schliessen.
pause >nul
