@echo off
setlocal
rem Windows CMD counterpart for run_postgres_mcp.sh (postgres_rw MCP server).
rem Mirrors the .sh wrapper: read backend .env identity, take authoritative
rem credentials from the azark_postgres container via docker inspect, force
rem loopback 127.0.0.1:15432, then exec postgres-mcp with the built URI.
rem Fail-Closed matching the .sh wrapper (set -euo pipefail + explicit check):
rem USERPROFILE, ENV_FILE, PYTHON_BIN and MCP_BIN must all be present, and
rem the container must provide POSTGRES_USER, POSTGRES_DB and
rem POSTGRES_PASSWORD or the embedded Python exits with:
rem   Required PostgreSQL container environment is unavailable
set "WRAPPER_DIR=%~dp0"
if "%USERPROFILE%"=="" echo ERROR: USERPROFILE is not set; refusing to start postgres_rw MCP server. 1>&2
if "%USERPROFILE%"=="" exit /b 1
if "%AZARK_WORKSPACE_ROOT%"=="" set "AZARK_WORKSPACE_ROOT=%USERPROFILE%\AZARK-core"
set "ENV_FILE=%AZARK_WORKSPACE_ROOT%\backend\azark_backend\.env"
if not exist "%ENV_FILE%" echo ERROR: required .env file not found: %ENV_FILE% 1>&2
if not exist "%ENV_FILE%" exit /b 1
set "MCP_BIN=%WRAPPER_DIR%..\mcp-py\bin\postgres-mcp.exe"
if not exist "%MCP_BIN%" set "MCP_BIN=%USERPROFILE%\.azark\mcp-py\bin\postgres-mcp.exe"
set "PYTHON_BIN=%WRAPPER_DIR%..\mcp-py\bin\python.exe"
if not exist "%PYTHON_BIN%" set "PYTHON_BIN=%USERPROFILE%\.azark\mcp-py\bin\python.exe"
if not exist "%PYTHON_BIN%" echo ERROR: python interpreter not found: %PYTHON_BIN% 1>&2
if not exist "%PYTHON_BIN%" exit /b 1
if not exist "%MCP_BIN%" echo ERROR: postgres-mcp binary not found: %MCP_BIN% 1>&2
if not exist "%MCP_BIN%" exit /b 1
set "PY_SCRIPT=%TEMP%\azark_run_postgres_mcp_%RANDOM%.py"
echo import json> "%PY_SCRIPT%"
echo import os>> "%PY_SCRIPT%"
echo import subprocess>> "%PY_SCRIPT%"
echo import sys>> "%PY_SCRIPT%"
echo from pathlib import Path>> "%PY_SCRIPT%"
echo from urllib.parse import quote, unquote, urlsplit>> "%PY_SCRIPT%"
echo env_file, binary = sys.argv[1], sys.argv[2]>> "%PY_SCRIPT%"
echo file_values = {}>> "%PY_SCRIPT%"
echo for line in Path(env_file).read_text().splitlines():>> "%PY_SCRIPT%"
echo     value = line.strip()>> "%PY_SCRIPT%"
echo     if value and not value.startswith("#") and "=" in value:>> "%PY_SCRIPT%"
echo         key, item = value.split("=", 1)>> "%PY_SCRIPT%"
echo         file_values[key.strip()] = item.strip().strip(chr(34)).strip(chr(39))>> "%PY_SCRIPT%"
echo raw = subprocess.check_output(["docker", "inspect", "--format", "{{json .Config.Env}}", "azark_postgres"], stderr=subprocess.DEVNULL, text=True)>> "%PY_SCRIPT%"
echo container_values = dict(item.split("=", 1) for item in json.loads(raw) if "=" in item)>> "%PY_SCRIPT%"
echo user = container_values.get("POSTGRES_USER", "")>> "%PY_SCRIPT%"
echo database = container_values.get("POSTGRES_DB", "")>> "%PY_SCRIPT%"
echo password = container_values.get("POSTGRES_PASSWORD", "")>> "%PY_SCRIPT%"
echo if not all((user, database, password)):>> "%PY_SCRIPT%"
echo     raise SystemExit("Required PostgreSQL container environment is unavailable")>> "%PY_SCRIPT%"
echo configured = file_values.get("POSTGRES_URL") or file_values.get("DATABASE_URL") or "" >> "%PY_SCRIPT%"
echo if configured:>> "%PY_SCRIPT%"
echo     parts = urlsplit(configured)>> "%PY_SCRIPT%"
echo     configured_user = unquote(parts.username or "")>> "%PY_SCRIPT%"
echo     configured_database = unquote(parts.path.lstrip("/"))>> "%PY_SCRIPT%"
echo     if configured_user == user:>> "%PY_SCRIPT%"
echo         user = configured_user>> "%PY_SCRIPT%"
echo     if configured_database == database:>> "%PY_SCRIPT%"
echo         database = configured_database>> "%PY_SCRIPT%"
echo uri = "postgresql://" + quote(user, safe="") + ":" + quote(password, safe="") + "@127.0.0.1:15432/" + quote(database, safe="")>> "%PY_SCRIPT%"
echo os.execv(binary, [binary, uri])>> "%PY_SCRIPT%"
"%PYTHON_BIN%" "%PY_SCRIPT%" "%ENV_FILE%" "%MCP_BIN%"
exit /b %ERRORLEVEL%
