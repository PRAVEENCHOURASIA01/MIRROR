"""Exception hierarchy. Callers catch these, never bare ``Exception``."""

from __future__ import annotations


class MirrorError(Exception):
    """Base class for all MIRROR errors."""


class ConfigError(MirrorError):
    """Invalid or missing configuration."""


class ClientError(MirrorError):
    """The black-box client could not build or send a request."""


class StorageError(MirrorError):
    """Database state is missing or inconsistent."""


class RuleValidationError(MirrorError):
    """A rule or rule set is structurally invalid (rejected, never silently repaired)."""


class EvaluationError(MirrorError):
    """A well-formed rule set could not be evaluated for a given input.

    Examples: a variable is referenced before assignment, or arithmetic hits a non-number.
    The replica turns this into a 500 so the difftest reports it as a ``replica_error``.
    """
