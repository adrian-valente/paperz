"""Adversarial review tests for T34 (review page engine) — written by the independent reviewer.

They live outside ``test_t34_*`` on purpose: they try to BREAK the implementation (human-removal
semantics, the human-edit race under a frozen clock, insert races on real connections), not to
describe it.
"""
