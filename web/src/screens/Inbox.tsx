import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api/client.ts";
import type { Session } from "../api/client.ts";
import type { InboxDetail, InboxItem } from "../api/types.ts";
import { waiting, words, when } from "../format.ts";
import AgentGate from "./AgentGate.tsx";
import { fromStored } from "../bubble.ts";
import { MessageBubble } from "../components/MessageBubble.tsx";

export function InboxPage() {
  return (
    <AgentGate title="Handoff inbox">
      {(session, signOut) => <InboxList session={session} signOut={signOut} />}
    </AgentGate>
  );
}

function AgentBar(props: { session: Session; signOut: () => void }) {
  return (
    <div className="row agent-bar">
      <span className="muted">Signed in as {props.session.name}</span>
      <button className="btn quiet" onClick={props.signOut}>
        Sign out
      </button>
    </div>
  );
}

function InboxList({ session, signOut }: { session: Session; signOut: () => void }) {
  const [items, setItems] = useState<InboxItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api<InboxItem[]>("/inbox", { token: session.token })
      .then((data) => {
        setItems(data);
        setError(null);
      })
      .catch((e: Error) => setError(e.message));
  }, [session.token]);

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);

  return (
    <section className="page">
      <div className="page-head">
        <h1>Handoff inbox</h1>
        <AgentBar session={session} signOut={signOut} />
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {items && items.length === 0 && (
        <p className="empty-state">
          Nothing is waiting. Conversations the assistant hands off will show up here.
        </p>
      )}
      <ul className="cards">
        {items?.map((item) => (
          <li key={item.conversation_id}>
            <a className={`card priority-${item.priority}`} href={`#/inbox/${item.conversation_id}`}>
              <div className="card-top">
                <strong>{item.customer_name ?? "Guest customer"}</strong>
                <span className={`pill status-${item.status}`}>
                  {item.status === "human_active"
                    ? item.claimed_by_me
                      ? "Claimed by you"
                      : `Claimed by ${item.claimed_by}`
                    : "Unclaimed"}
                </span>
              </div>
              <p className="card-summary">{item.summary}</p>
              <p className="meta">
                <span className={`tag prio-${item.priority}`}>{item.priority} priority</span>
                <span>{words(item.reason)}</span>
                <span>waiting {waiting(item.waiting_seconds)}</span>
                <span>{item.message_count} messages</span>
              </p>
            </a>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function InboxDetailPage({ id }: { id: string }) {
  return (
    <AgentGate title="Handoff inbox">
      {(session, signOut) => <Thread id={id} session={session} signOut={signOut} />}
    </AgentGate>
  );
}

function Thread(props: { id: string; session: Session; signOut: () => void }) {
  const { id, session } = props;
  const [detail, setDetail] = useState<InboxDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [missing, setMissing] = useState(false);
  const log = useRef<HTMLDivElement>(null);

  const load = useCallback(() => {
    api<InboxDetail>(`/inbox/${id}`, { token: session.token })
      .then(setDetail)
      .catch((e: unknown) => {
        if (e instanceof ApiError && e.status === 404) setMissing(true);
        else setError((e as Error).message);
      });
  }, [id, session.token]);

  useEffect(() => {
    load();
    const timer = setInterval(load, 3000);
    return () => clearInterval(timer);
  }, [load]);

  const count = detail?.messages.length ?? 0;
  useEffect(() => {
    log.current?.scrollTo({ top: log.current.scrollHeight });
  }, [count]);

  async function act(path: string, body?: unknown) {
    setError(null);
    try {
      await api(`/inbox/${id}/${path}`, { method: "POST", body, token: session.token });
      load();
    } catch (e) {
      setError((e as Error).message);
      load();
    }
  }

  async function reply(e: { preventDefault: () => void }) {
    e.preventDefault();
    if (!text.trim() || !canReply) return;
    const message = text;
    setText("");
    await act("reply", { text: message });
  }

  if (missing) {
    return (
      <section className="page narrow">
        <p className="empty-state">This conversation is not in the inbox (it may be resolved).</p>
        <a href="#/inbox">Back to the inbox</a>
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
  const { item } = detail;
  const closed =
    item.status === "closed" ||
    detail.status === "closed" ||
    item.escalation_status === "resolved" ||
    detail.escalation_status === "resolved";
  // "closed" escalation = the customer ended the chat before a human resolved it.
  const endedByCustomer =
    item.escalation_status === "closed" || detail.escalation_status === "closed";
  const closedLabel = endedByCustomer ? "Ended by the customer" : "Resolved and closed";
  // Authorized by agent id on the backend; fall back to the name for older backends.
  const mine = item.claimed_by_me ?? item.claimed_by === props.session.name;
  const claimedByOther = item.status === "human_active" && !mine;
  const canReply = !closed && item.status === "human_active" && mine;

  return (
    <section className="page thread-page">
      <p>
        <a href="#/inbox">Inbox</a>
      </p>
      <div className="page-head">
        <h1>{item.customer_name ?? "Guest customer"}</h1>
        <AgentBar session={session} signOut={props.signOut} />
      </div>
      <aside className="summary-box">
        <p className="meta">
          <span className={`tag prio-${item.priority}`}>{item.priority} priority</span>
          <span>{words(item.reason)}</span>
          <span>escalated {when(item.escalated_at)}</span>
          {item.customer_email && <span>{item.customer_email}</span>}
        </p>
        <p>{item.summary}</p>
        <div className="row">
          {closed && (
            <span className="pill status-closed" role="status">
              {closedLabel}
            </span>
          )}
          {!closed && item.status === "awaiting_human" && (
            <button className="btn primary" onClick={() => void act("claim")}>
              Claim conversation
            </button>
          )}
          {!closed && item.status === "human_active" && (
            <span className="pill status-human_active">
              Claimed by {mine ? "you" : item.claimed_by}
            </span>
          )}
          {!closed && !claimedByOther && (
            <button className="btn" onClick={() => void act("resolve")}>
              Resolve and close
            </button>
          )}
        </div>
      </aside>

      <div className="log" ref={log} role="log" aria-label="Conversation thread">
        {detail.messages.map((m) => (
          <MessageBubble
            key={m.id}
            bubble={fromStored(m)}
            viewer={{ kind: "agent", name: session.name }}
          />
        ))}
      </div>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {closed ? (
        <p className="closed-notice" role="status">
          {closedLabel}. This conversation is read-only.{" "}
          <a href="#/inbox">Back to the inbox</a>
        </p>
      ) : (
        <form className="composer" onSubmit={(e) => void reply(e)}>
          <label className="sr-only" htmlFor="reply">
            Reply to the customer
          </label>
          <textarea
            id="reply"
            rows={2}
            value={text}
            disabled={!canReply}
            placeholder={
              canReply
                ? "Write a reply to the customer"
                : claimedByOther
                  ? `Claimed by ${item.claimed_by}`
                  : "Claim the conversation to reply"
            }
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void reply(e);
              }
            }}
          />
          <button className="btn primary" type="submit" disabled={!text.trim() || !canReply}>
            Send reply
          </button>
        </form>
      )}
    </section>
  );
}
