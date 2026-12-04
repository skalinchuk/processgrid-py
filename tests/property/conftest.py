import os

from hypothesis import settings

# "ci": reproducible (derandomized) and more examples; "dev": the defaults, fast and random.
settings.register_profile("ci", derandomize=True, max_examples=300, deadline=None)
settings.register_profile("dev", deadline=None)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci" if os.environ.get("CI") else "dev"))
