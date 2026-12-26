param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$JobsearchArgs
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Error "Python venv not found: $python (create it as described in README.md)"
    exit 2
}

$logDir = Join-Path $root "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir "jobsearch.log"

Set-Location $root
$env:PYTHONIOENCODING = "utf-8"

# Windows PowerShell 5.1 turns native stderr into terminating errors when
# $ErrorActionPreference is Stop, so collect both streams as plain text.
$ErrorActionPreference = "Continue"
$output = & $python -m jobsearch run @JobsearchArgs 2>&1
$code = $LASTEXITCODE
$text = ($output | ForEach-Object {
    if ($_ -is [System.Management.Automation.ErrorRecord]) { $_.ToString() } else { [string]$_ }
}) -join [Environment]::NewLine
if ($text) {
    [System.IO.File]::AppendAllText($log, $text + [Environment]::NewLine, [System.Text.Encoding]::UTF8)
}
exit $code
