"""Start JARVIS when the user logs in (Settings -> System -> Startup).

The OS entry itself is the source of truth (nothing is mirrored into core.json, which is per-machine
anyway), so the checkbox always shows what will really happen at the next login.

* Windows: a shortcut in the user's Startup folder (no admin rights; it also shows up in Task Manager's
  Startup apps). A shortcut, not a registry Run value, because only it can set the working directory,
  and boot.py resolves .venv/ requirements.txt/config/ relative to it. Started minimized.
* Linux: an XDG autostart entry (~/.config/autostart/jarvis.desktop), honoured by GNOME, KDE, XFCE...
  `Path=` sets the working directory.

Both launch `boot.py`, which builds/updates the venv and execs the supervisor, same as a manual start.
"""
import os
import platform
import posixpath
import subprocess
import sys

APP_NAME = "JARVIS"
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))

CURRENT_OS = platform.system()


def _venv_python(root: str) -> str:
    """The project venv's interpreter when it exists, else the running one (boot.py creates the venv)."""
    sub = os.path.join("Scripts", "python.exe") if CURRENT_OS == "Windows" else os.path.join("bin", "python")
    candidate = os.path.join(root, ".venv", sub)
    return candidate if os.path.exists(candidate) else sys.executable


def _startup_python(root: str) -> str:
    """What the Windows login shortcut runs. pythonw.exe has no console at all, so nothing flashes on the desktop at login;
    boot.py then relaunches itself hidden (see boot.relaunch_hidden). Falls back to python.exe (boot.py hides it too)."""
    python = _venv_python(root)
    windowless = os.path.join(os.path.dirname(python), "pythonw.exe")
    return windowless if os.path.basename(python).lower() == "python.exe" and os.path.exists(windowless) else python


def entry_path(startup_dir: str = None) -> str:
    """Where the autostart entry lives on this OS. `startup_dir` overrides the folder (tests)."""
    if CURRENT_OS == "Windows":
        base = startup_dir or os.path.join(
            os.environ.get("APPDATA", os.path.expanduser("~")),
            "Microsoft", "Windows", "Start Menu", "Programs", "Startup")
        return os.path.join(base, f"{APP_NAME}.lnk")
    base = startup_dir or os.path.join(
        os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"), "autostart")
    return os.path.join(base, f"{APP_NAME.lower()}.desktop")


def is_enabled(startup_dir: str = None) -> bool:
    return os.path.isfile(entry_path(startup_dir))


def _desktop_quote(arg: str) -> str:
    """Quote one Exec= argument per the Desktop Entry spec (double quotes, escape \\ " ` $)."""
    escaped = "".join("\\" + c if c in '\\"`$' else c for c in arg)
    return f'"{escaped}"'


def desktop_entry(root: str = REPO_ROOT, python: str = None) -> str:
    python = python or _venv_python(root)
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        "Comment=JARVIS Smart Home OS\n"
        f"Exec={_desktop_quote(python)} {_desktop_quote(posixpath.join(root, 'boot.py'))}\n"
        f"Path={root}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )


def _create_windows_shortcut(link: str, root: str, python: str) -> None:
    def q(v):  # PowerShell single-quoted string
        return "'" + v.replace("'", "''") + "'"
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut(" + q(link) + "); "
        "$s.TargetPath = " + q(python) + "; "
        "$s.Arguments = 'boot.py'; "
        "$s.WorkingDirectory = " + q(root) + "; "
        "$s.WindowStyle = 7; "  # minimized: the boot console shouldn't sit on the desktop
        "$s.Description = 'JARVIS Smart Home OS'; "
        "$s.Save()"
    )
    result = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode != 0 or not os.path.isfile(link):
        raise OSError(f"could not create the startup shortcut: {(result.stderr or result.stdout).strip()}")


def set_enabled(enabled: bool, startup_dir: str = None, root: str = REPO_ROOT) -> bool:
    """Create or remove the autostart entry. Returns the resulting state; raises OSError on failure."""
    path = entry_path(startup_dir)
    if not enabled:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return False

    os.makedirs(os.path.dirname(path), exist_ok=True)
    if CURRENT_OS == "Windows":
        _create_windows_shortcut(path, root, _startup_python(root))
    else:
        with open(path, "w", encoding="utf-8") as f:
            f.write(desktop_entry(root, _venv_python(root)))
    return True


def _read_windows_shortcut(link: str):
    """(TargetPath, WorkingDirectory) of a .lnk, or None when it cannot be read."""
    script = ("$s = (New-Object -ComObject WScript.Shell).CreateShortcut('" + link.replace("'", "''") + "'); "
              "$s.TargetPath; $s.WorkingDirectory")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True,
                             timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    lines = out.stdout.splitlines()
    return (lines[0].strip(), lines[1].strip()) if out.returncode == 0 and len(lines) >= 2 else None


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def is_stale(startup_dir: str = None, root: str = REPO_ROOT) -> bool:
    """An enabled entry that no longer points at this checkout's venv and folder (the repo was moved or the venv was rebuilt elsewhere)."""
    path = entry_path(startup_dir)
    if not os.path.isfile(path):
        return False
    if CURRENT_OS == "Windows":
        current = _read_windows_shortcut(path)
        return current is not None and not (_same_path(current[0], _startup_python(root)) and _same_path(current[1], root))
    try:
        with open(path, encoding="utf-8") as f:
            return f.read() != desktop_entry(root, _venv_python(root))
    except OSError:
        return False


def refresh(startup_dir: str = None, root: str = REPO_ROOT) -> bool:
    """Called at boot: a login entry the user turned on follows the repo when it moved. Never creates one, never raises.
    Returns whether it rewrote the entry."""
    try:
        if not is_stale(startup_dir, root):
            return False
        set_enabled(True, startup_dir, root)
        return True
    except OSError:
        return False
