# Make sure an Ollama server answers on 127.0.0.1:11434; start `ollama serve` if not.
# Prints the server log on failure. Used by the Windows workflow before every step that needs Ollama.
param([int]$TimeoutSeconds = 120)
$ErrorActionPreference = 'Continue'
function Test-Ollama { try { Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/version' -TimeoutSec 3 | Out-Null; return $true } catch { return $false } }
if (Test-Ollama) { Write-Host 'Ollama is answering'; exit 0 }
$exe = (Get-Command ollama.exe -ErrorAction SilentlyContinue).Source
if (-not $exe) { $exe = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe' }
Write-Host "starting $exe serve"
$log = Join-Path $env:RUNNER_TEMP 'ollama.log'
$out = Join-Path $env:RUNNER_TEMP 'ollama.out.log'
# cmd /c start keeps the server alive after this step's PowerShell exits.
cmd /c start "ollama" /b "$exe" serve 1>> $out 2>> $log
$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
while ((Get-Date) -lt $deadline) {
  if (Test-Ollama) { Write-Host 'Ollama is answering'; exit 0 }
  Start-Sleep -Seconds 2
}
Write-Host "Ollama did not answer within $TimeoutSeconds s. Processes:"
Get-Process -Name 'ollama*' -ErrorAction SilentlyContinue | Format-Table Id, ProcessName, StartTime
foreach ($f in @($log, $out)) { if (Test-Path $f) { Write-Host "----- $f"; Get-Content $f -Tail 80 } }
exit 3
