"""Stable Windows launch paths and child processes for PyInstaller bundles."""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path


def frozen() -> bool:
    return bool(getattr(sys, 'frozen', False))


def app_executable() -> Path:
    """Unify the installed launchers, but keep each portable copy distinct."""
    exe = Path(sys.executable).resolve()
    bundle = getattr(sys, '_MEIPASS', None)
    if (exe.name.casefold() == 'cx.exe' and bundle
            and Path(bundle).resolve() == exe.parent / '_internal'):
        return exe.with_name('CostXray.exe')
    return exe


def installation_id(prefix: str) -> str:
    # A onefile bundle's sys.prefix points to a new temporary directory on every run.
    path = app_executable() if frozen() else prefix
    return os.path.normcase(os.path.abspath(path))


def _clean_environment(env, bundle):
    base = os.path.normcase(os.path.normpath(bundle))
    for key in list(env):
        if key.startswith('_PYI_') or key in ('_MEIPASS2', 'PYINSTALLER_RESET_ENVIRONMENT'):
            del env[key]
        elif key.upper() in ('PATH', 'QT_PLUGIN_PATH', 'QML2_IMPORT_PATH'):
            keep = []
            for entry in env[key].split(os.pathsep):
                normalized = os.path.normcase(os.path.normpath(entry.strip('"')))
                if normalized != base and not normalized.startswith(base + os.sep):
                    keep.append(entry)
            if keep:
                env[key] = os.pathsep.join(keep)
            else:
                del env[key]


@contextmanager
def external_agent(env):
    """Prevent Codex/Claude and their children from loading the bundle's DLLs."""
    if not frozen() or sys.platform != 'win32':
        yield
        return
    import ctypes

    _clean_environment(env, sys._MEIPASS)
    set_directory = ctypes.windll.kernel32.SetDllDirectoryW
    if not set_directory(None):
        raise ctypes.WinError()
    try:
        yield
    finally:
        if not set_directory(sys._MEIPASS):
            raise ctypes.WinError()


def frozen_child(module: str, *args: str) -> tuple[list[str], str, dict[str, str]]:
    env = dict(os.environ, COST_XRAY_LOCAL_COUNTS='1')
    if module == 'cost_xray.background':
        # The supervisor outlives the GUI. Give it its own onefile extraction.
        exe = app_executable()
        flag = '--cx-worker'
        env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    elif module == 'cost_xray.materialize_daemon':
        # This reader exits on pipe EOF and shares its parent's unpacked files.
        exe = Path(sys.executable)
        flag = '--cx-materialize'
        env.pop('PYINSTALLER_RESET_ENVIRONMENT', None)
    else:
        raise ValueError(f'Unsupported bundled module: {module}')
    return [str(exe), flag, *args], str(exe.parent), env


def ensure_stdin() -> None:
    """Restore a redirected pipe if the Windows GUI bootloader omitted sys.stdin."""
    if sys.stdin is not None or os.name != 'nt':
        return
    import _winapi
    import msvcrt

    handle = _winapi.GetStdHandle(_winapi.STD_INPUT_HANDLE)
    if not handle:
        raise RuntimeError('No materializer input pipe.')
    # An fd created by open_osfhandle owns its handle. Leave the original intact.
    process = _winapi.GetCurrentProcess()
    copy = _winapi.DuplicateHandle(process, handle, process, 0, False, _winapi.DUPLICATE_SAME_ACCESS)
    try:
        fd = msvcrt.open_osfhandle(copy, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _winapi.CloseHandle(copy)
        raise
    sys.stdin = os.fdopen(fd, 'r', encoding='utf-8')
