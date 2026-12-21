<#
.SYNOPSIS
    Build dist\installer\mailer-Setup.exe with Inno Setup.
#>
param(
    [string]$Version,
    [string]$Python
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    if (-not $Python) {
        $venvPython = Join-Path $root ".venv\Scripts\python.exe"
        if (Test-Path -LiteralPath $venvPython) {
            $Python = $venvPython
        } else {
            $Python = "python"
        }
    }

    if (-not $Version) {
        $env:PYTHONPATH = (Join-Path $root "src")
        $Version = (& $Python -c "from mailer import __version__; print(__version__)").Trim()
        if ($LASTEXITCODE -ne 0 -or -not $Version) {
            throw "Could not read mailer.__version__ with $Python"
        }
    }

    $iscc = $null
    $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($command) { $iscc = $command.Source }
    if (-not $iscc) {
        $candidates = @(
            (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
            (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
            (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
            (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 7\ISCC.exe"),
            (Join-Path $env:ProgramFiles "Inno Setup 7\ISCC.exe")
        )
        foreach ($candidate in $candidates) {
            if ($candidate -and (Test-Path -LiteralPath $candidate)) { $iscc = $candidate; break }
        }
    }
    if (-not $iscc) {
        throw "Inno Setup (ISCC.exe) not found. Install Inno Setup 6 or 7."
    }

    $script = Join-Path $root "installer\mailer.iss"
    if (-not (Test-Path -LiteralPath $script)) { throw "Installer script not found: $script" }

    $exe = Join-Path $root "dist\mailer.exe"
    if (-not (Test-Path -LiteralPath $exe)) { throw "dist\mailer.exe not found; build the exe first" }

    & $iscc "/DAppVersion=$Version" $script
    if ($LASTEXITCODE -ne 0) { throw "ISCC.exe failed with exit code $LASTEXITCODE" }

    $setup = Join-Path $root "dist\installer\mailer-Setup.exe"
    if (-not (Test-Path -LiteralPath $setup)) { throw "Build finished but $setup is missing" }
    $size = (Get-Item -LiteralPath $setup).Length
    Write-Host ("Built {0} ({1:N1} MB)" -f (Resolve-Path $setup), ($size / 1MB))
} finally {
    Pop-Location
}
