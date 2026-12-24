"use client";

import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, Check, Play, Plus, RefreshCw, ShieldAlert, X } from "lucide-react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import { ActionRecommendation, ActionRequestRecord } from "@/lib/types";
import { useAppContext } from "@/components/providers";
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  EmptyState,
  ErrorState,
  LoadingState,
} from "@/components/ui/primitives";

type ActionTab =
  | "recommended"
  | "pending"
  | "in_progress"
  | "completed"
  | "failed"
  | "scheduled";

export default function ActionCenterPage() {
  const queryClient = useQueryClient();
  const { notify } = useAppContext();
  const [tab, setTab] = useState<ActionTab>("pending");
  const [title, setTitle] = useState("");
  const [actionType, setActionType] = useState("create_personal_task");
  const [paramText, setParamText] = useState("");
  const [confirmAction, setConfirmAction] = useState<{
    action: ActionRequestRecord;
    kind: "approve" | "reject" | "execute";
  } | null>(null);
  const [reconcileTarget, setReconcileTarget] = useState<ActionRequestRecord | null>(null);
  const [reconcileOutcome, setReconcileOutcome] = useState<
    "confirmed_success" | "confirmed_failure" | "unresolved"
  >("confirmed_success");
  const [reconcileNote, setReconcileNote] = useState("");

  const recsQuery = useQuery({
    queryKey: ["action-recommendations"],
    queryFn: ({ signal }) => apiClient.listRecommendations(signal),
  });

  const actionsQuery = useQuery({
    queryKey: ["actions"],
    queryFn: ({ signal }) => apiClient.listActions(signal),
  });

  const notifsQuery = useQuery({
    queryKey: ["notifications"],
    queryFn: ({ signal }) => apiClient.listNotifications(false, signal),
  });

  const proposeMutation = useMutation({
    mutationFn: () => {
      let parameters: Record<string, unknown> = { title: title.trim() };
      if (actionType === "schedule_reminder") {
        parameters = {
          title: title.trim(),
          message: paramText.trim() || title.trim(),
        };
      } else if (actionType === "create_document_checklist") {
        parameters = {
          title: title.trim(),
          items: (paramText || "ID proof,Address proof").split(",").map((s) => s.trim()).filter(Boolean),
        };
      }
      return apiClient.proposeAction({
        action_type: actionType,
        title: title.trim(),
        parameters,
        reason: "User-requested action proposal in Action Center.",
      });
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["actions"] });
      setTitle("");
      setParamText("");
      setTab("pending");
      notify("Action proposal created and bound to parameters.", "success");
    },
    onError: (err) => notify(err instanceof ApiClientError ? err.detail : "Failed to propose action.", "error"),
  });

  const acceptRecMutation = useMutation({
    mutationFn: (rec: ActionRecommendation) =>
      apiClient.proposeAction({
        action_type: rec.action_type,
        title: rec.title,
        parameters: rec.suggested_parameters,
        reason: rec.reason,
        evidence: rec.evidence,
      }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["actions"] });
      setTab("pending");
      notify("Recommendation queued for approval.", "success");
    },
    onError: (err) => notify(err instanceof ApiClientError ? err.detail : "Failed to queue action.", "error"),
  });

  const approvalMutation = useMutation({
    mutationFn: ({ id, decision }: { id: string; decision: "approve" | "reject" }) =>
      apiClient.decideActionApproval(id, decision),
    onSuccess: (_, vars) => {
      void queryClient.invalidateQueries({ queryKey: ["actions"] });
      setConfirmAction(null);
      notify(`Action ${vars.decision}d.`, vars.decision === "approve" ? "success" : "info");
    },
    onError: (err) => notify(err instanceof ApiClientError ? err.detail : "Approval update failed.", "error"),
  });

  const executeMutation = useMutation({
    mutationFn: (id: string) => apiClient.executeAction(id),
    onSuccess: (res) => {
      void queryClient.invalidateQueries({ queryKey: ["actions"] });
      void queryClient.invalidateQueries({ queryKey: ["notifications"] });
      setConfirmAction(null);
      const st = res.action.execution_status;
      notify(
        st === "uncertain"
          ? "Execution outcome is uncertain; manual verification required."
          : "Action executed and audited.",
        st === "uncertain" ? "error" : "success"
      );
    },
    onError: (err) => notify(err instanceof ApiClientError ? err.detail : "Execution failed.", "error"),
  });

  const checkNotifsMutation = useMutation({
    mutationFn: () => apiClient.runProactiveChecks(),
    onSuccess: (res) => {
      void queryClient.invalidateQueries({ queryKey: ["notifications"] });
      notify(`Proactive check complete (${res.created} new alert(s)).`, "info");
    },
  });

  const metricsQuery = useQuery({
    queryKey: ["recommendation-metrics"],
    queryFn: ({ signal }) => apiClient.getRecommendationMetrics(signal),
  });

  const actions = actionsQuery.data?.actions || [];
  const recs = recsQuery.data?.recommendations || [];
  const notifs = notifsQuery.data?.notifications || [];
  const metrics = metricsQuery.data;

  const filteredActions = actions.filter((a) => {
    if (tab === "pending") return a.approval_status === "pending" || (a.approval_status === "approved" && a.execution_status === "not_started");
    if (tab === "in_progress") return a.execution_status === "running" || a.execution_status === "submitted";
    if (tab === "completed") return a.execution_status === "completed" || a.execution_status === "verified_delivered";
    if (tab === "failed") return a.execution_status === "failed" || a.execution_status === "uncertain" || a.execution_status === "conflicted" || a.approval_status === "rejected";
    if (tab === "scheduled") return a.execution_status === "scheduled";
    return false;
  });

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Action Center</h1>
          <p className="mt-1 text-sm text-tattva-muted">
            Parameter-bound approvals, auditable execution, and proactive assistance.
          </p>
        </div>
        <Button variant="secondary" size="sm" onClick={() => checkNotifsMutation.mutate()} disabled={checkNotifsMutation.isPending}>
          <RefreshCw className="h-3.5 w-3.5" />
          <span>Run Proactive Checks</span>
        </Button>
      </div>

      <Card>
        <h2 className="mb-3 text-sm font-semibold">Prepare New Action</h2>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (!title.trim() || proposeMutation.isPending) return;
            proposeMutation.mutate();
          }}
          className="grid gap-3 md:grid-cols-4"
        >
          <select
            aria-label="Action type"
            value={actionType}
            onChange={(e) => setActionType(e.target.value)}
            className="rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
          >
            <option value="create_personal_task">Create Personal Task (Level 1)</option>
            <option value="create_document_checklist">Create Checklist Draft (Level 1)</option>
            <option value="schedule_reminder">Schedule Reminder (Level 2)</option>
          </select>
          <input
            type="text"
            required
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="Action title..."
            className="rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
          />
          <input
            type="text"
            value={paramText}
            onChange={(e) => setParamText(e.target.value)}
            placeholder={
              actionType === "create_document_checklist"
                ? "Items (comma-separated)"
                : "Details / reminder message"
            }
            className="rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
          />
          <Button type="submit" disabled={proposeMutation.isPending || !title.trim()}>
            <Plus className="h-4 w-4" />
            <span>{proposeMutation.isPending ? "Preparing..." : "Prepare Action"}</span>
          </Button>
        </form>
      </Card>

      <div className="flex flex-wrap gap-2">
        {(
          [
            ["recommended", `Recommended (${recs.length})`],
            ["pending", "Pending Approval"],
            ["in_progress", "In Progress"],
            ["completed", "Completed"],
            ["failed", "Failed / Uncertain"],
            ["scheduled", "Scheduled"],
          ] as [ActionTab, string][]
        ).map(([k, label]) => (
          <Button
            key={k}
            size="sm"
            variant={tab === k ? "primary" : "secondary"}
            onClick={() => setTab(k)}
          >
            {label}
          </Button>
        ))}
      </div>

      {actionsQuery.error && (
        <ErrorState
          message={actionsQuery.error instanceof Error ? actionsQuery.error.message : "Failed to load actions."}
          onRetry={() => void actionsQuery.refetch()}
        />
      )}

      {tab === "recommended" ? (
        <div className="space-y-4">
          {metrics && (
            <Card className="p-4 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold">
                  Observational Recommendation Metrics ({metrics.methodology})
                </span>
                <span className="text-tattva-muted">{metrics.disclaimer}</span>
              </div>
              <div className="mt-2 flex flex-wrap gap-2">
                <Badge tone="neutral">Proposed: {metrics.proposed}</Badge>
                <Badge tone="info">Accepted: {metrics.accepted}</Badge>
                <Badge tone="success">Verified: {metrics.verified}</Badge>
                <Badge tone="warning">Submitted: {metrics.submitted}</Badge>
                <Badge tone="danger">Failed: {metrics.failed}</Badge>
                <Badge tone="neutral">Dismissed: {metrics.dismissed}</Badge>
              </div>
            </Card>
          )}
          {recsQuery.isLoading ? (
            <LoadingState label="Generating evidence-backed recommendations..." />
          ) : recs.length === 0 ? (
            <EmptyState
              title="No proactive recommendations"
              description="Recommendations derived from active situations, expiring documents, and workflows appear here."
            />
          ) : (
            <div className="grid gap-4 md:grid-cols-2">
              {recs.map((rec) => (
                <Card key={rec.recommendation_id} className="space-y-3">
                  <div className="flex items-start justify-between gap-2">
                    <h3 className="text-sm font-semibold">{rec.title}</h3>
                    <Badge tone="info">{rec.action_type}</Badge>
                  </div>
                  <p className="text-xs text-tattva-muted">{rec.reason}</p>
                  <div className="flex flex-wrap gap-1.5">
                    {rec.evidence.map((ev) => (
                      <Badge key={ev} tone="neutral">
                        Evidence: {ev}
                      </Badge>
                    ))}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      size="sm"
                      onClick={() => acceptRecMutation.mutate(rec)}
                      disabled={acceptRecMutation.isPending}
                    >
                      Prepare for Approval
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() =>
                        void apiClient
                          .submitRecommendationFeedback(rec.recommendation_id, {
                            decision: "dismissed",
                            evidence_hash: rec.evidence_hash || "",
                            suppress_days: 7,
                          })
                          .then(() => {
                            void queryClient.invalidateQueries({ queryKey: ["action-recommendations"] });
                            void queryClient.invalidateQueries({ queryKey: ["recommendation-metrics"] });
                            notify("Recommendation dismissed for 7 days unless evidence changes.", "info");
                          })
                      }
                    >
                      Dismiss
                    </Button>
                  </div>
                </Card>
              ))}
            </div>
          )}
        </div>
      ) : actionsQuery.isLoading ? (
        <LoadingState label="Loading actions..." />
      ) : filteredActions.length === 0 ? (
        <EmptyState
          title="No actions in this view"
          description="Prepare an action above or switch tabs to review other action states."
        />
      ) : (
        <div className="space-y-3">
          {filteredActions.map((act) => (
            <Card key={act.id} className="space-y-3">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-sm font-semibold">{act.title}</h3>
                    <Badge tone={act.risk_level >= 2 ? "danger" : "info"}>
                      Risk Level {act.risk_level}
                    </Badge>
                    <Badge tone={act.reversible ? "success" : "warning"}>
                      {act.reversible ? "Reversible" : "Irreversible"}
                    </Badge>
                    <Badge tone="neutral">Approval: {act.approval_status}</Badge>
                    <Badge
                      tone={
                        act.execution_status === "completed"
                          ? "success"
                          : act.execution_status === "failed" || act.execution_status === "uncertain"
                          ? "danger"
                          : "warning"
                      }
                    >
                      Exec: {act.execution_status}
                    </Badge>
                  </div>
                  <p className="mt-1 text-xs text-tattva-muted">{act.description}</p>
                  {act.reason && (
                    <p className="mt-1 text-xs text-tattva-muted">
                      <strong>Why:</strong> {act.reason}
                    </p>
                  )}
                  {act.error_message && (
                    <p className="mt-1 flex items-center gap-1 text-xs text-red-600 dark:text-red-400">
                      <ShieldAlert className="h-3.5 w-3.5" />
                      <span>{act.error_message}</span>
                    </p>
                  )}
                </div>

                <div className="flex flex-wrap gap-2">
                  {act.approval_status === "pending" && (
                    <>
                      <Button
                        size="sm"
                        onClick={() => setConfirmAction({ action: act, kind: "approve" })}
                      >
                        <Check className="h-3.5 w-3.5" />
                        <span>Approve</span>
                      </Button>
                      <Button
                        size="sm"
                        variant="danger"
                        onClick={() => setConfirmAction({ action: act, kind: "reject" })}
                      >
                        <X className="h-3.5 w-3.5" />
                        <span>Reject</span>
                      </Button>
                    </>
                  )}
                  {(act.approval_status === "approved" || act.approval_status === "not_required") &&
                    act.execution_status !== "completed" &&
                    act.execution_status !== "uncertain" && (
                      <Button
                        size="sm"
                        onClick={() => setConfirmAction({ action: act, kind: "execute" })}
                      >
                        <Play className="h-3.5 w-3.5" />
                        <span>Execute</span>
                      </Button>
                    )}
                  {act.execution_status === "uncertain" && (
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        setReconcileTarget(act);
                        setReconcileOutcome("confirmed_success");
                        setReconcileNote("");
                      }}
                    >
                      Reconcile Outcome
                    </Button>
                  )}
                </div>
              </div>
            </Card>
          ))}
        </div>
      )}

      <Card>
        <div className="mb-3 flex items-center gap-2">
          <Bell className="h-4 w-4 text-tattva-accent" />
          <h2 className="text-sm font-semibold">Notifications ({notifs.length})</h2>
        </div>
        {notifs.length === 0 ? (
          <p className="text-xs text-tattva-muted">No active notifications.</p>
        ) : (
          <ul className="divide-y divide-tattva-border">
            {notifs.slice(0, 6).map((n) => (
              <li key={n.id} className="flex items-center justify-between gap-2 py-2.5 text-xs">
                <div>
                  <div className="font-semibold">{n.title}</div>
                  <div className="text-tattva-muted">{n.message}</div>
                </div>
                <div className="flex gap-1.5">
                  {!n.is_read && (
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() =>
                        void apiClient.markNotificationRead(n.id).then(() => {
                          void queryClient.invalidateQueries({ queryKey: ["notifications"] });
                        })
                      }
                    >
                      Mark Read
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() =>
                      void apiClient.dismissNotification(n.id).then(() => {
                        void queryClient.invalidateQueries({ queryKey: ["notifications"] });
                      })
                    }
                  >
                    Dismiss
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>

      {reconcileTarget && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
        >
          <div className="w-full max-w-md rounded-xl border border-tattva-border bg-tattva-surface p-6 shadow-xl">
            <h2 className="text-base font-semibold">Reconcile Uncertain Action</h2>
            <p className="mt-1 text-xs text-tattva-muted">
              Explicitly record verified outcome for &ldquo;{reconcileTarget.title}&rdquo;.
            </p>
            <div className="mt-3 space-y-3">
              <select
                aria-label="Reconciliation outcome"
                value={reconcileOutcome}
                onChange={(e) =>
                  setReconcileOutcome(
                    e.target.value as "confirmed_success" | "confirmed_failure" | "unresolved"
                  )
                }
                className="w-full rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
              >
                <option value="confirmed_success">Confirmed Success</option>
                <option value="confirmed_failure">Confirmed Failure</option>
                <option value="unresolved">Still Unresolved</option>
              </select>
              <input
                type="text"
                required
                value={reconcileNote}
                onChange={(e) => setReconcileNote(e.target.value)}
                placeholder="Verification note (required)..."
                className="w-full rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
              />
            </div>
            <div className="mt-4 flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setReconcileTarget(null)}>
                Cancel
              </Button>
              <Button
                disabled={!reconcileNote.trim()}
                onClick={() =>
                  void apiClient
                    .reconcileAction(reconcileTarget.id, reconcileOutcome, reconcileNote.trim())
                    .then(() => {
                      void queryClient.invalidateQueries({ queryKey: ["actions"] });
                      setReconcileTarget(null);
                      notify("Manual reconciliation recorded and audited.", "success");
                    })
                    .catch((err) => {
                      notify(err instanceof ApiClientError ? err.detail : "Reconciliation failed.", "error");
                    })
                }
              >
                Save Reconciliation
              </Button>
            </div>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={Boolean(confirmAction)}
        title={
          confirmAction?.kind === "approve"
            ? "Approve Action"
            : confirmAction?.kind === "reject"
            ? "Reject Action"
            : "Execute Approved Action"
        }
        description={
          confirmAction
            ? `Action "${confirmAction.action.title}" (Risk Level ${confirmAction.action.risk_level}, hash ${confirmAction.action.params_hash.slice(0, 10)}...).`
            : ""
        }
        confirmLabel={
          confirmAction?.kind === "approve"
            ? "Confirm Approval"
            : confirmAction?.kind === "reject"
            ? "Confirm Rejection"
            : "Execute Now"
        }
        danger={confirmAction?.kind === "reject"}
        loading={approvalMutation.isPending || executeMutation.isPending}
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => {
          if (!confirmAction) return;
          if (confirmAction.kind === "execute") {
            executeMutation.mutate(confirmAction.action.id);
          } else {
            approvalMutation.mutate({
              id: confirmAction.action.id,
              decision: confirmAction.kind,
            });
          }
        }}
      />
    </div>
  );
}
