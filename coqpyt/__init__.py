"""CoqPyt: Python client for coq-lsp proof navigation.

The contract-aware proof closing and targeted reduction inspection added
for the computable-selector scenario are re-exported here; the main
file interaction classes remain available from their modules:

    from coqpyt.coq.base_file import CoqFile
    from coqpyt.coq.proof_file import ProofFile
"""

from coqpyt.coq.contracts import (
    BatchReductionReport,
    ClosureKind,
    ProofContract,
    ProofEndResult,
    ReductionResult,
    ReductionStatus,
    TargetContractCheck,
    contract_from_closure,
    contract_matches,
    closure_kind_from_text,
    extract_declared_name,
    parse_contract_markers,
    parse_compute_output,
    split_vernac_commands,
)
from coqpyt.coq.exceptions import (
    ContractMismatchError,
    ProofClosureError,
    ReductionBudgetExceeded,
)
from coqpyt.coq.reduction import (
    ReductionInspector,
    check_reductions,
    format_reduction,
    result_has_concrete_value,
    run_compute_query,
)

__all__ = [
    "ProofContract",
    "ClosureKind",
    "ReductionStatus",
    "ProofEndResult",
    "ReductionResult",
    "TargetContractCheck",
    "BatchReductionReport",
    "ContractMismatchError",
    "ProofClosureError",
    "ReductionBudgetExceeded",
    "ReductionInspector",
    "check_reductions",
    "run_compute_query",
    "format_reduction",
    "result_has_concrete_value",
    "contract_matches",
    "contract_from_closure",
    "closure_kind_from_text",
    "extract_declared_name",
    "parse_contract_markers",
    "parse_compute_output",
    "split_vernac_commands",
]
