"""Validate the Windows version, release manifest and exact set of publishable files."""
from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]


def validate_version(version: str, tag: str | None) -> str:
    if not re.fullmatch(r'(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}', version):
        raise ValueError('Expected a numeric major.minor.patch project version')
    if tag is not None and tag != f'windows-v{version}':
        raise ValueError(f'The Windows release tag must be windows-v{version}')
    return version


def verify_files(folder: Path, version: str) -> None:
    base = f'CostXray-{version}-windows-x64'
    names = (f'{base}.exe', f'{base}-setup.exe')
    if {p.name for p in folder.iterdir()} != {*names, 'SHA256SUMS.txt'}:
        raise ValueError('Expected only the dashboard, setup executable and SHA256SUMS.txt')
    if any(p.is_symlink() or not p.is_file() for p in folder.iterdir()):
        raise ValueError('Release assets must be regular files')
    expected = []
    for name in names:
        with (folder / name).open('rb') as binary:
            if binary.read(2) != b'MZ':
                raise ValueError(f'Invalid Windows executable: {name}')
            binary.seek(0)
            digest = hashlib.sha256()
            for chunk in iter(lambda: binary.read(1024 * 1024), b''):
                digest.update(chunk)
        expected.append(f'{digest.hexdigest()}  {name}')
    if (folder / 'SHA256SUMS.txt').read_text(encoding='ascii').splitlines() != expected:
        raise ValueError('SHA256SUMS.txt does not match the two Windows binaries')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag')
    parser.add_argument('--files', type=Path)
    args = parser.parse_args()
    project = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']
    version = validate_version(project['version'], args.tag)
    if args.files:
        verify_files(args.files, version)
    print(version)


if __name__ == '__main__':
    main()
