from __future__ import annotations

import hashlib

import pytest

from windows.check_release import validate_version, verify_files


@pytest.mark.parametrize('bad_tag', [
    'v0.1.0', 'windows-v0.1.1', 'windows-v0.1.0-preview', 'windows-v0.1.0/extra', '',
])
def test_windows_tag_must_match_project_version(bad_tag):
    assert validate_version('0.1.0', 'windows-v0.1.0') == '0.1.0'
    assert validate_version('0.1.0', None) == '0.1.0'
    with pytest.raises(ValueError):
        validate_version('0.1.0', bad_tag)


@pytest.mark.parametrize('version', ['dev', '0.1', '1.0.0-rc', '01.1.0', '0.1.0\n'])
def test_release_names_are_safe(version):
    with pytest.raises(ValueError):
        validate_version(version, None)


@pytest.fixture
def assets(tmp_path):
    base = 'CostXray-0.1.0-windows-x64'
    files = [tmp_path / f'{base}.exe', tmp_path / f'{base}-setup.exe']
    manifest = tmp_path / 'SHA256SUMS.txt'
    rows = []
    for path in files:
        binary = b'MZ' + path.name.encode()
        path.write_bytes(binary)
        rows.append(f'{hashlib.sha256(binary).hexdigest()}  {path.name}\r\n')
    manifest.write_bytes(''.join(rows).encode())
    return tmp_path, files, manifest


def test_verified_release_accepts_windows_newlines(assets):
    directory, _, _ = assets
    verify_files(directory, '0.1.0')


@pytest.mark.parametrize('issue', ['extra', 'missing', 'changed', 'text', 'redirected', 'duplicate'])
def test_release_rejects_wrong_content(assets, issue):
    directory, files, manifest = assets
    if issue == 'extra':
        (directory / 'debug.log').write_text('private')
    elif issue == 'missing':
        files[1].unlink()
    elif issue == 'changed':
        files[0].write_bytes(b'MZ changed')
    elif issue == 'text':
        files[1].write_bytes(b'no binary')
    elif issue == 'redirected':
        manifest.write_text(manifest.read_text().replace(files[1].name, '../private'))
    else:
        manifest.write_text(manifest.read_text().splitlines(keepends=True)[0] * 2)
    with pytest.raises(ValueError):
        verify_files(directory, '0.1.0')
