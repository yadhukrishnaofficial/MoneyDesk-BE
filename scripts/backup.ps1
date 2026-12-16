<#
.SYNOPSIS
  Saves a full copy of the live MoneyDesk database (Neon) to backend/backups/ on this PC.

.DESCRIPTION
  Uses Django's dumpdata, so nothing extra needs installing: only the backend's .venv.
  The connection string is asked for each time (hidden while typing) and is never saved to disk.
  The backup file holds everyone's financial data: keep it private and never commit it (backups/ is git-ignored).

.EXAMPLE
  cd D:\MoneyDesk\backend
  .\scripts\backup.ps1
#>
$ErrorActionPreference = 'Stop'
$backend = Split-Path -Parent $PSScriptRoot
$python = Join-Path $backend '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) { throw "Python virtual environment not found at $python. Set up the backend first (see README)." }

$secure = Read-Host -AsSecureString 'Paste the Neon connection string (input is hidden)'
$url = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
if (-not $url.StartsWith('postgres')) { throw 'That does not look like a PostgreSQL connection string.' }

$folder = Join-Path $backend 'backups'
New-Item -ItemType Directory -Force $folder | Out-Null
$file = Join-Path $folder ("moneydesk-{0}.json" -f (Get-Date -Format 'yyyy-MM-dd-HHmm'))

# Only for this script's process; your .env is untouched.
$env:DATABASE_URL = $url
$env:DB_SSL_REQUIRE = 'true'
$env:DJANGO_DEBUG = 'true'
try {
  Push-Location $backend
  & $python manage.py dumpdata --indent 1 `
    --exclude contenttypes --exclude auth.permission --exclude sessions --exclude admin.logentry `
    --output $file
  if ($LASTEXITCODE -ne 0) { throw 'dumpdata failed; see the error above.' }
} finally {
  Pop-Location
  Remove-Item Env:DATABASE_URL, Env:DB_SSL_REQUIRE, Env:DJANGO_DEBUG -ErrorAction SilentlyContinue
}

$size = '{0:N1} KB' -f ((Get-Item $file).Length / 1KB)
Write-Host "Backup saved: $file ($size)" -ForegroundColor Green
Write-Host 'Keep it private: it contains every user''s data.'
