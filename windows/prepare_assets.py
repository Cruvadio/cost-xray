"""Build-time assets. Run in the isolated Windows packaging environment."""
from __future__ import annotations

import hashlib
import os
import shutil
import struct
import sys
from importlib.metadata import distribution, distributions
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'build/windows/assets'
sys.path.insert(0, str(ROOT))


def write_icon():
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtWidgets import QApplication

    from cost_xray.gui_visuals import icon

    app = QApplication([])
    logo = icon('logo')
    sizes = [16, 20, 24, 32, 40, 64, 128]
    offset = 6 + 16 * len(sizes)
    payload = bytearray()
    with (OUT / 'CostXray.ico').open('wb') as stream:
        stream.write(struct.pack('<HHH', 0, 1, len(sizes)))
        for size in sizes:
            png = QBuffer()
            png.open(QIODevice.OpenModeFlag.WriteOnly)
            if not logo.pixmap(size, size).save(png, 'PNG'):
                raise RuntimeError('Cannot render the application icon')
            data = bytes(png.data())
            stream.write(struct.pack('<BBBBHHII', size, size, 0, 0, 1, 32, len(data), offset))
            offset += len(data)
            payload.extend(data)
        stream.write(payload)
    app.quit()


def notices():
    """Only copy license material from distributions in this build's private venv."""
    licenses = OUT / 'notices'
    licenses.mkdir(exist_ok=True)
    for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md'):
        shutil.copyfile(ROOT / name, licenses / name)
    shutil.copyfile(Path(sys.base_prefix) / 'LICENSE.txt', licenses / 'Python.txt')
    # The Qt wheels declare the open-source options in METADATA, but only
    # include the commercial notice. Reuse the full texts from our pinned wheels.
    for package in ('PySide6-Essentials', 'shiboken6'):
        info = distribution(package)
        (licenses / f'{package}.txt').write_text(
            f"{package} {info.version}\n{info.metadata['License-Expression']}\n",
            encoding='utf-8',
        )
    ldap = distribution('ldap3')
    for name, target in [('COPYING.LESSER.txt', 'LGPL-3.0.txt'), ('COPYING.txt', 'GPL-3.0.txt')]:
        path = next(p for p in ldap.files if p.name == name and p.parent.name.endswith('.dist-info'))
        shutil.copyfile(ldap.locate_file(path), licenses / target)
    versions = []
    for package in distributions(path=[str(Path(sys.prefix) / 'Lib/site-packages')]):
        name = package.metadata['Name']
        versions.append(f'{name} {package.version}')
        for item in package.files or []:
            if not item.name.lower().startswith(('license', 'copying', 'notice', 'authors')):
                continue
            if '..' in item.parts or item.suffix.lower() in ('.py', '.pyc'):
                continue
            source = Path(package.locate_file(item))
            if source.is_file():
                dest = licenses / name / item
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)
    (licenses / 'versions.txt').write_text('\n'.join(sorted(versions)) + '\n', encoding='utf-8')


def prepare():
    from tiktoken import get_encoding

    from cost_xray import __version__

    version = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
    if __version__ != version:
        raise ValueError('Package and project versions disagree')
    OUT.mkdir(exist_ok=True, parents=True)
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    os.environ['QT_SCALE_FACTOR'] = '1'
    os.environ['TIKTOKEN_CACHE_DIR'] = str(OUT)
    get_encoding('o200k_base')
    # Only include the public o200k_base vocabulary, never a user's token cache.
    vocab = OUT / 'fb374d419588a4632f3f557e76b4b70aebbca790'
    if hashlib.sha256(vocab.read_bytes()).hexdigest() != (
        '446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d'
    ):
        raise RuntimeError('Unexpected o200k_base vocabulary')
    write_icon()
    notices()
    print(version)


if __name__ == '__main__':
    prepare()
