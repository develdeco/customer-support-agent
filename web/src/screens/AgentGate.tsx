import { useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { demoLogin, loadSession, onUnauthorized, saveSession } from "../api/client.ts";
import type { Session } from "../api/client.ts";

/** Renders its children only for a signed-in support agent (demo login). */
export default function AgentGate(props: {
  title: string;
  children: (session: Session, signOut: () => void) => ReactNode;
}) {
  const [session, setSession] = useState<Session | null>(() => loadSession("agent"));
  const [name, setName] = useState("Alex Agent");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!session) return;
    return onUnauthorized(session.token, () => {
      saveSession("agent", null);
      setSession(null);
      setError("Your session expired. Please sign in again.");
    });
  }, [session]);

  async function signIn(e: FormEvent) {
    e.preventDefault();
    try {
      const s = await demoLogin({ role: "agent", name: name.trim() || "Support Agent" });
      saveSession("agent", s);
      setSession(s);
    } catch (err) {
      setError((err as Error).message);
    }
  }

  if (session) {
    return props.children(session, () => {
      saveSession("agent", null);
      setSession(null);
    });
  }
  return (
    <section className="page narrow">
      <h1>{props.title}</h1>
      <p className="lede">
        This area is for the Quillmoor support team. Sign in with the demo agent login.
      </p>
      <form className="stack" onSubmit={(e) => void signIn(e)}>
        <label htmlFor="agent-name">Agent name</label>
        <input
          id="agent-name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          maxLength={60}
        />
        <button className="btn primary" type="submit">
          Sign in as agent
        </button>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
      </form>
    </section>
  );
}
