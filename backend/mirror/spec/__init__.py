"""Behavioral spec: what discovery found, as one executable rule set per endpoint."""

from mirror.spec.builder import build_spec
from mirror.spec.model import Spec, SpecEndpoint, SpecRule, Unresolved

__all__ = ["Spec", "SpecEndpoint", "SpecRule", "Unresolved", "build_spec"]
