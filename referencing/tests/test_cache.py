import pytest

from referencing import Cache, Registry
from referencing.jsonschema import DRAFT202012 as D

BASE = "https://example.invalid/"


def dynamic(name, **kwargs):
    contents = {
        "$dynamicAnchor": "node",
        "const": name,
        "$id": BASE + name,
    }
    contents.update(kwargs)
    return D.create_resource(contents)


def make_registry(*names):
    return (
        Registry()
        .with_resources((BASE + name, dynamic(name)) for name in names)
        .crawl()
    )


@pytest.fixture
def anchor_calls(monkeypatch):
    calls = []
    original = Registry.anchor

    def anchor(self, uri, name):
        calls.append((uri, name))
        return original(self, uri, name)

    monkeypatch.setattr(Registry, "anchor", anchor)
    return calls


@pytest.fixture
def retrieval_calls(monkeypatch):
    calls = []
    original = Registry.get_or_retrieve

    def get_or_retrieve(self, uri):
        calls.append(uri)
        return original(self, uri)

    monkeypatch.setattr(Registry, "get_or_retrieve", get_or_retrieve)
    return calls


def lookup_node(registry, name, cache):
    return (
        registry.resolver(BASE + name, cache=cache)
        .lookup(BASE + "T")
        .resolver.lookup("#node")
    )


def values_for(registry, names, cache):
    return [
        lookup_node(registry, name, cache).contents["const"]
        for name in names
    ]


def test_cache_distinguishes_dynamic_parent_chains(anchor_calls):
    registry = make_registry("A", "B", "T")
    cache = Cache()

    assert values_for(registry, "ABA", cache) == ["A", "B", "A"]
    assert anchor_calls == [
        (BASE + "T", "node"),
        (BASE + "A", "node"),
        (BASE + "B", "node"),
    ]


def test_cache_reuses_static_resource_across_parent_chains(retrieval_calls):
    registry = make_registry("A", "B", "T")
    cache = Cache()
    resolvers = []

    for name in "ABA":
        resolved = (
            registry.resolver(BASE + name, cache=cache)
            .lookup(BASE + "T")
        )
        resolvers.append(resolved.resolver)

    assert retrieval_calls == [BASE + "T"]
    assert [resolver._base_uri for resolver in resolvers] == [
        BASE + "T",
        BASE + "T",
        BASE + "T",
    ]
    assert [
        [uri for uri, _ in resolver.dynamic_scope()]
        for resolver in resolvers
    ] == [
        [BASE + "A"],
        [BASE + "B"],
        [BASE + "A"],
    ]


def test_cache_reuses_static_anchor_with_contextual_resolvers(anchor_calls):
    registry = make_registry("A", "B", "T").with_resource(
        BASE + "S",
        D.create_resource(
            {"$id": BASE + "S", "$anchor": "stable", "const": "stable"},
        ),
    ).crawl()
    cache = Cache()

    resolved = [
        registry.resolver(BASE + name, cache=cache).lookup(BASE + "S#stable")
        for name in "AB"
    ]

    assert [each.contents["const"] for each in resolved] == [
        "stable",
        "stable",
    ]
    assert anchor_calls == [(BASE + "S", "stable")]
    assert [
        [uri for uri, _ in each.resolver.dynamic_scope()]
        for each in resolved
    ] == [
        [BASE + "A"],
        [BASE + "B"],
    ]


def test_returned_resolver_continues_relative_resolution():
    registry = Registry().with_resources(
        [
            (
                BASE + "A/",
                D.create_resource(
                    {
                        "$dynamicAnchor": "node",
                        "const": "A",
                        "$id": BASE + "A/",
                    },
                ),
            ),
            (
                BASE + "B/",
                D.create_resource(
                    {
                        "$dynamicAnchor": "node",
                        "const": "B",
                        "$id": BASE + "B/",
                    },
                ),
            ),
            (
                BASE + "T",
                D.create_resource(
                    {"$dynamicAnchor": "node", "$id": BASE + "T"},
                ),
            ),
            (
                BASE + "A/next",
                D.create_resource(
                    {"$id": BASE + "A/next", "const": "A-next"},
                ),
            ),
            (
                BASE + "B/next",
                D.create_resource(
                    {"$id": BASE + "B/next", "const": "B-next"},
                ),
            ),
        ],
    ).crawl()
    cache = Cache()

    for name in "AB":
        resolved = (
            registry.resolver(BASE + name + "/", cache=cache)
            .lookup(BASE + "T")
            .resolver.lookup("#node")
        )
        following = resolved.resolver.lookup("next")
        assert resolved.contents["const"] == name
        assert following.contents["const"] == name + "-next"
        assert following.resolver._base_uri == BASE + name + "/next"


def test_registry_replacement_only_invalidates_dependent_entries(anchor_calls):
    registry = make_registry("A", "B", "T")
    stable = D.create_resource(
        {
            "$id": BASE + "S",
            "$anchor": "stable",
            "const": "stable",
        },
    )
    registry = registry.with_resource(BASE + "S", stable).crawl()
    cache = Cache()

    assert values_for(registry, "ABA", cache) == ["A", "B", "A"]
    stable_resolved = registry.resolver(
        BASE + "S", cache=cache,
    ).lookup("#stable")
    assert stable_resolved.contents["const"] == "stable"

    anchor_calls.clear()
    replaced = registry.with_resource(BASE + "A", dynamic("A2")).crawl()
    assert values_for(replaced, "ABA", cache) == ["A2", "B", "A2"]
    assert (
        replaced.resolver(BASE + "S", cache=cache)
        .lookup("#stable")
        .contents["const"]
        == "stable"
    )
    assert anchor_calls == [(BASE + "A", "node")]


def test_cache_may_be_a_mapping():
    registry = make_registry("A", "B", "T")
    cache = {}

    assert values_for(registry, "ABA", cache) == ["A", "B", "A"]
    assert len(cache) > 0


def test_registry_level_cache_is_inherited():
    cache = Cache()
    registry = (
        Registry(cache=cache)
        .with_resources(
            (BASE + name, dynamic(name)) for name in ("A", "B", "T")
        )
        .crawl()
    )

    resolved = (
        registry.resolver(BASE + "A")
        .lookup(BASE + "T")
        .resolver.lookup("#node")
    )

    assert resolved.contents["const"] == "A"
    assert resolved.resolver.cache is cache


def test_lookup_cache_can_be_overridden():
    registry = make_registry("A", "B", "T")
    inherited = Cache()
    resolver = registry.resolver(BASE + "A", cache=inherited)

    explicit = Cache()
    enabled = resolver.lookup(BASE + "T", cache=explicit)
    assert enabled.resolver.cache is explicit

    automatic = resolver.lookup(BASE + "T", cache=True)
    assert isinstance(automatic.resolver.cache, Cache)

    disabled = resolver.lookup(BASE + "T", cache=False)
    assert disabled.resolver.cache is None


