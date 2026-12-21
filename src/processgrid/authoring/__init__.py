"""Authoring in Python: the ``@skill`` decorator and the types it derives.

Internal: ``processgrid`` exports ``skill`` and ``SkillError``, which are public there.
"""

from processgrid.authoring.decorator import addition_of, skill
from processgrid.authoring.types import SkillError

__all__ = ["SkillError", "addition_of", "skill"]
