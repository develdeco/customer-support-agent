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

export function MessageBubble({ bubble }: { bubble: Bubble }) {
  if (bubble.role === "system") return <p className="system-note">{bubble.text}</p>;
  const mine = bubble.role === "customer";
  return (
    <div className={`bubble ${bubble.role}${bubble.streaming ? " streaming" : ""}`}>
      <span className="who">
        {mine ? "You" : bubble.role === "human_agent" ? `${bubble.author ?? "Support"} (human)` : "Quillmoor assistant"}
      </span>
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
