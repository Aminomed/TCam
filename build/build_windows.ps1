$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $PSScriptRoot
Push-Location $RootDir
try {
    $PythonExe = if (Test-Path ".venv\Scripts\python.exe") {
        (Resolve-Path ".venv\Scripts\python.exe").Path
    } else {
        "python"
    }

    Write-Host "Baue TCam Portable (PyInstaller --onedir)..."
    & $PythonExe -m PyInstaller "build\TCam.spec" --noconfirm --clean
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller Build fehlgeschlagen (Exit-Code $LASTEXITCODE)."
    }

    # build/TCam.spec legt die Lizenzdateien (build/collect_licenses.py) neben TCam.exe.
    foreach ($Required in @("LICENSE.txt", "THIRD_PARTY_NOTICES.txt", "licenses\FFmpeg\COPYING.GPLv3.txt")) {
        if (-not (Test-Path (Join-Path $RootDir "dist\TCam\$Required"))) {
            throw "Lizenzdatei fehlt im Paket: dist\TCam\$Required"
        }
    }
    Write-Host "Lizenzhinweise vorhanden (LICENSE.txt, THIRD_PARTY_NOTICES.txt, licenses\)."

    Write-Host "Führe Smoke-Test für TCam.exe aus (Start wie per Doppelklick, ohne Konsole)..."
    $SmokeData = Join-Path $env:TEMP "tcam_build_smoke"
    if (Test-Path $SmokeData) { Remove-Item -Recurse -Force $SmokeData }
    New-Item -ItemType Directory -Force -Path $SmokeData | Out-Null
    try {
        $env:TCAM_DATA_DIR = $SmokeData
        $Proc = Start-Process -FilePath (Join-Path $RootDir "dist\TCam\TCam.exe") -ArgumentList "--smoke-test" -PassThru
        $null = $Proc.Handle
        if (-not $Proc.WaitForExit(90000)) {
            $Proc.Kill()
            throw "TCam.exe --smoke-test hängt (Timeout nach 90 s)."
        }
        $SmokeLog = Join-Path $SmokeData "logs\tcam.log"
        if ($Proc.ExitCode -ne 0) {
            if (Test-Path $SmokeLog) { Get-Content $SmokeLog | Select-Object -Last 30 }
            throw "TCam.exe --smoke-test fehlgeschlagen (Exit-Code $($Proc.ExitCode))."
        }
        if (-not ((Test-Path $SmokeLog) -and (Select-String -Path $SmokeLog -Pattern "Smoke-Test OK" -Quiet))) {
            throw "Smoke-Test-Eintrag fehlt in $SmokeLog."
        }
        Write-Host "Smoke-Test OK."
    }
    finally {
        Remove-Item Env:TCAM_DATA_DIR -ErrorAction SilentlyContinue
        Remove-Item -Recurse -Force $SmokeData -ErrorAction SilentlyContinue
    }

    $ZipPath = Join-Path $RootDir "dist\TCam-Windows-Portable.zip"
    if (Test-Path $ZipPath) {
        Remove-Item $ZipPath -Force
    }

    Compress-Archive -Path (Join-Path $RootDir "dist\TCam") -DestinationPath $ZipPath -CompressionLevel Optimal
    $Hash = (Get-FileHash $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    "$Hash  TCam-Windows-Portable.zip" | Out-File -FilePath "$ZipPath.sha256" -Encoding ascii

    Write-Host "Build abgeschlossen:"
    Write-Host " - Ordner: dist\TCam\TCam.exe"
    Write-Host " - ZIP:    $ZipPath"
    Write-Host " - SHA256: $Hash"
}
finally {
    Pop-Location
}
