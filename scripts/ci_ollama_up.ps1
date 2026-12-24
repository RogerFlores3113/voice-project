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
# Start the server through WMI so it is not part of this step's job object: the Actions runner
# ends every process a step started when the step finishes. A WMI-created process does not inherit
# this environment, so pass the settings on the command line.
$vars = @('OLLAMA_MODELS', 'OLLAMA_HOST', 'OLLAMA_KEEP_ALIVE', 'OLLAMA_NUM_PARALLEL') |
  Where-Object { [Environment]::GetEnvironmentVariable($_) } |
  ForEach-Object { "set `"$_=$([Environment]::GetEnvironmentVariable($_))`"" }
$setPart = if ($vars) { ($vars -join ' && ') + ' && ' } else { '' }
$cmdLine = "cmd.exe /c $setPart`"$exe`" serve 1>>`"$out`" 2>>`"$log`""
Write-Host "command: $cmdLine"
$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmdLine; CurrentDirectory = $env:RUNNER_TEMP }
Write-Host "Win32_Process.Create returned $($r.ReturnValue), pid $($r.ProcessId)"
$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
while ((Get-Date) -lt $deadline) {
  if (Test-Ollama) { Write-Host 'Ollama is answering'; exit 0 }
  Start-Sleep -Seconds 2
}
Write-Host "Ollama did not answer within $TimeoutSeconds s. Processes:"
Get-Process -Name 'ollama*' -ErrorAction SilentlyContinue | Format-Table Id, ProcessName, StartTime
foreach ($f in @($log, $out)) { if (Test-Path $f) { Write-Host "----- $f"; Get-Content $f -Tail 80 } }
exit 3
