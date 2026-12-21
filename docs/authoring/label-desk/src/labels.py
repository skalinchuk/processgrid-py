"""The code of the skills of the package ``label-desk``."""


def format_label(sample: dict[str, str]) -> dict[str, str]:
    """Return the text of the label of ``sample``."""
    return {"label": f"{sample['sampleId']} / {sample['matrix'].upper()}"}


def match_label(given: dict[str, dict[str, object]]) -> dict[str, float]:
    """Score 1 when the reviewer judged the legibility as the case expects, else 0."""
    expected = given["case"].get("expected")
    observed = given["observation"].get("output")
    if not isinstance(expected, dict) or not isinstance(observed, dict):
        return {"score": 0.0}
    return {"score": 1.0 if expected.get("legible") == observed.get("legible") else 0.0}
