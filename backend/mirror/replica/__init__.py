"""Spec-interpreter replica (``app``) and the sandbox that runs it (``sandbox``).

``mirror.replica.app`` may import only ``mirror.rules`` and ``mirror.jsonutil`` (an
import contract enforces it): the replica must run from a spec alone.
"""
