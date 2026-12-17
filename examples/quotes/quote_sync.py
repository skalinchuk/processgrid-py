"""Run the process ``quote`` with a skill written here, without an event loop."""

from pathlib import Path

from pydantic import BaseModel

from processgrid import skill
from processgrid.sync import Engine


class Sample(BaseModel):
    id: str
    tests: int


@skill(effects=[])
def price_sample(sample: Sample) -> int:
    """Price the tests of one sample in euros."""
    return 25 * sample.tests


if __name__ == "__main__":
    with Engine() as engine:
        engine.load(Path(__file__).parent / "package", skills=[price_sample])
        samples = [{"id": "S-1", "tests": 3}, {"id": "S-2", "tests": 1}]
        run = engine.start("quote", {"samples": samples})
        print(engine.result(run))
