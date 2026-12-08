"""Targeted reduction inspection for selected Coq declarations.

CoqPyt already captures Coq info messages (such as ``Print`` and
``Locate`` output) as LSP diagnostics by appending a query command to a
shadow document and reading the diagnostic at the query line.  This module
uses the same channel for ``Compute`` queries, with three additions:

* per-declaration structured :class:`ReductionResult` values instead of
  raw message strings;
* an explicit :data:`ReductionStatus.BUDGET_EXCEEDED` status when the Coq
  server/operation budget is exhausted;
* a reusable :class:`ReductionInspector` for a sequence of independent
  small functions.  One persistent probe document is reused for the whole
  batch and each selected name costs one incremental ``Compute`` command;
  the inspector never re-runs or re-parses the proof bodies of the other
  declarations.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from coqpyt.coq.contracts import (
    BatchReductionReport,
    ReductionResult,
    ReductionStatus,
    build_reduction_result,
    normalize_value,
)
from coqpyt.lsp.structs import ErrorCodes, ResponseError

logger = logging.getLogger(__name__)

ComputeRequest = Union[str, Tuple[str, Optional[str]], Dict[str, Any]]


def _endpoint_timeout(probe: Any) -> Optional[float]:
    client = getattr(probe, "coq_lsp_client", None)
    endpoint = getattr(client, "lsp_endpoint", None)
    return getattr(endpoint, "timeout", None)


def _set_endpoint_timeout(probe: Any, timeout: Optional[float]) -> None:
    client = getattr(probe, "coq_lsp_client", None)
    endpoint = getattr(client, "lsp_endpoint", None)
    if endpoint is not None and timeout is not None:
        endpoint.timeout = timeout


def _diagnostics_for_uri(probe: Any, uri: str) -> List[Any]:
    client = getattr(probe, "coq_lsp_client", None)
    endpoint = getattr(client, "lsp_endpoint", None)
    diagnostics = getattr(endpoint, "diagnostics", {})
    return list(diagnostics.get(uri, []) or [])


def _probe_uri(probe: Any) -> str:
    path = getattr(probe, "path", None)
    if path:
        return f"file://{path}"
    return ""


def _find_compute_message(
    probe: Any, term: str, line: int
) -> Tuple[Optional[str], Optional[int]]:
    """Return ``(message, severity)`` for the Compute query at ``line``."""
    # Preferred path: CoqPyt's own query/diagnostic grouping.
    get_diagnostics = getattr(probe, "get_diagnostics", None)
    if callable(get_diagnostics):
        try:
            message = get_diagnostics("Compute", term, line)
        except Exception:  # pragma: no cover - defensive fallback
            logger.debug("get_diagnostics failed for Compute %r", term, exc_info=True)
            message = None
        if message is not None:
            severity = _severity_at_line(probe, line)
            return message, severity

    # Fallback: scan the raw diagnostics of the probe document.
    uri = _probe_uri(probe)
    candidates = []
    for diagnostic in _diagnostics_for_uri(probe, uri):
        start_line = diagnostic.range.start.line
        end_line = getattr(diagnostic.range.end, "line", start_line)
        if start_line <= line <= end_line or abs(start_line - line) <= 1:
            candidates.append(diagnostic)
    if not candidates:
        return None, None
    # Prefer the diagnostic whose range is exactly on the query line and
    # whose message looks like Compute output.
    candidates.sort(key=lambda d: (abs(d.range.start.line - line), d.severity != 1))
    diagnostic = candidates[0]
    return diagnostic.message, getattr(diagnostic, "severity", None)


def _severity_at_line(probe: Any, line: int) -> Optional[int]:
    uri = _probe_uri(probe)
    for diagnostic in _diagnostics_for_uri(probe, uri):
        if diagnostic.range.start.line == line:
            return getattr(diagnostic, "severity", None)
    return None


def run_compute_query(
    probe: Any,
    term: str,
    *,
    budget: Optional[float] = None,
    expected: Optional[str] = None,
    stuck_names: Optional[List[str]] = None,
) -> ReductionResult:
    """Run one ``Compute <term>.`` query against an ``_AuxFile``-like probe.

    The probe only needs ``append``/``truncate``/``read``/``didChange`` and
    the CoqPyt LSP client attribute.  This function never raises for Coq
    or budget failures; they are reported as structured
    :class:`ReductionResult` statuses.
    """
    term = term.strip()
    marker = f"\nCompute {term}."
    started = time.perf_counter()
    previous_timeout = _endpoint_timeout(probe)
    if budget is not None:
        _set_endpoint_timeout(probe, float(budget))

    message: Optional[str] = None
    severity: Optional[int] = None
    failure_status: Optional[ReductionStatus] = None
    failure_error: Optional[str] = None
    try:
        probe.append(marker)
        try:
            probe.didChange()
        except ResponseError as error:
            if error.code in (
                ErrorCodes.ServerTimeout.value,
                ErrorCodes.ServerQuit.value,
            ):
                if error.code == ErrorCodes.ServerTimeout.value:
                    failure_status = ReductionStatus.BUDGET_EXCEEDED
                    failure_error = (
                        f"Coq/LSP timeout after {budget}s"
                        if budget
                        else "Coq/LSP timeout"
                    )
                else:
                    failure_status = ReductionStatus.UNAVAILABLE
                    failure_error = f"coq-lsp server quit: {error.message}"
            else:
                failure_status = ReductionStatus.ERROR
                failure_error = str(error)
        except TimeoutError:
            failure_status = ReductionStatus.BUDGET_EXCEEDED
            failure_error = (
                f"Coq budget timeout after {budget}s"
                if budget
                else "Coq budget timeout"
            )
        except Exception as error:  # pragma: no cover - backend dependent
            failure_status = ReductionStatus.ERROR
            failure_error = f"{type(error).__name__}: {error}"

        if failure_status is None:
            last_line = len(probe.read().split("\n")) - 1
            message, severity = _find_compute_message(probe, term, last_line)
    finally:
        _set_endpoint_timeout(probe, previous_timeout)
        try:
            probe.truncate(marker)
        except Exception:  # pragma: no cover - cleanup best effort
            logger.debug(
                "Failed to truncate Compute marker for %r", term, exc_info=True
            )

    elapsed = time.perf_counter() - started
    if failure_status is not None:
        return ReductionResult(
            name=term,
            status=failure_status,
            elapsed=elapsed,
            budget=budget,
            error=failure_error,
        )
    if message is None:
        return ReductionResult(
            name=term,
            status=ReductionStatus.UNAVAILABLE,
            elapsed=elapsed,
            budget=budget,
            error="No Compute diagnostic was produced for the selected declaration",
        )
    return build_reduction_result(
        term,
        message,
        elapsed=elapsed,
        budget=budget,
        expected=expected,
        stuck_names=stuck_names,
        severity=severity,
    )


class ReductionInspector:
    """Check reduction results of selected declarations in one Coq file.

    The inspector owns a shadow probe document (a copy of ``file_path``)
    backed by its own coq-lsp client.  A batch reuses that probe and sends
    one incremental ``Compute`` query per selected name.

    Example::

        with ReductionInspector("examples/selector_contract/reduction_batch.v") as inspector:
            report = inspector.compute_many(["small_f3", "small_f7"])
            for result in report.results:
                print(result.name, result.status, result.value)

    Args:
        file_path: Coq file containing the declarations.
        timeout: Default coq-lsp operation timeout in seconds.
        budget: Optional per-query Coq budget in seconds; a query exceeding
            it yields ``ReductionStatus.BUDGET_EXCEEDED``.
        coq_lsp_options: Extra command-line options for coq-lsp.
        workspace: Optional workspace URI root passed to coq-lsp.
        copy_file: If True (default), copy the file into the probe
            document; otherwise the probe opens the file path directly.
    """

    def __init__(
        self,
        file_path: str,
        *,
        timeout: int = 60,
        budget: Optional[float] = None,
        coq_lsp_options: Optional[Tuple[str, ...]] = None,
        workspace: Optional[str] = None,
        copy_file: bool = True,
    ):
        self.file_path = file_path
        self.timeout = timeout
        self.budget = budget
        self.coq_lsp_options = coq_lsp_options
        self.workspace = workspace
        self.copy_file = copy_file
        self._aux: Any = None
        self._session_id = uuid.uuid4().hex[:8]

    def __enter__(self) -> "ReductionInspector":
        self.open()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def open(self) -> "ReductionInspector":
        if self._aux is not None:
            return self
        # Lazy import to avoid an import cycle with coqpyt.coq.proof_file.
        from coqpyt.coq.proof_file import _AuxFile

        self._aux = _AuxFile(
            self.file_path,
            coq_lsp_options=self.coq_lsp_options,
            copy=self.copy_file,
            workspace=self.workspace,
            timeout=self.timeout,
        )
        self._aux.didOpen()
        return self

    def close(self) -> None:
        if self._aux is None:
            return
        try:
            self._aux.close()
        except Exception:  # pragma: no cover - cleanup best effort
            logger.debug("ReductionInspector probe close failed", exc_info=True)
        finally:
            self._aux = None

    def _reset_probe(self) -> None:
        logger.info("Resetting reduction probe %s after a budget/session failure",
                    self._session_id)
        self.close()
        self.open()

    @staticmethod
    def _parse_request(
        request: ComputeRequest,
    ) -> Tuple[str, Optional[str], Optional[List[str]]]:
        if isinstance(request, str):
            return request, None, None
        if isinstance(request, tuple):
            if len(request) == 2:
                term, expected = request
                return term, expected, None
            if len(request) == 3:
                term, expected, stuck_names = request
                return term, expected, stuck_names
        if isinstance(request, dict):
            return (
                request["name"] if "name" in request else request["term"],
                request.get("expected"),
                request.get("stuck_names"),
            )
        raise TypeError(f"Unsupported reduction request: {request!r}")

    def compute(
        self,
        request: ComputeRequest,
        *,
        budget: Optional[float] = None,
    ) -> ReductionResult:
        """Check one selected declaration/term."""
        self.open()
        term, expected, stuck_names = self._parse_request(request)
        result = run_compute_query(
            self._aux,
            term,
            budget=budget if budget is not None else self.budget,
            expected=expected,
            stuck_names=stuck_names,
        )
        if result.status in (
            ReductionStatus.BUDGET_EXCEEDED,
            ReductionStatus.UNAVAILABLE,
        ):
            # The shared probe client may have been torn down by the timeout
            # path; rebuild it so the remaining batch stays usable.
            self._reset_probe()
        return result

    def compute_many(
        self,
        requests: Sequence[ComputeRequest],
        *,
        budget: Optional[float] = None,
    ) -> BatchReductionReport:
        """Check a sequence of independent selected declarations.

        The same probe document and coq-lsp session are reused; only one
        incremental query command is sent per declaration.
        """
        started = time.perf_counter()
        results: List[ReductionResult] = []
        for request in requests:
            results.append(self.compute(request, budget=budget))
        return BatchReductionReport(
            results=results, elapsed=time.perf_counter() - started
        )


def check_reductions(
    file_path: str,
    names: Sequence[ComputeRequest],
    *,
    timeout: int = 60,
    budget: Optional[float] = None,
    coq_lsp_options: Optional[Tuple[str, ...]] = None,
    workspace: Optional[str] = None,
) -> BatchReductionReport:
    """Convenience one-shot batch reduction check."""
    with ReductionInspector(
        file_path,
        timeout=timeout,
        budget=budget,
        coq_lsp_options=coq_lsp_options,
        workspace=workspace,
    ) as inspector:
        return inspector.compute_many(names)


def result_has_concrete_value(result: ReductionResult) -> bool:
    """Whether a reduction result observes a concrete computed witness."""
    if result.status is not ReductionStatus.OK:
        return False
    if result.matches_expected is not None:
        return bool(result.matches_expected)
    return bool(result.concrete and result.value)


def format_reduction(result: ReductionResult) -> str:
    """Human-readable one-line rendering of a reduction result."""
    if result.status is ReductionStatus.OK or result.status is ReductionStatus.STUCK:
        suffix = f" : {result.type_text}" if result.type_text else ""
        expected = ""
        if result.expected is not None:
            expected = f" (expected {normalize_value(result.expected)!r}, " \
                        f"match={result.matches_expected})"
        return (
            f"{result.name}: {result.status.value} => "
            f"{result.value}{suffix}{expected}"
        )
    return f"{result.name}: {result.status.value} ({result.error})"
