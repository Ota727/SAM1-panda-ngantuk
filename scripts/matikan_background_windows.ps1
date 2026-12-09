<#
.SYNOPSIS
    Menghentikan proses background Panda Ngantuk dan menghapus autostart Windows.
#>

$ErrorActionPreference = "SilentlyContinue"
$ProjectDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$LogDir = Join-Path $ProjectDir "logs"

# 1. Hentikan & hapus Scheduled Tasks
foreach ($taskName in @("PandaNgantukNotifier", "PandaNgantukWeb")) {
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "[OK] Scheduled Task '$taskName' dihapus."
    }
}

# 2. Hentikan proses berdasarkan file PID
foreach ($pidFile in @("worker.pid", "web.pid")) {
    $full = Join-Path $LogDir $pidFile
    if (Test-Path $full) {
        $procId = (Get-Content $full -Raw).Trim()
        if ($procId -match "^\d+$") {
            Stop-Process -Id ([int]$procId) -Force -ErrorAction SilentlyContinue
        }
        Remove-Item $full -Force -ErrorAction SilentlyContinue
    }
}

# 3. Pastikan tidak ada sisa proses worker_silent / streamlit app.py milik proyek ini
Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and (
        $_.CommandLine -like "*worker_silent.pyw*" -or
        $_.CommandLine -like "*panda-ngantuk*app.py*"
    )
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}

Write-Host "[OK] Seluruh layanan background Panda Ngantuk telah dihentikan."
