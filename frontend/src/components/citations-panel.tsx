"use client";

import React, { useState } from "react";
import { Brain, AlertTriangle, CheckCircle2, ChevronDown, ChevronUp, FileText, ShieldAlert } from "lucide-react";
import { Citation, ContextUsageItem, EvidenceSummary } from "@/lib/types";
import { Badge } from "@/components/ui/primitives";

export function CitationsPanel({
  citations,
  evidence,
  verificationMethod,
  contextUsed,
  contextWarnings,
}: {
  citations?: Citation[];
  evidence?: EvidenceSummary;
  verificationMethod?: string;
  contextUsed?: ContextUsageItem[];
  contextWarnings?: string[];
}) {
  const [expanded, setExpanded] = useState(false);

  const suff = evidence?.sufficiency || "unknown";
  const suffTone =
    suff === "sufficient"
      ? "success"
      : suff === "partial"
      ? "warning"
      : suff === "conflicting" || suff === "insufficient"
      ? "danger"
      : "neutral";

  const hasCitations = Boolean(citations && citations.length > 0);
  const hasContext = Boolean(contextUsed && contextUsed.length > 0);
  if (!hasCitations && !evidence && !hasContext) return null;

  return (
    <div className="mt-3 rounded-lg border border-tattva-border bg-tattva-surfaceAlt/60 p-3 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          {evidence && (
            <Badge tone={suffTone}>
              {suff === "sufficient" && <CheckCircle2 className="mr-1 h-3 w-3" />}
              {(suff === "conflicting" || suff === "insufficient") && (
                <ShieldAlert className="mr-1 h-3 w-3" />
              )}
              Evidence: {suff}
            </Badge>
          )}
          {evidence && evidence.conflicts_count > 0 && (
            <Badge tone="danger">
              <AlertTriangle className="mr-1 h-3 w-3" />
              {evidence.conflicts_count} conflict(s) detected
            </Badge>
          )}
          {verificationMethod && (
            <Badge tone="neutral">
              Verification: {verificationMethod === "heuristic_token_overlap" ? "Heuristic token overlap" : verificationMethod}
            </Badge>
          )}
        </div>
        {hasCitations && (
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="inline-flex items-center gap-1 font-medium text-tattva-accent hover:underline"
          >
            <span>{citations!.length} source(s)</span>
            {expanded ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
          </button>
        )}
      </div>

      {evidence?.warnings && evidence.warnings.length > 0 && (
        <ul className="mt-2 list-disc space-y-1 pl-4 text-amber-800 dark:text-amber-300">
          {evidence.warnings.map((w, i) => (
            <li key={i}>{w}</li>
          ))}
        </ul>
      )}

      {contextWarnings && contextWarnings.length > 0 && (
        <ul className="mt-2 list-disc space-y-1 pl-4 text-amber-800 dark:text-amber-300">
          {contextWarnings.map((w, i) => (
            <li key={`cw-${i}`}>{w}</li>
          ))}
        </ul>
      )}

      {hasContext && (
        <div className="mt-2.5 rounded-md border border-tattva-border bg-tattva-surface p-2.5">
          <div className="flex items-center gap-1.5 font-semibold text-tattva-text">
            <Brain className="h-3.5 w-3.5 text-tattva-accent" />
            <span>Why did TATTVA use this information?</span>
          </div>
          <ul className="mt-1.5 space-y-1 text-tattva-muted">
            {contextUsed!.map((ctx) => (
              <li key={ctx.memory_id} className="flex flex-wrap items-center gap-1.5">
                <Badge tone={ctx.origin === "inferred" ? "warning" : "info"}>
                  {ctx.origin}
                </Badge>
                <span className="font-medium text-tattva-text">{ctx.category}:</span>
                <span>{ctx.reason}</span>
                {ctx.stale_warning && <Badge tone="warning">{ctx.stale_warning}</Badge>}
              </li>
            ))}
          </ul>
        </div>
      )}

      {expanded && hasCitations && (
        <div className="mt-3 space-y-2 border-t border-tattva-border pt-2">
          {citations!.map((cit, idx) => (
            <div
              key={`${cit.doc_id || cit.document_name}-${idx}`}
              className="rounded-md border border-tattva-border bg-tattva-surface p-2.5"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 font-semibold text-tattva-text">
                  <FileText className="h-3.5 w-3.5 text-tattva-accent" />
                  <span>{cit.document_name}</span>
                  <span className="text-tattva-muted">· Page {cit.page_number}</span>
                </div>
                <div className="flex items-center gap-1.5">
                  <Badge tone={cit.source_type === "official" ? "success" : "info"}>
                    {cit.source_type === "official" ? "Official" : "User Uploaded"}
                  </Badge>
                  {typeof cit.relevance_score === "number" && (
                    <Badge tone="neutral">Score: {cit.relevance_score.toFixed(2)}</Badge>
                  )}
                </div>
              </div>
              {cit.supporting_text && (
                <p className="mt-1.5 line-clamp-4 text-tattva-muted">{cit.supporting_text}</p>
              )}
              {cit.source_url && (
                <a
                  href={cit.source_url}
                  target="_blank"
                  rel="noreferrer"
                  className="mt-1 inline-block text-tattva-accent hover:underline"
                >
                  Source link
                </a>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
