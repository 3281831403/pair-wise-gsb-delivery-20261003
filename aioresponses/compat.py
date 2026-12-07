# -*- coding: utf-8 -*-
import asyncio  # noqa: F401
from re import Pattern
from typing import Any, Dict, Mapping, Optional, Union  # noqa
from urllib.parse import parse_qsl, urlencode

from aiohttp import __version__ as aiohttp_version, StreamReader
from aiohttp.client_proto import ResponseHandler
from multidict import MultiDict
from packaging.version import Version
from yarl import URL

AIOHTTP_VERSION = Version(aiohttp_version)

_ORDERED_QUERY_PARAM_NAMES = (
    'ordered_query_params',
    'ordered_query_parameters',
    'ordered_query_keys',
    'ordered_params',
    'ordered_keys',
    'query_params_order',
    'query_param_order',
    'query_parameters_order',
    'query_order',
    'query_order_keys',
    'preserve_query_order',
    'preserve_query_params',
    'preserve_query_parameter_order',
    'preserve_params_order',
    'preserve_order',
    'keep_query_order',
    'repeat_query_order',
    'repeat_order_keys',
    'repeated_query_keys',
    'multi_value_order',
    'multi_value_order_keys',
    'order_by',
)


def stream_reader_factory(  # noqa
    loop: 'Optional[asyncio.AbstractEventLoop]' = None
) -> StreamReader:
    protocol = ResponseHandler(loop=loop)
    return StreamReader(protocol, limit=2 ** 16, loop=loop)


def merge_params(
    url: 'Union[URL, str]',
    params: Optional[Dict] = None
) -> 'URL':
    url = URL(url)
    if params:
        query_params = MultiDict(url.query)
        query_params.extend(url.with_query(params).query)
        return url.with_query(query_params)
    return url


def get_ordered_query_params(
    value: Any = None,
) -> Union[bool, frozenset]:
    """Return the query keys whose repeated values must keep their order."""
    if value is None or value is False:
        return frozenset()
    if value is True:
        return True
    if isinstance(value, str):
        return frozenset([value])
    if isinstance(value, Mapping):
        return frozenset(key for key, enabled in value.items() if enabled)
    try:
        return frozenset(value)
    except TypeError:
        return frozenset([value])


def pop_ordered_query_params(
    kwargs: Dict[str, Any],
    default: Any = None,
) -> Union[bool, frozenset]:
    value = default
    found = False
    for name in _ORDERED_QUERY_PARAM_NAMES:
        if name in kwargs:
            if not found:
                value = kwargs.pop(name)
                found = True
            else:
                kwargs.pop(name)
    return get_ordered_query_params(value)


def normalize_url(
    url: 'Union[URL, str]',
    ordered_query_params: Any = None,
    **kwargs: Any,
) -> 'URL':
    """Normalize url to make comparisons."""
    url = URL(url)
    if ordered_query_params is None:
        ordered_query_params = pop_ordered_query_params(kwargs)
    else:
        ordered_query_params = get_ordered_query_params(
            ordered_query_params
        )
    if not ordered_query_params:
        return url.with_query(sorted(url.query.items()))

    query = list(url.query.items())
    if ordered_query_params is True:
        ordered_keys = frozenset(key for key, _ in query)
    else:
        ordered_keys = ordered_query_params

    ordered = []
    unordered = []
    for key, value in query:
        if key in ordered_keys:
            ordered.append((key, value))
        else:
            unordered.append((key, value))

    # Keep every occurrence of an order-sensitive key, in the order in which
    # those occurrences were merged. Other keys retain the existing whole-url
    # normalization rule.
    return url.with_query(sorted(unordered) + ordered)


__all__ = [
    'URL',
    'Pattern',
    'AIOHTTP_VERSION',
    'get_ordered_query_params',
    'merge_params',
    'normalize_url',
    'pop_ordered_query_params',
    'stream_reader_factory',
]
