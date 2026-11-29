"""Adversarial review tests for T21a+T21b (the ``analyze`` step) — reviewer-added, not part of
the task's own suite. They try to break the implementation: prompt rendering on real-shaped data,
is_current/staleness edge cases, map-reduce budgeting, row locks held across LLM calls, citation
matching fallbacks, artifact dedupe, and failure classification."""
