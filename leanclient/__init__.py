import logging

from .base_client import LSPProtocolError
from .utils import DocumentContentChange, SemanticTokenProcessor
from .single_file_client import SingleFileClient
from .client import LeanLSPClient
from .pool import LeanClientPool
from .file_manager import DiagnosticsResult
from .aio.equivalence import (
    BudgetExceeded,
    ComparisonResult,
    Counterexample,
    EquivalenceKind,
    EquivalenceReport,
    KernelCertificate,
    ObservationScope,
    STUTTER,
    compare_traces,
    compare_trial_results,
    traces_equivalent,
)

__all__ = [
    "BudgetExceeded",
    "ComparisonResult",
    "Counterexample",
    "DiagnosticsResult",
    "DocumentContentChange",
    "EquivalenceKind",
    "EquivalenceReport",
    "KernelCertificate",
    "ObservationScope",
    "SemanticTokenProcessor",
    "SingleFileClient",
    "STUTTER",
    "LeanLSPClient",
    "LeanClientPool",
    "LSPProtocolError",
    "compare_traces",
    "compare_trial_results",
    "traces_equivalent",
]

# Configure default logging (users can override)
logging.getLogger(__name__).addHandler(logging.NullHandler())
