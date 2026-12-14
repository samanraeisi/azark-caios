"""
AZARK OS — Operational Environment Variable Sanitizer (AG06-03 Section 7).
Enforces:
Untrusted Task Environment < Validated Runtime Configuration < Trusted Security Configuration
"""

import re
from typing import Dict, List, Set, Tuple


class EnvSanitizer:
    """Validates and sanitizes environment variables passing into container sandboxes."""

    KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
    MAX_KEY_LENGTH = 128
    MAX_VAL_LENGTH = 4096
    MAX_TOTAL_BYTES = 65536

    RESERVED_SECURITY_KEYS: Set[str] = {
        "http_proxy", "https_proxy", "no_proxy",
        "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    }

    SENSITIVE_KEY_MARKERS = ("KEY", "SECRET", "TOKEN", "PASS", "AUTH", "CRED")

    @classmethod
    def sanitize(
        cls,
        raw_env: Dict[str, str],
        trusted_security_env: Dict[str, str] = None,
    ) -> Tuple[Dict[str, str], List[str]]:
        """
        Sanitizes raw environment dictionary:
        - Drops invalid variable names.
        - Truncates/rejects oversized payloads.
        - Strips reserved security proxy keys from untrusted task inputs.
        - Merges trusted security env with absolute top priority.
        """
        sanitized: Dict[str, str] = {}
        rejected_reasons: List[str] = []
        total_size = 0

        # Process Untrusted Task Environment
        for k, v in raw_env.items():
            if not isinstance(k, str) or not isinstance(v, str):
                rejected_reasons.append(f"Non-string entry rejected: {k}")
                continue

            if not cls.KEY_PATTERN.match(k):
                rejected_reasons.append(f"Invalid key name rejected: {k}")
                continue

            if len(k) > cls.MAX_KEY_LENGTH:
                rejected_reasons.append(f"Key exceeds length limit: {k[:16]}...")
                continue

            if len(v) > cls.MAX_VAL_LENGTH:
                rejected_reasons.append(f"Value for {k} exceeds maximum length limit")
                continue

            if k in cls.RESERVED_SECURITY_KEYS:
                rejected_reasons.append(f"Reserved security proxy key stripped from task env: {k}")
                continue

            entry_size = len(k.encode("utf-8")) + len(v.encode("utf-8"))
            if total_size + entry_size > cls.MAX_TOTAL_BYTES:
                rejected_reasons.append("Total environment variable size exceeded limit")
                break

            sanitized[k] = v
            total_size += entry_size

        # Apply Trusted Security Configuration (Top Precedence)
        if trusted_security_env:
            for sec_k, sec_v in trusted_security_env.items():
                sanitized[sec_k] = sec_v

        return sanitized, rejected_reasons

    @classmethod
    def mask_for_logging(cls, env_dict: Dict[str, str]) -> Dict[str, str]:
        """Returns safe representation of environment with secrets redacted."""
        safe_copy = {}
        for k, v in env_dict.items():
            k_upper = k.upper()
            if any(marker in k_upper for marker in cls.SENSITIVE_KEY_MARKERS):
                safe_copy[k] = "********"
            else:
                safe_copy[k] = v
        return safe_copy
