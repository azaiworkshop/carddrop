#!/bin/bash
cd "$(dirname "$0")"

PY_BIN="python3"
if ! command -v python3 >/dev/null 2>&1; then
    PY_BIN="python"
fi

while true; do
    clear
    echo "===================================================================="
    echo " CardDrop v1.0.0  (macOS Launcher)"
    echo " Free for indie photographers (< \$1M/yr & < 100 people)."
    echo " Companies above that threshold require a paid commercial license."
    echo "===================================================================="
    echo ""
    echo " [1] Enable Always-On Background Auto-Start (runs on every login)"
    echo " [2] Check Background Watcher Status"
    echo " [3] Disable Auto-Start & Stop Background Watcher"
    echo " [4] Run Interactive Setup Wizard (mirror your folder structure)"
    echo " [5] Run Watcher in This Window (manual foreground mode)"
    echo " [6] Run Safe Multi-Shoot Demo (simulated SD card + calendar)"
    echo " [7] Test Calendar Sync"
    echo " [8] Manually Ingest a Folder or Volume (Dry-Run Preview)"
    echo " [9] Manually Ingest a Folder or Volume (Copy Files)"
    echo " [0] Exit"
    echo ""
    read -p "Choose an option [1-9, 0]: " choice

    case "$choice" in
        1)
            "$PY_BIN" carddrop_cli.py autostart install
            read -p "Press Enter to return to menu..."
            ;;
        2)
            "$PY_BIN" carddrop_cli.py autostart status
            read -p "Press Enter to return to menu..."
            ;;
        3)
            "$PY_BIN" carddrop_cli.py autostart remove
            read -p "Press Enter to return to menu..."
            ;;
        4)
            "$PY_BIN" carddrop_cli.py onboard
            read -p "Press Enter to return to menu..."
            ;;
        5)
            "$PY_BIN" carddrop_cli.py watch
            read -p "Press Enter to return to menu..."
            ;;
        6)
            "$PY_BIN" carddrop_cli.py demo
            read -p "Press Enter to return to menu..."
            ;;
        7)
            "$PY_BIN" carddrop_cli.py test-calendar
            read -p "Press Enter to return to menu..."
            ;;
        8)
            read -p "Paste SD card volume or folder path (e.g. /Volumes/EOS_DIGITAL): " srcpath
            "$PY_BIN" carddrop_cli.py ingest "$srcpath" --dry-run
            read -p "Press Enter to return to menu..."
            ;;
        9)
            read -p "Paste SD card volume or folder path (e.g. /Volumes/EOS_DIGITAL): " srcpath
            "$PY_BIN" carddrop_cli.py ingest "$srcpath"
            read -p "Press Enter to return to menu..."
            ;;
        0)
            exit 0
            ;;
    esac
done
