"use client";

import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Edit3, Eye, Plus, Search, ShieldAlert, Trash2, X } from "lucide-react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import { MemoryRecord } from "@/lib/types";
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

const CATEGORIES = [
  "identity",
  "preferences",
  "goals",
  "responsibilities",
  "relationships",
  "projects",
  "events",
  "commitments",
  "patterns",
  "instructions",
  "historical",
  "temporary",
  "context",
];

export default function MemoryPage() {
  const queryClient = useQueryClient();
  const { notify } = useAppContext();

  const [searchQ, setSearchQ] = useState("");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");

  const [newContent, setNewContent] = useState("");
  const [newCategory, setNewCategory] = useState("preferences");
  const [newType, setNewType] = useState<"explicit" | "candidate">("explicit");
  const [newSensitivity, setNewSensitivity] = useState<"standard" | "sensitive">("standard");
  const [newValidUntil, setNewValidUntil] = useState("");

  const [deleteDialog, setDeleteDialog] = useState<{
    mem: MemoryRecord;
    mode: "standard" | "privacy";
  } | null>(null);
  const [correctTarget, setCorrectTarget] = useState<MemoryRecord | null>(null);
  const [correctedText, setCorrectedText] = useState("");
  const [provenanceId, setProvenanceId] = useState<string | null>(null);

  const memoriesQuery = useQuery({
    queryKey: ["memories", searchQ, categoryFilter, statusFilter],
    queryFn: ({ signal }) =>
      apiClient.listMemories(
        {
          q: searchQ || undefined,
          category: categoryFilter || undefined,
          status: statusFilter || undefined,
        },
        signal
      ),
  });

  const provenanceQuery = useQuery({
    queryKey: ["memory-provenance", provenanceId],
    enabled: Boolean(provenanceId),
    queryFn: ({ signal }) => apiClient.getMemoryProvenance(provenanceId!, signal),
  });

  const createMutation = useMutation({
    mutationFn: () =>
      apiClient.createMemory({
        content: newContent.trim(),
        category: newCategory,
        memory_type: newType,
        sensitivity: newSensitivity,
        valid_until: newValidUntil.trim(),
      }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["memories"] });
      setNewContent("");
      setNewValidUntil("");
      notify("Memory saved with governance metadata.", "success");
    },
    onError: (err) => {
      notify(err instanceof ApiClientError ? err.detail : "Failed to save memory.", "error");
    },
  });

  const confirmMutation = useMutation({
    mutationFn: (id: string) => apiClient.confirmMemory(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["memories"] });
      notify("Candidate memory confirmed.", "success");
    },
    onError: (err) => notify(err instanceof ApiClientError ? err.detail : "Confirm failed.", "error"),
  });

  const rejectMutation = useMutation({
    mutationFn: (id: string) => apiClient.rejectMemory(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["memories"] });
      notify("Candidate memory rejected.", "info");
    },
    onError: (err) => notify(err instanceof ApiClientError ? err.detail : "Reject failed.", "error"),
  });

  const correctMutation = useMutation({
    mutationFn: () => apiClient.correctMemory(correctTarget!.id, correctedText.trim(), true),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["memories"] });
      setCorrectTarget(null);
      setCorrectedText("");
      notify("Memory corrected; previous value preserved as superseded history.", "success");
    },
    onError: (err) => notify(err instanceof ApiClientError ? err.detail : "Correction failed.", "error"),
  });

  const deleteMutation = useMutation({
    mutationFn: ({ id, mode }: { id: string; mode: "standard" | "privacy" }) =>
      apiClient.deleteMemory(id, mode),
    onSuccess: (_, vars) => {
      void queryClient.invalidateQueries({ queryKey: ["memories"] });
      setDeleteDialog(null);
      notify(
        vars.mode === "privacy" ? "Privacy deletion completed." : "Memory deleted.",
        "info"
      );
    },
    onError: (err) => {
      notify(err instanceof ApiClientError ? err.detail : "Failed to delete memory.", "error");
    },
  });

  const memories = memoriesQuery.data?.memories || [];
  const confirmedCount = memories.filter((m) => m.governance_status === "confirmed").length;
  const candidateCount = memories.filter((m) => m.governance_status === "candidate").length;
  const historicalCount = memories.filter(
    (m) => m.governance_status === "superseded" || m.governance_status === "expired"
  ).length;
  const todayStr = new Date().toISOString().slice(0, 10);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Governed Memory</h1>
        <p className="mt-1 text-sm text-tattva-muted">
          User-controlled contextual intelligence with provenance, temporal validity, and history preservation.
        </p>
      </div>

      <div className="grid gap-4 sm:grid-cols-3">
        <Card>
          <div className="text-xs font-medium text-tattva-muted">Confirmed Active</div>
          <div className="mt-1 text-2xl font-semibold">{confirmedCount}</div>
        </Card>
        <Card>
          <div className="text-xs font-medium text-tattva-muted">Candidate Review</div>
          <div className="mt-1 text-2xl font-semibold">{candidateCount}</div>
        </Card>
        <Card>
          <div className="text-xs font-medium text-tattva-muted">Superseded / Historical</div>
          <div className="mt-1 text-2xl font-semibold">{historicalCount}</div>
        </Card>
      </div>

      <Card>
        <h2 className="mb-3 text-sm font-semibold">Add Explicit or Candidate Memory</h2>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (!newContent.trim() || createMutation.isPending) return;
            createMutation.mutate();
          }}
          className="grid gap-3 md:grid-cols-4"
        >
          <input
            type="text"
            required
            value={newContent}
            onChange={(e) => setNewContent(e.target.value)}
            placeholder="e.g. I live in Gurugram, Haryana and prefer English."
            className="rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm md:col-span-2"
          />
          <select
            aria-label="Memory category"
            value={newCategory}
            onChange={(e) => setNewCategory(e.target.value)}
            className="rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
          >
            {CATEGORIES.map((cat) => (
              <option key={cat} value={cat}>
                {cat}
              </option>
            ))}
          </select>
          <div className="flex gap-2">
            <select
              aria-label="Memory type"
              value={newType}
              onChange={(e) => setNewType(e.target.value as "explicit" | "candidate")}
              className="flex-1 rounded-lg border border-tattva-border bg-tattva-bg px-2.5 py-2 text-sm"
            >
              <option value="explicit">Explicit</option>
              <option value="candidate">Candidate</option>
            </select>
            <select
              aria-label="Sensitivity"
              value={newSensitivity}
              onChange={(e) => setNewSensitivity(e.target.value as "standard" | "sensitive")}
              className="flex-1 rounded-lg border border-tattva-border bg-tattva-bg px-2.5 py-2 text-sm"
            >
              <option value="standard">Standard</option>
              <option value="sensitive">Sensitive</option>
            </select>
          </div>
          <input
            type="date"
            aria-label="Valid until date"
            value={newValidUntil}
            onChange={(e) => setNewValidUntil(e.target.value)}
            className="rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
          />
          <Button type="submit" disabled={createMutation.isPending || !newContent.trim()}>
            <Plus className="h-4 w-4" />
            <span>{createMutation.isPending ? "Saving..." : "Save Memory"}</span>
          </Button>
        </form>
      </Card>

      <Card className="flex flex-wrap items-center gap-3 p-4">
        <div className="relative flex-1 min-w-[200px]">
          <Search className="absolute left-3 top-2.5 h-4 w-4 text-tattva-muted" />
          <input
            type="text"
            aria-label="Search memories"
            value={searchQ}
            onChange={(e) => setSearchQ(e.target.value)}
            placeholder="Search memories..."
            className="w-full rounded-lg border border-tattva-border bg-tattva-bg py-2 pl-9 pr-3 text-sm"
          />
        </div>
        <select
          aria-label="Filter by category"
          value={categoryFilter}
          onChange={(e) => setCategoryFilter(e.target.value)}
          className="rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
        >
          <option value="">All Categories</option>
          {CATEGORIES.map((cat) => (
            <option key={cat} value={cat}>
              {cat}
            </option>
          ))}
        </select>
        <select
          aria-label="Filter by status"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="rounded-lg border border-tattva-border bg-tattva-bg px-3 py-2 text-sm"
        >
          <option value="">All Statuses</option>
          <option value="confirmed">Confirmed</option>
          <option value="candidate">Candidate</option>
          <option value="superseded">Superseded</option>
          <option value="expired">Expired</option>
        </select>
      </Card>

      {memoriesQuery.error && (
        <ErrorState
          message={memoriesQuery.error instanceof Error ? memoriesQuery.error.message : "Failed to load memories."}
          onRetry={() => void memoriesQuery.refetch()}
        />
      )}

      {memoriesQuery.isLoading ? (
        <LoadingState label="Loading governed memories..." />
      ) : memories.length === 0 ? (
        <EmptyState
          title="No matching memories"
          description="Add an explicit memory above or adjust your search filters."
        />
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {memories.map((m) => {
            const isInferred = m.memory_type === "derived" || m.source_type === "inferred";
            const isExpired = Boolean(m.valid_until && m.valid_until < todayStr);
            return (
              <Card key={m.id} className="flex flex-col justify-between gap-3">
                <div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge tone="info">{m.category || "context"}</Badge>
                    <Badge
                      tone={
                        m.governance_status === "confirmed"
                          ? "success"
                          : m.governance_status === "candidate"
                          ? "warning"
                          : "neutral"
                      }
                    >
                      {m.governance_status || "confirmed"}
                    </Badge>
                    <Badge tone={isInferred ? "warning" : "neutral"}>
                      {isInferred ? "Inferred" : "User-provided"}
                    </Badge>
                    {m.sensitivity && m.sensitivity !== "standard" && (
                      <Badge tone="danger">{m.sensitivity}</Badge>
                    )}
                    {isExpired && <Badge tone="warning">Expired ({m.valid_until})</Badge>}
                  </div>
                  <p className="mt-3 text-sm leading-relaxed text-tattva-text">{m.content}</p>
                  {m.valid_from && (
                    <p className="mt-1 text-xs text-tattva-muted">
                      Valid from {m.valid_from}
                      {m.valid_until ? ` until ${m.valid_until}` : ""}
                    </p>
                  )}
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-tattva-border pt-3">
                  <div className="flex flex-wrap gap-1.5">
                    {m.governance_status === "candidate" && (
                      <>
                        <Button
                          size="sm"
                          onClick={() => confirmMutation.mutate(m.id)}
                          disabled={confirmMutation.isPending}
                        >
                          <Check className="h-3.5 w-3.5" />
                          <span>Confirm</span>
                        </Button>
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() => rejectMutation.mutate(m.id)}
                          disabled={rejectMutation.isPending}
                        >
                          <X className="h-3.5 w-3.5" />
                          <span>Reject</span>
                        </Button>
                      </>
                    )}
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        setCorrectTarget(m);
                        setCorrectedText(m.content);
                      }}
                    >
                      <Edit3 className="h-3.5 w-3.5" />
                      <span>Correct</span>
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => setProvenanceId(m.id)}>
                      <Eye className="h-3.5 w-3.5" />
                      <span>Provenance</span>
                    </Button>
                  </div>

                  <div className="flex gap-1.5">
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => setDeleteDialog({ mem: m, mode: "standard" })}
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </Button>
                    <Button
                      size="sm"
                      variant="danger"
                      onClick={() => setDeleteDialog({ mem: m, mode: "privacy" })}
                    >
                      <ShieldAlert className="h-3.5 w-3.5" />
                    </Button>
                  </div>
                </div>
              </Card>
            );
          })}
        </div>
      )}

      {correctTarget && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
        >
          <div className="w-full max-w-md rounded-xl border border-tattva-border bg-tattva-surface p-6 shadow-xl">
            <h2 className="text-base font-semibold">Correct Memory (Preserves History)</h2>
            <p className="mt-1 text-xs text-tattva-muted">
              The previous fact will be marked superseded so historical truth is never lost.
            </p>
            <textarea
              rows={3}
              value={correctedText}
              onChange={(e) => setCorrectedText(e.target.value)}
              className="mt-3 w-full rounded-lg border border-tattva-border bg-tattva-bg p-2.5 text-sm"
            />
            <div className="mt-4 flex justify-end gap-2">
              <Button variant="secondary" onClick={() => setCorrectTarget(null)}>
                Cancel
              </Button>
              <Button
                onClick={() => correctMutation.mutate()}
                disabled={correctMutation.isPending || !correctedText.trim()}
              >
                {correctMutation.isPending ? "Saving..." : "Save Correction"}
              </Button>
            </div>
          </div>
        </div>
      )}

      {provenanceId && (
        <div
          role="dialog"
          aria-modal="true"
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
        >
          <div className="w-full max-w-lg rounded-xl border border-tattva-border bg-tattva-surface p-6 shadow-xl">
            <div className="flex items-center justify-between">
              <h2 className="text-base font-semibold">Memory Provenance & Lineage</h2>
              <Button size="sm" variant="ghost" onClick={() => setProvenanceId(null)}>
                Close
              </Button>
            </div>
            {provenanceQuery.isLoading ? (
              <LoadingState label="Loading provenance..." />
            ) : provenanceQuery.data ? (
              <div className="mt-3 space-y-2 text-xs">
                <div>
                  <strong>Source Type:</strong> {provenanceQuery.data.memory.source_type || "user"}
                </div>
                {provenanceQuery.data.memory.source_ref && (
                  <div>
                    <strong>Source Ref:</strong> {provenanceQuery.data.memory.source_ref}
                  </div>
                )}
                <div>
                  <strong>Lineage Edges:</strong> {provenanceQuery.data.lineage_edges.length}
                </div>
                <div>
                  <strong>Context Graph Edges:</strong> {provenanceQuery.data.context_edges.length}
                </div>
              </div>
            ) : null}
          </div>
        </div>
      )}

      <ConfirmDialog
        open={Boolean(deleteDialog)}
        title={
          deleteDialog?.mode === "privacy" ? "Confirm Privacy Deletion" : "Delete Memory"
        }
        description={
          deleteDialog?.mode === "privacy"
            ? "Privacy deletion removes this memory, any derived/superseded copies, context graph edges, and sharing permissions."
            : "Permanently remove this memory item?"
        }
        confirmLabel={deleteDialog?.mode === "privacy" ? "Privacy Delete" : "Delete"}
        danger
        loading={deleteMutation.isPending}
        onCancel={() => setDeleteDialog(null)}
        onConfirm={() => {
          if (deleteDialog) {
            deleteMutation.mutate({ id: deleteDialog.mem.id, mode: deleteDialog.mode });
          }
        }}
      />
    </div>
  );
}
