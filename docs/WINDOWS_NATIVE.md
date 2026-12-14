# Windows 11 Native Setup & CLI Guide

AZARK-core runs natively on Windows 11 (PowerShell/CMD) and Linux/macOS
(POSIX shell) from the same `core.cli.azark_ctl` entrypoint. No hardcoded
user paths, no bash-only dependencies in the Python layer.

## Prerequisites

- **Python 3.11+** — <https://www.python.org/downloads/windows/> (tick
  “Add python.exe to PATH”, or use the `py` launcher: `py -3 --version`)
- **Git for Windows** — <https://git-scm.com/download/win>
- **Node.js 20+ LTS** — <https://nodejs.org/> (needed by some MCP servers)
- **Docker Desktop** (with WSL 2 backend) and/or **Ollama for Windows** —
  <https://www.docker.com/products/docker-desktop/>,
  <https://ollama.com/download/windows> — only for the services you enable;
  the CLI itself (`paths`/`status`/`doctor`) is read-only and offline-safe.

Clone into a short path without spaces (avoids quoting surprises in legacy
MCP stdio servers), e.g. `C:\src\AZARK-core`, then create the backend venv:

```powershell
cd C:\src\AZARK-core\backend\azark_backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

If PowerShell blocks scripts, allow the current user once:
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

## CLI entrypoints

| Platform | Command |
|---|---|
| PowerShell 7 / 5.1 | `.\scripts\azark.ps1 <command>` |
| CMD | `scripts\azark.cmd <command>` |
| PowerShell, no venv | falls back to `py -3`, then `python` |
| Linux/macOS | `./scripts/azark.sh <command>` (venv `bin/python`, fallback `python3`) |

All wrappers locate the repo root from their own location, set
`PYTHONPATH` to `backend\azark_backend`, prefer
`.venv\Scripts\python.exe` (Windows) / `.venv/bin/python` (POSIX), forward
every argument, and preserve the exit code. Equivalent direct invocation:

```powershell
$env:PYTHONPATH = "C:\src\AZARK-core\backend\azark_backend"
python -m core.cli.azark_ctl paths --json
```

## Commands

```powershell
.\scripts\azark.ps1 paths            # resolved repo/data/venv/MCP/env paths
.\scripts\azark.ps1 paths --json
.\scripts\azark.ps1 status           # OS/Python/venv, data dir, lock, ports 8000/11434/18000/5432/6333/7687
.\scripts\azark.ps1 status --no-network --json
.\scripts\azark.ps1 doctor           # full diagnostics (exit code mirrors PASS/WARN/FAIL)
.\scripts\azark.ps1 doctor --no-network
.\scripts\azark.cmd status --json    # same CLI via CMD shim
```

`doctor` exits `0` on PASS/WARN and `1` on FAIL; exit `2` means the
diagnostics module (`core.cli.doctor`) is not present yet.
`status`/`paths` are strictly read-only and never start/stop daemons.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `PYTHONPATH` | set by wrappers | must include `backend\azark_backend` for `core.cli.*` imports |
| `AZARK_DATA_DIR` | `%LOCALAPPDATA%\azark-core` (Windows), `$XDG_DATA_HOME/azark-core` or `~/.local/share/azark-core` (Linux), `~/Library/Application Support/azark-core` (macOS) | writable per-user data/logs |
| `AZARK_API_KEY` | — (backend `.env`) | Operator API credential for voice/API clients; never hardcode in scripts |
| `AZARK_WORKSPACE_ROOT` | repo root | `${AZARK_WORKSPACE_ROOT}` placeholder in `mcp_servers.json` |
| `AZARK_MCP_WRAPPER_ROOT`, `AZARK_MCP_NODE_ROOT` | unset | resolved by MCP config expansion; unset servers fail closed (disabled) |

Backend secrets live in `backend\azark_backend\.env` (copy from
`.env.example`); the CLI never prints secret values.

## POSIX → Windows MCP notes

- **Layout:** POSIX venvs use `.venv/bin/python`; Windows uses
  `.venv\Scripts\python.exe` — `core.cli.platform_utils.resolve_venv_python`
  and the wrappers handle both. Never commit `.venv`.
- **Executable resolution:** stdio MCP `command` entries that are bare names
  (`node`, `python`, `cmd`) resolve through `PATH`/`PATHEXT`, so `node.exe`
  and npm's `*.cmd` shims work; prefer explicit paths inside the repo
  (`${AZARK_WORKSPACE_ROOT}/backend/azark_backend/.venv/Scripts/python.exe`)
  for Python servers.
- **npm `.cmd` shims:** servers launched via `npx` need the `.cmd` shim on
  Windows — invoke through `cmd /c npx ...` in `mcp_servers.json` if a
  server spawns it directly, otherwise spawning fails with `EINVAL`.
- **Paths & placeholders:** keep `${AZARK_WORKSPACE_ROOT}` /
  `${AZARK_MCP_WRAPPER_ROOT}` placeholders in `mcp_servers.json`; the loader
  expands them per-OS. Avoid POSIX-only absolute paths and `/bin/sh` shebangs
  in server commands.
- **Line endings:** keep `.ps1`/`.cmd`/`.py` scripts LF or CRLF both work
  in PowerShell/CMD/Python; `.sh` wrappers must stay LF + executable
  (`git update-index --chmod=+x scripts/azark.sh` if needed).
- **Long paths / spaces:** keep the checkout path short and space-free;
  some Node MCP servers truncate long Windows paths.
- **File locks:** `core.cli.platform_utils.FileLock` uses
  `msvcrt.locking` on Windows and `fcntl.flock` on POSIX (non-blocking,
  `LockBusyError`); lock files live under the data dir, never in the repo.
