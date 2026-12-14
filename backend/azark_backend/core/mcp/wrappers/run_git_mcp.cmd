@echo off
setlocal
rem Windows CMD counterpart for run_git_mcp.sh (git_rw MCP server).
rem Mirrors the .sh wrapper: exec mcp-server-git --repository <workspace>.
rem Fail-Closed: USERPROFILE must be set and the server binary must exist,
rem matching set -u / set -e in the .sh wrapper. No hardcoded user path:
rem binaries resolve via %~dp0 relative to this wrapper, falling back to
rem the per-user install root under %USERPROFILE%.
set "WRAPPER_DIR=%~dp0"
if "%USERPROFILE%"=="" echo ERROR: USERPROFILE is not set; refusing to start git_rw MCP server. 1>&2
if "%USERPROFILE%"=="" exit /b 1
if "%AZARK_WORKSPACE_ROOT%"=="" set "AZARK_WORKSPACE_ROOT=%USERPROFILE%\AZARK-core"
set "MCP_BIN=%WRAPPER_DIR%..\mcp-git\bin\mcp-server-git.exe"
if not exist "%MCP_BIN%" set "MCP_BIN=%USERPROFILE%\.azark\mcp-git\bin\mcp-server-git.exe"
if not exist "%MCP_BIN%" echo ERROR: mcp-server-git binary not found: %MCP_BIN% 1>&2
if not exist "%MCP_BIN%" exit /b 1
"%MCP_BIN%" --repository "%AZARK_WORKSPACE_ROOT%" %*
exit /b %ERRORLEVEL%
