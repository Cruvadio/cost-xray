import json

import pytest

from cost_xray.desktop_tools import tool_label, tool_schemas


@pytest.mark.parametrize(('item', 'expected'), [
    ({'type': 'function_call', 'namespace': 'collaboration', 'name': 'spawn_agent'},
     ('tools', 'collaboration.spawn_agent')),
    ({'type': 'function_call', 'namespace': 'clock', 'name': 'clock.sleep'},
     ('tools', 'clock.sleep')),
    ({'type': 'web_search_call', 'name': 'private query'}, ('tools', 'web_search')),
    ({'type': 'local_shell_call'}, ('tools', 'local_shell')),
    ({'type': 'function_call', 'namespace': 'mcp__cua_repl', 'name': 'js'},
     ('mcp', 'mcp__cua_repl__js')),
    ({'name': 'mcp__codex_apps__github_fetch_file'}, ('mcp', 'mcp__codex_apps__github_fetch_file')),
    ({'type': 'mcp_call', 'name': 'find', 'server_label': 'docs'}, ('mcp', 'mcp__docs__find')),
    ({'name': 'mcp__oops'}, ('mcp', 'unknown')),
    ({'name': 'name\nwith private text'}, ('tools', 'unknown')),
    ({'name': 'a' * 129}, ('tools', 'unknown')),
    ({'name': ['secret']}, ('tools', 'unknown')),
    (None, ('tools', 'unknown')),
])
def test_tool_labels(item, expected):
    assert tool_label(item) == expected


@pytest.mark.parametrize('code', [
    'await tools.mcp__docs__search({query:"tools.fake()"})',
    'let r=await tools.mcp__docs__search({});text(r.rows.map(x=>x.id))',
    "text((await tools.mcp__docs__search({query:'// tools.fake()'})).content)",
    '// tools.fake()\nconst r = await tools.mcp__docs__search({}); text(r)',
    '/* tools.fake() */ await tools.mcp__docs__search({query: \x60tools.fake()\x60})',
    'text(await tools.mcp__docs__search({query: "quote \\" tools.fake()"}))',
])
def test_one_direct_call(code):
    item = {'type': 'custom_tool_call', 'namespace': 'functions', 'name': 'exec', 'input': code}
    assert tool_label(item) == ('mcp', 'mcp__docs__search')


def test_function_exec_arguments():
    args = {'code': 'await tools.exec_command({cmd:"private"})'}
    item = {'type': 'function_call', 'name': 'functions.exec'}
    for data in (args, json.dumps(args)):
        assert tool_label(dict(item, arguments=data)) == ('tools', 'exec_command')
    assert tool_label(dict(item, arguments='{broken')) == ('tools', 'functions.exec')


@pytest.mark.parametrize('code', [
    'await tools.a(); await tools.b()',
    'await tools.a(); await tools.a()',
    'const f = tools.mcp__docs__search; await f()',
    'const f = () => tools.mcp__docs__search(); await f()',
    'const f = tools; await f.mcp__docs__search()',
    'await tools["mcp__docs__search"]({})',
    'text("tools.mcp__docs__search({})")',
    '/* tools.mcp__docs__search({}) */',
    '// tools.mcp__docs__search({})',
    'await obj.tools.mcp__docs__search()',
    'await tools.a("unterminated)',
    'store("private", "text")',
    None,
])
def test_ambiguous_dispatch_keeps_wrapper(code):
    assert tool_label({'type': 'custom_tool_call', 'name': 'exec', 'input': code}) == (
        'tools', 'functions.exec',
    )


def test_schema_metadata_separate_from_tools():
    js = {'type': 'function', 'name': 'js', 'description': 'Поиск'}
    reset = {'type': 'function', 'name': 'js_reset'}
    namespace = {'type': 'namespace', 'name': 'mcp__cua_repl', 'description': 'Общее описание'}
    tools = [
        dict(namespace, tools=[js, reset]),
        {'type': 'namespace', 'name': 'functions', 'tools': [
            {'type': 'custom', 'name': 'exec', 'input': 'await tools.secret()'},
        ]},
        {'type': 'function', 'function': {'name': 'lookup'}},
        {'type': 'web_search'}, None,
    ]
    rows = list(tool_schemas(tools))
    assert [(category, name) for category, name, _ in rows] == [
        ('mcp', 'mcp__cua_repl'), ('mcp', 'mcp__cua_repl__js'),
        ('mcp', 'mcp__cua_repl__js_reset'), ('tools', 'functions'),
        ('tools', 'functions.exec'), ('tools', 'lookup'), ('tools', 'web_search'),
    ]
    assert json.loads(rows[0][2]) == namespace
    assert rows[1][2] == '{"type":"function","name":"js","description":"Поиск"}'
    assert tool_label(tools[1]['tools'][0]) == ('tools', 'functions.exec')
    assert tools[0]['tools'] == [js, reset]
    assert list(tool_schemas(None)) == []
