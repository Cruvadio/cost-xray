from __future__ import annotations

import json
import re

from cost_xray import events as ev
from cost_xray.adapters import naming

RESPONSES_PATH = "/backend-api/codex/responses"

_CWD_RE = re.compile(r'(?:working directory:|<cwd>)\s*' + naming.ABSOLUTE_PATH, re.I)


def project_name(records):
    for rec in records[:200]:
        if path := naming.project_path(rec, _CWD_RE):
            return path
    return None


def _session_inputs(records):
    pending = None
    for _, fr in _frames(records):
        kind = fr.get('type')
        if kind == 'response.create':
            pending = None if fr.get('generate') is False else fr.get('input')
        elif kind in ('response.failed', 'error'):
            pending = None
        elif kind in ('response.completed', 'response.incomplete'):
            yield pending
            pending = None
    # Keep naming the live turn while the first answer is still streaming.
    if pending:
        yield pending


def _user_texts(records):
    for items in _session_inputs(records):
        if isinstance(items, str):
            yield items
        for item in items if isinstance(items, list) else ():
            if isinstance(item, dict) and item.get("role") == "user":
                content = item.get('content')
                if isinstance(content, str):
                    yield content
                for b in content if isinstance(content, list) else ():
                    if isinstance(b, dict) and b.get("type") in ("input_text", "text"):
                        yield b.get("text") or ""


def session_name(records):
    return naming.human_label(_user_texts(records))


THINKING_R = 1.0

INCREMENTAL = False


def _frames(records):
    """Present HTTP Responses and WS captures as the same event sequence."""
    for record in records:
        if not isinstance(record, dict):
            continue
        frame = _frame(record)
        if isinstance(frame, dict):
            yield record, frame
            continue
        req = record.get('request')
        resp = record.get('response')
        if not isinstance(req, dict) or not isinstance(resp, dict):
            continue
        if not str(record.get('path', '')).split('?')[0].rstrip('/').endswith('/responses'):
            continue
        yield record, {**req, 'type': 'response.create'}
        if resp.get('streaming'):
            events = resp.get('events')
            for event in events if isinstance(events, list) else ():
                if isinstance(event, dict):
                    yield record, event
        elif isinstance(resp.get('body'), dict):
            yield record, {'type': 'response.completed', 'response': resp['body']}


def iter_turns(frames):
    turns, cur, history = [], None, []
    seen = set()
    for r, frame in _frames(frames):
        ftype = frame.get("type") or r.get("type")
        if ftype == "response.create":
            # A preflight request primes the connection without a user turn.
            if frame.get('generate') is False:
                cur = None
                continue
            new_input = frame.get("input") or []
            if isinstance(new_input, str):
                new_input = [{'type': 'message', 'role': 'user', 'content': new_input}]
            if not isinstance(new_input, list):
                cur = None
                continue
            # HTTP fallbacks resend full input. Legacy frame-only captures
            # use incremental input even without previous_response_id.
            snapshot = ('request' in r or r.get('snapshot')) and not frame.get('previous_response_id')
            prior = [] if snapshot or _has_compaction(new_input) else history
            cur = {"model": frame.get("model"), "path": r.get("path") or RESPONSES_PATH,
                   "ts": r.get("ts"), "instructions": frame.get("instructions"),
                   "tools": frame.get("tools") or [], "new_input": new_input,
                   "input": list(prior) + list(new_input),
                   "output": [], "usage": None}
        elif cur is None:
            continue
        elif ftype in ('response.failed', 'error'):
            cur = None
        elif ftype == "response.output_item.done":
            item = frame.get("item")
            if isinstance(item, dict):
                cur["output"].append(item)
        elif ftype in ('response.completed', 'response.incomplete'):
            resp = frame.get("response") or {}
            if not isinstance(resp, dict) or not isinstance(resp.get('usage'), dict):
                cur = None
                continue
            response_id = resp.get('id')
            if isinstance(response_id, str) and response_id:
                if response_id in seen:
                    cur = None
                    continue
                seen.add(response_id)
            cur["usage"] = resp.get("usage")
            if resp.get("model"):
                cur["model"] = resp["model"]
            if isinstance(resp.get('output'), list) and resp['output']:
                cur["output"] = resp["output"]
            turns.append(cur)
            history = cur['input'] + _carryable_output(cur['output'])
            cur = None
    return turns


def _carryable_output(output):
    return [item for item in (output or [])
            if not (isinstance(item, dict) and item.get("type") == "reasoning")]


def _has_compaction(items):
    return any(isinstance(item, dict) and item.get("type") == "compaction"
               for item in (items or []))


def _frame(record):
    fr = record.get("frame")
    if isinstance(fr, str):
        try:
            return json.loads(fr)
        except Exception:
            return None
    return fr


def to_events(turn, i=0):
    out = []
    if not isinstance(turn, dict):
        return out

    if turn.get("instructions"):
        out.append(ev.make_event(zone="input", section="static", bucket="system",
                                 ref={"turn": i, "field": "instructions"},
                                 content=turn["instructions"]))

    for j, t in enumerate(turn.get("tools") or []):
        if not isinstance(t, dict):
            continue
        name = t.get("name") or t.get("type") or "unknown"
        out.append(ev.make_event(zone="input", section="static", bucket="schema",
                                 ref={"turn": i, "field": "tools", "i": j}, content=t, tool=name))

    id2tool = _call_index(turn.get("input"), turn.get("output"))
    for m, item in enumerate(turn.get("input") or []):
        out.extend(_item_events(item, ref={"turn": i, "msg": m}, zone="input",
                                 section="messages", id2tool=id2tool))

    for k, item in enumerate(turn.get("output") or []):
        out.extend(_item_events(item, ref={"turn": i, "out": k}, zone="output",
                                section=None, role="assistant", id2tool=id2tool))
    return out


def response_blocks(turn):
    return (turn.get("output") if isinstance(turn, dict) else None) or []


def raw_units(turn):
    if not isinstance(turn, dict):
        return []
    units = []
    if turn.get("instructions"):
        units.append((("system",), turn["instructions"]))
    for j, t in enumerate(turn.get("tools") or []):
        if isinstance(t, dict):
            units.append((("tool", j), t))
    for m, item in enumerate(turn.get("input") or []):
        units.extend(_item_units(item, ("msg", m)))
    for k, item in enumerate(turn.get("output") or []):
        units.extend(_item_units(item, ("out", k)))
    return units


def _item_units(item, base):
    if not isinstance(item, dict):
        return [(base, item)]
    t = item.get("type")
    if t in ("function_call", "custom_tool_call"):
        return [(base, item)]
    if t in ("function_call_output", "custom_tool_call_output"):
        return [(base, item.get("output"))]
    if t == "reasoning":
        return [(base, _reasoning_text(item))]
    if t == "message":
        content = item.get("content")
        if isinstance(content, str):
            return [((*base, 0), content)]
        if isinstance(content, list):
            return [((*base, i), _content_text(b) if isinstance(b, dict) else b)
                    for i, b in enumerate(content)]
        return []
    return [(base, _content_text(item.get("content")))]


def _call_index(*item_lists):
    idx = {}
    for items in item_lists:
        for it in (items or []):
            if isinstance(it, dict) and it.get("type") in ("function_call", "custom_tool_call") and it.get("call_id"):
                idx[it["call_id"]] = it.get("name")
    return idx


def _item_events(item, *, ref, zone, section, role=None, id2tool=None):
    if not isinstance(item, dict):
        return []
    t = item.get("type")
    r = role if role is not None else item.get("role")
    if t in ("function_call", "custom_tool_call"):
        return [ev.make_event(zone=zone, section=section, wire_type=t, ref=ref, content=item,
                              tool=item.get("name"), id=item.get("call_id"), role=r)]
    if t in ("function_call_output", "custom_tool_call_output"):
        cid = item.get("call_id")
        return [ev.make_event(zone=zone, section=section, wire_type=t, ref=ref,
                              content=item.get("output"), tool=(id2tool or {}).get(cid),
                              id=cid, role=r)]
    if t == "reasoning":
        return [ev.make_event(zone=zone, section=section, wire_type=t, ref=ref,
                              content=_reasoning_text(item), role=r)]
    if t == "message":
        return _message_content_events(item.get("content"), ref=ref, zone=zone,
                                       section=section, role=r)
    return [ev.make_event(zone=zone, section=section, wire_type=t or "message", ref=ref,
                          content=_content_text(item.get("content")), role=r)]


def _message_content_events(content, *, ref, zone, section, role=None):
    if isinstance(content, str):
        return [ev.make_event(zone=zone, section=section, wire_type="input_text",
                              ref={**ref, "block": 0}, content=content, role=role)]
    if isinstance(content, list):
        out = []
        for i, block in enumerate(content):
            if isinstance(block, dict):
                out.append(ev.make_event(zone=zone, section=section,
                                         wire_type=block.get("type") or "message",
                                         ref={**ref, "block": i},
                                         content=_content_text(block), role=role))
        return out
    return []


def _content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return content.get("text") or content.get("refusal") or ""
    if isinstance(content, list):
        return "\n".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
    return ""


def _reasoning_text(item):
    parts = item.get("summary") or item.get("content") or []
    if isinstance(parts, list):
        return "\n".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in parts)
    return str(parts)


def window(record):
    m = _model(record).lower()
    if "gpt-5" in m or "codex" in m:
        return 1_000_000
    return 128_000


def usage(record):
    u = (record.get("usage") if isinstance(record, dict) else None) or {}
    cached = _int(u.get("cached_tokens")
                  or (u.get("input_tokens_details") or {}).get("cached_tokens")
                  or (u.get("prompt_tokens_details") or {}).get("cached_tokens"))
    prompt = _int(u.get("input_tokens") or u.get("prompt_tokens"))
    output = _int(u.get("output_tokens") or u.get("completion_tokens"))
    reasoning = _int((u.get("output_tokens_details") or {}).get("reasoning_tokens")
                     or (u.get("completion_tokens_details") or {}).get("reasoning_tokens"))
    return ev.canon_usage(max(0, prompt - cached), cached, 0, output, write_1h=False,
                          output_reasoning=reasoning)


def output_thinking(record):
    r = usage(record).get("output_reasoning") or 0
    return r if r > 0 else None


def locate(records, ref):
    turns = [turn for turn in iter_turns(records) if turn.get('usage')]
    t = ref.get("turn") if isinstance(ref, dict) else None
    if not isinstance(t, int) or not 0 <= t < len(turns):
        return None
    turn = turns[t]
    item = None
    if "msg" in ref:
        items = turn.get("input") or []
        item = items[ref["msg"]] if 0 <= ref["msg"] < len(items) else None
    elif "out" in ref:
        items = turn.get("output") or []
        item = items[ref["out"]] if 0 <= ref["out"] < len(items) else None
    elif ref.get("field") == "instructions":
        return turn.get("instructions")
    elif ref.get("field") == "tools":
        tools, i = turn.get("tools") or [], ref.get("i")
        return tools[i] if isinstance(i, int) and 0 <= i < len(tools) else None
    if item and "block" in ref and isinstance(item.get("content"), list):
        blocks = item["content"]
        return blocks[ref["block"]] if 0 <= ref["block"] < len(blocks) else item
    return item


def _model(record):
    if isinstance(record, dict):
        return record.get("model") or (record.get("request") or {}).get("model") or ""
    return ""


def _int(v):
    return int(v) if isinstance(v, (int, float)) else 0
