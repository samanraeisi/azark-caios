@echo off
rem AZARK native Windows CMD shim.
rem Locates the repo venv interpreter, puts backend\azark_backend on
rem PYTHONPATH, and forwards every argument (%*) to:
rem   python -m core.cli.azark_ctl
rem The Python exit code is preserved via exit /b %ERRORLEVEL%.
setlocal

for %%I in ("%~dp0..") do set "REPO_ROOT=%%~fI"
set "VENV_PY=%REPO_ROOT%\backend\azark_backend\.venv\Scripts\python.exe"
set "BACKEND_ROOT=%REPO_ROOT%\backend\azark_backend"

if exist "%VENV_PY%" (
    set "PY=%VENV_PY%"
) else (
    set "PY=python"
)

if defined PYTHONPATH (
    set "PYTHONPATH=%BACKEND_ROOT%;%PYTHONPATH%"
) else (
    set "PYTHONPATH=%BACKEND_ROOT%"
)

"%PY%" -m core.cli.azark_ctl %*
exit /b %ERRORLEVEL%
