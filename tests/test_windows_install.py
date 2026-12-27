"""Exercise the PowerShell scripts offline, with only synthetic executables on PATH."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='Windows PowerShell scripts')

_REPO = Path(__file__).resolve().parents[1]
_STATUS = 'cx service status --json'

# Windows PowerShell must run real .exe files to set $LASTEXITCODE. One tiny
# .NET Framework console app stands in for uv, the venv interpreter and cx.
_STUB = r"""
using System;
using System.IO;
using System.Reflection;

class Fixture {
    static int Main(string[] args) {
        string self = Assembly.GetExecutingAssembly().Location;
        string name = Path.GetFileNameWithoutExtension(self);
        string op = name + " " + String.Join(" ", args);
        string home = Environment.GetEnvironmentVariable("USERPROFILE");
        if (op == "cx --fixture-wait" || op == "cx-gui --fixture-wait") {
            Console.ReadLine();
            return 0;
        }
        if (op.StartsWith("python -I -c ")) {
            if (args[2].Contains("sys.version_info")) op = "version";
            else if (args[2].Contains("find_spec")) {
                op = "probe";
                Console.WriteLine(Environment.GetEnvironmentVariable("PACKAGE"));
            } else if (args[2].Contains("cost_xray.background") &&
                       args[2].Contains("PySide6.QtWidgets")) op = "imports";
        }
        File.AppendAllText(Path.Combine(home, "calls"), op + Environment.NewLine);
        if (op.StartsWith(Environment.GetEnvironmentVariable("FAIL") ?? "never")) return 9;
        if (op.EndsWith(" service status --json")) {
            Console.WriteLine(Environment.GetEnvironmentVariable("STATUS"));
        } else if (op == "uv venv --python 3.12 .venv") {
            Directory.CreateDirectory(@".venv\Scripts");
            File.WriteAllText(@".venv\pyvenv.cfg", "");
            File.Copy(self, @".venv\Scripts\python.exe");
        } else if (op.StartsWith("uv pip install ")) {
            File.Copy(self, @".venv\Scripts\cx.exe", true);
            if (Environment.GetEnvironmentVariable("FAIL") != "gui-launcher")
                File.Copy(self, @".venv\Scripts\cx-gui.exe", true);
        }
        return 0;
    }
}
"""


@pytest.fixture(scope='module')
def stub(tmp_path_factory):
    root = tmp_path_factory.mktemp('launchers')
    compiler = Path(os.environ['SystemRoot']) / 'Microsoft.NET/Framework/v4.0.30319/csc.exe'
    if not compiler.is_file():
        pytest.skip('Requires the Windows .NET Framework compiler')
    (root / 'fixture.cs').write_text(_STUB, encoding='ascii')
    subprocess.run(
        [compiler, '/nologo', '/out:uv.exe', 'fixture.cs'], cwd=root, check=True, timeout=30,
        env=dict(os.environ, TEMP=str(root), TMP=str(root)),
    )
    return root / 'uv.exe'


@pytest.fixture
def project(tmp_path, stub):
    root = tmp_path / 'Проект с пробелами'
    root.mkdir()
    for script in ('install.ps1', 'uninstall.ps1'):
        shutil.copyfile(_REPO / script, root / script)
    return root


def _existing(root, stub, *, launcher=True):
    scripts = root / '.venv/Scripts'
    scripts.mkdir(parents=True)
    (root / '.venv/pyvenv.cfg').touch()
    shutil.copyfile(stub, scripts / 'python.exe')
    if launcher:
        shutil.copyfile(stub, scripts / 'cx.exe')


def _invoke(root, stub, *args, running=True, owned=True, startup='enabled', gui_startup=None,
            package='current', fail='never', error=False):
    home = root.parent
    status = dict(running=running, owned=owned, autostart=startup)
    if gui_startup is not None:
        status['gui_autostart'] = gui_startup
    env = dict(os.environ, PATH=str(stub.parent), TEMP=str(home), TMP=str(home),
               USERPROFILE=str(home), HOME=str(home), LOCALAPPDATA=str(home), APPDATA=str(home),
               STATUS=json.dumps(status), PACKAGE=package, FAIL=fail)
    result = subprocess.run(
        [shutil.which('powershell.exe'), '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
         'Bypass', '-File', root / args[0], *args[1:]], cwd=home, env=env,
        capture_output=True, timeout=30,
    )
    assert (result.returncode != 0) == error, (result.stdout, result.stderr)
    trace = home / 'calls'
    return trace.read_text(encoding='utf-8').splitlines() if trace.exists() else []


def _pip(root, *, remove=False, dev=False):
    python = root / '.venv/Scripts/python.exe'
    if remove:
        return f'uv pip uninstall --python {python} cost-xray'
    target = '.[windows,dev]' if dev else '.[windows]'
    return f'uv pip install --python {python} -e {target}'


def test_fresh_install_does_not_enable_background(project, stub):
    assert _invoke(project, stub, 'install.ps1', '-Dev') == [
        'uv venv --python 3.12 .venv', 'version', _pip(project, dev=True), 'imports',
    ]


@pytest.mark.parametrize(('running', 'owned'), [(True, True), (True, False), (False, True)])
def test_restart_only_a_running_owned_process(project, stub, running, owned):
    _existing(project, stub)
    expected = ['version', 'probe', _STATUS]
    if running and owned:
        expected.append('cx stop')
    expected.extend([_pip(project), 'imports'])
    if running and owned:
        expected.append('cx start')
    assert _invoke(project, stub, 'install.ps1', running=running, owned=owned,
                   gui_startup='enabled') == expected


@pytest.mark.parametrize(('owned', 'startup', 'gui_startup', 'commands'), [
    (True, 'enabled', None, ['cx stop', 'cx autostart off']),
    (True, 'enabled', 'enabled', ['cx stop', 'cx autostart off', 'cx gui-startup off']),
    (True, 'other', 'disabled', ['cx stop']),
    (False, 'other', 'enabled', ['cx gui-startup off']),
    (False, 'disabled', 'other', []),
    (False, 'unsupported', 'unsupported', []),
])
def test_remove_only_local_package(project, stub, owned, startup, gui_startup, commands):
    _existing(project, stub)
    report = project.parent / '.cost-xray/sessions/session.json'
    dependency = project / '.venv/Lib/site-packages/dependency.py'
    for path in (report, dependency, project / 'README.md'):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'preserved')
    assert _invoke(project, stub, 'uninstall.ps1', owned=owned, startup=startup,
                   gui_startup=gui_startup) == [
        'probe', _STATUS, *commands, _pip(project, remove=True),
    ]
    for path in (report, dependency, project / 'README.md'):
        assert path.read_bytes() == b'preserved'


@pytest.mark.parametrize('script', ['install.ps1', 'uninstall.ps1'])
@pytest.mark.parametrize('name', ['cx.exe', 'cx-gui.exe'])
def test_busy_launcher_aborts_before_background_changes(project, stub, script, name):
    _existing(project, stub)
    # Keep a fake dashboard open until the context manager closes its stdin.
    launcher = project / '.venv/Scripts' / name
    if not launcher.exists():
        shutil.copyfile(stub, launcher)
    with subprocess.Popen([launcher, '--fixture-wait'], cwd=project, stdin=subprocess.PIPE,
                          env=dict(os.environ, USERPROFILE=str(project.parent))) as dashboard:
        assert _invoke(project, stub, script, error=True) == (
            ['version'] if script == 'install.ps1' else []
        )
        assert dashboard.poll() is None


@pytest.mark.parametrize('package', ['legacy', 'absent'])
def test_upgrade_without_background_support(project, stub, package):
    _existing(project, stub, launcher=False)
    assert _invoke(project, stub, 'install.ps1', package=package) == [
        'version', 'probe', _pip(project), 'imports',
    ]


def test_uninstall_without_venv_is_harmless(project, stub):
    assert _invoke(project, stub, 'uninstall.ps1') == []


def test_missing_launcher_falls_back_to_local_interpreter(project, stub):
    _existing(project, stub, launcher=False)
    module = 'python -I -m cost_xray.cli'
    assert _invoke(project, stub, 'uninstall.ps1') == [
        'probe', f'{module} service status --json', f'{module} stop',
        f'{module} autostart off', _pip(project, remove=True),
    ]


@pytest.mark.parametrize(('options', 'last'), [
    ({'fail': _STATUS}, _STATUS),
    ({'owned': 'false'}, _STATUS),
    ({'gui_startup': 'unknown'}, _STATUS),
    ({'gui_startup': ['enabled']}, _STATUS),
    ({'fail': 'cx stop'}, 'cx stop'),
    ({'fail': 'cx autostart off'}, 'cx autostart off'),
    ({'fail': 'cx gui-startup off', 'gui_startup': 'enabled'}, 'cx gui-startup off'),
])
def test_uninstall_aborts_if_ownership_or_shutdown_fails(project, stub, options, last):
    _existing(project, stub)
    trace = _invoke(project, stub, 'uninstall.ps1', **options, error=True)
    assert trace[-1] == last
    assert not any(command.startswith('uv ') for command in trace)


@pytest.mark.parametrize('fail', ['imports', 'gui-launcher'])
def test_failed_smoke_check_does_not_restart(project, stub, fail):
    _existing(project, stub)
    assert _invoke(project, stub, 'install.ps1', fail=fail, error=True) == [
        'version', 'probe', _STATUS, 'cx stop', _pip(project), 'imports',
    ]
