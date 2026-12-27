"""Opt-in Windows logon registration for this Python environment."""
from __future__ import annotations

import sys
from pathlib import Path

try:
    import winreg
except ImportError:
    winreg = None

_RUN = r'Software\Microsoft\Windows\CurrentVersion\Run'
_NAME = 'CostXray'


def _pythonw():
    # Resolving a venv symlink could select the base interpreter instead.
    if not sys.executable:
        raise RuntimeError('Cannot locate the Python environment.')
    return Path(sys.executable).with_name('pythonw.exe')


def _command(launcher):
    return f'"{launcher}" -I -m cost_xray.background'


def _state(key, command):
    try:
        value, kind = winreg.QueryValueEx(key, _NAME)
    except FileNotFoundError:
        return 'disabled'
    if kind == winreg.REG_SZ and value == command:
        return 'enabled'
    return 'other'


def status() -> str:
    """Report registration, without creating the Run key or starting a job."""
    if winreg is None:
        return 'unsupported'
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN, 0,
                            winreg.KEY_QUERY_VALUE) as key:
            return _state(key, _command(_pythonw()))
    except FileNotFoundError:
        return 'disabled'


def set_enabled(enabled: bool) -> None:
    """Change only a missing entry or one matching our exact command."""
    if winreg is None:
        raise RuntimeError('Logon registration requires Windows.')
    if type(enabled) is not bool:
        raise RuntimeError('Specify whether to enable or disable autostart.')

    access = winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
    launcher = _pythonw()
    command = _command(launcher)
    if enabled:
        # Windows Run accepts at most 260 UTF-16 code units, including args.
        if len(command.encode('utf-16-le')) > 260 * 2:
            raise RuntimeError('Autostart command exceeds 260 characters.')
        if not launcher.is_absolute() or not launcher.is_file():
            raise RuntimeError('Autostart requires a local pythonw.exe.')
        handle = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN, 0, access)
    else:
        try:
            handle = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN, 0, access)
        except FileNotFoundError:
            return

    with handle as key:
        state = _state(key, command)
        if state == 'other':
            raise RuntimeError('Another installation owns the CostXray entry.')
        if enabled and state == 'disabled':
            winreg.SetValueEx(key, _NAME, 0, winreg.REG_SZ, command)
        elif not enabled and state == 'enabled':
            winreg.DeleteValue(key, _NAME)
