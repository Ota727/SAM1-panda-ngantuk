<#
.SYNOPSIS
    Memasang & menyalakan Panda Ngantuk di background Windows secara otomatis (tanpa jendela hitam).

.DESCRIPTION
    1. Mendaftarkan Windows Scheduled Task "PandaNgantukNotifier" agar pengecek notifikasi
       dan auto-sync SCELE otomatis berjalan setiap kali kamu login ke Windows—walaupun
       browser dan VS Code ditutup.
    2. Secara default juga mendaftarkan "PandaNgantukWeb" agar website selalu siap dibuka
       di http://localhost:8501 (laptop) dan http://<IP-WiFi-Laptop>:8501 (HP di Wi-Fi sama).
    3. Tidak memerlukan hak Administrator.

.EXAMPLE
    .\scripts\pasang_background_windows.ps1
    .\scripts\pasang_background_windows.ps1 -HanyaNotifikasi
#>

param(
    [switch]$HanyaNotifikasi
)

$ErrorActionPreference = "Stop"
$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

# Cari lokasi pythonw.exe (Python tanpa jendela konsol)
$pythonw = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
if (-not $pythonw) {
    $python = (Get-Command python -ErrorAction SilentlyContinue).Source
    if ($python) {
        $kandidat = Join-Path (Split-Path $python -Parent) "pythonw.exe"
        if (Test-Path $kandidat) { $pythonw = $kandidat }
    }
}
if (-not $pythonw) {
    Write-Error "pythonw.exe tidak ditemukan. Pastikan Python sudah terpasang di PATH."
    exit 1
}

$workerScript = Join-Path $ProjectDir "worker_silent.pyw"
$webScript = Join-Path $ProjectDir "web_silent.pyw"
$userId = "$env:USERDOMAIN\$env:USERNAME"

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

$trigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
$principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited

# 1. Pasang Task Notifier Background (selalu aktif meski browser ditutup)
$actionWorker = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$workerScript`"" -WorkingDirectory $ProjectDir
Register-ScheduledTask `
    -TaskName "PandaNgantukNotifier" `
    -Action $actionWorker `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "Pengecek notifikasi deadline & kuis berjalan Panda Ngantuk di latar belakang" `
    -Force | Out-Null

Start-ScheduledTask -TaskName "PandaNgantukNotifier"
Write-Host "[OK] Background Notifier aktif & otomatis jalan saat laptop menyala (Task: PandaNgantukNotifier)."

# 2. Pasang Task Server Website Background (kecuali -HanyaNotifikasi dipilih)
if (-not $HanyaNotifikasi) {
    $actionWeb = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$webScript`"" -WorkingDirectory $ProjectDir
    Register-ScheduledTask `
        -TaskName "PandaNgantukWeb" `
        -Action $actionWeb `
        -Trigger $trigger `
        -Settings $settings `
        -Principal $principal `
        -Description "Server web lokal Streamlit Panda Ngantuk (port 8501)" `
        -Force | Out-Null

    Start-ScheduledTask -TaskName "PandaNgantukWeb"
    Write-Host "[OK] Website background aktif (Task: PandaNgantukWeb)."
    Write-Host "     Buka di Laptop : http://localhost:8501"

    $ipLokal = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixOrigin -ne "WellKnown" } |
        Select-Object -First 1 -ExpandProperty IPAddress)
    if ($ipLokal) {
        Write-Host "     Buka di HP     : http://${ipLokal}:8501  (pastikan HP di Wi-Fi yang sama)"
    }
}

Write-Host ""
Write-Host "Log aktivitas tersimpan di: $ProjectDir\logs\"
Write-Host "Untuk mematikan kapan saja, jalankan: .\scripts\matikan_background_windows.ps1"
