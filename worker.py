"""
Skrip worker mandiri untuk Panda Ngantuk.

Dapat dijalankan:
- Melalui terminal: `python worker.py`
- Diam-diam tanpa jendela terminal di Windows: `pythonw worker_silent.pyw`
- Otomatis setiap laptop dinyalakan: jalankan `scripts/pasang_background_windows.ps1`

Aman dijalankan menggunakan `pythonw.exe` (di mana sys.stdout/sys.stderr bernilai None)
karena seluruh log ditulis ke `logs/worker.log` secara berotasi (maks. 1 MB x 2 arsip).
"""

import argparse
import logging
import os
import sys
import time
from logging.handlers import RotatingFileHandler

from src.config import DEFAULT_WORKER_POLL_SECONDS, LOG_DIR
from src.database import inisialisasi_db
from src.notifier import jalankan_satu_siklus_worker


def _atur_logging() -> None:
    """Mengatur logging ke file berotasi (dan ke konsol hanya bila stderr tersedia)."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        RotatingFileHandler(
            LOG_DIR / "worker.log",
            maxBytes=1_000_000,
            backupCount=2,
            encoding="utf-8",
        )
    ]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=handlers,
        force=True,
    )


def _tulis_pid() -> None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        (LOG_DIR / "worker.pid").write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def _hapus_pid() -> None:
    try:
        pid_file = LOG_DIR / "worker.pid"
        if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip() == str(os.getpid()):
            pid_file.unlink()
    except OSError:
        pass


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Background worker notifikasi & auto-sync SCELE Panda Ngantuk"
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=DEFAULT_WORKER_POLL_SECONDS,
        help=f"Interval pengecekan dalam detik (default: {DEFAULT_WORKER_POLL_SECONDS})",
    )
    parser.add_argument(
        "--sekali",
        action="store_true",
        help="Jalankan satu siklus pengecekan lalu berhenti (cocok untuk pengujian/Task Scheduler).",
    )
    args = parser.parse_args()

    _atur_logging()
    inisialisasi_db()
    interval = max(5, args.interval)

    if args.sekali:
        hasil = jalankan_satu_siklus_worker()
        logging.info(
            "Siklus selesai: %d akun disinkron, %d notifikasi dikirim.",
            hasil["akun_disinkron"],
            hasil["notifikasi_terkirim"],
        )
        return

    _tulis_pid()
    logging.info(
        "Worker Panda Ngantuk berjalan (PID %d, cek setiap %d detik).",
        os.getpid(),
        interval,
    )
    try:
        while True:
            try:
                hasil = jalankan_satu_siklus_worker()
                if hasil["akun_disinkron"] or hasil["notifikasi_terkirim"]:
                    logging.info(
                        "Update: %d akun disinkron, %d notifikasi dikirim.",
                        hasil["akun_disinkron"],
                        hasil["notifikasi_terkirim"],
                    )
            except Exception as err:
                logging.exception("Terjadi error saat menjalankan siklus worker: %s", err)
            time.sleep(interval)
    except KeyboardInterrupt:
        logging.info("Worker dihentikan oleh pengguna.")
    finally:
        _hapus_pid()


if __name__ == "__main__":
    main()
