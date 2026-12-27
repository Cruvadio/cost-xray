"""Manual retention for native captures. The caller excludes live capture on apply."""
from __future__ import annotations

import json
import math
import stat
import time
from contextlib import nullcontext
from pathlib import Path

import portalocker

from cost_xray import LOGIC_VERSION

_RAW = ('raw.jsonl', 'blocks.jsonl')
_FILES = (*_RAW, 'meta.json', 'summary.json', 'derived.jsonl')
_COLUMNS = ('fresh', 'cached', 'rewrote', 'output')


def _require(ok):
    if not ok:
        raise ValueError('Unsafe or incomplete capture')


def _info(path, *, directory=False):
    info = path.lstat()
    _require(not (getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))
    if directory:
        _require(stat.S_ISDIR(info.st_mode))
    else:
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return info


def _optional(path):
    try:
        return _info(path)
    except FileNotFoundError:
        return None


def _check_path(d):
    for parent in (*reversed(d.parents), d):
        _info(parent, directory=True)


def _identity(info):
    # Reading a capture may itself change atime. Compare high-resolution write times.
    if info is not None:
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _unchanged(d, files):
    _check_path(d)
    for name, info in files.items():
        _require(_identity(_optional(d / name)) == _identity(info))


def _number(value):
    _require(type(value) in (float, int) and math.isfinite(value) and value >= 0)
    return value


def _lines(path):
    with path.open('rb') as f:
        for line in f:
            _require(line.endswith(b'\n'))
            yield json.loads(line.decode('utf-8'))


def _has_usage(usage):
    return isinstance(usage, dict) and any(
        _number(usage.get(key, 0)) > 0
        for key in ('input_tokens', 'output_tokens', 'cache_read_input_tokens')
    )


def _check_capture(d, cutoff, files):
    raw = files['raw.jsonl']
    _require(raw and raw.st_size and files['summary.json'] and files['meta.json']
             and files['derived.jsonl'])
    for name in (*_RAW, 'meta.json'):
        if files[name]:
            _require(files[name].st_mtime < cutoff)
    _require(raw.st_mtime_ns <= files['summary.json'].st_mtime_ns)
    meta = json.loads((d / 'meta.json').read_text(encoding='utf-8'))
    summary = json.loads((d / 'summary.json').read_text(encoding='utf-8'))
    for doc in (meta, summary):
        _require(doc['agent'] == d.parent.name and doc['session_id'] == d.name)
    _require(0 < _number(meta['last_seen']) < cutoff)
    _require(summary['logic_version'] == LOGIC_VERSION and type(summary['raw_offset']) is int
             and summary['raw_offset'] == raw.st_size)
    count = summary['n_turns']
    _require(type(count) is int and count > 0 and meta['n_turns'] == count)
    _require(sum(_number(summary['columns'][k]) for k in _COLUMNS) > 0)
    _number(summary['bill'])

    turns = 0
    for turn in _lines(d / 'derived.jsonl'):
        _require(turn['turn'] == turns and sum(_number(turn['usage'][k]) for k in _COLUMNS) > 0)
        turns += 1
    _require(turns == count)
    if files['blocks.jsonl']:
        for entry in _lines(d / 'blocks.jsonl'):
            _require(isinstance(entry, list) and len(entry) == 2 and isinstance(entry[0], str))

    _check_raw(d, cutoff, count)


def _check_raw(d, cutoff, count):
    # A complete JSONL line/offset can also represent an unfinished WebSocket request.
    completed = 0
    pending = False
    for row in _lines(d / 'raw.jsonl'):
        _require(0 < _number(row['ts']) < cutoff)
        if row.get('transport') == 'websocket':
            frame = row['frame']
            if frame['type'] == 'response.create':
                _require(not pending)
                pending = frame.get('generate') is not False
            elif frame['type'] == 'response.completed' and pending:
                _require(_has_usage(frame['response']['usage']))
                completed += 1
                pending = False
            elif frame['type'] in ('response.incomplete', 'response.failed', 'error'):
                raise ValueError('Unfinished response')
        else:
            _require(row['status'] == 200 and isinstance(row['request'], dict))
            response = row['response']
            if d.parent.name == 'claude':
                _require(_has_usage(row['usage']))
                if response.get('streaming'):
                    _require(response['events'][-1]['type'] == 'message_stop')
            elif response.get('streaming'):
                last = response['events'][-1]
                _require(last['type'] == 'response.completed' and _has_usage(last['response']['usage']))
            else:
                body = response['body']
                _require(body.get('status', 'completed') == 'completed' and _has_usage(body['usage']))
            completed += 1
    _require(not pending and completed == count)


def _sessions(root, result):
    try:
        _check_path(root)
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        result['skipped'] += 1
        return
    for agent in ('claude', 'codex'):
        folder = root / agent
        try:
            _info(folder, directory=True)
            for d in folder.iterdir():
                if not stat.S_ISREG(d.lstat().st_mode):
                    yield d
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            result['skipped'] += 1


def _remove(d, files, result):
    marker = d / '.pruned'
    with marker.open('xb'):
        created = _identity(_info(marker))
    removed = False
    try:
        for name in _RAW:
            if files[name]:
                _require(_identity(_info(d / name)) == _identity(files[name]))
                (d / name).unlink()
                removed = True
                result['bytes'] += files[name].st_size
    finally:
        # Allow a retry if Windows denied the first unlink. After partial removal
        # the marker must survive, so resume cannot overwrite the saved report.
        if not removed:
            _check_path(d)
            if _identity(_optional(marker)) == created:
                marker.unlink()


def prune(root: Path, days: int, *, apply=False) -> dict:
    """Estimate eligible captures, or remove only their raw files with apply=True."""
    if type(days) is not int or days < 1:
        raise ValueError('days must be at least one')
    if type(apply) is not bool:
        raise ValueError('apply must be a boolean')
    cutoff = time.time() - days * 86400
    result = {'sessions': 0, 'bytes': 0, 'skipped': 0}
    for d in _sessions(root.absolute(), result):
        try:
            _check_path(d)
            _require(_optional(d / '.pruned') is None)
            files = {name: _optional(d / name) for name in _FILES}
            lock = d / '.materialize.lock'
            exists = _optional(lock) is not None
            guard = portalocker.Lock(lock, mode='r+b', timeout=0) if exists else nullcontext()
            with guard:
                _check_capture(d, cutoff, files)
                # Windows requires these handles to be closed before unlinking.
                for name in _RAW:
                    if files[name]:
                        with portalocker.Lock(d / name, mode='rb', timeout=0):
                            pass
                _unchanged(d, files)
                _require(exists or _optional(lock) is None)
                if apply:
                    _remove(d, files, result)
                else:
                    result['bytes'] += sum(files[name].st_size for name in _RAW if files[name])
                result['sessions'] += 1
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError,
                OverflowError, RecursionError, portalocker.exceptions.LockException):
            result['skipped'] += 1
    return result
