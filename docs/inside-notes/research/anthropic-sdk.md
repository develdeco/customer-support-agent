# anthropic Python SDK 2.14.0 digest (for the support agent)

Installed: `anthropic==2.14.0` (verified `anthropic.__version__`), Python 3.12, HTTP layer is `httpx2` (NOT `httpx`).
Model IDs (skill `shared/models.md`): `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5` (no date suffix). Take them from env.
Legend: V-pkg = verified by running offline snippets against the installed package (mock transport, no network). V-skill = stated in the claude-api skill bundle (path below, `SK/`). UNVERIFIED = not checked against the live API.
`SK` = the `claude-api` skill bundle shipped with Claude Code 2.1.330 (local path omitted).
Caveat: the skill's python README/tool-use/sdk-upgrade files describe "1.x"; 2.x specifics below come from the installed package and `SK/shared/api-version-migration.md`.

## 1. Client construction and API version
```python
import anthropic

client = anthropic.AsyncAnthropic(  # key from ANTHROPIC_API_KEY
    timeout=anthropic.Timeout(60.0, connect=5.0),  # float also ok; default is 10 min
    max_retries=2,  # default 2; 0 disables
)
# per call: client.with_options(timeout=20.0, max_retries=0).messages.stream(...)
```
- `anthropic.Timeout` is the httpx2 Timeout. Custom http client: `anthropic.DefaultAsyncHttpxClient(...)` built from `httpx2` only. Tests: `anthropic.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))` works (V-pkg) - the easiest way to unit test our code with canned SSE.
- Retried automatically: connection errors, 408, 409, 429, >=500 (V-skill README). Streams are retried only before the stream starts.
- 2.14 sends header `anthropic-version: 2026-10-21` (V-pkg). Consequence: `temperature`, `top_p`, `top_k` are 400 on EVERY model, even default values; the SDK method signatures no longer have those kwargs (V-pkg: not in `messages.create/stream/parse` params). Do not pass them (not even via `extra_body`). Also on this version: no `document` block directly in an assistant message, and no non-empty `citations` on a `text` block inside a user message or tool_result (400). When replaying assistant text that has citations, keep it in assistant turns only (V-skill api-version-migration).
- Signature extras present: `cache_control` (top-level auto caching), `output_config`, `output_format` (stream/parse helper only), `thinking`, `tool_choice`, `service_tier`, `speed`, `diagnostics`, `user_profile_id`, `workspace_id`.
- Verified how: `uv run python` introspection of `AsyncAnthropic`; `SK/shared/api-version-migration.md` "Migrating to API version 2026-10-21".

## 2. Async streaming with client tools (the loop)
```python
async with client.messages.stream(
    model=RESOLVER_MODEL,
    max_tokens=16000,
    system=SYSTEM_BLOCKS,
    tools=TOOLS,
    thinking={"type": "adaptive"},
    output_config={"effort": "low"},
    messages=messages,
) as stream:
    async for event in stream:
        if event.type == "text":  # helper event: .text (delta), .snapshot
            await emit_sse_token(event.text)
        elif event.type == "thinking":  # helper event, .thinking delta (empty when display omitted)
            pass
        # raw events also arrive: message_start, content_block_start,
        # content_block_delta (delta.type: text_delta|thinking_delta|signature_delta|input_json_delta),
        # content_block_stop, message_delta, message_stop
    final = await stream.get_final_message()  # ParsedMessage
```
Event type strings observed (V-pkg, in order): `message_start`, `content_block_start`, `content_block_delta`, plus SDK-synthesised `thinking`, `signature`, `text`, `input_json`, then `content_block_stop`, `message_delta`, `message_stop`. Class names: `RawMessageStartEvent`, `RawContentBlockStartEvent`, `RawContentBlockDeltaEvent`, `ThinkingEvent`, `SignatureEvent`, `TextEvent`, `InputJsonEvent`, `ParsedContentBlockStopEvent`, `RawMessageDeltaEvent`, `ParsedMessageStopEvent`.
- Simplest text path: `async for t in stream.text_stream`. Use the event loop above when you also want tool_use/thinking progress.
- `final.content` is a list of `ThinkingBlock | TextBlock | ToolUseBlock` (read by `.type`, never by position; a response can start with thinking blocks). `final.stop_reason` in `end_turn|max_tokens|stop_sequence|tool_use|pause_turn|refusal|model_context_window_exceeded`. `final.usage` has `input_tokens`, `output_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`, `cache_creation` (5m/1h split), `service_tier`, `speed`. `final.stop_details` is a `RefusalStopDetails(type, category, explanation)` when refused.
- `ParsedMessage` has NO `_request_id` attribute (V-pkg AttributeError). For request ids use `stream.response.headers.get("request-id")` (UNVERIFIED attr name) or `with_raw_response`.
- Loop rules: `max_tokens` must cover thinking + reply (thinking counts toward it). If `stop_reason == "tool_use"`: append assistant turn (full content), run ALL tool_use blocks, append ONE user message with all tool_results, loop. `pause_turn`: append assistant turn and re-send. `refusal`: stop, do not run tools. `max_tokens` with a tool_use present: do not run the (maybe truncated) tool.
- Large `max_tokens` without streaming raises ValueError client-side; we always stream so it is moot.
- Verified how: mock SSE through `AsyncAnthropic.messages.stream` in this venv; `SK/python/claude-api/streaming.md`.

## 3. Replaying assistant content (JSONB storage and resend)
Verified round trip: `block.model_dump(mode="json", exclude_none=True)` produces exactly the request shape; the dump of the whole `final.content` list is safe to store.
```python
assistant_content = [b.model_dump(mode="json", exclude_none=True) for b in final.content]
# -> [{"signature": "...", "thinking": "...", "type": "thinking"},
#     {"text": "...", "type": "text"},
#     {"id": "toolu_..", "input": {...}, "name": "..", "type": "tool_use"}]
messages.append({"role": "assistant", "content": assistant_content})
```
- Without `exclude_none`, dumps contain `citations: null` (TextBlock), `caller: null`, `toolset_name: null` (ToolUseBlock). Those nulls are the fields to drop; `exclude_none=True` handles it. Sending the nulls back is likely tolerated but UNVERIFIED; drop them.
- `ParsedTextBlock` (from `messages.parse`) hides `parsed_output` from `model_dump` (V-pkg: not in dump), so no manual stripping. A full `final` dump also contains response-only fields (`id`, `usage`, ...) that must not be sent: store/replay only `content` list, plus `model` per turn for audit.
- Keep thinking blocks even when `thinking` text is empty (default `display` omits text; only `signature` matters). A serializer that skips empty blocks breaks preserved thinking (V-skill model-migration, Haiku 5.5 section).
- Preserved-thinking rules (V-skill model-migration Opus 5.5 breaking change 3; enforcement UNVERIFIED for our account): thinking blocks are bound to the model (Opus 5.5 reads blocks from Opus 5, earlier models, Sonnet 5.5 and Haiku 5.5 on the Claude API; Haiku 5.5 does NOT read Opus 5.5 or Sonnet 5.5 blocks) and to the account. Conversation binding: `system`, `tools`, and all earlier messages must be byte-identical to when the block was produced, else 400 (default enforced for accounts created on/after 2026-08-31). So: keep history append-only; do not rewrite earlier turns, do not inject-and-delete per-turn reminders, do not change the tools list mid-conversation, store `tools`/`system` deterministically (stable key order). Inject volatile context as new messages at the end.
- Router/classifier calls on Haiku must NOT pass the resolver's history with thinking blocks expecting Haiku to use them; the API drops unreadable blocks silently (not billed), request still succeeds.
- Verified how: V-pkg round trip with mock transport (`model_dump` output and the sent request body match).

## 4. tool_result, parallel calls, strict, eager streaming
```python
tool_results = [
    {
        "type": "tool_result",
        "tool_use_id": b.id,
        "content": json.dumps(out),
    }  # str or list of text/image blocks
    for b in tool_use_blocks
]
bad = {
    "type": "tool_result",
    "tool_use_id": b.id,
    "content": "Error: order not found",
    "is_error": True,
}
messages.append(
    {"role": "user", "content": tool_results}
)  # one message, all results, tool_result blocks FIRST
```
- Every `tool_use` must be answered by a `tool_result` with the same id in the next user message. Run parallel calls with `asyncio.gather`; order of results does not matter, ids do. Any extra user text goes AFTER the tool_results in the same message (never inside a tool_result). Guard: `disable_parallel_tool_use` lives on `tool_choice={"type":"auto","disable_parallel_tool_use": True}`; on Opus 5.5 it means "at most one" (V-skill).
- `strict: True` on a tool def (V-pkg: `ToolParam` has `strict: bool`) guarantees schema-valid input; schema must set `"additionalProperties": False` on every object and use supported JSON-schema subset (V-skill).
- `eager_input_streaming`: a `ToolParam` field (V-pkg, Optional[bool]). It only matters for big parameters (files, code); it removes server-side validation/buffering and the SDK parser may then return partial/malformed input (V-skill streaming.md). Our tool inputs are tiny (ids, short queries): leave it OFF (default) and keep strict validation. The skill's "default rule" to turn it on targets large-param tools.
- Forced `tool_choice` (`any` / `tool`) returns 400 on Opus 5.5 and Sonnet 5.5 (V-skill). Haiku 5.5 ACCEPTS forced tool_choice but then skips thinking. Use `auto` + prompt steering + strict; verify a tool_use came back, retry if not.
- Tool runner (`client.beta.messages.tool_runner`, `@beta_async_tool`) exists but is beta; we do our own LangGraph loop so ignore it.
- Verified how: ToolParam type hints in installed package; `SK/python/claude-api/tool-use.md`.

## 5. Thinking and effort
`thinking` types (V-pkg `ThinkingConfigParam` union): `{"type":"adaptive","display":"summarized"|"omitted"}`, `{"type":"disabled"}`, `{"type":"enabled","budget_tokens":N,"display":...}`, `{"type":"between_tools"}`. `output_config={"effort": "low|medium|high|xhigh|max"}` (V-pkg `OutputConfigParam`: `effort`, `format`). The SDK does not validate per model; the server does.

| Model | Thinking | Default effort | Notes (V-skill model-migration) |
|---|---|---|---|
| claude-opus-5-5 | always on. Omit `thinking` or `{"type":"adaptive"}`. `disabled` and `enabled+budget_tokens` => 400 at any effort | `medium` | default `display` = omitted (empty thinking text); `summarized` to see it; `updates` display needs a beta and is not in the non-beta type |
| claude-haiku-5-5 | adaptive, on by default. `budget_tokens` => 400. `disabled` allowed only at effort low/medium/high (xhigh/max => 400) | `medium` | `between_tools` is Sonnet-5.5-only (400 on Haiku). Thinking text omitted by default |
| claude-sonnet-5-5 | adaptive on by default; `disabled` => 400, use `between_tools` (effort high or lower only, no other thinking fields) | `high` | forced tool_choice 400 |
- Low latency chat settings: resolver `output_config={"effort":"low"}` (try `medium` if quality drops; effort is the only latency/cost lever; lowering effort beats "think less" prompts). Keep `thinking` unset or adaptive; leave `display` omitted unless we want to stream reasoning to the UI. Router/classifier: Haiku `effort: "low"`, thinking unset, `max_tokens` >= 1024 (thinking can consume a tiny cap and end with `max_tokens` and no text). Changing top-level effort between requests invalidates the prompt cache for messages, so pick one effort per conversation route; per-message effort needs a beta (UNVERIFIED shape).
- 400s to avoid: temperature/top_p/top_k (any), assistant prefill (Haiku 5.5 and Opus 5.5; end `messages` with a user turn), `thinking.disabled` on Opus 5.5, forced tool_choice on Opus/Sonnet 5.5, `budget_tokens` on all three.
- Size `max_tokens` for thinking plus reply (e.g. 16000 for the resolver, 1024+ for Haiku classify).
- Verified how: SDK type introspection; `SK/shared/model-migration.md` sections "Migrating to Claude Opus 5.5 / Sonnet 5.5 / Haiku 5.5". No live call made, so server behaviour is V-skill only.

## 6. Refusals and server-side fallbacks
- A classifier refusal is HTTP 200 with `stop_reason == "refusal"` and `stop_details` = `RefusalStopDetails(type, category, explanation)`; categories seen: `cyber`, `bio`, `reasoning_extraction`, `frontier_llm`, `general_harms`. `content` may be partial/empty: check `stop_reason` BEFORE reading content. With streaming, the refusal also arrives in `message_delta` (stop_reason) (V-skill).
- Server fallback call shape (V-pkg: `client.beta.messages.create` has `betas` and `fallbacks`; the non-beta `messages.*` does NOT list `fallbacks`):
```python
resp = await client.beta.messages.create(
    model="claude-opus-5-5",
    max_tokens=16000,
    messages=messages,
    betas=["server-side-fallback-2026-07-01"],
    fallbacks=[{"model": FALLBACK_MODEL}],  # or fallbacks="default" (needs -2026-07-01)
)
for b in resp.content:
    if b.type == "fallback":
        ...  # b.from_.model declined, b.to.model continued
```
  Final `stop_reason == "refusal"` means the whole chain refused. `reasoning_extraction` refusals are not retried on a fallback. Beta value must be exactly `server-side-fallback-2026-06-01` or `-2026-07-01`.
- Haiku 5.5 has NO server-side fallback (list form => 400; "default" does nothing). Handle refusal client-side (canned handoff reply).
- Which fallback model Opus 5.5 permits is UNVERIFIED (skill text truncated); read `all...` targets from `SK/shared/model-migration.md` "New API features" under Opus 5 before choosing. Whether `client.beta.messages.stream` accepts `fallbacks` and how it streams is UNVERIFIED. Fallback model switch drops Opus 5.5 thinking blocks that the fallback cannot read.
- Verified how: `inspect.signature(client.beta.messages.create)`; `SK/python/claude-api/README.md` "Refusal Fallbacks".

## 7. Structured output for the Haiku classifier (verified end to end with mock)
```python
from pydantic import BaseModel
from typing import Literal


class Route(BaseModel):
    intent: Literal["billing", "tech", "other"]
    confidence: float


resp = await client.messages.parse(
    model=ROUTER_MODEL,
    max_tokens=1024,
    output_config={"effort": "low"},
    output_format=Route,  # pydantic model; SDK converts to JSON schema
    system=...,
    messages=[{"role": "user", "content": text}],
)
route: Route | None = resp.parsed_output  # first ParsedTextBlock; check stop_reason first
```
- Request sent (V-pkg): `output_config={"effort":"low","format":{"type":"json_schema","schema":{...,"additionalProperties":false}}}`. Do not mix `output_format=` with raw `output_config["format"]`; the helper merges effort and format fine in the test.
- Raw alternative with `messages.create`: `output_config={"format": {"type":"json_schema","schema": {...,"additionalProperties": False}}}` then `json.loads(first text block)`. `anthropic.transform_schema(Model)` yields the schema the helper sends.
- `parse` has no `stream` kwarg in 2.x. On refusal or `max_tokens` the first text block may be missing or truncated: `parsed_output` can be None / raise; check `stop_reason == "end_turn"` first.
- Avoid forced tool_choice for classification; structured outputs replace it (V-skill). No `temperature=0`.
- Verified how: ran `messages.parse` against `httpx2.MockTransport`.

## 8. Prompt caching
- Render order `tools -> system -> messages`; a breakpoint on the LAST system block caches tools + system together. Put no timestamps, uuids or per-user text in system/tools; keep tool order and JSON key order deterministic.
```python
SYSTEM_BLOCKS = [{"type": "text", "text": STABLE_SYSTEM, "cache_control": {"type": "ephemeral"}}]  # ttl "5m" default, or "1h"
# optional growing-conversation tail: top-level auto caching
client.messages.stream(..., cache_control={"type": "ephemeral"}, system=SYSTEM_BLOCKS, tools=TOOLS, ...)
```
  `CacheControlEphemeralParam` = `{type: "ephemeral", ttl: "5m"|"1h"}` (V-pkg). `ToolParam` also accepts `cache_control`. Max 4 breakpoints per request.
- Usage fields: `usage.cache_creation_input_tokens` (write), `usage.cache_read_input_tokens` (read), `usage.input_tokens` (uncached only; EXCLUDES cache read/write on the Messages response), `usage.cache_creation.{ephemeral_5m_input_tokens, ephemeral_1h_input_tokens}`. Total prompt = input + cache_read + cache_creation. (OTel `gen_ai.usage.input_tokens` already INCLUDES cache reads and writes, so never add them again there.)
- Minimum cacheable prefix 512 tokens for Opus 5.5, Sonnet 5.5, Haiku 5.5 (skill says "check docs before relying"); shorter prefixes silently do not cache (`cache_creation_input_tokens: 0`, no error). Our test prompts will be below 512 tokens: do not assert cache hits in fake-model tests.
- Changing top-level `effort` between requests or editing the tool list breaks the cache (and thinking-block binding).
- Verified how: `SK/shared/prompt-caching.md`; field names from `Usage.model_fields` in the installed package.

## 9. Exceptions (most specific first; all in `anthropic.*`, V-pkg MRO)
```python
try: ...
except anthropic.RateLimitError:        # 429 retryable (not if spend cap; check e.response.headers.get("retry-after"))
except anthropic.OverloadedError:       # 529 retryable; subclass of InternalServerError
except anthropic.InternalServerError:   # >=500 retryable (also ServiceUnavailableError, DeadlineExceededError)
except anthropic.APITimeoutError:       # retryable; subclass of APIConnectionError, so put it BEFORE it
except anthropic.APIConnectionError:    # retryable
except anthropic.AuthenticationError:   # 401 no
except anthropic.PermissionDeniedError: # 403 no
except anthropic.NotFoundError:         # 404 (bad model id) no
except anthropic.RequestTooLargeError:  # 413 no
except anthropic.UnprocessableEntityError: # 422 no
except anthropic.BadRequestError:       # 400 no (print e.message)
except anthropic.APIStatusError:        # base for HTTP errors; .status_code, .response, .body
except anthropic.APIError:              # root (also APIResponseValidationError)
```
Also exist: `PaymentRequiredError` (402), `ConflictError` (409, SDK-retried), `RequestTimeoutError` (408), `GatewayTimeoutError`, `ContentTooLargeError`, `EnforcedSpendLimitReachedError`, many org-level errors. The SDK already retries 408/409/429/>=500/connection errors `max_retries` times; our own retry layer should only handle mid-stream failures (stream interrupted after tokens were emitted: do not blindly replay, tell the client). Errors during streaming surface as `APIStatusError` subclasses from the stream iterator. SSE `error` events mid-stream (e.g. overloaded) raise the same classes.
- Verified how: class MRO printed from installed package; retry table `SK/shared/error-codes.md`.

## 10. Built-in OpenTelemetry in the SDK (beta)
- Always compiled in; emits spans only if the `opentelemetry` API is importable and a real TracerProvider is registered (global, or pass `open_telemetry={"tracer_provider": p}`). Installed here: opentelemetry-api/sdk 1.45.2, OTLP http exporter. Default client option (V-pkg): `{'propagation': True, 'traces': {'enabled': True, 'content_mode': 'metadata_only', 'max_content_bytes': 750000}}`.
- Observed span (V-pkg, in-memory exporter, mock transport): name `anthropic.messages.create`, kind CLIENT, child of the active span (our `mine` span). Attributes: `gen_ai.provider.name=anthropic`, `gen_ai.operation.name=chat`, `gen_ai.request.model`, `gen_ai.request.max_tokens`, `gen_ai.response.id`, `gen_ai.response.model`, `gen_ai.usage.input_tokens` (incl. cache: 5 + 3 cache_read = 8), `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`, `gen_ai.usage.cache_write.input_tokens`, `anthropic.request.id`, `anthropic.message.stop_reason`, `http.*`, `server.*`, `url.*`. `content_mode: "content"` adds `gen_ai.input.messages`, `gen_ai.output.messages`, `gen_ai.system_instructions` (privacy: leave `metadata_only`). Tool spans `anthropic.tool_use <name>` only come from the beta tool runner.
- Toggles: `AsyncAnthropic(open_telemetry=False)` removes the spans (V-pkg: only our span remained), env `ANTHROPIC_OPEN_TELEMETRY=false`, `ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE=content`, `ANTHROPIC_OPEN_TELEMETRY_PROPAGATION=false` (V-pkg `_tracing.py`). Per call: `client.with_options(open_telemetry={**client.open_telemetry, "conversation_id": "conv_42"})` (replaces the whole option; sets `gen_ai.conversation.id`).
- Propagation: the SDK injects W3C `traceparent` into API requests (harmless; used only if API-side tracing is configured by an org admin).
- Streaming gotchas (V-skill): the stream span ends only when the stream is fully read or closed (always use `async with`); spans created while reading a stream are SIBLINGS of the SDK span, so wrap call plus read loop in our own span; in content mode the response is only recorded when using `messages.stream()`.
- Double counting: if we create our own generation span with token usage (Langfuse generation) AND leave SDK tracing on, Langfuse sees two LLM spans per call (our span plus child `anthropic.messages.create` carrying gen_ai usage) and may sum cost twice. Also any anthropic auto-instrumentation package duplicates it (skill says turn the SDK's own off). Recommendation: own the generation span ourselves (we control model name, cost, cache fields, thread/session attributes) and construct clients with `open_telemetry=False`; or conversely keep the SDK span and only add a parent span with no usage attrs. Pick one source for usage. With no TracerProvider registered (Langfuse env unset) the SDK span is a no-op, so tests are unaffected.
- Verified how: ran spans through `InMemorySpanExporter` in the venv; `SK/shared/opentelemetry.md` and `SK/python/claude-api/opentelemetry.md`.

## 11. Pricing per 1M tokens (for the pricing config)
From `SK/shared/model-migration.md` (Opus 5.5 "What carries over", Sonnet 5.5 and Haiku 5.5 intros) and `SK/shared/models.md`:

| Model | Input | Output | Cache write 5m | Cache write 1h | Cache read | Batch in/out |
|---|---|---|---|---|---|---|
| claude-opus-5-5 | 4.00 | 20.00 | 5.00 (1.25x) | 8.00 (2x) | 0.20 (0.05x) | 2 / 10 |
| claude-sonnet-5-5 | 2.00 | 10.00 | 2.50 (1.25x) | 4.00 (2x) | 0.10 (0.05x) | not stated here |
| claude-haiku-5-5, prompt <= 100K tokens | 0.10 | 0.50 | 0.125 (1.25x) | 0.20 (2x) | 0.01 (0.1x) | not stated |
| claude-haiku-5-5, prompt > 100K tokens | 0.50 | 2.50 | 0.625 | 1.00 | 0.05 | not stated |
- Opus fast mode (`speed: "fast"`) is $8 / $40; Priority Tier unsupported. Haiku rate card is chosen by prompt length (total prompt tokens incl. cache). Haiku 5.5 tokenizer yields ~30% more tokens than Haiku 4.5.
- Haiku cache-write dollar figures are computed from the stated multipliers (1.25x, 2x of input), not quoted; Sonnet batch rates are "Sonnet 5's" and not listed; UNVERIFIED against the live pricing page (skill `shared/live-sources.md` Pricing row). Bill cost as: `input*in + cache_creation*write + cache_read*read + output*out` (thinking tokens are in `output_tokens`).

## Quick gotcha list
1. Never send temperature/top_p/top_k. 2. Never `thinking={"type":"disabled"}` on Opus 5.5. 3. No assistant prefill. 4. No forced tool_choice on Opus/Sonnet 5.5. 5. Store `content` via `model_dump(mode="json", exclude_none=True)`, keep thinking blocks even if text empty, append-only history. 6. Read blocks by type; check `stop_reason` (refusal, max_tokens) before using content. 7. All tool_results for one assistant turn go in ONE user message. 8. `fallbacks` only on `client.beta.messages` with the beta flag; not for Haiku 5.5. 9. Use `async with` for streams. 10. Pick one OTel usage source.
