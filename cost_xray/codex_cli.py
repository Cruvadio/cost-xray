"""Routing for a single Codex CLI process using the built-in OpenAI provider."""
from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

_CHATGPT = ('https://chatgpt.com', '/backend-api/codex')
_API = ('https://api.openai.com', '/v1')
_FLAGS = {'--oss', '--local-provider', '--remote', '--cloud', '-p', '--profile'}
_OVERRIDE = re.compile(r'^(?:-c|--config=)?\s*(openai_base_url|model_provider|profile)\s*=')


def _settings(args):
    """Do not silently replace a user's provider or a private gateway."""
    if '--ignore-user-config' in args:
        return {}
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    try:
        with (home / 'config.toml').open('rb') as config:
            return tomllib.load(config)
    except FileNotFoundError:
        return {}
    except ValueError:
        raise ValueError('Cannot validate routing in Codex config.toml') from None


def prepare(args):
    """Return argv, fixed HTTPS origin and prefix. Never load auth.json."""
    exe = os.environ.get('COST_XRAY_CODEX_EXE')
    if exe:
        if not Path(exe).is_absolute() or not Path(exe).is_file():
            raise FileNotFoundError('COST_XRAY_CODEX_EXE must be an absolute file path')
        if os.name == 'nt' and Path(exe).suffix.lower() != '.exe':
            raise ValueError('COST_XRAY_CODEX_EXE must point to a native .exe')
    else:
        exe = shutil.which('codex.exe' if os.name == 'nt' else 'codex')
    if not exe:
        raise FileNotFoundError('Native Codex CLI missing from PATH')

    api = args[:1] == ['--api']
    if api:
        args = args[1:]
    config = _settings(args)
    if (config.get('model_provider', 'openai') != 'openai'
            or config.get('profile')
            or any(a.split('=', 1)[0] in _FLAGS or _OVERRIDE.match(a)
                   or (a.startswith('-p') and len(a) > 2) for a in args)):
        raise ValueError('cx codex supports the local built-in OpenAI provider '
                         'without profiles or routing overrides')

    configured = set()
    for url in (config.get('openai_base_url'), os.environ.get('OPENAI_BASE_URL')):
        if url:
            configured.add(str(url).rstrip('/'))
    chatgpt = config.get('chatgpt_base_url')
    if chatgpt and str(chatgpt).rstrip('/') not in ('https://chatgpt.com', 'https://chatgpt.com/backend-api'):
        raise ValueError('Custom ChatGPT endpoint. Routing left unchanged.')
    if len(configured) > 1 or configured - {''.join(_API), ''.join(_CHATGPT)}:
        raise ValueError('Custom OpenAI endpoints are unsupported. Routing left unchanged.')
    use_api = api or bool(os.environ.get('CODEX_API_KEY')) or ''.join(_API) in configured
    origin, path = _API if use_api else _CHATGPT
    if configured and origin + path not in configured:
        raise ValueError('API mode conflicts with the configured Codex endpoint')
    return [exe, *args], origin, path
