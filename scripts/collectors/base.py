"""Contratos base tipados para conectores externos e avaliação de localização."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

ConnectorStatus = Literal[
    "ok",
    "partial",
    "error",
    "disabled",
    "awaiting_key",
    "missing_dependency",
]


@dataclass(frozen=True)
class LocationEval:
    """Resultado estruturado da avaliação de localidade/modelo sem mutar dicts."""

    allowed: bool
    is_restricted: bool
    label: str
    job_type: str = ""
    reason: str = ""


@dataclass
class ConnectorResult:
    """Contrato padronizado de retorno/telemetria por conector."""

    source: str
    status: ConnectorStatus
    jobs: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_stats_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status,
            "raw": len(self.jobs),
        }
        payload.update(self.metrics)
        if self.errors:
            payload["errors"] = self.errors[:5]
        return payload


def resolve_connector_status(raw_count: int, errors: list[str]) -> ConnectorStatus:
    """Determina status real sem mascarar falhas parciais como 'ok'."""
    if not errors:
        return "ok"
    return "partial" if raw_count > 0 else "error"


class BaseConnector(Protocol):
    """Protocolo para coletores externos modulares."""

    name: str

    def collect(
        self,
        perfil: dict[str, Any],
        hours: int,
        seen_ids: set[str],
        seen_fps: set[str],
    ) -> ConnectorResult: ...
