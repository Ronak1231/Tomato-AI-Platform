# Lint, type check and test. Use -Integration when PostgreSQL and Redis are running.
param([switch]$Integration)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$backend = Join-Path $root 'backend'

# Returns the python executable inside a virtual environment folder, or $null.
function Find-VenvPython([string]$Venv) {
    foreach ($relative in @('Scripts\python.exe', 'bin/python')) {
        $path = Join-Path $Venv $relative
        if (Test-Path -LiteralPath $path -PathType Leaf) { return $path }
    }
    return $null
}

# Runs an interpreter and returns its path and version, or $null if it does not run.
function Get-PythonInfo([string]$Command, [string[]]$Prefix = @()) {
    $ErrorActionPreference = 'Continue'
    try {
        $code = 'import sys; print(sys.executable); print(''%d.%d.%d'' % sys.version_info[:3])'
        $output = @(& $Command @Prefix -c $code 2>$null)
        if ($LASTEXITCODE -ne 0 -or $output.Count -ne 2) { return $null }
        return [pscustomobject]@{ Path = $output[0]; Version = [version]$output[1] }
    }
    catch { return $null }
}

# Order: the project .venv, then an activated environment, then a system Python.
# A virtual environment that exists but is broken is an error, never skipped.
function Select-Python {
    $minimum = [version]'3.11'
    $projectVenv = Join-Path $root '.venv'
    $venv = $null
    if (Test-Path -LiteralPath $projectVenv) {
        $venv = $projectVenv
        $source = 'project .venv'
    }
    elseif ($env:VIRTUAL_ENV) {
        $venv = $env:VIRTUAL_ENV
        $source = 'activated virtual environment'
    }

    if ($venv) {
        $path = Find-VenvPython $venv
        if (-not $path) { throw "No Python executable in $venv. Recreate the virtual environment." }
        $info = Get-PythonInfo $path
        if (-not $info) { throw "$path does not run. Recreate the virtual environment." }
        if ($info.Version -lt $minimum) {
            throw "$path is Python $($info.Version). Python $minimum or newer is required."
        }
        return $info | Add-Member -NotePropertyName Source -NotePropertyValue $source -PassThru
    }

    $candidates = @(
        @{ Command = 'py'; Prefix = @('-3.11') },
        @{ Command = 'python'; Prefix = @() },
        @{ Command = 'python3'; Prefix = @() },
        @{ Command = 'py'; Prefix = @('-3') }
    )
    foreach ($candidate in $candidates) {
        if (-not (Get-Command $candidate.Command -ErrorAction SilentlyContinue)) { continue }
        $info = Get-PythonInfo $candidate.Command $candidate.Prefix
        if ($info -and $info.Version -ge $minimum) {
            return $info | Add-Member -NotePropertyName Source -NotePropertyValue 'system Python' -PassThru
        }
    }
    throw "No .venv found and no system Python $minimum or newer. Create one: py -3.11 -m venv .venv"
}

# Every package named in pyproject.toml (runtime and dev) must be installed.
# The Python code must not contain double quotes: Windows PowerShell 5.1 strips them.
function Assert-Dependencies {
    $code = @'
import re, sys, tomllib
from importlib.metadata import PackageNotFoundError, version

with open('pyproject.toml', 'rb') as file:
    project = tomllib.load(file)['project']
missing = []
for requirement in project['dependencies'] + project['optional-dependencies']['dev']:
    name = re.match(r'[A-Za-z0-9_.-]+', requirement).group()
    try:
        version(name)
    except PackageNotFoundError:
        missing.append(name)
if missing:
    print('Missing packages: ' + ', '.join(sorted(set(missing))))
    sys.exit(1)
'@
    & $python.Path -c $code
    if ($LASTEXITCODE -ne 0) {
        $install = "& '$($python.Path)' -m pip install -c requirements.lock -e `".[dev]`""
        throw "Dependencies are not ready. From the backend folder run: $install"
    }
}

function Invoke-Step([string[]]$Arguments) {
    Write-Host "> python -m $($Arguments -join ' ')"
    & $python.Path -m @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Step failed with exit code $LASTEXITCODE" }
}

$python = Select-Python
Write-Host "Interpreter: $($python.Path) ($($python.Source))"
Write-Host "Version:     Python $($python.Version)"
if ($env:VIRTUAL_ENV -and $python.Source -eq 'project .venv' -and
    (Join-Path $env:VIRTUAL_ENV '') -ne (Join-Path (Join-Path $root '.venv') '')) {
    Write-Warning "Ignoring the activated environment $env:VIRTUAL_ENV in favour of the project .venv."
}

Push-Location $backend
try {
    Assert-Dependencies
    Invoke-Step @('ruff', 'check', '.')
    Invoke-Step @('ruff', 'format', '--check', '.')
    Invoke-Step @('mypy')
    Invoke-Step @('pytest', '-q')
    if ($Integration) { Invoke-Step @('pytest', '-q', '-m', 'integration') }
    Write-Host 'All checks passed.'
}
finally {
    Pop-Location
}
