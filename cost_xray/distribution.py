"""Entrypoints shared by the Windows GUI and console bootloaders."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from cost_xray import __version__, runtime


def internal(args):
    """Only explicitly supported child roles are executable via the bundled app."""
    if args == ['--cx-worker']:
        from cost_xray import background
        os.environ['COST_XRAY_LOCAL_COUNTS'] = '1'
        background.serve()
        return 0
    if args == ['--cx-materialize', '--watch']:
        runtime.ensure_stdin()
        os.environ['COST_XRAY_LOCAL_COUNTS'] = '1'
        from cost_xray import materialize_daemon
        materialize_daemon.main(['--watch'])
        return 0
    return None


def prepare_uninstall():
    """Called from the installed console launcher before Inno removes any files."""
    import portalocker

    from cost_xray import autostart, background
    from cost_xray.gui_tray import window_running

    try:
        if window_running():
            return 2
        with background.capture_guard(cleanup=True):
            state = background.status()
            if state['owned']:
                background.control('stop')
            if autostart.gui_status() == 'enabled':
                autostart.set_gui_enabled(False)
            if state['autostart'] == 'enabled':
                autostart.set_enabled(False)
    except (OSError, RuntimeError, portalocker.exceptions.LockException):
        return 1
    return 0


def smoke_test(destination):
    """Exercise the packaged Qt plugins, tokenizer and report reader with test data."""
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    from PySide6.QtWidgets import QApplication

    from cost_xray import gui, pricing_map
    from cost_xray.analyze import TOKENIZER
    from cost_xray.dashboard import grouped

    # Smoke checks use the shipped catalog even when a network is available.
    pricing_map._state.update(map=pricing_map._bundled(), at=time.time())
    app = QApplication([sys.argv[0]])
    gui.configure(app)
    window = gui.DashboardWindow()
    window.timer.stop()
    try:
        window.show()
        if not window.jobs.pool.waitForDone(30000):
            return 1
        app.processEvents()
        window.reports.period.group.button(3).click()
        rows = window.reports.selection
        categories = set()
        for calls in grouped(rows, 'session').values():
            parts, _ = window.source.details(calls)
            categories.update(p['category'] for p in parts)
        ok = window.reports.loaded and not window.grab().isNull() and TOKENIZER == 'o200k_base'
        report = dict(ok=ok, frozen=runtime.frozen(), tokenizer=TOKENIZER, calls=len(rows),
                      categories=sorted(categories), version=__version__)
        with Path(destination).open('x', encoding='utf-8') as stream:
            json.dump(report, stream)
        return 0 if ok else 1
    finally:
        window.exit_app()
        window.jobs.pool.waitForDone()
