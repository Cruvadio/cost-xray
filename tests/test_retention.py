import json
import os
import stat
import time
from pathlib import Path
from types import SimpleNamespace

import portalocker
import pytest

from cost_xray import LOGIC_VERSION, raw_codec
from cost_xray.retention import prune

_SKIP = {'sessions': 0, 'bytes': 0, 'skipped': 1}
_OLD = time.time() - 10 * 86400


def _write(path, obj):
    path.write_text(json.dumps(obj) + '\n', encoding='utf-8')
    os.utime(path, (_OLD, _OLD))


def _edit(path, **updates):
    _write(path, json.loads(path.read_text(encoding='utf-8')) | updates)


def _session(root, agent='claude', transport='http'):
    d = root / agent / 'example'
    d.mkdir(parents=True)
    ident = {'session_id': d.name, 'agent': agent, 'n_turns': 1}
    _write(d / 'meta.json', {**ident, 'last_seen': _OLD, 'first_seen': _OLD})
    usage = {'input_tokens': 13, 'output_tokens': 8}
    columns = {'fresh': 13, 'cached': 0, 'rewrote': 0, 'output': 8}
    raw = d / 'raw.jsonl'
    if transport == 'websocket':
        frames = [
            {'type': 'response.create', 'generate': False},
            {'type': 'response.create', 'input': 'Hello!'},
            {'type': 'response.completed', 'response': {'usage': usage}},
            {'type': 'codex.rate_limits'},
        ]
        raw.write_text(''.join(json.dumps({'ts': _OLD, 'transport': transport, 'type': f['type'],
                                           'frame': f}) + '\n' for f in frames), encoding='utf-8')
    else:
        body = {'usage': usage}
        request = {'input': 'Hello!'}
        response = {'streaming': False, 'body': body}
        if agent == 'claude':
            request = {'messages': [{'role': 'user', 'content': 'Hello!'}]}
        if transport == 'sse':
            event = ({'type': 'message_stop'} if agent == 'claude'
                     else {'type': 'response.completed', 'response': body})
            response = {'streaming': True, 'events': [event]}
        raw_codec.append_record(d, {'ts': _OLD, 'status': 200, 'request': request,
                                    'usage': usage if agent == 'claude' else None,
                                    'response': response})
    for path in d.glob('*.jsonl'):
        os.utime(path, (_OLD, _OLD))
    _write(d / 'derived.jsonl', {'turn': 0, 'ts': _OLD, 'usage': columns, 'bill': 0.0001})
    _write(d / 'summary.json', {**ident, 'logic_version': LOGIC_VERSION, 'columns': columns,
                                'raw_offset': raw.stat().st_size, 'bill': 0.0001})
    return d


def _contents(d):
    return {p.name: p.read_bytes() for p in d.iterdir() if p.is_file()}


@pytest.mark.parametrize(('agent', 'transport'), [
    ('claude', 'http'), ('claude', 'sse'), ('codex', 'http'), ('codex', 'sse'),
    ('codex', 'websocket'),
])
def test_preview_then_apply_preserves_reports(tmp_path, agent, transport):
    d = _session(tmp_path, agent, transport)
    (d / 'report.html').write_bytes(b'report')
    (d / 'nested').mkdir()
    nested = d / 'nested' / 'raw.jsonl'
    nested.write_bytes(b'other')
    before = _contents(d)
    amount = len(before['raw.jsonl']) + len(before.get('blocks.jsonl', b''))
    expected = {'sessions': 1, 'bytes': amount, 'skipped': 0}
    assert prune(tmp_path, 3) == expected
    assert _contents(d) == before
    assert prune(tmp_path, 3, apply=True) == expected
    assert _contents(d) == {k: v for k, v in before.items() if k not in ('raw.jsonl', 'blocks.jsonl')} | {'.pruned': b''}
    assert nested.read_bytes() == b'other'
    assert prune(tmp_path, 3, apply=True) == _SKIP


def test_empty_root_and_foreign_agents(tmp_path):
    expected = {'sessions': 0, 'bytes': 0, 'skipped': 0}
    assert prune(tmp_path / 'missing', 1, apply=True) == expected
    assert prune(tmp_path, 1, apply=True) == expected
    foreign = _session(tmp_path, 'codex-desktop')
    (tmp_path / 'claude' / 'empty').mkdir(parents=True)
    (tmp_path / 'claude' / '_rollup.json').write_bytes(b'{}')
    assert prune(tmp_path, 1, apply=True) == _SKIP
    assert (foreign / 'raw.jsonl').is_file()


@pytest.mark.parametrize('days', [0, -1, 0.5, True, None, '2'])
def test_invalid_days(tmp_path, days):
    with pytest.raises(ValueError):
        prune(tmp_path, days, apply=True)


@pytest.mark.parametrize('filename', ['raw.jsonl', 'blocks.jsonl', 'meta.json'])
def test_fresh_mtime(tmp_path, filename):
    d = _session(tmp_path)
    (d / filename).touch()
    assert prune(tmp_path, 3, apply=True) == _SKIP
    assert not (d / '.pruned').exists()


@pytest.mark.parametrize(('filename', 'updates'), [
    ('meta.json', {'last_seen': time.time()}),
    ('meta.json', {'last_seen': float('nan')}),
    ('meta.json', {'n_turns': 2}),
    ('meta.json', {'agent': 'codex'}),
    ('summary.json', {'logic_version': LOGIC_VERSION - 1}),
    ('summary.json', {'raw_offset': 0}),
    ('summary.json', {'session_id': 'other'}),
    ('summary.json', {'n_turns': 0}),
    ('summary.json', {'columns': {}}),
    ('summary.json', {'bill': -1}),
    ('derived.jsonl', {'usage': {}}),
    ('raw.jsonl', {'ts': time.time()}),
    ('raw.jsonl', {'usage': None}),
    ('raw.jsonl', {'status': 500}),
])
def test_stale_or_invalid_data(tmp_path, filename, updates):
    d = _session(tmp_path)
    _edit(d / filename, **updates)
    if filename == 'raw.jsonl':
        _edit(d / 'summary.json', raw_offset=(d / filename).stat().st_size)
    before = _contents(d)
    assert prune(tmp_path, 1, apply=True) == _SKIP
    assert _contents(d) == before


@pytest.mark.parametrize('filename', ['raw.jsonl', 'blocks.jsonl', 'derived.jsonl',
                                      'summary.json', 'meta.json'])
def test_malformed_data(tmp_path, filename):
    d = _session(tmp_path)
    path = d / filename
    path.write_bytes(b'{')
    os.utime(path, (_OLD, _OLD))
    if filename == 'raw.jsonl':
        _edit(d / 'summary.json', raw_offset=1)
    assert prune(tmp_path, 1, apply=True) == _SKIP
    assert (d / 'raw.jsonl').is_file()


def test_incomplete_websocket_despite_current_offset(tmp_path):
    d = _session(tmp_path, 'codex', 'websocket')
    raw = d / 'raw.jsonl'
    with raw.open('ab') as stream:
        stream.write(raw.read_bytes().splitlines(keepends=True)[1])
    os.utime(raw, (_OLD, _OLD))
    _edit(d / 'summary.json', raw_offset=raw.stat().st_size)
    assert prune(tmp_path, 1, apply=True) == _SKIP
    assert raw.is_file()


def test_busy_session_and_existing_marker(tmp_path):
    d = _session(tmp_path)
    with portalocker.Lock(d / '.materialize.lock', mode='a+b', timeout=0):
        assert prune(tmp_path, 1, apply=True) == _SKIP
    (d / '.pruned').write_bytes(b'existing')
    assert prune(tmp_path, 1, apply=True) == _SKIP
    assert (d / '.pruned').read_bytes() == b'existing'
    assert (d / 'raw.jsonl').is_file()


@pytest.mark.parametrize('name', ['raw.jsonl', 'blocks.jsonl'])
def test_locked_capture(tmp_path, name):
    d = _session(tmp_path)
    with portalocker.Lock(d / name, mode='r+b', timeout=0):
        assert prune(tmp_path, 1, apply=True) == _SKIP
    assert not (d / '.pruned').exists()
    assert prune(tmp_path, 1, apply=True)['sessions'] == 1


def test_first_unlink_denied_allows_retry(tmp_path, monkeypatch):
    d = _session(tmp_path)
    original = Path.unlink

    def deny_raw(path):
        if path == d / 'raw.jsonl':
            raise PermissionError
        original(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'unlink', deny_raw)
        assert prune(tmp_path, 1, apply=True) == _SKIP
    assert not (d / '.pruned').exists()
    assert prune(tmp_path, 1, apply=True)['sessions'] == 1


def test_hardlink(tmp_path):
    d = _session(tmp_path)
    (tmp_path / 'copy').hardlink_to(d / 'blocks.jsonl')
    assert prune(tmp_path, 1, apply=True) == _SKIP
    assert (d / 'raw.jsonl').is_file()


@pytest.mark.parametrize('part', ['root', 'agent', 'session', 'raw.jsonl', 'blocks.jsonl',
                                  'meta.json', 'summary.json', 'derived.jsonl', '.materialize.lock'])
def test_reparse_points_even_if_not_symlinks(tmp_path, part, monkeypatch):
    d = _session(tmp_path)
    (d / '.materialize.lock').touch()
    target = {'root': tmp_path, 'agent': d.parent, 'session': d}.get(part, d / part)
    original = Path.lstat

    def fake_lstat(path):
        if path == target:
            return SimpleNamespace(st_mode=original(path).st_mode,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return original(path)

    monkeypatch.setattr(Path, 'lstat', fake_lstat)
    assert prune(tmp_path, 1, apply=True) == _SKIP
    assert (d / 'raw.jsonl').is_file()


def test_partial_failure_keeps_resume_guard_and_report(tmp_path, monkeypatch):
    d = _session(tmp_path)
    original = Path.unlink
    size = (d / 'raw.jsonl').stat().st_size

    def busy_blocks(path):
        assert (d / '.pruned').is_file()
        if path == d / 'blocks.jsonl':
            raise PermissionError
        original(path)

    monkeypatch.setattr(Path, 'unlink', busy_blocks)
    assert prune(tmp_path, 2, apply=True) == {'sessions': 0, 'bytes': size, 'skipped': 1}
    assert (d / '.pruned').is_file()
    assert (d / 'summary.json').is_file()
