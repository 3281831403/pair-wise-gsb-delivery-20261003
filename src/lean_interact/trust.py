"""
**Module:** `lean_interact.trust`

This module provides transitive trust analysis for named declarations in a Lean
project.  A declaration can be accepted by the Lean kernel while still being
vacuous: its proof may contain a placeholder (``sorry`` / ``admit``), or it may
depend on another declaration that does.  Plain syntax checking still works as
before; this is an opt-in audit layer on top of an existing `LeanServer`.

The audit elaborates each project file once with declaration extraction enabled,
builds a dependency graph from the constants used by each declaration, and
answers named-declaration queries against the cached graph.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Iterable

from lean_interact.interface import FileCommand, LeanError, Pos

if TYPE_CHECKING:
    from lean_interact.server import LeanServer


class TrustStatus(str, Enum):
    """Trust verdict for a queried declaration."""

    TRUSTED = "trusted"
    """The declaration and every reachable project declaration are complete."""

    DEPENDS_ON_PLACEHOLDER = "depends_on_placeholder"
    """A reachable declaration uses ``sorry``/``admit`` (possibly indirectly)."""

    UNVERIFIED = "unverified"
    """No placeholder was found, but part of the closure could not be inspected."""

    NOT_FOUND = "not_found"
    """The requested declaration is not declared in any audited project file."""

    UNKNOWN = "unknown"
    """The audit could not finish (for example, a file elaboration timed out)."""


class TerminalReason(str, Enum):
    """Why a transitive path terminates at a declaration or reference."""

    PLACEHOLDER = "placeholder"
    """The declaration's own proof contains a placeholder."""

    WHITELISTED_AXIOM = "whitelisted_axiom"
    """The declaration is (or uses) an axiom accepted by the caller."""

    EXTERNAL_REFERENCE = "external_reference"
    """The reference lives outside the audited project and cannot be inspected."""

    COMPLETE = "complete"
    """The declaration is fully closed with no project dependencies left."""


@dataclass(frozen=True)
class TrustPath:
    """A dependency path from the queried declaration to a terminal node.

    Attributes:
        nodes: Full names in dependency order, starting with the queried
            declaration.  The final node is the placeholder, whitelisted
            assumption, or external reference that ends the path.
        reason: Why this path terminates at ``nodes[-1]``.
    """

    nodes: tuple[str, ...]
    reason: TerminalReason


@dataclass(frozen=True)
class TrustResult:
    """Verdict for one queried declaration."""

    declaration: str
    status: TrustStatus
    placeholder_paths: tuple[TrustPath, ...] = ()
    unverified_paths: tuple[TrustPath, ...] = ()
    whitelisted_paths: tuple[TrustPath, ...] = ()

    @property
    def is_trusted(self) -> bool:
        """Whether the kernel-checked closure is fully accounted for."""
        return self.status is TrustStatus.TRUSTED


@dataclass(frozen=True)
class _DeclarationRecord:
    full_name: str
    kind: str
    file: Path
    used_constants: frozenset[str]
    is_placeholder: bool


@dataclass
class _FileOutcome:
    path: Path
    declarations: list[_DeclarationRecord] = field(default_factory=list)
    timed_out: bool = False
    read_error: str | None = None
    lean_errors: tuple[str, ...] = ()


# Constants from Lean's prelude and standard library do not need a project
# source scan.  This set is deliberately conservative; anything else that is
# not declared in the audited project is reported as an external reference.
_BUILTIN_ROOTS: frozenset[str] = frozenset(
    {
        "Array",
        "Bool",
        "Char",
        "Classical",
        "Decidable",
        "DecidableEq",
        "Eq",
        "Except",
        "False",
        "Fin",
        "Float",
        "Fun",
        "HEq",
        "IO",
        "Iff",
        "Init",
        "Inhabited",
        "Int",
        "Lean",
        "List",
        "Nat",
        "Name",
        "Nonempty",
        "Not",
        "OfNat",
        "Option",
        "Or",
        "PEmpty",
        "PLift",
        "PSigma",
        "PSum",
        "PUnit",
        "Prod",
        "Prop",
        "Quot",
        "Sigma",
        "Sort",
        "Std",
        "String",
        "Subtype",
        "Sum",
        "Task",
        "Thunk",
        "ToString",
        "True",
        "Type",
        "UInt8",
        "UInt16",
        "UInt32",
        "UInt64",
        "ULift",
        "USize",
        "Unit",
        "id",
        "rfl",
    }
)


def _normalize_names(names: str | Iterable[str] | None) -> frozenset[str]:
    if names is None:
        return frozenset()
    if isinstance(names, str):
        return frozenset({names})
    return frozenset(names)


def _pos_in_range(pos: Pos, start: Pos, finish: Pos) -> bool:
    if pos.line < start.line or pos.line > finish.line:
        return False
    if start.line < pos.line < finish.line:
        return True
    if pos.line == start.line and pos.column < start.column:
        return False
    if pos.line == finish.line and pos.column > finish.column:
        return False
    return True


_NAMESPACE_RE = re.compile(r"^\s*namespace\s+(\S+)\s*$")
_END_RE = re.compile(r"^\s*end(?:\s+(\S+))?\s*$")
_DECL_RE = re.compile(
    r"^\s*(?:@\[[^\]]*\]\s*)*"
    r"(?:private\s+|protected\s+|noncomputable\s+|unsafe\s+|partial\s+|nonrec\s+)*"
    r"(?:theorem|lemma|def|axiom|opaque|abbrev|instance|structure|inductive|class)\s+"
    r"([^\s:(\[{]+)"
)


class DeclarationTrustAudit:
    """Transitive placeholder/axiom audit for named project declarations.

    The audit is read-only with respect to the Lean project.  It scans project
    sources once, builds a graph of the constants used by every declaration, and
    answers named queries without repeating the scan.  Regular syntax checks
    through :meth:`LeanServer.run` remain unchanged.

    Args:
        server: A running `LeanServer` or `AutoLeanServer` configured for the
            project.
        project_roots: Project directories (or individual ``.lean`` files) whose
            declarations should be inspected.  Defaults to the server's working
            directory.
        trusted_axioms: Axiom names that are accepted as trusted assumptions.
            A single string is treated as a one-element set.
        timeout: Per-file elaboration timeout forwarded to ``server.run``.
        scan_on_init: Scan immediately when the audit is constructed.  Set to
            ``False`` to defer the scan until the first query or explicit
            :meth:`scan`.
        auto_rescan: When source signatures change, rescan automatically before
            answering the next query.  Set to ``False`` to keep a snapshot until
            :meth:`scan` is called explicitly.

    Example:
        ```python
        from lean_interact import LeanREPLConfig, LeanServer
        from lean_interact.project import LocalProject
        from lean_interact.trust import DeclarationTrustAudit

        config = LeanREPLConfig(project=LocalProject(directory="path/to/project"))
        server = LeanServer(config)
        audit = DeclarationTrustAudit(
            server, trusted_axioms={"MyProject.trusted_assumption"}
        )
        result = audit.check("MyProject.main")
        print(result.status, result.placeholder_paths)
        ```
    """

    def __init__(
        self,
        server: LeanServer,
        project_roots: str | Path | Iterable[str | Path] | None = None,
        trusted_axioms: str | Iterable[str] | None = None,
        timeout: float | None = None,
        scan_on_init: bool = True,
        auto_rescan: bool = True,
    ) -> None:
        self.server = server
        if project_roots is None:
            project_roots = [Path(server.config.working_dir)]
        elif isinstance(project_roots, (str, Path)):
            project_roots = [Path(project_roots)]
        else:
            project_roots = [Path(root) for root in project_roots]

        self.project_roots: tuple[Path, ...] = tuple(
            sorted({root.resolve() for root in project_roots})
        )
        self.trusted_axioms: frozenset[str] = _normalize_names(trusted_axioms)
        self.timeout = timeout
        self.auto_rescan = auto_rescan

        self._files: dict[Path, _FileOutcome] = {}
        self._records: dict[str, _DeclarationRecord] = {}
        self._short_name_index: dict[str, list[str]] = {}
        self._dependencies: dict[str, tuple[str, ...]] = {}
        self._externals: dict[str, tuple[str, ...]] = {}
        self._result_cache: dict[str, TrustResult] = {}
        self._closure_cache: dict[str, tuple[
            tuple[TrustPath, ...],
            tuple[TrustPath, ...],
            tuple[TrustPath, ...],
            bool,
        ]] = {}
        self._last_source_signature: tuple[tuple[str, int | None, int | None], ...] = ()
        self._scanned = False

        if scan_on_init:
            self.scan()

    # ---------------------------------------------------------------- scan
    def _iter_lean_files(self) -> list[Path]:
        files: set[Path] = set()
        ignored_parts = {".git", ".lake", "lake-packages", "__pycache__"}
        for root in self.project_roots:
            if not root.exists():
                continue
            if root.is_file():
                if root.suffix == ".lean":
                    files.add(root.resolve())
                continue
            for path in root.rglob("*.lean"):
                if any(part in ignored_parts for part in path.parts):
                    continue
                if path.is_file():
                    files.add(path.resolve())
        return sorted(files)

    def _relative_module_path(self, path: Path) -> str:
        working_dir = Path(self.server.config.working_dir).resolve()
        try:
            return path.resolve().relative_to(working_dir).as_posix()
        except ValueError:
            pass
        for root in self.project_roots:
            try:
                return path.resolve().relative_to(root).as_posix()
            except ValueError:
                continue
        return path.as_posix()

    def scan(self, *, force: bool = False) -> None:
        """Elaborate all project files and (re)build the dependency graph.

        Args:
            force: Re-elaborate even when a previous scan is cached.  After
                editing a source file (for example, replacing ``sorry`` with a
                proof), call ``scan(force=True)`` so later queries reflect the
                new kernel-checked state.
        """
        if self._scanned and not force:
            return

        self._files.clear()
        self._records.clear()
        self._short_name_index.clear()
        self._dependencies.clear()
        self._externals.clear()
        self._result_cache.clear()
        self._closure_cache.clear()

        for path in self._iter_lean_files():
            self._files[path] = self._scan_file(path)

        # First index the fully scanned files.  Failed files are handled second,
        # so a known healthy declaration is never mistaken for a reference into
        # an unrelated failed file sharing the same library root.
        for outcome in self._files.values():
            if not outcome.timed_out and outcome.read_error is None:
                for record in outcome.declarations:
                    self._records[record.full_name] = record

        self._index_failed_files()

        for outcome in self._files.values():
            if outcome.timed_out or outcome.read_error is not None:
                for record in outcome.declarations:
                    self._records[record.full_name] = record

        for full_name in self._records:
            self._short_name_index.setdefault(
                full_name.split(".")[-1], []
            ).append(full_name)

        for full_name, record in self._records.items():
            dependencies, externals = self._resolve_constants(record)
            self._dependencies[full_name] = tuple(sorted(set(dependencies)))
            self._externals[full_name] = tuple(sorted(set(externals)))

        self._last_source_signature = self._source_signature()
        self._scanned = True

    def _scan_file(self, path: Path) -> _FileOutcome:
        outcome = _FileOutcome(path=path)
        try:
            response = self.server.run(
                FileCommand(path=self._relative_module_path(path), declarations=True),
                timeout=self.timeout,
            )
        except TimeoutError:
            outcome.timed_out = True
            self._recover_source_names(outcome)
            return outcome
        except (OSError, ConnectionError, PermissionError) as exc:
            outcome.read_error = str(exc)
            self._recover_source_names(outcome)
            return outcome

        if isinstance(response, LeanError):
            outcome.read_error = response.message
            self._recover_source_names(outcome)
            return outcome

        outcome.lean_errors = tuple(
            message.data
            for message in response.messages
            if message.severity == "error"
        )
        placeholder_ranges = [
            (sorry.start_pos, sorry.end_pos)
            for sorry in response.sorries
            if sorry.start_pos is not None and sorry.end_pos is not None
        ]

        for declaration in response.declarations:
            used = self._collect_constants(declaration)
            is_placeholder = self._detect_placeholder(
                declaration, used, placeholder_ranges
            )
            outcome.declarations.append(
                _DeclarationRecord(
                    full_name=declaration.full_name,
                    kind=declaration.kind,
                    file=path,
                    used_constants=frozenset(used),
                    is_placeholder=is_placeholder,
                )
            )
        return outcome

    def _recover_source_names(self, outcome: _FileOutcome) -> None:
        try:
            source = outcome.path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return

        source = re.sub(r"/-.*?-/", "", source, flags=re.DOTALL)
        source = re.sub(r"--[^\n]*", "", source)
        namespace: list[str] = []
        for line in source.splitlines():
            namespace_match = _NAMESPACE_RE.match(line)
            if namespace_match is not None:
                namespace.extend(namespace_match.group(1).split("."))
                continue
            end_match = _END_RE.match(line)
            if end_match is not None:
                name = end_match.group(1)
                if name is None:
                    if namespace:
                        namespace.pop()
                else:
                    parts = name.split(".")
                    if namespace[-len(parts) :] == parts:
                        del namespace[-len(parts) :]
                    elif namespace:
                        namespace.pop()
                continue
            declaration_match = _DECL_RE.match(line)
            if declaration_match is None:
                continue
            name = declaration_match.group(1)
            if name.startswith("«") and name.endswith("»"):
                name = name[1:-1]
            full_name = ".".join([*namespace, name])
            outcome.declarations.append(
                _DeclarationRecord(
                    full_name=full_name,
                    kind="unknown",
                    file=outcome.path,
                    used_constants=frozenset(),
                    is_placeholder=False,
                )
            )

    @staticmethod
    def _collect_constants(declaration) -> list[str]:
        constants: list[str] = []
        for component in (
            declaration.signature,
            declaration.type,
            declaration.value,
        ):
            if component is not None:
                constants.extend(component.constants)
        return constants

    def _detect_placeholder(
        self,
        declaration,
        used_constants: list[str],
        placeholder_ranges: list[tuple[Pos, Pos]],
    ) -> bool:
        if "sorryAx" in used_constants:
            return True
        start = declaration.range.start
        finish = declaration.range.finish
        for sorry_start, sorry_end in placeholder_ranges:
            if _pos_in_range(sorry_start, start, finish) and _pos_in_range(
                sorry_end, start, finish
            ):
                return True
        return False

    def _index_failed_files(self) -> None:
        """Recover referenced names from timed-out or unreadable files.

        A failed file yields no declaration metadata.  When a healthy file
        references a fully qualified constant from the same project root, we
        create a synthetic record so later queries can distinguish "known but
        uninspected" from "missing".
        """
        failed_outcomes = [
            outcome
            for outcome in self._files.values()
            if outcome.timed_out or outcome.read_error is not None
        ]
        if not failed_outcomes:
            return

        def library_root_for(path: Path) -> str | None:
            resolved = path.resolve()
            best_root: Path | None = None
            for root in self.project_roots:
                root = root.resolve()
                if root.is_file():
                    try:
                        resolved.relative_to(root)
                    except ValueError:
                        continue
                    return root.parent.name
                try:
                    resolved.relative_to(root)
                except ValueError:
                    continue
                if best_root is None or len(root.parts) > len(best_root.parts):
                    best_root = root
            if best_root is None:
                return None
            relative = resolved.relative_to(best_root)
            if len(relative.parts) == 1:
                return best_root.name
            return relative.parts[0]

        library_roots = {
            path: library_root_for(path) for path in self._files
        }

        for outcome in list(self._files.values()):
            if outcome.timed_out or outcome.read_error is not None:
                continue
            for record in outcome.declarations:
                for raw in record.used_constants:
                    head = raw.split(".")[0]
                    if head[:1].islower() or head in _BUILTIN_ROOTS:
                        continue
                    if raw in self._records:
                        continue

                    target = next(
                        (
                            failed
                            for failed in failed_outcomes
                            if library_roots.get(failed.path) == head
                        ),
                        None,
                    )
                    if target is None:
                        continue
                    if any(
                        declaration.full_name == raw
                        for declaration in target.declarations
                    ):
                        continue
                    target.declarations.append(
                        _DeclarationRecord(
                            full_name=raw,
                            kind="unknown",
                            file=target.path,
                            used_constants=frozenset(),
                            is_placeholder=False,
                        )
                    )

    def _resolve_constants(
        self, record: _DeclarationRecord
    ) -> tuple[list[str], list[str]]:
        dependencies: list[str] = []
        externals: list[str] = []
        for raw in record.used_constants:
            resolved = self._resolve_name(raw, referrer=record.full_name)
            if resolved is not None:
                if resolved != record.full_name:
                    dependencies.append(resolved)
                continue
            if self._looks_local(raw):
                continue
            if self._is_builtin(raw):
                continue
            externals.append(raw)
        return dependencies, externals

    def _resolve_name(self, raw: str, referrer: str | None = None) -> str | None:
        if raw in self._records:
            return raw

        candidates = list(self._short_name_index.get(raw.split(".")[-1], ()))
        if raw.count(".") >= 1:
            candidates.extend(
                name for name in self._records if name.endswith("." + raw)
            )
        candidates = sorted(set(candidates))
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]

        if referrer is not None:
            referrer_namespace = referrer.split(".")[:-1]

            def scope_rank(candidate: str) -> tuple[int, int, int]:
                candidate_namespace = candidate.split(".")[:-1]
                shared = 0
                for left, right in zip(
                    referrer_namespace, candidate_namespace
                ):
                    if left != right:
                        break
                    shared += 1
                exact = int(candidate_namespace == referrer_namespace)
                return (exact, shared, -len(candidate_namespace))

            ranked = sorted(candidates, key=scope_rank, reverse=True)
            if scope_rank(ranked[0]) != scope_rank(ranked[1]):
                return ranked[0]

        suffix_matches = [name for name in candidates if name.endswith(raw)]
        if len(suffix_matches) == 1:
            return suffix_matches[0]
        return None

    @staticmethod
    def _looks_local(raw: str) -> bool:
        if not raw or raw == "[anonymous]" or raw.startswith("_"):
            return True
        head = raw.split(".")[0]
        return head[:1].islower()

    def _is_builtin(self, raw: str) -> bool:
        head = raw.split(".")[0]
        return head in _BUILTIN_ROOTS

    @staticmethod
    def _is_whitelisted(name: str, trusted_axioms: frozenset[str]) -> bool:
        return name in trusted_axioms or name.split(".")[-1] in trusted_axioms

    # --------------------------------------------------------------- query
    def declaration_names(self) -> tuple[str, ...]:
        """Full names of all declarations discovered during the scan."""
        self._ensure_scanned()
        self._refresh_if_changed()
        return tuple(sorted(self._records))

    def is_placeholder(self, declaration: str) -> bool:
        """Whether the declaration's own proof contains a placeholder."""
        self._ensure_scanned()
        self._refresh_if_changed()
        canonical = self._canonical_name(declaration)
        record = self._records.get(canonical)
        return bool(record and record.is_placeholder)

    def dependencies_of(self, declaration: str) -> tuple[str, ...]:
        """Project declarations directly referenced by ``declaration``."""
        self._ensure_scanned()
        self._refresh_if_changed()
        canonical = self._canonical_name(declaration)
        return self._dependencies.get(canonical, ())

    def externals_of(self, declaration: str) -> tuple[str, ...]:
        """External constants directly referenced by ``declaration``."""
        self._ensure_scanned()
        self._refresh_if_changed()
        canonical = self._canonical_name(declaration)
        return self._externals.get(canonical, ())

    def check(self, declaration: str) -> TrustResult:
        """Return the trust verdict for one named declaration."""
        self._ensure_scanned()
        self._refresh_if_changed()
        return self._check_cached(declaration)

    def _check_cached(self, declaration: str) -> TrustResult:
        canonical = self._canonical_name(declaration)
        if canonical in self._result_cache:
            return self._result_cache[canonical]
        if canonical not in self._records:
            result = TrustResult(
                declaration=declaration, status=TrustStatus.NOT_FOUND
            )
            self._result_cache[canonical] = result
            return result

        placeholder_paths, unverified_paths, whitelisted_paths, unknown = (
            self._analyze_closure(canonical)
        )
        if unknown:
            status = TrustStatus.UNKNOWN
        elif placeholder_paths:
            status = TrustStatus.DEPENDS_ON_PLACEHOLDER
        elif unverified_paths:
            status = TrustStatus.UNVERIFIED
        else:
            status = TrustStatus.TRUSTED

        result = TrustResult(
            declaration=canonical,
            status=status,
            placeholder_paths=placeholder_paths,
            unverified_paths=unverified_paths,
            whitelisted_paths=whitelisted_paths,
        )
        self._result_cache[canonical] = result
        return result

    def check_many(
        self, declarations: Iterable[str]
    ) -> dict[str, TrustResult]:
        """Audit several declarations while sharing the already-built graph."""
        self._ensure_scanned()
        self._refresh_if_changed()
        return {name: self._check_cached(name) for name in declarations}

    # Common spelling accepted as a convenience alias.
    verify = check
    verify_many = check_many

    def _analyze_closure(
        self, root: str
    ) -> tuple[
        tuple[TrustPath, ...],
        tuple[TrustPath, ...],
        tuple[TrustPath, ...],
        bool,
    ]:
        active: set[str] = set()

        def analyze(name: str):
            cached = self._closure_cache.get(name)
            if cached is not None:
                return cached
            if name in active:
                # Lean declarations are normally acyclic.  If a cycle is
                # encountered, stop that branch rather than recurse forever.
                return (), (), (), False

            active.add(name)
            record = self._records[name]
            placeholder_paths: list[TrustPath] = []
            unverified_paths: list[TrustPath] = []
            whitelisted_paths: list[TrustPath] = []
            unknown = False

            outcome = self._files.get(record.file.resolve())
            if outcome is None:
                unknown = True
                unverified_paths.append(
                    TrustPath(nodes=(name,), reason=TerminalReason.EXTERNAL_REFERENCE)
                )
            elif outcome.timed_out:
                unknown = True
                unverified_paths.append(
                    TrustPath(nodes=(name,), reason=TerminalReason.EXTERNAL_REFERENCE)
                )
            elif outcome.read_error is not None or outcome.lean_errors:
                unverified_paths.append(
                    TrustPath(nodes=(name,), reason=TerminalReason.EXTERNAL_REFERENCE)
                )
            elif record.is_placeholder:
                placeholder_paths.append(
                    TrustPath(nodes=(name,), reason=TerminalReason.PLACEHOLDER)
                )
            elif record.kind == "axiom":
                reason = (
                    TerminalReason.WHITELISTED_AXIOM
                    if self._is_whitelisted(name, self.trusted_axioms)
                    else TerminalReason.EXTERNAL_REFERENCE
                )
                target = (
                    whitelisted_paths
                    if reason is TerminalReason.WHITELISTED_AXIOM
                    else unverified_paths
                )
                target.append(TrustPath(nodes=(name,), reason=reason))
            elif self._is_whitelisted(name, self.trusted_axioms):
                whitelisted_paths.append(
                    TrustPath(
                        nodes=(name,), reason=TerminalReason.WHITELISTED_AXIOM
                    )
                )
            else:
                for external in self._externals[name]:
                    reason = (
                        TerminalReason.WHITELISTED_AXIOM
                        if self._is_whitelisted(
                            external, self.trusted_axioms
                        )
                        else TerminalReason.EXTERNAL_REFERENCE
                    )
                    target = (
                        whitelisted_paths
                        if reason is TerminalReason.WHITELISTED_AXIOM
                        else unverified_paths
                    )
                    target.append(
                        TrustPath(nodes=(name, external), reason=reason)
                    )
                for dependency in self._dependencies[name]:
                    sub_placeholders, sub_unverified, sub_whitelisted, sub_unknown = (
                        analyze(dependency)
                    )
                    placeholder_paths.extend(
                        TrustPath(nodes=(name,) + path.nodes, reason=path.reason)
                        for path in sub_placeholders
                    )
                    unverified_paths.extend(
                        TrustPath(nodes=(name,) + path.nodes, reason=path.reason)
                        for path in sub_unverified
                    )
                    whitelisted_paths.extend(
                        TrustPath(nodes=(name,) + path.nodes, reason=path.reason)
                        for path in sub_whitelisted
                    )
                    unknown = unknown or sub_unknown

            active.remove(name)
            result = (
                tuple(sorted(set(placeholder_paths), key=lambda p: p.nodes)),
                tuple(sorted(set(unverified_paths), key=lambda p: p.nodes)),
                tuple(sorted(set(whitelisted_paths), key=lambda p: p.nodes)),
                unknown,
            )
            self._closure_cache[name] = result
            return result

        return analyze(root)

    # ------------------------------------------------------------ utilities
    def _ensure_scanned(self) -> None:
        if not self._scanned:
            self.scan()

    def _source_signature(self) -> tuple[
        tuple[str, int | None, int | None], ...
    ]:
        signature: list[tuple[str, int | None, int | None]] = []
        for path in self._iter_lean_files():
            try:
                stat = path.stat()
                mtime = stat.st_mtime_ns
                size = stat.st_size
            except OSError:
                mtime = None
                size = None
            signature.append((str(path), mtime, size))
        return tuple(signature)

    def _refresh_if_changed(self) -> None:
        if (
            self.auto_rescan
            and self._scanned
            and self._source_signature() != self._last_source_signature
        ):
            self.scan(force=True)

    def _canonical_name(self, declaration: str) -> str:
        if declaration in self._records:
            return declaration
        resolved = self._resolve_name(declaration)
        return resolved if resolved is not None else declaration

    def scan_report(self) -> dict[str, dict[str, object]]:
        """Per-file scan outcomes, useful for diagnosing UNKNOWN/UNVERIFIED."""
        self._ensure_scanned()
        self._refresh_if_changed()
        report: dict[str, dict[str, object]] = {}
        for outcome in self._files.values():
            report[self._relative_module_path(outcome.path)] = {
                "declarations": [
                    record.full_name for record in outcome.declarations
                ],
                "timed_out": outcome.timed_out,
                "read_error": outcome.read_error,
                "lean_errors": list(outcome.lean_errors),
            }
        return report
