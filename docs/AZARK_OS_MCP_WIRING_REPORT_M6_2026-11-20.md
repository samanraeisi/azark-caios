# AZARK OS — Phase M6 Verification Report (ATLAS Tabular Workflow)

- **Phase:** M6 — Tabular Workflow Integration (AutoGluon / TabPFN)
- **Date (UTC):** 2026-11-20
- **Branch / Baseline Commit:** `main` @ `554cf9f`
- **Verdict:** **PASS**

## 1. Scope & Architectural Decision
- Verified the existing `ATLAS` tabular workflow (`core/tabular`, `core/tools/atlas_tools.py`, `api/v1/atlas_router.py`, `infrastructure/tabular-sandbox/runner.py`) end-to-end inside the isolated `azark-tabular-sandbox:v1` container (`autogluon.tabular==1.6.3`, `lightgbm==4.7.0`, `catboost==1.2.10`).
- **No parallel orchestration:** Execution remains strictly bounded to `ToolRegistry`, `PolicyGate` (HIGH risk approval), `ResourceGovernor`, and `ControlledMemoryPromoter`—completely decoupled from AirLLM.

## 2. Files Changed
- `infrastructure/tabular-sandbox/runner.py` — Fixed potential train/validation data leakage in the optional TabPFN path by executing `train_test_split` before `pd.get_dummies` and aligning validation columns via `reindex(..., fill_value=0.0)`.
- `backend/azark_backend/azark_ci_push.sh` — Registered `tests/api/test_atlas_router.py` and `tests/core/test_atlas_tabular_integration.py` in `DEFAULT_SUITES`.
- `docs/AZARK_OS_MCP_WIRING_REPORT_M6_2026-11-20.md` — This report.

## 3. Verification & Resource Evidence
- **Live Sandbox Integration (`AZARK_RUN_TABULAR_SANDBOX_INTEGRATION=1`, `exit=0`):** `9 passed in 7.68s` across `test_atlas_tabular_integration.py` (including `test_live_autogluon_sandbox_execution`) and `test_atlas_router.py`.
- **Hardware Isolation (RTX 2050 / 14 GiB RAM):**
  - GPU VRAM before/after: `8 MiB used / 3783 MiB free` (`0%` utilization; zero contention with AirLLM).
  - Host RAM delta: `+244 MiB` (`5605 MiB -> 5849 MiB`).
- **Security & Governance:** Verified `--network none`, `--read-only`, `--cap-drop=ALL`, `--user 1000:1000`, SELinux `:ro,Z`/`:rw,Z` mounts, `PolicyGate` approval event (`security.approval_required`), and TabPFN license/bounds gate.
- **Post-Patch Regression (`exit=0`):** `py_compile` passed on `runner.py`; `8 passed, 1 skipped in 1.71s`.

## 4. Known Gaps & Next Gate (M7)
- `tabpfn` and `xgboost` are not installed in `azark-tabular-sandbox:v1` (TabPFN remains opt-in behind `INSTALL_TABPFN=1` and explicit license acknowledgement).
- **Next Phase (M7):** Production Hardening — run full `azark_ci_push.sh` verification gate, frontend production build check, and final release runbook/evidence.
