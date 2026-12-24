"""
Base Connector Interface for TATTVA External Integrations (Phase 10).
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ConnectorResult:
    external_ref: str
    state: str  # "submitted" | "verified_delivered" | "failed" | "uncertain"
    http_status: int = 0
    message: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)


class BaseConnector(ABC):
    connector_type: str = ""
    required_scopes: tuple[str, ...] = ()

    @abstractmethod
    def health_check(self, endpoint_url: str) -> dict[str, Any]:
        """Validate connector configuration and destination safety."""

    @abstractmethod
    def execute(
        self,
        endpoint_url: str,
        secret: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> ConnectorResult:
        """Execute an outbound operation and return verifiable result state."""

    @abstractmethod
    def verify_state(self, endpoint_url: str, external_ref: str) -> str:
        """Verify external delivery state when supported."""
