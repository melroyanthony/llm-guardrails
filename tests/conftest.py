"""Property-test budget. CI derandomizes Hypothesis."""

from __future__ import annotations

import os
from datetime import timedelta

from hypothesis import settings

settings.register_profile(
    "bounded",
    max_examples=20,
    deadline=timedelta(milliseconds=500),
    derandomize=bool(os.environ.get("CI")),
)
settings.load_profile("bounded")
