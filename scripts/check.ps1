# Lint, type check and test. Use -Integration when PostgreSQL and Redis are running.
param([switch]$Integration)
$ErrorActionPreference = 'Stop'
$backend = Join-Path (Split-Path $PSScriptRoot -Parent) 'backend'

function Invoke-Step([string[]]$Arguments) {
    Write-Host "> python -m $($Arguments -join ' ')"
    python -m @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Step failed with exit code $LASTEXITCODE" }
}

Push-Location $backend
try {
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
