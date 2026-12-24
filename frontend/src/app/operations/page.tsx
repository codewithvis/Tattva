"use client";

import React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, RefreshCw, ShieldAlert } from "lucide-react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import { useAppContext } from "@/components/providers";
import { Badge, Button, Card, EmptyState, ErrorState, LoadingState } from "@/components/ui/primitives";

export default function OperationsPage() {
  const { user, notify } = useAppContext();
  const queryClient = useQueryClient();

  const opsQuery = useQuery({
    queryKey: ["admin-operations"],
    enabled: user?.role === "admin",
    queryFn: ({ signal }) => apiClient.getAdminOperations(signal),
  });

  const retryMutation = useMutation({
    mutationFn: (jobId: string) => apiClient.retryDeadLetterJob(jobId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["admin-operations"] });
      notify("Dead-letter job re-queued for execution.", "success");
    },
    onError: (err) => notify(err instanceof ApiClientError ? err.detail : "Retry failed.", "error"),
  });

  if (user?.role !== "admin") {
    return (
      <EmptyState
        title="Administrator Access Required"
        description="Operational diagnostics, dead-letter queues, and scheduler controls are restricted to administrators."
      />
    );
  }

  const data = opsQuery.data;

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Operations Dashboard</h1>
          <p className="mt-1 text-sm text-tattva-muted">
            Scheduler heartbeat, worker leases, dead-letter queue, uncertain actions, and connectors.
          </p>
        </div>
        <Button variant="secondary" size="sm" onClick={() => void opsQuery.refetch()}>
          <RefreshCw className="h-3.5 w-3.5" />
          <span>Refresh</span>
        </Button>
      </div>

      {opsQuery.error && (
        <ErrorState
          message={opsQuery.error instanceof Error ? opsQuery.error.message : "Failed to load operations."}
          onRetry={() => void opsQuery.refetch()}
        />
      )}

      {opsQuery.isLoading || !data ? (
        <LoadingState label="Loading operational telemetry..." />
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Card>
              <div className="flex items-center gap-2 text-xs font-medium text-tattva-muted">
                <Activity className="h-3.5 w-3.5 text-tattva-accent" />
                <span>Scheduler Status</span>
              </div>
              <div className="mt-2 flex items-center gap-2">
                <Badge tone={data.scheduler.thread_alive ? "success" : "warning"}>
                  {data.scheduler.status}
                </Badge>
              </div>
            </Card>
            <Card>
              <div className="text-xs font-medium text-tattva-muted">Pending / Running Jobs</div>
              <div className="mt-2 text-2xl font-semibold">
                {(data.queue_counts.pending || 0) + (data.queue_counts.running || 0)}
              </div>
            </Card>
            <Card>
              <div className="text-xs font-medium text-tattva-muted">Dead-Letter Jobs</div>
              <div className="mt-2 text-2xl font-semibold">{data.dead_letter_jobs.length}</div>
            </Card>
            <Card>
              <div className="text-xs font-medium text-tattva-muted">Uncertain Actions</div>
              <div className="mt-2 text-2xl font-semibold">{data.uncertain_actions.length}</div>
            </Card>
          </div>

          <div className="grid gap-6 lg:grid-cols-2">
            <Card>
              <h2 className="mb-3 text-sm font-semibold">Dead-Letter Queue</h2>
              {data.dead_letter_jobs.length === 0 ? (
                <p className="text-xs text-tattva-muted">No dead-letter jobs.</p>
              ) : (
                <ul className="space-y-2 text-xs">
                  {data.dead_letter_jobs.map((j) => (
                    <li
                      key={j.id}
                      className="flex items-center justify-between gap-2 rounded-lg border border-tattva-border p-2.5"
                    >
                      <div>
                        <div className="font-semibold">
                          {j.job_type} ({j.attempts}/{j.max_attempts})
                        </div>
                        <div className="text-red-600 dark:text-red-400">{j.error_message}</div>
                      </div>
                      <Button
                        size="sm"
                        onClick={() => retryMutation.mutate(j.id)}
                        disabled={retryMutation.isPending}
                      >
                        Retry
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
            </Card>

            <Card>
              <h2 className="mb-3 text-sm font-semibold">Uncertain External Actions</h2>
              {data.uncertain_actions.length === 0 ? (
                <p className="text-xs text-tattva-muted">No unresolved uncertain actions.</p>
              ) : (
                <ul className="space-y-2 text-xs">
                  {data.uncertain_actions.map((a) => (
                    <li key={a.id} className="rounded-lg border border-tattva-border p-2.5">
                      <div className="flex items-center gap-1.5 font-semibold">
                        <ShieldAlert className="h-3.5 w-3.5 text-amber-600" />
                        <span>{a.title}</span>
                      </div>
                      <div className="mt-1 text-tattva-muted">{a.error_message}</div>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>

          <Card>
            <h2 className="mb-3 text-sm font-semibold">Connector Health ({data.connectors.length})</h2>
            {data.connectors.length === 0 ? (
              <p className="text-xs text-tattva-muted">No connectors registered across tenants.</p>
            ) : (
              <ul className="divide-y divide-tattva-border text-xs">
                {data.connectors.map((c) => (
                  <li key={c.id} className="flex items-center justify-between gap-2 py-2.5">
                    <div>
                      <div className="font-semibold">
                        {c.display_name} ({c.connector_type})
                      </div>
                      <div className="text-tattva-muted">{c.endpoint_url}</div>
                    </div>
                    <Badge tone={c.status === "connected" ? "success" : "danger"}>{c.status}</Badge>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </>
      )}
    </div>
  );
}
