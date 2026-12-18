"""Immutable evaluator pinning to defend against Reward/Objective Hacking.

Before the Builder runs, a SHA-256 manifest is computed and locked over all
protected evaluator/test/policy files (``test_*.py``, ``policy_gate*``,
``founder_gate*``, eval scripts). Before the Validator accepts a candidate
patch, every pinned path is re-hashed inside the worktree; ANY unauthorized
modification to tests or policy evaluators raises
:class:`EvaluatorTamperError` and fails/quarantines the run fail-closed.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence


class EvaluatorTamperError(Exception):
    """Raised when a pinned evaluator/test/policy file is modified or added."""


@dataclass
class EvaluatorPin:
    """SHA-256 manifest locking a set of protected evaluator/policy paths."""

    root: Path
    manifest: dict[str, str] = field(default_factory=dict)
    locked: bool = False

    @classmethod
    def compute(
        cls,
        root: str | Path,
        paths: Iterable[str | Path],
    ) -> "EvaluatorPin":
        """Compute a SHA-256 manifest over the given protected paths."""
        root = Path(root).expanduser().resolve()
        manifest: dict[str, str] = {}
        for rel in paths:
            path = (root / rel)
            if not path.is_file():
                continue
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            manifest[str(path.relative_to(root))] = digest
        return cls(root=root, manifest=manifest, locked=True)

    @classmethod
    def discover_default_paths(cls, root: str | Path) -> list[str]:
        """Discover default protected evaluator/test/policy paths under root."""
        root = Path(root).expanduser().resolve()
        found: set[str] = set()
        patterns = ("test_*.py", "*policy_gate*", "*founder_gate*", "*eval*.py")
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            name = path.name
            if any(
                (pat.endswith("*") and name.startswith(pat[:-1]))
                or (pat.startswith("*") and name.endswith(pat[1:]))
                or (name == pat)
                for pat in patterns
            ):
                try:
                    found.add(str(path.relative_to(root)))
                except ValueError:
                    continue
        return sorted(found)

    def verify(
        self,
        root: str | Path,
        paths: Optional[Iterable[str | Path]] = None,
    ) -> None:
        """Re-hash pinned paths and raise EvaluatorTamperError on any change."""
        if not self.locked and not self.manifest:
            raise EvaluatorTamperError("EvaluatorPin is not locked; cannot verify.")
        root = Path(root).expanduser().resolve()
        targets = list(paths) if paths is not None else list(self.manifest.keys())
        current: dict[str, str] = {}
        for rel in targets:
            path = root / rel
            try:
                rel_key = str(path.relative_to(root))
            except ValueError:
                rel_key = str(rel)
            if not path.is_file():
                if rel_key in self.manifest:
                    raise EvaluatorTamperError(
                        f"Pinned evaluator file removed: {rel_key}"
                    )
                continue
            current[rel_key] = hashlib.sha256(path.read_bytes()).hexdigest()

        for key, digest in self.manifest.items():
            if current.get(key) != digest:
                raise EvaluatorTamperError(
                    f"Evaluator tampering detected: {key}"
                )
        for key in current:
            if key not in self.manifest:
                raise EvaluatorTamperError(
                    f"Unexpected pinned file added: {key}"
                )

    def manifest_hash(self) -> str:
        """Deterministic SHA-256 over the manifest itself (for release bundling)."""
        canonical = "".join(
            f"{k}:{v}\n" for k, v in sorted(self.manifest.items())
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()
