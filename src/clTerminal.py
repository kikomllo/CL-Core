# --- IMPORTS ---
import os
import sys
import subprocess
import platform
import json
import logging
import asyncio
import argparse
import aiomqtt
import time
import re
import threading
import webbrowser
import urllib.parse
import shutil
from datetime import datetime, timezone
from typing import Tuple, Optional, Dict, Any, List

# --- LOGGING SETUP ---
import sys, os
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..' if 'src' in __file__ else 'src'))
from utils.clLogging import setup_logging
import warnings
warnings.filterwarnings("ignore", message="COMError attempting to get property", category=UserWarning)   # pycaw, per unreadable endpoint property: harmless (see clAudioDevices)
setup_logging('TERMINAL')

if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

CURRENT_OS = platform.system().lower()

# Browsers host DRM/streaming media sessions (Netflix etc.) under an opaque,
# Windows-generated AUMID with no registered link to any of their own
# processes -- GetApplicationUserModelId returns "no AUMID" for every
# firefox.exe process on a real machine even while its Netflix SMTC session
# is live, and SMTC's own API exposes no PID either. Name/AUMID matching is
# structurally impossible for these, so they're only matched via the
# leftover-pairing fallback in list_app_volumes().
COMMAND_TIMEOUT_S = 20.0

WINDOWS_BROWSER_PROCESS_NAMES = {"firefox.exe", "chrome.exe", "msedge.exe", "brave.exe", "opera.exe", "vivaldi.exe"}

def _windows_focus_app(exe_name: str) -> bool:
    """Brings a running app's window to the front (restoring it if minimized); False if it has no visible window, so the caller launches it instead."""
    import ctypes
    from ctypes import wintypes
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    want, found = exe_name.lower(), []

    def image_name(pid: int) -> str:
        handle = kernel32.OpenProcess(0x1000, False, pid)             # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buf, size = ctypes.create_unicode_buffer(520), wintypes.DWORD(520)
            return os.path.basename(buf.value if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)) else "").lower()
        finally:
            kernel32.CloseHandle(handle)

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if image_name(pid.value) == want:
                found.append(hwnd)
        return True

    user32.EnumWindows(visit, 0)
    if not found:
        return False
    hwnd = found[0]
    user32.ShowWindow(hwnd, 9 if user32.IsIconic(hwnd) else 5)         # SW_RESTORE / SW_SHOW
    user32.keybd_event(0x12, 0, 0, 0)                                  # a tap of Alt lets a background process take the foreground
    user32.keybd_event(0x12, 0, 0x0002, 0)
    user32.SetForegroundWindow(hwnd)
    return True


def _linux_focus_app(name: str) -> bool:
    """wmctrl, else xdotool: raises a running app's window by its class; False if neither tool is there or no window matched."""
    if shutil.which("wmctrl"):
        return subprocess.run(["wmctrl", "-x", "-a", name], capture_output=True).returncode == 0
    if shutil.which("xdotool"):
        return subprocess.run(["xdotool", "search", "--onlyvisible", "--class", name, "windowactivate"], capture_output=True).returncode == 0
    return False


class TerminalManager:
    """Encapsulates system state, OS execution routing, and memory handling."""
    
    def __init__(self):
        self.base_dir: str = os.path.dirname(os.path.abspath(__file__))
        self.shortcuts: Dict[str, Any] = {"apps": {}, "folders": {}, "system_keywords": {}}
        self.last_opened_dir: str = os.path.expanduser("~")
        self.terminal_is_open: bool = False
        self.pid_file: str = os.path.join(os.path.expanduser("~"), ".jarvis_nav_pid")
        self.media_trigger = asyncio.Event()
        self._shutdown_timer: Optional[threading.Timer] = None          # a shutdown (or restart) waiting out its delay, see _schedule_shutdown
        self._pending_power = "shutdown"                                  # which of the two the timer will do
        self._shutdown_lock = threading.Lock()
        
        self._load_shortcuts()

    def _load_shortcuts(self) -> None:
        """Loads system.json into isolated class memory."""
        shortcuts_path = os.path.abspath(os.path.join(self.base_dir, "..", "config", "system.json"))
        try:
            with open(shortcuts_path, 'r', encoding='utf-8') as f:
                self.shortcuts = json.load(f)
            logging.info(f"Loaded {len(self.shortcuts.get('apps', {}))} apps and {len(self.shortcuts.get('folders', {}))} folders.")
        except FileNotFoundError:
            logging.warning("system.json not found. Operating with empty dictionaries.")
        except json.JSONDecodeError as e:
            logging.critical(f"Syntax error in system.json: {e}")

    # --- PID LIFECYCLE MANAGEMENT ---
    def _clear_pids(self) -> bool:
        """Synchronously kills all tracked terminal PIDs and clears the file."""
        killed_any = False
        if self.terminal_is_open and os.path.exists(self.pid_file):
            try:
                with open(self.pid_file, 'r') as f:
                    pids = f.read().splitlines()
            except Exception as e:
                logging.error(f"Failed to read PID tracker file: {e}")
                return False
            
            for p in pids:
                if not p.strip(): continue
                try:
                    target_pid = int(p.strip())
                    if CURRENT_OS == "linux":
                        os.kill(target_pid, 9) 
                    elif CURRENT_OS == "windows":
                        subprocess.run(f"taskkill /F /PID {target_pid} /T", shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    killed_any = True
                except Exception:
                    pass
            
            open(self.pid_file, 'w').close()
            time.sleep(0.5)
        
        self.terminal_is_open = False
        return killed_any

    def _save_pid(self, pid: int) -> None:
        """Appends a new Process ID to the tracker file."""
        with open(self.pid_file, 'a') as f:
            f.write(f"{pid}\n")
        self.terminal_is_open = True

    # --- EXECUTION ROUTERS ---
    def _handle_open(self, target: str) -> Tuple[bool, str]:
        target_clean = target.lower().strip()
        sys_kw = self.shortcuts.get("system_keywords", {})
        terminal_aliases = sys_kw.get("terminal_aliases", ["terminal", "console", "shell", "cmd"])
        go_back_keywords = sys_kw.get("go_back", ["back", "up", "..", "previous", "return"])

        # A. Open Base Terminal
        if target_clean in terminal_aliases:
            if CURRENT_OS == "linux":
                term_emu = sys_kw.get("default_terminal", "gnome-terminal")
                subprocess.Popen([term_emu, "--working-directory", self.last_opened_dir, "--", "bash", "-c", f"echo $$ >> {self.pid_file}; exec bash"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.terminal_is_open = True
            elif CURRENT_OS == "windows":
                proc = subprocess.Popen(["cmd", "/k", f"title JarvisNavigation && cd /d {self.last_opened_dir}"], creationflags=subprocess.CREATE_NEW_CONSOLE)
                self._save_pid(proc.pid)
            return True, "Launched Terminal."

        # B. Open Standard App
        if target_clean == "browser":
            # Resolves whatever the OS actually has registered as the
            # default browser instead of a hardcoded executable name
            # (system.json's "browser" entry is firefox-specific and stale
            # the moment a user's real default differs).
            # A browser that is already open is brought forward; only otherwise is a new window opened.
            if CURRENT_OS == "windows":
                for exe in sorted(WINDOWS_BROWSER_PROCESS_NAMES):
                    if self._focus_app(exe):
                        return True, "Brought the browser to the front."
            webbrowser.open("about:blank", new=2)
            return True, "Launched default browser."

        if target_clean in self.shortcuts.get("apps", {}):
            app_cmd = self.shortcuts["apps"][target_clean].get(CURRENT_OS)
            if app_cmd:
                process_name = self._app_process_name(self.shortcuts["apps"][target_clean])
                try:
                    if process_name and self._focus_app(process_name):
                        return True, f"Brought {target_clean} to the front."
                except Exception as e:
                    logging.warning(f"Could not focus {target_clean}, launching it instead: {e}")
                subprocess.Popen(app_cmd, shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True, f"Launched application: {target_clean}"
            return False, f"No executable defined for app '{target_clean}' on {CURRENT_OS}."

        # C. Path Resolution
        resolved_path = None
        if any(target_clean.startswith(kw) for kw in go_back_keywords):
            if self.last_opened_dir and os.path.exists(self.last_opened_dir):
                resolved_path = os.path.abspath(os.path.join(self.last_opened_dir, os.pardir))
        elif target_clean in self.shortcuts.get("folders", {}):
            guess = os.path.expanduser(self.shortcuts["folders"][target_clean])
            if os.path.isdir(guess):
                resolved_path = guess
        else:
            home_dir = os.path.expanduser("~")
            current_base = self.last_opened_dir if self.last_opened_dir else home_dir
            voiced_path = target_clean.replace(" ", "/")
            
            for path_guess in [
                os.path.expanduser(target_clean),
                os.path.join(home_dir, target.title().replace(" ", "/")),
                os.path.join(home_dir, voiced_path),
                f"/{voiced_path}",
                os.path.join(current_base, voiced_path),
                os.path.join(current_base, target.title().replace(" ", "/"))
            ]:
                if os.path.isdir(path_guess):
                    resolved_path = path_guess
                    break

        if resolved_path:
            self.last_opened_dir = resolved_path
            self._clear_pids()
            
            if CURRENT_OS == "linux":
                term_emu = sys_kw.get("default_terminal", "gnome-terminal")
                spawn_cmd = f"echo $$ >> {self.pid_file}; ls; exec bash"
                subprocess.Popen([term_emu, "--title=JarvisNavWindow", "--working-directory", resolved_path, "--", "bash", "-c", spawn_cmd], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.terminal_is_open = True
            elif CURRENT_OS == "windows":
                proc = subprocess.Popen(["cmd", "/k", f"title JarvisNavigation && cd /d {resolved_path} && dir"], creationflags=subprocess.CREATE_NEW_CONSOLE)
                self._save_pid(proc.pid)
            return True, f"Spawned terminal at: {resolved_path}"

        # D. Anything else that is already running with a window (the apps list names only a few): bring it forward by its process name.
        guess = re.sub(r"[^\w.-]", "", target_clean)
        if guess:
            try:
                if self._focus_app(guess + ".exe" if CURRENT_OS == "windows" and not guess.endswith(".exe") else guess):
                    return True, f"Brought {target_clean} to the front."
            except Exception as e:
                logging.warning(f"Could not focus {target_clean}: {e}")

        return False, f"Target '{target}' not found."

    @staticmethod
    def _app_process_name(app_data: Dict[str, Any]) -> str:
        """The process an app runs as: its `<os>_kill` entry, else the last .exe in the Windows launch line / the Linux command name."""
        kill_target = app_data.get(f"{CURRENT_OS}_kill")
        if kill_target:
            return kill_target
        launch_cmd = app_data.get(CURRENT_OS, "")
        if not launch_cmd:
            return ""
        if CURRENT_OS == "windows":
            exe_matches = re.findall(r'[\w.-]+\.exe', launch_cmd, re.IGNORECASE)
            return exe_matches[-1] if exe_matches else launch_cmd.split()[0]
        return launch_cmd.split()[0].split('/')[-1]

    @staticmethod
    def _focus_app(process_name: str) -> bool:
        if CURRENT_OS == "windows":
            return _windows_focus_app(process_name)
        if CURRENT_OS == "linux":
            return _linux_focus_app(process_name)
        return False

    def _handle_close(self, target: str) -> Tuple[bool, str]:
        target_clean = target.lower().strip()
        terminal_aliases = self.shortcuts.get("system_keywords", {}).get("terminal_aliases", ["terminal", "console", "shell", "cmd"])
        
        # A. Close Child Terminals
        if target_clean in terminal_aliases:
            if self._clear_pids():
                return True, "Closed tracked terminal instances."

        # B. Close Standard App
        if target_clean in self.shortcuts.get("apps", {}):
            app_data = self.shortcuts["apps"][target_clean]
            kill_target = self._app_process_name(app_data)

            if not kill_target:
                return False, f"Could not determine kill target for '{target_clean}'."

            if CURRENT_OS == "linux":
                subprocess.Popen(["pkill", "-f", kill_target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif CURRENT_OS == "windows":
                result = subprocess.run(["taskkill", "/F", "/IM", kill_target, "/T"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
                if result.returncode != 0:
                    return False, f"{target_clean.title()} is not running."

            return True, f"Sent termination signal to process: {kill_target}"
            
        return False, f"Target '{target}' not found in apps."

    # --- a shutdown with a delay, which can be cancelled ---
    POWEROFF_MAX_DELAY_S = 600

    @staticmethod
    def _power_command(kind: str) -> list:
        if kind == "restart":
            return ["reboot"] if CURRENT_OS == "linux" else ["shutdown", "/r", "/t", "0"]
        return ["shutdown", "now"] if CURRENT_OS == "linux" else ["shutdown", "/s", "/t", "0"]

    def _run_shutdown(self) -> None:
        with self._shutdown_lock:
            self._shutdown_timer = None
            kind = self._pending_power
        logging.warning(f"[POWER] The delay is over: {'restarting' if kind == 'restart' else 'shutting down'} the computer.")
        subprocess.Popen(self._power_command(kind))

    def _schedule_shutdown(self, delay: int, kind: str = "shutdown") -> Tuple[bool, str]:
        """Shuts the computer down (or restarts it) after `delay` seconds unless cancel_shutdown (or an abort) comes first. The timer lives in this process on
        purpose: if the service is restarted during the delay it is dropped, which is the safe way to fail."""
        delay = max(1, min(self.POWEROFF_MAX_DELAY_S, int(delay)))
        with self._shutdown_lock:
            if self._shutdown_timer is not None:
                self._shutdown_timer.cancel()
            self._pending_power = kind
            self._shutdown_timer = threading.Timer(delay, self._run_shutdown)
            self._shutdown_timer.daemon = True
            self._shutdown_timer.start()
        if kind == "restart":
            logging.warning(f"[POWER] The computer will restart in {delay} seconds (cancel_shutdown or an abort stops it).")
            return True, f"Restarting in {delay} seconds."
        logging.warning(f"[POWER] The computer will shut down in {delay} seconds (cancel_shutdown or an abort stops it).")
        return True, f"Shutting down in {delay} seconds."

    def shutdown_pending(self) -> bool:
        with self._shutdown_lock:
            return self._shutdown_timer is not None

    def cancel_shutdown(self) -> Tuple[bool, str]:
        with self._shutdown_lock:
            timer, self._shutdown_timer = self._shutdown_timer, None
            kind = self._pending_power
        if timer is None:
            return False, "No shutdown is pending."
        timer.cancel()
        logging.warning(f"[POWER] The pending {kind} was cancelled.")
        return True, "Restart cancelled." if kind == "restart" else "Shutdown cancelled."

    def _handle_power(self, action: str, delay: Optional[int] = None) -> Tuple[bool, str]:
        if action == "shutdown":
            if delay:
                return self._schedule_shutdown(delay)
            subprocess.Popen(["shutdown", "now"] if CURRENT_OS == "linux" else ["shutdown", "/s", "/t", "0"])
            return True, "Initiating system shutdown."
        elif action == "restart":
            if delay:
                return self._schedule_shutdown(delay, "restart")
            subprocess.Popen(self._power_command("restart"))
            return True, "Initiating system reboot."
        elif action == "eco_mode_on":
            if CURRENT_OS == "linux":
                # Pause media before turning off monitors
                if shutil.which("playerctl"):
                    subprocess.Popen(["playerctl", "pause"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                # Turn off monitors
                if shutil.which("xset"):
                    subprocess.Popen(["xset", "dpms", "force", "off"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True, "Eco mode activated. Monitors powered down."
            elif CURRENT_OS == "windows":
                try:
                    import ctypes
                    # VK_MEDIA_PLAY_PAUSE is a toggle, so it is only sent when something is playing (otherwise "turn off the screen" would start the music).
                    if self._something_is_playing_windows():
                        ctypes.windll.user32.keybd_event(0xB3, 0, 0x0001, 0)
                        ctypes.windll.user32.keybd_event(0xB3, 0, 0x0001 | 0x0002, 0)
                    HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, MONITOR_OFF = 0xFFFF, 0x0112, 0xF170, 2
                    # Post, never SendMessage: a broadcast waits for every top-level window to answer, and one hung window blocked this whole service.
                    ctypes.windll.user32.PostMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, MONITOR_OFF)
                    return True, "Eco mode activated. Monitor powered down."
                except Exception as e:
                    return False, f"Failed to power down monitor: {e}"
            return False, "Eco mode not supported on this OS."
        elif action == "eco_mode_off":
            if CURRENT_OS == "linux" and shutil.which("xset"):
                subprocess.Popen(["xset", "dpms", "force", "on"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True, "Monitors powered up."
            elif CURRENT_OS == "windows":
                try:
                    import ctypes
                    # A tiny mouse nudge wakes the display more reliably than SC_MONITORPOWER.
                    MOUSEEVENTF_MOVE, ES_DISPLAY_REQUIRED = 0x0001, 0x00000002
                    ctypes.windll.user32.PostMessageW(0xFFFF, 0x0112, 0xF170, -1)             # SC_MONITORPOWER: on
                    ctypes.windll.kernel32.SetThreadExecutionState(ES_DISPLAY_REQUIRED)       # resets the display idle timer once
                    ctypes.windll.user32.mouse_event(MOUSEEVENTF_MOVE, 0, 1, 0, 0)
                    ctypes.windll.user32.mouse_event(MOUSEEVENTF_MOVE, 0, -1, 0, 0)
                    return True, "Monitor powered up."
                except Exception as e:
                    return False, f"Failed to power up monitor: {e}"
            return False, "Eco mode off not supported on this OS."
        return False, "Invalid power command."

    def _something_is_playing_windows(self) -> bool:
        """Any media session playing right now; False when that cannot be read (better to leave the music alone than to start it)."""
        try:
            return any(s.get("status") == "Playing" for s in self._list_windows_media_sessions().values())
        except Exception as e:                                    # noqa: BLE001
            logging.warning(f"Could not read the media sessions: {e}")
            return False

    def _handle_media(self, action: str) -> Tuple[bool, str]:
        if CURRENT_OS == "windows":
            # VK_MEDIA_PLAY_PAUSE always toggles -- no separate play/pause on Windows.
            vk_map = {"media_play": 0xB3, "media_pause": 0xB3, "media_next": 0xB0, "media_prev": 0xB1}
            vk = vk_map.get(action)
            if vk is None:
                return False, "Invalid media action."
            try:
                import ctypes
                KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x0001, 0x0002
                ctypes.windll.user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY, 0)
                ctypes.windll.user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
                label = {0xB3: "play/pause", 0xB0: "next", 0xB1: "previous"}[vk]
                return True, f"Media {label} executed."
            except Exception as e:
                return False, f"Windows media key simulation failed: {e}"

        if CURRENT_OS != "linux":
            return False, "Media control is currently only supported on Linux and Windows."

        if not shutil.which("playerctl"):
            return False, "playerctl is not installed. Please run 'sudo apt install playerctl'."

        cmd_map = {
            "media_play": "play",
            "media_pause": "pause",
            "media_next": "next",
            "media_prev": "previous"
        }

        player_action = cmd_map.get(action)
        if player_action:
            subprocess.Popen(["playerctl", player_action], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, f"Media {player_action} executed."
        return False, "Invalid media action."

    def _handle_web(self, action: str, target: str) -> Tuple[bool, str]:
        """Handles web navigation and direct browser searches natively."""
        try:
            if action == "search":
                encoded_query = urllib.parse.quote_plus(target)
                target_url = f"https://www.google.com/search?q={encoded_query}"
                webbrowser.open(target_url, new=2)
                return True, f"Executed web search for: '{target}'"
                
            elif action == "open_site":
                clean_target = target.replace(" ", "")
                
                if not clean_target.startswith("http"):
                    clean_target = f"https://{clean_target}"
                    
                webbrowser.open(clean_target, new=2)
                return True, f"Opened URL: {clean_target}"
                
            return False, "Invalid web action specified."
        except Exception as e:
            return False, f"Browser execution failed: {str(e)}"

    VOLUME_STEP = 10                  # percent per "turn the volume up"

    def _system_volume_relative(self, action: str) -> Tuple[bool, str]:
        """Master volume: a step up or down, or mute / unmute (a spoken "turn the volume up" has no number)."""
        step = self.VOLUME_STEP
        if CURRENT_OS == "windows":
            try:
                from pycaw.pycaw import AudioUtilities
                endpoint = AudioUtilities.GetSpeakers().EndpointVolume
                if action in ("mute", "unmute"):
                    endpoint.SetMute(1 if action == "mute" else 0, None)
                    return True, "Muted." if action == "mute" else "Unmuted."
                current = round(endpoint.GetMasterVolumeLevelScalar() * 100)
                new = max(0, min(100, current + (step if action == "volume_up" else -step)))
                endpoint.SetMasterVolumeLevelScalar(new / 100.0, None)
                if new > 0 and endpoint.GetMute():
                    endpoint.SetMute(0, None)                       # turning it up while muted should be heard
                return True, f"Volume {new}%."
            except ImportError:
                return False, "Windows volume control requires the 'pycaw' library (pip install pycaw comtypes)."
            except Exception as e:
                return False, f"Failed to change Windows volume: {e}"
        if CURRENT_OS == "linux":
            up = action == "volume_up"
            if shutil.which("wpctl"):
                sink = "@DEFAULT_AUDIO_SINK@"
                if action in ("mute", "unmute"):
                    cmd = ["wpctl", "set-mute", sink, "1" if action == "mute" else "0"]
                else:
                    cmd = ["wpctl", "set-volume", "-l", "1.0", sink, f"{step}%{'+' if up else '-'}"]
            elif shutil.which("pactl"):
                sink = "@DEFAULT_SINK@"
                if action in ("mute", "unmute"):
                    cmd = ["pactl", "set-sink-mute", sink, "1" if action == "mute" else "0"]
                else:
                    cmd = ["pactl", "set-sink-volume", sink, f"{'+' if up else '-'}{step}%"]
            elif shutil.which("amixer"):
                if action in ("mute", "unmute"):
                    cmd = ["amixer", "sset", "Master", "mute" if action == "mute" else "unmute"]
                else:
                    cmd = ["amixer", "sset", "Master", f"{step}%{'+' if up else '-'}"]
            else:
                return False, "No audio subsystem found (wpctl, pactl, or amixer)."
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True, {"volume_up": "Volume up.", "volume_down": "Volume down.", "mute": "Muted.", "unmute": "Unmuted."}[action]
        return False, f"Volume control not supported on {CURRENT_OS}."

    def execute_command(self, action: str, target: Optional[str] = None, level: Optional[int] = None, device_id: Optional[str] = None,
                        delay: Optional[int] = None) -> Tuple[bool, str]:
        """Main routing switchboard for the actuator."""
        try:
            if action == "open" and target:
                return self._handle_open(target)
            elif action == "close" and target:
                return self._handle_close(target)
            elif action in ["search", "open_site"] and target:
                return self._handle_web(action, target)
            elif action == "cancel_shutdown":
                return self.cancel_shutdown()
            elif action in ["shutdown", "restart", "eco_mode_on", "eco_mode_off"]:
                return self._handle_power(action, delay)
            elif action in ["media_play", "media_pause", "media_next", "media_prev"]:
                return self._handle_media(action)
            elif action in ("volume_up", "volume_down", "mute", "unmute"):
                return self._system_volume_relative(action)
            elif action == "volume" and level is not None:
                clean_level = max(0, min(100, level))
                if CURRENT_OS == "linux":
                    if shutil.which("wpctl"):
                        # PipeWire
                        subprocess.Popen(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{clean_level}%"])
                        return True, f"Volume set to {clean_level}% via PipeWire."
                    elif shutil.which("pactl"):
                        # PulseAudio
                        subprocess.Popen(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{clean_level}%"])
                        return True, f"Volume set to {clean_level}% via PulseAudio."
                    elif shutil.which("amixer"):
                        # ALSA Fallback
                        subprocess.Popen(["amixer", "sset", "Master", f"{clean_level}%"])
                        return True, f"Volume set to {clean_level}% via ALSA."
                    else:
                        return False, "No audio subsystem found (wpctl, pactl, or amixer)."
                elif CURRENT_OS == "windows":
                    try:
                        from pycaw.pycaw import AudioUtilities
                        endpoint_volume = AudioUtilities.GetSpeakers().EndpointVolume
                        endpoint_volume.SetMasterVolumeLevelScalar(clean_level / 100.0, None)
                        return True, f"Volume set to {clean_level}%."
                    except ImportError:
                        return False, "Windows volume control requires the 'pycaw' library (pip install pycaw comtypes)."
                    except Exception as e:
                        return False, f"Failed to set Windows volume: {e}"
                return False, f"Volume control not supported on {CURRENT_OS}."
            elif action == "set_app_volume" and target is not None and level is not None:
                clean_level = max(0, min(100, level))
                if CURRENT_OS == "windows":
                    return self._set_app_volume_windows(target, clean_level)
                elif CURRENT_OS == "linux":
                    return self._set_app_volume_linux(target, clean_level)
                return False, f"App volume control not supported on {CURRENT_OS}."
            elif action == "toggle_app_mute" and target is not None:
                if CURRENT_OS == "windows":
                    return self._toggle_app_mute_windows(target)
                elif CURRENT_OS == "linux":
                    return self._toggle_app_mute_linux(target)
                return False, f"App volume control not supported on {CURRENT_OS}."
            elif action == "toggle_app_playback" and target is not None:
                # target is a media_player id (SMTC AUMID / MPRIS player name)
                # from list_app_volumes, not the audio-session id used above --
                # the two OS APIs address the same app differently.
                if CURRENT_OS == "windows":
                    return self._toggle_app_playback_windows(target)
                elif CURRENT_OS == "linux":
                    return self._toggle_app_playback_linux(target)
                return False, f"App playback control not supported on {CURRENT_OS}."
            elif action == "set_app_output_device" and target is not None:
                # device_id empty/None means "clear the override, use the
                # system default" -- a valid, deliberate request, not a
                # missing argument.
                if CURRENT_OS == "windows":
                    return self._set_app_output_device_windows(target, device_id)
                elif CURRENT_OS == "linux":
                    return self._set_app_output_device_linux(target, device_id)
                return False, f"Per-app output device routing not supported on {CURRENT_OS}."
            return False, f"Action '{action}' is not recognized."
        except Exception as e:
            return False, f"OS Execution Error: {str(e)}"

    # --- PER-APP VOLUME MIXER ---
    def list_app_volumes(self) -> List[Dict[str, Any]]:
        """Enumerates per-application audio sessions with their current
        volume and mute state -- pycaw on Windows, pactl (PulseAudio/
        pipewire-pulse) on Linux. Grouped by app name (Windows) since one
        app can own several sessions (e.g. browser tabs); Linux's
        sink-inputs are already one-per-stream.

        Each app is then matched (by name, best-effort) against the OS's
        media transport sessions (SMTC/MPRIS) -- an audio session and a
        media session are two separate OS concepts. Only apps with a match
        are returned at all (this is a "what can I control" list, not a
        general volume mixer) -- an app with volume but no matching media
        session (e.g. Discord voice chat) has nothing to show here."""
        if CURRENT_OS == "windows":
            apps = self._list_app_volumes_windows()
            media_sessions = self._list_windows_media_sessions()
        elif CURRENT_OS == "linux":
            apps = self._list_app_volumes_linux()
            media_sessions = self._list_linux_media_sessions()
        else:
            return []

        matched = []
        for app in apps:
            media = None
            # Windows: ask the OS directly for the AUMID of the process(es)
            # actually named like this app, and match exactly, before
            # falling back to guessing from names. Not every app registers
            # a human-readable AUMID -- Firefox's own SMTC session reports
            # an opaque, Windows-generated id (e.g. "308046B0AF4A39CB")
            # that shares no substring with "firefox" at all, so name-based
            # matching alone can never find it. A multi-process app can
            # also have the AUMID registered on a completely different
            # process than the one pycaw happened to enumerate as owning
            # the audio session, hence trying app["pid"] first (cheap) and
            # then every same-named process system-wide (thorough).
            if CURRENT_OS == "windows":
                if app.get("pid"):
                    aumid = self._get_process_aumid(app["pid"])
                    if aumid:
                        media = media_sessions.get(aumid)
                if media is None:
                    media = self._find_media_session_by_process_name(app["id"], media_sessions)
            if media is None:
                # Matches on the display name, not "id" -- id is the process
                # name on Windows (fine to match on) but a numeric
                # sink-input id on Linux, which carries no app-name
                # information at all.
                media = self._find_matching_media_session(app["name"], media_sessions)
            if media:
                app["now_playing"] = media.get("title") or media.get("artist") or ""
                app["is_playing"] = media.get("status") == "Playing"
                app["media_player"] = media.get("player")
                matched.append(app)

        if CURRENT_OS == "windows":
            # Browsers can't be matched by AUMID at all (see
            # WINDOWS_BROWSER_PROCESS_NAMES) -- pair any browser still
            # without a match to whatever media session nothing else
            # claimed, but only when it's unambiguous which browser owns it.
            claimed = {a["media_player"] for a in matched}
            # Spotify already has its own dedicated media control (populated
            # separately via jarvis/sys/media_status, not this list) -- its
            # SMTC session must never compete as a "leftover" candidate here.
            # Without this, a paused Spotify session sitting alongside a
            # paused browser session makes leftover ambiguous (2 candidates,
            # neither "Playing") and the browser -- the only real match --
            # gets dropped entirely instead of paired.
            leftover = [v for k, v in media_sessions.items() if k not in claimed and "spotify" not in k.lower()]
            unmatched_browsers = [a for a in apps if a not in matched and a["id"].lower() in WINDOWS_BROWSER_PROCESS_NAMES]
            if len(unmatched_browsers) == 1 and leftover:
                # A browser with several tabs can leave several sessions
                # behind (e.g. Netflix paused in one tab, YouTube playing in
                # another) -- the one actually playing should win over a
                # merely-paused leftover, not make the whole match bail out.
                playing = [m for m in leftover if m.get("status") == "Playing"]
                candidates = playing if playing else leftover
                if len(candidates) == 1:
                    app, media = unmatched_browsers[0], candidates[0]
                    app["now_playing"] = media.get("title") or media.get("artist") or ""
                    app["is_playing"] = media.get("status") == "Playing"
                    app["media_player"] = media.get("player")
                    matched.append(app)
        return matched

    # --- PER-APP OUTPUT DEVICE ROUTING ---
    def list_output_devices(self) -> List[Dict[str, str]]:
        """Real playback devices this OS knows about, for the app-volume
        mixer's per-app output-device dropdown -- {"id", "name"} pairs.
        Windows' id is a Core Audio render-endpoint id (needed to build the
        wrapped device id clAppAudioRouting.py's undocumented call
        expects); Linux's id is a pactl sink name (pactl move-sink-input
        takes a sink name or index directly, no wrapping needed)."""
        if CURRENT_OS == "windows":
            return self._list_output_devices_windows()
        elif CURRENT_OS == "linux":
            return self._list_output_devices_linux()
        return []

    def _list_output_devices_windows(self) -> List[Dict[str, str]]:
        try:
            import warnings
            from pycaw.pycaw import AudioUtilities
            from pycaw.constants import EDataFlow, DEVICE_STATE
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                # GetAllDevices() defaults to DEVICE_STATE.MASK_ALL, which
                # includes every disabled/unplugged/not-present device
                # Windows has ever known about (old Bluetooth pairings,
                # unused HDMI ports) -- ACTIVE-only matches what's actually
                # selectable in Windows' own volume mixer.
                devices = AudioUtilities.GetAllDevices(data_flow=EDataFlow.eRender.value, device_state=DEVICE_STATE.ACTIVE.value)
            return [{"id": d.id, "name": d.FriendlyName} for d in devices if d.id and d.FriendlyName]
        except ImportError:
            return []
        except Exception as e:
            logging.warning(f"Failed to enumerate output devices: {e}")
            return []

    def _list_output_devices_linux(self) -> List[Dict[str, str]]:
        if not shutil.which("pactl"):
            return []
        try:
            output = subprocess.run(["pactl", "list", "sinks"], capture_output=True, text=True, timeout=3).stdout
        except Exception as e:
            logging.error(f"Failed to list pactl sinks: {e}")
            return []
        devices: List[Dict[str, str]] = []
        current_name: Optional[str] = None
        for line in output.splitlines():
            line = line.strip()
            if line.startswith("Sink #"):
                current_name = None
            elif line.startswith("Name:"):
                current_name = line.split(":", 1)[1].strip()
            elif line.startswith("Description:") and current_name:
                devices.append({"id": current_name, "name": line.split(":", 1)[1].strip()})
                current_name = None
        return devices

    def _set_app_output_device_windows(self, target: str, device_id: Optional[str]) -> Tuple[bool, str]:
        script = os.path.join(self.base_dir, "utils", "clAppAudioRouting.py")
        try:
            sessions = self._windows_sessions_for(target)
            if not sessions:
                return False, f"App '{target}' not found."
            pid = sessions[0].Process.pid
        except ImportError:
            return False, "Windows app volume control requires the 'pycaw' library (pip install pycaw comtypes)."
        except Exception as e:
            return False, f"Failed to resolve process for '{target}': {e}"
        try:
            result = subprocess.run(
                [sys.executable, script, str(pid), device_id or ""],
                capture_output=True, text=True, timeout=5,
            )
        except Exception as e:
            return False, f"Failed to launch device-routing helper: {e}"
        output = (result.stdout or result.stderr or "").strip()
        if result.returncode != 0 or not output.startswith("OK"):
            return False, output or "Device-routing helper failed with no output."
        return True, f"{target} output routed to {device_id or 'system default'}."

    def _set_app_output_device_linux(self, target: str, device_id: Optional[str]) -> Tuple[bool, str]:
        if not shutil.which("pactl"):
            return False, "pactl not found."
        sink = device_id
        if not sink:
            try:
                sink = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True, timeout=3).stdout.strip()
            except Exception as e:
                return False, f"Failed to resolve default sink: {e}"
            if not sink:
                return False, "Could not resolve the system default sink."
        subprocess.Popen(["pactl", "move-sink-input", target, sink])
        return True, f"{target} output routed to {sink}."

    def _get_process_aumid(self, pid: int) -> Optional[str]:
        """The AUMID Windows itself associates with a specific process (via
        GetApplicationUserModelId) -- exact, not guessed from the process
        name. Returns None if the process has no registered AUMID at all,
        or on any lookup failure (both are normal/expected for plenty of
        processes, not errors). Despite being documented under shell32.h,
        this is actually exported by kernel32.dll, not shell32.dll."""
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        try:
            kernel32 = ctypes.windll.kernel32
            h_process = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h_process:
                logging.debug(f"AUMID lookup: OpenProcess failed for pid {pid} (error {ctypes.get_last_error()})")
                return None
            try:
                length = wintypes.UINT(0)
                kernel32.GetApplicationUserModelId(h_process, ctypes.byref(length), None)
                if length.value == 0:
                    return None
                buf = ctypes.create_unicode_buffer(length.value)
                result = kernel32.GetApplicationUserModelId(h_process, ctypes.byref(length), buf)
                if result != 0:
                    return None
                return buf.value
            finally:
                kernel32.CloseHandle(h_process)
        except Exception as e:
            logging.debug(f"AUMID lookup failed for pid {pid}: {e}")
            return None

    def _find_media_session_by_process_name(self, process_name: str, media_sessions: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Tries every currently-running process sharing this exact
        executable name (not just the one pycaw's audio-session
        enumeration happened to expose) for a matching AUMID. A
        multi-process app (e.g. Firefox, which can have a dozen+ processes
        all named 'firefox.exe') doesn't necessarily register its AUMID on
        the specific process that's actually rendering audio."""
        try:
            import psutil
        except ImportError:
            return None
        try:
            candidates = [p.pid for p in psutil.process_iter(["name"]) if p.info.get("name") == process_name]
        except Exception as e:
            logging.debug(f"Failed to enumerate processes named '{process_name}': {e}")
            return None
        for pid in candidates:
            aumid = self._get_process_aumid(pid)
            if aumid and aumid in media_sessions:
                return media_sessions[aumid]
        return None

    @staticmethod
    def _normalize_app_key(name: str) -> str:
        """Loosely matches an audio-session app name against a media-session
        id -- the two OS APIs name the same app differently (pycaw's
        'Spotify.exe' vs. SMTC's AUMID; pactl's 'Spotify' vs. MPRIS's
        'spotify.instance1234'), so this strips the parts that vary."""
        name = name.lower()
        name = re.sub(r"\.exe$", "", name)
        name = re.sub(r"\.instance\d+$", "", name)
        return name

    def _find_matching_media_session(self, app_name: str, media_sessions: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        key = self._normalize_app_key(app_name)
        if not key:
            return None
        for session_key, state in media_sessions.items():
            session_key_norm = self._normalize_app_key(session_key)
            if not session_key_norm:
                continue
            if key in session_key_norm or session_key_norm in key:
                return state
        return None

    def _list_windows_media_sessions(self) -> Dict[str, Dict[str, Any]]:
        """All current SMTC sessions, keyed by app user model ID -- not
        filtered to Spotify like _find_windows_spotify_session, since every
        app's media session is a candidate match here."""
        try:
            from winsdk.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as SMTC
        except ImportError:
            return {}

        async def _enumerate():
            manager = await SMTC.request_async()
            found = {}
            for session in manager.get_sessions():
                aumid = session.source_app_user_model_id or ""
                if not aumid:
                    continue
                try:
                    # GlobalSystemMediaTransportControlsSessionPlaybackStatus:
                    # 0=Closed, 1=Opened, 2=Changing, 3=Stopped, 4=Playing,
                    # 5=Paused. Only Closed means "no real session" -- a strict
                    # Playing/Paused-only filter (fine for the single "current"
                    # session read elsewhere in this file) dropped browser-hosted
                    # DRM/streaming sessions here that report one of the other
                    # states (e.g. Netflix in Firefox), even though the OS's own
                    # media keys could still control them.
                    playback_info = session.get_playback_info()
                    status_code = int(playback_info.playback_status)
                    if status_code == 0:
                        continue
                    status = "Playing" if status_code == 4 else "Paused"
                    info = await session.try_get_media_properties_async()
                except Exception as e:
                    # One session in a bad/transient state (e.g. mid-transition,
                    # metadata not ready yet) must not abort the whole
                    # enumeration and silently drop every other app's match.
                    logging.warning(f"Skipping SMTC session '{aumid}': {e}")
                    continue
                found[aumid] = {"title": info.title or "", "artist": info.artist or "", "status": status, "player": aumid}
            return found

        try:
            return asyncio.run(_enumerate())
        except Exception as e:
            logging.error(f"Failed to enumerate SMTC sessions: {e}")
            return {}

    def _toggle_app_playback_windows(self, target: str) -> Tuple[bool, str]:
        try:
            from winsdk.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as SMTC
        except ImportError:
            return False, "Windows media control requires the 'winsdk' library (pip install winsdk)."

        async def _toggle():
            manager = await SMTC.request_async()
            for session in manager.get_sessions():
                aumid = session.source_app_user_model_id or ""
                if aumid.lower() == target.lower():
                    await session.try_toggle_play_pause_async()
                    return True
            return False

        try:
            found = asyncio.run(_toggle())
        except Exception as e:
            return False, f"Failed to toggle playback: {e}"
        if not found:
            return False, f"No media session found for '{target}'."
        return True, f"Toggled playback for {target}."

    def _list_linux_media_sessions(self) -> Dict[str, Dict[str, Any]]:
        """All current MPRIS players (playerctl -l), keyed by player name --
        not filtered to Spotify like _find_linux_spotify_player, since
        every app's media session is a candidate match here. Sync (plain
        subprocess.run), matching this file's other Linux audio helpers --
        the async playerctl helpers exist for the polling loops instead."""
        if not shutil.which("playerctl"):
            return {}
        try:
            names_output = subprocess.run(["playerctl", "-l"], capture_output=True, text=True, timeout=3).stdout
        except Exception as e:
            logging.error(f"Failed to list playerctl players: {e}")
            return {}

        found = {}
        for name in names_output.splitlines():
            name = name.strip()
            if not name:
                continue
            try:
                status = subprocess.run(["playerctl", "--player", name, "status"], capture_output=True, text=True, timeout=3).stdout.strip()
                if status not in ("Playing", "Paused"):
                    continue
                title = subprocess.run(["playerctl", "--player", name, "metadata", "title"], capture_output=True, text=True, timeout=3).stdout.strip()
                artist = subprocess.run(["playerctl", "--player", name, "metadata", "artist"], capture_output=True, text=True, timeout=3).stdout.strip()
            except Exception:
                continue
            found[name] = {"title": title, "artist": artist, "status": status, "player": name}
        return found

    def _toggle_app_playback_linux(self, target: str) -> Tuple[bool, str]:
        if not shutil.which("playerctl"):
            return False, "playerctl not found."
        subprocess.Popen(["playerctl", "--player", target, "play-pause"])
        return True, f"Toggled playback for {target}."

    @staticmethod
    def _all_windows_audio_sessions() -> List[Any]:
        """Every audio session across every active render device, not just
        the system default -- pycaw's own AudioUtilities.GetAllSessions()
        only enumerates the default device's IAudioSessionManager2, so an
        app routed to a non-default output (see set_app_output_device)
        would otherwise vanish from here the instant it moves off-default."""
        import warnings
        from pycaw.pycaw import AudioUtilities, AudioSession, IAudioSessionControl2
        from pycaw.constants import EDataFlow, DEVICE_STATE
        sessions: List[Any] = []
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            devices = AudioUtilities.GetAllDevices(data_flow=EDataFlow.eRender.value, device_state=DEVICE_STATE.ACTIVE.value)
        for device in devices:
            try:
                enumerator = device.AudioSessionManager.GetSessionEnumerator()
            except Exception:
                continue
            for i in range(enumerator.GetCount()):
                ctl = enumerator.GetSession(i)
                if ctl is None:
                    continue
                ctl2 = ctl.QueryInterface(IAudioSessionControl2)
                if ctl2 is not None:
                    sessions.append(AudioSession(ctl2))
        return sessions

    def _list_app_volumes_windows(self) -> List[Dict[str, Any]]:
        try:
            from pycaw.pycaw import AudioUtilities
        except ImportError:
            return []
        apps: Dict[str, Dict[str, Any]] = {}
        for session in self._all_windows_audio_sessions():
            process = session.Process
            volume = session.SimpleAudioVolume
            if process is None or volume is None:
                continue  # system sounds session, not a real app
            name = process.name()
            if name not in apps:
                # id keeps the real process name (needed to re-match the
                # session later); name is display-only. pid is a fast-path
                # AUMID guess in list_app_volumes()'s media-session match --
                # not every app's own name has anything to do with its AUMID,
                # and for multi-process apps (e.g. Firefox) this specific pid
                # (whichever session pycaw enumerated first) isn't
                # necessarily the one Windows registered the AUMID on either,
                # hence the system-wide-by-name fallback alongside it.
                apps[name] = {
                    "id": name,
                    "name": re.sub(r"\.exe$", "", name, flags=re.IGNORECASE),
                    "volume": round(volume.GetMasterVolume() * 100),
                    "muted": bool(volume.GetMute()),
                    "pid": process.pid,
                }
        return list(apps.values())

    def _windows_sessions_for(self, name: str) -> List[Any]:
        return [s for s in self._all_windows_audio_sessions() if s.Process and s.Process.name() == name and s.SimpleAudioVolume]

    def _set_app_volume_windows(self, target: str, clean_level: int) -> Tuple[bool, str]:
        try:
            sessions = self._windows_sessions_for(target)
            if not sessions:
                return False, f"App '{target}' not found."
            for s in sessions:
                s.SimpleAudioVolume.SetMasterVolume(clean_level / 100.0, None)
            return True, f"{target} volume set to {clean_level}%."
        except ImportError:
            return False, "Windows app volume control requires the 'pycaw' library (pip install pycaw comtypes)."
        except Exception as e:
            return False, f"Failed to set app volume: {e}"

    def _toggle_app_mute_windows(self, target: str) -> Tuple[bool, str]:
        try:
            sessions = self._windows_sessions_for(target)
            if not sessions:
                return False, f"App '{target}' not found."
            new_mute = not bool(sessions[0].SimpleAudioVolume.GetMute())
            for s in sessions:
                s.SimpleAudioVolume.SetMute(new_mute, None)
            return True, f"{target} muted." if new_mute else f"{target} unmuted."
        except ImportError:
            return False, "Windows app volume control requires the 'pycaw' library (pip install pycaw comtypes)."
        except Exception as e:
            return False, f"Failed to toggle app mute: {e}"

    def _list_app_volumes_linux(self) -> List[Dict[str, Any]]:
        if not shutil.which("pactl"):
            return []
        try:
            output = subprocess.run(["pactl", "list", "sink-inputs"], capture_output=True, text=True, timeout=3).stdout
        except Exception as e:
            logging.error(f"Failed to list pactl sink-inputs: {e}")
            return []
        return self._parse_pactl_sink_inputs(output)

    @staticmethod
    def _parse_pactl_sink_inputs(output: str) -> List[Dict[str, Any]]:
        apps: List[Dict[str, Any]] = []
        current: Optional[Dict[str, Any]] = None
        for line in output.splitlines():
            line = line.strip()
            if line.startswith("Sink Input #"):
                if current and current.get("name"):
                    apps.append(current)
                current = {"id": line.split("#", 1)[1], "name": None, "volume": 0, "muted": False}
            elif current is None:
                continue
            elif line.startswith("Mute:"):
                current["muted"] = "yes" in line.lower()
            elif line.startswith("Volume:"):
                match = re.search(r"(\d+)%", line)
                if match:
                    current["volume"] = int(match.group(1))
            elif line.startswith("application.name ="):
                current["name"] = line.split("=", 1)[1].strip().strip('"')
        if current and current.get("name"):
            apps.append(current)
        return apps

    def _set_app_volume_linux(self, target: str, clean_level: int) -> Tuple[bool, str]:
        if not shutil.which("pactl"):
            return False, "pactl not found."
        subprocess.Popen(["pactl", "set-sink-input-volume", target, f"{clean_level}%"])
        return True, f"App volume set to {clean_level}%."

    def _toggle_app_mute_linux(self, target: str) -> Tuple[bool, str]:
        if not shutil.which("pactl"):
            return False, "pactl not found."
        current = next((a for a in self._list_app_volumes_linux() if a["id"] == target), None)
        if current is None:
            return False, f"Sink input '{target}' not found."
        new_mute = not current["muted"]
        subprocess.Popen(["pactl", "set-sink-input-mute", target, "1" if new_mute else "0"])
        return True, "Muted." if new_mute else "Unmuted."

async def _get_linux_media_state(player: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Reads now-playing state from playerctl (MPRIS). player=None targets
    whatever playerctl considers current; pass a specific player name (see
    _find_linux_spotify_player) to target Spotify specifically regardless of
    which player the OS considers current."""
    player_args = ["--player", player] if player else []

    async def _run(*args) -> str:
        proc = await asyncio.create_subprocess_exec("playerctl", *player_args, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, _ = await proc.communicate()
        return stdout.decode().strip()

    title = await _run("metadata", "title")
    artist = await _run("metadata", "artist")
    status = await _run("status")

    if status not in ("Playing", "Paused"):
        return None

    try:
        position = float(await _run("position"))
    except ValueError:
        position = 0.0

    # mpris:length is in microseconds
    try:
        duration = float(await _run("metadata", "mpris:length")) / 1_000_000.0
    except ValueError:
        duration = 0.0

    # Empty output = the player doesn't expose it.
    shuffle = {"On": True, "Off": False}.get(await _run("shuffle"))
    repeat = {"None": "off", "Track": "track", "Playlist": "context"}.get(await _run("loop"))

    return {"title": title, "artist": artist, "status": status, "position": position, "duration": duration,
            "shuffle": shuffle, "repeat": repeat, "can_seek": None, "can_next": None, "can_prev": None}


async def _find_linux_spotify_player() -> Optional[str]:
    """The official Spotify Linux client registers as an MPRIS player named
    'spotify' (or 'spotify.instanceNNN' for multiple instances) -- distinct
    from whatever playerctl considers the OS's "current" player."""
    proc = await asyncio.create_subprocess_exec("playerctl", "-l", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout, _ = await proc.communicate()
    for name in stdout.decode().splitlines():
        name = name.strip()
        if name.lower().startswith("spotify"):
            return name
    return None


async def _get_linux_spotify_state() -> Optional[Dict[str, Any]]:
    player = await _find_linux_spotify_player()
    if player is None:
        return None
    return await _get_linux_media_state(player)


async def _extract_smtc_state(session) -> Optional[Dict[str, Any]]:
    playback_info = session.get_playback_info()
    # GlobalSystemMediaTransportControlsSessionPlaybackStatus: 4=Playing, 5=Paused
    status = {4: "Playing", 5: "Paused"}.get(int(playback_info.playback_status))
    if status is None:
        return None

    info = await session.try_get_media_properties_async()
    timeline = session.get_timeline_properties()
    duration = timeline.end_time.total_seconds()
    position = timeline.position.total_seconds()
    if status == "Playing":
        # SMTC's timeline is a snapshot the source app pushes only when it
        # calls UpdateTimelineProperties, not continuously -- live
        # measurement showed this position already 1.5s+ stale by the
        # time it's read here, which every downstream consumer
        # (MediaWidget's progress bar, LyricsDisplay's karaoke sync) then
        # inherits permanently until the next update. Extrapolate forward
        # by how long it's been since that snapshot, same idea as those
        # consumers already do between their own less-frequent updates.
        elapsed = (datetime.now(timezone.utc) - timeline.last_updated_time).total_seconds()
        if elapsed > 0:
            position = min(position + elapsed, duration)
    controls = playback_info.controls
    shuffle = playback_info.is_shuffle_active
    repeat_mode = playback_info.auto_repeat_mode
    return {
        "title": info.title or "",
        "artist": info.artist or "",
        "status": status,
        "position": position,
        "duration": duration,
        # None = the app doesn't report it. Repeat uses the Spotify API's
        # repeat_state names for MediaPlaybackAutoRepeatMode 0/1/2.
        "shuffle": shuffle if isinstance(shuffle, bool) else None,
        "repeat": {0: "off", 1: "track", 2: "context"}.get(int(repeat_mode)) if isinstance(repeat_mode, int) else None,
        "can_seek": controls.is_playback_position_enabled is True,
        "can_next": controls.is_next_enabled is True,
        "can_prev": controls.is_previous_enabled is True,
    }


_smtc_manager = None
_smtc_manager_lock: Optional[asyncio.Lock] = None


async def _get_smtc_manager():
    """One long-lived SMTC session manager shared by every read and by the
    event watcher, rather than a fresh request_async() per poll -- each one
    is another registration with the OS's Now Playing service. The lock
    matters at startup, when the watcher and both poll loops ask at once:
    without it each builds its own and the watcher ends up subscribed to
    one the polls no longer use."""
    global _smtc_manager, _smtc_manager_lock
    if _smtc_manager is None:
        if _smtc_manager_lock is None:
            _smtc_manager_lock = asyncio.Lock()
        async with _smtc_manager_lock:
            if _smtc_manager is None:
                from winsdk.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as SMTC
                _smtc_manager = await SMTC.request_async()
    return _smtc_manager


def _reset_smtc_manager() -> None:
    """Drops the cached manager so the next read builds a fresh one -- for
    when the Now Playing service restarted underneath it."""
    global _smtc_manager, _smtc_manager_lock
    _smtc_manager = None
    _smtc_manager_lock = None


async def _get_windows_media_state() -> Optional[Dict[str, Any]]:
    """Reads now-playing state from SMTC -- the Windows equivalent of playerctl."""
    session_manager = await _get_smtc_manager()
    session = session_manager.get_current_session()
    if session is None:
        return None
    return await _extract_smtc_state(session)


async def _find_windows_spotify_session():
    """SMTC's 'current' session is whichever app the OS considers current --
    this instead scans every registered session for Spotify's own (matched
    by its app user model ID), regardless of which one that is."""
    session_manager = await _get_smtc_manager()
    for session in session_manager.get_sessions():
        aumid = session.source_app_user_model_id or ""
        if "spotify" in aumid.lower():
            return session
    return None


async def _get_windows_spotify_state() -> Optional[Dict[str, Any]]:
    session = await _find_windows_spotify_session()
    if session is None:
        return None
    return await _extract_smtc_state(session)


async def poll_media_status(manager: TerminalManager) -> None:
    """Polls the OS's own "current" media session (playerctl on Linux, SMTC
    on Windows) -- whichever app the OS considers current, not necessarily
    Spotify. Published separately from jarvis/sys/media_status (which is
    Spotify-only, populated by clSpotify.py's own status calls) so the
    dashboard's Spotify panel never ends up showing a browser tab's title.
    Woken immediately by watch_media_events on any real change; the 10s
    timeout is only a heartbeat (seeks, missed events)."""
    if CURRENT_OS == "linux":
        if not shutil.which("playerctl"):
            return
        get_media_state = _get_linux_media_state
    elif CURRENT_OS == "windows":
        try:
            import winsdk.windows.media.control  # noqa: F401 -- import check only
        except ImportError:
            logging.warning("winsdk is not installed; Windows media status polling disabled. Run: pip install winsdk")
            return
        get_media_state = _get_windows_media_state
    else:
        return

    last_state = {}
    while True:
        try:
            async with aiomqtt.Client("localhost") as mqtt_client:
                while True:
                    try:
                        current_state = await get_media_state()

                        if current_state:
                            state_changed = False
                            if not last_state:
                                state_changed = True
                            elif any(current_state.get(key) != last_state.get(key) for key in ("title", "artist", "status", "shuffle", "repeat")):
                                state_changed = True

                            if state_changed:
                                await mqtt_client.publish("jarvis/sys/os_media_status", json.dumps(current_state))
                                last_state = current_state

                        try:
                            await asyncio.wait_for(manager.media_trigger.wait(), timeout=10.0)
                            manager.media_trigger.clear()
                        except asyncio.TimeoutError:
                            pass
                    except asyncio.CancelledError:
                        break
                    except Exception as e:
                        logging.error(f"Media polling error: {e}")
                        _reset_smtc_manager()
                        await asyncio.sleep(2)
        except aiomqtt.MqttError:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            break


async def poll_spotify_local_status(manager: TerminalManager) -> None:
    """Polls specifically for a local Spotify client's own media session
    (Spotify-filtered SMTC on Windows, an MPRIS player named 'spotify' on
    Linux) and publishes it to jarvis/sys/spotify_local_status -- lets
    clSpotify.py's status() skip a real Spotify Web API call for its most
    frequent (UI-polling) case. Unlike poll_media_status, this always
    publishes every tick (not only on change) with a 'found' flag, so a
    subscriber can tell "no local Spotify session" from "haven't heard from
    this yet" by freshness alone rather than guessing from silence. Shares
    manager.media_trigger with poll_media_status -- both loops waking on
    the same media-changing-action signal is intentional, and Event.set()
    wakes every waiter, not just one."""
    if CURRENT_OS == "linux":
        if not shutil.which("playerctl"):
            return
        get_spotify_state = _get_linux_spotify_state
    elif CURRENT_OS == "windows":
        try:
            import winsdk.windows.media.control  # noqa: F401 -- import check only
        except ImportError:
            return
        get_spotify_state = _get_windows_spotify_state
    else:
        return

    while True:
        try:
            async with aiomqtt.Client("localhost") as mqtt_client:
                while True:
                    try:
                        state = await get_spotify_state()
                        payload = dict(state, found=True) if state else {"found": False}
                        await mqtt_client.publish("jarvis/sys/spotify_local_status", json.dumps(payload))

                        try:
                            await asyncio.wait_for(manager.media_trigger.wait(), timeout=10.0)
                            manager.media_trigger.clear()
                        except asyncio.TimeoutError:
                            pass
                    except asyncio.CancelledError:
                        break
                    except Exception as e:
                        logging.error(f"Spotify local status polling error: {e}")
                        _reset_smtc_manager()
                        await asyncio.sleep(2)
        except aiomqtt.MqttError:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            break

# --- MEDIA CHANGE LISTENERS ---
class _Debouncer:
    """One change usually fires several OS events a few ms apart (track
    change = media props + playback info + ...); this collapses a burst into
    a single callback."""

    def __init__(self, loop: asyncio.AbstractEventLoop, callback, delay: float = 0.15):
        self._loop = loop
        self._callback = callback
        self._delay = delay
        self._handle = None

    def poke(self) -> None:
        if self._handle is None:
            self._handle = self._loop.call_later(self._delay, self._fire)

    def call_threadsafe(self, fn) -> None:
        # WinRT event handlers run on a thread-pool thread, not the loop's.
        try:
            self._loop.call_soon_threadsafe(fn)
        except RuntimeError:
            pass  # loop already closed (shutting down)

    def poke_threadsafe(self, *_) -> None:
        self.call_threadsafe(self.poke)

    def _fire(self) -> None:
        self._handle = None
        self._callback()


class SmtcEventWatcher:
    """Windows listeners for the OS media session: the keyboard media keys,
    Spotify's own buttons and any other app all change the SMTC state, and
    this turns each change into an immediate poke instead of the next 10s
    poll finding it. Timeline events also fire every ~4.5s while playing for
    nothing but position drift (which the UI already interpolates), so those
    only poke when the position *jumps* -- a seek, from here or inside Spotify
    itself, fires nothing else."""

    SEEK_JUMP_SECONDS = 1.5

    def __init__(self, debouncer: _Debouncer):
        self._debouncer = debouncer
        self._manager = None
        self._manager_tokens: List[Tuple[str, Any]] = []
        self._session_subs: List[Tuple[Any, List[Tuple[str, Any]]]] = []
        self._last_timeline: Dict[str, Tuple[float, float, bool]] = {}  # app id -> (position, monotonic time, playing)

    def _on_timeline_changed(self, session, *_) -> None:
        """WinRT thread. Compares the reported position with where the
        previous one says playback should be by now."""
        try:
            timeline = session.get_timeline_properties()
            playing = int(session.get_playback_info().playback_status) == 4
            position = timeline.position.total_seconds()
            if playing:
                position += max(0.0, (datetime.now(timezone.utc) - timeline.last_updated_time).total_seconds())
            app_id = session.source_app_user_model_id
        except Exception:
            return
        now = time.monotonic()
        last = self._last_timeline.get(app_id)
        self._last_timeline[app_id] = (position, now, playing)
        if last is None:
            return
        expected = last[0] + ((now - last[1]) if last[2] else 0.0)
        if abs(position - expected) > self.SEEK_JUMP_SECONDS:
            self._debouncer.poke_threadsafe()

    async def sync(self) -> None:
        """(Re)subscribes whenever the shared SMTC manager is a new object."""
        manager = await _get_smtc_manager()
        if manager is self._manager:
            return
        # The old manager is dead or replaced; its tokens go with it.
        self._manager = manager
        self._manager_tokens = [
            ("remove_current_session_changed", manager.add_current_session_changed(self._debouncer.poke_threadsafe)),
            ("remove_sessions_changed", manager.add_sessions_changed(self._on_sessions_changed)),
        ]
        self._session_subs = []
        self._resubscribe_sessions()
        self._debouncer.poke()
        logging.info("Listening for Windows media session changes.")

    def _on_sessions_changed(self, *_) -> None:
        self._debouncer.poke_threadsafe()
        self._debouncer.call_threadsafe(self._resubscribe_sessions)

    def _resubscribe_sessions(self) -> None:
        for session, tokens in self._session_subs:
            for remove_name, token in tokens:
                try:
                    getattr(session, remove_name)(token)
                except Exception:
                    pass  # session already gone
        self._session_subs = []
        for session in self._manager.get_sessions():
            self._session_subs.append((session, [
                ("remove_media_properties_changed", session.add_media_properties_changed(self._debouncer.poke_threadsafe)),
                ("remove_playback_info_changed", session.add_playback_info_changed(self._debouncer.poke_threadsafe)),
                ("remove_timeline_properties_changed", session.add_timeline_properties_changed(self._on_timeline_changed)),
            ]))


async def _follow_playerctl(args: List[str], debouncer: _Debouncer) -> None:
    """Pokes on every line `playerctl --follow` prints, restarting it if it exits."""
    while True:
        proc = await asyncio.create_subprocess_exec(
            "playerctl", "--all-players", "--follow", *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async for _ in proc.stdout:
                debouncer.poke()
        finally:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
        await asyncio.sleep(5)


async def watch_media_events(manager: TerminalManager) -> None:
    """Wakes poll_media_status/poll_spotify_local_status the moment the OS's
    media state changes (media keys, track change, a player opening/closing),
    so the dashboard updates immediately instead of on the next heartbeat."""
    loop = asyncio.get_running_loop()
    debouncer = _Debouncer(loop, manager.media_trigger.set)

    if CURRENT_OS == "linux":
        if not shutil.which("playerctl"):
            return
        await asyncio.gather(
            _follow_playerctl(["status"], debouncer),
            _follow_playerctl(["metadata", "--format", "{{artist}} - {{title}}"], debouncer),
        )
    elif CURRENT_OS == "windows":
        try:
            import winsdk.windows.media.control  # noqa: F401 -- import check only
        except ImportError:
            return
        watcher = SmtcEventWatcher(debouncer)
        while True:
            try:
                await watcher.sync()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logging.error(f"Media event subscription failed: {e}")
                _reset_smtc_manager()
            # Also re-subscribes after a poll loop reset the manager (Now Playing service restart).
            await asyncio.sleep(30)

# --- MQTT SERVICE LISTENER ---
async def mqtt_service_listener(manager: TerminalManager) -> None:
    logging.info(f"Terminal Service initialized for {CURRENT_OS.upper()}. Listening on 'pc/system/control'...")
    while True:
        try:
            async with aiomqtt.Client("localhost") as mqtt_client:
                await mqtt_client.subscribe("pc/system/control")
                await mqtt_client.subscribe("jarvis/sys/abort")                  # any abort ("cancel", "stop") also stops a pending shutdown
                await mqtt_client.publish("jarvis/sys/module_ready", json.dumps({"module": "terminal"}))
                async for message in mqtt_client.messages:
                    if str(message.topic) == "jarvis/sys/abort":
                        if manager.shutdown_pending():
                            _, cancel_msg = manager.cancel_shutdown()
                            await mqtt_client.publish("jarvis/feedback", json.dumps({"device": "terminal", "status": "success", "message": cancel_msg, "silent": True}))
                        continue
                    try:
                        payload = json.loads(message.payload.decode('utf-8'))
                        logging.info(f"Command Received: {payload}")
                        
                        action = payload.get("action")

                        if action == "media_refresh":
                            manager.media_trigger.set()
                            continue

                        if action == "list_app_volumes":
                            apps = await asyncio.to_thread(manager.list_app_volumes)
                            await mqtt_client.publish("jarvis/sys/app_volumes", json.dumps({"apps": apps}))
                            continue

                        if action == "list_output_devices":
                            devices = await asyncio.to_thread(manager.list_output_devices)
                            await mqtt_client.publish("jarvis/sys/app_output_devices", json.dumps({"devices": devices}))
                            continue

                        try:
                            # A command that hangs in the OS must not freeze every later one (it once did: one blocked monitor-off stopped the whole service).
                            success, msg = await asyncio.wait_for(asyncio.to_thread(
                                manager.execute_command,
                                action,
                                payload.get("target"),
                                payload.get("level", payload.get("volume")),
                                payload.get("device_id"),
                                payload.get("delay")
                            ), timeout=COMMAND_TIMEOUT_S)
                        except asyncio.TimeoutError:
                            logging.error(f"Command '{action}' did not finish in {COMMAND_TIMEOUT_S:.0f}s; moving on.")
                            success, msg = False, "That took too long and was abandoned."

                        action = payload.get("action")
                        if action in ["media_play", "media_pause", "media_next", "media_prev"]:
                            manager.media_trigger.set()
                            # Short delay to allow playerctl to apply the change before polling
                            await asyncio.sleep(0.5)
                            manager.media_trigger.set()

                        if action in ["set_app_volume", "toggle_app_mute", "toggle_app_playback"] and success:
                            # The caller doesn't know the resulting state (especially
                            # for a mute toggle) without a fresh read -- push one so
                            # the UI re-syncs instead of guessing.
                            apps = await asyncio.to_thread(manager.list_app_volumes)
                            await mqtt_client.publish("jarvis/sys/app_volumes", json.dumps({"apps": apps}))

                        # clDaemon.py's jarvis/feedback handler defaults 'silent' to
                        # False and speaks the message + reopens the mic for a
                        # follow-up otherwise -- fine for a voice-triggered command,
                        # but a UI-driven action (e.g. dragging an app-volume slider)
                        # needs to opt out, same as clSpotify.py's actions already do.
                        await mqtt_client.publish("jarvis/feedback", json.dumps({
                            "device": "terminal",
                            "status": "success" if success else "error",
                            "message": msg,
                            "silent": payload.get("silent", False)
                        }))
                    except json.JSONDecodeError:
                        logging.error("Received malformed JSON data.")
        except aiomqtt.MqttError as e:
            logging.error(f"MQTT Connection Error: {e}")
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            logging.info("Terminal service shutting down.")
            break

# --- MAIN ---
def main():
    parser = argparse.ArgumentParser(description="Microservice Control for OS Terminal")
    parser.add_argument("--open", type=str, help="Open an app or path by dictionary nickname")
    parser.add_argument("--search", type=str, help="Search Google for a query")
    parser.add_argument("--site", type=str, help="Open a direct URL")
    parser.add_argument("--shutdown", action="store_true", help="Shutdown the computer")
    args = parser.parse_args()

    manager = TerminalManager()

    if args.open:
        success, msg = manager.execute_command("open", target=args.open)
        logging.info(msg)
    elif args.search:
        success, msg = manager.execute_command("search", target=args.search)
        logging.info(msg)
    elif args.site:
        success, msg = manager.execute_command("open_site", target=args.site)
        logging.info(msg)
    elif args.shutdown:
        success, msg = manager.execute_command("shutdown")
        logging.info(msg)
    else:
        async def main_loop():
            task1 = asyncio.create_task(mqtt_service_listener(manager))
            task2 = asyncio.create_task(poll_media_status(manager))
            task3 = asyncio.create_task(poll_spotify_local_status(manager))
            task4 = asyncio.create_task(watch_media_events(manager))
            await asyncio.gather(task1, task2, task3, task4)

        try:
            asyncio.run(main_loop())
        except KeyboardInterrupt:
            logging.info("Exiting Service Mode.")

if __name__ == "__main__":
    main()