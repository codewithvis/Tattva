export interface User {
  user_id: string;
  username: string;
  display_name: string;
  role: "citizen" | "admin" | string;
  tenant_id: string;
}

export interface Conversation {
  id: string;
  title: string;
  user_id: string;
  tenant_id: string;
  created_at: string;
  updated_at: string;
}

export interface Citation {
  doc_id?: string;
  document_name: string;
  page_number: number | string;
  source_type?: "official" | "user_uploaded" | string;
  relevance_score?: number;
  source_url?: string;
  government_department?: string;
  supporting_text?: string;
}

export interface Message {
  id?: number;
  role: "user" | "assistant";
  content: string;
  citations?: Citation[];
  created_at?: string;
}

export interface EvidenceSummary {
  sufficiency: "sufficient" | "partial" | "conflicting" | "insufficient" | string;
  status: string;
  conflicts_count: number;
  warnings: string[];
}

export interface ContextUsageItem {
  memory_id: string;
  category: string;
  memory_type: string;
  origin: "user-provided" | "inferred" | string;
  confidence: number;
  relevance_score: number;
  reason: string;
  stale_warning?: string;
  source_type?: string;
  source_ref?: string;
}

export interface AskResponse {
  conversation_id: string | null;
  question: string;
  answer: string;
  citations: Citation[];
  evidence: EvidenceSummary;
  verification_method: string;
  situation: Record<string, unknown> | null;
  agents_invoked: string[];
  context_used?: ContextUsageItem[];
  context_warnings?: string[];
  errors: string[];
  tenant_id: string;
}

export interface DocumentRecord {
  id: string;
  owner_id: string;
  tenant_id?: string;
  scope: "private" | "public" | string;
  source_type: string;
  document_name: string;
  file_name: string;
  category: string;
  jurisdiction: string;
  expiry_date?: string;
  effective_date?: string;
  publication_date?: string;
  extracted_summary?: string;
  created_at: string;
}

export interface DocumentAnalysisResponse {
  doc_id: string;
  document_name: string;
  category: string;
  expiry_date: string;
  effective_date: string;
  publication_date: string;
  analysis: Record<string, unknown>;
}

export interface BackgroundJob {
  id: string;
  job_type: string;
  owner_id: string;
  tenant_id: string;
  status: "pending" | "running" | "completed" | "failed" | string;
  error_message: string;
  attempts: number;
  max_attempts: number;
  created_at: string;
  updated_at: string;
}

export interface SituationRecord {
  id: string;
  user_id: string;
  title?: string;
  summary?: string;
  status: string;
  jurisdiction?: string;
  deadline?: string;
  updated_at?: string;
  [key: string]: unknown;
}

export interface MemoryRecord {
  id: string;
  user_id: string;
  tenant_id?: string;
  category?: string;
  content: string;
  importance?: number;
  consent_granted?: number | boolean;
  memory_type?: "explicit" | "candidate" | "temporary" | "derived" | string;
  governance_status?: "confirmed" | "candidate" | "rejected" | "superseded" | "expired" | string;
  confidence?: number;
  source_type?: string;
  source_ref?: string;
  source_doc_id?: string;
  valid_from?: string;
  valid_until?: string;
  last_confirmed_at?: string;
  sensitivity?: "standard" | "sensitive" | "restricted" | string;
  access_scope?: "personal" | "tenant_shared" | "permission_shared" | string;
  superseded_by?: string;
  created_at?: string;
  updated_at?: string;
}

export interface WorkflowRecord {
  id: string;
  user_id: string;
  title?: string;
  description?: string;
  status: "pending_approval" | "approved" | "rejected" | "completed" | string;
  updated_at?: string;
  [key: string]: unknown;
}

export interface LineageEdge {
  id?: string;
  user_id: string;
  source_type: string;
  source_id: string;
  target_type: string;
  target_id: string;
  created_at?: string;
}

export interface ApiErrorPayload {
  error: string;
  detail: string;
  request_id?: string;
}

export interface ActionSpec {
  action_type: string;
  category: string;
  description: string;
  risk_level: number;
  approval_policy: string;
  idempotency_semantics: string;
  timeout_seconds: number;
  max_retries: number;
  reversible: boolean;
  required_params: string[];
  data_shared: string[];
  compensation_strategy: string;
}

export interface ActionRecommendation {
  recommendation_id: string;
  action_type: string;
  title: string;
  reason: string;
  evidence: string[];
  evidence_hash?: string;
  suggested_parameters: Record<string, unknown>;
  confidence: number;
}

export interface WorkflowTaskRecord {
  id: string;
  workflow_id: string;
  step_order: number;
  title: string;
  description: string;
  priority: string;
  due_date: string;
  dependencies_json: string;
  status: "pending" | "in_progress" | "completed" | "skipped" | string;
  requires_approval: number | boolean;
  approved_by_user: number | boolean;
  updated_at: string;
}

export interface AuditLogRecord {
  id: number;
  user_id: string;
  action: string;
  resource_type: string;
  resource_id: string;
  details_json: string;
  correlation_id?: string;
  created_at: string;
}

export interface ConnectorAccount {
  id: string;
  owner_id: string;
  tenant_id: string;
  connector_type: string;
  display_name: string;
  endpoint_url: string;
  scopes: string[];
  key_version: number;
  status: string;
  revoked_at?: string;
  credential_expires_at?: string;
  last_health_at: string;
  last_health_error: string;
  created_at: string;
}

export interface AutonomyPolicy {
  id: string;
  owner_id: string;
  tenant_id: string;
  action_type: string;
  resource_scope: string;
  max_risk_level: number;
  max_daily_executions: number;
  max_daily_spend: number;
  expires_at: string;
  status: "active" | "revoked" | string;
  created_at: string;
}

export interface KillSwitchStatus {
  global_enabled: boolean;
  user_enabled: boolean;
  halted: boolean;
}

export interface RecommendationMetrics {
  methodology: string;
  disclaimer: string;
  proposed: number;
  accepted: number;
  approved: number;
  executed: number;
  submitted: number;
  verified: number;
  failed: number;
  dismissed: number;
}

export interface AdminOperationsData {
  scheduler: {
    id: string;
    last_tick_at: string;
    status: string;
    last_error: string;
    due_claimed_count: number;
    worker_id: string;
    thread_alive: boolean;
  };
  queue_counts: Record<string, number>;
  dead_letter_jobs: Array<{
    id: string;
    job_type: string;
    owner_id: string;
    attempts: number;
    max_attempts: number;
    error_message: string;
    updated_at: string;
  }>;
  uncertain_actions: Array<{
    id: string;
    owner_id: string;
    action_type: string;
    title: string;
    error_message: string;
    updated_at: string;
  }>;
  connectors: Array<{
    id: string;
    owner_id: string;
    connector_type: string;
    display_name: string;
    endpoint_url: string;
    status: string;
    last_health_at: string;
    last_health_error: string;
  }>;
}

export interface ActionRequestRecord {
  id: string;
  owner_id: string;
  tenant_id: string;
  action_type: string;
  risk_level: number;
  title: string;
  description: string;
  reason: string;
  evidence: string[];
  data_shared: string[];
  reversible: boolean;
  parameters: Record<string, unknown>;
  params_hash: string;
  approval_status: "pending" | "approved" | "rejected" | "cancelled" | "revoked" | "expired" | "not_required" | string;
  execution_status: "not_started" | "scheduled" | "running" | "completed" | "failed" | "uncertain" | string;
  scheduled_for?: string;
  error_message?: string;
  result?: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface NotificationRecord {
  id: string;
  user_id: string;
  notif_type: string;
  title: string;
  message: string;
  due_date?: string;
  is_read: number | boolean;
  status?: string;
  created_at: string;
}

export interface NotificationPreferences {
  user_id: string;
  proactive_enabled: boolean;
  quiet_hours_start: string;
  quiet_hours_end: string;
  max_daily_notifications: number;
}
