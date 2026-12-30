"""Cross-platform background auto-start (Windows Startup folder + macOS LaunchAgent),
single-instance PID guard, and native OS notifications (zero third-party dependencies)."""

from __future__ import annotations

import os
import platform
import plistlib
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from carddrop.config import get_carddrop_home, get_project_root

MAC_PLIST_LABEL = "com.carddrop.watcher"


def get_pid_file(create: bool = False) -> Path:
    return get_carddrop_home(create=create) / "watcher.pid"


def get_log_file(create: bool = False) -> Path:
    return get_carddrop_home(create=create) / "watcher.log"


def get_windows_startup_script() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        startup_dir = (
            Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
        )
    else:
        startup_dir = (
            Path.home()
            / "AppData"
            / "Roaming"
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / "Startup"
        )
    return startup_dir / "CardDrop_Watcher.vbs"


def get_macos_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{MAC_PLIST_LABEL}.plist"


def is_pid_running(pid: int) -> bool:
    """Check whether a process ID is currently alive on Windows or POSIX."""
    if pid <= 0:
        return False
    if platform.system() == "Windows":
        try:
            import ctypes

            SYNCHRONIZE = 0x00100000
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(
                SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid
            )
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return exit_code.value == STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    else:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True


def _open_windows_process(pid: int):
    """Open a limited-query Windows process handle, or return None."""
    import ctypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    return (kernel32, handle) if handle else (kernel32, None)


def _get_windows_process_image_name(pid: int) -> str | None:
    """Return full executable path for a Windows PID, or None if unavailable."""
    if platform.system() != "Windows" or pid <= 0:
        return None
    try:
        import ctypes

        kernel32, handle = _open_windows_process(pid)
        if not handle:
            return None
        try:
            size = ctypes.c_ulong(512)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
            return None
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def _get_windows_process_creation_time(pid: int) -> int | None:
    """Return Windows FILETIME creation timestamp as a 64-bit int, or None."""
    if platform.system() != "Windows" or pid <= 0:
        return None
    try:
        import ctypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

        kernel32, handle = _open_windows_process(pid)
        if not handle:
            return None
        try:
            ct, et, kt, ut = FILETIME(), FILETIME(), FILETIME(), FILETIME()
            if kernel32.GetProcessTimes(
                handle, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)
            ):
                return (ct.dwHighDateTime << 32) | ct.dwLowDateTime
            return None
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def _is_python_process(pid: int) -> bool:
    """Verify a running PID belongs to Python (or CardDrop on POSIX), not a recycled unrelated process."""
    sys_name = platform.system()
    if sys_name == "Windows":
        img = _get_windows_process_image_name(pid)
        if not img:
            return False
        exe_name = Path(img).name.lower()
        return exe_name.startswith("python") or exe_name == "py.exe"

    try:
        res = subprocess.run(
            ["ps", "-p", str(pid), "-o", "args="],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            cmd_line = res.stdout.strip().lower()
            return "python" in cmd_line or "carddrop" in cmd_line
    except Exception:
        return True
    return False


def _unlink_stale_pid(pid_file: Path) -> None:
    try:
        pid_file.unlink(missing_ok=True)
    except OSError:
        pass


def read_running_watcher_pid() -> int | None:
    """Return active watcher PID if running, else clean up stale PID file and return None."""
    pid_file = get_pid_file(create=False)
    try:
        if not pid_file.exists():
            return None
        lines = [ln.strip() for ln in pid_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if not lines:
            _unlink_stale_pid(pid_file)
            return None
        pid = int(lines[0])
        recorded_ctime = int(lines[1]) if len(lines) > 1 else None
    except Exception:
        _unlink_stale_pid(pid_file)
        return None

    if not is_pid_running(pid) or not _is_python_process(pid):
        _unlink_stale_pid(pid_file)
        return None

    if platform.system() == "Windows" and recorded_ctime is not None:
        actual_ctime = _get_windows_process_creation_time(pid)
        if actual_ctime is None or actual_ctime != recorded_ctime:
            _unlink_stale_pid(pid_file)
            return None

    return pid


def register_current_watcher_pid() -> bool:
    """Claim the single-instance PID lock. Returns False if another watcher is already running."""
    existing = read_running_watcher_pid()
    if existing and existing != os.getpid():
        return False
    pid = os.getpid()
    ctime = _get_windows_process_creation_time(pid) if platform.system() == "Windows" else None
    payload = f"{pid}\n{ctime}\n" if ctime is not None else str(pid)
    get_pid_file(create=True).write_text(payload, encoding="utf-8")
    return True


def clear_current_watcher_pid() -> None:
    """Remove PID file if owned by the current process."""
    pid_file = get_pid_file()
    try:
        if pid_file.exists():
            first_line = pid_file.read_text(encoding="utf-8").splitlines()[0].strip()
            if int(first_line) == os.getpid():
                pid_file.unlink(missing_ok=True)
    except Exception:
        pass


def stop_running_watcher() -> tuple[bool, str]:
    """Terminate an active background CardDrop watcher process if one is running."""
    pid = read_running_watcher_pid()
    if not pid:
        return False, "No background CardDrop watcher is currently running."
    try:
        if platform.system() == "Windows":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                capture_output=True,
                check=False,
            )
        else:
            os.kill(pid, signal.SIGTERM)
        get_pid_file().unlink(missing_ok=True)
        return True, f"Stopped CardDrop watcher (PID {pid})."
    except Exception as exc:
        return False, f"Could not stop watcher PID {pid}: {exc}"


def send_os_notification(title: str, message: str) -> None:
    """Display a non-blocking native desktop notification on Windows or macOS."""
    sys_name = platform.system()
    safe_title = title.replace('"', "'").replace("\n", " ")[:80]
    safe_msg = message.replace('"', "'").replace("\n", " ")[:220]

    try:
        if sys_name == "Darwin":
            script = f'display notification "{safe_msg}" with title "{safe_title}"'
            subprocess.Popen(
                ["osascript", "-e", script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        elif sys_name == "Windows":
            # Built-in Windows balloon notification via PowerShell (zero extra packages)
            ps_t = safe_title.replace("'", "''")
            ps_m = safe_msg.replace("'", "''")
            ps_cmd = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$n = New-Object System.Windows.Forms.NotifyIcon; "
                "$n.Icon = [System.Drawing.SystemIcons]::Information; "
                "$n.Visible = $true; "
                f"$n.ShowBalloonTip(5000, '{ps_t}', '{ps_m}', [System.Windows.Forms.ToolTipIcon]::Info); "
                "Start-Sleep -Seconds 6; $n.Dispose()"
            )
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
    except Exception:
        # Notifications are best-effort and must never break ingest
        pass


def _find_pythonw_or_python() -> str:
    """Return pythonw.exe on Windows (no console window) or current Python executable."""
    exe = Path(sys.executable)
    if platform.system() == "Windows":
        pyw = exe.with_name("pythonw.exe")
        if pyw.exists():
            return str(pyw)
        found = shutil.which("pythonw")
        if found:
            return found
    return str(exe)


def install_autostart(
    config_path: str | Path | None = None,
    start_now: bool = True,
) -> dict[str, Any]:
    """Configure CardDrop watcher to launch silently on every Windows or macOS login."""
    sys_name = platform.system()
    cli_path = (get_project_root() / "carddrop_cli.py").resolve()
    log_path = get_log_file()
    cfg_arg = f' --config "{Path(config_path).expanduser().resolve()}"' if config_path else ""

    if sys_name == "Windows":
        py_exe = _find_pythonw_or_python()
        vbs_path = get_windows_startup_script()
        vbs_path.parent.mkdir(parents=True, exist_ok=True)

        # Launch CardDrop watcher silently with --background so stdout/stderr route to watcher.log
        cmd = f'"{py_exe}" "{cli_path}"{cfg_arg} watch --background'
        escaped_cmd = cmd.replace('"', '""')
        vbs_content = (
            'Set WshShell = CreateObject("WScript.Shell")\n'
            f'WshShell.Run "{escaped_cmd}", 0, False\n'
        )
        vbs_path.write_text(vbs_content, encoding="utf-8")

        started = False
        if start_now:
            if not read_running_watcher_pid():
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                args = [py_exe, str(cli_path)]
                if config_path:
                    args += ["--config", str(Path(config_path).expanduser().resolve())]
                args += ["watch", "--background"]
                subprocess.Popen(
                    args,
                    cwd=str(get_project_root()),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=creationflags,
                )
                started = True
            else:
                started = True

        return {
            "platform": "Windows",
            "installed": True,
            "startup_entry": str(vbs_path),
            "log_file": str(log_path),
            "started_now": started,
        }

    if sys_name == "Darwin":
        py_exe = str(Path(sys.executable).resolve())
        plist_path = get_macos_plist_path()
        plist_path.parent.mkdir(parents=True, exist_ok=True)

        prog_args = [py_exe, str(cli_path)]
        if config_path:
            prog_args += ["--config", str(Path(config_path).expanduser().resolve())]
        prog_args += ["watch", "--background"]

        plist_data = {
            "Label": MAC_PLIST_LABEL,
            "ProgramArguments": prog_args,
            "WorkingDirectory": str(get_project_root()),
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "StandardOutPath": str(log_path),
            "StandardErrorPath": str(log_path),
        }
        with plist_path.open("wb") as fh:
            plistlib.dump(plist_data, fh)

        started = False
        if start_now:
            subprocess.run(["launchctl", "unload", str(plist_path)], capture_output=True, check=False)
            res = subprocess.run(["launchctl", "load", "-w", str(plist_path)], capture_output=True, check=False)
            started = res.returncode == 0

        return {
            "platform": "macOS",
            "installed": True,
            "startup_entry": str(plist_path),
            "log_file": str(log_path),
            "started_now": started,
        }

    return {
        "platform": sys_name,
        "installed": False,
        "startup_entry": "",
        "log_file": str(log_path),
        "started_now": False,
        "message": f"Auto-start install is currently built for Windows and macOS (detected {sys_name}).",
    }


def remove_autostart(stop_now: bool = True) -> dict[str, Any]:
    """Remove login auto-start entry and optionally stop the running background watcher."""
    sys_name = platform.system()
    removed_entry = ""

    if sys_name == "Windows":
        vbs_path = get_windows_startup_script()
        if vbs_path.exists():
            vbs_path.unlink()
            removed_entry = str(vbs_path)
    elif sys_name == "Darwin":
        plist_path = get_macos_plist_path()
        if plist_path.exists():
            subprocess.run(["launchctl", "unload", "-w", str(plist_path)], capture_output=True, check=False)
            plist_path.unlink()
            removed_entry = str(plist_path)

    stopped_msg = ""
    if stop_now:
        _, stopped_msg = stop_running_watcher()

    return {
        "platform": sys_name,
        "removed_entry": removed_entry,
        "stop_message": stopped_msg,
    }


def get_autostart_status() -> dict[str, Any]:
    """Report whether auto-start on login is installed and whether the watcher is live."""
    sys_name = platform.system()
    if sys_name == "Windows":
        entry = get_windows_startup_script()
    elif sys_name == "Darwin":
        entry = get_macos_plist_path()
    else:
        entry = Path("")

    pid = read_running_watcher_pid()
    try:
        enabled = bool(str(entry) and entry.exists())
    except OSError:
        enabled = False
    return {
        "platform": sys_name,
        "autostart_enabled": enabled,
        "startup_entry": str(entry),
        "watcher_running": pid is not None,
        "watcher_pid": pid,
        "log_file": str(get_log_file(create=False)),
    }
