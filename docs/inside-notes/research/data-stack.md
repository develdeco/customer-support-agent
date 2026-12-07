# Data + web plumbing stack digest (verified against installed versions)

Installed: pgvector 0.5.1, sqlalchemy 2.1.9 (asyncio), asyncpg 0.32.0, fastembed 0.9.1, testcontainers 4.15.0,
pytest 9.2.0, pytest-asyncio 1.5.0, fastapi 0.165.0, sse-starlette 3.7.1, httpx 0.29.0. Python 3.12, Windows.
Verified = ran offline snippet / read `.venv/Lib/site-packages` source. Docker was NOT reachable during research,
so anything needing a live Postgres or container is UNVERIFIED.

## 1. pgvector + SQLAlchemy 2.1 async + asyncpg
- Import: `from pgvector.sqlalchemy import Vector` (also `VECTOR`, `HALFVEC`, `SPARSEVEC`, `BIT`, `avg`, `sum`). Use `Vector(384)`.
- It is a `UserDefinedType`; bind_processor serializes list/ndarray to text form `[0.1,0.2]`, result_processor returns a float
  array via `Vector._from_db`. It registers `ischema_names['vector']` for reflection.
- asyncpg registration: the pgvector README documents `register_vector` for SQLAlchemy only with psycopg/psycopg2, NOT asyncpg.
  Because the bind processor sends a string, no codec registration should be needed (compiled SQL for asyncpg is
  `embedding <=> $1`, no cast). UNVERIFIED against a live server. If a codec error appears, fall back to
  `@event.listens_for(engine.sync_engine, "connect")` + `dbapi_conn.run_async(pgvector.asyncpg.register_vector)` (then results become numpy arrays).
- Extension: `await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))` before `create_all` (container user is superuser).
- Column comparator methods: `cosine_distance` (`<=>`), `l2_distance` (`<->`), `max_inner_product` (`<#>`), `l1_distance` (`<+>`).
  Cosine similarity = `1 - cosine_distance`.

```python
from sqlalchemy import Index, Text, Computed, select
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from pgvector.sqlalchemy import Vector


class Base(DeclarativeBase): ...


class Chunk(Base):
    __tablename__ = "chunks"
    id: Mapped[int] = mapped_column(primary_key=True)
    body: Mapped[str] = mapped_column(Text)
    embedding = mapped_column(Vector(384))
    tsv = mapped_column(TSVECTOR, Computed("to_tsvector('english', body)", persisted=True))
    __table_args__ = (
        Index(
            "ix_chunks_emb_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_chunks_tsv_gin", "tsv", postgresql_using="gin"),
    )


q = (
    select(Chunk.id, Chunk.embedding.cosine_distance(qvec).label("dist")).order_by("dist").limit(20)
)  # qvec: list[float]
```
Verified compiled DDL (postgresql dialect):
`CREATE INDEX ix_hnsw ON chunks USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)`,
`CREATE INDEX ix_gin ON chunks USING gin (tsv)`,
column `tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', body)) STORED`.
Gotchas: the ORDER BY must be the bare distance expression (or a label of it) for HNSW to be used; `SET hnsw.ef_search = N`
(per tx) raises recall; pass `list[float]` (call `.tolist()` on numpy). Generated columns are read-only: never include `tsv` in inserts.
Verified how: compiled Table/Index in venv; read `pgvector/sqlalchemy/vector.py` and pgvector-0.5.1 METADATA README.

## 2. Full-text + RRF
```python
from sqlalchemy import func, select, text, bindparam

tsq = func.websearch_to_tsquery("english", bindparam("q"))
fts = (
    select(Chunk.id, func.ts_rank_cd(Chunk.tsv, tsq).label("score"))
    .where(Chunk.tsv.op("@@")(tsq))
    .order_by(text("score DESC"))
    .limit(20)
)
```
Verified: compiles to `ts_rank_cd(chunks.tsv, websearch_to_tsquery('english'::REGCONFIG, :q))` and `chunks.tsv @@ websearch_to_tsquery(...)`.
Use `.op("@@")` (not `.match()`, which emits plainto_tsquery). Query config must equal the generated column's config ('english')
for GIN use. Stopword-only input gives an empty tsquery and zero hits - fine for RRF below.

RRF in Python (k=60; inputs are id lists ordered best-first):
```python
def rrf(*ranked: list[int], k: int = 60, top: int = 8) -> list[int]:
    s: dict[int, float] = {}
    for ids in ranked:
        for r, i in enumerate(ids, start=1):
            s[i] = s.get(i, 0.0) + 1.0 / (k + r)
    return sorted(s, key=s.get, reverse=True)[:top]
```
Single-SQL variant (UNVERIFIED on live DB; standard Postgres; with `text()` cast `CAST(:qv AS vector)` and pass the `[..]` string):
```sql
WITH v AS (SELECT id, row_number() OVER (ORDER BY embedding <=> :qv) AS r FROM chunks ORDER BY embedding <=> :qv LIMIT 20),
     f AS (SELECT id, row_number() OVER (ORDER BY ts_rank_cd(tsv, q) DESC) AS r
           FROM chunks, websearch_to_tsquery('english', :q) q WHERE tsv @@ q LIMIT 20)
SELECT coalesce(v.id, f.id) AS id, coalesce(1.0/(60+v.r),0) + coalesce(1.0/(60+f.r),0) AS score
FROM v FULL OUTER JOIN f ON v.id = f.id ORDER BY score DESC LIMIT 8;
```
Recommendation: two SQLAlchemy queries + Python `rrf` (testable without Postgres), then fetch rows by id.

## 3. fastembed 0.9.1
- `from fastembed import TextEmbedding`. Default model `BAAI/bge-small-en-v1.5`: dim 384 (VERIFIED via `TextEmbedding.list_supported_models()`), ~0.067 GB.
- Registry (dim / GB): bge-base-en-v1.5 768/0.21; bge-large-en-v1.5 1024/1.2; sentence-transformers/all-MiniLM-L6-v2 384/0.09;
  snowflake-arctic-embed-xs 384/0.09; nomic-embed-text-v1.5 768/0.52; paraphrase-multilingual-MiniLM-L12-v2 384/0.22.
- Ctor: `TextEmbedding(model_name='BAAI/bge-small-en-v1.5', cache_dir=None, threads=None, providers=None, cuda=Device.AUTO, device_ids=None, lazy_load=False, **kwargs)`.
  Cache dir order: `cache_dir` arg, env `FASTEMBED_CACHE_PATH`, else `<tempdir>/fastembed_cache` (temp may be purged - set the env var to a
  persistent dir). `threads` = onnxruntime intra-op threads. `lazy_load=True` defers load/download to first embed.
- Methods are all SYNC and return generators of numpy arrays (nothing computes until iterated):
  `embed(documents, batch_size=256, parallel=None)`, `query_embed(query)`, `passage_embed(texts)`.
  Use `query_embed` for user queries (bge adds its query instruction), `passage_embed`/`embed` for corpus chunks.
```python
vec = await asyncio.to_thread(lambda: next(iter(model.query_embed(q))).tolist())
vecs = await asyncio.to_thread(lambda: [v.tolist() for v in model.passage_embed(texts)])
```
  Materialize inside the thread (generators are lazy). Build the model once (app lifespan / module singleton).
- Reranker: `from fastembed.rerank.cross_encoder import TextCrossEncoder`; ctor `(model_name, cache_dir=None, threads=None, providers=None, cuda=..., device_ids=None, lazy_load=False)`.
  `rerank(query: str, documents: Iterable[str], batch_size=64, **kwargs) -> Iterable[float]`: one raw relevance score (logit, higher is better, unbounded,
  not a probability) per document, in INPUT order - sort yourself.
  Supported (GB): Xenova/ms-marco-MiniLM-L-6-v2 0.08; Xenova/ms-marco-MiniLM-L-12-v2 0.12; BAAI/bge-reranker-base 1.04;
  jinaai/jina-reranker-v1-tiny-en 0.13; jinaai/jina-reranker-v1-turbo-en 0.15; BAAI/bge-reranker-v2-m3 2.27 (int8: 0.57).
```python
scores = await asyncio.to_thread(lambda: list(reranker.rerank(q, [c.body for c in cands])))
ranked = [c for _, c in sorted(zip(scores, cands), key=lambda t: t[0], reverse=True)]
```
Models were not downloaded: runtime output shapes are UNVERIFIED (signatures and registries are verified).
Verified how: `inspect.signature` + `list_supported_models()` in venv; `fastembed/common/utils.py:81-82` for the cache env var.

## 4. testcontainers 4.15 PostgresContainer
- Import: `from testcontainers.community.postgres import PostgresContainer` (`testcontainers.postgres` still works but emits DeprecationWarning).
- Ctor: `PostgresContainer(image="postgres:latest", port=5432, username=None, password=None, dbname=None, driver="psycopg2", **kwargs)`;
  user/password/db default to `test` (or POSTGRES_USER/PASSWORD/DB env). Kwarg is `username` (`user` raises). Image: `pgvector/pgvector:pg16`.
- `get_connection_url(host=None, driver=<unset>)` returns `postgresql+psycopg2://test:test@host:mappedport/test` by default.
  Pass `driver="asyncpg"` there or in the ctor to get `postgresql+asyncpg://...` directly usable by `create_async_engine`
  (`driver=None` gives bare `postgresql://`). psycopg2 is not needed when overriding.
- Readiness: `_connect` runs an `ExecWaitStrategy` executing `psql ... --host 127.0.0.1 -c 'select version();'` inside the container;
  `start()`/`with` blocks until it succeeds. No manual sleep.
- Ryuk: reaper image `testcontainers/ryuk:0.8.1`, auto-started to reap containers when the process dies. Opt out with env
  `TESTCONTAINERS_RYUK_DISABLED=true`. Other envs: `TC_HOST`/`TESTCONTAINERS_HOST_OVERRIDE`, `TESTCONTAINERS_DOCKER_SOCKET_OVERRIDE`,
  `RYUK_RECONNECTION_TIMEOUT`.
- Windows + Docker Desktop: Docker Desktop must be running (Linux containers, WSL2 backend). If Ryuk causes trouble, disable it and rely on the
  `with` block teardown. First run pulls the image (a few hundred MB). Make the fixture skip (`pytest.skip`) when Docker is unreachable.
  Container start itself is UNVERIFIED here (Docker was down).
```python
# tests/conftest.py
import pytest, pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from testcontainers.community.postgres import PostgresContainer


@pytest.fixture(scope="session")
def pg_url():
    with PostgresContainer("pgvector/pgvector:pg16", driver="asyncpg") as pg:
        yield pg.get_connection_url()


@pytest_asyncio.fixture(scope="session")
async def engine(pg_url):
    eng = create_async_engine(pg_url)
    async with eng.begin() as c:
        await c.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await c.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()
```
Verified how: printed `PostgresContainer` source via inspect; ryuk settings in `testcontainers/core/config.py`.

## 5. pytest-asyncio 1.5.0
- Config keys (plugin.py): `asyncio_mode` (`strict`|`auto`), `asyncio_default_fixture_loop_scope`, `asyncio_default_test_loop_scope`.
  Leaving fixture loop scope unset emits a warning. The project's pyproject already sets `asyncio_mode = "auto"` and both loop scopes to `"session"`.
- With both scopes `session`, ONE event loop serves all tests and session fixtures, so a session-scoped async engine (asyncpg connections are loop-bound) is safe.
  Declare async fixtures with `@pytest_asyncio.fixture(scope="session")`. Per-fixture override: `loop_scope="session"`; per-test: `@pytest.mark.asyncio(loop_scope="session")`.
- Isolation: per-test transaction + rollback, or autouse `TRUNCATE`. Sync session fixtures (the container) are shareable.
- Gotcha: if a test runs on a `function` loop scope while the engine lives on the session loop you get "attached to a different loop" errors; keep test scope = session.
Verified how: grep of `pytest_asyncio/plugin.py`; read `pyproject.toml`.

## 6. SSE: FastAPI 0.165 ships NATIVE SSE (VERIFIED)
`fastapi/sse.py` exports `EventSourceResponse`, `ServerSentEvent`, `format_sse_event`. Set `response_class=EventSourceResponse` on an (async) generator
path operation; any HTTP method (POST fine). Behavior (`fastapi/routing.py` ~570-690):
- Plain yielded objects (dict, pydantic model) are JSON-encoded into `data:`; a return annotation like `-> AsyncIterable[Model]` validates items.
- `ServerSentEvent(data=, raw_data=, event=, id=, retry=, comment=)`: `data` is ALWAYS JSON-dumped (strings get quoted); `raw_data` sends text as-is;
  they are mutually exclusive; `event`/`id` must be single line.
- Built-in keepalive comment `: ping` after 15 s of silence (`fastapi.sse._PING_INTERVAL = 15.0`, private, no argument). Sets `Cache-Control: no-cache`
  and `X-Accel-Buffering: no`. Sync generators run in a threadpool. Content-type `text/event-stream; charset=utf-8`.
```python
from collections.abc import AsyncIterable
from fastapi import FastAPI
from fastapi.sse import EventSourceResponse, ServerSentEvent

app = FastAPI()


@app.post("/chat", response_class=EventSourceResponse)
async def chat(body: ChatIn) -> AsyncIterable[ServerSentEvent]:
    try:
        async for ev in run_agent(body):
            yield ServerSentEvent(event=ev.type, data=ev.model_dump(), id=str(ev.seq))
        yield ServerSentEvent(event="done", raw_data="[DONE]")
    finally:
        ...  # cleanup on client disconnect (cancellation arrives at a yield)
```
Verified wire output (ran offline): `event: token`, `data: {"t": "hi"}`, `id: 1`, blank line; plain dict gives `data: {"x": 1}`; raw_data gives `data: [DONE]`.
Disconnect propagation timing is UNVERIFIED.

Alternative (also verified working): `sse_starlette.EventSourceResponse(gen, ping=15)` returned from a normal route. Signature extras: `ping` (default 15 s),
`ping_message_factory`, `send_timeout`, `client_close_handler_callable`, `shutdown_event`, `shutdown_grace_period`, `cleanup_timeout=30.0`. Yield dicts
`{"event","data","id","retry"}` or its own `ServerSentEvent`; `data` is NOT JSON-encoded there (`json.dumps` it yourself). Prefer the native FastAPI one unless you
need those knobs; do not mix both in one route. Both import as `EventSourceResponse` - mind the module.

Test consumption (verified offline, works for both):
```python
import httpx

async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
    async with c.stream("POST", "/chat", json={...}) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        event, events = None, []
        async for line in r.aiter_lines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                events.append((event, line[5:].strip()))
            elif line == "":
                event = None
```
`ASGITransport` does not run lifespan; init app state manually in fixtures (or use `asgi-lifespan`, not installed).

## 7. asyncpg on Windows
- Default Windows loop is `ProactorEventLoop` (verified: `type(asyncio.new_event_loop())`, policy `WindowsProactorEventLoopPolicy`). asyncpg 0.32 works on it;
  the Selector-loop requirement is a psycopg3-async issue, not asyncpg. A live connection on Windows is UNVERIFIED (no DB).
- `uvicorn/loops/asyncio.py` returns `ProactorEventLoop` on Windows (Selector in the alternate branch); either is fine for asyncpg.
- Do not set a Selector policy unless some other library demands it. Create the async engine inside the running loop (app lifespan), not at import.
Verified how: venv snippet for loop type; `uvicorn/loops/asyncio.py` source.
