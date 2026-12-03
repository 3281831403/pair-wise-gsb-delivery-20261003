"""
Read-only diagnostics for reference resolution.

This module exposes an *optional*, non-throwing entry point which follows the
same resolution logic as `referencing.Resolver.lookup`, but records each hop
taken while resolving a reference instead of raising on the first error.

The ordinary `~referencing.Resolver.lookup` method and the exception types it
raises are intentionally left unchanged; diagnostic resolution returns a
`ResolutionTrace` describing both successful steps and, where applicable, the
first failure (preserving the concrete reason -- a missing resource, a missing
anchor or a JSON pointer which lands on nothing).
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urldefrag, urljoin

from attrs import evolve, field

from referencing import exceptions
from referencing._attrs import frozen
from referencing._core import Resolved, Resolver, Resource

if TYPE_CHECKING:
    from referencing._core import Registry
    from referencing.typing import URI, D


def _escape_segment(segment: int | str) -> str:
    """
    Encode a single (already decoded) JSON pointer reference token.
    """
    return str(segment).replace("~", "~0").replace("/", "~1")


@frozen
class ResolutionStep:
    """
    A single hop taken while resolving a reference.

    Each step keeps the literal reference text which was followed
    (:attr:`ref`), the resource identifier it was resolved relative to
    (:attr:`base_uri`), the fully resolved target identifier (:attr:`uri`),
    and when present the fragment (:attr:`fragment`) and JSON pointer walked
    within the resource (:attr:`subresource_pointer`).

    A step whose resolution failed additionally carries the concrete
    :attr:`error` (an `Unresolvable` subclass). In that case :attr:`resource`
    is the resource that was reached if any, and is absent when the resource
    itself could not be found or retrieved.
    """

    ref: URI
    base_uri: URI
    uri: URI
    fragment: str
    subresource_pointer: str
    resource: Resource[D] | None
    error: exceptions.Unresolvable | None


@frozen
class ResolutionTrace:
    """
    The recorded sequence of steps produced by a diagnostic resolution.

    A trace is returned rather than an exception being raised so that the
    already-walked portion of a failing chain stays inspectable.
    """

    steps: list[ResolutionStep]
    _resolved: Resolved[D] | None = field(default=None, alias="resolved")

    @property
    def failed(self) -> bool:
        """
        Return whether any recorded step failed to resolve.
        """
        return self.first_failure is not None

    @property
    def first_failure(self) -> ResolutionStep | None:
        """
        Return the first failing step, if there is one.
        """
        for step in self.steps:
            if step.error is not None:
                return step
        return None

    @property
    def resolved(self) -> Resolved[D] | None:
        """
        Return the final successful resolution, or ``None`` on failure.
        """
        if self.failed or not self.steps:
            return None
        return self._resolved


@frozen
class DiagnosticResolver:
    """
    A resolver which records each resolution step instead of raising.

    Diagnostic resolvers mirror `referencing.Resolver` (pairing a base URI
    with a `~referencing.Registry`), but their :meth:`diagnose` method follows
    the same resolution logic while accumulating a `ResolutionTrace`.

    They are best created via `referencing.Registry.diagnostic_resolver` or
    `referencing.Resolver.to_diagnostic` rather than constructed directly.

    The underlying registry caches crawled and retrieved resources, so
    re-diagnosing references against a previously seen document never triggers
    another retrieval or crawl.
    """

    _base_uri: URI = field(alias="base_uri")
    _registry: Registry[D] = field(alias="registry")
    _trace: ResolutionTrace = field(
        default=ResolutionTrace(steps=[]),
        alias="trace",
    )

    @property
    def base_uri(self) -> URI:
        return self._base_uri

    @property
    def registry(self) -> Registry[D]:
        return self._registry

    @property
    def trace(self) -> ResolutionTrace:
        return self._trace

    def diagnose(self, ref: URI) -> ResolutionTrace:
        """
        Resolve ``ref`` recording every hop, returning a `ResolutionTrace`.

        The trace always contains at least one step. On failure the final
        step carries the concrete `~referencing.exceptions.Unresolvable`
        reason; nothing is raised.

        To continue following references from the reached resource (and keep
        appending to the same chain), call :meth:`continued` on the resolver
        returned alongside the trace via :meth:`diagnose_with_resolver`, or
        simply create a new diagnostic resolver from the trace's resolved
        registry.
        """
        return self._diagnose(ref)[0]

    def diagnose_with_resolver(
        self,
        ref: URI,
    ) -> tuple[ResolutionTrace, DiagnosticResolver[D]]:
        """
        Resolve ``ref``, returning both the trace and a continuation resolver.

        The returned `DiagnosticResolver` is positioned at the resolved
        resource (its base URI and registry reflect it), and shares the same
        trace, so further :meth:`diagnose` calls extend the recorded chain.
        On failure the returned resolver is unchanged from ``self``.
        """
        return self._diagnose(ref)

    def continued(self) -> DiagnosticResolver[D]:
        """
        Return a diagnostic resolver positioned at the last resolution.

        Following another reference from the returned resolver appends to the
        same trace, recording a multi-hop chain in order. On a failed or empty
        trace the resolver itself is returned.
        """
        last = self._trace.steps[-1] if self._trace.steps else None
        if last is None or last.error is not None:
            return self
        return DiagnosticResolver(
            base_uri=last.uri,
            registry=self._registry,
            trace=self._trace,
        )

    def _diagnose(
        self,
        ref: URI,
    ) -> tuple[ResolutionTrace, DiagnosticResolver[D]]:
        if ref.startswith("#"):
            uri, fragment = self._base_uri, ref[1:]
        else:
            uri, fragment = urldefrag(urljoin(self._base_uri, ref))

        try:
            retrieved = self._registry.get_or_retrieve(uri)
        except exceptions.NoSuchResource:
            return self._fail(
                ref=ref,
                uri=uri,
                fragment=fragment,
                resource=None,
                error=exceptions.Unresolvable(ref=ref),
            )
        except exceptions.Unretrievable as cause:
            error = exceptions.Unresolvable(ref=ref)
            error.__cause__ = cause
            return self._fail(
                ref=ref,
                uri=uri,
                fragment=fragment,
                resource=None,
                error=error,
            )

        resource = retrieved.value
        registry = retrieved.registry

        if fragment.startswith("/"):
            return self._diagnose_pointer(
                ref=ref,
                uri=uri,
                fragment=fragment,
                resource=resource,
                registry=registry,
            )

        if fragment:
            return self._diagnose_anchor(
                ref=ref,
                uri=uri,
                fragment=fragment,
                resource=resource,
                registry=registry,
            )

        resolver = Resolver(base_uri=uri, registry=registry)
        resolved = Resolved(contents=resource.contents, resolver=resolver)
        return self._succeed(
            ref=ref,
            uri=uri,
            fragment=fragment,
            subresource_pointer="",
            resource=resource,
            resolved=resolved,
            registry=registry,
        )

    def _diagnose_pointer(
        self,
        ref: URI,
        uri: URI,
        fragment: str,
        resource: Resource[D],
        registry: Registry[D],
    ) -> tuple[ResolutionTrace, DiagnosticResolver[D]]:
        resolver = Resolver(base_uri=uri, registry=registry)
        pointer_so_far = ""

        def on_segment(segment: int | str, current: Resolver[D]) -> None:
            nonlocal resolver, pointer_so_far
            resolver = current
            pointer_so_far = f"{pointer_so_far}/{_escape_segment(segment)}"

        try:
            resolved = resource.pointer(
                fragment,
                resolver,
                on_segment=on_segment,
            )
        except exceptions.PointerToNowhere as error:
            return self._fail(
                ref=ref,
                uri=uri,
                fragment=fragment,
                subresource_pointer=error.ref,
                resource=resource,
                error=error,
            )
        return self._succeed(
            ref=ref,
            uri=uri,
            fragment=fragment,
            subresource_pointer=pointer_so_far,
            resource=resource,
            resolved=resolved,
            registry=resolved.resolver._registry,
        )

    def _diagnose_anchor(
        self,
        ref: URI,
        uri: URI,
        fragment: str,
        resource: Resource[D],
        registry: Registry[D],
    ) -> tuple[ResolutionTrace, DiagnosticResolver[D]]:
        try:
            retrieved = registry.anchor(uri, fragment)
        except exceptions.Unresolvable as error:
            return self._fail(
                ref=ref,
                uri=uri,
                fragment=fragment,
                subresource_pointer="",
                resource=resource,
                error=error,
            )
        resolver = Resolver(base_uri=uri, registry=retrieved.registry)
        resolved = retrieved.value.resolve(resolver=resolver)
        return self._succeed(
            ref=ref,
            uri=uri,
            fragment=fragment,
            subresource_pointer="",
            resource=resource,
            resolved=resolved,
            registry=retrieved.registry,
        )

    def _step(
        self,
        ref: URI,
        uri: URI,
        fragment: str,
        subresource_pointer: str,
        resource: Resource[D] | None,
        error: exceptions.Unresolvable | None,
    ) -> ResolutionStep:
        return ResolutionStep(
            ref=ref,
            base_uri=self._base_uri,
            uri=uri,
            fragment=fragment,
            subresource_pointer=subresource_pointer,
            resource=resource,
            error=error,
        )

    def _fail(
        self,
        ref: URI,
        uri: URI,
        fragment: str,
        resource: Resource[D] | None,
        error: exceptions.Unresolvable,
        subresource_pointer: str = "",
    ) -> tuple[ResolutionTrace, DiagnosticResolver[D]]:
        step = self._step(
            ref=ref,
            uri=uri,
            fragment=fragment,
            subresource_pointer=subresource_pointer,
            resource=resource,
            error=error,
        )
        trace = evolve(self._trace, steps=[*self._trace.steps, step])
        return trace, self

    def _succeed(
        self,
        ref: URI,
        uri: URI,
        fragment: str,
        subresource_pointer: str,
        resource: Resource[D],
        resolved: Resolved[D],
        registry: Registry[D],
    ) -> tuple[ResolutionTrace, DiagnosticResolver[D]]:
        step = self._step(
            ref=ref,
            uri=uri,
            fragment=fragment,
            subresource_pointer=subresource_pointer,
            resource=resource,
            error=None,
        )
        trace = ResolutionTrace(
            steps=[*self._trace.steps, step],
            resolved=resolved,
        )
        next = DiagnosticResolver(
            base_uri=uri,
            registry=registry,
            trace=trace,
        )
        return trace, next
