"""
Konfigurasi global aplikasi Panda Ngantuk.

Mendukung konfigurasi berbasis environment variable maupun Streamlit Cloud Secrets
(`st.secrets`) agar siap dijalankan di laptop lokal, server multi-user, maupun
Streamlit Community Cloud + Neon PostgreSQL:
- DATABASE_URL       : connection string PostgreSQL Neon (opsional; fallback ke SQLite lokal)
- PANDA_SECRET_KEY   : kunci enkripsi 64 karakter hex (32 byte) untuk server/cloud
- PANDA_SERVER_MODE  : set '1' di server/cloud untuk mematikan toast desktop lokal
- PANDA_DB_PATH      : lokasi khusus file database SQLite lokal (opsional)
"""

import os
import sys
from datetime import timedelta, timezone
from pathlib import Path


def baca_konfig(nama: str, default: str = "") -> str:
    """Membaca nilai konfigurasi dari environment variable terlebih dulu, lalu Streamlit Secrets."""
    nilai_env = os.environ.get(nama)
    if nilai_env is not None and nilai_env.strip() != "":
        return nilai_env.strip()

    if "streamlit" in sys.modules:
        try:
            import streamlit as st

            if nama in st.secrets:
                val = st.secrets[nama]
                if val is not None and str(val).strip() != "":
                    return str(val).strip()
        except Exception:
            pass
    return default


def ambil_database_url() -> str:
    """
    Mengembalikan connection string PostgreSQL (mis. Neon) dari DATABASE_URL /
    NEON_DATABASE_URL jika dikonfigurasi; mengembalikan string kosong untuk mode SQLite lokal.
    """
    mentah = baca_konfig("DATABASE_URL") or baca_konfig("NEON_DATABASE_URL")
    if not mentah:
        return ""
    if mentah.startswith("postgres://"):
        mentah = "postgresql://" + mentah[len("postgres://"):]
    if not mentah.startswith("postgresql://"):
        return ""
    return mentah


# Lokasi direktori utama proyek (panda-ngantuk/)
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = Path(os.environ.get("PANDA_DB_PATH", str(BASE_DIR / "pengingat.db")))
SECRET_KEY_PATH = BASE_DIR / ".secret_key"
LOCAL_SESSION_PATH = BASE_DIR / ".local_session"
LOG_DIR = BASE_DIR / "logs"

# Mode server multi-user: jika '1', notifikasi desktop Windows lokal dimatikan
# secara paksa agar notifikasi privat satu user tidak bocor ke layar server/user lain.
SERVER_MODE = baca_konfig("PANDA_SERVER_MODE", "0").lower() in ("1", "true", "yes")

# Zona waktu resmi Indonesia Barat (WIB = UTC+7)
WIB = timezone(timedelta(hours=7))

# Rentang tahun aman untuk mencegah OverflowError saat konversi zona waktu
MIN_VALID_YEAR = 2020
MAX_VALID_YEAR = 2035

# Konfigurasi keamanan domain & batas unduhan kalender SCELE
ALLOWED_SCELE_HOST = "scele.cs.ui.ac.id"
ALLOWED_SCELE_EXPORT_PATH = "/calendar/export_execute.php"
ALLOWED_DISCORD_HOSTS = frozenset({"discord.com", "discordapp.com"})
HTTP_TIMEOUT_SECONDS = 15
MAX_ICS_SIZE_BYTES = 5 * 1024 * 1024  # Maksimal 5 MB
MAX_EVENTS_PER_ICS = 1000             # Batas event per file .ics (anti-DoS)
MAX_REDIRECTS = 3

# Konfigurasi keamanan autentikasi, sesi, & proteksi brute-force
MIN_PASSWORD_LENGTH = 6
MAX_PASSWORD_LENGTH = 64
PBKDF2_ITERATIONS = 120_000
MAX_FAILED_LOGIN_ATTEMPTS = 5
LOGIN_LOCKOUT_MINUTES = 5
SESSION_IDLE_TIMEOUT_MINUTES = 60
PERSISTENT_SESSION_DAYS = 30
SESSION_COOKIE_NAME = "pn_session"

# Batas kewajaran input & retensi data (mencegah bloat database di server)
MAX_REMINDER_RULES_PER_USER = 15
MIN_REMINDER_MINUTES = 1
MAX_REMINDER_MINUTES = 30 * 1440  # Maksimal H-30 hari
MAX_REPEAT_INTERVAL_MINUTES = 1440
MAX_MANUAL_ITEMS_PER_USER = 200
LOG_RETENTION_DAYS = 30
RIWAYAT_RETENTION_DAYS = 60

# Default titik pengingat untuk pengguna baru (dalam satuan menit sebelum tenggat)
DEFAULT_REMINDER_MINUTES = [
    3 * 1440,  # H-3 hari
    2 * 1440,  # H-2 hari
    1 * 1440,  # H-1 hari
    3 * 60,    # H-3 jam
]

# Daftar mata kuliah per program studi (Angkatan 2026 Fasilkom UI)
MATKUL_PER_PRODI: dict[str, list[str]] = {
    "IK": ["DDP 1", "Kalkulus 1", "MD 1", "PSD"],
    "SI": ["DDP 1", "Kalkulus 1", "MD 1", "ManBis", "Kombistek"],
}

# Daftar mata kuliah default untuk program studi Kecerdasan Artifisial (AI)
KELAS_DEFAULT_AI: dict[str, str | None] = {
    "DDP 1": "DDP 1 - G",
    "Kalkulus Multivariat": None,
    "Struktur Linier": None,
    "Logika & Struktur Diskret": None,
    "MPK Agama": None,
}

# Nama tampilan rapi mata kuliah untuk dropdown & kartu jadwal
NAMA_LENGKAP_MATKUL: dict[str, str] = {
    "DDP 1": "DDP 1",
    "Kalkulus 1": "Kalkulus 1",
    "MD 1": "Matematika Diskret 1 (MD 1)",
    "PSD": "Pengantar Sistem Digital (PSD)",
    "ManBis": "Manajemen & Bisnis (ManBis)",
    "Kombistek": "Komunikasi Bisnis & Teknis (Kombistek)",
    "Kalkulus Multivariat": "Kalkulus Multivariat",
    "Struktur Linier": "Struktur Linier",
    "Logika & Struktur Diskret": "Logika & Struktur Diskret",
    "MPK Agama": "MPK Agama",
}

# Pemetaan kode kategori SCELE ke nama mata kuliah pada PDF pembagian kelas.
KATEGORI_SCELE_KE_MATKUL: dict[str, str] = {
    "Kalkulus_1-GSL2027": "Kalkulus 1",
    "MatDis_1-GSL2027": "MD 1",
    "2026-GSL-PSD": "PSD",
    "DDP1-GSL2027": "DDP 1",
}

# Konfigurasi concurrency worker & lease database
DEFAULT_WORKER_POLL_SECONDS = 30
DEFAULT_AUTO_SYNC_MINUTES = 15
MAX_SYNC_WORKERS = 4
WORKER_LEASE_SECONDS = 90
DB_BUSY_TIMEOUT_MS = 5000
DB_WRITE_RETRIES = 4
