@echo off
setlocal
rem Windows CMD counterpart for run_automation_ro_mcp.sh (automation_ro MCP server).
rem Mirrors the .sh wrapper verbatim: read AZARK_AUTOMATION_API_URL /
rem AZARK_AUTOMATION_API_KEY from backend .env into N8N_API_URL / N8N_API_KEY
rem (unset when absent), set MCP_MODE=stdio LOG_LEVEL=error
rem DISABLE_CONSOLE_OUTPUT=true, set the read-only DISABLED_TOOLS and
rem DISABLED_TOOL_OPERATIONS lists below, then exec n8n-mcp.
rem Fail-Closed matching set -u / set -e in the .sh wrapper: USERPROFILE
rem must be set and the n8n-mcp binary must exist.
set "WRAPPER_DIR=%~dp0"
if "%USERPROFILE%"=="" echo ERROR: USERPROFILE is not set; refusing to start automation_ro MCP server. 1>&2
if "%USERPROFILE%"=="" exit /b 1
if "%AZARK_WORKSPACE_ROOT%"=="" set "AZARK_WORKSPACE_ROOT=%USERPROFILE%\AZARK-core"
set "ENV_FILE=%AZARK_WORKSPACE_ROOT%\backend\azark_backend\.env"
set "API_URL="
set "API_KEY="
if exist "%ENV_FILE%" for /f "tokens=1,* delims==" %%A in ('type "%ENV_FILE%"') do if "%%A"=="AZARK_AUTOMATION_API_URL" set "API_URL=%%B"
if exist "%ENV_FILE%" for /f "tokens=1,* delims==" %%A in ('type "%ENV_FILE%"') do if "%%A"=="AZARK_AUTOMATION_API_KEY" set "API_KEY=%%B"
if not "%API_URL%"=="" set "N8N_API_URL=%API_URL%"
if "%API_URL%"=="" set "N8N_API_URL="
if not "%API_KEY%"=="" set "N8N_API_KEY=%API_KEY%"
if "%API_KEY%"=="" set "N8N_API_KEY="
set "MCP_MODE=stdio"
set "LOG_LEVEL=error"
set "DISABLE_CONSOLE_OUTPUT=true"
set "DISABLED_TOOLS=n8n_create_workflow,n8n_update_full_workflow,n8n_update_partial_workflow,n8n_delete_workflow,n8n_autofix_workflow,n8n_deploy_template,n8n_test_workflow,n8n_manage_credentials,n8n_manage_datatable,n8n_manage_agents"
set "DISABLED_TOOL_OPERATIONS=n8n_executions:delete;n8n_evaluations:run,cancel;n8n_manage_folders:create,rename,move,delete;n8n_manage_variables:create,update,delete;n8n_workflow_versions:delete,rollback,prune,expose"
set "MCP_BIN=%WRAPPER_DIR%..\mcp-automation\node_modules\.bin\n8n-mcp.cmd"
if not exist "%MCP_BIN%" set "MCP_BIN=%USERPROFILE%\.azark\mcp-automation\node_modules\.bin\n8n-mcp.cmd"
if not exist "%MCP_BIN%" echo ERROR: n8n-mcp binary not found: %MCP_BIN% 1>&2
if not exist "%MCP_BIN%" exit /b 1
call "%MCP_BIN%" %*
exit /b %ERRORLEVEL%
