"""
Tattva - Upgraded Intelligent Platform Web Application.

Preserves all original RAG chat, PDF upload, citation, and SQLite history
features while adding Situation Intelligence, Hybrid RAG, Document Intelligence,
Knowledge Graph, Action Center, Permissioned Memory, and Proactive Monitoring.
"""

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
import streamlit as st

from config import Config
from src.auth import AuthError, AuthManager
from src.database import ConversationDatabase
from src.document_intelligence import DocumentIntelligenceEngine
from src.document_loader import load_pdf_file
from src.embeddings import EmbeddingError, EmbeddingManager
from src.hybrid_retriever import HybridRetriever
from src.knowledge_graph import KnowledgeGraphStore
from src.lineage import LineageManager
from src.memory_manager import MemoryManager
from src.orchestrator import MultiAgentOrchestrator
from src.proactive_monitor import ProactiveMonitor
from src.services import (
    AuthService,
    ConversationService,
    DocumentService,
    IntelligenceService,
)
from src.situation_engine import save_situation_to_db
from src.storage_coordinator import storage_mutation
from src.text_chunker import chunk_pages
from src.utils import format_file_size
from src.vector_store import FAISSVectorStore, VectorStoreError
from src.workflow_engine import WorkflowEngine

st.set_page_config(
    page_title="TATTVA | Personal Intelligence OS",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded",
)

CUSTOM_CSS = """
<style>
    .stApp { background-color: #F8FAFC; color: #1E293B; }
    section[data-testid="stSidebar"] { background-color: #FFFFFF; border-right: 1px solid #E2E8F0; }
    .lifeguard-header {
        background: linear-gradient(135deg, #1E3A8A 0%, #2563EB 100%);
        color: #FFFFFF; padding: 1.15rem 1.5rem; border-radius: 12px;
        margin-bottom: 1rem; box-shadow: 0 2px 8px rgba(30, 58, 138, 0.12);
    }
    .lifeguard-header h1 { margin: 0; font-size: 1.55rem; font-weight: 700; color: #FFFFFF; }
    .lifeguard-header p { margin: 0.3rem 0 0 0; font-size: 0.92rem; color: #DBEAFE; }
    .welcome-card {
        background-color: #FFFFFF; border: 1px solid #E2E8F0;
        border-left: 4px solid #2563EB; border-radius: 10px;
        padding: 1.15rem; margin-bottom: 1rem;
    }
</style>
"""
st.markdown(CUSTOM_CSS, unsafe_allow_html=True)

SUGGESTED_QUESTIONS = [
    "How do I apply for a PAN card?",
    "What documents are needed for a passport?",
    "My driving licence expires next month. I recently shifted to Haryana and need to renew it.",
    "How can I update my Aadhaar address?",
]


@st.cache_resource(show_spinner=False)
def get_embedding_manager() -> EmbeddingManager:
    return EmbeddingManager(model_name=Config.EMBEDDING_MODEL, backend=Config.EMBEDDING_BACKEND)


@st.cache_resource(show_spinner=False)
def get_database() -> ConversationDatabase:
    Config.ensure_directories()
    return ConversationDatabase(db_path=Config.SQLITE_DB_PATH)


def get_vector_store(embedder: EmbeddingManager) -> FAISSVectorStore:
    if "vector_store" not in st.session_state:
        store = FAISSVectorStore(
            store_dir=Config.VECTORSTORE_DIR,
            embedding_model=embedder.model_name,
            backend=Config.VECTOR_BACKEND,
        )
        try:
            store.load()
        except VectorStoreError as exc:
            st.error(f"Vector store error: {exc}")
        st.session_state.vector_store = store
    else:
        try:
            st.session_state.vector_store.reload_if_stale()
        except VectorStoreError as exc:
            st.error(f"Vector store refresh error: {exc}")
    return st.session_state.vector_store


def get_knowledge_graph() -> KnowledgeGraphStore:
    if "knowledge_graph" not in st.session_state:
        kg = KnowledgeGraphStore(store_dir=Config.VECTORSTORE_DIR)
        kg.load()
        st.session_state.knowledge_graph = kg
    else:
        st.session_state.knowledge_graph.reload_if_stale()
    return st.session_state.knowledge_graph


def get_shared_services(
    db: ConversationDatabase,
    vector_store: FAISSVectorStore,
    kg: KnowledgeGraphStore,
) -> dict:
    """Provide the shared Phase 5 application services to the Streamlit UI."""
    retriever = HybridRetriever(
        vector_store=vector_store,
        embedding_manager=get_embedding_manager(),
    )
    return {
        "auth": AuthService(db),
        "conversations": ConversationService(db),
        "documents": DocumentService(db=db, vector_store=vector_store, kg=kg),
        "intelligence": IntelligenceService(db=db, retriever=retriever, kg=kg),
    }


def render_citations(citations: list[dict]) -> None:
    if not citations:
        return
    st.markdown("**Sources & Supporting Evidence:**")
    for idx, cit in enumerate(citations, start=1):
        doc_name = cit.get("document_name", "Unknown Document")
        page_num = cit.get("page_number", "?")
        source_type = cit.get("source_type", "official")
        score = cit.get("relevance_score", 0.0)
        url = cit.get("source_url", "")
        dept = cit.get("government_department", "")
        excerpt = cit.get("supporting_text", "")
        tag = "Official Document" if source_type == "official" else "Personal / User Uploaded"
        label = f"{idx}. {doc_name} – Page {page_num} ({tag} | Score: {score:.2f})"
        with st.expander(label, expanded=False):
            if dept:
                st.caption(f"Department: {dept}")
            if url:
                st.caption(f"Source URL: {url}")
            st.markdown(f"> {excerpt}")


def handle_pdf_upload(
    uploaded_file,
    vector_store: FAISSVectorStore,
    embedder: EmbeddingManager,
    kg: KnowledgeGraphStore,
    db: ConversationDatabase,
    user_id: str,
) -> None:
    with storage_mutation(db.db_path, "streamlit_document_upload"):
        _handle_pdf_upload_locked(uploaded_file, vector_store, embedder, kg, db, user_id)


def _handle_pdf_upload_locked(
    uploaded_file,
    vector_store: FAISSVectorStore,
    embedder: EmbeddingManager,
    kg: KnowledgeGraphStore,
    db: ConversationDatabase,
    user_id: str,
) -> None:
    if uploaded_file is None:
        return
    if uploaded_file.size > Config.MAX_UPLOAD_SIZE_BYTES:
        st.sidebar.error(
            f"File exceeds {Config.MAX_UPLOAD_SIZE_MB} MB limit ({format_file_size(uploaded_file.size)})."
        )
        return

    Config.ensure_directories()
    safe_name = Path(uploaded_file.name).name
    user_upload_dir = Config.UPLOADED_DOCS_DIR / user_id
    user_upload_dir.mkdir(parents=True, exist_ok=True)
    dest_path = user_upload_dir / safe_name
    try:
        dest_path.write_bytes(uploaded_file.getbuffer())
    except OSError as exc:
        st.sidebar.error(f"Could not save uploaded file: {exc}")
        return

    with st.sidebar.status(f"Analyzing & Indexing '{safe_name}'...", expanded=True) as status:
        load_result = load_pdf_file(file_path=dest_path, source_type="user_uploaded")
        if not load_result.success:
            status.update(label="Upload failed", state="error")
            st.sidebar.error(load_result.error_message)
            return

        # Run Document Intelligence on uploaded PDF
        doc_intel = DocumentIntelligenceEngine()
        analysis = doc_intel.analyze_pages(load_result.pages)
        st.session_state.last_doc_analysis = analysis.to_dict()

        chunks = chunk_pages(load_result.pages)
        if not chunks:
            status.update(label="No text chunks produced", state="error")
            return

        try:
            vector_store.reload_if_stale()
            kg.reload_if_stale()
            file_hash = load_result.pages[0].file_hash
            if vector_store.has_file_hash(file_hash, owner_id=user_id, scope="private"):
                status.update(label="Already indexed", state="complete")
                st.sidebar.info(f"'{safe_name}' is already in your personal knowledge base.")
                return

            doc_id = str(uuid.uuid4())
            for ch in chunks:
                ch.doc_id = doc_id

            embeddings = embedder.embed_texts([c.text for c in chunks])
            added = vector_store.add_chunks(
                chunks,
                embeddings,
                skip_duplicates=True,
                extra_metadata={"scope": "private", "owner_id": user_id, "doc_id": doc_id},
            )
            vector_store.save()

            kg.extract_from_chunks(chunks, scope="private", owner_id=user_id)
            kg.save()

            # Only store confirmed high-confidence lifecycle dates; leave empty if uncertain
            detected_expiry = (
                analysis.confirmed_expiry_date.value
                if analysis.confirmed_expiry_date is not None
                else ""
            )
            detected_pub = (
                analysis.confirmed_publication_date.value
                if analysis.confirmed_publication_date is not None
                else ""
            )
            detected_eff = (
                analysis.confirmed_effective_date.value
                if analysis.confirmed_effective_date is not None
                else ""
            )
            detected_amd = (
                analysis.confirmed_amendment_date.value
                if analysis.confirmed_amendment_date is not None
                else ""
            )

            with db._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO documents (
                        id, owner_id, scope, source_type, document_name, file_name, file_hash,
                        category, jurisdiction, issuing_authority, authority_level,
                        publication_date, effective_date, amendment_date, expiry_date,
                        supersedes_reference, extracted_summary, extracted_facts_json, created_at
                    )
                    VALUES (?, ?, 'private', 'user_uploaded', ?, ?, ?, ?, ?, ?, 3, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        doc_id,
                        user_id,
                        analysis.document_name,
                        safe_name,
                        file_hash,
                        analysis.category,
                        analysis.jurisdiction,
                        analysis.issuing_authority,
                        detected_pub,
                        detected_eff,
                        detected_amd,
                        detected_expiry,
                        analysis.supersedes_reference,
                        analysis.summary,
                        json.dumps(analysis.to_dict(), ensure_ascii=False),
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )

            status.update(label="Indexed & Analyzed!", state="complete")
            st.sidebar.success(
                f"Indexed {added} private chunk(s) from '{safe_name}' (Category: {analysis.category})."
            )
            if analysis.expiry_clarification_needed:
                st.sidebar.info(
                    "Dates were found in this document, but none were confirmed as an expiry date. "
                    "Please verify in Document Intelligence if this document has an expiry."
                )
        except (EmbeddingError, VectorStoreError) as exc:
            status.update(label="Indexing failed", state="error")
            st.sidebar.error(str(exc))


def process_user_question(
    question: str,
    db: ConversationDatabase,
    vector_store: FAISSVectorStore,
    embedder: EmbeddingManager,
    kg: KnowledgeGraphStore,
    user_id: str,
) -> None:
    conv_id = st.session_state.active_conversation_id
    existing_messages = db.get_messages(conv_id, user_id=user_id)
    if not existing_messages:
        db.update_conversation_title(conv_id, question[:50], user_id=user_id)

    db.add_message(conv_id, "user", question, user_id=user_id)
    with st.chat_message("user"):
        st.markdown(question)

    memory_mgr = MemoryManager(db)
    wf_engine = WorkflowEngine(db)

    with st.chat_message("assistant"):
        with st.spinner("Running Situation Intelligence, Hybrid RAG & Verification..."):
            try:
                hybrid_ret = HybridRetriever(
                    embedding_manager=embedder,
                    vector_store=vector_store,
                    top_k=Config.TOP_K_RESULTS,
                    relevance_threshold=Config.RELEVANCE_THRESHOLD,
                )
                orchestrator = MultiAgentOrchestrator(
                    hybrid_retriever=hybrid_ret,
                    knowledge_graph=kg,
                )
                mem_ctx = memory_mgr.retrieve_relevant(user_id, question)
                orch_state = orchestrator.run(
                    question=question,
                    user_id=user_id,
                    chat_history=existing_messages,
                    memory_context=mem_ctx,
                )

                # Save situation & optional workflow; defer message link until assistant message ID is known
                lineage = LineageManager(db)
                cited_doc_ids = list(
                    dict.fromkeys(
                        c.doc_id
                        for c in orch_state.citations
                        if getattr(c, "doc_id", "") and c.source_type != "official"
                    )
                )
                sit_id = ""
                wf_id = ""
                if orch_state.situation and orch_state.situation.intent != "general_inquiry":
                    sit_id = save_situation_to_db(db, user_id, orch_state.situation)
                    if orch_state.suggested_steps:
                        wf_id = wf_engine.create_from_situation(
                            user_id, orch_state.situation, orch_state.suggested_steps
                        )

                answer_text = orch_state.answer
                citations_dicts = [c.to_dict() for c in orch_state.citations]
            except (EmbeddingError, VectorStoreError) as exc:
                answer_text = f"### System Error\n{exc}"
                citations_dicts = []
                orch_state = None
                cited_doc_ids = []
                sit_id = ""
                wf_id = ""

        st.markdown(answer_text)
        if orch_state:
            st.caption(
                f"Agents: {' → '.join(orch_state.activated_agents)} | "
                f"Situation: {orch_state.situation.intent if orch_state.situation else 'general'} "
                f"({orch_state.situation.jurisdiction if orch_state.situation else 'India'})"
            )
            if orch_state.evidence_report and orch_state.evidence_report.warnings:
                for w in orch_state.evidence_report.warnings:
                    st.info(f"ℹ️ {w}")
        render_citations(citations_dicts)

    assistant_msg_id = db.add_message(
        conv_id, "assistant", answer_text, citations=citations_dicts, user_id=user_id
    )
    if cited_doc_ids or (sit_id and wf_id):
        lineage_mgr = LineageManager(db)
        try:
            lineage_mgr.record_chat_turn_lineage(
                user_id=user_id,
                cited_doc_ids=cited_doc_ids,
                assistant_message_id=assistant_msg_id,
                situation_id=sit_id,
                workflow_id=wf_id,
            )
        except Exception as exc:
            lineage_mgr.enqueue_pending_chat_lineage(
                user_id=user_id,
                cited_doc_ids=cited_doc_ids,
                assistant_message_id=assistant_msg_id,
                situation_id=sit_id,
                workflow_id=wf_id,
                error_msg=str(exc),
            )
            st.warning("Lineage recording was queued for automatic retry due to a temporary error.")


def _clear_user_session_state() -> None:
    """Clear all user-specific keys from Streamlit session state."""
    for key in (
        "auth_token",
        "active_conversation_id",
        "last_doc_analysis",
        "pending_question",
    ):
        st.session_state.pop(key, None)


def delete_user_document(
    doc_record: dict,
    user_id: str,
    vector_store: FAISSVectorStore,
    kg: KnowledgeGraphStore,
    db: ConversationDatabase,
    mode: str = "standard",
) -> list[str]:
    """
    Delete a user's private document using LineageManager ('standard' or 'privacy' mode).
    Returns a list of any partial failure messages (empty list = complete success).
    """
    lineage = LineageManager(db)
    report = lineage.delete_document(
        user_id=user_id,
        doc_id=doc_record["id"],
        mode=mode,
        vector_store=vector_store,
        kg=kg,
        upload_dir=Config.UPLOADED_DOCS_DIR,
        session_cache=st.session_state,
    )
    return report.errors


def render_auth_gate(auth: AuthManager) -> dict:
    """Require validated server-side session before rendering any private data."""
    token = st.session_state.get("auth_token", "")
    if token:
        try:
            return auth.validate_session(token)
        except AuthError as exc:
            _clear_user_session_state()
            st.warning(str(exc))

    st.markdown(
        """
        <div class="lifeguard-header">
            <h1>🛡️ TATTVA — Sign In</h1>
            <p>Personal Intelligence OS · Understand Everything That Matters.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    tab_login, tab_reg = st.tabs(["🔐 Login", "📝 Register"])
    with tab_login:
        with st.form("login_form"):
            l_user = st.text_input("Username")
            l_pass = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Sign In", use_container_width=True)
            if submitted:
                try:
                    raw_tok, _ = auth.authenticate_user(l_user, l_pass)
                    st.session_state.auth_token = raw_tok
                    st.session_state.pop("active_conversation_id", None)
                    st.rerun()
                except AuthError as exc:
                    st.error(str(exc))

    with tab_reg:
        with st.form("register_form"):
            r_user = st.text_input("Choose Username (min 3 alphanumeric chars)")
            r_name = st.text_input("Display Name")
            r_pass = st.text_input("Choose Password (min 6 chars)", type="password")
            reg_sub = st.form_submit_button("Create Account", use_container_width=True)
            if reg_sub:
                try:
                    auth.register_user(r_user, r_pass, r_name)
                    raw_tok, _ = auth.authenticate_user(r_user, r_pass)
                    st.session_state.auth_token = raw_tok
                    st.session_state.pop("active_conversation_id", None)
                    st.rerun()
                except AuthError as exc:
                    st.error(str(exc))

    st.stop()


def main() -> None:
    Config.ensure_directories()
    db = get_database()
    auth = AuthManager(db)
    current_user = render_auth_gate(auth)
    user_id = current_user["id"]
    LineageManager(db).recover_pending_lineage(user_id)

    embedder = get_embedding_manager()
    vector_store = get_vector_store(embedder)
    kg = get_knowledge_graph()
    memory_mgr = MemoryManager(db)
    wf_engine = WorkflowEngine(db)
    monitor = ProactiveMonitor(db)

    if "active_conversation_id" not in st.session_state:
        convs = db.list_conversations(limit=1, user_id=user_id)
        st.session_state.active_conversation_id = (
            convs[0]["id"] if convs else db.create_conversation("New Chat", user_id=user_id)
        )

    # Sidebar
    with st.sidebar:
        st.title("🛡️ Tattva")
        st.caption(f"Signed in as **{current_user['display_name']}** (`{current_user['username']}`)")
        if st.button("🚪 Logout", use_container_width=True):
            auth.logout_session(st.session_state.get("auth_token", ""))
            _clear_user_session_state()
            st.rerun()

        with st.expander("🔐 Change Password", expanded=False):
            with st.form("change_password_form"):
                cur_pw = st.text_input("Current Password", type="password")
                new_pw = st.text_input("New Password (min 6 chars)", type="password")
                conf_pw = st.text_input("Confirm New Password", type="password")
                pw_sub = st.form_submit_button("Update Password", use_container_width=True)
                if pw_sub:
                    if new_pw != conf_pw:
                        st.error("New passwords do not match.")
                    else:
                        try:
                            auth.change_password(
                                st.session_state.get("auth_token", ""),
                                cur_pw,
                                new_pw,
                            )
                            _clear_user_session_state()
                            st.success("Password updated. Please sign in again.")
                            st.rerun()
                        except AuthError as exc:
                            st.error(str(exc))

        nav_page = st.radio(
            "Navigation",
            ["💬 AI Assistant", "📊 Dashboard", "📄 Document Intelligence", "✅ Action Center", "🧠 Memory & Alerts"],
            label_visibility="collapsed",
        )
        st.divider()

        col1, col2 = st.columns(2)
        with col1:
            if st.button("➕ New Chat", use_container_width=True):
                st.session_state.active_conversation_id = db.create_conversation("New Chat", user_id=user_id)
                st.rerun()
        with col2:
            if st.button("🗑️ Clear Chat", use_container_width=True):
                db.delete_conversation(st.session_state.active_conversation_id, user_id=user_id)
                st.session_state.active_conversation_id = db.create_conversation("New Chat", user_id=user_id)
                st.rerun()

        st.subheader("💬 Conversations")
        for conv in db.list_conversations(limit=15, user_id=user_id):
            is_active = conv["id"] == st.session_state.active_conversation_id
            c1, c2 = st.columns([5, 1])
            with c1:
                if st.button(f"{'▶ ' if is_active else ''}{conv['title']}", key=f"conv_{conv['id']}", use_container_width=True):
                    st.session_state.active_conversation_id = conv["id"]
                    st.rerun()
            with c2:
                if st.button("✕", key=f"del_{conv['id']}"):
                    db.delete_conversation(conv["id"], user_id=user_id)
                    rem = db.list_conversations(limit=1, user_id=user_id)
                    st.session_state.active_conversation_id = rem[0]["id"] if rem else db.create_conversation("New Chat", user_id=user_id)
                    st.rerun()

        st.divider()
        st.subheader("📄 Upload Personal PDF")
        uploaded_file = st.file_uploader("Upload PDF", type=["pdf"], label_visibility="collapsed")
        if uploaded_file is not None and st.button("📥 Analyze & Index PDF", use_container_width=True):
            handle_pdf_upload(uploaded_file, vector_store, embedder, kg, db, user_id)

        st.divider()
        docs = vector_store.get_ingested_documents(owner_id=user_id)
        st.metric("Indexed Chunks", vector_store.total_chunks)
        st.caption(f"Embedding: `{embedder.model_name}` | Vector: `{vector_store.active_backend}`")
        if docs:
            with st.expander(f"Knowledge Library ({len(docs)})"):
                for d in docs:
                    badge = "🟢 Official" if d["source_type"] == "official" else "🟡 Private"
                    st.markdown(f"**{d['document_name']}** ({badge}, {d['chunk_count']} chunks)")

    # Header
    st.markdown(
        """
        <div class="lifeguard-header">
            <h1>🛡️ TATTVA</h1>
            <p>Personal Intelligence Operating System · Understand Everything That Matters.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if not Config.GEMINI_API_KEY or Config.GEMINI_API_KEY == "your_gemini_api_key_here":
        st.warning("⚠️ **GEMINI_API_KEY is not configured** in `.env`. Retrieval, Document Intelligence, and Workflows still work locally.")

    # Route Views
    if nav_page == "💬 AI Assistant":
        messages = db.get_messages(st.session_state.active_conversation_id, user_id=user_id)
        if not messages:
            st.markdown(
                "<div class='welcome-card'><strong>Welcome to Tattva!</strong><br>"
                "Ask in English, Hindi, or Hinglish. I combine Hybrid RAG, Situation Intelligence, "
                "Personal Documents, and Evidence Verification with page-level citations.</div>",
                unsafe_allow_html=True,
            )
            q_cols = st.columns(2)
            for idx, q in enumerate(SUGGESTED_QUESTIONS):
                with q_cols[idx % 2]:
                    if st.button(q, key=f"sug_{idx}", use_container_width=True):
                        st.session_state.pending_question = q
                        st.rerun()

        for msg in messages:
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])
                if msg["role"] == "assistant" and msg.get("citations"):
                    render_citations(msg["citations"])

        pending = st.session_state.pop("pending_question", None)
        user_input = st.chat_input("Ask about PAN, Passport, Driving Licence, Aadhaar, or your uploaded documents...")
        if pending or user_input:
            process_user_question(pending or user_input, db, vector_store, embedder, kg, user_id)

    elif nav_page == "📊 Dashboard":
        st.subheader("📊 Citizen Situation & Activity Dashboard")
        with db._connect() as conn:
            sits = [dict(r) for r in conn.execute("SELECT * FROM situations WHERE user_id = ? ORDER BY updated_at DESC;", (user_id,)).fetchall()]
        wfs = wf_engine.list_workflows(user_id)
        notifs = monitor.list_notifications(user_id, unread_only=True)

        m1, m2, m3 = st.columns(3)
        m1.metric("Active Situations", len(sits))
        m2.metric("Active Workflows", len(wfs))
        m3.metric("Unread Alerts", len(notifs))

        st.markdown("### Active Real-Life Situations")
        if not sits:
            st.info("No active situations detected yet. Ask a procedural question in AI Assistant!")
        for s in sits:
            st.markdown(f"- **{s['title']}** | Jurisdiction: `{s['jurisdiction']}` | Urgency: `{s['urgency']}` | Deadline: `{s['deadline'] or 'None'}`")

    elif nav_page == "📄 Document Intelligence":
        st.subheader("📄 Document Intelligence")
        with db._connect() as conn:
            priv_docs = [dict(r) for r in conn.execute("SELECT * FROM documents WHERE owner_id = ? ORDER BY created_at DESC;", (user_id,)).fetchall()]
        if not priv_docs:
            st.info("Upload a PDF in the sidebar to inspect extracted dates, financial terms, obligations, and risk flags.")
        for d in priv_docs:
            with st.expander(f"{d['document_name']} ({d['category']})", expanded=True):
                st.write(d["extracted_summary"])
                if d.get("expiry_date"):
                    st.caption(f"Confirmed Expiry Date: **{d['expiry_date']}**")
                facts = json.loads(d["extracted_facts_json"] or "{}")
                for key_name, label in [
                    ("important_dates", "📅 Important Dates"),
                    ("financial_terms", "💰 Financial Terms"),
                    ("obligations", "📌 Obligations"),
                    ("risk_flags", "⚠️ Risk Flags"),
                ]:
                    items = facts.get(key_name, [])
                    if items:
                        st.markdown(f"**{label}:**")
                        for it in items[:5]:
                            st.markdown(f"- {it['value']} *(Page {it['page_number']})*")
                del_c1, del_c2 = st.columns(2)
                if del_c1.button("🗑️ Standard Delete", key=f"deldoc_{d['id']}"):
                    del_errors = delete_user_document(d, user_id, vector_store, kg, db, mode="standard")
                    if del_errors:
                        st.error("Partial deletion failure: " + "; ".join(del_errors))
                    else:
                        st.success(f"Deleted '{d['document_name']}' (standard mode).")
                        st.rerun()
                if del_c2.button("🔒 Privacy Delete (All Derived)", key=f"privdel_{d['id']}"):
                    del_errors = delete_user_document(d, user_id, vector_store, kg, db, mode="privacy")
                    if del_errors:
                        st.error("Partial deletion failure: " + "; ".join(del_errors))
                    else:
                        st.success(f"Privacy-deleted '{d['document_name']}' and all derived records.")
                        st.rerun()

    elif nav_page == "✅ Action Center":
        st.subheader("✅ Action Center & Guided Workflows")
        wfs = wf_engine.list_workflows(user_id)
        if not wfs:
            st.info("No active workflows yet. Ask a 'how to apply/renew' question in AI Assistant to generate a guided plan.")
        for wf in wfs:
            with st.expander(f"📋 {wf['title']} ({wf['status']})", expanded=True):
                tasks = wf_engine.get_tasks(wf["id"], user_id=user_id)
                for t in tasks:
                    c1, c2, c3 = st.columns([5, 2, 2])
                    c1.markdown(f"**{t['step_order']}. {t['title']}** — `{t['status']}`")
                    if t["requires_approval"] and not t["approved_by_user"]:
                        if c2.button("Approve Step", key=f"app_{t['id']}"):
                            wf_engine.approve_task(user_id, t["id"])
                            st.rerun()
                    if t["status"] != "completed":
                        if c3.button("Mark Done", key=f"done_{t['id']}"):
                            try:
                                wf_engine.update_task_status(user_id, t["id"], "completed")
                                st.rerun()
                            except PermissionError as exc:
                                st.warning(str(exc))

    elif nav_page == "🧠 Memory & Alerts":
        st.subheader("🧠 Permissioned Memory & Proactive Alerts")
        col_m, col_n = st.columns(2)
        with col_m:
            st.markdown("### Stored User Context")
            new_mem = st.text_input("Add personal context (with consent)")
            if st.button("Save Memory") and new_mem.strip():
                memory_mgr.save_memory(user_id, new_mem.strip(), consent_granted=True)
                st.rerun()
            for m in memory_mgr.list_memories(user_id):
                mc1, mc2 = st.columns([5, 1])
                mc1.markdown(f"- `{m['category']}`: {m['content']}")
                if mc2.button("🗑️", key=f"delm_{m['id']}"):
                    memory_mgr.delete_memory(user_id, m["id"])
                    st.rerun()
        with col_n:
            st.markdown("### Proactive Notifications")
            if st.button("🔄 Run Proactive Checks"):
                created = monitor.run_checks(user_id, consent_enabled=True)
                st.success(f"Generated {created} new alert(s).")
            for n in monitor.list_notifications(user_id):
                st.markdown(f"- **{'[NEW] ' if not n['is_read'] else ''}{n['title']}**: {n['message']}")


if __name__ == "__main__":
    main()
