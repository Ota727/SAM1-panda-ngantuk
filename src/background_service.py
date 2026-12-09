"""
Pengendali layanan background notifikasi lokal (khusus Windows, non-server).

Memungkinkan pengguna mengaktifkan, mengecek status, dan mematikan background
notifier (`worker_silent.pyw`) langsung dari tombol di website sehingga notifikasi
Windows Toast tetap muncul walaupun tab browser dan VS Code ditutup.

Keamanan:
- Dinonaktifkan total apabila `SERVER_MODE=1` atau OS bukan Windows (mencegah
  pengguna multi-user memicu/menghentikan proses di server).
- Seluruh panggilan subprocess memakai `shell=False` dan argumen statis yang
  terkunci pada berkas proyek (tidak pernah menyisipkan input pengguna).
"""

import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from src.config import BASE_DIR, LOG_DIR, SERVER_MODE

TASK_NAME_NOTIFIER = "PandaNgantukNotifier"
_WORKER_SCRIPT = BASE_DIR / "worker_silent.pyw"
_PS_PASANG = BASE_DIR / "scripts" / "pasang_background_windows.ps1"
_PS_MATIKAN = BASE_DIR / "scripts" / "matikan_background_windows.ps1"
_PID_FILE = LOG_DIR / "worker.pid"


def background_lokal_didukung() -> bool:
    """True hanya jika dijalankan di Windows lokal (bukan server multi-user)."""
    return sys.platform == "win32" and not SERVER_MODE


def _cari_pythonw() -> Optional[str]:
    """Menemukan `pythonw.exe` (Python tanpa jendela konsol) di lingkungan aktif."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.is_file():
        return str(exe)
    kandidat = exe.with_name("pythonw.exe")
    if kandidat.is_file():
        return str(kandidat)
    if exe.is_file():
        return str(exe)
    return None


def _pid_masih_hidup_windows(pid: int) -> bool:
    """Mengecek apakah PID masih berjalan di Windows secara cepat tanpa memunculkan konsol."""
    if sys.platform != "win32" or pid <= 0:
        return False
    try:
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong(0)
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
            return bool(ok and exit_code.value == STILL_ACTIVE)
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def baca_pid_worker_aktif(pid_file: Path = _PID_FILE) -> Optional[int]:
    """Mengembalikan PID worker mandiri jika berkas PID valid dan prosesnya masih hidup."""
    if not pid_file.is_file():
        return None
    try:
        teks = pid_file.read_text(encoding="utf-8").strip()
        if not teks.isdigit():
            return None
        pid = int(teks)
    except OSError:
        return None

    if _pid_masih_hidup_windows(pid):
        return pid
    return None


def cek_autostart_terpasang() -> bool:
    """Mengecek apakah Windows Scheduled Task `PandaNgantukNotifier` sudah terdaftar."""
    if not background_lokal_didukung():
        return False
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        res = subprocess.run(
            ["schtasks", "/Query", "/TN", TASK_NAME_NOTIFIER],
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
            creationflags=creationflags,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def cek_status_background_lokal(cek_autostart: bool = True) -> dict:
    """
    Mengembalikan status ringkas layanan notifikasi background lokal:
    - didukung            : bool (Windows & bukan SERVER_MODE)
    - proses_aktif        : bool (proses worker_silent.pyw sedang berjalan mandiri)
    - pid                 : Optional[int]
    - autostart_terpasang : bool (Task Scheduler PandaNgantukNotifier aktif)
    """
    if not background_lokal_didukung():
        return {
            "didukung": False,
            "proses_aktif": False,
            "pid": None,
            "autostart_terpasang": False,
        }

    pid = baca_pid_worker_aktif()
    autostart = cek_autostart_terpasang() if cek_autostart else False
    return {
        "didukung": True,
        "proses_aktif": pid is not None,
        "pid": pid,
        "autostart_terpasang": autostart,
    }


def _luncurkan_worker_mandiri() -> tuple[bool, str]:
    """Menjalankan `worker_silent.pyw` secara terpisah di latar belakang tanpa konsol."""
    pid_lama = baca_pid_worker_aktif()
    if pid_lama is not None:
        return True, f"Notifikasi background sudah berjalan (PID {pid_lama})."

    if not _WORKER_SCRIPT.is_file():
        return False, "Berkas worker_silent.pyw tidak ditemukan di folder proyek."

    pythonw = _cari_pythonw()
    if not pythonw:
        return False, "Interpreter Python tidak ditemukan."

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)

    try:
        proc = subprocess.Popen(
            [pythonw, str(_WORKER_SCRIPT)],
            cwd=str(BASE_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            shell=False,
            creationflags=flags,
        )
    except OSError:
        return False, "Gagal memulai proses notifikasi background."

    # Tunggu singkat agar worker.py sempat menulis logs/worker.pid
    for _ in range(10):
        if baca_pid_worker_aktif() is not None:
            break
        time.sleep(0.15)

    pid_baru = baca_pid_worker_aktif() or proc.pid
    return True, f"Notifikasi background berhasil dinyalakan (PID {pid_baru})."


def aktifkan_notifikasi_background(pasang_autostart: bool = True) -> tuple[bool, str]:
    """
    Mengaktifkan notifikasi background mandiri (tanpa perlu membuka website).

    - Jika `pasang_autostart=True`, mencoba mendaftarkan Windows Scheduled Task
      `PandaNgantukNotifier` lewat `pasang_background_windows.ps1 -HanyaNotifikasi`
      (tanpa hak Admin) agar otomatis menyala tiap login Windows.
    - Jika Task Scheduler dibatasi kebijakan PC, otomatis fallback menyalakan proses
      background langsung untuk sesi Windows saat ini.
    """
    if not background_lokal_didukung():
        return (
            False,
            "Mode notifikasi background lokal hanya tersedia di laptop Windows (non-server). "
            "Untuk server/HP, gunakan Discord Webhook pribadi di tab Notifikasi.",
        )

    if pasang_autostart and _PS_PASANG.is_file():
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            res = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(_PS_PASANG),
                    "-HanyaNotifikasi",
                ],
                cwd=str(BASE_DIR),
                capture_output=True,
                text=True,
                timeout=15,
                shell=False,
                creationflags=creationflags,
            )
            if res.returncode == 0:
                # Pastikan proses benar-benar hidup (Task Scheduler butuh ~1 detik)
                for _ in range(10):
                    if baca_pid_worker_aktif() is not None:
                        break
                    time.sleep(0.2)
                if baca_pid_worker_aktif() is None:
                    _luncurkan_worker_mandiri()
                return (
                    True,
                    "Notifikasi background aktif & otomatis menyala setiap laptop dinyalakan. "
                    "Kamu sekarang boleh menutup browser—notifikasi tetap muncul otomatis!",
                )
        except (OSError, subprocess.SubprocessError):
            pass  # Fallback ke peluncuran langsung di bawah

    ok, pesan = _luncurkan_worker_mandiri()
    if ok and pasang_autostart:
        return (
            True,
            f"{pesan} Browser boleh ditutup. "
            "(Catatan: autostart otomatis belum bisa didaftarkan; notifikasi tetap aktif selama laptop menyala.)",
        )
    return ok, pesan


def matikan_notifikasi_background() -> tuple[bool, str]:
    """Menghentikan proses background notifier dan menghapus autostart Windows Task."""
    if not background_lokal_didukung():
        return False, "Layanan background lokal tidak aktif di lingkungan ini."

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    # 1. Hapus Scheduled Task PandaNgantukNotifier jika ada
    try:
        subprocess.run(
            ["schtasks", "/End", "/TN", TASK_NAME_NOTIFIER],
            capture_output=True,
            timeout=5,
            shell=False,
            creationflags=creationflags,
        )
        subprocess.run(
            ["schtasks", "/Delete", "/TN", TASK_NAME_NOTIFIER, "/F"],
            capture_output=True,
            timeout=5,
            shell=False,
            creationflags=creationflags,
        )
    except (OSError, subprocess.SubprocessError):
        pass

    # 2. Hentikan proses worker dari PID file jika masih hidup
    pid = baca_pid_worker_aktif()
    if pid is not None:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/F"],
                capture_output=True,
                timeout=5,
                shell=False,
                creationflags=creationflags,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    try:
        if _PID_FILE.exists():
            _PID_FILE.unlink()
    except OSError:
        pass

    return True, "Notifikasi background mandiri dan autostart Windows telah dimatikan."
