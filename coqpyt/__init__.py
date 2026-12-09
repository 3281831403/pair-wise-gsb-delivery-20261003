"""CoqPyt: Python client for coq-lsp proof navigation."""

from coqpyt.coq.sections import (
    ContractCompatibility,
    SectionArgument,
    SectionClosureComparison,
    SectionContract,
    SectionContractInspector,
    SectionContractNotFound,
    SectionContractQueryError,
    check_contract_arguments,
    compare_contracts,
)

__all__ = [
    "ContractCompatibility",
    "SectionArgument",
    "SectionClosureComparison",
    "SectionContract",
    "SectionContractInspector",
    "SectionContractNotFound",
    "SectionContractQueryError",
    "check_contract_arguments",
    "compare_contracts",
]
