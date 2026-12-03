"""Data-to-Decision public Python package API."""

from d2d.core.contracts import (
    Alternative,
    ClaimKind,
    Confidence,
    Decision,
    DecisionClaim,
    DecisionTrace,
    Evidence,
)
from d2d.engine import (
    AuthorizationError,
    Engine,
    EngineCapability,
    EngineClosedError,
    EngineConfig,
    EngineError,
    ExecutionContext,
    HumanProposalRequest,
    IntegrityReport,
    QueryRequest,
    QueryResult,
    UnsupportedBackendError,
)
from d2d.protocols import (
    DataSource,
    EvidenceReader,
    EvidenceStore,
    QueryExecutor,
    QueryPlanner,
    QueryPlannerIdentity,
    TraceStore,
    TraceVerification,
)

__version__ = "0.0.2"

__all__ = [
    "__version__",
    "Alternative",
    "AuthorizationError",
    "ClaimKind",
    "Confidence",
    "Decision",
    "DecisionClaim",
    "DataSource",
    "DecisionTrace",
    "Engine",
    "EngineCapability",
    "EngineClosedError",
    "EngineConfig",
    "EngineError",
    "Evidence",
    "EvidenceReader",
    "EvidenceStore",
    "ExecutionContext",
    "HumanProposalRequest",
    "IntegrityReport",
    "QueryExecutor",
    "QueryPlanner",
    "QueryPlannerIdentity",
    "QueryRequest",
    "QueryResult",
    "TraceStore",
    "TraceVerification",
    "UnsupportedBackendError",
]
