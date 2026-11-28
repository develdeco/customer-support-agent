# Tracing: Langfuse Python SDK 5.2.0 on OpenTelemetry (sdk/exporter 1.45.2)

Verified how: installed source `.venv/Lib/site-packages/langfuse` (v5.2.0), offline snippets run with `uv run python`, docs fetched 2026-11-28 (langfuse.com/integrations/native/opentelemetry, /self-hosting/deployment/docker-compose, /self-hosting/administration/headless-initialization, /pricing). Items marked UNVERIFIED were not confirmed.

## 1. Recommendation

Use (a) Langfuse SDK v5 (`Langfuse` client). It is OTel-based, ships the Langfuse OTLP exporter (auth, `x-langfuse-ingestion-version: 4`, batching), has mask hooks and `get_trace_url`, and becomes inert without keys. (b) plain OTel + OTLP works but you hand-write auth, attribute mapping and redaction. Choose (a); keep (b) as reference/fallback.

### (a) SDK v5
- Env vars (`_client/environment_variables.py`): `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` (preferred; `LANGFUSE_HOST` is a deprecated alias; ctor args `base_url`/`host`), `LANGFUSE_TRACING_ENABLED` (`false` disables), `LANGFUSE_TRACING_ENVIRONMENT`, `LANGFUSE_RELEASE`, `LANGFUSE_SAMPLE_RATE`, `LANGFUSE_FLUSH_AT`, `LANGFUSE_FLUSH_INTERVAL`, `LANGFUSE_TIMEOUT` (default 5s), `LANGFUSE_DEBUG`, `LANGFUSE_OTEL_TRACES_EXPORT_PATH`. Always set base URL explicitly (default when unset: UNVERIFIED).
- Endpoint used (`_client/span_processor.py`): `{base_url}/api/public/otel/v1/traces`; headers `Authorization: Basic base64(pk:sk)`, `x-langfuse-ingestion-version: 4`, `x-langfuse-sdk-name/version`, `x-langfuse-public-key`.
- Inert without keys (VERIFIED: all LANGFUSE_*/OTEL_* unset, `socket.connect` patched to raise): `Langfuse()` logs a WARNING ("initialized without public_key. Client will be disabled"), uses `NoOpTracer`, creates no provider. `start_as_current_observation`, `update`, `@observe`, `flush`, `shutdown` all run without error; `get_current_trace_id()` and `get_trace_url()` return `None`; global provider stays `ProxyTracerProvider`. `update_current_*` logs "Context error: No active span" warnings. Silence: `logging.getLogger("langfuse").setLevel(logging.ERROR)`.
- Global provider (`_client/resource_manager.py::_init_tracer_provider`): if the global provider is still the default `ProxyTracerProvider`, Langfuse creates an SDK `TracerProvider` and calls `set_tracer_provider`. If a real global provider exists, Langfuse adds its `LangfuseSpanProcessor` to it (so set your own provider BEFORE creating `Langfuse`, or pass `tracer_provider=`). `id_generator` ignored when a provider exists. Default export filter `is_default_export_span`: only Langfuse-scope, `gen_ai.*` and known LLM-instrumentor spans are exported; override with `should_export_span=` (helpers in `langfuse.span_filter`).
- Ctor (verified via `inspect.signature`): `Langfuse(*, public_key, secret_key, base_url, host, timeout, httpx_client, debug, tracing_enabled=True, flush_at, flush_interval, environment, release, media_upload_thread_count, sample_rate, mask, mask_otel_spans, should_export_span, additional_headers, tracer_provider, id_generator, span_exporter, otel_compression, skills)`.
- `span_exporter=` replaces the OTLP exporter entirely (no endpoint/auth wired; add `x-langfuse-ingestion-version=4` yourself). It is the offline test seam: pass an in-memory exporter (VERIFIED, spans captured with real attributes).
- Imports: `from langfuse import Langfuse, get_client, observe, propagate_attributes`.

### (b) Plain OTel + OTLP HTTP (reference)
- `from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter`. Endpoint `https://cloud.langfuse.com/api/public/otel/v1/traces` (EU), `https://us.cloud.langfuse.com/...` (US), `http://localhost:3000/api/public/otel/v1/traces` (self-hosted, needs Langfuse >= 3.22). With env var `OTEL_EXPORTER_OTLP_ENDPOINT` use base `.../api/public/otel`.
- Headers: `Authorization: Basic <base64(pk-lf-...:sk-lf-...)>`, `x-langfuse-ingestion-version: 4` (without it data can lag up to 10 min). HTTP protobuf/JSON only, NO gRPC. No required resource attributes; root span must be exported.
```python
import base64
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

auth = base64.b64encode(f"{pk}:{sk}".encode()).decode()
exp = OTLPSpanExporter(
    endpoint=f"{base}/api/public/otel/v1/traces",
    headers={"Authorization": f"Basic {auth}", "x-langfuse-ingestion-version": "4"},
)
tp = TracerProvider()
tp.add_span_processor(BatchSpanProcessor(exp))
```

## 2. Attributes (`_client/attributes.py::LangfuseOtelSpanAttributes`; VERIFIED in captured spans)
| Purpose | Key |
|---|---|
| observation type | `langfuse.observation.type`: span, generation, event, embedding, agent, tool, chain, retriever, guardrail, evaluator |
| input / output | `langfuse.observation.input` / `.output` (JSON strings) |
| level / status | `langfuse.observation.level` (DEBUG/DEFAULT/WARNING/ERROR), `langfuse.observation.status_message` |
| obs metadata | `langfuse.observation.metadata.<key>` (JSON-encoded values) |
| model / params | `langfuse.observation.model.name`, `langfuse.observation.model.parameters` (JSON) |
| usage | `langfuse.observation.usage_details` (JSON, e.g. `{"input":10,"output":5}`) |
| cost | `langfuse.observation.cost_details` (JSON, e.g. `{"total":0.001}`) |
| first token | `langfuse.observation.completion_start_time` (ISO) |
| session id | `session.id` (v5 writes this; backend also reads `langfuse.session.id`, `gen_ai.conversation.id`) |
| user id | `user.id` (backend also reads `langfuse.user.id`) |
| trace name / tags | `langfuse.trace.name`, `langfuse.trace.tags` (string array) |
| trace metadata | `langfuse.trace.metadata.<key>` |
| env / release / version | `langfuse.environment`, `langfuse.release`, `langfuse.version` |

Backend also accepts (docs): model from `gen_ai.request.model`/`gen_ai.response.model`; usage from `gen_ai.usage.*` (`gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`); cost `gen_ai.usage.cost` (stored as total); input/output fallbacks `gen_ai.prompt`/`gen_ai.completion`/`input.value`/`output.value`; a span with a model attribute and no explicit type is inferred as generation. Unmapped attributes land in metadata.attributes. Trace-level attributes (session, user, name, tags) must be on EVERY span; `propagate_attributes` does that.

### App code (VERIFIED run, with in-memory exporter)
```python
from langfuse import Langfuse, propagate_attributes

lf = Langfuse()  # env-driven; inert without keys
with lf.start_as_current_observation(name="chat_turn", as_type="span", input={"q": text}) as root:
    with propagate_attributes(
        session_id=conversation_id,
        user_id=user_id,
        trace_name="chat_turn",
        tags=["support"],
        metadata={"turn": "3"},
    ):
        with lf.start_as_current_observation(name="retrieve", as_type="retriever") as r:
            r.update(output=docs)
        with lf.start_as_current_observation(
            name="llm", as_type="generation", model=model, model_parameters={"max_tokens": 1024}
        ) as g:
            resp = client.messages.create(...)
            g.update(
                output=text,
                usage_details={
                    "input": resp.usage.input_tokens,
                    "output": resp.usage.output_tokens,
                },
                cost_details={"total": usd},
            )
        with lf.start_as_current_observation(name="lookup_order", as_type="tool", input=args) as t:
            t.update(output=result)
    trace_id = root.trace_id  # 32 hex chars; persist with the turn row
```
`start_as_current_observation(*, trace_context=None, name, as_type="span", input, output, metadata, version, level, status_message, [generation only: completion_start_time, model, model_parameters, usage_details, cost_details, prompt], end_on_exit)`. Others: `start_observation`, `update_current_generation/span`, `create_event`, `create_trace_id(seed=)`, `get_current_trace_id()`. Decorator `@observe(name=, as_type=, capture_input=, capture_output=, transform_to_string=)`. Exceptions inside the context mark the observation ERROR. Cost: if `cost_details` omitted Langfuse infers cost server-side from model name + usage (documented, not run); pass explicit cost for unknown models. UNVERIFIED: usage_details keys for Anthropic cache tokens; check docs before using. Keep `model` as the exact Anthropic model id string.

## 3. Redaction (VERIFIED with in-memory exporter)
Two SDK hooks, both applied before export:
1. `mask`: `def mask(*, data: Any, **kwargs) -> Any` (keyword-only `data`, return JSON-serializable). Applied to input, output and metadata passed to observations (`span.py::_process_media_and_apply_mask`). `data` may be str/dict/list: recurse.
2. `mask_otel_spans`: `def f(*, params: MaskOtelSpansParams) -> Optional[MaskOtelSpansResult]`. `params.spans: Mapping[OtelSpanIdentifier, OtelSpanData]` (trace_id, span_id, parent_span_id, name, instrumentation_scope_name/version, attributes, resource_attributes). Return `MaskOtelSpansResult(span_patches={ident: OtelSpanPatch(set_attributes={...}, delete_attributes=(...))})`; all from `langfuse.types`. Runs sync on the batch thread: keep fast, no request locals. Raising drops the WHOLE batch, so try/except. Metadata attribute values are JSON strings. VERIFIED it patches arbitrary attributes (also with a custom `span_exporter`).

LIMITATION (VERIFIED): span EVENTS are NOT masked (event attribute with an email passed through unchanged); names and links cannot be changed. So: no PII in span names; do not `record_exception` with raw user text (message goes into an event); use `update(status_message=scrubbed)`.

Use both: `mask` for structured I/O, `mask_otel_spans` as a net over every string attribute.
```python
import re
from langfuse.types import MaskOtelSpansResult, OtelSpanPatch

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")  # payment fragments: also add IBAN, cvv, last4 rules
ADDR = re.compile(
    r"\b\d{1,5}\s+[A-Za-z0-9.\s]{2,40}\s(?:Street|St|Ave|Avenue|Road|Rd|Blvd|Lane|Ln|Drive|Dr)\b",
    re.I,
)


def scrub_str(s):
    for rx, t in ((EMAIL, "[EMAIL]"), (CARD, "[CARD]"), (ADDR, "[ADDRESS]")):
        s = rx.sub(t, s)
    return s


def scrub(x):
    if isinstance(x, str):
        return scrub_str(x)
    if isinstance(x, dict):
        return {k: scrub(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [scrub(v) for v in x]
    return x


def mask(*, data, **kw):
    return scrub(data)


def mask_otel_spans(*, params):
    try:
        patches = {}
        for ident, s in params.spans.items():
            up = {
                k: n
                for k, v in s.attributes.items()
                if isinstance(v, str) and (n := scrub_str(v)) != v
            }
            if up:
                patches[ident] = OtelSpanPatch(set_attributes=up)
        return MaskOtelSpansResult(span_patches=patches)
    except Exception:  # fail closed: strip everything instead of leaking
        return MaskOtelSpansResult(
            span_patches={
                i: OtelSpanPatch(delete_attributes=tuple(s.attributes))
                for i, s in params.spans.items()
            }
        )


lf = Langfuse(mask=mask, mask_otel_spans=mask_otel_spans)
```
Gotcha: a loose card regex also hits long ids/timestamps in JSON strings; skip keys like `session.id`, `langfuse.internal.*`, and test patterns on fixtures.

### Exporter-wrapper pattern (also covers events; plain OTel path)
`ReadableSpan` must not be mutated in `on_end`. Wrap the EXPORTER and export redacted copies:
```python
from opentelemetry.sdk.trace import ReadableSpan, Event


class RedactingExporter(SpanExporter):
    def __init__(self, inner):
        self.inner = inner

    def export(self, spans):
        return self.inner.export([self._copy(s) for s in spans])

    def _copy(self, s):
        return ReadableSpan(
            name=s.name,
            context=s.context,
            parent=s.parent,
            resource=s.resource,
            attributes={k: scrub(v) for k, v in (s.attributes or {}).items()},
            events=[
                Event(e.name, {k: scrub(v) for k, v in (e.attributes or {}).items()}, e.timestamp)
                for e in s.events
            ],
            links=s.links,
            kind=s.kind,
            instrumentation_scope=s.instrumentation_scope,
            status=s.status,
            start_time=s.start_time,
            end_time=s.end_time,
        )

    def shutdown(self):
        self.inner.shutdown()

    def force_flush(self, timeout_millis=30000):
        return self.inner.force_flush(timeout_millis)
```
UNVERIFIED: exact `ReadableSpan.__init__` kwargs in 1.45.2 (run once to confirm). Use with SDK v5 via `Langfuse(span_exporter=RedactingExporter(OTLPSpanExporter(...)))`, then auth/headers are yours (section 1b).

## 4. Trace URL for the review UI
- `Langfuse.get_trace_url(*, trace_id=None) -> Optional[str]` returns `f"{base_url}/project/{project_id}/traces/{trace_id}"`, or None if no trace id or project lookup fails (VERIFIED in source; None when disabled). Project id comes from `self.api.projects.get()` (blocking HTTP once, cached in `_project_id`): do not call on the hot path.
- Recommended: persist only `trace_id` per turn; build the URL in the review API from a configured `LANGFUSE_PROJECT_ID`, or resolve once at startup (`lf.api.projects.get().data[0].id`, try/except, cache). Local self-host: `LANGFUSE_INIT_PROJECT_ID` makes the id deterministic (assumed equal to the project id in URLs, UNVERIFIED). Cloud: id is in the UI URL `/project/<id>`.
- Projectless `/trace/{traceId}` redirect: existed historically (302 to the project URL) but no current official doc found; a Langfuse PR (#19180) made it auth-gated; a downstream repo saw a 500. UNVERIFIED, do not rely on it.
- When tracing is disabled, trace_id is None: hide the link.

## 5. Flush / shutdown
- Background `BatchSpanProcessor` thread (`flush_at`, `flush_interval`); atexit shutdown is registered. `lf.flush()` blocks until sent; `lf.shutdown()` flushes and stops threads. Both are no-ops when disabled (VERIFIED).
```python
@asynccontextmanager
async def lifespan(app):
    lf = build_langfuse()
    yield
    await asyncio.to_thread(lf.shutdown)  # blocking network, keep off the event loop
```
- Never `flush()` per request. CLI eval run: call `lf.flush()` (or `shutdown()`) at the end or short-lived processes drop spans.
- Tests: Langfuse instances are cached per public key and the global TracerProvider is set once per process; use one session-scoped client with an in-memory `span_exporter`, call `lf.flush()` then read and clear the exporter per test. UNVERIFIED: clean re-init across tests.

## 6. Self-hosting (optional compose profile)
- Official file: `docker-compose.yml` in `https://github.com/langfuse/langfuse` (main); `docker compose up -d`; health `http://localhost:3000/api/public/health`; upgrade `docker compose up -d --pull always`.
- Services: `langfuse-web` (UI+API, 3000), `langfuse-worker` (3030, loopback), ClickHouse, MinIO (host 9090, console 9091 loopback), Redis, Postgres, optional AI Gateway (beta, 3031). It has its own Postgres: do not reuse ours.
- Secrets marked `# CHANGEME`: `DATABASE_URL`/`POSTGRES_PASSWORD`, `SALT`, `ENCRYPTION_KEY`, `NEXTAUTH_SECRET`, `CLICKHOUSE_PASSWORD`, `REDIS_AUTH`, `MINIO_ROOT_PASSWORD` (+3 `LANGFUSE_S3_*_SECRET_ACCESS_KEY` equal to it). `NEXTAUTH_URL=http://localhost:3000`. No quotes around values in compose env.
- Headless init (only if missing at first start): `LANGFUSE_INIT_ORG_ID`, `LANGFUSE_INIT_PROJECT_ID`, `LANGFUSE_INIT_PROJECT_PUBLIC_KEY`, `LANGFUSE_INIT_PROJECT_SECRET_KEY`, `LANGFUSE_INIT_USER_EMAIL`, `LANGFUSE_INIT_USER_PASSWORD` (optional `_ORG_NAME`, `_PROJECT_NAME`, `_USER_NAME`, `_PROJECT_RETENTION`). Then app env: `LANGFUSE_BASE_URL=http://localhost:3000` + those keys.
- Resources: docs give a VM minimum of 4 cores, 16 GiB RAM, 100 GiB disk; images ~980 MB compressed. Realistic idle local footprint a few GB (UNVERIFIED). Ship as opt-in (`profiles: ["langfuse"]` or a separate compose file); local/test only, no HA; `docker compose down -v` wipes data.
- Langfuse Cloud Hobby (free): 50k units/month, 30 days data access, 2 users, unlimited projects, no credit card (pricing page). Needs the user's own keys (Settings -> API Keys); EU `https://cloud.langfuse.com`, US `https://us.cloud.langfuse.com`. Keys only via env, never committed.

## 7. Gotchas
- Startup warnings without keys are expected; raise the `langfuse` logger level.
- Prefer `LANGFUSE_BASE_URL` over `LANGFUSE_HOST`; no trailing path.
- Exported spans carry `session.id` / `user.id` (not `langfuse.session.id`); tests asserting attributes must use these.
- Metadata attribute values are JSON strings (`3` -> `'3'`, `"3"` -> `'"3"'`).
- No auto-instrumentation for the `anthropic` SDK here: create generations manually.
