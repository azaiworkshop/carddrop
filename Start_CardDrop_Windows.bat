@echo off
title CardDrop - Calendar-Aware Media Ingest
cd /d "%~dp0"

:menu
cls
echo ====================================================================
echo  CardDrop v1.0.0  (Windows Launcher)
echo  Free for indie photographers ^(< $1M/yr ^& ^< 100 people^).
echo  Companies above that threshold require a paid commercial license.
echo ====================================================================
echo.
echo  [1] Enable Always-On Background Auto-Start (runs on every login)
echo  [2] Check Background Watcher Status
echo  [3] Disable Auto-Start ^& Stop Background Watcher
echo  [4] Run Interactive Setup Wizard (mirror your folder structure)
echo  [5] Run Watcher in This Window (manual foreground mode)
echo  [6] Run Safe Multi-Shoot Demo (simulated SD card + calendar)
echo  [7] Test Calendar Sync
echo  [8] Manually Ingest a Folder or Drive (Dry-Run Preview)
echo  [9] Manually Ingest a Folder or Drive (Copy Files)
echo  [0] Exit
echo.
set /p choice=Choose an option [1-9, 0]: 

if "%choice%"=="1" (
    python carddrop_cli.py autostart install
    pause
    goto menu
)
if "%choice%"=="2" (
    python carddrop_cli.py autostart status
    pause
    goto menu
)
if "%choice%"=="3" (
    python carddrop_cli.py autostart remove
    pause
    goto menu
)
if "%choice%"=="4" (
    python carddrop_cli.py onboard
    pause
    goto menu
)
if "%choice%"=="5" (
    python carddrop_cli.py watch
    pause
    goto menu
)
if "%choice%"=="6" (
    python carddrop_cli.py demo
    pause
    goto menu
)
if "%choice%"=="7" (
    python carddrop_cli.py test-calendar
    pause
    goto menu
)
if "%choice%"=="8" (
    set /p srcpath=Paste SD card drive or folder path ^(e.g. E:\^): 
    python carddrop_cli.py ingest "%srcpath%" --dry-run
    pause
    goto menu
)
if "%choice%"=="9" (
    set /p srcpath=Paste SD card drive or folder path ^(e.g. E:\^): 
    python carddrop_cli.py ingest "%srcpath%"
    pause
    goto menu
)
if "%choice%"=="0" exit /b 0
goto menu
