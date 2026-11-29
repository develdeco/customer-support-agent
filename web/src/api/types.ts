// Hand-written mirrors of the Pydantic models in src/support_agent (contracts and api routes).
// Decimals arrive as strings, datetimes as ISO strings.

export type ConversationStatus = "active" | "awaiting_human" | "human_active" | "closed";
export type Outcome = "open" | "resolved" | "escalated" | "abandoned";
export type Role = "customer" | "assistant" | "human_agent" | "system";
export type ToolStatus =
  | "ok"
  | "needs_confirmation"
  | "denied"
  | "requires_human"
  | "not_found"
  | "invalid_input"
  | "error";

export interface Citation {
  article_id: string;
  title: string;
  slug: string;
}

export interface Principal {
  role: "customer" | "agent";
  customer_id: number | null;
  name: string;
  /** Random id issued at agent demo login; absent for customers and older backends. */
  agent_id?: string | null;
}

export interface LoginResult {
  token: string;
  principal: Principal;
}

export interface DemoCustomer {
  id: number;
  name: string;
  email: string;
  scenario: string;
  /** Plain-language scenario; older backends only send the scenario key. */
  description?: string;
}

export interface PendingActionView {
  action_id: string;
  tool: string;
  summary: string;
}

export interface ConversationView {
  id: string;
  status: ConversationStatus;
  customer_id: number | null;
  verified: boolean;
  pending_actions: PendingActionView[];
}

export interface StoredMessage {
  id: number;
  conversation_id: string;
  role: Role;
  text: string;
  citations: Citation[];
  author: string | null;
  turn_id: number | null;
  created_at: string;
}

export interface MessagesView {
  conversation: ConversationView;
  messages: StoredMessage[];
}

export interface ArticleView {
  id: string;
  title: string;
  category: string;
  updated_at: string;
  body: string;
}

export interface Usage {
  input_tokens: number;
  output_tokens: number;
  cache_read_input_tokens: number;
  cache_creation_input_tokens: number;
}

// --- SSE events (contracts/agent.py plus "forwarded" from the chat route) ---

export type AgentEvent =
  | { type: "text_delta"; text: string }
  | { type: "tool_started"; tool_use_id: string; name: string }
  | { type: "tool_finished"; tool_use_id: string; name: string; status: ToolStatus; attempts: number }
  | { type: "action_proposed"; action_id: string; tool: string; summary: string }
  | { type: "escalated"; escalation_id: string; reason: string }
  | {
      type: "done";
      message_id: number;
      text: string;
      citations: Citation[];
      intent: string | null;
      usage_by_model: Record<string, Usage>;
      cost_usd: string | null;
      latency_ms: number;
      trace_id: string | null;
      guard_violations: string[];
    }
  | { type: "error"; message: string; retryable: boolean }
  | { type: "forwarded"; message_id: number; status: ConversationStatus };

// --- inbox ---

export interface InboxItem {
  conversation_id: string;
  escalation_id: string;
  status: ConversationStatus;
  reason: string;
  priority: string;
  summary: string;
  claimed_by: string | null;
  /** Computed by the backend from the caller agent id; absent on older backends. */
  claimed_by_me?: boolean;
  /** Escalation status (resolved once closed); absent on older backends. */
  escalation_status?: string;
  escalated_at: string;
  waiting_seconds: number;
  customer_name: string | null;
  customer_email: string | null;
  message_count: number;
  last_message: string | null;
}

export interface InboxDetail {
  item: InboxItem;
  /** Conversation status (closed after resolve or end-chat). */
  status?: ConversationStatus;
  /** Escalation status (resolved once closed). */
  escalation_status?: string;
  messages: StoredMessage[];
}

// --- review ---

export interface ReviewRow {
  id: string;
  customer_name: string | null;
  customer_email: string | null;
  status: ConversationStatus;
  outcome: Outcome;
  escalated: boolean;
  turn_count: number;
  tool_call_count: number;
  source_article_ids: string[];
  total_cost_usd: string | null;
  latency_p50_ms: number | null;
  latency_max_ms: number | null;
  created_at: string;
  updated_at: string;
  trace_id: string | null;
  trace_url: string | null;
}

export interface ToolCallView {
  tool_use_id: string;
  name: string;
  arguments: Record<string, unknown>;
  status: string;
  result: { status?: string; message?: string; data?: unknown; guardrail?: string | null };
  attempts: number;
  latency_ms: number;
}

export interface RetrievalHit {
  chunk_id?: string;
  article_id: string;
  title?: string;
  rank: number;
  score: number;
}

export interface RetrievalView {
  tool_use_id: string;
  query: string;
  relevant: boolean;
  results: RetrievalHit[];
}

export interface TurnView {
  turn_id: number;
  index: number;
  customer_message: string;
  intent: string | null;
  tool_calls: ToolCallView[];
  retrievals: RetrievalView[];
  guard_violations: string[];
  usage_by_model: Record<string, Usage>;
  cost_usd: string | null;
  latency_ms: number;
  assistant_reply: string;
  citations: Citation[];
  error: string | null;
  trace_id: string | null;
  trace_url: string | null;
  created_at: string;
}

export interface EscalationView {
  id: string;
  reason: string;
  priority: string;
  summary: string;
  status: string;
  claimed_by: string | null;
  created_at: string;
  resolved_at: string | null;
}

export interface ReviewDetail {
  conversation: ReviewRow;
  turns: TurnView[];
  escalations: EscalationView[];
  messages: StoredMessage[];
}

export interface Health {
  status: string;
  llm?: string;
  tracing?: boolean;
}
