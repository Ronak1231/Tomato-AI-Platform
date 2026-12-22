# Creates .env in the project root with random local passwords. Never overwrites.
$ErrorActionPreference = 'Stop'
$target = Join-Path (Split-Path $PSScriptRoot -Parent) '.env'
if (Test-Path $target) {
    Write-Host ".env already exists; leaving it unchanged."
    exit 0
}

function New-Secret {
    $bytes = New-Object byte[] 24
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    -join ($bytes | ForEach-Object { $_.ToString('x2') })
}

$lines = @(
    "TAP_POSTGRES_PASSWORD=$(New-Secret)",
    "TAP_REDIS_PASSWORD=$(New-Secret)"
)
# WriteAllLines writes UTF-8 without a byte order mark, also on Windows PowerShell 5.1.
[System.IO.File]::WriteAllLines($target, [string[]]$lines)
Write-Host "Created .env. It is ignored by Git; do not share it."
