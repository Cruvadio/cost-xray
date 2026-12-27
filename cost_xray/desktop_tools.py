"""Extract bounded tool labels from Desktop metadata, never execute a payload."""
from __future__ import annotations

import json
import re
from collections.abc import Iterator

_NAME = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}')
_BUILTINS = {
    'web_search', 'web_search_preview', 'file_search', 'local_shell', 'shell',
    'code_interpreter', 'computer', 'computer_use_preview', 'image_generation',
    'apply_patch', 'tool_search',
}
_LITERAL = re.compile(
    r"""//[^\r\n]*|/\*[\s\S]*?\*/|"""
    r"""'(?:\\[\s\S]|[^'\\])*'|"(?:\\[\s\S]|[^"\\])*"|"""
    r'''\x60(?:\\[\s\S]|[^\x60\\])*\x60'''
)
_DIRECT = re.compile(
    r'(?:^|;)\s*(?:(?:const|let|var)\s+[\w$]+\s*=\s*)?'
    r'(?:(?:text|image|audio)\s*)?\(*\s*(?:await\s+)?'
    r'tools\s*\.\s*([A-Za-z_]\w*)\s*\(',
    re.ASCII,
)


def _name(value) -> str:
    return value if isinstance(value, str) and _NAME.fullmatch(value) else ''


def _direct_tool(item):
    code = item.get('input')
    if not isinstance(code, str):
        args = item.get('arguments')
        if isinstance(args, str) and len(args) <= 65536:
            try:
                args = json.loads(args)
            except (ValueError, RecursionError):
                return ''
        code = args.get('code') if isinstance(args, dict) else None
    if not isinstance(code, str) or len(code) > 65536:
        return ''
    # Treat comments as whitespace and literals as opaque values. Give up on
    # ambiguous syntax (e.g. regex literals), indirect or multiple dispatch.
    code = _LITERAL.sub(lambda m: ' ' if m[0].startswith('/') else ' value ', code)
    if (re.search(r"""['"/\x60]""", code)
            or len(re.findall(r'(?<![\w$])tools(?![\w$])', code)) != 1):
        return ''
    code = ' '.join(code.split())
    match = _DIRECT.search(code)
    if not match or ')' not in code[match.end():] or '=>' in code[:match.start(1)]:
        return ''
    # A callback in later result processing (e.g. rows.map(...)) is harmless.
    return _name(match[1])


def _label(item, namespace='', *, call=False):
    kind = _name(item.get('type'))
    builtin = kind.removesuffix('_call')
    if builtin in _BUILTINS:
        return 'tools', builtin

    inner = item.get('function')
    name = _name(item.get('name'))
    if not name and isinstance(inner, dict):
        name = _name(inner.get('name'))
    if not name:
        return ('mcp' if kind.startswith('mcp_') else 'tools'), 'unknown'

    ns = _name(item.get('namespace')) or namespace
    if name.startswith('mcp__'):
        ns = ''
    elif kind == 'mcp_call':
        server = _name(item.get('server_label'))
        if not server:
            return 'mcp', name
        ns = 'mcp__' + server
    if ns and not name.startswith(ns + '.'):
        name = ns + ('__' if ns.startswith('mcp__') else '.') + name
    if name in ('exec', 'functions.exec'):
        invocation = call and kind in ('', 'function_call', 'custom_tool_call')
        name = (_direct_tool(item) if invocation else '') or 'functions.exec'
    if not _name(name):
        return 'tools', 'unknown'
    if name.startswith('mcp__'):
        server, _, method = name[5:].partition('__')
        if not server or (not method and kind != 'namespace'):
            return 'mcp', 'unknown'
        return 'mcp', name
    return 'tools', name


def tool_label(item: dict) -> tuple[str, str]:
    """Return only the category and validated name of a tool invocation."""
    return _label(item, call=True) if isinstance(item, dict) else ('tools', 'unknown')


def completed_tool(item):
    """Names only. The event's copy of the arguments/result is never charged."""
    kind = item.get('type')
    if kind == 'McpToolCall':
        server = _name(item.get('server')).replace('-', '_')
        tool = _name(item.get('tool')).replace('.', '_')
        if server and tool:
            return tool_label({'type': 'mcp_call', 'server_label': server, 'name': tool})
        return 'mcp', 'unknown'
    if kind == 'CommandExecution':
        return 'tools', 'exec_command'
    if kind == 'FileChange':
        return 'tools', 'apply_patch'
    if kind == 'Extension' and item.get('kind') == 'web.search':
        return 'tools', 'web_search'
    return None


def tool_schemas(tools: list) -> Iterator[tuple[str, str, str]]:
    """Yield each schema once, separating namespace metadata from children."""
    def walk(entries, namespace=''):
        if not isinstance(entries, list):
            return
        for item in entries:
            if not isinstance(item, dict):
                continue
            category, name = _label(item, namespace)
            schema = item
            children = None
            if item.get('type') == 'namespace':
                schema = item.copy()
                children = schema.pop('tools', None)
            yield category, name, json.dumps(schema, ensure_ascii=False, separators=(',', ':'))
            if children:
                yield from walk(children, name if name != 'unknown' else '')

    yield from walk(tools)
