// Types mirror the backend response schemas (app/schemas/*). Keep them in step with the API.

export type Role = "USER" | "SUPPORT_AGENT" | "ADMIN";
export type DocumentStatus = "PENDING" | "PROCESSING" | "READY" | "FAILED";
export type TicketStatus = "OPEN" | "ASSIGNED" | "IN_PROGRESS" | "RESOLVED" | "CLOSED";
export type TicketPriority = "LOW" | "MEDIUM" | "HIGH" | "URGENT";
export type Confidence = "HIGH" | "MEDIUM" | "LOW";

export interface ErrorBody {
  error: { code: string; message: string; request_id: string; details?: { field: string; message: string }[] };
}

export interface TokenPair {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
}

export interface User {
  id: string;
  email: string;
  full_name: string;
  role: Role;
  is_active: boolean;
  created_at: string;
  last_login_at: string | null;
}

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface KnowledgeBase {
  id: string;
  name: string;
  description: string | null;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface Document {
  id: string;
  knowledge_base_id: string;
  name: string;
  kind: string;
  size_bytes: number;
  source_url: string | null;
  status: DocumentStatus;
  progress: number;
  chunk_count: number;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface Citation {
  number: number;
  document_id: string | null;
  document_name: string;
  section_title: string | null;
  page_number: number | null;
  source_url: string | null;
}

export interface ChatUsage {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  model: string | null;
  provider: string | null;
}

export interface ChatAnswer {
  conversation_id: string;
  message_id: string;
  answer: string;
  citations: Citation[];
  confidence: Confidence;
  fallback: boolean;
  grounded: boolean;
  incomplete: boolean;
  cached: boolean;
  usage: ChatUsage | null;
  latency_ms: number | null;
}

export interface ConversationSummary {
  id: string;
  knowledge_base_id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface MessageView {
  id: string;
  role: "user" | "assistant";
  content: string;
  confidence: Confidence | null;
  grounded: boolean;
  fallback: boolean;
  incomplete: boolean;
  created_at: string;
  citations: Citation[];
  my_rating: "helpful" | "not_helpful" | null;
  usage: Record<string, unknown> | null;
}

export interface ConversationDetail extends ConversationSummary {
  messages: MessageView[];
}

export interface Ticket {
  id: string;
  conversation_id: string | null;
  user_id: string;
  assigned_agent_id: string | null;
  subject: string;
  priority: TicketPriority;
  status: TicketStatus;
  summary: string;
  ai_context: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface Overview {
  days: number;
  conversations: number;
  assistant_messages: number;
  questions_answered: number;
  unanswered: number;
  avg_latency_ms: number;
  avg_retrieval_ms: number;
  avg_llm_ms: number;
  feedback_total: number;
  feedback_helpful: number;
  feedback_not_helpful: number;
  positive_feedback_pct: number;
  negative_feedback_pct: number;
  tickets: number;
  escalation_rate_pct: number;
  total_tokens: number;
  estimated_cost_usd: number;
}

export interface CostRow {
  provider: string;
  model: string;
  requests: number;
  input_tokens: number;
  output_tokens: number;
  estimated_cost_usd: number;
  avg_latency_ms: number;
}

export interface Costs {
  days: number;
  by_model: CostRow[];
  total_estimated_cost_usd: number;
}

export type StreamEvent =
  | { event: "conversation"; data: { conversation_id: string; message_id: string } }
  | { event: "retrieval"; data: { confidence: Confidence; score: number | null; source_count: number; cached?: boolean } }
  | { event: "token"; data: { text: string } }
  | { event: "error"; data: { code: string; message: string } }
  | { event: "done"; data: ChatAnswer };
