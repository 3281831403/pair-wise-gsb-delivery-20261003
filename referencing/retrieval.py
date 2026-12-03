"""
Helpers related to (dynamic) resource retrieval.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING
import json

try:
    from typing_extensions import TypeVar
except ImportError:  # pragma: no cover
    from typing import TypeVar

from referencing import Resource
from referencing.exceptions import NoSuchResource

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from referencing.typing import URI, D, Retrieve, Resource as ResourceType

#: A serialized document (e.g. a JSON string)
_T = TypeVar("_T", default=str)


def to_cached_resource(
    cache: Callable[[Retrieve[D]], Retrieve[D]] | None = None,
    loads: Callable[[_T], D] = json.loads,
    from_contents: Callable[[D], Resource[D]] = Resource.from_contents,
) -> Callable[[Callable[[URI], _T]], Retrieve[D]]:
    """
    Create a retriever which caches its return values from a simpler callable.

    Takes a function which returns things like serialized JSON (strings) and
    returns something suitable for passing to `Registry` as a retrieve
    function.

    This decorator both reduces a small bit of boilerplate for a common case
    (deserializing JSON from strings and creating `Resource` objects from the
    result) as well as makes the probable need for caching a bit easier.
    Retrievers which otherwise do expensive operations (like hitting the
    network) might otherwise be called repeatedly.

    Examples
    --------

    .. testcode::

        from referencing import Registry
        from referencing.typing import URI
        import referencing.retrieval


        @referencing.retrieval.to_cached_resource()
        def retrieve(uri: URI):
            print(f"Retrieved {uri}")

            # Normally, go get some expensive JSON from the network, a file ...
            return '''
                {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "foo": "bar"
                }
            '''

        one = Registry(retrieve=retrieve).get_or_retrieve("urn:example:foo")
        print(one.value.contents["foo"])

        # Retrieving the same URI again reuses the same value (and thus doesn't
        # print another retrieval message here)
        two = Registry(retrieve=retrieve).get_or_retrieve("urn:example:foo")
        print(two.value.contents["foo"])

    .. testoutput::

        Retrieved urn:example:foo
        bar
        bar

    """
    if cache is None:
        cache = lru_cache(maxsize=None)

    def decorator(retrieve: Callable[[URI], _T]):
        @cache
        def cached_retrieve(uri: URI):
            response = retrieve(uri)
            contents = loads(response)
            return from_contents(contents)

        return cached_retrieve

    return decorator


def with_fallback(
    retrieve: Retrieve[D],
    *fallbacks: Retrieve[D],
) -> Retrieve[D]:
    """
    Return a retriever which consults fallback sources only when something
    is definitively missing.

    The given retrievers are tried in order, and the first one to return a
    `~referencing.Resource` is used.

    A retriever which raises `referencing.exceptions.NoSuchResource` is
    treated as an authoritative "this resource does not exist here" answer,
    so the next retriever is given a chance to serve the URI. Any other
    exception instead represents a transient retrieval failure (and is
    ultimately surfaced as `referencing.exceptions.Unretrievable`); it is
    propagated immediately without consulting the remaining retrievers, so
    that an interrupted connection is never mistaken for a missing resource
    and a stale fallback copy is never treated as the current version.

    Successfully retrieved resources are cached within the returned
    retriever, so once a source has answered for a URI it is not contacted
    again. The cache belongs solely to the returned object, meaning each
    composed source route keeps its caching closed off from the others.

    No retriever is called while this function itself runs.
    """
    cache: dict[URI, ResourceType[D]] = {}
    retrievers = (retrieve, *fallbacks)

    def fallback_retrieve(uri: URI) -> ResourceType[D]:
        cached = cache.get(uri)
        if cached is not None:
            return cached
        for candidate in retrievers:
            try:
                resource = candidate(uri)
            except NoSuchResource:
                continue
            cache[uri] = resource
            return resource
        raise NoSuchResource(ref=uri)

    return fallback_retrieve


def route(
    routes: Mapping[str, Retrieve[D]],
    *,
    default: Retrieve[D] | None = None,
) -> Retrieve[D]:
    """
    Return a retriever which reads URIs from sources declared per address
    range.

    Each mapping key is a URI prefix declaring a range of addresses, and the
    corresponding retriever owns that range. A URI is dispatched to the
    retriever registered for the *longest* matching prefix, so more specific
    ranges take precedence over broader ones. An empty string prefix matches
    every URI and may be used to declare a catch-all source.

    URIs which match no declared prefix are passed to ``default`` if one is
    given, and otherwise result in
    `referencing.exceptions.NoSuchResource`.

    As with `with_fallback`, successful lookups are cached within the
    returned retriever, and no retriever is called while this function itself
    runs.
    """
    ordered = tuple(
        sorted(routes.items(), key=lambda each: len(each[0]), reverse=True),
    )
    cache: dict[URI, ResourceType[D]] = {}

    def routed_retrieve(uri: URI) -> ResourceType[D]:
        cached = cache.get(uri)
        if cached is not None:
            return cached
        for prefix, retrieve in ordered:
            if uri.startswith(prefix):
                resource = retrieve(uri)
                cache[uri] = resource
                return resource
        if default is None:
            raise NoSuchResource(ref=uri)
        resource = default(uri)
        cache[uri] = resource
        return resource

    return routed_retrieve
