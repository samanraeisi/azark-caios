# Technical Report: Isolated Sandbox Patch Capability (AZK-R10)

- **Phase ID:** `AZK-R10-SANDBOX-PATCH-CAPABILITY-01`
- **Date:** 2026-11-14
- **Status:** `VERIFIED` (133 passed, 1 skipped, 0 failed)
- **Scope:** Bounded sandbox file inspection, dry-run Unified Diff generation, and PolicyGate-governed atomic patching

---

## 1. Security & Runtime Architecture

- **Sandbox File & Patch Tools (`core/tools/sandbox_patch_tools.py`):**
  - `sandbox_read_file` (`RiskLevel.LOW`): Reads bounded UTF-8 slices strictly inside `workspace_root` while blocking path traversal, symlink escapes, and sensitive secret files (`.env*`, `.git`, `.ssh`, private keys).
  - `sandbox_propose_patch` (`RiskLevel.LOW`): Validates exact target context and computes a deterministic Unified Diff alongside a `patch_sha256` digest without mutating disk state.
  - `sandbox_apply_patch` (`RiskLevel.HIGH`): Enforces `TrustedExecutionContext` with a single-use `PolicyGate` `ApprovalGrant` and verifies `expected_patch_sha256` before performing an atomic `os.replace()` inside the sandbox workspace.
- **Orchestrator & Gateway Wiring (`core/operator/orchestrator.py`, `nexus/application/gateway.py`):**
  - Registered all three sandbox tools in `NexusGateway` and `ALLOWED_MVP_CAPABILITIES`.
  - Updated `RoadMapOperator._dispatch_validated_plan()` to execute `LOW`-risk read/diff steps sequentially and pause at `PAUSED_FOR_APPROVAL` before any `HIGH`-risk `sandbox_apply_patch` step.

---

## 2. Verification Evidence

- Executed `tests/security/test_sandbox_patch_tools.py`, `tests/core/test_operator_sandbox_patch_flow.py`, and full security/core/API regression suites: **133 passed, 1 skipped, 0 failed**.
- Verified path traversal blocking, symlink escape prevention, sensitive-file denylists, SHA-256 tamper rejection, and end-to-end human approval resumption.
