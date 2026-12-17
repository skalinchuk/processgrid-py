"""The delay before a retry equals the exact product, computed in whole numbers alone."""

from decimal import Decimal
from typing import TYPE_CHECKING

from hypothesis import given
from hypothesis import strategies as st

from processgrid.core.interpreter.retry import delay
from processgrid.core.validator.graphs import Graph, Step

if TYPE_CHECKING:
    from processgrid.core._json import JsonObject


@given(
    first=st.integers(0, 10**10),
    digits=st.integers(0, 12),
    data=st.data(),
    attempt=st.integers(1, 99),
    most=st.none() | st.integers(0, 10**12),
)
def test_a_delay_is_the_exact_product_bounded_and_rounded_down(
    first: int, digits: int, data: st.DataObject, attempt: int, most: int | None
) -> None:
    scaled = data.draw(st.integers(10**digits, 10 * 10**digits), label="multiplier")
    multiplier = Decimal(scaled).scaleb(-digits)
    backoff: JsonObject = {"delay": f"{first}ms", "multiplier": multiplier}
    if most is not None:
        backoff["maxDelay"] = f"{most}ms"
    value: JsonObject = {"retry": {"maxAttempts": 100, "backoff": backoff}}
    step = Step("weigh", "/spec/steps/weigh", value, Graph("/spec", "weigh", {}, None))
    exact = first * scaled ** (attempt - 1) // 10 ** (digits * (attempt - 1))
    assert delay(step, attempt) == (exact if most is None else min(exact, most))
