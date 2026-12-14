@echo off
setlocal
rem Windows CMD counterpart for run_neo4j_mcp.sh (neo4j_rw MCP server).
rem Mirrors the .sh wrapper: read NEO4J_URI / NEO4J_USER / NEO4J_PASSWORD
rem from backend .env, force loopback bolt port 17687 via the same Python
rem urlsplit transform, export NEO4J_URI / NEO4J_USERNAME / NEO4J_PASSWORD,
rem then exec mcp-neo4j-cypher --transport stdio --schema-sample-size 1000.
rem Fail-Closed matching set -u / set -e in the .sh wrapper: USERPROFILE and
rem the server binary must be present. Deliberate security hardening vs the
rem untracked local .sh original: this tracked wrapper embeds NO default
rem credential; NEO4J_PASSWORD must come from the environment or .env.
set "WRAPPER_DIR=%~dp0"
if "%USERPROFILE%"=="" echo ERROR: USERPROFILE is not set; refusing to start neo4j_rw MCP server. 1>&2
if "%USERPROFILE%"=="" exit /b 1
if "%AZARK_WORKSPACE_ROOT%"=="" set "AZARK_WORKSPACE_ROOT=%USERPROFILE%\AZARK-core"
set "ENV_FILE=%AZARK_WORKSPACE_ROOT%\backend\azark_backend\.env"
set "NEO4J_URI="
set "N_USER="
set "N_PASS="
if exist "%ENV_FILE%" for /f "tokens=1,* delims==" %%A in ('type "%ENV_FILE%"') do if "%%A"=="NEO4J_URI" set "NEO4J_URI=%%B"
if exist "%ENV_FILE%" for /f "tokens=1,* delims==" %%A in ('type "%ENV_FILE%"') do if "%%A"=="NEO4J_USER" set "N_USER=%%B"
if exist "%ENV_FILE%" for /f "tokens=1,* delims==" %%A in ('type "%ENV_FILE%"') do if "%%A"=="NEO4J_PASSWORD" set "N_PASS=%%B"
if "%NEO4J_URI%"=="" set "NEO4J_URI=bolt://127.0.0.1:17687"
where python >nul 2>&1
if errorlevel 1 echo ERROR: python is not on PATH; refusing to start neo4j_rw MCP server. 1>&2
if errorlevel 1 exit /b 1
set "NEO4J_URI_TMP=%NEO4J_URI%"
for /f "delims=" %%I in ('python -c "import os; from urllib.parse import urlsplit, urlunsplit; u=urlsplit(os.environ['NEO4J_URI_TMP']); auth, sep, _ = u.netloc.rpartition('@'); netloc=(auth + sep if sep else '') + '127.0.0.1:17687'; print(urlunsplit((u.scheme, netloc, u.path, u.query, u.fragment)))"') do set "NEO4J_URI=%%I"
if "%N_USER%"=="" set "NEO4J_USERNAME=neo4j"
if not "%N_USER%"=="" set "NEO4J_USERNAME=%N_USER%"
if "%NEO4J_PASSWORD%"=="" set "NEO4J_PASSWORD=%N_PASS%"
if "%NEO4J_PASSWORD%"=="" echo ERROR: NEO4J_PASSWORD is not set in the environment or .env; refusing to start neo4j_rw MCP server. 1>&2
if "%NEO4J_PASSWORD%"=="" exit /b 1
set "MCP_BIN=%WRAPPER_DIR%..\mcp-py\bin\mcp-neo4j-cypher.exe"
if not exist "%MCP_BIN%" set "MCP_BIN=%USERPROFILE%\.azark\mcp-py\bin\mcp-neo4j-cypher.exe"
if not exist "%MCP_BIN%" echo ERROR: mcp-neo4j-cypher binary not found: %MCP_BIN% 1>&2
if not exist "%MCP_BIN%" exit /b 1
"%MCP_BIN%" --transport stdio --schema-sample-size 1000 %*
exit /b %ERRORLEVEL%
