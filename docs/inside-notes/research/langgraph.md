# LangGraph digest (installed: langgraph 1.2.24)

Versions (uv pip list): langgraph 1.2.24, langgraph-checkpoint 4.3.2, langgraph-prebuilt 1.1.3, langgraph-sdk 0.4.14,
langchain-core 1.8.5, pytest 9.2.0, pytest-asyncio 1.5.0, anyio 4.16.0. Python 3.12.
Verified how (whole file): installed source `.venv/Lib/site-packages/langgraph/{graph/state.py,types.py,config.py,runtime.py,errors.py,_internal/_retry.py,warnings.py}`
plus tiny offline graphs run with `uv run python` (snippets below were executed with DeprecationWarning as error: none fired). Web docs not fetched (source was sufficient).

Imports:
```python
from langgraph.graph import StateGraph, START, END
from langgraph.runtime import Runtime
from langgraph.config import get_stream_writer  # also get_config()
from langgraph.types import RetryPolicy, TimeoutPolicy, Command
from langgraph.errors import GraphRecursionError  # subclass of RecursionError -> RuntimeError
```

## 1. StateGraph, reducers, edges
```python
import operator
from typing import Annotated, TypedDict


class State(TypedDict):
    messages: Annotated[list, operator.add]  # reducer: node return is appended
    steps: int  # no reducer: last write wins


g = StateGraph(State, context_schema=Ctx)  # state_schema is first positional
g.add_node("model", model_node)  # name inferred from fn if omitted
g.add_node("tools", tools_node)
g.add_edge(START, "model")
g.add_conditional_edges(
    "model", route, ["tools", END]
)  # 3rd arg = path map/list (optional; helps drawing)
g.add_edge("tools", "model")
app = g.compile()  # compile(checkpointer=None, *, cache, store, interrupt_before, interrupt_after, debug, name, transformers)
```
- Node return value: a partial state dict (only changed keys). Keys with reducers are merged, others overwritten. Return None/{} for no change. May also return `Command(update=..., goto=...)`.
- Router returns a node name or END (or a list of names).
- Nodes may be sync or async; use `async def` when awaiting AsyncAnthropic.
- Input to invoke/astream is a dict of state keys; missing non-reducer keys are absent from `state` (use `.get` or pass all keys).
- `ainvoke` returns the full final state dict.
- Verified how: ran a 2-node loop; result `{'msgs': ['m0:x','tool','m1:x'], 'n': 2}`.

## 2. Dependency injection: context_schema + Runtime[Context]
`config_schema=` is DEPRECATED (state.py ~line 155/225: removed in 2.0; use `context_schema`). Per-invocation services go in a dataclass passed as `context=` to ainvoke/astream.
```python
from dataclasses import dataclass


@dataclass
class Ctx:
    anthropic: AsyncAnthropic
    db: AsyncSession  # or pool / conn factory
    tool_ctx: ToolContext


async def model_node(state: State, runtime: Runtime[Ctx]) -> dict:
    client = runtime.context.anthropic
    ...


app = g.compile()
await app.ainvoke(init_state, context=Ctx(...), config={"recursion_limit": 12})
```
- Injected by parameter NAME: `runtime: Runtime[Ctx]`, `config: RunnableConfig`, (also `store`, `writer`). Runtime fields: `.context`, `.store`, `.stream_writer`, `.previous`, `.execution_info`. It does NOT carry config; add a `config` param or `get_config()`.
- Context is not serialized/checkpointed, so non-serializable objects (sessions, clients) are fine there. Never put them in State.
- Fallback still works: `config={"configurable": {"k": v}}` and `async def n(state, config): config["configurable"]["k"]` (verified). Prefer context.
- Verified how: runtime.py docstring; ran node reading `runtime.context.db`.

## 3. Async streaming
```python
async for mode, payload in app.astream(init, context=ctx, stream_mode=["custom", "updates"]):
    if mode == "custom":
        ...  # payload = exactly the object passed to writer(...)
    elif mode == "updates":
        ...  # payload = {"node_name": {partial update}}
```
Verified output (default version="v1"): tuples `(mode, data)` when stream_mode is a list:
```
('custom', {'type': 'token', 'text': 'he'})
('updates', {'model': {'msgs': ['m0:db1'], 'n': 1}})
```
- A bare str `stream_mode="custom"` yields the bare payload (no tuple). Default `"values"` yields full state each step.
- `version="v2"` kwarg of astream yields typed dicts `{"type": "custom"|"updates"|..., "ns": (), "data": ...}` for any stream_mode (verified). Default is v1. Pick one and stay consistent. Subgraph namespace only with `subgraphs=True`.
- Full astream signature: `(input, config=None, *, context=None, stream_mode=None, print_mode=(), output_keys=None, interrupt_before=None, interrupt_after=None, durability=None, control=None, subgraphs=False, debug=None, version='v1')`.

Token deltas from an async node:
```python
async def model_node(state, runtime: Runtime[Ctx]):
    write = get_stream_writer()  # call inside the node body
    async with runtime.context.anthropic.messages.stream(...) as s:
        async for text in s.text_stream:
            write({"type": "token", "text": text})
        final = await s.get_final_message()
    return {"messages": [...]}
```
- Python 3.12 contextvar caveat: get_stream_writer uses a contextvar; the "async needs >=3.11" limit in its docstring is satisfied on 3.12. Verified: a writer captured in the node and called from `asyncio.create_task`, from `asyncio.to_thread`, and `get_stream_writer()` called fresh inside a created task all emitted events. Safest: grab `write` once at the top of the node and pass it down. Outside any node run it raises (no runnable config).
- If the run's stream_mode lacks "custom", writer calls are silently dropped. `runtime.stream_writer` is the same writer.
- Do not use stream_mode="messages": it only taps langchain chat model callbacks, not the raw anthropic SDK.

## 4. Tool-calling loop with hard cap
```python
class State(TypedDict):
    messages: Annotated[list, operator.add]
    iterations: int


def route(state) -> str:
    if last_has_tool_use(state["messages"][-1]) and state["iterations"] < MAX_ITERS:
        return "tools"
    return END


# model node returns {"messages": [assistant_msg], "iterations": state["iterations"] + 1}
# tools node returns {"messages": [tool_result_msg]}
```
- Own counter = graceful stop (route to END or a "give up" node). Use as primary cap.
- `recursion_limit` (config key) counts super-steps; each node execution is 1 step, so one model+tools round = 2. Set `config={"recursion_limit": 2*MAX_ITERS + 3}` as the safety net. Default value not re-checked here (historically 25) - UNVERIFIED.
- Hitting it raises `GraphRecursionError("Recursion limit of 5 reached without hitting a stop condition. ...")` from ainvoke/astream (verified). Events yielded before the raise were already delivered; catch around the `async for`. MRO: GraphRecursionError -> RecursionError -> RuntimeError.
- Keep messages in State as plain dicts (anthropic content blocks); operator.add needs no langchain types.

## 5. No checkpointer (stateless per turn)
- `compile()` with no checkpointer: each ainvoke/astream starts from the input you pass; nothing persists; no thread_id needed (verified, all runs above). Pass history inside the input state: `{"messages": history + [user_msg], "iterations": 0}`.
- Caveats: no `interrupt()`/human-in-the-loop, no get_state, no resume after crash, no time travel. The final state's messages include the history you passed in (reducer appends); persist only the new tail yourself in Postgres.
- A checkpointer (langgraph-checkpoint-postgres, NOT installed) is needed only for: HITL approval of tool calls (refund/escalation confirm), resumable runs, or letting LangGraph own conversation memory.
- `context=` is independent of checkpointing.

## 6. Errors and retries
- A raising node: the exception propagates out of ainvoke/astream unchanged (verified: ValueError("boom") surfaced as ValueError). With astream earlier events were already yielded. Catch in the FastAPI handler and emit an SSE `error` event.
- `add_node(..., retry_policy=RetryPolicy | Sequence[RetryPolicy])`. RetryPolicy is a NamedTuple: `initial_interval=0.5, backoff_factor=2.0, max_interval=128.0, max_attempts=3 (incl. first try), jitter=True, retry_on=default_retry_on` (exception class, sequence of classes, or `Callable[[Exception], bool]`).
- `default_retry_on` (`_internal/_retry.py`): retries ConnectionError and httpx/requests 5xx; does NOT retry ValueError, TypeError, ArithmeticError, ImportError, LookupError, NameError, SyntaxError, RuntimeError, ReferenceError, Stop(Async)Iteration, OSError; returns True for ANY other exception. anthropic.APIError subclasses fall in that "other" bucket, so they would be retried by default (even 4xx), while the anthropic SDK already retries internally (max_retries).
- Recommendation: do NOT put RetryPolicy on the model node (double retry; a retry re-emits custom tokens already sent to the client). If used, give an explicit `retry_on` and an idempotent node (e.g. transient DB errors on a retrieval node).
- New add_node kwargs in 1.2.x (signature verified): `defer, metadata, input_schema, retry_policy, cache_policy, error_handler, destinations, timeout (float|timedelta|TimeoutPolicy), trace_policy`. `error_handler` = node invoked when a node raises (a failing handler fails the run); `TimeoutPolicy(run_timeout, idle_timeout, refresh_on="auto"|"heartbeat")` uses cooperative asyncio cancellation. UNVERIFIED by execution: error_handler return/state semantics and the exception type on timeout. Prefer plain try/except inside nodes.

## 7. Testing and deprecations
- pytest-asyncio 1.5.0: `@pytest.mark.asyncio` per test or `asyncio_mode = "auto"` (not currently set: grep of pyproject.toml found no `asyncio_mode`). Build the graph via a `build_graph()` factory; inject the fake model client through `context=` (no monkeypatching): `out = await app.ainvoke(state, context=Ctx(anthropic=FakeClient(), ...))`. Collect a stream with `[e async for e in app.astream(..., stream_mode=["custom","updates"])]`.
- Test the cap: `with pytest.raises(GraphRecursionError): await app.ainvoke(s, context=ctx, config={"recursion_limit": 4})`.
- Deprecation machinery: `langgraph/warnings.py` defines `LangGraphDeprecationWarning` (subclass of DeprecationWarning) with `LangGraphDeprecatedSinceV05/V10/V11`. Verified deprecated: `config_schema=` on StateGraph (use `context_schema`). From prior knowledge, UNVERIFIED against 1.2.24: `MessageGraph`, `langgraph.prebuilt.create_react_agent`, `config["configurable"]` for DI, StateGraph `input=`/`output=` kwargs (use `input_schema=`/`output_schema=`). We write our own loop so we avoid them. Run the suite with `-W error::DeprecationWarning` once to catch any.
- Compiling is cheap; a module-level compiled graph is fine since services arrive via context.

## Gotchas
1. Reducer lists: return only NEW items (`{"messages": [new]}`), never the whole list (duplicates).
2. Input must include non-reducer keys read via `state["x"]` (e.g. iterations).
3. Pass `context=`, not inside config; the node parameter must be named `runtime`.
4. List stream_mode -> tuples `(mode, data)`; str -> bare data; version="v2" -> typed dicts.
5. Catch GraphRecursionError before any generic RuntimeError handler.
6. Never retry a node that already streamed tokens; the anthropic SDK has its own retries.
