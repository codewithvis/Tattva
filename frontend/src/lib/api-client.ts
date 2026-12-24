import {
  AskResponse,
  BackgroundJob,
  Conversation,
  DocumentAnalysisResponse,
  DocumentRecord,
  LineageEdge,
  MemoryRecord,
  Message,
  SituationRecord,
  User,
  WorkflowRecord,
} from "./types";

export class ApiClientError extends Error {
  status: number;
  detail: string;
  requestId?: string;

  constructor(status: number, detail: string, requestId?: string) {
    super(detail);
    this.name = "ApiClientError";
    this.status = status;
    this.detail = detail;
    this.requestId = requestId;
  }
}

function getCookie(name: string): string {
  if (typeof document === "undefined") return "";
  const match = document.cookie
    .split("; ")
    .find((row) => row.startsWith(`${name}=`));
  return match ? decodeURIComponent(match.split("=").slice(1).join("=")) : "";
}

async function requestJson<T>(
  url: string,
  options: RequestInit & { retries?: number } = {}
): Promise<T> {
  const { retries = 0, headers: customHeaders, ...rest } = options;
  const method = (rest.method || "GET").toUpperCase();
  const headers = new Headers(customHeaders);

  if (method !== "GET" && method !== "HEAD" && method !== "OPTIONS") {
    const csrf = getCookie("tattva_csrf");
    if (csrf) headers.set("X-CSRF-Token", csrf);
  }
  if (rest.body && !(rest.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  let attempt = 0;
  while (true) {
    try {
      const res = await fetch(url, {
        ...rest,
        headers,
        credentials: "same-origin",
      });
      const reqId = res.headers.get("X-Request-ID") || undefined;
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        if (method === "GET" && (res.status === 502 || res.status === 503) && attempt < retries) {
          attempt += 1;
          await new Promise((r) => setTimeout(r, 250 * attempt));
          continue;
        }
        throw new ApiClientError(
          res.status,
          (data && (data.detail || data.error)) || `Request failed (${res.status})`,
          reqId || data?.request_id
        );
      }
      return data as T;
    } catch (err) {
      if (err instanceof ApiClientError) throw err;
      if (err instanceof DOMException && err.name === "AbortError") throw err;
      if (method === "GET" && attempt < retries) {
        attempt += 1;
        await new Promise((r) => setTimeout(r, 250 * attempt));
        continue;
      }
      throw new ApiClientError(0, "Network error while contacting TATTVA.");
    }
  }
}

export const apiClient = {
  // Auth
  register: (payload: { username: string; password: string; display_name?: string }) =>
    requestJson<User>("/api/auth/register", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  login: (payload: { username: string; password: string }) =>
    requestJson<{ user: User; expires_in_hours: number }>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  logout: () =>
    requestJson<{ logged_out: boolean }>("/api/auth/logout", {
      method: "POST",
    }),

  refreshSession: () =>
    requestJson<{ user: User; expires_in_hours: number }>("/api/auth/refresh", {
      method: "POST",
    }),

  changePassword: (payload: { current_password: string; new_password: string }) =>
    requestJson<{ password_changed: boolean; sessions_revoked: boolean }>(
      "/api/auth/change-password",
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),

  me: (signal?: AbortSignal) =>
    requestJson<User>("/api/auth/me", { signal, retries: 1 }),

  // Health
  health: (signal?: AbortSignal) =>
    requestJson<{ status: string; product: string; api_version: string }>("/api/bff/health", {
      signal,
    }),

  // Conversations
  listConversations: (limit = 50, signal?: AbortSignal) =>
    requestJson<Conversation[]>(`/api/bff/conversations?limit=${limit}`, {
      signal,
      retries: 1,
    }),

  createConversation: (title = "New Conversation") =>
    requestJson<Conversation>("/api/bff/conversations", {
      method: "POST",
      body: JSON.stringify({ title }),
    }),

  getConversation: (convId: string, signal?: AbortSignal) =>
    requestJson<{ conversation: Conversation; messages: Message[] }>(
      `/api/bff/conversations/${encodeURIComponent(convId)}`,
      { signal, retries: 1 }
    ),

  deleteConversation: (convId: string) =>
    requestJson<{ deleted: boolean; conversation_id: string }>(
      `/api/bff/conversations/${encodeURIComponent(convId)}`,
      { method: "DELETE" }
    ),

  // Intelligence
  ask: (
    payload: {
      question: string;
      conversation_id?: string | null;
      include_private_docs?: boolean;
      persist_turn?: boolean;
    },
    signal?: AbortSignal
  ) =>
    requestJson<AskResponse>("/api/bff/intelligence/ask", {
      method: "POST",
      body: JSON.stringify(payload),
      signal,
    }),

  // Documents & Jobs
  listDocuments: (includePublic = true, signal?: AbortSignal) =>
    requestJson<{ documents: DocumentRecord[] }>(
      `/api/bff/documents?include_public=${includePublic}`,
      { signal, retries: 1 }
    ),

  uploadDocument: (file: File, scope: "private" | "public" = "private", asyncMode = false) => {
    const formData = new FormData();
    formData.append("file", file);
    return requestJson<{
      document: DocumentRecord;
      job: BackgroundJob;
      analysis?: Record<string, unknown>;
    }>(`/api/bff/documents/upload?scope=${scope}&async_mode=${asyncMode}`, {
      method: "POST",
      body: formData,
    });
  },

  getDocumentAnalysis: (docId: string, signal?: AbortSignal) =>
    requestJson<DocumentAnalysisResponse>(
      `/api/bff/documents/${encodeURIComponent(docId)}/analysis`,
      { signal, retries: 1 }
    ),

  deleteDocument: (docId: string, mode: "standard" | "privacy" = "standard") =>
    requestJson<{ job: BackgroundJob; report?: Record<string, unknown> }>(
      `/api/bff/documents/${encodeURIComponent(docId)}?mode=${mode}`,
      { method: "DELETE" }
    ),

  listJobs: (signal?: AbortSignal) =>
    requestJson<{ jobs: BackgroundJob[] }>("/api/bff/documents/jobs", {
      signal,
      retries: 1,
    }),

  // Memory, Situations, Workflows, Lineage
  listSituations: (signal?: AbortSignal) =>
    requestJson<{ situations: SituationRecord[] }>("/api/bff/intelligence/situations", {
      signal,
      retries: 1,
    }),

  listMemories: (
    params?: { q?: string; category?: string; status?: string },
    signal?: AbortSignal
  ) => {
    const qs = new URLSearchParams();
    if (params?.q) qs.set("q", params.q);
    if (params?.category) qs.set("category", params.category);
    if (params?.status) qs.set("status", params.status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return requestJson<{ memories: MemoryRecord[] }>(`/api/bff/intelligence/memories${suffix}`, {
      signal,
      retries: 1,
    });
  },

  createMemory: (payload: {
    content: string;
    category: string;
    memory_type?: "explicit" | "candidate" | "temporary" | "derived";
    sensitivity?: "standard" | "sensitive" | "restricted";
    valid_until?: string;
  }) =>
    requestJson<{ memory: MemoryRecord }>("/api/bff/intelligence/memories", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  confirmMemory: (memoryId: string) =>
    requestJson<{ memory: MemoryRecord }>(
      `/api/bff/intelligence/memories/${encodeURIComponent(memoryId)}/confirm`,
      { method: "POST" }
    ),

  rejectMemory: (memoryId: string) =>
    requestJson<{ memory: MemoryRecord }>(
      `/api/bff/intelligence/memories/${encodeURIComponent(memoryId)}/reject`,
      { method: "POST" }
    ),

  correctMemory: (memoryId: string, newContent: string, preserveHistory = true) =>
    requestJson<{ memory: MemoryRecord }>(
      `/api/bff/intelligence/memories/${encodeURIComponent(memoryId)}`,
      {
        method: "PATCH",
        body: JSON.stringify({ new_content: newContent, preserve_history: preserveHistory }),
      }
    ),

  getMemoryProvenance: (memoryId: string, signal?: AbortSignal) =>
    requestJson<{
      memory: MemoryRecord;
      lineage_edges: LineageEdge[];
      context_edges: Record<string, unknown>[];
    }>(`/api/bff/intelligence/memories/${encodeURIComponent(memoryId)}/provenance`, {
      signal,
    }),

  deleteMemory: (memoryId: string, mode: "standard" | "privacy" = "standard") =>
    requestJson<{ deleted: boolean; memory_id: string; mode?: string }>(
      `/api/bff/intelligence/memories/${encodeURIComponent(memoryId)}?mode=${mode}`,
      { method: "DELETE" }
    ),

  listWorkflows: (signal?: AbortSignal) =>
    requestJson<{ workflows: WorkflowRecord[] }>("/api/bff/intelligence/workflows", {
      signal,
      retries: 1,
    }),

  approveWorkflow: (workflowId: string) =>
    requestJson<WorkflowRecord>(
      `/api/bff/intelligence/workflows/${encodeURIComponent(workflowId)}/approve`,
      { method: "POST" }
    ),

  rejectWorkflow: (workflowId: string) =>
    requestJson<WorkflowRecord>(
      `/api/bff/intelligence/workflows/${encodeURIComponent(workflowId)}/reject`,
      { method: "POST" }
    ),

  listLineage: (sourceId?: string, signal?: AbortSignal) =>
    requestJson<{ lineage: LineageEdge[] }>(
      sourceId
        ? `/api/bff/intelligence/lineage?source_id=${encodeURIComponent(sourceId)}`
        : "/api/bff/intelligence/lineage",
      { signal, retries: 1 }
    ),

  // Action Center & Notifications (Phase 8)
  listActionRegistry: (signal?: AbortSignal) =>
    requestJson<{ actions: import("./types").ActionSpec[] }>("/api/bff/actions/registry", {
      signal,
      retries: 1,
    }),

  listRecommendations: (signal?: AbortSignal) =>
    requestJson<{ recommendations: import("./types").ActionRecommendation[] }>(
      "/api/bff/actions/recommendations",
      { signal, retries: 1 }
    ),

  listActions: (signal?: AbortSignal) =>
    requestJson<{ actions: import("./types").ActionRequestRecord[] }>("/api/bff/actions", {
      signal,
      retries: 1,
    }),

  proposeAction: (payload: {
    action_type: string;
    title: string;
    parameters: Record<string, unknown>;
    description?: string;
    reason?: string;
    evidence?: string[];
    scheduled_for?: string;
    recommendation_id?: string;
  }) =>
    requestJson<{ action: import("./types").ActionRequestRecord }>("/api/bff/actions", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  decideActionApproval: (
    actionId: string,
    decision: "approve" | "reject" | "cancel" | "revoke"
  ) =>
    requestJson<{ action: import("./types").ActionRequestRecord }>(
      `/api/bff/actions/${encodeURIComponent(actionId)}/approval`,
      {
        method: "POST",
        body: JSON.stringify({ decision }),
      }
    ),

  executeAction: (actionId: string, simulateUncertain = false) =>
    requestJson<{ action: import("./types").ActionRequestRecord }>(
      `/api/bff/actions/${encodeURIComponent(actionId)}/execute`,
      {
        method: "POST",
        body: JSON.stringify({ simulate_uncertain: simulateUncertain }),
      }
    ),

  listNotifications: (unreadOnly = false, signal?: AbortSignal) =>
    requestJson<{ notifications: import("./types").NotificationRecord[] }>(
      `/api/bff/notifications?unread_only=${unreadOnly}`,
      { signal, retries: 1 }
    ),

  runProactiveChecks: () =>
    requestJson<{ created: number; proactive_enabled: boolean }>("/api/bff/notifications/check", {
      method: "POST",
    }),

  markNotificationRead: (notifId: string) =>
    requestJson<{ read: boolean }>(
      `/api/bff/notifications/${encodeURIComponent(notifId)}/read`,
      { method: "POST" }
    ),

  dismissNotification: (notifId: string) =>
    requestJson<{ dismissed: boolean }>(
      `/api/bff/notifications/${encodeURIComponent(notifId)}/dismiss`,
      { method: "POST" }
    ),

  getNotificationPreferences: (signal?: AbortSignal) =>
    requestJson<{ preferences: import("./types").NotificationPreferences }>(
      "/api/bff/notifications/preferences",
      { signal, retries: 1 }
    ),

  updateNotificationPreferences: (payload: {
    proactive_enabled: boolean;
    quiet_hours_start: string;
    quiet_hours_end: string;
    max_daily_notifications: number;
  }) =>
    requestJson<{ preferences: import("./types").NotificationPreferences }>(
      "/api/bff/notifications/preferences",
      {
        method: "PUT",
        body: JSON.stringify(payload),
      }
    ),

  // Phase 9: Reconciliation, Scheduled Runner, Feedback, Task DAG, Audit
  reconcileAction: (
    actionId: string,
    outcome: "confirmed_success" | "confirmed_failure" | "unresolved",
    note: string,
    evidenceRef = ""
  ) =>
    requestJson<{ action: import("./types").ActionRequestRecord }>(
      `/api/bff/actions/${encodeURIComponent(actionId)}/reconcile`,
      {
        method: "POST",
        body: JSON.stringify({ outcome, note, evidence_ref: evidenceRef }),
      }
    ),

  runScheduledActions: () =>
    requestJson<{ executed_count: number; actions: import("./types").ActionRequestRecord[] }>(
      "/api/bff/actions/run-scheduled",
      { method: "POST" }
    ),

  submitRecommendationFeedback: (
    recKey: string,
    payload: {
      decision: "accepted" | "dismissed" | "rejected" | "helpful";
      reason?: string;
      evidence_hash?: string;
      suppress_days?: number;
    }
  ) =>
    requestJson<{ feedback: Record<string, unknown> }>(
      `/api/bff/actions/recommendations/${encodeURIComponent(recKey)}/feedback`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),

  listWorkflowTasks: (workflowId: string, signal?: AbortSignal) =>
    requestJson<{ tasks: import("./types").WorkflowTaskRecord[] }>(
      `/api/bff/intelligence/workflows/${encodeURIComponent(workflowId)}/tasks`,
      { signal, retries: 1 }
    ),

  approveWorkflowTask: (taskId: string) =>
    requestJson<{ task_id: string; approved_by_user: boolean }>(
      `/api/bff/intelligence/workflows/tasks/${encodeURIComponent(taskId)}/approve`,
      { method: "POST" }
    ),

  updateWorkflowTaskStatus: (
    taskId: string,
    status: "pending" | "in_progress" | "completed" | "skipped"
  ) =>
    requestJson<{ task_id: string; status: string }>(
      `/api/bff/intelligence/workflows/tasks/${encodeURIComponent(taskId)}/status`,
      {
        method: "POST",
        body: JSON.stringify({ status }),
      }
    ),

  listAuditLogs: (limit = 50, signal?: AbortSignal) =>
    requestJson<{ audit_logs: import("./types").AuditLogRecord[] }>(
      `/api/bff/audit?limit=${limit}`,
      { signal, retries: 1 }
    ),

  // Phase 10: Connectors & Admin Operations
  listConnectors: (signal?: AbortSignal) =>
    requestJson<{ connectors: import("./types").ConnectorAccount[] }>("/api/bff/connectors", {
      signal,
      retries: 1,
    }),

  createWebhookConnector: (payload: {
    display_name: string;
    endpoint_url: string;
    signing_secret: string;
    key_version?: number;
  }) =>
    requestJson<{ connector: import("./types").ConnectorAccount }>("/api/bff/connectors/webhook", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  checkConnectorHealth: (connectorId: string) =>
    requestJson<{ connector_id: string; healthy: boolean; error?: string }>(
      `/api/bff/connectors/${encodeURIComponent(connectorId)}/health`,
      { method: "POST" }
    ),

  disconnectConnector: (connectorId: string) =>
    requestJson<{ disconnected: boolean }>(
      `/api/bff/connectors/${encodeURIComponent(connectorId)}`,
      { method: "DELETE" }
    ),

  getAdminOperations: (signal?: AbortSignal) =>
    requestJson<import("./types").AdminOperationsData>("/api/bff/admin/operations", {
      signal,
      retries: 1,
    }),

  retryDeadLetterJob: (jobId: string) =>
    requestJson<{ job: import("./types").BackgroundJob }>(
      `/api/bff/admin/jobs/${encodeURIComponent(jobId)}/retry-dead-letter`,
      { method: "POST" }
    ),

  // Phase 11: Autonomy Policies, Kill Switch & Recommendation Metrics
  getRecommendationMetrics: (signal?: AbortSignal) =>
    requestJson<import("./types").RecommendationMetrics>(
      "/api/bff/actions/recommendations/metrics",
      { signal, retries: 1 }
    ),

  listAutonomyPolicies: (signal?: AbortSignal) =>
    requestJson<{ policies: import("./types").AutonomyPolicy[] }>("/api/bff/autonomy/policies", {
      signal,
      retries: 1,
    }),

  createAutonomyPolicy: (payload: {
    action_type: string;
    max_risk_level: number;
    max_daily_executions: number;
    expires_in_hours?: number;
    explicit_confirmation: boolean;
  }) =>
    requestJson<{ policy: import("./types").AutonomyPolicy }>("/api/bff/autonomy/policies", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  revokeAutonomyPolicy: (policyId: string) =>
    requestJson<{ policy: import("./types").AutonomyPolicy }>(
      `/api/bff/autonomy/policies/${encodeURIComponent(policyId)}`,
      { method: "DELETE" }
    ),

  getKillSwitch: (signal?: AbortSignal) =>
    requestJson<import("./types").KillSwitchStatus>("/api/bff/autonomy/kill-switch", {
      signal,
      retries: 1,
    }),

  setKillSwitch: (enabled: boolean, scope: "user" | "global" = "user") =>
    requestJson<{ scope_key: string; enabled: boolean }>("/api/bff/autonomy/kill-switch", {
      method: "POST",
      body: JSON.stringify({ enabled, scope }),
    }),
};
