"""Data-to-Decision public Python package API."""

from d2d.core.contracts import DecisionTrace, Evidence
from d2d.engine import (
    AuthorizationError,
    Engine,
    EngineCapability,
    EngineClosedError,
    EngineConfig,
    EngineError,
    ExecutionContext,
    IntegrityReport,
    QueryRequest,
    QueryResult,
    UnsupportedBackendError,
)

__version__ = "0.0.2"

__all__ = [
    "__version__",
    "AuthorizationError",
    "DecisionTrace",
    "Engine",
    "EngineCapability",
    "EngineClosedError",
    "EngineConfig",
    "EngineError",
    "Evidence",
    "ExecutionContext",
    "IntegrityReport",
    "QueryRequest",
    "QueryResult",
    "UnsupportedBackendError",
]
