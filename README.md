# 🛡️ TATTVA — Personal Intelligence OS

**Understand Everything That Matters.**

*Evidence before eloquence. Trust before autonomy. User control before automation.*

---

## 1. Project Introduction

**TATTVA** (formerly LifeGuard AI) is an evidence-grounded Personal Intelligence Operating System with a shared FastAPI `/api/v1/` backend, durable background jobs, multi-source document lineage, and a Streamlit web interface.

Instead of relying on an LLM's unverified internal memory, Tattva retrieves relevant passages directly from official government PDF documents stored in a local vector database and generates structured answers with page-level citations.

---

## 2. Project Objectives

- Help Indian citizens navigate public-service procedures in clear, simple language.
- Ground every factual claim in retrieved PDF documents.
- Provide transparent, inspectable source citations (document name, page number, and supporting excerpt).
- Refuse to guess or fabricate rules when the knowledge base lacks supporting evidence.
- Keep the codebase modular, clean, and easy for beginners to understand and extend.

---

## 3. Main Features

- **Document Ingestion Pipeline**: Extracts text from PDFs in `data/government_docs/`, preserves page numbers and metadata, cleans formatting artifacts, and chunks text along natural paragraph/sentence boundaries.
- **Semantic Vector Search**: Uses Sentence Transformers (`all-MiniLM-L6-v2`) and FAISS (`IndexFlatIP`) for fast local cosine-similarity search with duplicate-document prevention.
- **Relevance-Gated Retrieval**: Filters out low-relevance chunks using a configurable similarity threshold (`RELEVANCE_THRESHOLD`) so irrelevant passages are never passed to the LLM.
- **Grounded Gemini Integration**: Uses Google Gemini (`google-genai` SDK) with strict system instructions and graceful error/rate-limit handling.
- **Page-Level Citations**: Displays expandable citations below each answer so users can verify the exact retrieved text.
- **PDF Upload in UI**: Lets users upload additional PDFs (marked clearly as **User Uploaded**, separate from **Official** documents).
- **SQLite Conversation History**: Persists chats, messages, and citations locally in `database/lifeguard.db`.

---

## 4. Technology Stack

| Component | Technology |
| :--- | :--- |
| Language | Python 3.11+ |
| Frontend | Streamlit |
| LLM Provider | Google Gemini API (`google-genai`) |
| Embeddings | Sentence Transformers (`all-MiniLM-L6-v2`) |
| Vector Database | FAISS (`faiss-cpu`) |
| PDF Processing | `pypdf` |
| Conversation Storage | SQLite (`sqlite3`) |
| Config & Secrets | `python-dotenv` |
| Testing | `pytest` |

---

## 5. Architecture Explanation

```text
USER QUESTION
      ↓
STREAMLIT CHAT INTERFACE (app.py)
      ↓
EMBEDDING GENERATION (src/embeddings.py)
      ↓
FAISS VECTOR SEARCH + THRESHOLD FILTER (src/vector_store.py, src/retriever.py)
      ↓
RELEVANT DOCUMENT CHUNKS + METADATA
      ↓
CONTEXT & PROMPT CONSTRUCTION (src/prompt_template.py)
      ↓
GOOGLE GEMINI LLM (src/llm.py)
      ↓
CITATION EXTRACTION (src/citations.py)
      ↓
FINAL ANSWER WITH EXPANDABLE SOURCES + SQLITE HISTORY (src/database.py)
```

If no retrieved chunk meets `RELEVANCE_THRESHOLD` (or if the vector database is empty), `src/rag_pipeline.py` skips the LLM call and informs the user that the answer cannot be verified from the available documents.

---

## 6. Folder Structure

```text
LifeGuard-AI/
├── app.py                     # Streamlit web interface
├── config.py                  # Central configuration & .env loader
├── requirements.txt           # Python dependencies
├── .env.example               # Template for environment variables
├── .gitignore                 # Excludes .env, venv, local DBs & indexes
├── README.md                  # Project documentation
├── data/
│   ├── government_docs/       # Place official government PDFs here
│   ├── uploaded_docs/         # User-uploaded PDFs from the Streamlit UI
│   └── processed/             # Optional processed artifacts
├── vectorstore/               # Saved FAISS index (index.faiss, metadata.json)
├── database/                  # SQLite database (lifeguard.db)
├── src/
│   ├── __init__.py
│   ├── document_loader.py     # PDF validation & page-by-page text extraction
│   ├── text_chunker.py        # Paragraph/sentence-aware chunking with overlap
│   ├── embeddings.py          # SentenceTransformer embedding generator
│   ├── vector_store.py        # FAISS index management & duplicate protection
│   ├── retriever.py           # Semantic search + relevance threshold filter
│   ├── llm.py                 # Modular LLM provider (Google Gemini)
│   ├── prompt_template.py     # System prompt & context builder
│   ├── rag_pipeline.py        # End-to-end RAG orchestration
│   ├── citations.py           # Verifiable source citation builder
│   ├── database.py            # SQLite conversation history
│   └── utils.py               # Text cleaning, hashing, PDF validation
└── scripts/
    ├── ingest_documents.py    # CLI script to index official PDFs
    └── test_rag.py            # Pytest suite & 35-question benchmark runner
```

---

## 7. Installation Instructions

1. **Navigate to the project directory**:
   ```bash
   cd LifeGuard-AI
   ```

2. **Create and activate a virtual environment** (Python 3.11+):
   - **Windows (PowerShell)**:
     ```powershell
     python -m venv venv
     .\venv\Scripts\Activate.ps1
     ```
   - **macOS / Linux**:
     ```bash
     python3 -m venv venv
     source venv/bin/activate
     ```

3. **Install dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

---

## 8. Environment Variable Configuration

1. **Get a Google Gemini API Key**:
   - Visit [Google AI Studio](https://aistudio.google.com/apikey) and create an API key.

2. **Create your `.env` file**:
   - **Windows (PowerShell)**:
     ```powershell
     Copy-Item .env.example .env
     ```
   - **macOS / Linux**:
     ```bash
     cp .env.example .env
     ```

3. **Edit `.env`** and paste your key:
   ```env
   GEMINI_API_KEY=your_actual_gemini_api_key_here
   GEMINI_MODEL=gemini-3.5-flash-lite
   EMBEDDING_MODEL=all-MiniLM-L6-v2
   ```

---

## 9. How to Add Official Government PDFs

Download official citizen guides, FAQs, or manuals (for example from `incometax.gov.in`, `passportindia.gov.in`, `parivahan.gov.in`, `uidai.gov.in`, or `eci.gov.in`) and place the `.pdf` files inside:

```text
data/government_docs/
```

*(Optional)* You can also add a `metadata.json` file in `data/government_docs/` to attach `document_name`, `source_url`, `government_department`, and `topic` to each filename:

```json
{
  "passport_seva_guide.pdf": {
    "document_name": "Passport Seva Citizen Guidelines",
    "government_department": "Ministry of External Affairs",
    "source_url": "https://www.passportindia.gov.in",
    "topic": "Passport"
  }
}
```

---

## 10. How to Ingest Documents

Run the ingestion script to extract text, generate embeddings, and build the FAISS index:

```bash
python scripts/ingest_documents.py
```

To rebuild the vector store from scratch:

```bash
python scripts/ingest_documents.py --rebuild
```

---

## 11. How to Run the Application

Start the Streamlit app:

```bash
streamlit run app.py
```

Then open the local URL shown in your terminal (typically `http://localhost:8501`).

---

## 12. How to Test the RAG Pipeline

Run the automated unit & integration tests (covers PDF extraction, chunking, embeddings, FAISS, retrieval, citations, unsupported questions, and SQLite history):

```bash
pytest scripts/test_rag.py -v
```

Once you have ingested official PDFs into `vectorstore/`, run the 35-question retrieval benchmark:

```bash
python scripts/test_rag.py --benchmark
```

---

## 13. Example Questions

- *How can I apply for a PAN card?*
- *What documents are required for a passport?*
- *How can I renew my driving licence?*
- *How do I update my Aadhaar address?*
- *How can I apply for a caste certificate?*
- *What is the process for obtaining a birth certificate?*
- *How can I check my voter ID details?*

---

## 14. Known Limitations

- **No OCR in MVP**: Scanned or image-only PDFs without selectable text cannot be processed yet; the app detects them and notifies the user clearly.
- **Local MVP Security**: Secrets are stored locally in `.env`, and uploaded PDFs/SQLite history are stored on the local filesystem without multi-user authentication or encryption at rest. Do not deploy this local MVP directly to public multi-tenant production without adding authentication, rate limiting, and hardened storage.
- **English Only (MVP)**: Initial version targets English-language government PDFs.
- **Static Snapshot**: Answers reflect only the documents currently indexed in `vectorstore/`.

---

## 15. Future Improvements

- OCR support (e.g., Tesseract / PaddleOCR) for scanned government forms and circulars.
- Hindi, Hinglish, and Indian regional language support.
- Hybrid search (BM25 keyword + FAISS vector search) and cross-encoder reranking.
- State-aware filtering and government procedure checklists.
- Automated source freshness checks and effective-date verification.
