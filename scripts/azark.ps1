# AZARK native Windows 11 PowerShell entrypoint.
# Locates the repo venv interpreter, puts backend\azark_backend on
# PYTHONPATH, and forwards every argument to: python -m core.cli.azark_ctl
# Exit code of the Python process is preserved.
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvPython = Join-Path $RepoRoot "backend\azark_backend\.venv\Scripts\python.exe"
$BackendRoot = Join-Path $RepoRoot "backend\azark_backend"

$PythonArgs = @()
if (Test-Path $VenvPython) {
    $Python = $VenvPython
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    $Python = "py"
    $PythonArgs = @("-3")
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $Python = "python"
} else {
    Write-Error "No Python interpreter found. Install Python 3.11+ (https://www.python.org/downloads/windows/) and re-run."
    exit 127
}

if ($env:PYTHONPATH) {
    $env:PYTHONPATH = "$BackendRoot;$env:PYTHONPATH"
} else {
    $env:PYTHONPATH = $BackendRoot
}

& $Python @PythonArgs -m core.cli.azark_ctl @args
$ExitCode = $LASTEXITCODE
if ($null -eq $ExitCode) { $ExitCode = 0 }
exit $ExitCode
