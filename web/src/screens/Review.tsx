import { useEffect, useState } from "react";
import { api } from "../api/client.ts";
import type { Session } from "../api/client.ts";
import type { Health, Outcome, ReviewDetail, ReviewRow, TurnView } from "../api/types.ts";
import { money, ms, when, words } from "../format.ts";
import AgentGate from "./AgentGate.tsx";
import { fromStored } from "../bubble.ts";
import { MessageBubble } from "../components/MessageBubble.tsx";

const OUTCOMES: Array<Outcome | "all"> = ["all", "open", "resolved", "escalated", "abandoned"];

export function ReviewPage() {
  return (
    <AgentGate title="Conversation review">
      {(session, signOut) => <ReviewList session={session} signOut={signOut} />}
    </AgentGate>
  );
}

export function ReviewDetailPage({ id }: { id: string }) {
  return (
    <AgentGate title="Conversation review">
      {(session) => <ReviewDetailView id={id} session={session} />}
    </AgentGate>
  );
}

function ReviewList({ session, signOut }: { session: Session; signOut: () => void }) {
  const [filter, setFilter] = useState<Outcome | "all">("all");
  const [rows, setRows] = useState<ReviewRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tracing, setTracing] = useState<boolean | null>(null);

  useEffect(() => {
    api<Health>("/health")
      .then((h) => setTracing(h.tracing ?? null))
      .catch(() => setTracing(null));
  }, []);

  useEffect(() => {
    const query = filter === "all" ? "" : `?outcome=${filter}`;
    api<ReviewRow[]>(`/review/conversations${query}`, { token: session.token })
      .then((data) => {
        setRows(data);
        setError(null);
      })
      .catch((e: Error) => setError(e.message));
  }, [filter, session.token]);

  return (
    <section className="page wide">
      <div className="page-head">
        <h1>Conversation review</h1>
        <div className="row agent-bar">
          <span className="muted">Signed in as {session.name}</span>
          <button className="btn quiet" onClick={signOut}>
            Sign out
          </button>
        </div>
      </div>
      <div className="filters" role="tablist" aria-label="Filter by outcome">
        {OUTCOMES.map((o) => (
          <button
            key={o}
            role="tab"
            aria-selected={filter === o}
            className={`chip${filter === o ? " on" : ""}`}
            onClick={() => setFilter(o)}
          >
            {o}
          </button>
        ))}
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {rows && rows.length === 0 && <p className="empty-state">No conversations with this outcome yet.</p>}
      {rows && rows.length > 0 && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Conversation</th>
                <th>Outcome</th>
                <th className="num">Turns</th>
                <th className="num">Tool calls</th>
                <th>Sources</th>
                <th className="num">Cost</th>
                <th className="num">Latency p50 / max</th>
                <th>Started</th>
                <th>Trace</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id}>
                  <td>
                    <a href={`#/review/${r.id}`}>{r.customer_name ?? "Guest"}</a>
                    <span className="muted small"> {r.id.slice(0, 8)}</span>
                  </td>
                  <td>
                    <OutcomePill outcome={r.outcome} />
                    {r.escalated && r.outcome !== "escalated" && <span className="tag"> handoff</span>}
                  </td>
                  <td className="num">{r.turn_count}</td>
                  <td className="num">{r.tool_call_count}</td>
                  <td>
                    <ArticleIds ids={r.source_article_ids} empty="-" />
                  </td>
                  <td className="num">{money(r.total_cost_usd)}</td>
                  <td className="num">
                    {ms(r.latency_p50_ms)} / {ms(r.latency_max_ms)}
                  </td>
                  <td>{when(r.created_at)}</td>
                  <td>
                    {r.trace_url ? (
                      <a href={r.trace_url} target="_blank" rel="noreferrer">
                        Open trace
                      </a>
                    ) : tracing === false ? (
                      <span className="muted">tracing off</span>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function OutcomePill({ outcome }: { outcome: Outcome }) {
  return <span className={`pill outcome-${outcome}`}>{outcome}</span>;
}

function ReviewDetailView({ id, session }: { id: string; session: Session }) {
  const [detail, setDetail] = useState<ReviewDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api<ReviewDetail>(`/review/conversations/${id}`, { token: session.token })
      .then(setDetail)
      .catch((e: Error) => setError(e.message));
  }, [id, session.token]);

  if (error) {
    return (
      <section className="page">
        <p className="error" role="alert">
          {error}
        </p>
        <a href="#/review">Back to review</a>
      </section>
    );
  }
  if (!detail) {
    return (
      <section className="page">
        <p className="muted">Loading...</p>
      </section>
    );
  }
  const c = detail.conversation;
  return (
    <section className="page wide">
      <p>
        <a href="#/review">Review</a>
      </p>
      <div className="page-head">
        <div className="row">
          <h1>{c.customer_name ?? "Guest"}</h1>
          <OutcomePill outcome={c.outcome} />
          {c.escalated && c.outcome !== "escalated" && <span className="tag">handoff</span>}
        </div>
      </div>
      <dl className="stats">
        <div>
          <dt>Turns</dt>
          <dd>{c.turn_count}</dd>
        </div>
        <div>
          <dt>Tool calls</dt>
          <dd>{c.tool_call_count}</dd>
        </div>
        <div>
          <dt>Total cost</dt>
          <dd>{money(c.total_cost_usd)}</dd>
        </div>
        <div>
          <dt>Latency p50 / max</dt>
          <dd>
            {ms(c.latency_p50_ms)} / {ms(c.latency_max_ms)}
          </dd>
        </div>
        <div>
          <dt>Sources</dt>
          <dd>
            <ArticleIds ids={c.source_article_ids} empty="none" />
          </dd>
        </div>
        <div>
          <dt>Started</dt>
          <dd>{when(c.created_at)}</dd>
        </div>
      </dl>
      {c.trace_url && (
        <p>
          <a href={c.trace_url} target="_blank" rel="noreferrer">
            Open the trace
          </a>
        </p>
      )}
      {detail.escalations.map((e) => (
        <aside className="summary-box" key={e.id}>
          <p className="meta">
            <span className={`tag prio-${e.priority}`}>{e.priority} priority</span>
            <span>handoff: {words(e.reason)}</span>
            <span>{e.status}</span>
            {e.claimed_by && <span>by {e.claimed_by}</span>}
          </p>
          <p>{e.summary}</p>
        </aside>
      ))}

      <h2 className="section-title">Turn timeline</h2>
      {detail.turns.length === 0 && <p className="empty-state">The assistant has not answered yet.</p>}
      <ol className="timeline">
        {detail.turns.map((t) => (
          <TurnCard key={t.turn_id} turn={t} />
        ))}
      </ol>

      <h2 className="section-title">Full thread</h2>
      <div className="log static">
        {detail.messages.map((m) => (
          <MessageBubble key={m.id} bubble={fromStored(m)} viewer={{ kind: "agent" }} />
        ))}
      </div>
    </section>
  );
}

function TurnCard({ turn: t }: { turn: TurnView }) {
  return (
    <li className="turn">
      <div className="turn-head">
        <strong>Turn {t.index + 1}</strong>
        {t.intent && <span className="tag">{words(t.intent)}</span>}
        <span className="muted">{ms(t.latency_ms)}</span>
        <span className="muted">{money(t.cost_usd)}</span>
        {t.trace_url && (
          <a href={t.trace_url} target="_blank" rel="noreferrer">
            Trace
          </a>
        )}
      </div>
      <p className="turn-line">
        <span className="who">Customer</span> {t.customer_message}
      </p>

      {t.tool_calls.map((call) => (
        <details className="tool" key={call.tool_use_id}>
          <summary>
            <code>{call.name}</code>
            <span className={`pill call-${call.status}`}>{words(call.status)}</span>
            <span className="muted">
              {ms(call.latency_ms)}
              {call.attempts > 1 ? `, ${call.attempts} attempts` : ""}
            </span>
          </summary>
          <p className="who">Arguments</p>
          <pre>{JSON.stringify(call.arguments, null, 2)}</pre>
          <p className="who">Result</p>
          <pre>{JSON.stringify(call.result, null, 2)}</pre>
        </details>
      ))}

      {t.retrievals.map((r) => (
        <div className="retrieval" key={r.tool_use_id}>
          <p>
            <span className="who">Retrieval</span> &ldquo;{r.query}&rdquo;{" "}
            {!r.relevant && <span className="pill call-denied">no relevant article</span>}
          </p>
          <ol>
            {r.results.map((hit) => (
              <li key={`${hit.article_id}-${hit.rank}`}>
                <a href={`#/help/${hit.article_id}`} target="_blank" rel="noreferrer">
                  {hit.article_id}
                </a>{" "}
                {hit.title} <span className="muted">rank {hit.rank}, score {hit.score.toFixed(3)}</span>
              </li>
            ))}
          </ol>
        </div>
      ))}

      {t.guard_violations.length > 0 && (
        <p className="violation" role="note">
          Guard violations: {t.guard_violations.join("; ")}
        </p>
      )}
      {t.error && <p className="error">Error: {t.error}</p>}

      <p className="turn-line">
        <span className="who">Assistant</span> {t.assistant_reply}
      </p>
      {t.citations.length > 0 && (
        <p className="muted small">Citations: {t.citations.map((c) => c.article_id).join(", ")}</p>
      )}
      {Object.keys(t.usage_by_model).length > 0 && (
        <div className="table-wrap usage-wrap">
          <table className="usage">
          <thead>
            <tr>
              <th>Model</th>
              <th className="num">Input</th>
              <th className="num">Output</th>
              <th className="num">Cache read</th>
              <th className="num">Cache write</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(t.usage_by_model).map(([model, u]) => (
              <tr key={model}>
                <td>{model}</td>
                <td className="num">{u.input_tokens}</td>
                <td className="num">{u.output_tokens}</td>
                <td className="num">{u.cache_read_input_tokens}</td>
                <td className="num">{u.cache_creation_input_tokens}</td>
              </tr>
            ))}
          </tbody>
          </table>
        </div>
      )}
    </li>
  );
}

/** Article ids joined with commas; each id stays on one line (never "KB-" / "007"). */
function ArticleIds({ ids, empty }: { ids: string[]; empty: string }) {
  if (ids.length === 0) return <>{empty}</>;
  return (
    <>
      {ids.map((id, i) => (
        <span key={id}>
          {i > 0 && ", "}
          <span className="article-id">{id}</span>
        </span>
      ))}
    </>
  );
}
