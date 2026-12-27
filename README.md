# AZARK

[![CI](https://github.com/samanraeisi/azark-caios/actions/workflows/ci.yml/badge.svg)](https://github.com/samanraeisi/azark-caios/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-20BFA9.svg)](LICENSE)


AZARK is a local-first software project for AI-assisted development and personal knowledge workflows. It combines a Python backend, a browser-based operator console, and an experimental mobile client. The project is under active development; it is not a certified operating system, production-proven autonomous platform, or industrial control product.

## v2.1.0 release boundary

- **Production GA Core (Linux):** the local backend, Next.js BFF/operator console, owner-authenticated API, and documented Linux deployment path (`v2.1.0 - 2026-12-27`). Phase 4A backup/restore and clean-bootstrap reports, Phase 4B Playwright E2E (production build with isolated ephemeral backend), and the Phase 4B live service/database soak (180s, 19 samples, 57 authenticated requests, 0.00% error rate, 0 restarts, 0 FD growth, Postgres active connections stable at 9) all have recorded PASS evidence.
- **Beta (Windows):** cross-platform offline CI and path/ACL hardening are verified; live Windows runtime soak and service behavior remain pending.
- **Experimental / Optional:** Colibri `:8088`, live layered AirLLM 27B execution, full 4B production-checkpoint training, live Wayland desktop-perception sensors, and `haven_mobile/`.

Phase 4 commands, verified evidence, and remaining non-GA/experimental boundaries are recorded in [the topology evidence matrix](docs/status/SYSTEM_TOPOLOGY_EVIDENCE.md). A `SKIPPED` opt-in report is not a live verification result.

## What is included

- **Backend runtime** — API services, local model/provider integrations, memory adapters, and approval-aware tools.
- **Operator console** — a Next.js interface with a server-side backend-for-frontend (BFF). Protected actions require local owner authentication; backend credentials are not intended for browser code.
- **Offline and local integrations** — optional local knowledge and model services. External providers are opt-in and subject to configured policy.
- **Haven mobile prototype** — an experimental client. Model artifacts are not bundled; loading remains disabled unless an artifact is explicitly pinned and its digest is verified.

## Repository layout

| Path | Purpose |
| --- | --- |
| `backend/azark_backend/` | Python API, runtime, security controls, and backend documentation |
| `frontend/azark_frontend/` | Next.js operator console and BFF |
| `haven_mobile/` | React Native prototype |
| `docs/` | Architecture, audit records, and project notes |

## Development setup

Use Python 3.12 or newer, Node.js as specified by the frontend toolchain, and Rust for the native crates. Optional services such as Docker, local model servers, and offline knowledge sources are not required for every development task.

```sh
python3 -m venv backend/azark_backend/.venv
backend/azark_backend/.venv/bin/python -m pip install -r backend/azark_backend/requirements.txt
cd frontend/azark_frontend && npm ci
```

Run the backend from its package directory:

```sh
cd backend/azark_backend
.venv/bin/python -m uvicorn api.server:app --host 127.0.0.1 --port 8000
```

Run the frontend in a separate terminal:

```sh
cd frontend/azark_frontend
npm run dev
```

See the [backend guide](backend/azark_backend/README.md) and [frontend guide](frontend/azark_frontend/README.md) for workspace-specific commands. The root `run_azark.sh` launcher is also available for local environments where its optional dependencies are installed.

## Security and project maturity

AZARK is experimental software. Review the [security policy](SECURITY.md), configure secrets outside source control, and keep protected operations fail-closed. Do not treat generated output or a successful development check as authorization to deploy changes to production or safety-critical systems.

Contributions are welcome under the [contribution guide](CONTRIBUTING.md) and [code of conduct](CODE_OF_CONDUCT.md). The [roadmap](ROADMAP.md) describes intended work; it is not a commitment that listed capabilities are implemented.

## License

AZARK is distributed under the MIT License. See [LICENSE](LICENSE).
