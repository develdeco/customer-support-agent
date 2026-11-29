import { useEffect, useState } from "react";
import Article from "./screens/Article.tsx";
import Chat from "./screens/Chat.tsx";
import { InboxDetailPage, InboxPage } from "./screens/Inbox.tsx";
import { ReviewDetailPage, ReviewPage } from "./screens/Review.tsx";

function useHash(): string {
  const [hash, setHash] = useState(() => window.location.hash.slice(1) || "/");
  useEffect(() => {
    const onChange = () => setHash(window.location.hash.slice(1) || "/");
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);
  return hash;
}

function Route({ path }: { path: string }) {
  const parts = path.split("/").filter(Boolean);
  if (parts[0] === "help" && parts[1]) return <Article id={parts[1]} />;
  if (parts[0] === "inbox") return parts[1] ? <InboxDetailPage id={parts[1]} /> : <InboxPage />;
  if (parts[0] === "review") return parts[1] ? <ReviewDetailPage id={parts[1]} /> : <ReviewPage />;
  return <Chat />;
}

function useLlmMode(): string | null {
  const [mode, setMode] = useState<string | null>(null);
  useEffect(() => {
    fetch("/api/health")
      .then((r) => (r.ok ? r.json() : null))
      .then((body: { llm?: string } | null) => setMode(body?.llm ?? null))
      .catch(() => setMode(null));
  }, []);
  return mode;
}

export default function App() {
  const path = useHash();
  const llm = useLlmMode();
  const area = path.split("/")[1] || "chat";
  const links = [
    { href: "#/", label: "Customer chat", on: area === "chat" || area === "" },
    { href: "#/inbox", label: "Handoff inbox", on: area === "inbox" },
    { href: "#/review", label: "Conversation review", on: area === "review" },
  ];
  return (
    <>
      <a className="skip" href="#main">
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
      {llm === "demo" && (
        <p className="demo-banner" role="status">
          Demo mode: replies come from a rule-based stand-in, not the AI agent. Tools, guardrails,
          retrieval, handoff and review are the real code. Set ANTHROPIC_API_KEY and
          LLM_PROVIDER=anthropic to run the real agent.
        </p>
      )}
      <main id="main">
        <Route path={path} />
      </main>
    </>
  );
}
