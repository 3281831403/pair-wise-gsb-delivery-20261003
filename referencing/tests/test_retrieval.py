from functools import lru_cache
import json

import pytest

from referencing import Registry, Resource, exceptions
from referencing.jsonschema import DRAFT202012
from referencing.retrieval import route, to_cached_resource, with_fallback


class FakeRetriever:
    """
    An in-memory retriever which records every URI it is asked for.
    """

    def __init__(self, name, responses=None, missing=(), errors=None):
        self.name = name
        self.responses = dict(responses or {})
        self.missing = set(missing)
        self.errors = dict(errors or {})
        self.calls = []

    def __call__(self, uri):
        self.calls.append(uri)
        if uri in self.errors:
            raise self.errors[uri]
        if uri in self.missing:
            raise exceptions.NoSuchResource(ref=uri)
        resource = self.responses.get(uri)
        if resource is None:
            raise exceptions.NoSuchResource(ref=uri)
        return resource


class TestWithFallback:
    def test_falls_back_only_on_no_such_resource(self):
        uri = "urn:example:config"
        fallback_resource = Resource.opaque({"from": "B"})
        primary = FakeRetriever("A", missing={uri})
        fallback = FakeRetriever("B", responses={uri: fallback_resource})

        retrieved = Registry(
            retrieve=with_fallback(primary, fallback),
        ).get_or_retrieve(uri)

        assert retrieved.value is fallback_resource
        assert primary.calls == [uri]
        assert fallback.calls == [uri]

    def test_transient_error_is_not_treated_as_missing(self):
        uri = "urn:example:config"
        primary = FakeRetriever(
            "A",
            errors={uri: ConnectionError("connection interrupted")},
        )
        fallback = FakeRetriever(
            "B",
            responses={uri: Resource.opaque({"from": "B"})},
        )

        with pytest.raises(exceptions.Unretrievable):
            Registry(
                retrieve=with_fallback(primary, fallback),
            ).get_or_retrieve(uri)

        assert primary.calls == [uri]
        assert fallback.calls == []

    def test_primary_success_skips_fallback(self):
        uri = "urn:example:config"
        resource = Resource.opaque({"from": "A"})
        primary = FakeRetriever("A", responses={uri: resource})
        fallback = FakeRetriever("B")

        retrieved = Registry(
            retrieve=with_fallback(primary, fallback),
        ).get_or_retrieve(uri)

        assert retrieved.value is resource
        assert primary.calls == [uri]
        assert fallback.calls == []

    def test_every_source_missing_is_no_such_resource(self):
        uri = "urn:example:config"
        primary = FakeRetriever("A", missing={uri})
        fallback = FakeRetriever("B", missing={uri})

        with pytest.raises(exceptions.NoSuchResource):
            Registry(
                retrieve=with_fallback(primary, fallback),
            ).get_or_retrieve(uri)

    def test_cache_is_local_to_the_composed_retriever(self):
        uri = "urn:example:config"
        resource = Resource.opaque({"from": "B"})
        primary = FakeRetriever("A", missing={uri})
        fallback = FakeRetriever("B", responses={uri: resource})
        retrieve = with_fallback(primary, fallback)

        registry = Registry(retrieve=retrieve)
        first = registry.get_or_retrieve(uri)
        second = registry.get_or_retrieve(uri)

        assert second.value is first.value is resource
        assert primary.calls == [uri]
        assert fallback.calls == [uri]

        # A separately composed route keeps its own cache and re-asks.
        other_primary = FakeRetriever("A", missing={uri})
        other_fallback = FakeRetriever("B", responses={uri: resource})
        other = Registry(
            retrieve=with_fallback(other_primary, other_fallback),
        )
        assert other.get_or_retrieve(uri).value is resource
        assert other_primary.calls == [uri]
        assert other_fallback.calls == [uri]

    def test_construction_does_not_contact_any_source(self):
        primary = FakeRetriever("A")
        fallback = FakeRetriever("B")
        with_fallback(primary, fallback)
        assert primary.calls == []
        assert fallback.calls == []


class TestRoute:
    def test_dispatches_by_declared_prefix(self):
        first = Resource.opaque({"from": "A"})
        second = Resource.opaque({"from": "B"})
        library = FakeRetriever(
            "library",
            responses={"https://example.com/library/config": first},
        )
        archive = FakeRetriever(
            "archive",
            responses={"https://example.com/archive/old": second},
        )

        registry = Registry(
            retrieve=route(
                {
                    "https://example.com/library/": library,
                    "https://example.com/archive/": archive,
                },
            ),
        )

        assert (
            registry.get_or_retrieve(
                "https://example.com/library/config",
            ).value
            is first
        )
        assert (
            registry.get_or_retrieve(
                "https://example.com/archive/old",
            ).value
            is second
        )
        assert library.calls == ["https://example.com/library/config"]
        assert archive.calls == ["https://example.com/archive/old"]

    def test_longest_prefix_wins(self):
        generic = FakeRetriever("generic")
        specific = FakeRetriever(
            "specific",
            responses={"https://example.com/library/config": Resource.opaque(
                {"from": "specific"},
            )},
        )
        registry = Registry(
            retrieve=route(
                {
                    "https://example.com/": generic,
                    "https://example.com/library/": specific,
                },
            ),
        )

        retrieved = registry.get_or_retrieve(
            "https://example.com/library/config",
        )
        assert retrieved.value.contents == {"from": "specific"}
        assert generic.calls == []
        assert specific.calls == ["https://example.com/library/config"]

    def test_unmatched_uri_uses_default(self):
        resource = Resource.opaque({"from": "default"})
        default = FakeRetriever(
            "default",
            responses={"urn:example:elsewhere": resource},
        )
        registry = Registry(
            retrieve=route({"https://example.com/": FakeRetriever("x")},
                           default=default),
        )
        assert (
            registry.get_or_retrieve("urn:example:elsewhere").value
            is resource
        )

    def test_unmatched_uri_without_default_is_missing(self):
        registry = Registry(
            retrieve=route({"https://example.com/": FakeRetriever("x")}),
        )
        with pytest.raises(exceptions.NoSuchResource):
            registry.get_or_retrieve("urn:example:elsewhere")

    def test_empty_prefix_is_a_catch_all(self):
        resource = Resource.opaque({"from": "catchall"})
        catchall = FakeRetriever(
            "catchall",
            responses={"urn:example:anything": resource},
        )
        registry = Registry(retrieve=route({"": catchall}))
        assert registry.get_or_retrieve("urn:example:anything").value is (
            resource
        )

    def test_cache_is_local_to_the_composed_retriever(self):
        uri = "https://example.com/config"
        resource = Resource.opaque({"from": "A"})
        source = FakeRetriever("A", responses={uri: resource})
        retrieve = route({"https://example.com/": source})
        registry = Registry(retrieve=retrieve)

        first = registry.get_or_retrieve(uri)
        second = registry.get_or_retrieve(uri)
        assert second.value is first.value is resource
        assert source.calls == [uri]

        other_source = FakeRetriever("A", responses={uri: resource})
        other = Registry(
            retrieve=route({"https://example.com/": other_source}),
        )
        assert other.get_or_retrieve(uri).value is resource
        assert other_source.calls == [uri]

    def test_construction_does_not_contact_any_source(self):
        source = FakeRetriever("A")
        route({"https://example.com/": source}, default=FakeRetriever("d"))
        assert source.calls == []


class TestToCachedResource:
    def test_it_caches_retrieved_resources(self):
        contents = {"$schema": "https://json-schema.org/draft/2020-12/schema"}
        stack = [json.dumps(contents)]

        @to_cached_resource()
        def retrieve(uri):
            return stack.pop()

        registry = Registry(retrieve=retrieve)

        expected = Resource.from_contents(contents)

        got = registry.get_or_retrieve("urn:example:schema")
        assert got.value == expected

        # And a second time we get the same value.
        again = registry.get_or_retrieve("urn:example:schema")
        assert again.value is got.value

    def test_custom_loader(self):
        contents = {"$schema": "https://json-schema.org/draft/2020-12/schema"}
        stack = [json.dumps(contents)[::-1]]

        @to_cached_resource(loads=lambda s: json.loads(s[::-1]))
        def retrieve(uri):
            return stack.pop()

        registry = Registry(retrieve=retrieve)

        expected = Resource.from_contents(contents)

        got = registry.get_or_retrieve("urn:example:schema")
        assert got.value == expected

        # And a second time we get the same value.
        again = registry.get_or_retrieve("urn:example:schema")
        assert again.value is got.value

    def test_custom_from_contents(self):
        contents = {}
        stack = [json.dumps(contents)]

        @to_cached_resource(from_contents=DRAFT202012.create_resource)
        def retrieve(uri):
            return stack.pop()

        registry = Registry(retrieve=retrieve)

        expected = DRAFT202012.create_resource(contents)

        got = registry.get_or_retrieve("urn:example:schema")
        assert got.value == expected

        # And a second time we get the same value.
        again = registry.get_or_retrieve("urn:example:schema")
        assert again.value is got.value

    def test_custom_cache(self):
        schema = {"$schema": "https://json-schema.org/draft/2020-12/schema"}
        mapping = {
            "urn:example:1": dict(schema, foo=1),
            "urn:example:2": dict(schema, foo=2),
            "urn:example:3": dict(schema, foo=3),
        }

        resources = {
            uri: Resource.from_contents(contents)
            for uri, contents in mapping.items()
        }

        @to_cached_resource(cache=lru_cache(maxsize=2))
        def retrieve(uri):
            return json.dumps(mapping.pop(uri))

        registry = Registry(retrieve=retrieve)

        got = registry.get_or_retrieve("urn:example:1")
        assert got.value == resources["urn:example:1"]
        assert registry.get_or_retrieve("urn:example:1").value is got.value
        assert registry.get_or_retrieve("urn:example:1").value is got.value

        got = registry.get_or_retrieve("urn:example:2")
        assert got.value == resources["urn:example:2"]
        assert registry.get_or_retrieve("urn:example:2").value is got.value
        assert registry.get_or_retrieve("urn:example:2").value is got.value

        # This still succeeds, but evicts the first URI
        got = registry.get_or_retrieve("urn:example:3")
        assert got.value == resources["urn:example:3"]
        assert registry.get_or_retrieve("urn:example:3").value is got.value
        assert registry.get_or_retrieve("urn:example:3").value is got.value

        # And now this fails (as we popped the value out of `mapping`)
        with pytest.raises(exceptions.Unretrievable):
            registry.get_or_retrieve("urn:example:1")
