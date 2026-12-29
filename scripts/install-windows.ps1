<#
.SYNOPSIS
  Install Butter into a private virtual environment on Windows.

.DESCRIPTION
  Creates a virtual environment in -InstallDir, installs Butter from a wheel
  file (-WheelPath) or from a source checkout (-SourcePath), creates a small
  butter.cmd launcher, adds the launcher folder to your Windows User PATH
  (unless -NoPath is passed), and verifies `butter --version`.

.PARAMETER InstallDir
  Where to put the virtual environment and launcher. Default:
  %LOCALAPPDATA%\Butter

.PARAMETER WheelPath
  Optional path to a built .whl file (for example dist\butter_agent-0.1.0-...whl).
  If omitted, Butter is installed from -SourcePath.

.PARAMETER SourcePath
  Path to the Butter source checkout. Default: the parent folder of this script.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1 `
    -InstallDir "$env:TEMP\butter-test" -WheelPath dist\butter_agent-0.1.0-py3-none-any.whl
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA "Butter"),
    [string]$WheelPath = "",
    [string]$SourcePath = "",
    [switch]$NoPath
)

$ErrorActionPreference = "Stop"
if ($SourcePath -eq "") {
    $scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
    $SourcePath = Split-Path -Parent $scriptDir
}

function Find-Python {
    foreach ($candidate in @("python", "py")) {
        $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($null -ne $cmd) {
            try {
                $version = & $candidate -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
                if ($LASTEXITCODE -eq 0 -and $version) {
                    $parts = $version.Trim().Split(".")
                    if ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 11) {
                        return $candidate
                    }
                }
            } catch {
                # Try the next candidate.
            }
        }
    }
    throw "Python 3.11 or newer was not found on PATH. Install it from https://www.python.org/downloads/ and run this script again."
}

Write-Host "Butter Windows installer"
$python = Find-Python
Write-Host "Using Python: $python"

if (-not (Test-Path $InstallDir)) {
    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
}
$InstallDir = (Resolve-Path $InstallDir).Path
$venvDir = Join-Path $InstallDir "venv"
$binDir = Join-Path $InstallDir "bin"

if (-not (Test-Path $venvDir)) {
    Write-Host "Creating virtual environment in $venvDir"
    & $python -m venv $venvDir
    if ($LASTEXITCODE -ne 0) { throw "Could not create the virtual environment." }
}

$venvPython = Join-Path $venvDir "Scripts\python.exe"
$venvPip = Join-Path $venvDir "Scripts\pip.exe"
if (-not (Test-Path $venvPython)) {
    throw "Virtual environment is incomplete: $venvPython not found."
}

if ($WheelPath -ne "") {
    if (-not (Test-Path $WheelPath)) {
        throw "Wheel file not found: $WheelPath"
    }
    $resolvedWheel = (Resolve-Path $WheelPath).Path
    Write-Host "Installing wheel: $resolvedWheel"
    & $venvPython -m pip install --upgrade $resolvedWheel
} else {
    if (-not (Test-Path (Join-Path $SourcePath "pyproject.toml"))) {
        throw "Source checkout not found at $SourcePath (pyproject.toml missing)."
    }
    Write-Host "Installing from source: $SourcePath"
    & $venvPython -m pip install --upgrade $SourcePath
}
if ($LASTEXITCODE -ne 0) { throw "pip install failed." }

if (-not (Test-Path $binDir)) {
    New-Item -ItemType Directory -Path $binDir -Force | Out-Null
}
$launcher = Join-Path $binDir "butter.cmd"
$target = Join-Path $venvDir "Scripts\butter.exe"
"@echo off`r`n`"$target`" %*" | Set-Content -Path $launcher -Encoding ASCII

Write-Host ""
Write-Host "Checking installation:"
& $venvPython -m butter --version
if ($LASTEXITCODE -ne 0) { throw "butter --version failed." }

if (-not $NoPath) {
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @()
    if ($userPath) {
        $parts = $userPath -split ";" | Where-Object { $_ -ne "" }
    }
    if ($parts -notcontains $binDir) {
        $newPath = ($parts + $binDir) -join ";"
        [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
        Write-Host "Added $binDir to your Windows User PATH."
    } else {
        Write-Host "$binDir is already in your Windows User PATH."
    }
    if (($env:Path -split ";") -notcontains $binDir) {
        $env:Path = "$env:Path;$binDir"
    }
}

Write-Host ""
Write-Host "Launcher: $launcher"
Write-Host ""
Write-Host "Next steps:"
Write-Host "  1. Open a new terminal (if needed) to use 'butter' from any folder."
Write-Host "  2. Install Ollama from https://ollama.com/download if you do not have it."
Write-Host "  3. Pull a model:  ollama pull qwen2.5-coder:3b"
Write-Host "  4. Open a project folder and run:  butter --model qwen2.5-coder:3b"
