from __future__ import annotations

import re
from pathlib import Path

PROD_DIRS = ("api", "core", "nexus")
FORBIDDEN_FILES = (
    "nexus/infrastructure/adapters/mock_browser.py",
    "nexus/infrastructure/adapters/mock_trading.py",
    "nexus/infrastructure/adapters/mock_voice.py",
    "core/llm/providers/dummy.py",
    "_patch_history",
)
FORBIDDEN_CLASS_RE = re.compile(r"^\s*class\s+(?:Mock|Dummy|Fake)[A-Za-z0-9_]*\b", re.MULTILINE)


def test_no_mock_files_or_mock_classes_in_production_backend():
    root = Path(__file__).resolve().parents[2]
    for rel in FORBIDDEN_FILES:
        assert not (root / rel).exists(), f"Removed mock/legacy artifact still exists: {rel}"

    offenders = []
    for folder in PROD_DIRS:
        for py_file in (root / folder).rglob("*.py"):
            if "__pycache__" in py_file.parts:
                continue
            txt = py_file.read_text(encoding="utf-8", errors="ignore")
            for match in FORBIDDEN_CLASS_RE.finditer(txt):
                offenders.append(f"{py_file.relative_to(root)} -> {match.group(0).strip()}")

    assert not offenders, "Production mock/dummy classes found:\n" + "\n".join(offenders)
