"""Opt-in Windows logon registration for this installation."""
from __future__ import annotations

import sys
from pathlib import Path

from cost_xray import runtime

try:
    import winreg
except ImportError:
    winreg = None

_RUN = r'Software\Microsoft\Windows\CurrentVersion\Run'
_WORKER = 'CostXray'
_GUI = 'CostXrayDashboard'
_MODULES = {_WORKER: 'cost_xray.background', _GUI: 'cost_xray.gui --tray'}


def _launcher():
    if runtime.frozen():
        return runtime.app_executable()
    # Resolving a venv symlink could select the base interpreter instead.
    if not sys.executable:
        raise RuntimeError('Cannot locate the Python environment.')
    return Path(sys.executable).with_name('pythonw.exe')


def _command(name, launcher):
    if runtime.frozen():
        flag = '--tray' if name == _GUI else '--cx-worker'
        return f'"{launcher}" {flag}'
    return f'"{launcher}" -I -m {_MODULES[name]}'


def _state(key, name, command):
    try:
        value, kind = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return 'disabled'
    if kind == winreg.REG_SZ and value == command:
        return 'enabled'
    return 'other'


def _status(name: str) -> str:
    """Report registration, without creating the Run key or starting a job."""
    if winreg is None:
        return 'unsupported'
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN, 0,
                            winreg.KEY_QUERY_VALUE) as key:
            return _state(key, name, _command(name, _launcher()))
    except FileNotFoundError:
        return 'disabled'


def _set_enabled(name: str, enabled: bool) -> None:
    """Change only a missing entry or one matching our exact command."""
    if winreg is None:
        raise RuntimeError('Logon registration requires Windows.')
    if type(enabled) is not bool:
        raise RuntimeError('Specify whether to enable or disable autostart.')

    access = winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
    launcher = _launcher()
    command = _command(name, launcher)
    if enabled:
        # Windows Run accepts at most 260 UTF-16 code units, including args.
        if len(command.encode('utf-16-le')) > 260 * 2:
            raise RuntimeError('Autostart command exceeds 260 characters.')
        if not launcher.is_absolute() or not launcher.is_file():
            raise RuntimeError(f'Autostart requires a local {launcher.name}.')
        handle = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _RUN, 0, access)
    else:
        try:
            handle = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN, 0, access)
        except FileNotFoundError:
            return

    with handle as key:
        state = _state(key, name, command)
        if state == 'other':
            raise RuntimeError(f'Another installation owns the {name} entry.')
        if enabled and state == 'disabled':
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, command)
        elif not enabled and state == 'enabled':
            winreg.DeleteValue(key, name)


def status() -> str:
    return _status(_WORKER)


def set_enabled(enabled: bool) -> None:
    _set_enabled(_WORKER, enabled)


def gui_status() -> str:
    return _status(_GUI)


def set_gui_enabled(enabled: bool) -> None:
    """Control tray startup independently of the background report worker."""
    _set_enabled(_GUI, enabled)
