import type { AgentEvent, LoginResult } from "./types.ts";

export interface Session {
  token: string;
  name: string;
  customerId: number | null;
  agentId?: string | null;
}

const KEYS = { customer: "quillmoor.customer", agent: "quillmoor.agent" } as const;
export type SessionKind = keyof typeof KEYS;

export function loadSession(kind: SessionKind): Session | null {
  try {
    const raw = localStorage.getItem(KEYS[kind]);
    return raw ? (JSON.parse(raw) as Session) : null;
  } catch {
    return null;
  }
}

export function saveSession(kind: SessionKind, session: Session | null): void {
  try {
    if (session) localStorage.setItem(KEYS[kind], JSON.stringify(session));
    else localStorage.removeItem(KEYS[kind]);
  } catch {
    // Storage can be blocked; the session then lasts until reload.
  }
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

function headers(token?: string, json = false): HeadersInit {
  const h: Record<string, string> = {};
  if (token) h.Authorization = `Bearer ${token}`;
  if (json) h["Content-Type"] = "application/json";
  return h;
}

/** Fired when the server rejects a token (expired demo secret, reseeded database...). Screens
 * holding that token sign out so the user is not stuck behind an "invalid token" error. */
export const UNAUTHORIZED_EVENT = "quillmoor:unauthorized";

function reportUnauthorized(res: Response, token: string | undefined): void {
  if (res.status === 401 && token) {
    window.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT, { detail: token }));
  }
}

/** Subscribe to rejected-token events for one token; returns the unsubscribe function. */
export function onUnauthorized(token: string, signOut: () => void): () => void {
  const handler = (e: Event) => {
    if ((e as CustomEvent<string>).detail === token) signOut();
  };
  window.addEventListener(UNAUTHORIZED_EVENT, handler);
  return () => window.removeEventListener(UNAUTHORIZED_EVENT, handler);
}

async function failure(res: Response): Promise<ApiError> {
  let detail = res.statusText;
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === "string") detail = body.detail;
  } catch {
    // keep status text
  }
  return new ApiError(res.status, detail);
}

export async function api<T>(
  path: string,
  options: { method?: string; body?: unknown; token?: string } = {},
): Promise<T> {
  const res = await fetch(`/api${path}`, {
    method: options.method ?? (options.body === undefined ? "GET" : "POST"),
    headers: headers(options.token, options.body !== undefined),
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  });
  reportUnauthorized(res, options.token);
  if (!res.ok) throw await failure(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export async function demoLogin(body: {
  role: "customer" | "agent";
  customer_id?: number;
  name?: string;
}): Promise<Session> {
  const result = await api<LoginResult>("/auth/demo-login", { body });
  return {
    token: result.token,
    name: result.principal.name,
    customerId: result.principal.customer_id,
    agentId: result.principal.agent_id ?? null,
  };
}

/** POST a chat message and parse the SSE frames ("event:" / "data:") as they arrive. */
export async function streamMessage(
  conversationId: string,
  payload: { text: string; confirm_action_id?: string; decline_action_id?: string },
  token: string | undefined,
  onEvent: (event: AgentEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(`/api/conversations/${conversationId}/messages`, {
    method: "POST",
    headers: { ...headers(token, true), Accept: "text/event-stream" },
    body: JSON.stringify(payload),
    signal,
  });
  reportUnauthorized(res, token);
  if (!res.ok || !res.body) throw await failure(res);
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let boundary = buffer.search(/\r?\n\r?\n/);
    while (boundary !== -1) {
      const frame = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary).replace(/^\r?\n\r?\n/, "");
      const event = parseFrame(frame);
      if (event) onEvent(event);
      boundary = buffer.search(/\r?\n\r?\n/);
    }
  }
}

function parseFrame(frame: string): AgentEvent | null {
  let name = "message";
  const data: string[] = [];
  for (const line of frame.split(/\r?\n/)) {
    if (line.startsWith(":")) continue; // keepalive comment
    if (line.startsWith("event:")) name = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  if (data.length === 0) return null;
  try {
    return { type: name, ...(JSON.parse(data.join("\n")) as object) } as AgentEvent;
  } catch {
    return null;
  }
}
