from __future__ import annotations

from contextlib import nullcontext
from pathlib import PureWindowsPath
from types import SimpleNamespace

import pytest

_RUN = r'Software\Microsoft\Windows\CurrentVersion\Run'
_DIR = r'C:\Проекты\Xray & tools\.venv\Scripts'
_COMMAND = f'"{_DIR}\\pythonw.exe" -I -m cost_xray.background'
_GUI_COMMAND = f'"{_DIR}\\pythonw.exe" -I -m cost_xray.gui --tray'


class _Launcher(PureWindowsPath):
    def is_file(self):
        return True


class _Registry:
    HKEY_CURRENT_USER = object()
    KEY_QUERY_VALUE, KEY_SET_VALUE, REG_SZ = 1, 2, 1

    def __init__(self):
        self.entries = None
        self.changes = []

    def OpenKey(self, hive, path, reserved, access):
        assert hive is self.HKEY_CURRENT_USER
        assert path == _RUN and reserved == 0
        assert access in (1, 3)
        if self.entries is None:
            raise FileNotFoundError
        return nullcontext(access)

    def CreateKeyEx(self, hive, path, reserved, access):
        if self.entries is None:
            self.entries = {}
        return self.OpenKey(hive, path, reserved, access)

    def QueryValueEx(self, key, name):
        assert key & self.KEY_QUERY_VALUE
        if name not in self.entries:
            raise FileNotFoundError
        return self.entries[name]

    def SetValueEx(self, key, name, reserved, kind, value):
        assert key & self.KEY_SET_VALUE and reserved == 0
        self.entries[name] = value, kind
        self.changes.append('set')

    def DeleteValue(self, key, name):
        assert key & self.KEY_SET_VALUE
        del self.entries[name]
        self.changes.append('delete')


@pytest.fixture(autouse=True)
def registry(monkeypatch):
    from cost_xray import autostart

    backend = _Registry()
    monkeypatch.setattr(autostart, 'winreg', backend)
    monkeypatch.setattr(autostart, 'Path', _Launcher)
    interpreter = SimpleNamespace(executable=f'{_DIR}\\python.exe')
    monkeypatch.setattr(autostart, 'sys', interpreter)
    return backend


def test_opt_in_and_removal_are_idempotent(registry):
    from cost_xray import autostart

    assert autostart.status() == 'disabled'
    autostart.set_enabled(False)
    assert registry.entries is None
    autostart.set_enabled(True)
    assert registry.entries == {'CostXray': (_COMMAND, registry.REG_SZ)}
    assert autostart.status() == 'enabled'
    registry.entries['Other'] = ('some app', registry.REG_SZ)
    autostart.set_enabled(True)
    autostart.set_enabled(False)
    autostart.set_enabled(False)
    assert autostart.status() == 'disabled'
    assert registry.entries == {'Other': ('some app', registry.REG_SZ)}
    assert registry.changes == ['set', 'delete']


def test_tray_and_background_startup_are_independent(registry):
    from cost_xray import autostart

    assert autostart.gui_status() == 'disabled'
    autostart.set_gui_enabled(False)
    assert registry.entries is None
    autostart.set_gui_enabled(True)
    autostart.set_gui_enabled(True)
    assert autostart.gui_status() == 'enabled'
    assert autostart.status() == 'disabled'
    autostart.set_enabled(True)
    assert registry.entries == {
        'CostXrayDashboard': (_GUI_COMMAND, registry.REG_SZ),
        'CostXray': (_COMMAND, registry.REG_SZ),
    }
    autostart.set_gui_enabled(False)
    autostart.set_gui_enabled(False)
    assert autostart.gui_status() == 'disabled'
    assert autostart.status() == 'enabled'
    assert registry.changes == ['set', 'set', 'delete']


def test_gui_startup_cli_controls_its_own_entry(registry, capsys):
    from cost_xray import cli

    for action, expected in [('status', 'disabled'), ('on', 'enabled'), ('off', 'disabled')]:
        assert cli.main(['gui-startup', action]) == 0
        assert capsys.readouterr().out.strip() == f'Dashboard startup: {expected}'
    assert registry.changes == ['set', 'delete']


@pytest.mark.parametrize('existing', [
    (_GUI_COMMAND.replace(_DIR, r'D:\Other\.venv\Scripts'), 1),
    (_GUI_COMMAND.removesuffix(' --tray'), 1),
    (_GUI_COMMAND, 2),
    (_COMMAND, 1),
])
def test_foreign_dashboard_registration_is_preserved(registry, existing):
    from cost_xray import autostart

    registry.entries = {'CostXrayDashboard': existing}
    assert autostart.gui_status() == 'other'
    for enabled in (True, False):
        with pytest.raises(RuntimeError, match='CostXrayDashboard'):
            autostart.set_gui_enabled(enabled)
    autostart.set_enabled(True)
    autostart.set_enabled(False)
    assert registry.entries == {'CostXrayDashboard': existing}


def test_requires_explicit_boolean(registry):
    from cost_xray import autostart

    with pytest.raises(RuntimeError, match='enable or disable'):
        autostart.set_enabled('false')
    with pytest.raises(RuntimeError, match='enable or disable'):
        autostart.set_gui_enabled('false')
    assert registry.entries is None


@pytest.mark.parametrize('existing', [
    (_COMMAND.replace(_DIR, r'D:\Previous\.venv\Scripts'), 1),
    (_COMMAND + ' --extra', 1),
    (_COMMAND, 2),
    ('', 1),
])
def test_foreign_registration_is_preserved(registry, existing):
    from cost_xray import autostart

    registry.entries = {'CostXray': existing}
    assert autostart.status() == 'other'
    for enabled in (True, False):
        with pytest.raises(RuntimeError, match='Another installation'):
            autostart.set_enabled(enabled)
    assert registry.entries == {'CostXray': existing}
    assert not registry.changes


def test_missing_launcher_still_allows_cleanup(registry, monkeypatch):
    from cost_xray import autostart

    monkeypatch.setattr(_Launcher, 'is_file', lambda self: False)
    with pytest.raises(RuntimeError, match='pythonw'):
        autostart.set_enabled(True)
    assert registry.entries is None
    registry.entries = {'CostXray': (_COMMAND, registry.REG_SZ)}
    autostart.set_enabled(False)
    assert registry.entries == {}


def test_length_limit_counts_utf16_and_arguments(registry):
    from cost_xray import autostart

    suffix = 'x' * (260 - len(_COMMAND))
    autostart.sys.executable = f'{_DIR}{suffix}\\python.exe'
    autostart.set_enabled(True)
    autostart.set_enabled(False)
    autostart.sys.executable = f'{_DIR}{suffix[1:]}🚀\\python.exe'
    with pytest.raises(RuntimeError, match='260'):
        autostart.set_enabled(True)
    assert registry.entries == {}


def test_windows_only(monkeypatch):
    from cost_xray import autostart

    monkeypatch.setattr(autostart, 'winreg', None)
    assert autostart.status() == 'unsupported'
    assert autostart.gui_status() == 'unsupported'
    with pytest.raises(RuntimeError, match='Windows'):
        autostart.set_enabled(True)
    with pytest.raises(RuntimeError, match='Windows'):
        autostart.set_gui_enabled(True)


def test_access_errors_propagate(registry, monkeypatch):
    from cost_xray import autostart

    def denied(*args):
        raise PermissionError

    monkeypatch.setattr(registry, 'OpenKey', denied)
    with pytest.raises(PermissionError):
        autostart.status()
    with pytest.raises(PermissionError):
        autostart.set_enabled(True)
    assert not registry.changes
