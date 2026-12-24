"use client";

import React, { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, ShieldAlert, Trash2, Upload } from "lucide-react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import { DocumentRecord } from "@/lib/types";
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

export default function KnowledgePage() {
  const queryClient = useQueryClient();
  const { user, notify } = useAppContext();
  const [selectedDocId, setSelectedDocId] = useState<string | null>(null);
  const [deleteDialog, setDeleteDialog] = useState<{
    doc: DocumentRecord;
    mode: "standard" | "privacy";
  } | null>(null);

  const docsQuery = useQuery({
    queryKey: ["documents"],
    queryFn: ({ signal }) => apiClient.listDocuments(true, signal),
  });

  const jobsQuery = useQuery({
    queryKey: ["document-jobs"],
    queryFn: ({ signal }) => apiClient.listJobs(signal),
  });

  const analysisQuery = useQuery({
    queryKey: ["document-analysis", selectedDocId],
    enabled: Boolean(selectedDocId),
    queryFn: ({ signal }) => apiClient.getDocumentAnalysis(selectedDocId!, signal),
  });

  const uploadMutation = useMutation({
    mutationFn: (file: File) => apiClient.uploadDocument(file, "private", false),
    onSuccess: (res) => {
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: ["document-jobs"] });
      setSelectedDocId(res.document.id);
      notify(`Uploaded and indexed "${res.document.document_name}".`, "success");
    },
    onError: (err) => {
      notify(err instanceof ApiClientError ? err.detail : "PDF upload failed.", "error");
    },
  });

  const deleteMutation = useMutation({
    mutationFn: ({ docId, mode }: { docId: string; mode: "standard" | "privacy" }) =>
      apiClient.deleteDocument(docId, mode),
    onSuccess: (_, vars) => {
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: ["document-jobs"] });
      if (selectedDocId === vars.docId) setSelectedDocId(null);
      setDeleteDialog(null);
      notify(
        vars.mode === "privacy"
          ? "Privacy deletion verified and completed."
          : "Document deleted.",
        "success"
      );
    },
    onError: (err) => {
      notify(err instanceof ApiClientError ? err.detail : "Document deletion failed.", "error");
    },
  });

  const documents = docsQuery.data?.documents || [];
  const jobs = jobsQuery.data?.jobs || [];

  return (
    <div className="space-y-6">
      <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Knowledge</h1>
          <p className="mt-1 text-sm text-tattva-muted">
            Upload PDFs, inspect extracted intelligence, and manage standard or privacy deletion.
          </p>
        </div>

        <label className="inline-flex cursor-pointer items-center gap-2 rounded-lg bg-tattva-accent px-4 py-2 text-sm font-medium text-tattva-accentFg hover:opacity-90">
          <Upload className="h-4 w-4" />
          <span>{uploadMutation.isPending ? "Uploading & Indexing..." : "Upload PDF"}</span>
          <input
            type="file"
            accept=".pdf,application/pdf"
            className="hidden"
            disabled={uploadMutation.isPending}
            onChange={(e) => {
              const file = e.target.files?.[0];
              if (file) uploadMutation.mutate(file);
              e.currentTarget.value = "";
            }}
          />
        </label>
      </div>

      {docsQuery.error && (
        <ErrorState
          message={docsQuery.error instanceof Error ? docsQuery.error.message : "Failed to load documents."}
          onRetry={() => void docsQuery.refetch()}
        />
      )}

      <div className="grid gap-6 lg:grid-cols-[1.2fr_1fr]">
        <Card>
          <h2 className="mb-3 text-sm font-semibold">Documents</h2>
          {docsQuery.isLoading ? (
            <LoadingState label="Loading documents..." />
          ) : documents.length === 0 ? (
            <EmptyState
              title="No documents yet"
              description="Upload a PDF above to extract dates, obligations, and vector embeddings."
            />
          ) : (
            <ul className="divide-y divide-tattva-border">
              {documents.map((doc) => {
                const isOwner = doc.owner_id === user?.user_id;
                return (
                  <li key={doc.id} className="flex flex-wrap items-center justify-between gap-2 py-3">
                    <button
                      type="button"
                      onClick={() => setSelectedDocId(doc.id)}
                      className="flex min-w-0 flex-1 items-center gap-2 text-left hover:text-tattva-accent"
                    >
                      <FileText className="h-4 w-4 shrink-0 text-tattva-accent" />
                      <div className="min-w-0">
                        <div className="truncate text-sm font-medium">{doc.document_name}</div>
                        <div className="text-xs text-tattva-muted">
                          {doc.category} · {doc.jurisdiction}
                        </div>
                      </div>
                    </button>
                    <div className="flex items-center gap-1.5">
                      <Badge tone={doc.scope === "public" ? "success" : "info"}>{doc.scope}</Badge>
                      {isOwner && (
                        <>
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => setDeleteDialog({ doc, mode: "standard" })}
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                            <span>Delete</span>
                          </Button>
                          <Button
                            size="sm"
                            variant="danger"
                            onClick={() => setDeleteDialog({ doc, mode: "privacy" })}
                          >
                            <ShieldAlert className="h-3.5 w-3.5" />
                            <span>Privacy Delete</span>
                          </Button>
                        </>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        <div className="space-y-6">
          <Card>
            <h2 className="mb-3 text-sm font-semibold">Document Intelligence</h2>
            {!selectedDocId ? (
              <EmptyState
                title="Select a document"
                description="Choose any document on the left to inspect its extracted dates and summary."
              />
            ) : analysisQuery.isLoading ? (
              <LoadingState label="Loading analysis..." />
            ) : analysisQuery.error ? (
              <ErrorState
                message={
                  analysisQuery.error instanceof Error
                    ? analysisQuery.error.message
                    : "Failed to load analysis."
                }
              />
            ) : analysisQuery.data ? (
              <div className="space-y-3 text-sm">
                <div className="font-semibold">{analysisQuery.data.document_name}</div>
                <div className="flex flex-wrap gap-2">
                  <Badge tone="info">Category: {analysisQuery.data.category}</Badge>
                  {analysisQuery.data.expiry_date && (
                    <Badge tone="warning">Expiry: {analysisQuery.data.expiry_date}</Badge>
                  )}
                  {analysisQuery.data.effective_date && (
                    <Badge tone="success">Effective: {analysisQuery.data.effective_date}</Badge>
                  )}
                </div>
                {typeof analysisQuery.data.analysis?.summary === "string" && (
                  <p className="text-xs leading-relaxed text-tattva-muted">
                    {analysisQuery.data.analysis.summary}
                  </p>
                )}
              </div>
            ) : null}
          </Card>

          <Card>
            <h2 className="mb-3 text-sm font-semibold">Background Jobs</h2>
            {jobs.length === 0 ? (
              <p className="text-xs text-tattva-muted">No background jobs recorded yet.</p>
            ) : (
              <ul className="space-y-2 text-xs">
                {jobs.slice(0, 6).map((job) => (
                  <li
                    key={job.id}
                    className="flex items-center justify-between rounded-lg border border-tattva-border p-2.5"
                  >
                    <div>
                      <div className="font-medium">{job.job_type}</div>
                      {job.error_message && (
                        <div className="text-red-600 dark:text-red-400">{job.error_message}</div>
                      )}
                    </div>
                    <Badge
                      tone={
                        job.status === "completed"
                          ? "success"
                          : job.status === "failed"
                          ? "danger"
                          : "warning"
                      }
                    >
                      {job.status}
                    </Badge>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>
      </div>

      <ConfirmDialog
        open={Boolean(deleteDialog)}
        title={
          deleteDialog?.mode === "privacy"
            ? "Confirm Privacy Deletion"
            : "Confirm Standard Deletion"
        }
        description={
          deleteDialog?.mode === "privacy"
            ? `Privacy deletion permanently removes "${deleteDialog.doc.document_name}", its vectors, graph edges, and derived records/segments. Unrelated records are preserved.`
            : `Remove "${deleteDialog?.doc.document_name}" and its directly associated index records?`
        }
        confirmLabel={
          deleteDialog?.mode === "privacy" ? "Execute Privacy Deletion" : "Delete Document"
        }
        danger
        loading={deleteMutation.isPending}
        onCancel={() => setDeleteDialog(null)}
        onConfirm={() => {
          if (deleteDialog) {
            deleteMutation.mutate({
              docId: deleteDialog.doc.id,
              mode: deleteDialog.mode,
            });
          }
        }}
      />
    </div>
  );
}
