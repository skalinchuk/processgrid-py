import os

from hypothesis import settings

# The profiles: "ci" is reproducible (derandomized) with more examples; "dev" keeps the defaults,
# fast and random; "verify" is the one the property check runs, at least 2,000 examples of every
# property, reproducible on CI.
settings.register_profile("ci", derandomize=True, max_examples=300, deadline=None)
settings.register_profile("dev", deadline=None)
settings.register_profile(
    "verify", derandomize=bool(os.environ.get("CI")), max_examples=2000, deadline=None
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci" if os.environ.get("CI") else "dev"))
