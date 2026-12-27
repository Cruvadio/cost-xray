from __future__ import annotations

import os
import sys
from contextlib import nullcontext

import pytest

from cost_xray import autostart, background, distribution


def test_only_private_worker_roles_are_dispatched(monkeypatch):
    from cost_xray import materialize_daemon

    requests = []
    monkeypatch.setattr(background, 'serve', lambda: requests.append('worker'))
    monkeypatch.setattr(materialize_daemon, 'main', lambda args: requests.append(args))
    monkeypatch.setattr(distribution.runtime, 'ensure_stdin', lambda: requests.append('pipe'))
    monkeypatch.setenv('COST_XRAY_LOCAL_COUNTS', '0')
    assert distribution.internal(['--cx-worker', '--unsupported']) is None
    assert distribution.internal(['--cx-materialize', '--root', 'somewhere']) is None
    assert distribution.internal(['--tray']) is None
    assert not requests
    assert distribution.internal(['--cx-worker']) == 0
    assert distribution.internal(['--cx-materialize', '--watch']) == 0
    assert requests == ['worker', 'pipe', ['--watch']]
    assert os.environ['COST_XRAY_LOCAL_COUNTS'] == '1'


@pytest.mark.parametrize(('owned', 'worker', 'gui', 'expected'), [
    (True, 'enabled', 'enabled', ['stop', 'gui', 'worker']),
    (False, 'disabled', 'enabled', ['gui']),
    (True, 'other', 'disabled', ['stop']),
    (False, 'other', 'other', []),
])
def test_uninstall_only_affects_current_installation(monkeypatch, owned, worker, gui, expected):
    pytest.importorskip('PySide6')
    from cost_xray import gui_tray

    changes = []
    monkeypatch.setattr(gui_tray, 'window_running', lambda: False)
    monkeypatch.setattr(background, 'capture_guard', lambda *, cleanup: nullcontext())
    monkeypatch.setattr(background, 'status', lambda: dict(owned=owned, autostart=worker))
    monkeypatch.setattr(background, 'control', changes.append)
    monkeypatch.setattr(autostart, 'gui_status', lambda: gui)
    monkeypatch.setattr(autostart, 'set_enabled', lambda value: changes.append('worker' if not value else 'on'))
    monkeypatch.setattr(autostart, 'set_gui_enabled', lambda value: changes.append('gui' if not value else 'on'))
    assert distribution.prepare_uninstall() == 0
    assert changes == expected


def test_uninstall_refuses_active_window_or_capture(tmp_path, monkeypatch):
    pytest.importorskip('PySide6')
    from cost_xray import gui_tray

    monkeypatch.setattr(background, '_root', lambda: tmp_path)
    monkeypatch.setattr(background, 'status', lambda: pytest.fail('must abort before changes'))
    monkeypatch.setattr(gui_tray, 'window_running', lambda: True)
    assert distribution.prepare_uninstall() == 2
    monkeypatch.setattr(gui_tray, 'window_running', lambda: False)
    with background.capture_guard():
        assert distribution.prepare_uninstall() == 1


@pytest.mark.parametrize('previous', [None, 'user-token-cache'])
def test_frozen_vocabulary_is_used_only_by_the_dashboard(tmp_path, monkeypatch, previous):
    import tiktoken

    from cost_xray import analyze

    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(tmp_path), raising=False)
    if previous:
        monkeypatch.setenv('TIKTOKEN_CACHE_DIR', previous)
    else:
        monkeypatch.delenv('TIKTOKEN_CACHE_DIR', raising=False)
    monkeypatch.setattr(tiktoken, 'get_encoding', lambda _: os.environ['TIKTOKEN_CACHE_DIR'])
    assert analyze._encoding() == str(tmp_path / 'encodings-cache')
    assert os.environ.get('TIKTOKEN_CACHE_DIR') == previous
