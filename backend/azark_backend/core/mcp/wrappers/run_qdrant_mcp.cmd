@echo off
setlocal
rem Windows CMD counterpart for run_qdrant_mcp.sh (qdrant_rw MCP server).
rem Mirrors the .sh wrapper exactly:
rem   FASTEMBED_CACHE_PATH defaults to <user>\.azark\cache\fastembed
rem   QDRANT_URL is forced to http://127.0.0.1:16333
rem   COLLECTION_NAME defaults to azark_mcp_memory
rem Fail-Closed: USERPROFILE must be set and the server binary must exist,
rem matching set -u / set -e in the .sh wrapper.
set "WRAPPER_DIR=%~dp0"
if "%USERPROFILE%"=="" echo ERROR: USERPROFILE is not set; refusing to start qdrant_rw MCP server. 1>&2
if "%USERPROFILE%"=="" exit /b 1
if "%FASTEMBED_CACHE_PATH%"=="" set "FASTEMBED_CACHE_PATH=%USERPROFILE%\.azark\cache\fastembed"
set "QDRANT_URL=http://127.0.0.1:16333"
if "%COLLECTION_NAME%"=="" set "COLLECTION_NAME=azark_mcp_memory"
set "MCP_BIN=%WRAPPER_DIR%..\mcp-qdrant\bin\mcp-server-qdrant.exe"
if not exist "%MCP_BIN%" set "MCP_BIN=%USERPROFILE%\.azark\mcp-qdrant\bin\mcp-server-qdrant.exe"
if not exist "%MCP_BIN%" echo ERROR: mcp-server-qdrant binary not found: %MCP_BIN% 1>&2
if not exist "%MCP_BIN%" exit /b 1
"%MCP_BIN%" %*
exit /b %ERRORLEVEL%
