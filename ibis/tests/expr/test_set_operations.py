from __future__ import annotations

import pytest

import ibis
import ibis.expr.datatypes as dt
import ibis.expr.operations as ops
from ibis.common.exceptions import IbisTypeError, RelationError


class A:
    a: int
    b: str
    c: float


# identical to A
class B:
    a: int
    b: str
    c: float


# same as A with different order
class C:
    c: float
    b: str
    a: int


class D:
    a: str
    b: str
    c: str


a = ibis.table(A)
b = ibis.table(B)
c = ibis.table(C)
d = ibis.table(D)


@pytest.mark.parametrize("method", ["union", "intersect", "difference"])
def test_operation_requires_equal_schemas(method):
    with pytest.raises(RelationError, match="`c`: string != float64"):
        getattr(a, method)(d)


@pytest.mark.parametrize("method", ["union", "intersect", "difference"])
def test_operation_supports_schemas_with_different_field_order(method):
    u1 = getattr(a, method)(b)
    u2 = getattr(a, method)(c)

    assert u1.schema() == a.schema()

    u1 = u1.op()
    assert u1.left == a.op()
    assert u1.right == b.op()

    # a selection is added to ensure that the field order of the right table
    # matches the field order of the left table
    u2 = u2.op()
    assert u2.schema == a.schema()
    assert u2.left == a.op()

    reprojected = c.select(["a", "b", "c"])
    assert u2.right == reprojected.op()


def test_union_by_name_aligns_missing_columns():
    old = ibis.table({"id": "int64", "reading": "float64"}, name="old")
    new = ibis.table(
        {"id": "int64", "reading": "float64", "unit": "string"}, name="new"
    )

    result = old.union(new, by_name=True)

    assert result.schema() == ibis.schema(
        {"id": "int64", "reading": "float64", "unit": "string"}
    )
    assert result.op().left.values["unit"] == ops.Literal(None, dt.string)
    assert result.op().right == new.op()


def test_union_by_name_respects_column_contract():
    old = ibis.table({"id": "int64", "reading": "float64"}, name="old")
    new = ibis.table({"readings": "int32", "id": "int32"}, name="new")

    result = old.union(new, by_name=True, columns=["id", "reading", "readings"])

    assert result.columns == ("id", "reading", "readings")
    assert result.schema() == ibis.schema(
        {"id": "int64", "reading": "float64", "readings": "int32"}
    )


def test_union_by_name_schema_contract():
    old = ibis.table({"id": "int64", "reading": "float64"}, name="old")
    new = ibis.table({"id": "int32", "reading": "float32"}, name="new")

    contract = ibis.schema({"unit": "string", "id": "int64", "reading": "float64"})
    result = old.union(new, by_name=True, schema=contract)

    assert result.schema() == contract


def test_union_by_name_rejects_incompatible_types():
    left = ibis.table({"x": "int64"}, name="left")
    right = ibis.table({"x": "string"}, name="right")

    with pytest.raises(
        (IbisTypeError, RelationError), match="Cannot merge column 'x'"
    ):
        left.union(right, by_name=True)


def test_union_without_by_name_requires_exact_schema():
    old = ibis.table({"id": "int64", "reading": "float64"}, name="old")
    new = ibis.table(
        {"id": "int64", "reading": "float64", "unit": "string"}, name="new"
    )

    with pytest.raises(RelationError, match="Table schemas must be equal"):
        old.union(new)
