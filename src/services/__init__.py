"""
Shared application service layer for TATTVA (Phase 5).

Both FastAPI (`/api/v1/`) and the Streamlit UI (`app.py`) call these
framework-independent services, ensuring a single source of truth for
authentication, authorization, tenant context, documents, conversations,
background jobs, and intelligence orchestration.
"""

from src.services.action_service import ActionService
from src.services.auth_service import AuthService
from src.services.connector_service import ConnectorService
from src.services.conversation_service import ConversationService
from src.services.document_service import DocumentService
from src.services.intelligence_service import IntelligenceService

__all__ = [
    "ActionService",
    "AuthService",
    "ConnectorService",
    "ConversationService",
    "DocumentService",
    "IntelligenceService",
]
