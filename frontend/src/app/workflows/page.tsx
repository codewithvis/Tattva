"use client";

import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ChevronDown, ChevronUp, X } from "lucide-react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import { WorkflowRecord, WorkflowTaskRecord } from "@/lib/types";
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

function WorkflowTasksPanel({ workflowId }: { workflowId: string }) {
  const queryClient = useQueryClient();
  const { notify } = useAppContext();

  const tasksQuery = useQuery({
    queryKey: ["workflow-tasks", workflowId],
    queryFn: ({ signal }) => apiClient.listWorkflowTasks(workflowId, signal),
  });

  const approveTaskMut = useMutation({
    mutationFn: (taskId: string) => apiClient.approveWorkflowTask(taskId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["workflow-tasks", workflowId] });
      notify("Task step approved.", "success");
    },
    onError: (err) => notify(err instanceof ApiClientError ? err.detail : "Task approval failed.", "error"),
  });

  const statusMut = useMutation({
    mutationFn: ({ taskId, status }: { taskId: string; status: "in_progress" | "completed" }) =>
      apiClient.updateWorkflowTaskStatus(taskId, status),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["workflow-tasks", workflowId] });
      notify("Task status updated.", "success");
    },
    onError: (err) => notify(err instanceof ApiClientError ? err.detail : "Task update blocked.", "error"),
  });

  const tasks: WorkflowTaskRecord[] = tasksQuery.data?.tasks || [];
  if (tasksQuery.isLoading) return <LoadingState label="Loading workflow steps..." />;
  if (tasks.length === 0) return <p className="text-xs text-tattva-muted">No individual task steps.</p>;

  return (
    <ul className="mt-3 space-y-2 border-t border-tattva-border pt-3 text-xs">
      {tasks.map((t) => (
        <li
          key={t.id}
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-tattva-border bg-tattva-surfaceAlt/40 p-2.5"
        >
          <div>
            <div className="font-semibold">
              Step {t.step_order}: {t.title}
            </div>
            <div className="mt-0.5 flex flex-wrap gap-1.5">
              <Badge tone={t.status === "completed" ? "success" : "info"}>{t.status}</Badge>
              {Boolean(t.requires_approval) && (
                <Badge tone={t.approved_by_user ? "success" : "warning"}>
                  {t.approved_by_user ? "Step Approved" : "Approval Required"}
                </Badge>
              )}
            </div>
          </div>
          <div className="flex gap-1.5">
            {Boolean(t.requires_approval) && !t.approved_by_user && (
              <Button size="sm" variant="secondary" onClick={() => approveTaskMut.mutate(t.id)}>
                Approve Step
              </Button>
            )}
            {t.status !== "completed" && (
              <Button
                size="sm"
                onClick={() => statusMut.mutate({ taskId: t.id, status: "completed" })}
              >
                Complete Step
              </Button>
            )}
          </div>
        </li>
      ))}
    </ul>
  );
}

export default function WorkflowsPage() {
  const queryClient = useQueryClient();
  const { notify } = useAppContext();
  const [expandedWf, setExpandedWf] = useState<string | null>(null);
  const [actionDialog, setActionDialog] = useState<{
    workflow: WorkflowRecord;
    action: "approve" | "reject";
  } | null>(null);

  const workflowsQuery = useQuery({
    queryKey: ["workflows"],
    queryFn: ({ signal }) => apiClient.listWorkflows(signal),
  });

  const actionMutation = useMutation({
    mutationFn: ({ id, action }: { id: string; action: "approve" | "reject" }) =>
      action === "approve" ? apiClient.approveWorkflow(id) : apiClient.rejectWorkflow(id),
    onSuccess: (_, vars) => {
      void queryClient.invalidateQueries({ queryKey: ["workflows"] });
      setActionDialog(null);
      notify(
        vars.action === "approve" ? "Workflow approved." : "Workflow rejected.",
        vars.action === "approve" ? "success" : "info"
      );
    },
    onError: (err) => {
      notify(err instanceof ApiClientError ? err.detail : "Workflow update failed.", "error");
    },
  });

  const workflows = workflowsQuery.data?.workflows || [];

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Workflows</h1>
        <p className="mt-1 text-sm text-tattva-muted">
          Multi-step action plans with dependency enforcement and step-level approvals.
        </p>
      </div>

      {workflowsQuery.error && (
        <ErrorState
          message={workflowsQuery.error instanceof Error ? workflowsQuery.error.message : "Failed to load workflows."}
          onRetry={() => void workflowsQuery.refetch()}
        />
      )}

      {workflowsQuery.isLoading ? (
        <LoadingState label="Loading workflows..." />
      ) : workflows.length === 0 ? (
        <EmptyState
          title="No workflows yet"
          description="Proposed action plans and approval requests appear here."
        />
      ) : (
        <div className="space-y-3">
          {workflows.map((w) => {
            const tone =
              w.status === "approved" || w.status === "completed"
                ? "success"
                : w.status === "rejected"
                ? "danger"
                : "warning";
            const isExpanded = expandedWf === w.id;
            return (
              <Card key={w.id}>
                <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <span className="text-sm font-semibold">{String(w.title || w.id)}</span>
                      <Badge tone={tone}>{w.status}</Badge>
                    </div>
                    {w.description && (
                      <p className="text-xs text-tattva-muted">{String(w.description)}</p>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => setExpandedWf(isExpanded ? null : w.id)}
                    >
                      <span>{isExpanded ? "Hide Steps" : "View Steps"}</span>
                      {isExpanded ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
                    </Button>
                    {w.status === "pending_approval" && (
                      <>
                        <Button
                          size="sm"
                          onClick={() => setActionDialog({ workflow: w, action: "approve" })}
                        >
                          <Check className="h-3.5 w-3.5" />
                          <span>Approve</span>
                        </Button>
                        <Button
                          size="sm"
                          variant="danger"
                          onClick={() => setActionDialog({ workflow: w, action: "reject" })}
                        >
                          <X className="h-3.5 w-3.5" />
                          <span>Reject</span>
                        </Button>
                      </>
                    )}
                  </div>
                </div>
                {isExpanded && <WorkflowTasksPanel workflowId={w.id} />}
              </Card>
            );
          })}
        </div>
      )}

      <ConfirmDialog
        open={Boolean(actionDialog)}
        title={
          actionDialog?.action === "approve" ? "Approve Workflow" : "Reject Workflow"
        }
        description={
          actionDialog?.action === "approve"
            ? `Confirm approval for "${actionDialog.workflow.title || actionDialog.workflow.id}"?`
            : `Confirm rejection for "${actionDialog?.workflow.title || actionDialog?.workflow.id}"?`
        }
        confirmLabel={actionDialog?.action === "approve" ? "Approve" : "Reject"}
        danger={actionDialog?.action === "reject"}
        loading={actionMutation.isPending}
        onCancel={() => setActionDialog(null)}
        onConfirm={() => {
          if (actionDialog) {
            actionMutation.mutate({
              id: actionDialog.workflow.id,
              action: actionDialog.action,
            });
          }
        }}
      />
    </div>
  );
}
