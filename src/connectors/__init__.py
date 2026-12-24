"""
Modular External Connector Architecture for TATTVA (Phase 10).
"""

from src.connectors.base import BaseConnector, ConnectorResult
from src.connectors.crypto import decrypt_secret, encrypt_secret, rotate_encrypted_secret
from src.connectors.ssrf import SSRFError, validate_https_destination
from src.connectors.webhook import WebhookConnector, sign_webhook_payload, verify_webhook_signature

__all__ = [
    "BaseConnector",
    "ConnectorResult",
    "SSRFError",
    "WebhookConnector",
    "decrypt_secret",
    "encrypt_secret",
    "rotate_encrypted_secret",
    "sign_webhook_payload",
    "validate_https_destination",
    "verify_webhook_signature",
]
