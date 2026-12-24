# Best-effort virtual audio for the prove harness on a GitHub-hosted Windows runner.
#
# Windows Server runner images have no sound card, so there is no audio endpoint at all: SAPI
# cannot speak (SPERR_NOT_FOUND) and nothing can be recorded. This script:
#   1. turns the Windows Audio services on;
#   2. installs the Scream virtual sound card (github.com/duncanthrax/scream, a signed driver: its
#      certificate is added to TrustedPublisher first so no dialog is shown, then devcon creates
#      the root device). Scream is a playback device: SAPI speaks into it and the harness records
#      it back through WASAPI loopback (the `soundcard` package) to prove the reply is real audio;
#   3. tries VB-Audio Virtual Cable through Chocolatey. If a "CABLE Output" recording device shows
#      up, the harness can use --audio device; otherwise the workflow uses --audio file.
# Nothing here is fatal. Only for throwaway CI machines: on your own PC install a driver yourself.
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'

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

function Show-AudioEndpoints([string]$when) {
    Write-Host "audio endpoints ($when):"
    $eps = Get-PnpDevice -Class AudioEndpoint -ErrorAction SilentlyContinue
    if ($eps) { $eps | ForEach-Object { Write-Host "  $($_.FriendlyName) [$($_.Status)]" } }
    else { Write-Host '  none' }
}

function Install-Scream {
    $version = '4.0'
    $tmp = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { $env:TEMP }
    $root = Join-Path $tmp 'scream'
    $zip = Join-Path $tmp "Scream$version.zip"
    try {
        Invoke-WebRequest -Uri "https://github.com/duncanthrax/scream/releases/download/$version/Scream$version.zip" -OutFile $zip
        Expand-Archive -Path $zip -DestinationPath $root -Force
    } catch {
        Write-Host "Scream download failed: $($_.Exception.Message)"
        return
    }
    $infs = @(Get-ChildItem -Path $root -Recurse -Filter 'Scream.inf')
    $inf = $infs | Where-Object { $_.FullName -match '\\x64\\' } | Select-Object -First 1
    if (-not $inf) { $inf = $infs | Select-Object -First 1 }
    $devcons = @(Get-ChildItem -Path $root -Recurse -Filter 'devcon*.exe')
    $devcon = $devcons | Where-Object { $_.Name -match 'x64' } | Select-Object -First 1
    if (-not $devcon) { $devcon = $devcons | Select-Object -First 1 }
    if (-not $inf -or -not $devcon) {
        Write-Host "Scream archive layout not recognized (inf: $inf, devcon: $devcon)"
        Get-ChildItem -Path $root -Recurse | ForEach-Object { Write-Host "  $($_.FullName)" }
        return
    }
    # Trust the signer of the driver and of its catalog as a publisher, and its chain's root: a
    # publisher whose chain does not end in a trusted root still gets the "Would you like to
    # install this device software?" prompt, which nobody can answer here (run 51489779291 hung).
    $signed = @(Get-ChildItem -Path $inf.DirectoryName -Include 'Scream.sys', '*.cat' -Recurse)
    foreach ($f in $signed) {
        $sig = Get-AuthenticodeSignature $f.FullName
        Write-Host "signature of $($f.Name): $($sig.Status) $($sig.StatusMessage)"
        $cert = $sig.SignerCertificate
        if (-not $cert) { continue }
        $chain = [System.Security.Cryptography.X509Certificates.X509Chain]::new()
        $null = $chain.Build($cert)
        $root = $chain.ChainElements[$chain.ChainElements.Count - 1].Certificate
        foreach ($pair in @(@('TrustedPublisher', $cert), @('Root', $root))) {
            $store = [System.Security.Cryptography.X509Certificates.X509Store]::new($pair[0], 'LocalMachine')
            $store.Open('ReadWrite')
            $store.Add($pair[1])
            $store.Close()
            Write-Host "trusted in $($pair[0]): $($pair[1].Subject)"
        }
    }
    try { Write-Host "Secure Boot: $(Confirm-SecureBootUEFI -ErrorAction Stop)" } catch { Write-Host "Secure Boot: unknown ($($_.Exception.Message))" }
    # Stage the driver package first: pnputil never prompts, and says why a package is refused.
    & pnputil.exe /add-driver $inf.FullName
    Write-Host "pnputil /add-driver exit code: $LASTEXITCODE"
    Push-Location $inf.DirectoryName
    # devcon can block forever on a driver-install prompt nobody can answer: give it two minutes.
    $p = Start-Process -FilePath $devcon.FullName -ArgumentList @('install', $inf.Name, '*Scream') `
        -WorkingDirectory $inf.DirectoryName -NoNewWindow -PassThru
    if (-not $p.WaitForExit(120000)) {
        Write-Host 'devcon install Scream did not finish in 120 s (likely a driver prompt); giving up on Scream'
        try { $p.Kill($true) } catch { }
        return
    }
    Write-Host "devcon install Scream exit code: $($p.ExitCode)"
    Pop-Location
}

Install-Scream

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
Show-AudioEndpoints 'after install'
exit 0
