# Best-effort virtual audio for the prove harness on a GitHub-hosted Windows runner.
#
# Windows Server runner images have no sound card and the Windows Audio service is usually off.
# This turns the audio services on and tries to install VB-Audio Virtual Cable (Chocolatey
# package "vb-cable", which trusts the driver publisher first so no dialog is shown). If a
# "CABLE Output" recording device then shows up, the harness can use --audio device; otherwise
# the workflow falls back to --audio file. Nothing here is fatal.
# Only for throwaway CI machines: on your own PC install VB-Cable yourself if you want it.
$ErrorActionPreference = 'Continue'

if ($env:CI -ne 'true' -and $env:PROVE_ALLOW_DRIVER_INSTALL -ne '1') {
    Write-Host 'refusing: this installs an audio driver and is meant for CI runners only'
    exit 2
}

foreach ($svc in 'AudioEndpointBuilder', 'Audiosrv') {
    try {
        Set-Service -Name $svc -StartupType Automatic -ErrorAction Stop
        Start-Service -Name $svc -ErrorAction Stop
        Write-Host "$svc running"
    } catch {
        Write-Host "could not start ${svc}: $($_.Exception.Message)"
    }
}

if (Get-Command choco -ErrorAction SilentlyContinue) {
    choco install vb-cable -y --no-progress --limit-output
    Write-Host "choco vb-cable exit code: $LASTEXITCODE"
} else {
    Write-Host 'choco not found; skipping VB-Cable'
}

Restart-Service -Name Audiosrv -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 3

$devices = Get-CimInstance Win32_SoundDevice -ErrorAction SilentlyContinue
if ($devices) {
    $devices | ForEach-Object { Write-Host "sound device: $($_.Name) [$($_.Status)]" }
} else {
    Write-Host 'no sound devices reported'
}
exit 0
