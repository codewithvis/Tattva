import React from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { CitationsPanel } from "@/components/citations-panel";
import { ConfirmDialog } from "@/components/ui/primitives";
import { constantTimeTokenEqual, normalizeBffPathSegments } from "@/lib/server-bff";

describe("CitationsPanel", () => {
  it("renders evidence sufficiency, conflict count, heuristic verification label, and expandable citations", () => {
    render(
      <CitationsPanel
        evidence={{
          sufficiency: "conflicting",
          status: "CONFLICT",
          conflicts_count: 1,
          warnings: ["Fee mismatch between two circulars."],
        }}
        verificationMethod="heuristic_token_overlap"
        citations={[
          {
            doc_id: "doc-1",
            document_name: "PAN_Circular_2026.pdf",
            page_number: 2,
            source_type: "official",
            relevance_score: 0.91,
            supporting_text: "Resident PAN fee is Rs. 107.",
          },
        ]}
      />
    );

    expect(screen.getByText(/Evidence: conflicting/i)).toBeInTheDocument();
    expect(screen.getByText(/1 conflict\(s\) detected/i)).toBeInTheDocument();
    expect(screen.getByText(/Heuristic token overlap/i)).toBeInTheDocument();
    expect(screen.getByText(/Fee mismatch between two circulars\./i)).toBeInTheDocument();

    const toggle = screen.getByRole("button", { name: /1 source\(s\)/i });
    fireEvent.click(toggle);

    expect(screen.getByText("PAN_Circular_2026.pdf")).toBeInTheDocument();
    expect(screen.getByText(/Page 2/i)).toBeInTheDocument();
    expect(screen.getByText(/Resident PAN fee is Rs\. 107\./i)).toBeInTheDocument();
  });

  it("renders 'Why did TATTVA use this information?' with origin badges when contextUsed is present", () => {
    render(
      <CitationsPanel
        contextUsed={[
          {
            memory_id: "mem-1",
            category: "identity",
            memory_type: "derived",
            origin: "inferred",
            confidence: 0.75,
            relevance_score: 0.82,
            reason: "Matched query terms (haryana, licence)",
          },
        ]}
      />
    );
    expect(screen.getByText(/Why did TATTVA use this information\?/i)).toBeInTheDocument();
    expect(screen.getByText("inferred")).toBeInTheDocument();
    expect(screen.getByText(/Matched query terms/i)).toBeInTheDocument();
  });
});

describe("ConfirmDialog", () => {
  it("invokes onConfirm and onCancel only when open", () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();

    render(
      <ConfirmDialog
        open
        title="Confirm Privacy Deletion"
        description="Removes document and derived records."
        confirmLabel="Execute Privacy Deletion"
        danger
        onConfirm={onConfirm}
        onCancel={onCancel}
      />
    );

    expect(screen.getByRole("dialog")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Execute Privacy Deletion" }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });
});

describe("BFF Path Normalization & Constant-Time CSRF", () => {
  it("rejects traversal, encoded slashes, double encoding, malformed encoding, and query/fragment injection", () => {
    expect(normalizeBffPathSegments(["documents", "doc-1"])).toBe("documents/doc-1");
    expect(normalizeBffPathSegments(["intelligence", "ask"])).toBe("intelligence/ask");

    for (const bad of [
      [],
      [".."],
      ["documents", "..", "admin"],
      ["%2e%2e", "admin"],
      ["%252e%252e", "admin"],
      ["documents%2f..%2fadmin"],
      ["documents%5cadmin"],
      ["%ZZinvalid"],
      ["documents?admin=true"],
      ["documents#fragment"],
    ]) {
      expect(normalizeBffPathSegments(bad)).toBeNull();
    }
  });

  it("compares CSRF tokens in constant time including unequal lengths", () => {
    expect(constantTimeTokenEqual("abc123token", "abc123token")).toBe(true);
    expect(constantTimeTokenEqual("abc123token", "abc123tokeX")).toBe(false);
    expect(constantTimeTokenEqual("short", "much-longer-token")).toBe(false);
  });
});
