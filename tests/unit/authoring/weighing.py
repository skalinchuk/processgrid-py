"""Skills written in Python, for the tests; their digests cover this file and ``units.py``."""

import asyncio
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator
from tests.unit.authoring.units import grams

from processgrid import Call, skill


class Sample(BaseModel):
    """A sample as it was received."""

    id: str
    weight: Decimal = Field(alias="weightInKg")

    @field_validator("weight")
    @classmethod
    def _is_weighed(cls, weight: Decimal) -> Decimal:
        # A type of the profile cannot say this.
        if weight % 2 == 1:
            raise ValueError(f"{weight} is odd")
        return weight


class Weight(BaseModel):
    """What the scale said."""

    sample: str
    grams: int
    key: str


@skill(effects=["network.read"], include=["units.py"])
def weigh_sample(sample: Sample, call: Call) -> Weight:
    """Weigh a sample."""
    return Weight(sample=sample.id, grams=grams(sample.weight), key=call.key)


@skill(effects=[], name="add-up", version="2.1.0", description="Adds numbers.")
async def add(numbers: list[int]) -> int:
    await asyncio.sleep(0)
    return sum(numbers)


class Scale:
    """Holds a skill that is a static method."""

    @staticmethod
    @skill(effects=[])
    def tare(sample: Sample) -> str:
        """Set the scale to nothing."""
        return 7 if sample.id == "wrong" else sample.id  # type: ignore[return-value]  # on purpose
