"""Iniciar com o sistema: registro do usuário no Windows, ~/.config/autostart no Linux."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from . import APP_ID, APP_NAME

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def launch_command() -> list[str]:
    """Comando que abre o app minimizado na bandeja."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--minimized"]
    exe = Path(sys.executable)
    if sys.platform == "win32":
        pythonw = exe.with_name("pythonw.exe")
        if pythonw.exists():
            exe = pythonw
    return [str(exe), "-m", "netmonitor", "--minimized"]


def _desktop_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "autostart" / "monitor-internet.desktop"


def desktop_entry(command: list[str]) -> str:
    exec_line = " ".join(_quote_desktop(c) for c in command)
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        "Comment=Monitora a conexão de internet e o Wi-Fi\n"
        f"Exec={exec_line}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )


def _quote_desktop(arg: str) -> str:
    if arg and not any(ch in arg for ch in ' \t"\'\\$`'):
        return arg
    escaped = arg.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
    return f'"{escaped}"'


def is_enabled(key_path: str = RUN_KEY, value_name: str = APP_ID) -> bool:
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                winreg.QueryValueEx(key, value_name)
                return True
        except OSError:
            return False
    return _desktop_path().exists()


def set_enabled(enabled: bool, key_path: str = RUN_KEY, value_name: str = APP_ID,
                command: list[str] | None = None) -> None:
    command = command or launch_command()
    if sys.platform == "win32":
        import winreg

        if enabled:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0,
                                    winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ,
                                  subprocess.list2cmdline(command))
        else:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0,
                                    winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, value_name)
            except OSError:
                pass
        return
    path = _desktop_path()
    if enabled:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(desktop_entry(command), encoding="utf-8")
    else:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
