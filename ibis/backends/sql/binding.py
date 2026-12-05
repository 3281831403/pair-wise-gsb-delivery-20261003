from __future__ import annotations

from typing import TYPE_CHECKING, Any

from public import public

import ibis.common.exceptions as exc
import ibis.expr.datatypes as dt
import ibis.expr.operations as ops

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence


@public
class Binding:
    """A single entry in a compiled parameter layout.

    A binding records the stable position and display name of a single
    :class:`~ibis.expr.operations.generic.ScalarParameter` identity so that the
    compiled SQL can be reused with different concrete values without touching
    the SQL text.
    """

    __slots__ = ("param", "name", "index", "value")

    def __init__(
        self,
        param: ops.ScalarParameter,
        *,
        name: str,
        index: int,
        value: Any = None,
    ) -> None:
        self.param = param
        self.name = name
        self.index = index
        self.value = value

    @property
    def dtype(self) -> dt.DataType:
        """The data type of the parameter."""
        return self.param.dtype

    def bind(self, value: Any) -> Binding:
        """Return a copy of the binding with ``value`` normalized to the dtype."""
        try:
            normalized = dt.normalize(self.param.dtype, value)
        except (TypeError, ValueError) as e:
            raise exc.IbisTypeError(
                f"Invalid value {value!r} for parameter {self.name!r} "
                f"of type {self.param.dtype!r}: {e}"
            ) from e
        return Binding(self.param, name=self.name, index=self.index, value=normalized)

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(name={self.name!r}, index={self.index:d}, "
            f"dtype={self.param.dtype!r}, value={self.value!r})"
        )


@public
class Bindings:
    """A stable, identity-based parameter layout produced while compiling.

    The layout is indexed by the identity of each
    :class:`~ibis.expr.operations.generic.ScalarParameter`, so two distinct
    parameters that happen to share a display name are never confused, while a
    single parameter referenced more than once in an expression only occupies a
    single slot.

    The same layout can be re-bound to different values any number of times,
    producing either positional values (for drivers that only support ``?``
    style placeholders) or name/value pairs (for drivers supporting named
    placeholders).
    """

    __slots__ = ("_params", "_names", "_values", "_occurrences")

    def __init__(
        self,
        params: Sequence[ops.ScalarParameter],
        *,
        names: Mapping[ops.ScalarParameter, str] | None = None,
        values: Mapping[ops.ScalarParameter, Any] | None = None,
    ) -> None:
        # keep an ordered, de-duplicated list of parameter identities
        deduped: list[ops.ScalarParameter] = []
        seen: set[int] = set()
        for param in params:
            if id(param) not in seen:
                seen.add(id(param))
                deduped.append(param)

        self._params: tuple[ops.ScalarParameter, ...] = tuple(deduped)
        self._names: dict[ops.ScalarParameter, str] = {}
        self._values: dict[ops.ScalarParameter, Any] = {}
        # parameters in the order their placeholders appear in the SQL text
        self._occurrences: tuple[ops.ScalarParameter, ...] = tuple(deduped)

        used: set[str] = set()
        for index, param in enumerate(self._params):
            base_name = param.name if names is None else names[param]
            name = self._unique_name(base_name, used)
            self._names[param] = name
            if values is not None and param in values:
                self._values[param] = dt.normalize(param.dtype, values[param])

    @staticmethod
    def _unique_name(name: str, used: set[str]) -> str:
        candidate = name
        counter = 1
        while candidate in used:
            candidate = f"{name}_{counter:d}"
            counter += 1
        used.add(candidate)
        return candidate

    @classmethod
    def from_expr(
        cls,
        op: ops.Node,
        *,
        values: Mapping[ops.ScalarParameter, Any] | None = None,
    ) -> Bindings:
        """Build a layout from every scalar parameter appearing in ``op``.

        Parameters are collected in topological order, which keeps the layout
        stable across repeated compilations of the same expression.
        """
        params = op.find(ops.ScalarParameter, ordered=True)
        return cls(params, values=values)

    def with_occurrences(
        self, occurrences: Sequence[ops.ScalarParameter]
    ) -> Bindings:
        """Record the order in which placeholders appear in the SQL text."""
        new = type(self)(self._params, names=self._names, values=self._values)
        new._occurrences = tuple(occurrences)
        return new

    def __len__(self) -> int:
        return len(self._params)

    @property
    def params(self) -> tuple[ops.ScalarParameter, ...]:
        """The distinct parameter identities, in stable layout order."""
        return self._params

    def __iter__(self) -> Iterator[Binding]:
        for index, param in enumerate(self._params):
            yield Binding(
                param,
                name=self._names[param],
                index=index,
                value=self._values.get(param),
            )

    def __contains__(self, param: ops.ScalarParameter) -> bool:
        return param in self._names

    def __getitem__(self, param: ops.ScalarParameter) -> Binding:
        if param not in self._names:
            raise KeyError(param)
        return Binding(
            param,
            name=self._names[param],
            index=self._params.index(param),
            value=self._values.get(param),
        )

    @property
    def names(self) -> tuple[str, ...]:
        """The unique display names of the layout, in positional order."""
        return tuple(self._names[param] for param in self._params)

    @property
    def dtypes(self) -> tuple[dt.DataType, ...]:
        """The data types of the layout, in positional order."""
        return tuple(param.dtype for param in self._params)

    def name_of(self, param: ops.ScalarParameter) -> str:
        """Return the unique display name assigned to ``param``."""
        return self._names[param]

    def index_of(self, param: ops.ScalarParameter) -> int:
        """Return the stable positional index assigned to ``param``."""
        return self._params.index(param)

    def bind(self, values: Mapping[Any, Any]) -> Bindings:
        """Return a new layout with concrete values attached.

        ``values`` may be keyed by scalar parameter expression, by scalar
        parameter operation, or by display name. Identity keys always take
        precedence so that two parameters sharing a display name cannot be
        confused.
        """
        import ibis.expr.types as ir

        resolved: dict[ops.ScalarParameter, Any] = {}
        by_name = {self._names[param]: param for param in self._params}

        for key, value in values.items():
            if isinstance(key, ops.ScalarParameter):
                param = key
            elif isinstance(key, ir.Expr):
                param = key.op()
            elif isinstance(key, str):
                if key not in by_name:
                    raise exc.IbisInputError(
                        f"Unknown parameter name {key!r}; "
                        f"expected one of {self.names}"
                    )
                param = by_name[key]
            else:
                raise exc.IbisInputError(
                    f"Unsupported parameter key {key!r} of type "
                    f"{type(key).__name__}"
                )

            if param not in self._names:
                raise exc.IbisInputError(
                    "Parameter is not part of this expression's layout"
                )
            resolved[param] = value

        missing = [
            self._names[param]
            for param in self._params
            if param not in resolved and param not in self._values
        ]
        if missing:
            raise exc.IbisInputError(
                f"Missing values for parameters: {', '.join(missing)}"
            )

        # validate and normalize each newly supplied value against its own
        # parameter so that an error points at the specific broken entry
        normalized: dict[ops.ScalarParameter, Any] = {}
        for param, value in resolved.items():
            try:
                normalized[param] = dt.normalize(param.dtype, value)
            except (TypeError, ValueError) as e:
                raise exc.IbisTypeError(
                    f"Invalid value {value!r} for parameter "
                    f"{self._names[param]!r} of type {param.dtype!r}: {e}"
                ) from e

        merged = {**self._values, **normalized}
        result = type(self)(self._params, names=self._names, values=merged)
        result._occurrences = self._occurrences
        return result

    def positional(self) -> tuple[Any, ...]:
        """Return one bound value per placeholder occurrence, in SQL order.

        Positional drivers (e.g. the sqlite3 ``?`` style) require a value for
        every placeholder in the statement, so a parameter referenced more
        than once contributes its value multiple times.

        Raises if any parameter is still unbound.
        """
        self._check_complete()
        ordered = self._occurrences or self._params
        return tuple(self._values[param] for param in ordered)

    def unique_positional(self) -> tuple[Any, ...]:
        """Return the bound values once each, in stable layout order."""
        self._check_complete()
        return tuple(self._values[param] for param in self._params)

    def named(self) -> dict[str, Any]:
        """Return a mapping of display name to bound value.

        Raises if any parameter is still unbound.
        """
        self._check_complete()
        return {
            self._names[param]: self._values[param] for param in self._params
        }

    def _check_complete(self) -> None:
        unbound = [
            self._names[param]
            for param in self._params
            if param not in self._values
        ]
        if unbound:
            raise exc.UnboundExpressionError(
                "Cannot produce values for unbound parameters: "
                + ", ".join(unbound)
            )

    def __eq__(self, other: Any) -> bool:
        if not isinstance(other, Bindings):
            return NotImplemented
        return self._params == other._params and self._names == other._names

    def __hash__(self) -> int:
        return hash(self._params)

    def __repr__(self) -> str:
        entries = ", ".join(
            f"{self._names[param]}={self._values.get(param)!r}"
            for param in self._params
        )
        return f"{type(self).__name__}({entries})"
