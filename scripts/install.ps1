[CmdletBinding()]
param(
    [switch]$SkipFrontend,
    [switch]$WithVoice,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BackendDir = Join-Path $RepoRoot "backend\azark_backend"
$VenvDir = Join-Path $BackendDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$Requirements = Join-Path $BackendDir "requirements.txt"
$EnvExample = Join-Path $RepoRoot ".env.example"
$EnvFile = Join-Path $RepoRoot ".env"

$VersionCheck = "import sys; print('Python %d.%d.%d' % sys.version_info[:3]); raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
$PythonCandidates = @()
if (Get-Command py -ErrorAction SilentlyContinue) {
    $PythonCandidates += [pscustomobject]@{ Command = "py"; PrefixArgs = @("-3") }
}
if (Get-Command python -ErrorAction SilentlyContinue) {
    $PythonCandidates += [pscustomobject]@{ Command = "python"; PrefixArgs = @() }
}

$Python = $null
$PythonArgs = @()
foreach ($Candidate in $PythonCandidates) {
    $CheckArgs = @($Candidate.PrefixArgs) + @("-c", $VersionCheck)
    & $Candidate.Command @CheckArgs
    if ($LASTEXITCODE -eq 0) {
        $Python = $Candidate.Command
        $PythonArgs = @($Candidate.PrefixArgs)
        break
    }
}
if ($null -eq $Python) {
    throw "Python 3.11 or newer is required. Install it and re-run."
}
if (-not (Test-Path $Requirements -PathType Leaf)) {
    throw "Backend dependency file not found: $Requirements"
}
if (-not $SkipFrontend -and -not (Get-Command npm -ErrorAction SilentlyContinue)) {
    throw "npm is required unless -SkipFrontend is specified."
}
$VoiceRequirements = Join-Path $RepoRoot "clients\voice\requirements.txt"
if ($WithVoice -and -not (Test-Path $VoiceRequirements -PathType Leaf)) {
    throw "Voice dependency file not found: $VoiceRequirements"
}

function Invoke-Step {
    param(
        [Parameter(Mandatory = $true)][string]$Executable,
        [Parameter(Mandatory = $false)][string[]]$Arguments = @()
    )
    $DisplayArgs = @($Executable) + @($Arguments)
    Write-Host ("+ " + ($DisplayArgs -join " "))
    if (-not $DryRun) {
        & $Executable @Arguments
        if ($LASTEXITCODE -ne 0) {
            throw "Command failed with exit code $LASTEXITCODE : $Executable"
        }
    }
}

Set-Location $RepoRoot
if (Test-Path $VenvPython -PathType Leaf) {
    & $VenvPython -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
    if ($LASTEXITCODE -ne 0) {
        throw "Existing virtual environment must use Python 3.11 or newer: $VenvPython"
    }
} elseif (Test-Path $VenvDir) {
    throw "Virtual environment exists but has no executable Python: $VenvDir"
} else {
    $CreateVenvArgs = @($PythonArgs) + @("-m", "venv", $VenvDir)
    Invoke-Step -Executable $Python -Arguments $CreateVenvArgs
}

Invoke-Step -Executable $VenvPython -Arguments @("-m", "pip", "install", "--upgrade", "pip")
Invoke-Step -Executable $VenvPython -Arguments @("-m", "pip", "install", "-r", $Requirements)

$EnvExists = Test-Path -LiteralPath $EnvFile
if (-not $EnvExists) {
    try {
        $null = Get-Item -LiteralPath $EnvFile -Force
        $EnvExists = $true
    } catch {
        $EnvExists = $false
    }
}
if (-not $EnvExists) {
    if (Test-Path $EnvExample -PathType Leaf) {
        Write-Host "+ Copy-Item `"$EnvExample`" `"$EnvFile`""
        if (-not $DryRun) {
            Copy-Item -LiteralPath $EnvExample -Destination $EnvFile -NoClobber
        }
    } else {
        Write-Host "No .env.example found; skipping .env creation."
    }
} else {
    Write-Host "Keeping existing .env; it will not be overwritten."
}

if (-not $SkipFrontend) {
    $FrontendDir = Join-Path $RepoRoot "frontend\azark_frontend"
    $PackageLock = Join-Path $FrontendDir "package-lock.json"
    $PackageJson = Join-Path $FrontendDir "package.json"
    if (Test-Path $PackageLock -PathType Leaf) {
        Invoke-Step -Executable "npm" -Arguments @("--prefix", $FrontendDir, "ci")
    } elseif (Test-Path $PackageJson -PathType Leaf) {
        Invoke-Step -Executable "npm" -Arguments @("--prefix", $FrontendDir, "install")
    } else {
        Write-Host "Frontend package manifest not found; skipping frontend dependencies."
    }
}

if ($WithVoice) {
    Invoke-Step -Executable $VenvPython -Arguments @("-m", "pip", "install", "-r", $VoiceRequirements)
}

$AzarkScript = Join-Path $RepoRoot "scripts\azark.ps1"
Invoke-Step -Executable $AzarkScript -Arguments @("doctor", "--no-network")
