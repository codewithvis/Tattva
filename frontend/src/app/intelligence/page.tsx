"use client";

import React, { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Send, Trash2 } from "lucide-react";
import { apiClient, ApiClientError } from "@/lib/api-client";
import { AskResponse, Message } from "@/lib/types";
import { useAppContext } from "@/components/providers";
import { CitationsPanel } from "@/components/citations-panel";
import {
  Badge,
  Button,
  Card,
  ConfirmDialog,
  EmptyState,
  ErrorState,
  LoadingState,
} from "@/components/ui/primitives";

export default function IntelligencePage() {
  const queryClient = useQueryClient();
  const { notify } = useAppContext();
  const [selectedConvId, setSelectedConvId] = useState<string | null>(null);
  const [question, setQuestion] = useState("");
  const [includePrivate, setIncludePrivate] = useState(true);
  const [lastAskMeta, setLastAskMeta] = useState<Record<number, AskResponse>>({});
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);
  const askAbortRef = useRef<AbortController | null>(null);

  const convsQuery = useQuery({
    queryKey: ["conversations"],
    queryFn: ({ signal }) => apiClient.listConversations(50, signal),
  });

  useEffect(() => {
    if (!selectedConvId && convsQuery.data && convsQuery.data.length > 0) {
      setSelectedConvId(convsQuery.data[0].id);
    }
  }, [convsQuery.data, selectedConvId]);

  const threadQuery = useQuery({
    queryKey: ["conversation", selectedConvId],
    enabled: Boolean(selectedConvId),
    queryFn: ({ signal }) => apiClient.getConversation(selectedConvId!, signal),
  });

  const createConvMutation = useMutation({
    mutationFn: () => apiClient.createConversation("New Intelligence Session"),
    onSuccess: (conv) => {
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
      setSelectedConvId(conv.id);
      notify("Created new conversation.", "success");
    },
    onError: (err) => {
      notify(err instanceof ApiClientError ? err.detail : "Failed to create conversation.", "error");
    },
  });

  const deleteConvMutation = useMutation({
    mutationFn: (convId: string) => apiClient.deleteConversation(convId),
    onSuccess: (_, convId) => {
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
      if (selectedConvId === convId) setSelectedConvId(null);
      setDeleteTarget(null);
      notify("Conversation deleted.", "info");
    },
    onError: (err) => {
      notify(err instanceof ApiClientError ? err.detail : "Failed to delete conversation.", "error");
    },
  });

  const askMutation = useMutation({
    mutationFn: async (promptText: string) => {
      askAbortRef.current?.abort();
      const ctrl = new AbortController();
      askAbortRef.current = ctrl;
      return apiClient.ask(
        {
          question: promptText,
          conversation_id: selectedConvId,
          include_private_docs: includePrivate,
          persist_turn: true,
        },
        ctrl.signal
      );
    },
    onSuccess: (res) => {
      setQuestion("");
      if (res.conversation_id) {
        setSelectedConvId(res.conversation_id);
        void queryClient.invalidateQueries({ queryKey: ["conversation", res.conversation_id] });
      }
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
      setLastAskMeta((prev) => ({ ...prev, [Date.now()]: res }));
    },
    onError: (err) => {
      if (err instanceof DOMException && err.name === "AbortError") return;
      notify(err instanceof ApiClientError ? err.detail : "Query failed.", "error");
    },
  });

  const messages: Message[] = threadQuery.data?.messages || [];
  const latestMeta = Object.values(lastAskMeta).at(-1);

  return (
    <div className="grid gap-6 lg:grid-cols-[260px_1fr]">
      <Card className="flex flex-col gap-3 p-4">
        <div className="flex items-center justify-between">
          <h1 className="text-sm font-semibold">Conversations</h1>
          <Button
            size="sm"
            onClick={() => createConvMutation.mutate()}
            disabled={createConvMutation.isPending}
          >
            <Plus className="h-3.5 w-3.5" />
            <span>New</span>
          </Button>
        </div>

        {convsQuery.isLoading ? (
          <LoadingState label="Loading threads..." />
        ) : convsQuery.error ? (
          <ErrorState
            message={convsQuery.error instanceof Error ? convsQuery.error.message : "Error"}
            onRetry={() => void convsQuery.refetch()}
          />
        ) : (convsQuery.data || []).length === 0 ? (
          <EmptyState
            title="No threads"
            description="Ask a question below to start a grounded thread."
          />
        ) : (
          <ul className="space-y-1">
            {(convsQuery.data || []).map((c) => (
              <li
                key={c.id}
                className={`group flex items-center justify-between rounded-lg px-2.5 py-2 text-xs ${
                  selectedConvId === c.id
                    ? "bg-tattva-accent text-tattva-accentFg"
                    : "hover:bg-tattva-surfaceAlt text-tattva-text"
                }`}
              >
                <button
                  type="button"
                  onClick={() => setSelectedConvId(c.id)}
                  className="min-w-0 flex-1 truncate text-left font-medium"
                >
                  {c.title}
                </button>
                <button
                  type="button"
                  aria-label={`Delete conversation ${c.title}`}
                  onClick={() => setDeleteTarget(c.id)}
                  className="ml-2 opacity-70 hover:opacity-100"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </li>
            ))}
          </ul>
        )}
      </Card>

      <div className="flex flex-col gap-4">
        <Card className="flex min-h-[440px] flex-col justify-between gap-4">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-tattva-border pb-3">
            <div>
              <h2 className="text-base font-semibold">Grounded Intelligence</h2>
              <p className="text-xs text-tattva-muted">
                Answers distinguish retrieved evidence, heuristic citation validation, and abstention.
              </p>
            </div>
            <label className="flex items-center gap-2 text-xs text-tattva-muted">
              <input
                type="checkbox"
                checked={includePrivate}
                onChange={(e) => setIncludePrivate(e.target.checked)}
                className="rounded border-tattva-border"
              />
              <span>Include my private documents</span>
            </label>
          </div>

          <div className="flex-1 space-y-4 overflow-y-auto py-2">
            {threadQuery.isLoading ? (
              <LoadingState label="Loading conversation history..." />
            ) : messages.length === 0 ? (
              <EmptyState
                title="Ask TATTVA"
                description="Ask about Indian government procedures or your uploaded personal documents."
              />
            ) : (
              messages.map((m, idx) => {
                const isLastAssistant = m.role === "assistant" && idx === messages.length - 1;
                return (
                  <div
                    key={m.id || idx}
                    className={`rounded-xl p-4 text-sm ${
                      m.role === "user"
                        ? "ml-auto max-w-2xl bg-tattva-accent text-tattva-accentFg"
                        : "border border-tattva-border bg-tattva-surfaceAlt/40 text-tattva-text"
                    }`}
                  >
                    <div className="mb-1 flex items-center gap-2 text-[11px] opacity-75">
                      <span>{m.role === "user" ? "You" : "TATTVA"}</span>
                      {m.role === "assistant" && isLastAssistant && latestMeta && (
                        <Badge tone="info">
                          Agents: {latestMeta.agents_invoked.join(", ") || "orchestrator"}
                        </Badge>
                      )}
                    </div>
                    <div className="whitespace-pre-wrap leading-relaxed">{m.content}</div>
                    {m.role === "assistant" && (
                      <CitationsPanel
                        citations={m.citations}
                        evidence={isLastAssistant ? latestMeta?.evidence : undefined}
                        verificationMethod={
                          isLastAssistant ? latestMeta?.verification_method : "heuristic_token_overlap"
                        }
                        contextUsed={isLastAssistant ? latestMeta?.context_used : undefined}
                        contextWarnings={isLastAssistant ? latestMeta?.context_warnings : undefined}
                      />
                    )}
                  </div>
                );
              })
            )}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (!question.trim() || askMutation.isPending) return;
              askMutation.mutate(question.trim());
            }}
            className="flex gap-2 border-t border-tattva-border pt-3"
          >
            <input
              type="text"
              aria-label="Ask TATTVA a question"
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="Ask a question grounded in your documents and official sources..."
              className="flex-1 rounded-lg border border-tattva-border bg-tattva-bg px-3.5 py-2 text-sm text-tattva-text"
            />
            <Button type="submit" disabled={askMutation.isPending || !question.trim()}>
              <Send className="h-4 w-4" />
              <span>{askMutation.isPending ? "Reasoning..." : "Send"}</span>
            </Button>
          </form>
        </Card>
      </div>

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="Delete Conversation"
        description="This permanently deletes the selected conversation and its message history."
        confirmLabel="Delete Conversation"
        danger
        loading={deleteConvMutation.isPending}
        onCancel={() => setDeleteTarget(null)}
        onConfirm={() => {
          if (deleteTarget) deleteConvMutation.mutate(deleteTarget);
        }}
      />
    </div>
  );
}
