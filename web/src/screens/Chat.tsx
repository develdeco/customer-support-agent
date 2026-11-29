import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { fromStored } from "../bubble.ts";
import { MessageBubble } from "../components/MessageBubble.tsx";
import type { Bubble } from "../bubble.ts";
import {
  api,
  ApiError,
  demoLogin,
  loadSession,
  onUnauthorized,
  saveSession,
  streamMessage,
} from "../api/client.ts";
import type { Session } from "../api/client.ts";
import type {
  AgentEvent,
  ConversationView,
  DemoCustomer,
  MessagesView,
  PendingActionView,
} from "../api/types.ts";

const CONVERSATION_KEY = "quillmoor.conversation";
const POLL_MS = 2500;

const TOOL_LABELS: Record<string, string> = {
  search_help_center: "Searching the help center...",
  verify_customer: "Verifying your details...",
  get_order: "Checking your order...",
  list_customer_orders: "Looking up your orders...",
  check_refund_eligibility: "Checking refund eligibility...",
  issue_refund: "Preparing your refund...",
  cancel_order: "Preparing the cancellation...",
  update_shipping_address: "Preparing the address change...",
  escalate_to_human: "Connecting you with our team...",
};

function storedConversation(): string | null {
  try {
    return localStorage.getItem(CONVERSATION_KEY);
  } catch {
    return null;
  }
}

function rememberConversation(id: string | null): void {
  try {
    if (id) localStorage.setItem(CONVERSATION_KEY, id);
    else localStorage.removeItem(CONVERSATION_KEY);
  } catch {
    // ignore
  }
}

export default function Chat() {
  const [session, setSession] = useState<Session | null>(() => loadSession("customer"));
  const [guest, setGuest] = useState(false);
  const [conversationId, setConversationId] = useState<string | null>(storedConversation);
  const [instance, setInstance] = useState(0);

  // A rejected token (for example after the demo secret changed) signs the customer out.
  useEffect(() => {
    if (!session) return;
    return onUnauthorized(session.token, () => {
      rememberConversation(null);
      setConversationId(null);
      setInstance((n) => n + 1);
      saveSession("customer", null);
      setSession(null);
    });
  }, [session]);

  if (!session && !guest && !conversationId) {
    return (
      <Welcome
        onSession={(s) => {
          saveSession("customer", s);
          setSession(s);
        }}
        onGuest={() => setGuest(true)}
      />
    );
  }
  return (
    <Conversation
      key={instance}
      session={session}
      conversationId={conversationId}
      onConversation={(id) => {
        rememberConversation(id);
        setConversationId(id);
      }}
      onLeave={() => {
        rememberConversation(null);
        setConversationId(null);
        setInstance((n) => n + 1);
        setGuest(false);
        saveSession("customer", null);
        setSession(null);
      }}
      onRestart={() => {
        rememberConversation(null);
        setConversationId(null);
        setInstance((n) => n + 1);
      }}
    />
  );
}

function Welcome(props: { onSession: (s: Session) => void; onGuest: () => void }) {
  const [customers, setCustomers] = useState<DemoCustomer[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api<DemoCustomer[]>("/auth/demo-customers")
      .then(setCustomers)
      .catch((e: Error) => setError(e.message));
  }, []);

  async function pick(customer: DemoCustomer) {
    try {
      props.onSession(await demoLogin({ role: "customer", customer_id: customer.id }));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  return (
    <section className="page narrow">
      <h1>How can we help?</h1>
      <p className="lede">
        Chat with the Quillmoor support assistant. Sign in as a demo customer to ask about your
        orders, or continue as a guest and verify with your email and an order number.
      </p>
      <button className="btn primary" onClick={props.onGuest}>
        Continue as guest
      </button>
      <h2 className="section-title">Or sign in as a demo customer</h2>
      {error && <p className="error" role="alert">Could not load demo customers: {error}</p>}
      {!customers && !error && <p className="muted">Loading customers...</p>}
      <ul className="picker">
        {customers?.map((c) => (
          <li key={c.id}>
            <button className="picker-item" onClick={() => void pick(c)}>
              <span className="picker-name">{c.name}</span>
              <span className="picker-meta">{c.email}</span>
              <span className="picker-desc">{c.description ?? c.scenario}</span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Conversation(props: {
  session: Session | null;
  conversationId: string | null;
  onConversation: (id: string) => void;
  onLeave: () => void;
  onRestart: () => void;
}) {
  const { session, conversationId } = props;
  const token = session?.token;
  const [bubbles, setBubbles] = useState<Bubble[]>([]);
  const [view, setView] = useState<ConversationView | null>(null);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [tool, setTool] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [ending, setEnding] = useState(false);
  const [ended, setEnded] = useState(false);
  const lastId = useRef(0);
  const log = useRef<HTMLDivElement>(null);
  const idRef = useRef(conversationId);
  const restart = useRef(props.onRestart);
  useEffect(() => {
    restart.current = props.onRestart;
  });

  const sync = useCallback(
    async (id: string, full: boolean) => {
      const data = await api<MessagesView>(
        `/conversations/${id}/messages${full ? "" : `?after_id=${lastId.current}`}`,
        { token },
      );
      setView(data.conversation);
      if (data.messages.length > 0) {
        lastId.current = data.messages[data.messages.length - 1].id;
        const fresh = data.messages.map(fromStored);
        setBubbles((prev) => (full ? fresh : [...prev.filter((b) => !b.streaming), ...fresh]));
      } else if (full) {
        setBubbles([]);
      }
    },
    [token],
  );

  // Load an existing conversation (page reload).
  useEffect(() => {
    if (!conversationId) return;
    sync(conversationId, true).catch((e: unknown) => {
      if (e instanceof ApiError && (e.status === 403 || e.status === 404)) restart.current();
      else setError((e as Error).message);
    });
  }, [conversationId, sync]);

  // Poll for human replies while a person is (or will be) on the other side.
  const waiting = view?.status === "awaiting_human" || view?.status === "human_active";
  useEffect(() => {
    if (!waiting || !conversationId) return;
    const timer = setInterval(() => {
      sync(conversationId, false).catch(() => undefined);
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [waiting, conversationId, sync]);

  useEffect(() => {
    log.current?.scrollTo({ top: log.current.scrollHeight });
  }, [bubbles, tool, view?.pending_actions.length]);

  async function ensureConversation(): Promise<string> {
    if (idRef.current) return idRef.current;
    const created = await api<ConversationView>("/conversations", { method: "POST", token });
    idRef.current = created.id;
    setView(created);
    return created.id;
  }

  async function send(text: string, extra: { confirm_action_id?: string; decline_action_id?: string } = {}) {
    if (busy || !text.trim()) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    setDraft("");
    const streamKey = `stream-${Date.now()}`;
    setBubbles((prev) => [
      ...prev,
      { key: `local-${Date.now()}`, role: "customer", text, citations: [], author: null },
    ]);
    let id: string;
    try {
      id = await ensureConversation();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
      return;
    }
    const onEvent = (event: AgentEvent) => {
      switch (event.type) {
        case "text_delta":
          setBubbles((prev) => {
            const rest = prev.filter((b) => b.key !== streamKey);
            const current = prev.find((b) => b.key === streamKey);
            return [
              ...rest,
              {
                key: streamKey,
                role: "assistant",
                text: (current?.text ?? "") + event.text,
                citations: [],
                author: null,
                streaming: true,
              },
            ];
          });
          break;
        case "tool_started":
          setTool(TOOL_LABELS[event.name] ?? "Working on it...");
          break;
        case "tool_finished":
          setTool(null);
          break;
        case "escalated":
          setNotice("You are being transferred to a human agent. Stay on this page - their reply will appear here.");
          break;
        case "forwarded":
          setNotice("Your message was sent to the support team.");
          break;
        case "done":
          setBubbles((prev) =>
            prev.map((b) =>
              b.key === streamKey
                ? { ...b, text: event.text, citations: event.citations, streaming: false }
                : b,
            ),
          );
          break;
        case "error":
          setError(event.message);
          break;
        default:
          break;
      }
    };
    try {
      await streamMessage(id, { text, ...extra }, token, onEvent);
      if (!conversationId) props.onConversation(id);
    } catch (e) {
      setError(
        e instanceof ApiError && e.status === 409
          ? "A reply is already in progress, or this chat has ended."
          : `Message not sent: ${(e as Error).message}`,
      );
    } finally {
      setTool(null);
      setBusy(false);
      try {
        await sync(id, true);
      } catch {
        // keep what streamed
      }
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void send(draft);
  }

  async function endChat(solved: boolean) {
    if (!idRef.current) return;
    try {
      await api(`/conversations/${idRef.current}/end`, { body: { solved }, token });
      await sync(idRef.current, true);
      setEnded(true);
      setEnding(false);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const closed = view?.status === "closed";
  const pending: PendingActionView | undefined = view?.pending_actions[0];
  const canType = !closed && !busy;

  return (
    <section className="page chat">
      <header className="chat-head">
        <div>
          <h1>Quillmoor support</h1>
          <p className="muted">
            {session ? `Signed in as ${session.name}` : "Guest - the assistant will ask you to verify"}
          </p>
        </div>
        <div className="row">
          {view && <StatusPill status={view.status} />}
          <button className="btn quiet" onClick={props.onLeave}>
            {session ? "Sign out" : "Back"}
          </button>
        </div>
      </header>

      <div className="log" ref={log} role="log" aria-live="polite" aria-label="Conversation">
        {bubbles.length === 0 && (
          <p className="muted empty">
            Ask about shipping, returns, refunds, warranty - or about an order.
          </p>
        )}
        {bubbles.map((b) => (
          <MessageBubble key={b.key} bubble={b} />
        ))}
        {tool && (
          <div className="activity" role="status">
            <span className="dots" aria-hidden="true" />
            {tool}
          </div>
        )}
        {pending && !busy && !closed && (
          <div className="action-card" role="group" aria-label="Action waiting for your confirmation">
            <p className="action-title">Please confirm</p>
            <p>{pending.summary}</p>
            <div className="row">
              <button
                className="btn primary"
                onClick={() => void send("Yes, go ahead", { confirm_action_id: pending.action_id })}
              >
                Yes, go ahead
              </button>
              <button
                className="btn"
                onClick={() => void send("No, don't do that", { decline_action_id: pending.action_id })}
              >
                No, don't
              </button>
            </div>
          </div>
        )}
        {waiting && (
          <div className="handoff" role="status">
            {view?.status === "human_active"
              ? "A human agent is in this conversation."
              : "Waiting for a human agent. You can keep typing - they will see everything."}
          </div>
        )}
        {notice && !waiting && !closed && <div className="handoff">{notice}</div>}
        {closed && (
          <div className="handoff">
            This chat has ended. {ended ? "Thanks for the feedback." : ""}{" "}
            <button className="link" onClick={props.onRestart}>
              Start a new chat
            </button>
          </div>
        )}
      </div>

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}

      {ending && !closed ? (
        <div className="feedback" role="group" aria-label="Chat feedback">
          <p>Did this solve your problem?</p>
          <div className="row">
            <button className="btn primary" onClick={() => void endChat(true)}>
              Yes
            </button>
            <button className="btn" onClick={() => void endChat(false)}>
              No
            </button>
            <button className="btn quiet" onClick={() => setEnding(false)}>
              Keep chatting
            </button>
          </div>
        </div>
      ) : (
        <form className="composer" onSubmit={onSubmit}>
          <label className="sr-only" htmlFor="draft">
            Your message
          </label>
          <textarea
            id="draft"
            rows={1}
            value={draft}
            disabled={closed}
            placeholder={closed ? "This chat has ended" : "Type your message"}
            maxLength={4000}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void send(draft);
              }
            }}
          />
          <button className="btn primary" type="submit" disabled={!canType || !draft.trim()}>
            Send
          </button>
          {!closed && view && bubbles.length > 0 && (
            <button className="btn quiet" type="button" onClick={() => setEnding(true)}>
              End chat
            </button>
          )}
        </form>
      )}
    </section>
  );
}

function StatusPill({ status }: { status: ConversationView["status"] }) {
  const label: Record<string, string> = {
    active: "Assistant",
    awaiting_human: "Waiting for a human",
    human_active: "With a human agent",
    closed: "Ended",
  };
  return <span className={`pill status-${status}`}>{label[status]}</span>;
}
