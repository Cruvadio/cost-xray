# Codex

## Windows launcher

`cx codex` launches a native CLI with a per-process [OpenAI base URL override](https://developers.openai.com/codex/config-advanced/).
The local reverse proxy forwards to the ChatGPT backend or, with `cx codex --api`, the OpenAI API. No CA installation is required.
It captures Responses over WebSocket and HTTP. HTTP records keep the request and a JSON body or SSE events. The adapter expands them into the same turn representation as WebSocket frames.
See the [Windows guide](../windows.md) for supported configurations and isolated tests.

## Codex Desktop on Windows

`cx desktop` reads [local session files](https://developers.openai.com/codex/app/troubleshooting/) in place.
`cost_xray/desktop.py` selects Desktop sessions by originator, follows appended lines and deduplicates responses by ID within a thread.
It prefers `token_usage_record.usage` and checks the result against `thread_token_usage` when present.
Older files use deltas of `event_msg.token_count.info.total_token_usage`. The two sources are never added together.
`cost_xray/desktop_ui.py` shows these counters separately from proxy captures. The viewer keeps only usage and identifying metadata in memory.
The JSON snapshot includes project paths and thread IDs. The log format can change between Desktop releases.

### Opt-in attribution

Press `b` in the viewer or use `cx desktop --thread UUID --json --details`. The detail reader
in `desktop_breakdown.py` tokenizes base instructions, visible messages and tool schemas.
It joins calls to outputs by `call_id`, carries the history into subsequent inputs, and
replaces it on compaction. Reasoning tokens come from usage. Encrypted payloads are skipped.
The input estimate is capped at the measured size, any gap goes to unobserved context,
and cached tokens are assigned to a prefix. Visible output is split by token weight.
The estimates reconcile separately to fresh, cached, output and reasoning counters.

`desktop_tools.py` extracts bounded tool names. It never evaluates scripts. A single
direct dispatch in `functions.exec` can be recognized by name. When an opaque wrapper
is the sole pending call, completion events before its matching result can identify
child tools. Repeated event IDs are ignored. If multiple distinct tools share an output,
their invocations are counted while the shared cost stays with the wrapper.
The detail view reads only selected threads and uses a separate in-memory cursor.

## Original macOS and Linux launcher

OpenAI's Codex coding agent, speaking the **Responses API over a WebSocket**. Captured as a
**forward proxy** with a scoped local CA — trusted only by the `codex` command, never added to the
OS trust store.

- **Adapter:** `cost_xray/adapters/openai.py`
- **Capture:** forward proxy + scoped local CA, WebSocket frame stream
- **Tests:** `tests/test_adapters.py`, `tests/test_verify_codex.py`

## Where it captures from

The shell installer uses a forward proxy with a local CA that only the `codex` process
trusts (set up by the installer; self-healing wrapper). The intercepted path is the Codex Responses
endpoint, carried as a **WebSocket frame stream** rather than one request/response per turn.

## Storage format

`raw.jsonl` is **one frame per line**, appended in real time as the WebSocket delivers them — not a
record-per-turn. A turn spans from its first frame to its completion frame and is reassembled at read
time. Secrets redacted; append-only.

## Adapter

Because raw is a frame stream, the adapter **iterates turns** itself (`iter_turns`: reassemble each
turn from its frames) and is **non-incremental** (`INCREMENTAL = False` — materialize needs the whole
stream, not just new bytes).

- **turn → events** (`to_events`): input static = the instructions (re-sent every turn, so Static is
  fully recoverable) + each tool entry (name, else its type for builtins); input messages = each
  input item, but **only the NEW items** this turn (see the asymmetry); output = each output item,
  role assistant, a function call joined to its output by id.
- **type → bucket**: reasoning → thinking; message content → text; function call → tool_use;
  function-call output → tool_result; custom-tool and web-search call/output variants map to the same
  tool_use / tool_result. **Compaction is deliberately unmapped** — it surfaces as its own row, an
  opaque server-side history marker worth seeing.
- **usage**: **no write premium**; the input total **includes** the cached part (fresh = input −
  cached); output as given; plus the reasoning-token count as **exact output thinking, from the wire**.
- **window**: from the model name (extended vs default).

## Tokenizer

o200k **is** Codex's tokenizer, so raw sizes are already exact — it **never calls the Claude
tokenizer**:

- **output thinking (reasoning)** — pinned to the wire's reasoning-token count; visible reasoning is
  encrypted (near-zero raw), so `THINKING_R = 1.0` and separation is a no-op.
- **everything else** — tiktoken-proportional to `usage`, absorbing serialization / history framing.

Near-exact per-event split, **exact bill**. The accuracy board scores Codex **total-only** — o200k
*is* the tokenizer, so a per-source "truth" would just be our own number. Detail:
[../architecture.md](../architecture.md).

## The one real asymmetry — server-side history

Codex keeps conversation history **server-side**, so each turn's wire input carries only the *new*
items. Two consequences the adapter handles, and the only place it differs structurally from
Anthropic:

- Per-source attribution of messages needs **cross-turn accumulation** (Anthropic re-sends
  everything, so its turn is self-contained).
- A **compaction** item resets local reconstruction: pre-compact history becomes opaque server
  state, so the adapter starts a fresh post-compact history from that turn and treats the
  unobservable usage delta as compaction / tokenizer overhead — **not** re-attributed to old tool
  results. The static prefix stays recoverable because it is re-sent.

## Pricing

Same shared `cost.py` rate path as Claude Code — per-model rates from the LiteLLM price map —
applied to Codex's usage split. There is no cache-write premium on this wire.

## Quirks

- Raw is frames, not turns — anything that assumes record-per-turn will mis-handle Codex.
- The stream may open with an empty-input create (a startup probe), and the first real user item
  arrives after injected developer / environment wrappers — session naming scans past both.
- Builtins may lack a tool name; they fall back to their type as the leaf.
- Reasoning items are empty on the wire (encrypted plaintext); rely on the reasoning-token count, not
  item text, for output thinking — see [../architecture.md](../architecture.md).

## When fixing a bug here

1. **Frames missing / mis-ordered?** Capture — `addon.py` (`websocket_message`, `_ws_record`).
2. **Turn boundaries wrong?** `iter_turns` in the adapter (frame reassembly, compaction detection).
3. **Source/bucket attribution wrong?** `to_events` + the raw→event mapping in
   [../architecture.md](../architecture.md). Grouping stays out of the adapter.
4. **Messages don't add up across turns?** The server-side-history accumulation above — a Codex-only
   concern, still inside the adapter.
5. **Numbers don't reconcile to the wire?** Shared — `classify.py` and `tests/test_reconcile.py`.
6. Add a **real captured fixture**; don't mock the frame stream.
