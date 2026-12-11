from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st
from mirror.jsonutil import canonical, dumps, loads

json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.decimals(allow_nan=False, allow_infinity=False)
    | st.text(),
    lambda inner: (
        st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=5), inner, max_size=4)
    ),
    max_leaves=20,
)


def test_numbers_keep_exact_text() -> None:
    assert dumps(loads('{"a": 9.000, "b": 3, "c": 0.1}')) == '{"a":9.000,"b":3,"c":0.1}'
    assert isinstance(loads("3"), int)
    assert loads("2.50") == Decimal("2.50")


def test_nan_literals_rejected() -> None:
    with pytest.raises(ValueError):
        loads('{"a": NaN}')


def test_canonical_ignores_key_order_but_not_number_text() -> None:
    assert canonical({"a": 1, "b": 2}) == canonical({"b": 2, "a": 1})
    assert canonical({"a": Decimal("9.0")}) != canonical({"a": Decimal("9.00")})


@given(json_values)
def test_roundtrip(value: object) -> None:
    assert canonical(loads(dumps(value))) == canonical(value)
