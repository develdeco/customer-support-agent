import type { ReactNode } from "react";
import type { Bubble } from "../bubble.ts";

/** Turns "[KB-007]" markers into links that open the cited article. */
function withCitationLinks(text: string): ReactNode[] {
  return text.split(/(\[KB-\d{3}\])/g).map((part, i) => {
    const match = /^\[(KB-\d{3})\]$/.exec(part);
    if (!match) return part;
    return (
      <a key={i} className="cite" href={`#/help/${match[1]}`} target="_blank" rel="noreferrer">
        {match[1]}
      </a>
    );
  });
}

/** Who is reading the thread. A customer sees their own messages as "You". A support agent
 * sees the customer as "Customer" and only their own replies as "You". */
export type Viewer = { kind: "customer" } | { kind: "agent"; name?: string };

function labelFor(bubble: Bubble, viewer: Viewer): { who: string; mine: boolean } {
  if (bubble.role === "assistant") return { who: "Quillmoor assistant", mine: false };
  if (viewer.kind === "customer") {
    if (bubble.role === "customer") return { who: "You", mine: true };
    return { who: `${bubble.author ?? "Support"} (human)`, mine: false };
  }
  if (bubble.role === "customer") return { who: "Customer", mine: false };
  if (viewer.name !== undefined && bubble.author === viewer.name) return { who: "You", mine: true };
  return { who: `${bubble.author ?? "Support"} (human agent)`, mine: false };
}

export function MessageBubble({
  bubble,
  viewer = { kind: "customer" },
}: {
  bubble: Bubble;
  viewer?: Viewer;
}) {
  if (bubble.role === "system") return <p className="system-note">{bubble.text}</p>;
  const { who, mine } = labelFor(bubble, viewer);
  return (
    <div
      className={`bubble ${bubble.role}${mine ? " mine" : ""}${bubble.streaming ? " streaming" : ""}`}
    >
      <span className="who">{who}</span>
      <p>{withCitationLinks(bubble.text)}</p>
      {bubble.citations.length > 0 && (
        <ul className="sources" aria-label="Sources">
          {bubble.citations.map((c) => (
            <li key={c.article_id}>
              <a href={`#/help/${c.article_id}`} target="_blank" rel="noreferrer">
                {c.title && c.title !== c.article_id ? c.title : c.article_id}
              </a>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
