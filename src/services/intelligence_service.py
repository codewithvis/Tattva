"""
Intelligence & Knowledge Service (Phase 5).

Framework-independent service wrapping `MultiAgentOrchestrator`, `HybridRetriever`,
`KnowledgeGraphStore`, `MemoryManager`, `SituationEngine`, `WorkflowEngine`,
and `LineageManager`.
"""
from __future__ import annotations

from typing import Any

from src.database import ConversationDatabase
from src.hybrid_retriever import HybridRetriever
from src.knowledge_graph import KnowledgeGraphStore
from src.lineage import LineageManager
from src.memory_manager import MemoryManager
from src.model_router import ModelRouter
from src.orchestrator import MultiAgentOrchestrator
from src.situation_engine import SituationEngine
from src.workflow_engine import WorkflowEngine


class IntelligenceService:
    """Shared service for evidence-grounded Q&A, situations, memory, workflows, and lineage."""

    def __init__(
        self,
        db: ConversationDatabase,
        retriever: HybridRetriever,
        kg: KnowledgeGraphStore,
        model_router: ModelRouter | None = None,
    ) -> None:
        self.db = db
        self.retriever = retriever
        self.kg = kg
        self.model_router = model_router or ModelRouter()
        self.orchestrator = MultiAgentOrchestrator(
            hybrid_retriever=self.retriever,
            knowledge_graph=self.kg,
            model_router=self.model_router,
        )
        self.memory = MemoryManager(db)
        self.situations = SituationEngine()
        self.workflows = WorkflowEngine(db)
        self.lineage = LineageManager(db)

    def ask(
        self,
        user_id: str,
        question: str,
        conversation_id: str | None = None,
        tenant_id: str = "",
        include_private_docs: bool = True,
        persist_turn: bool = True,
    ) -> dict[str, Any]:
        """Run the evidence-grounded multi-agent orchestrator with strict owner scoping."""
        if not user_id:
            raise PermissionError("Authentication required")
        if not question or not question.strip():
            raise ValueError("Question cannot be empty")

        chat_history: list[dict[str, Any]] = []
        if conversation_id is not None:
            with self.db._connect() as conn:
                row = conn.execute(
                    "SELECT id, user_id FROM conversations WHERE id = ?",
                    (conversation_id,),
                ).fetchone()
            if row is None:
                raise LookupError(f"Conversation {conversation_id} not found")
            if row["user_id"] != user_id:
                raise PermissionError("Not authorized to access this conversation")
            chat_history = self.db.get_messages(conversation_id=conversation_id, user_id=user_id)
        elif persist_turn:
            conversation_id = self.db.create_conversation(
                title=question.strip()[:60],
                user_id=user_id,
            )

        context_selection = self.memory.select_relevant_context(
            user_id=user_id,
            query=question.strip(),
            tenant_id=tenant_id,
            include_sensitive=include_private_docs,
            limit=5,
        )
        memory_context = "\n".join(context_selection["context_lines"])

        state = self.orchestrator.run(
            question=question.strip(),
            user_id=user_id,
            chat_history=chat_history,
            memory_context=memory_context,
            include_private_docs=include_private_docs,
        )

        citations_dicts = [
            c.to_dict() if hasattr(c, "to_dict") else vars(c)
            for c in (state.citations or [])
        ]

        if persist_turn and conversation_id is not None:
            self.db.add_message(
                conversation_id=conversation_id,
                role="user",
                content=question.strip(),
                user_id=user_id,
            )
            assistant_msg_id = self.db.add_message(
                conversation_id=conversation_id,
                role="assistant",
                content=state.answer,
                citations=citations_dicts,
                user_id=user_id,
            )
            cited_doc_ids = list(
                dict.fromkeys(
                    c.get("doc_id", "") for c in citations_dicts if c.get("doc_id")
                )
            )
            if cited_doc_ids:
                try:
                    self.lineage.record_chat_turn_lineage(
                        user_id=user_id,
                        cited_doc_ids=cited_doc_ids,
                        assistant_message_id=assistant_msg_id,
                    )
                except Exception as exc:
                    self.lineage.enqueue_pending_chat_lineage(
                        user_id=user_id,
                        cited_doc_ids=cited_doc_ids,
                        assistant_message_id=assistant_msg_id,
                        error_msg=str(exc),
                    )

        ev = state.evidence_report
        evidence_summary = {
            "sufficiency": getattr(ev, "sufficiency", "insufficient") if ev else "insufficient",
            "status": getattr(ev, "status", "UNKNOWN") if ev else "UNKNOWN",
            "conflicts_count": len(getattr(ev, "conflicts", [])) if ev else 0,
            "warnings": getattr(ev, "warnings", []) if ev else [],
        }

        cit_val = state.citation_validation
        verification_method = (
            getattr(cit_val, "verification_method", "heuristic_token_overlap")
            if cit_val
            else "heuristic_token_overlap"
        )

        return {
            "conversation_id": conversation_id,
            "question": question.strip(),
            "answer": state.answer,
            "citations": citations_dicts,
            "evidence": evidence_summary,
            "verification_method": verification_method,
            "situation": (
                state.situation.to_dict()
                if state.situation and hasattr(state.situation, "to_dict")
                else None
            ),
            "agents_invoked": list(
                getattr(state, "agents_invoked", getattr(state, "agents_used", [])) or []
            ),
            "context_used": context_selection["used_memories"],
            "context_warnings": context_selection["warnings"],
            "errors": list(getattr(state, "errors", []) or []),
            "tenant_id": tenant_id or f"tenant-{user_id}",
        }

    def list_situations(self, user_id: str, tenant_id: str = "") -> list[dict[str, Any]]:
        if not user_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            if tenant_id:
                rows = conn.execute(
                    "SELECT * FROM situations WHERE user_id = ? AND (tenant_id = '' OR tenant_id = ?) ORDER BY updated_at DESC",
                    (user_id, tenant_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM situations WHERE user_id = ? ORDER BY updated_at DESC",
                    (user_id,),
                ).fetchall()
        return [dict(r) for r in rows]

    def create_memory(
        self,
        user_id: str,
        content: str,
        category: str = "context",
        memory_type: str = "explicit",
        importance: float = 0.6,
        tenant_id: str = "",
        valid_from: str = "",
        valid_until: str = "",
        sensitivity: str = "standard",
        access_scope: str = "personal",
        source_type: str = "user",
        source_ref: str = "",
        attributes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        consent = memory_type != "candidate"
        mem_id = self.memory.save_memory(
            user_id=user_id,
            content=content,
            category=category,
            importance=importance,
            consent_granted=consent,
            tenant_id=tenant_id,
            memory_type=memory_type,
            valid_from=valid_from,
            valid_until=valid_until,
            sensitivity=sensitivity,
            access_scope=access_scope,
            source_type=source_type,
            source_ref=source_ref,
            attributes=attributes,
        )
        return self.memory.get_memory(user_id=user_id, memory_id=mem_id, require_owner=True)

    def list_memories(
        self,
        user_id: str,
        query: str = "",
        category: str | None = None,
        status: str | None = None,
        tenant_id: str = "",
        include_candidates: bool = True,
    ) -> list[dict[str, Any]]:
        if not user_id:
            raise PermissionError("Authentication required")
        return self.memory.search_memories(
            user_id=user_id,
            query=query,
            category=category,
            status=status,
            tenant_id=tenant_id,
            include_candidates=include_candidates,
        )

    def confirm_memory(self, user_id: str, memory_id: str) -> dict[str, Any]:
        return self.memory.confirm_memory(user_id=user_id, memory_id=memory_id)

    def reject_memory(self, user_id: str, memory_id: str) -> dict[str, Any]:
        return self.memory.reject_memory(user_id=user_id, memory_id=memory_id)

    def correct_memory(
        self,
        user_id: str,
        memory_id: str,
        new_content: str,
        preserve_history: bool = True,
        valid_from: str = "",
    ) -> dict[str, Any]:
        return self.memory.correct_memory(
            user_id=user_id,
            memory_id=memory_id,
            new_content=new_content,
            preserve_history=preserve_history,
            valid_from=valid_from,
        )

    def get_memory_provenance(self, user_id: str, memory_id: str) -> dict[str, Any]:
        return self.memory.get_memory_provenance(user_id=user_id, memory_id=memory_id)

    def delete_memory(self, user_id: str, memory_id: str, mode: str = "standard") -> dict[str, Any] | bool:
        if not user_id:
            raise PermissionError("Authentication required")
        if mode == "privacy":
            return self.memory.delete_memory_privacy(user_id=user_id, memory_id=memory_id)
        self.memory.get_memory(user_id=user_id, memory_id=memory_id, require_owner=True)
        self.memory.delete_memory(user_id=user_id, memory_id=memory_id)
        return True

    def list_context_edges(self, user_id: str, tenant_id: str = "") -> list[dict[str, Any]]:
        edges = self.memory.list_context_edges(owner_id=user_id)
        if tenant_id:
            edges = [e for e in edges if not e.get("tenant_id") or e.get("tenant_id") == tenant_id]
        return edges

    def add_context_edge(
        self,
        user_id: str,
        subject_type: str,
        subject_name: str,
        predicate: str,
        object_type: str,
        object_name: str,
        provenance_type: str = "user",
        provenance_id: str = "",
        tenant_id: str = "",
        access_scope: str = "personal",
    ) -> dict[str, Any]:
        edge_id = self.memory.add_context_edge(
            owner_id=user_id,
            subject_type=subject_type,
            subject_name=subject_name,
            predicate=predicate,
            object_type=object_type,
            object_name=object_name,
            provenance_type=provenance_type,
            provenance_id=provenance_id,
            tenant_id=tenant_id,
            access_scope=access_scope,
        )
        return {"id": edge_id, "status": "active"}

    def grant_memory_permission(
        self,
        owner_id: str,
        memory_id: str,
        principal_id: str,
        permission: str = "read",
        tenant_id: str = "",
    ) -> dict[str, Any]:
        perm_id = self.memory.grant_resource_permission(
            owner_id=owner_id,
            resource_type="memory",
            resource_id=memory_id,
            principal_id=principal_id,
            permission=permission,
            tenant_id=tenant_id,
        )
        return {"id": perm_id, "resource_id": memory_id, "principal_id": principal_id, "permission": permission}

    def revoke_memory_permission(
        self,
        owner_id: str,
        memory_id: str,
        principal_id: str,
    ) -> bool:
        return self.memory.revoke_resource_permission(
            owner_id=owner_id,
            resource_type="memory",
            resource_id=memory_id,
            principal_id=principal_id,
        )

    def list_workflow_tasks(self, user_id: str, workflow_id: str) -> list[dict[str, Any]]:
        if not user_id:
            raise PermissionError("Authentication required")
        return self.workflows.get_tasks(workflow_id=workflow_id, user_id=user_id)

    def approve_workflow_task(self, user_id: str, task_id: str) -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        self.workflows.approve_task(user_id=user_id, task_id=task_id)
        return {"task_id": task_id, "approved_by_user": True}

    def update_workflow_task_status(self, user_id: str, task_id: str, status: str) -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        self.workflows.update_task_status(user_id=user_id, task_id=task_id, status=status)
        return {"task_id": task_id, "status": status}

    def list_workflows(self, user_id: str, tenant_id: str = "") -> list[dict[str, Any]]:
        if not user_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            if tenant_id:
                rows = conn.execute(
                    "SELECT * FROM workflows WHERE user_id = ? AND (tenant_id = '' OR tenant_id = ?) ORDER BY updated_at DESC",
                    (user_id, tenant_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM workflows WHERE user_id = ? ORDER BY updated_at DESC",
                    (user_id,),
                ).fetchall()
        return [dict(r) for r in rows]

    def approve_workflow(self, user_id: str, workflow_id: str) -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        ok = self.workflows.approve_workflow(workflow_id=workflow_id, user_id=user_id)
        if not ok:
            raise PermissionError("Not authorized or workflow cannot be approved")
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM workflows WHERE id = ? AND user_id = ?",
                (workflow_id, user_id),
            ).fetchone()
        return dict(row) if row else {"id": workflow_id, "status": "approved"}

    def reject_workflow(self, user_id: str, workflow_id: str) -> dict[str, Any]:
        if not user_id:
            raise PermissionError("Authentication required")
        ok = self.workflows.reject_workflow(workflow_id=workflow_id, user_id=user_id)
        if not ok:
            raise PermissionError("Not authorized or workflow cannot be rejected")
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM workflows WHERE id = ? AND user_id = ?",
                (workflow_id, user_id),
            ).fetchone()
        return dict(row) if row else {"id": workflow_id, "status": "rejected"}

    def list_lineage(
        self, user_id: str, source_id: str | None = None, tenant_id: str = ""
    ) -> list[dict[str, Any]]:
        if not user_id:
            raise PermissionError("Authentication required")
        with self.db._connect() as conn:
            if source_id:
                rows = conn.execute(
                    """
                    SELECT * FROM lineage_edges
                    WHERE user_id = ? AND source_id = ?
                    ORDER BY created_at DESC
                    """,
                    (user_id, source_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM lineage_edges
                    WHERE user_id = ?
                    ORDER BY created_at DESC LIMIT 200
                    """,
                    (user_id,),
                ).fetchall()
        edges = [dict(r) for r in rows]
        if tenant_id:
            edges = [e for e in edges if not e.get("tenant_id") or e.get("tenant_id") == tenant_id]
        return edges
