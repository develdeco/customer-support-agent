import { useEffect, useRef, useState } from "react";
import type { MouseEvent } from "react";
import { api } from "./api/client.ts";
import type { Health } from "./api/types.ts";
import Article from "./screens/Article.tsx";
import Chat from "./screens/Chat.tsx";
import { InboxDetailPage, InboxPage } from "./screens/Inbox.tsx";
import { ReviewDetailPage, ReviewPage } from "./screens/Review.tsx";

const readHash = () => window.location.hash.slice(1) || "/";

/** The current route plus the one the reader came from (null on a fresh load). */
function useHash(): { path: string; previous: string | null } {
  const [state, setState] = useState<{ path: string; previous: string | null }>(() => ({
    path: readHash(),
    previous: null,
  }));
  useEffect(() => {
    const onChange = () =>
      setState((s) => {
        const path = readHash();
        return path === s.path ? s : { path, previous: s.path };
      });
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return state;
}

function Route({ path, previous }: { path: string; previous: string | null }) {
  const parts = path.split("/").filter(Boolean);
  if (parts[0] === "help" && parts[1]) {
    const back = previous && !previous.startsWith("/help") ? previous : "/";
    return <Article id={parts[1]} back={back} />;
  }
  if (parts[0] === "inbox") return parts[1] ? <InboxDetailPage id={parts[1]} /> : <InboxPage />;
  if (parts[0] === "review") return parts[1] ? <ReviewDetailPage id={parts[1]} /> : <ReviewPage />;
  return <Chat />;
}

function useHealth(): Health | null {
  const [health, setHealth] = useState<Health | null>(null);
  useEffect(() => {
    api<Health>("/health")
      .then(setHealth)
      .catch(() => setHealth(null));
  }, []);
  return health;
}

export default function App() {
  const { path, previous } = useHash();
  const health = useHealth();
  const main = useRef<HTMLElement>(null);
  const area = path.split("/")[1] || "chat";
  const links = [
    { href: "#/", label: "Customer chat", on: area === "chat" || area === "" },
    { href: "#/inbox", label: "Handoff inbox", on: area === "inbox" },
    { href: "#/review", label: "Conversation review", on: area === "review" },
  ];

  // "#main" would be read as a route by the hash router, so move focus instead.
  function skipToContent(e: MouseEvent) {
    e.preventDefault();
    main.current?.focus();
  }

  return (
    <div className="shell">
      <a className="skip" href="#main" onClick={skipToContent}>
        Skip to content
      </a>
      <header className="topbar">
        <a className="brand" href="#/">
          Quillmoor
        </a>
        <nav aria-label="Main">
          {links.map((l) => (
            <a key={l.href} href={l.href} aria-current={l.on ? "page" : undefined}>
              {l.label}
            </a>
          ))}
        </nav>
      </header>
      {health?.llm === "demo" && (
        <p className="demo-banner" role="status">
          Demo mode: replies come from a rule-based stand-in, not the AI agent.
          <span className="banner-detail">
            {" "}
            Tools, guardrails, retrieval, handoff and review are the real code. Set
            ANTHROPIC_API_KEY and LLM_PROVIDER=anthropic to run the real agent.
          </span>
        </p>
      )}
      <main id="main" ref={main} tabIndex={-1}>
        <Route path={path} previous={previous} />
      </main>
    </div>
  );
}
