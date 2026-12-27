# -*- mode: python ; coding: utf-8 -*-
"""Build a one-file dashboard and a shared onedir GUI/CLI installation."""
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules
from PyInstaller.utils.win32 import versioninfo as vi

here = Path(SPECPATH)
root = here.parent
assets = root / 'build/windows/assets'
version = tomllib.loads((root / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
numeric = tuple(int(v) for v in version.split('.')) + (0,)
data = [
    (str(root / 'cost_xray/data/litellm_prices.json'), 'cost_xray/data'),
    (str(assets / 'fb374d419588a4632f3f557e76b4b70aebbca790'), 'encodings-cache'),
    (str(assets / 'notices'), 'notices'),
]
common = dict(pathex=[str(root)], excludes=['tkinter', 'pytest', 'IPython'])
hidden = ['tiktoken_ext.openai_public', 'backports.zstd']


def launcher(name, console=False):
    strings = {
        'FileDescription': 'Cost Xray CLI' if console else 'Cost Xray',
        'ProductName': 'Cost Xray',
        'FileVersion': version, 'ProductVersion': version, 'OriginalFilename': name + '.exe',
    }
    info = vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=numeric, prodvers=numeric, fileType=1, OS=0x40004),
        kids=[vi.StringFileInfo([vi.StringTable('040904B0',
              [vi.StringStruct(key, value) for key, value in strings.items()])]),
              vi.VarFileInfo([vi.VarStruct('Translation', [1033, 1200])])],
    )
    return dict(name=name, console=console, icon=str(assets / 'CostXray.ico'),
                version=info, upx=False, strip=False)


gui = str(here / 'gui_launcher.py')
cli = str(here / 'console_launcher.py')
portable = Analysis([gui], datas=data, hiddenimports=hidden, **common)
standalone = EXE(PYZ(portable.pure), portable.scripts, portable.binaries, portable.datas, [],
                 **launcher(f'CostXray-{version}-windows-x64'))

# Both installed launchers share Qt, the Python runtime and package data.
app = Analysis([gui, cli], datas=data + collect_data_files('textual'),
               hiddenimports=hidden + collect_submodules('textual.widgets')
               + ['textual.drivers.windows_driver', 'textual.drivers.headless_driver'], **common)
# Only reverse proxy mode is used. Do not distribute system interception drivers.
def needed(row):
    return not row[0].lower().endswith(('.sys', 'windows-redirector.exe', 'windivert.dll',
                                         'windivert32.dll', 'windivert64.dll', 'windivert.lib'))


pyz = PYZ(app.pure)
scripts = app.scripts[:-2]
assert [s[0] for s in app.scripts[-2:]] == ['gui_launcher', 'console_launcher']
windowed = EXE(pyz, scripts + [app.scripts[-2]], [], exclude_binaries=True, **launcher('CostXray'))
console = EXE(pyz, scripts + [app.scripts[-1]], [], exclude_binaries=True, **launcher('cx', True))
bundle = COLLECT(windowed, console, list(filter(needed, app.binaries)), list(filter(needed, app.datas)),
                 strip=False, upx=False, name='CostXray')
