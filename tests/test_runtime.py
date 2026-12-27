"""Windows packaging tests with synthetic launchers, profiles and registry entries."""
from __future__ import annotations

import os
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import portalocker
import pytest

from cost_xray import autostart, background, runtime


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    profile = tmp_path / 'Тест с пробелами'
    profile.mkdir()
    for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA'):
        monkeypatch.setenv(key, str(profile))
    runtime_sys = SimpleNamespace(frozen=True)
    monkeypatch.setattr(runtime, 'sys', runtime_sys)

    def select(name, *, unpack='_internal'):
        exe = profile / name
        exe.touch()
        directory = profile / unpack
        directory.mkdir(exist_ok=True)
        runtime_sys.executable = str(exe)
        runtime_sys._MEIPASS = runtime_sys.prefix = str(directory)
        return exe

    return select


def test_installed_pair_shares_identity_but_portable_files_do_not(bundle):
    def identity(name, unpack):
        bundle(name, unpack=unpack)
        return runtime.installation_id(runtime.sys.prefix)

    installed = identity('CostXray.exe', '_internal')
    assert identity('cx.exe', '_internal') == installed
    portable = identity('CostXray-1-windows-x64.exe', '_MEI12345')
    assert identity('CostXray-1-windows-x64.exe', '_MEI67890') == portable
    assert identity('renamed.exe', '_MEI54321') != portable
    assert identity('cx.exe', '_MEI12345') != installed
    assert portable != installed


def test_external_agent_does_not_inherit_the_packaged_environment(tmp_path):
    folder = str(tmp_path / '_internal')
    keep = str(tmp_path / '_internal-data')
    env = dict(PATH=os.pathsep.join([folder, folder + os.sep + 'PySide6', keep]),
               _PYI_ARCHIVE_FILE='app.exe', PYINSTALLER_RESET_ENVIRONMENT='1',
               QT_PLUGIN_PATH=folder, QML2_IMPORT_PATH=folder + os.sep + 'qml',
               NO_PROXY='localhost')
    runtime._clean_environment(env, folder)
    assert env == {'PATH': keep, 'NO_PROXY': 'localhost'}


def test_source_launchers_keep_interpreter_and_import_paths(tmp_path, monkeypatch):
    for key in ('HOME', 'USERPROFILE'):
        monkeypatch.setenv(key, str(tmp_path))
    from cost_xray import addon

    monkeypatch.setattr(addon, 'OUT', tmp_path)
    monkeypatch.setenv('PYTHONPATH', str(tmp_path))
    monkeypatch.setattr(subprocess, 'Popen', lambda command, **options: (command, options))
    assert runtime.installation_id(sys.prefix) == os.path.normcase(os.path.abspath(sys.prefix))
    exe = Path(sys.executable)
    if os.name == 'nt':
        exe = exe.with_name('python.exe')
    command, options = background._launch('cost_xray.background')
    assert command == [str(exe), '-I', '-m', 'cost_xray.background']
    assert options['cwd'] == sys.prefix
    command, options = addon._Materializer()._launch()
    root = str(Path(addon.__file__).resolve().parents[1])
    assert command == [sys.executable, '-m', 'cost_xray.materialize_daemon', '--watch']
    assert options['cwd'] == root
    assert options['env']['PYTHONPATH'] == os.pathsep.join((root, str(tmp_path)))


def test_installed_and_portable_logon_commands_are_independent(bundle, monkeypatch):
    values = {}

    def query(key, name):
        if name not in values:
            raise FileNotFoundError
        return values[name]

    registry = SimpleNamespace(
        HKEY_CURRENT_USER=object(), KEY_QUERY_VALUE=1, KEY_SET_VALUE=2, REG_SZ=1,
        CreateKeyEx=lambda *args: nullcontext(), OpenKey=lambda *args: nullcontext(),
        QueryValueEx=query, DeleteValue=lambda key, name: values.pop(name),
        SetValueEx=lambda key, name, _, kind, data: values.update({name: (data, kind)}),
    )
    monkeypatch.setattr(autostart, 'winreg', registry)
    gui = bundle('CostXray.exe')
    bundle('cx.exe')
    autostart.set_gui_enabled(True)
    autostart.set_enabled(True)
    assert values == {
        'CostXray': (f'"{gui}" --cx-worker', 1),
        'CostXrayDashboard': (f'"{gui}" --tray', 1),
    }
    bundle('CostXray.exe')
    assert autostart.gui_status() == autostart.status() == 'enabled'
    autostart.set_enabled(False)
    portable = bundle('Переносной.exe', unpack='_MEI00001')
    assert autostart.gui_status() == 'other'
    with pytest.raises(RuntimeError, match='Another installation'):
        autostart.set_gui_enabled(False)
    autostart.set_enabled(True)
    assert values['CostXray'] == (f'"{portable}" --cx-worker', 1)


@pytest.mark.parametrize('installed', [True, False])
def test_supervisor_gets_independent_runtime_and_reader_reuses_parent(bundle, monkeypatch, installed):
    from cost_xray import addon

    if installed:
        supervisor = bundle('CostXray.exe')
        caller = bundle('cx.exe')
    else:
        caller = supervisor = bundle('Портативная копия.exe', unpack='_MEI12345')
    monkeypatch.setattr(addon, 'OUT', caller.parent)
    monkeypatch.setattr(subprocess, 'Popen', lambda command, **options: (command, options))
    monkeypatch.setenv('_PYI_APPLICATION_HOME_DIR', runtime.sys._MEIPASS)
    monkeypatch.delenv('PYINSTALLER_RESET_ENVIRONMENT', raising=False)
    command, options = background._launch('cost_xray.background')
    assert command == [str(supervisor), '--cx-worker']
    assert options['cwd'] == str(supervisor.parent)
    assert options['env']['PYINSTALLER_RESET_ENVIRONMENT'] == '1'
    assert 'PYINSTALLER_RESET_ENVIRONMENT' not in os.environ

    monkeypatch.setenv('PYINSTALLER_RESET_ENVIRONMENT', '1')
    for command, options in [
        background._launch('cost_xray.materialize_daemon', '--watch', stdin=subprocess.PIPE),
        addon._Materializer()._launch(),
    ]:
        assert command == [str(caller), '--cx-materialize', '--watch']
        assert options['stdin'] == subprocess.PIPE
        assert options['cwd'] == str(caller.parent)
        assert options['env']['COST_XRAY_LOCAL_COUNTS'] == '1'
        assert options['env']['_PYI_APPLICATION_HOME_DIR'] == runtime.sys._MEIPASS
        assert 'PYINSTALLER_RESET_ENVIRONMENT' not in options['env']
    assert os.environ['PYINSTALLER_RESET_ENVIRONMENT'] == '1'


def test_frozen_capture_waits_for_reader_before_cleanup(bundle):
    from cost_xray import addon

    bundle('Portable.exe', unpack='_MEI12345')
    actions = []
    reader = addon._Materializer()
    reader._proc = SimpleNamespace(
        stdin=SimpleNamespace(close=lambda: actions.append('eof')),
        wait=lambda timeout: actions.append(('wait', timeout)),
    )
    reader.finish()
    assert actions == ['eof', ('wait', None)]


def test_gui_lock_check_is_passive_and_scoped_to_this_installation(bundle):
    pytest.importorskip('PySide6')
    from cost_xray import gui_tray

    bundle('CostXray.exe')
    root, suffix = gui_tray._instance_scope()
    assert not gui_tray.window_running() and not root.exists()
    root.mkdir()
    with portalocker.Lock(root / f'gui-{suffix}.lock', mode='a+b', timeout=0):
        bundle('cx.exe')
        assert gui_tray.window_running()
        bundle('Portable.exe', unpack='_MEI12345')
        assert not gui_tray.window_running()
    bundle('cx.exe')
    assert not gui_tray.window_running()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows redirected stdin')
def test_windowed_materializer_recovers_inherited_pipe(bundle, tmp_path):
    script = """
import os, sys
sys.path.insert(0, sys.argv[1])
from cost_xray import runtime
original, sys.stdin = sys.stdin, None
runtime.ensure_stdin()
assert os.read(sys.stdin.buffer.fileno(), 4) == b'wake'
assert os.read(sys.stdin.buffer.fileno(), 4) == b''
sys.stdin.close()
assert os.read(original.buffer.fileno(), 4) == b''
"""
    subprocess.run(
        [sys.executable, '-I', '-B', '-c', script, Path(runtime.__file__).resolve().parents[1]],
        input=b'wake', cwd=tmp_path, check=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW,
    )
