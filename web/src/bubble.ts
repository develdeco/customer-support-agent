import type { Citation, StoredMessage } from "./api/types.ts";

export interface Bubble {
  key: string;
  role: StoredMessage["role"];
  text: string;
  citations: Citation[];
  author: string | null;
  streaming?: boolean;
}

export function fromStored(m: StoredMessage): Bubble {
  return { key: `m${m.id}`, role: m.role, text: m.text, citations: m.citations, author: m.author };
}

