import pytest

from referencing import (
    DiagnosticResolver,
    Registry,
    ResolutionStep,
    ResolutionTrace,
    Resource,
    exceptions,
)
from referencing.jsonschema import DRAFT202012


def make_resource(contents):
    return DRAFT202012.create_resource(contents)


A_URI = "http://example.com/a.json"
B_URI = "http://example.com/b.json"
SHARED_URI = "http://example.com/shared.json"
MISSING_URI = "http://example.com/missing"
MISSING_PARENT_URI = "http://example.com/missing-parent/thing.json"


def build_registry(retrieve=None):
    root_a = make_resource({"$id": A_URI, "$ref": "shared.json"})
    root_b = make_resource({"$id": B_URI, "$ref": "missing-parent/thing.json"})
    shared = make_resource(
        {
            "$id": SHARED_URI,
            "type": "object",
            "properties": {"x": {"$ref": "missing#frag"}},
        },
    )
    missing = make_resource(
        {"$id": MISSING_URI, "type": "object"},
    )
    return Registry(retrieve=retrieve).with_resources(
        [
            (A_URI, root_a),
            (B_URI, root_b),
            (SHARED_URI, shared),
            (MISSING_URI, missing),
        ],
    )


class TestResolutionTrace:
    def test_successful_resolution_records_reference_and_resource(self):
        registry = build_registry()
        trace = registry.diagnostic_resolver(A_URI).diagnose("shared.json")

        assert isinstance(trace, ResolutionTrace)
        assert not trace.failed
        assert trace.first_failure is None
        assert trace.resolved.contents["$id"] == SHARED_URI

        step = trace.steps[0]
        assert step == ResolutionStep(
            ref="shared.json",
            base_uri=A_URI,
            uri=SHARED_URI,
            fragment="",
            subresource_pointer="",
            resource=registry[SHARED_URI],
            error=None,
        )

    def test_chain_a_reaches_readable_doc_with_missing_anchor(self):
        registry = build_registry()
        resolver = registry.diagnostic_resolver(A_URI)

        trace, resolver = resolver.diagnose_with_resolver("shared.json")
        assert not trace.failed

        trace, resolver = resolver.diagnose_with_resolver("missing#frag")
        assert trace.failed

        assert [step.ref for step in trace.steps] == [
            "shared.json",
            "missing#frag",
        ]
        failure = trace.first_failure
        assert failure.uri == MISSING_URI
        assert failure.base_uri == SHARED_URI
        assert failure.fragment == "frag"
        assert failure.resource == registry[MISSING_URI]
        assert isinstance(failure.error, exceptions.NoSuchAnchor)
        assert failure.error.anchor == "frag"

    def test_chain_b_fails_before_reaching_shared_on_missing_parent(self):
        registry = build_registry()
        trace = registry.diagnostic_resolver(B_URI).diagnose(
            "missing-parent/thing.json",
        )

        assert trace.failed
        failure = trace.first_failure
        assert [step.ref for step in trace.steps] == [
            "missing-parent/thing.json",
        ]
        assert failure.uri == MISSING_PARENT_URI
        assert failure.base_uri == B_URI
        assert failure.resource is None
        assert isinstance(failure.error, exceptions.Unresolvable)
        assert not isinstance(failure.error, exceptions.NoSuchAnchor)

    def test_chains_a_and_b_keep_distinct_steps_and_failures(self):
        registry = build_registry()

        resolver_a = registry.diagnostic_resolver(A_URI)
        trace_a, resolver_a = resolver_a.diagnose_with_resolver("shared.json")
        trace_a, _ = resolver_a.diagnose_with_resolver("missing#frag")

        trace_b = registry.diagnostic_resolver(B_URI).diagnose(
            "missing-parent/thing.json",
        )

        assert len(trace_a.steps) == 2
        assert len(trace_b.steps) == 1
        assert trace_a.first_failure.uri == MISSING_URI
        assert trace_b.first_failure.uri == MISSING_PARENT_URI
        assert isinstance(
            trace_a.first_failure.error,
            exceptions.NoSuchAnchor,
        )
        assert isinstance(
            trace_b.first_failure.error,
            exceptions.Unresolvable,
        )

    def test_pointer_to_nowhere_keeps_reason_and_walked_pointer(self):
        resource = make_resource({"$id": "urn:doc", "foo": {}})
        registry = Registry().with_resource("urn:doc", resource)

        trace = registry.diagnostic_resolver().diagnose("urn:doc#/foo/bar/baz")
        failure = trace.first_failure

        assert isinstance(failure.error, exceptions.PointerToNowhere)
        assert failure.subresource_pointer == "/foo/bar/baz"
        assert failure.resource == resource

    def test_encoded_json_pointer_resolves(self):
        resource = make_resource(
            {"$defs": {"a/b": {"~tilde": {"value": 42}}}},
        )
        registry = Registry().with_resource("urn:encoded", resource)

        trace = registry.diagnostic_resolver().diagnose(
            "urn:encoded#/$defs/a~1b/~0tilde/value",
        )

        assert not trace.failed
        assert trace.resolved.contents == 42
        step = trace.steps[0]
        assert step.subresource_pointer == "/$defs/a~1b/~0tilde/value"

    def test_plain_anchor_with_same_looking_name_resolves(self):
        resource = make_resource(
            {"$id": "urn:anchor", "$anchor": "sameName", "nested": True},
        )
        registry = Registry().with_resource("urn:anchor", resource)

        trace = registry.diagnostic_resolver().diagnose("urn:anchor#sameName")

        assert not trace.failed
        assert trace.resolved.contents == resource.contents

    def test_invalid_anchor_is_preserved(self):
        root = make_resource(
            {"$id": "http://example.com/", "foo": {"bar": 12}},
        )
        registry = Registry().with_resource("http://example.com/", root)

        trace = registry.diagnostic_resolver().diagnose(
            "http://example.com/#foo/bar",
        )

        assert isinstance(trace.first_failure.error, exceptions.InvalidAnchor)

    def test_unretrievable_preserves_cause(self):
        def boom(uri):
            raise RuntimeError("network down")

        registry = Registry(retrieve=boom)
        trace = registry.diagnostic_resolver().diagnose("http://unreachable/x")
        failure = trace.first_failure

        assert isinstance(failure.error, exceptions.Unresolvable)
        assert isinstance(failure.error.__cause__, exceptions.Unretrievable)
        assert failure.resource is None

    def test_retriever_called_once_for_repeated_known_document(self):
        calls = []

        def retrieve(uri):
            calls.append(uri)
            return make_resource({"$id": uri, "hello": "world"})

        registry = Registry(retrieve=retrieve)
        resolver = registry.diagnostic_resolver()

        _, resolver = resolver.diagnose_with_resolver("http://y/r1")
        _, resolver = resolver.diagnose_with_resolver("http://y/r1")
        _, resolver = resolver.diagnose_with_resolver("http://y/r1#")

        assert calls == ["http://y/r1"]

    def test_continued_appends_to_same_trace(self):
        registry = build_registry()
        resolver = registry.diagnostic_resolver(A_URI)

        trace, resolver = resolver.diagnose_with_resolver("shared.json")
        continued = resolver.continued()
        assert continued.base_uri == SHARED_URI

        trace = continued.diagnose("missing#frag")
        assert [step.ref for step in trace.steps] == [
            "shared.json",
            "missing#frag",
        ]

    def test_continued_on_failure_returns_same_resolver(self):
        registry = build_registry()
        resolver = registry.diagnostic_resolver(B_URI)
        resolver.diagnose("missing-parent/thing.json")

        assert resolver.continued() is resolver

    def test_diagnose_never_raises(self):
        resolver = Registry().diagnostic_resolver()
        trace = resolver.diagnose("http://does/not/exist")
        assert trace.failed

    def test_normal_lookup_exception_types_are_unchanged(self):
        resolver = Registry().resolver()
        with pytest.raises(exceptions.Unresolvable) as exc_info:
            resolver.lookup("http://does/not/exist")
        assert exc_info.value == exceptions.Unresolvable(
            ref="http://does/not/exist",
        )

    def test_to_diagnostic_matches_resolver_base_uri(self):
        registry = build_registry()
        resolver = registry.resolver(base_uri=A_URI)
        diagnostic = resolver.to_diagnostic()

        assert isinstance(diagnostic, DiagnosticResolver)
        assert diagnostic.base_uri == A_URI
        trace = diagnostic.diagnose("shared.json")
        assert not trace.failed

    def test_fragment_only_reference_uses_base_uri(self):
        resource = make_resource({"$id": "urn:base", "foo": {"bar": 7}})
        registry = Registry().with_resource("urn:base", resource)

        trace = registry.diagnostic_resolver("urn:base").diagnose("#/foo/bar")

        assert not trace.failed
        step = trace.steps[0]
        assert step.ref == "#/foo/bar"
        assert step.uri == "urn:base"
        assert step.subresource_pointer == "/foo/bar"
        assert trace.resolved.contents == 7
