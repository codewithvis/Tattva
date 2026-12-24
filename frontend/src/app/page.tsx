"use client";

import React from "react";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { ArrowRight, CheckSquare, Compass, FileText, MessageSquareText } from "lucide-react";
import { apiClient } from "@/lib/api-client";
import { useAppContext } from "@/components/providers";
import { Badge, Card, EmptyState, ErrorState, LoadingState } from "@/components/ui/primitives";

export default function HomePage() {
  const { user } = useAppContext();

  const convsQuery = useQuery({
    queryKey: ["conversations"],
    queryFn: ({ signal }) => apiClient.listConversations(5, signal),
  });
  const docsQuery = useQuery({
    queryKey: ["documents"],
    queryFn: ({ signal }) => apiClient.listDocuments(true, signal),
  });
  const situationsQuery = useQuery({
    queryKey: ["situations"],
    queryFn: ({ signal }) => apiClient.listSituations(signal),
  });
  const workflowsQuery = useQuery({
    queryKey: ["workflows"],
    queryFn: ({ signal }) => apiClient.listWorkflows(signal),
  });

  const isLoading =
    convsQuery.isLoading || docsQuery.isLoading || situationsQuery.isLoading || workflowsQuery.isLoading;
  const firstError =
    convsQuery.error || docsQuery.error || situationsQuery.error || workflowsQuery.error;

  const conversations = convsQuery.data || [];
  const documents = docsQuery.data?.documents || [];
  const situations = situationsQuery.data?.situations || [];
  const workflows = workflowsQuery.data?.workflows || [];
  const pendingWorkflows = workflows.filter((w) => w.status === "pending_approval");

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-end">
        <div>
          <p className="text-xs font-medium uppercase tracking-wider text-tattva-muted">
            Personal Intelligence OS
          </p>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight text-tattva-text">
            Welcome, {user?.display_name || user?.username}
          </h1>
          <p className="mt-1 text-sm text-tattva-muted">
            Workspace: <span className="font-mono text-xs">{user?.tenant_id}</span>
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Link
            href="/intelligence"
            className="inline-flex items-center gap-2 rounded-lg bg-tattva-accent px-4 py-2 text-sm font-medium text-tattva-accentFg hover:opacity-90"
          >
            <MessageSquareText className="h-4 w-4" />
            <span>Ask TATTVA</span>
          </Link>
          <Link
            href="/knowledge"
            className="inline-flex items-center gap-2 rounded-lg border border-tattva-border bg-tattva-surface px-4 py-2 text-sm font-medium text-tattva-text hover:bg-tattva-surfaceAlt"
          >
            <FileText className="h-4 w-4" />
            <span>Upload Document</span>
          </Link>
        </div>
      </div>

      {firstError && (
        <ErrorState
          message={firstError instanceof Error ? firstError.message : "Failed to load dashboard."}
          onRetry={() => {
            void convsQuery.refetch();
            void docsQuery.refetch();
            void situationsQuery.refetch();
            void workflowsQuery.refetch();
          }}
        />
      )}

      {isLoading ? (
        <LoadingState label="Loading your intelligence workspace..." />
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Card>
              <div className="text-xs font-medium text-tattva-muted">Conversations</div>
              <div className="mt-2 text-2xl font-semibold">{conversations.length}</div>
            </Card>
            <Card>
              <div className="text-xs font-medium text-tattva-muted">Knowledge Documents</div>
              <div className="mt-2 text-2xl font-semibold">{documents.length}</div>
            </Card>
            <Card>
              <div className="text-xs font-medium text-tattva-muted">Tracked Situations</div>
              <div className="mt-2 text-2xl font-semibold">{situations.length}</div>
            </Card>
            <Card>
              <div className="text-xs font-medium text-tattva-muted">Pending Workflows</div>
              <div className="mt-2 text-2xl font-semibold">{pendingWorkflows.length}</div>
            </Card>
          </div>

          <div className="grid gap-6 lg:grid-cols-2">
            <Card>
              <div className="mb-3 flex items-center justify-between">
                <h2 className="text-sm font-semibold">Recent Conversations</h2>
                <Link href="/intelligence" className="inline-flex items-center gap-1 text-xs text-tattva-accent hover:underline">
                  Open <ArrowRight className="h-3 w-3" />
                </Link>
              </div>
              {conversations.length === 0 ? (
                <EmptyState
                  title="No conversations yet"
                  description="Start an evidence-grounded conversation in Intelligence."
                />
              ) : (
                <ul className="divide-y divide-tattva-border">
                  {conversations.slice(0, 5).map((c) => (
                    <li key={c.id} className="flex items-center justify-between py-2.5 text-sm">
                      <Link href={`/intelligence?conv=${encodeURIComponent(c.id)}`} className="truncate font-medium hover:text-tattva-accent">
                        {c.title}
                      </Link>
                      <span className="shrink-0 text-xs text-tattva-muted">
                        {new Date(c.updated_at).toLocaleDateString()}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </Card>

            <Card>
              <div className="mb-3 flex items-center justify-between">
                <h2 className="text-sm font-semibold">Recent Documents</h2>
                <Link href="/knowledge" className="inline-flex items-center gap-1 text-xs text-tattva-accent hover:underline">
                  Manage <ArrowRight className="h-3 w-3" />
                </Link>
              </div>
              {documents.length === 0 ? (
                <EmptyState
                  title="No documents indexed"
                  description="Upload a PDF in Knowledge to index it privately with lineage tracking."
                />
              ) : (
                <ul className="divide-y divide-tattva-border">
                  {documents.slice(0, 5).map((d) => (
                    <li key={d.id} className="flex items-center justify-between gap-2 py-2.5 text-sm">
                      <span className="truncate font-medium">{d.document_name}</span>
                      <Badge tone={d.scope === "public" ? "success" : "info"}>{d.scope}</Badge>
                    </li>
                  ))}
                </ul>
              )}
            </Card>

            <Card>
              <div className="mb-3 flex items-center justify-between">
                <h2 className="flex items-center gap-2 text-sm font-semibold">
                  <Compass className="h-4 w-4 text-tattva-accent" />
                  Active Situations
                </h2>
                <Link href="/situations" className="inline-flex items-center gap-1 text-xs text-tattva-accent hover:underline">
                  View all <ArrowRight className="h-3 w-3" />
                </Link>
              </div>
              {situations.length === 0 ? (
                <EmptyState
                  title="No active situations"
                  description="Situations detected from your queries and documents appear here."
                />
              ) : (
                <ul className="space-y-2">
                  {situations.slice(0, 4).map((s) => (
                    <li key={s.id} className="rounded-lg border border-tattva-border p-3 text-sm">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium">{s.title || s.id}</span>
                        <Badge tone="info">{s.status}</Badge>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </Card>

            <Card>
              <div className="mb-3 flex items-center justify-between">
                <h2 className="flex items-center gap-2 text-sm font-semibold">
                  <CheckSquare className="h-4 w-4 text-tattva-accent" />
                  Pending Workflows
                </h2>
                <Link href="/workflows" className="inline-flex items-center gap-1 text-xs text-tattva-accent hover:underline">
                  Review <ArrowRight className="h-3 w-3" />
                </Link>
              </div>
              {pendingWorkflows.length === 0 ? (
                <EmptyState
                  title="No pending approvals"
                  description="Consequential workflow actions awaiting your confirmation will appear here."
                />
              ) : (
                <ul className="space-y-2">
                  {pendingWorkflows.slice(0, 4).map((w) => (
                    <li key={w.id} className="rounded-lg border border-tattva-border p-3 text-sm">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium">{w.title || w.id}</span>
                        <Badge tone="warning">Pending Approval</Badge>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
