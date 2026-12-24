"use client";

import React from "react";
import { useQuery } from "@tanstack/react-query";
import { apiClient } from "@/lib/api-client";
import { Badge, Card, EmptyState, ErrorState, LoadingState } from "@/components/ui/primitives";

export default function SituationsPage() {
  const situationsQuery = useQuery({
    queryKey: ["situations"],
    queryFn: ({ signal }) => apiClient.listSituations(signal),
  });

  const situations = situationsQuery.data?.situations || [];

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold tracking-tight">Situations</h1>
        <p className="mt-1 text-sm text-tattva-muted">
          Life events, jurisdictions, and deadlines tracked from your conversations and documents.
        </p>
      </div>

      {situationsQuery.error && (
        <ErrorState
          message={situationsQuery.error instanceof Error ? situationsQuery.error.message : "Failed to load situations."}
          onRetry={() => void situationsQuery.refetch()}
        />
      )}

      {situationsQuery.isLoading ? (
        <LoadingState label="Loading situations..." />
      ) : situations.length === 0 ? (
        <EmptyState
          title="No situations tracked"
          description="Ask about a real-life procedure in Intelligence to track its situation state."
        />
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {situations.map((s) => (
            <Card key={s.id} className="space-y-3">
              <div className="flex items-start justify-between gap-2">
                <h2 className="text-sm font-semibold text-tattva-text">
                  {String(s.title || s.intent || s.id)}
                </h2>
                <Badge tone="info">{s.status}</Badge>
              </div>
              {s.summary && <p className="text-sm text-tattva-muted">{String(s.summary)}</p>}
              <div className="flex flex-wrap gap-2 text-xs">
                {s.jurisdiction && <Badge tone="neutral">Jurisdiction: {String(s.jurisdiction)}</Badge>}
                {s.deadline && <Badge tone="warning">Deadline: {String(s.deadline)}</Badge>}
              </div>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
