"""Run the process ``quote`` with a skill written here."""

import asyncio
from pathlib import Path

from pydantic import BaseModel

from processgrid import Engine, skill


class Sample(BaseModel):
    id: str
    tests: int


@skill(effects=[])
def price_sample(sample: Sample) -> int:
    """Price the tests of one sample in euros."""
    return 25 * sample.tests


async def main() -> None:
    async with Engine() as engine:
        await engine.load(Path(__file__).parent / "package", skills=[price_sample])
        samples = [{"id": "S-1", "tests": 3}, {"id": "S-2", "tests": 1}]
        run = await engine.start("quote", {"samples": samples})
        print(await engine.result(run))


if __name__ == "__main__":
    asyncio.run(main())
