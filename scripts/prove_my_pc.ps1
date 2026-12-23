<#
.SYNOPSIS
  Prove voice-agent on YOUR Windows PC with a real local vision model and your real microphone.

.DESCRIPTION
  Makes or refreshes .venv, installs voice-agent[desktop,audio,windows], checks Ollama and lists
  which installed models can see images (from Ollama's /api/show capabilities), then runs

    voice-agent prove --model scripted ...                      (no model; perception and actions)
    voice-agent prove --model ollama:<model> --audio device ...  (your mic for the speech scenarios)

  and zips the evidence into ONE file whose path it prints at the end.

  It never sends anything anywhere. The zip holds screenshots, a screen recording and audio of
  the test windows (Notepad, PowerShell); look through it before you share it.

  While it runs it opens Notepad and a PowerShell window, types, and presses the kill hotkey:
  keep your hands off the keyboard and mouse unless it asks you to speak.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\prove_my_pc.ps1
.EXAMPLE
  .\scripts\prove_my_pc.ps1 -Model qwen3-vl:8b -Speech human -Scenarios all
#>
[CmdletBinding()]
param(
    [string]$Model = '',
    [string]$Scenarios = 'all',
    [ValidateSet('human', 'speakers', 'virtual', 'file')]
    [string]$Speech = '',
    [switch]$SkipScripted,
    [switch]$Yes
)

# Continue, not Stop: Windows PowerShell 5.1 turns any stderr line of a native program into a
# terminating error under Stop. Exit codes are checked explicitly instead.
$ErrorActionPreference = 'Continue'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$Venv = Join-Path $Root '.venv'
$OllamaHelper = Join-Path $Root 'scripts\ollama_models.py'
$AudioHelper = Join-Path $Root 'scripts\detect_audio_path.py'

function Say([string]$Text) { Write-Host ''; Write-Host "== $Text" -ForegroundColor Cyan }
function Ask([string]$Question, [string]$Default) {
    if ($Yes -or -not [Environment]::UserInteractive) { return $Default }
    $a = Read-Host "$Question [$Default]"
    if ([string]::IsNullOrWhiteSpace($a)) { return $Default }
    return $a.Trim()
}

if (-not $IsWindows -and $PSVersionTable.PSEdition -eq 'Core') {
    Write-Host 'This script is for Windows. On a Mac use scripts/prove_my_mac.sh.'
    exit 2
}

# ---------------------------------------------------------------- Python + install
Say "Python environment ($Venv)"
$base = $null
foreach ($spec in @('py -3.12', 'py -3.13', 'py -3.11', 'python')) {
    $parts = $spec -split ' '
    $exe = $parts[0]
    $rest = @($parts | Select-Object -Skip 1)
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    & $exe @rest -c 'import sys; raise SystemExit(sys.version_info < (3, 11))' 2>$null
    if ($LASTEXITCODE -eq 0) { $base = $parts; break }
}
if (-not $base) {
    Write-Host 'Need Python 3.11+ (winget install Python.Python.3.12), then rerun.' -ForegroundColor Red
    exit 3
}
$script:Py = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path $script:Py)) {
    $exe = $base[0]
    $rest = @($base | Select-Object -Skip 1)
    & $exe @rest -m venv $Venv
}
& $script:Py -m pip install -q -U pip
& $script:Py -m pip install -q -e '.[desktop,audio,windows,prove]'
if ($LASTEXITCODE -ne 0) { Write-Host 'pip install failed.' -ForegroundColor Red; exit 3 }
$VA = Join-Path $Venv 'Scripts\voice-agent.exe'
& $VA --version
$help = (& $VA prove --help 2>&1 | Out-String)
if ($LASTEXITCODE -ne 0) {
    Write-Host "This checkout has no 'voice-agent prove' command yet; pull the latest code first." -ForegroundColor Red
    exit 3
}

# ---------------------------------------------------------------- Ollama + model
Say 'Ollama'
& $script:Py $OllamaHelper wait --timeout 3 *> $null
if ($LASTEXITCODE -ne 0) {
    $ollamaExe = (Get-Command ollama -ErrorAction SilentlyContinue).Source
    if (-not $ollamaExe) {
        $guess = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
        if (Test-Path $guess) { $ollamaExe = $guess }
    }
    if (-not $ollamaExe) {
        Write-Host 'Ollama is not installed. Get it from https://ollama.com/download (or: winget install Ollama.Ollama), then rerun.' -ForegroundColor Red
        exit 3
    }
    $app = Join-Path (Split-Path $ollamaExe) 'ollama app.exe'
    if (Test-Path $app) { Write-Host 'Starting the Ollama app...'; Start-Process $app }
    else { Write-Host 'Starting ollama serve...'; Start-Process $ollamaExe -ArgumentList 'serve' -WindowStyle Hidden }
    & $script:Py $OllamaHelper wait --timeout 60
    if ($LASTEXITCODE -ne 0) { Write-Host 'Ollama did not start.' -ForegroundColor Red; exit 3 }
}
Write-Host 'Installed models (vision = can see images, from /api/show capabilities):'
& $script:Py $OllamaHelper list
$best = (& $script:Py $OllamaHelper best | Out-String).Trim()
if (-not $Model) {
    if (-not $best) {
        Write-Host ''
        Write-Host 'None of your installed models can see images.'
        Write-Host "Recommended: qwen3-vl:8b (about 6 GB, voice-agent's default; fits a 16 GB GPU easily)."
        if ((Ask 'Pull qwen3-vl:8b now? (y/n)' 'y') -eq 'y') {
            & $script:Py $OllamaHelper ensure 'qwen3-vl:8b'
            if ($LASTEXITCODE -ne 0) { Write-Host 'Pull failed.' -ForegroundColor Red; exit 3 }
            $best = 'qwen3-vl:8b'
        } else {
            Write-Host 'A vision model is needed for the real-model run.' -ForegroundColor Red
            exit 3
        }
    }
    $Model = Ask 'Model to prove with' $best
}
& $script:Py $OllamaHelper check-vision $Model
if ($LASTEXITCODE -ne 0) { Write-Host "warning: $Model does not report the vision capability; the run will likely fail." -ForegroundColor Yellow }

# ---------------------------------------------------------------- ffmpeg (screen recording)
$recordArg = '--record'
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Host 'ffmpeg not found: no screen recording this time (winget install Gyan.FFmpeg adds it).' -ForegroundColor Yellow
    $recordArg = '--no-record'
}

# ---------------------------------------------------------------- speech
Say 'Speech'
$virtual = (& $script:Py $AudioHelper 2>$null | Out-String).Trim()
if (-not $virtual) { $virtual = 'file' }
Write-Host 'How should the spoken commands reach your microphone in the real-model run?'
Write-Host '  human     you read each phrase aloud when it is shown (best proof of your real mic)'
Write-Host '  speakers  the PC says each phrase through its speakers and your mic picks it up'
if ($virtual -eq 'device') { Write-Host '  virtual   played into VB-Audio Virtual Cable (no room audio)' }
Write-Host '  file      no microphone: the WAV goes straight into speech to text'
if (-not $Speech) { $Speech = Ask 'Choice' 'human' }
$realAudio = if ($Speech -eq 'file') { 'file' } else { 'device' }
$speechArgs = @()
if ($Speech -in @('human', 'speakers')) {
    if ($help -match '--speech') {
        $speechArgs = @('--speech', $Speech)
    } elseif ($virtual -eq 'device') {
        Write-Host 'This harness version cannot use your real mic yet (no --speech option); using the virtual cable instead.'
    } else {
        Write-Host 'This harness version cannot use your real mic yet (no --speech option) and there is no virtual'
        Write-Host 'cable; the real-model run uses the file path instead.'
        $realAudio = 'file'
    }
}
if ($Speech -eq 'virtual' -and $virtual -ne 'device') {
    Write-Host 'No VB-Audio Virtual Cable found; using the file path.'
    $realAudio = 'file'
}
$scriptedAudio = $virtual   # the scripted run never needs you to speak

# ---------------------------------------------------------------- run
$session = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssZ') + '-windows'
$evRoot = Join-Path $Root 'prove-evidence'
$out = Join-Path $evRoot $session
New-Item -ItemType Directory -Force $out | Out-Null
if (-not $env:VA_DEBUG__LOG_LEVEL) { $env:VA_DEBUG__LOG_LEVEL = 'DEBUG' }
if (-not $env:VA_OLLAMA__REQUEST_TIMEOUT_S) { $env:VA_OLLAMA__REQUEST_TIMEOUT_S = '300' }
$env:PYTHONUTF8 = '1'
& $VA doctor --json 2>$null | Out-File -Encoding utf8 (Join-Path $out 'doctor.json')
& $script:Py $OllamaHelper list --json 2>$null | Out-File -Encoding utf8 (Join-Path $out 'ollama-models.json')

Write-Host ''
Write-Host 'Next: the harness takes over Notepad and a PowerShell window. Hands off the keyboard and mouse.'
if ((Ask 'Start? (y/n)' 'y') -ne 'y') { exit 0 }

$sCode = 'not run'
if (-not $SkipScripted) {
    Say "prove --model scripted --audio $scriptedAudio"
    & $VA prove --model scripted --audio $scriptedAudio --scenarios $Scenarios --out $out $recordArg --keep-going
    $sCode = $LASTEXITCODE
}
Say "prove --model ollama:$Model --audio $realAudio $($speechArgs -join ' ')"
if ($Speech -eq 'human') { Write-Host 'Read each phrase aloud when the harness shows it.' }
$env:VA_OLLAMA__VISION_MODEL = $Model
& $VA prove --model "ollama:$Model" --audio $realAudio @speechArgs --scenarios $Scenarios --out $out $recordArg --keep-going
$rCode = $LASTEXITCODE

$resultsPage = Join-Path $out 'RESULTS-windows.md'
& $VA prove --report $out --results $resultsPage 2>$null
if ($LASTEXITCODE -ne 0) { & $script:Py -m voice_agent.prove.results --report $out --results $resultsPage }

$zip = Join-Path $evRoot "$session.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path $out -DestinationPath $zip

Say 'Done'
Write-Host "scripted exit: $sCode   ollama exit: $rCode   (0 = all passed, 1 = some failed, 3 = setup problem)"
Write-Host 'Nothing was sent anywhere. Look through the zip, then send back this one file:'
Write-Host ''
Write-Host "  $zip" -ForegroundColor Green
