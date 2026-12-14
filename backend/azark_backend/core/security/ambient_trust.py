"""
AZARK OS — Authoritative Ambient Trust Policy Evaluator (AZK-R6A).
Enforces strict fail-closed verification of AZARK_AMBIENT_TRUST.
"""

import os
from typing import Optional, Tuple

AMBIENT_TRUST_ENV_VAR = "AZARK_AMBIENT_TRUST"


class AmbientTrustPolicyError(PermissionError):
    """Raised when AZARK_AMBIENT_TRUST is unset, enabled, or invalid."""


def evaluate_ambient_trust_policy(raw_value: Optional[str] = None) -> Tuple[bool, str]:
    """
    Evaluates whether Ambient Trust is explicitly disabled.
    Returns (is_safely_disabled, reason).
    Only exact normalized 'false' returns True; unset, empty, true-like, or invalid values fail closed.
    """
    value = os.environ.get(AMBIENT_TRUST_ENV_VAR) if raw_value is None else raw_value
    if value is None:
        return False, f"{AMBIENT_TRUST_ENV_VAR} is unset; fail-closed policy requires explicit 'false'."

    normalized = value.strip().lower()
    if normalized == "":
        return False, f"{AMBIENT_TRUST_ENV_VAR} is empty; fail-closed policy requires explicit 'false'."

    if normalized == "false":
        return True, f"{AMBIENT_TRUST_ENV_VAR} is explicitly disabled ('false')."

    return (
        False,
        f"{AMBIENT_TRUST_ENV_VAR} has permissive or unrecognized value {value!r}; "
        "fail-closed policy requires explicit 'false'.",
    )


def is_ambient_trust_disabled(raw_value: Optional[str] = None) -> bool:
    """Returns True ONLY when AZARK_AMBIENT_TRUST is explicitly set to normalized 'false'."""
    disabled, _ = evaluate_ambient_trust_policy(raw_value)
    return disabled


def is_ambient_trust_enabled(raw_value: Optional[str] = None) -> bool:
    """Returns True whenever Ambient Trust is NOT explicitly disabled (fail-closed)."""
    return not is_ambient_trust_disabled(raw_value)


def assert_ambient_trust_disabled(raw_value: Optional[str] = None) -> None:
    """Raises AmbientTrustPolicyError unless AZARK_AMBIENT_TRUST is explicitly set to 'false'."""
    disabled, reason = evaluate_ambient_trust_policy(raw_value)
    if not disabled:
        raise AmbientTrustPolicyError(reason)
