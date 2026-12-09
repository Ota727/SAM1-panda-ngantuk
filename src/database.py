"""
Lapisan penyimpanan dual-backend (Neon PostgreSQL + fallback SQLite WAL)
berkeandalan tinggi untuk Panda Ngantuk.

Peningkatan keandalan & konkurensi multi-user:
1. Mode Cloud (**Neon PostgreSQL**): aktif otomatis apabila `DATABASE_URL`
   (atau `NEON_DATABASE_URL`) disetel di environment variable / Streamlit Secrets.
   Menggunakan SSL wajib (`sslmode=require`), transaksi eksplisit, serta
   `pg_advisory_xact_lock` untuk klaim notifikasi & distributed worker lease atomik.
2. Mode Lokal (**SQLite WAL**): aktif otomatis ketika `DATABASE_URL` kosong atau
   saat pengujian memakai `db_path` terisolasi. `PRAGMA journal_mode=WAL` disetel
   sekali saat `inisialisasi_db()`, transaksi tulis memakai `BEGIN IMMEDIATE` +
   *exponential backoff* untuk mencegah `SQLITE_BUSY`.
3. Klaim notifikasi atomik (`klaim_notifikasi_atomik`) + distributed worker lease
   (`peroleh_lease_worker`) agar mustahil mengirim notifikasi ganda meski banyak
   proses worker berjalan bersamaan.
4. Proteksi anti-enumeration saat daftar/login, verifikasi constant-time dummy,
   perbaikan reset counter lockout, rotasi `session_version`, Recovery Code,
   serta pembersihan retensi otomatis (`bersihkan_data_kedaluwarsa`).
"""

import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from src.config import (
    DB_BUSY_TIMEOUT_MS,
    DB_PATH,
    DB_WRITE_RETRIES,
    DEFAULT_REMINDER_MINUTES,
    LOG_RETENTION_DAYS,
    LOGIN_LOCKOUT_MINUTES,
    MAX_FAILED_LOGIN_ATTEMPTS,
    MAX_MANUAL_ITEMS_PER_USER,
    MAX_REMINDER_MINUTES,
    MAX_REMINDER_RULES_PER_USER,
    MIN_REMINDER_MINUTES,
    PERSISTENT_SESSION_DAYS,
    RIWAYAT_RETENTION_DAYS,
    SECRET_KEY_PATH,
    SERVER_MODE,
    ambil_database_url,
)
from src.models import JadwalItem, PengaturanNotifikasi, parse_iso_utc
from src.security import (
    buat_recovery_code,
    dekripsi_rahasia,
    enkripsi_rahasia,
    fingerprint_url,
    hash_password,
    jalankan_verifikasi_dummy,
    normalisasi_recovery_code,
    sanitasi_teks,
    validasi_panjang_input_rahasia,
    verifikasi_password,
)


class DBIntegrityError(Exception):
    """Error pelanggaran constraint unik/foreign key lintas-backend (SQLite & PostgreSQL)."""


def pakai_postgres(db_path: Path = DB_PATH) -> bool:
    """
    Mengembalikan True jika aplikasi harus memakai Neon PostgreSQL (`DATABASE_URL`
    dikonfigurasi dan pemanggil tidak meminta file SQLite terisolasi untuk unit test).
    """
    return bool(ambil_database_url()) and db_path == DB_PATH


def label_backend_db(db_path: Path = DB_PATH) -> str:
    """Mengembalikan label singkat backend penyimpanan aktif untuk header aplikasi."""
    return "Neon PostgreSQL" if pakai_postgres(db_path) else "SQLite"


def _terjemahkan_sql_postgres(sql: str) -> str:
    """
    Menerjemahkan placeholder gaya qmark (`?`) ke pyformat (`%s`) untuk driver
    PostgreSQL sambil menjaga literal string `'...'` dan meng-escape `%` literal.
    """
    hasil: list[str] = []
    in_quote = False
    i = 0
    panjang = len(sql)
    while i < panjang:
        ch = sql[i]
        if in_quote:
            if ch == "'":
                hasil.append("'")
                if i + 1 < panjang and sql[i + 1] == "'":
                    hasil.append("'")
                    i += 2
                    continue
                in_quote = False
            elif ch == "%":
                hasil.append("%%")
            else:
                hasil.append(ch)
        else:
            if ch == "'":
                in_quote = True
                hasil.append("'")
            elif ch == "?":
                hasil.append("%s")
            elif ch == "%":
                hasil.append("%%")
            else:
                hasil.append(ch)
        i += 1
    return "".join(hasil)


class _KoneksiPostgres:
    """Pembungkus koneksi PostgreSQL agar seragam dengan antarmuka koneksi SQLite internal."""

    is_postgres = True

    def __init__(self, raw_conn: Any, integrity_exc: type[BaseException]) -> None:
        self._raw = raw_conn
        self._integrity_exc = integrity_exc
        self._cursors: list[Any] = []

    def execute(self, sql: str, params: Any = None) -> Any:
        sql_pg = _terjemahkan_sql_postgres(sql)
        cur = self._raw.cursor()
        self._cursors.append(cur)
        try:
            if params is None:
                cur.execute(sql_pg)
            else:
                cur.execute(sql_pg, params)
            return cur
        except self._integrity_exc as err:
            raise DBIntegrityError(str(err)) from err

    def executemany(self, sql: str, seq_of_params: Any) -> Any:
        sql_pg = _terjemahkan_sql_postgres(sql)
        cur = self._raw.cursor()
        self._cursors.append(cur)
        try:
            cur.executemany(sql_pg, seq_of_params)
            return cur
        except self._integrity_exc as err:
            raise DBIntegrityError(str(err)) from err

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        for cur in self._cursors:
            try:
                cur.close()
            except Exception:
                pass
        self._cursors.clear()
        self._raw.close()


def _buka_koneksi_postgres(dsn: str) -> _KoneksiPostgres:
    """Membuka koneksi ke Neon PostgreSQL (`psycopg` v3 utama, fallback `psycopg2`) dengan retry cold-start."""
    dsn_lower = dsn.lower()
    extra_kw: dict[str, Any] = {}
    if "sslmode=" not in dsn_lower and "localhost" not in dsn_lower and "127.0.0.1" not in dsn_lower:
        extra_kw["sslmode"] = "require"

    try:
        import psycopg
        from psycopg.rows import dict_row

        for percobaan in range(DB_WRITE_RETRIES):
            try:
                raw = psycopg.connect(
                    dsn,
                    row_factory=dict_row,
                    connect_timeout=10,
                    autocommit=False,
                    **extra_kw,
                )
                return _KoneksiPostgres(raw, psycopg.IntegrityError)
            except psycopg.OperationalError:
                if percobaan < DB_WRITE_RETRIES - 1:
                    time.sleep(0.15 * (2 ** percobaan))
                    continue
                raise
    except ImportError:
        pass

    try:
        import psycopg2
        from psycopg2.extras import RealDictCursor

        for percobaan in range(DB_WRITE_RETRIES):
            try:
                raw = psycopg2.connect(
                    dsn,
                    cursor_factory=RealDictCursor,
                    connect_timeout=10,
                    **extra_kw,
                )
                return _KoneksiPostgres(raw, psycopg2.IntegrityError)
            except psycopg2.OperationalError:
                if percobaan < DB_WRITE_RETRIES - 1:
                    time.sleep(0.15 * (2 ** percobaan))
                    continue
                raise
    except ImportError as err:
        raise RuntimeError(
            "DATABASE_URL PostgreSQL terdeteksi, tetapi driver 'psycopg[binary]' belum terpasang. "
            "Jalankan: pip install -r requirements.txt"
        ) from err

    raise RuntimeError("Gagal membuka koneksi ke PostgreSQL.")


def _buka_koneksi_mentah(db_path: Path) -> sqlite3.Connection:
    """Membuka koneksi SQLite dengan isolation_level=None untuk kontrol transaksi penuh."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        db_path,
        timeout=DB_BUSY_TIMEOUT_MS / 1000.0,
        isolation_level=None,
    )
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={DB_BUSY_TIMEOUT_MS};")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def koneksi_db(db_path: Path = DB_PATH, write: bool = False) -> Iterator[Any]:
    """
    Context manager koneksi database tahan konkurensi (Neon PostgreSQL / SQLite):
    - Jika `DATABASE_URL` aktif (dan `db_path` default), membuka koneksi PostgreSQL
      dengan transaksi eksplisit (COMMIT/ROLLBACK) dan penutupan aman.
    - Jika mode lokal / uji terisolasi, membuka SQLite dengan `BEGIN IMMEDIATE`
      + retry backoff singkat.
    """
    if pakai_postgres(db_path):
        pg_conn = _buka_koneksi_postgres(ambil_database_url())
        try:
            yield pg_conn
            if write:
                pg_conn.commit()
            else:
                pg_conn.rollback()
        except Exception:
            try:
                pg_conn.rollback()
            except Exception:
                pass
            raise
        finally:
            pg_conn.close()
        return

    conn = _buka_koneksi_mentah(db_path)
    dalam_transaksi = False
    try:
        if write:
            for percobaan in range(DB_WRITE_RETRIES):
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    dalam_transaksi = True
                    break
                except sqlite3.OperationalError as err:
                    pesan = str(err).lower()
                    if ("locked" in pesan or "busy" in pesan) and percobaan < DB_WRITE_RETRIES - 1:
                        time.sleep(0.05 * (2 ** percobaan))
                        continue
                    raise
        yield conn
        if dalam_transaksi:
            conn.execute("COMMIT")
            dalam_transaksi = False
    except Exception:
        if dalam_transaksi:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise
    finally:
        conn.close()


def _pastikan_kolom_ada(
    conn: Any,
    nama_tabel: str,
    nama_kolom: str,
    definisi_sql: str,
) -> None:
    """Menambahkan kolom baru secara aman apabila database berasal dari versi sebelumnya."""
    if getattr(conn, "is_postgres", False):
        conn.execute(f"ALTER TABLE {nama_tabel} ADD COLUMN IF NOT EXISTS {nama_kolom} {definisi_sql}")
        return
    kolom_ada = {
        row["name"]
        for row in conn.execute(f"PRAGMA table_info({nama_tabel})").fetchall()
    }
    if nama_kolom not in kolom_ada:
        conn.execute(f"ALTER TABLE {nama_tabel} ADD COLUMN {nama_kolom} {definisi_sql}")


def _migrasi_tabel_lama_jika_perlu(conn: sqlite3.Connection) -> None:
    """Mengamankan tabel `jadwal` prototipe lama tanpa crash bila dipanggil bersamaan."""
    ada_jadwal = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='jadwal'"
    ).fetchone()
    if ada_jadwal:
        kolom = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(jadwal)").fetchall()
        }
        if "jadwal_id" not in kolom or "waktu_selesai" not in kolom:
            stempel = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
            suffix = secrets.token_hex(3)
            conn.execute(f"ALTER TABLE jadwal RENAME TO jadwal_legacy_{stempel}_{suffix}")


def inisialisasi_db(db_path: Path = DB_PATH) -> None:
    """
    Menginisialisasi seluruh tabel, migrasi kolom aman, serta indeks kueri
    pada Neon PostgreSQL maupun SQLite (termasuk WAL mode di SQLite).
    """
    is_pg = pakai_postgres(db_path)
    pk_auto = "SERIAL PRIMARY KEY" if is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"

    if not is_pg:
        # Set WAL mode di luar transaksi (hanya sekali saat inisialisasi SQLite!)
        conn_wal = _buka_koneksi_mentah(db_path)
        try:
            conn_wal.execute("PRAGMA journal_mode=WAL;")
            conn_wal.execute("PRAGMA synchronous=NORMAL;")
        finally:
            conn_wal.close()

    with koneksi_db(db_path, write=True) as conn:
        if not is_pg:
            _migrasi_tabel_lama_jika_perlu(conn)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS akun_mahasiswa (
                npm TEXT PRIMARY KEY,
                password_salt TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                recovery_salt TEXT,
                recovery_hash TEXT,
                prodi TEXT NOT NULL,
                kelas_json TEXT NOT NULL,
                url_terenkripsi TEXT,
                url_fingerprint TEXT UNIQUE,
                discord_webhook_terenkripsi TEXT,
                terverifikasi_scele INTEGER NOT NULL DEFAULT 0,
                session_version INTEGER NOT NULL DEFAULT 1,
                terakhir_sync TEXT,
                status_sync TEXT,
                dibuat_pada TEXT NOT NULL
            )
        """)

        # Migrasi kolom aman apabila DB dibuat dengan versi sebelumnya
        _pastikan_kolom_ada(conn, "akun_mahasiswa", "recovery_salt", "TEXT")
        _pastikan_kolom_ada(conn, "akun_mahasiswa", "recovery_hash", "TEXT")
        _pastikan_kolom_ada(conn, "akun_mahasiswa", "discord_webhook_terenkripsi", "TEXT")
        _pastikan_kolom_ada(conn, "akun_mahasiswa", "terverifikasi_scele", "INTEGER NOT NULL DEFAULT 0")
        _pastikan_kolom_ada(conn, "akun_mahasiswa", "session_version", "INTEGER NOT NULL DEFAULT 1")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS percobaan_login (
                npm TEXT PRIMARY KEY,
                jumlah_gagal INTEGER NOT NULL DEFAULT 0,
                terkunci_sampai TEXT,
                terakhir_coba TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS jadwal (
                npm TEXT NOT NULL,
                jadwal_id TEXT NOT NULL,
                jenis TEXT NOT NULL,
                nama TEXT NOT NULL,
                kategori TEXT NOT NULL,
                waktu_mulai TEXT,
                waktu_selesai TEXT NOT NULL,
                selesai INTEGER NOT NULL DEFAULT 0,
                sumber TEXT NOT NULL DEFAULT 'scele',
                diperbarui_pada TEXT NOT NULL,
                PRIMARY KEY (npm, jadwal_id),
                FOREIGN KEY (npm) REFERENCES akun_mahasiswa(npm) ON DELETE CASCADE
            )
        """)

        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS aturan_pengingat (
                id {pk_auto},
                npm TEXT NOT NULL,
                menit_sebelum INTEGER NOT NULL,
                UNIQUE (npm, menit_sebelum),
                FOREIGN KEY (npm) REFERENCES akun_mahasiswa(npm) ON DELETE CASCADE
            )
        """)

        default_desktop = 0 if SERVER_MODE else 1
        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS pengaturan_notifikasi (
                npm TEXT PRIMARY KEY,
                aktif INTEGER NOT NULL DEFAULT 1,
                ulang_deadline_menit INTEGER NOT NULL DEFAULT 0,
                batas_ulang_jam INTEGER NOT NULL DEFAULT 24,
                notif_kuis_berjalan INTEGER NOT NULL DEFAULT 1,
                ulang_kuis_menit INTEGER NOT NULL DEFAULT 15,
                notif_sebelum_kuis_menit INTEGER NOT NULL DEFAULT 15,
                auto_sync_menit INTEGER NOT NULL DEFAULT 15,
                notif_jadwal_baru INTEGER NOT NULL DEFAULT 1,
                quiet_hours_aktif INTEGER NOT NULL DEFAULT 0,
                quiet_start_jam INTEGER NOT NULL DEFAULT 23,
                quiet_end_jam INTEGER NOT NULL DEFAULT 6,
                kuis_tembus_quiet INTEGER NOT NULL DEFAULT 1,
                notif_discord_aktif INTEGER NOT NULL DEFAULT 1,
                notif_desktop_lokal INTEGER NOT NULL DEFAULT {default_desktop},
                FOREIGN KEY (npm) REFERENCES akun_mahasiswa(npm) ON DELETE CASCADE
            )
        """)

        _pastikan_kolom_ada(conn, "pengaturan_notifikasi", "quiet_hours_aktif", "INTEGER NOT NULL DEFAULT 0")
        _pastikan_kolom_ada(conn, "pengaturan_notifikasi", "quiet_start_jam", "INTEGER NOT NULL DEFAULT 23")
        _pastikan_kolom_ada(conn, "pengaturan_notifikasi", "quiet_end_jam", "INTEGER NOT NULL DEFAULT 6")
        _pastikan_kolom_ada(conn, "pengaturan_notifikasi", "kuis_tembus_quiet", "INTEGER NOT NULL DEFAULT 1")
        _pastikan_kolom_ada(conn, "pengaturan_notifikasi", "notif_discord_aktif", "INTEGER NOT NULL DEFAULT 1")
        _pastikan_kolom_ada(
            conn,
            "pengaturan_notifikasi",
            "notif_desktop_lokal",
            f"INTEGER NOT NULL DEFAULT {default_desktop}",
        )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS riwayat_notifikasi (
                npm TEXT NOT NULL,
                jadwal_id TEXT NOT NULL,
                kunci_notif TEXT NOT NULL,
                waktu_kirim TEXT NOT NULL,
                PRIMARY KEY (npm, jadwal_id, kunci_notif),
                FOREIGN KEY (npm) REFERENCES akun_mahasiswa(npm) ON DELETE CASCADE
            )
        """)

        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS log_notifikasi_ui (
                id {pk_auto},
                npm TEXT NOT NULL,
                tipe TEXT NOT NULL,
                judul TEXT NOT NULL,
                pesan TEXT NOT NULL,
                dibaca INTEGER NOT NULL DEFAULT 0,
                waktu_dibuat TEXT NOT NULL,
                FOREIGN KEY (npm) REFERENCES akun_mahasiswa(npm) ON DELETE CASCADE
            )
        """)

        # Tabel distributed lease lock untuk mencegah tabrakan multi-proses worker
        conn.execute("""
            CREATE TABLE IF NOT EXISTS worker_lease (
                nama_tugas TEXT PRIMARY KEY,
                pemilik TEXT NOT NULL,
                berlaku_sampai TEXT NOT NULL
            )
        """)

        # Tabel sesi persisten (hanya menyimpan SHA-256 hash token, bukan token mentah)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sesi_login (
                token_hash TEXT PRIMARY KEY,
                npm TEXT NOT NULL,
                session_version INTEGER NOT NULL,
                berlaku_sampai TEXT NOT NULL,
                dibuat_pada TEXT NOT NULL,
                FOREIGN KEY (npm) REFERENCES akun_mahasiswa(npm) ON DELETE CASCADE
            )
        """)

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jadwal_npm_selesai ON jadwal (npm, selesai, waktu_selesai)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jadwal_npm_waktu ON jadwal (npm, waktu_selesai)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_log_ui_npm_dibaca ON log_notifikasi_ui (npm, dibaca, id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_log_ui_waktu ON log_notifikasi_ui (waktu_dibuat)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_riwayat_waktu ON riwayat_notifikasi (waktu_kirim)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sesi_login_npm ON sesi_login (npm, berlaku_sampai)"
        )


# =====================================================================
# Distributed Worker Lease & Retensi Database
# =====================================================================

def peroleh_lease_worker(
    nama_tugas: str,
    pemilik: str,
    durasi_detik: int = 90,
    sekarang: Optional[datetime] = None,
    db_path: Path = DB_PATH,
) -> bool:
    """
    Mencoba mengambil lease lock terdistribusi secara atomik di SQLite.
    Hanya 1 proses worker (baik dari Streamlit maupun worker.py / replica server)
    yang boleh memenangkan lease pada suatu jendela waktu.
    """
    now = sekarang or datetime.now(timezone.utc)
    berlaku_sampai = (now + timedelta(seconds=max(10, durasi_detik))).isoformat()

    with koneksi_db(db_path, write=True) as conn:
        if getattr(conn, "is_postgres", False):
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(?))", (f"lease:{nama_tugas}",))
        row = conn.execute(
            "SELECT pemilik, berlaku_sampai FROM worker_lease WHERE nama_tugas = ?",
            (nama_tugas,),
        ).fetchone()

        if row is not None:
            batas = parse_iso_utc(row["berlaku_sampai"])
            if batas is not None and now < batas and row["pemilik"] != pemilik:
                return False

        conn.execute("""
            INSERT INTO worker_lease (nama_tugas, pemilik, berlaku_sampai)
            VALUES (?, ?, ?)
            ON CONFLICT(nama_tugas) DO UPDATE SET
                pemilik = excluded.pemilik,
                berlaku_sampai = excluded.berlaku_sampai
        """, (nama_tugas, pemilik, berlaku_sampai))
        return True


def lepas_lease_worker(
    nama_tugas: str,
    pemilik: str,
    db_path: Path = DB_PATH,
) -> None:
    """Melepaskan lease setelah siklus tugas selesai apabila masih dimiliki oleh `pemilik`."""
    with koneksi_db(db_path, write=True) as conn:
        conn.execute(
            "DELETE FROM worker_lease WHERE nama_tugas = ? AND pemilik = ?",
            (nama_tugas, pemilik),
        )


def bersihkan_data_kedaluwarsa(
    sekarang: Optional[datetime] = None,
    db_path: Path = DB_PATH,
) -> dict[str, int]:
    """
    Menjaga ukuran database tetap terkendali di server dengan menghapus log UI,
    riwayat notifikasi, dan catatan login gagal yang sudah melewati masa retensi.
    """
    now = sekarang or datetime.now(timezone.utc)
    batas_log = (now - timedelta(days=LOG_RETENTION_DAYS)).isoformat()
    batas_riwayat = (now - timedelta(days=RIWAYAT_RETENTION_DAYS)).isoformat()
    batas_login = (now - timedelta(days=1)).isoformat()

    with koneksi_db(db_path, write=True) as conn:
        c1 = max(0, conn.execute(
            "DELETE FROM log_notifikasi_ui WHERE waktu_dibuat < ?",
            (batas_log,),
        ).rowcount)
        c2 = max(0, conn.execute(
            "DELETE FROM riwayat_notifikasi WHERE waktu_kirim < ?",
            (batas_riwayat,),
        ).rowcount)
        c3 = max(0, conn.execute(
            "DELETE FROM percobaan_login WHERE terakhir_coba < ?",
            (batas_login,),
        ).rowcount)
        c4 = max(0, conn.execute(
            "DELETE FROM sesi_login WHERE berlaku_sampai < ?",
            (now.isoformat(),),
        ).rowcount)

    return {
        "log_dihapus": c1,
        "riwayat_dihapus": c2,
        "login_dihapus": c3,
        "sesi_dihapus": c4,
    }


# =====================================================================
# Manajemen Akun, Autentikasi, Recovery Code, & Proteksi Brute-Force
# =====================================================================

def akun_sudah_terdaftar(npm: str, db_path: Path = DB_PATH) -> bool:
    """Mengecek apakah sebuah NPM sudah terdaftar."""
    with koneksi_db(db_path, write=False) as conn:
        row = conn.execute(
            "SELECT 1 FROM akun_mahasiswa WHERE npm = ?",
            (npm,),
        ).fetchone()
        return row is not None


def url_sudah_dipakai_npm_lain(url: str, npm_sendiri: str, db_path: Path = DB_PATH) -> bool:
    """Mencegah satu URL SCELE didaftarkan pada lebih dari satu NPM."""
    fp = fingerprint_url(url)
    with koneksi_db(db_path, write=False) as conn:
        row = conn.execute(
            "SELECT npm FROM akun_mahasiswa WHERE url_fingerprint = ?",
            (fp,),
        ).fetchone()
        return row is not None and row["npm"] != npm_sendiri


def daftar_akun(
    npm: str,
    password: str,
    prodi: str,
    kelas: dict[str, Optional[str]],
    url_scele: Optional[str] = None,
    terverifikasi_scele: bool = False,
    db_path: Path = DB_PATH,
    key_path: Path = SECRET_KEY_PATH,
) -> tuple[bool, str, Optional[str]]:
    """
    Mendaftarkan akun baru secara ATOMIK dalam satu transaksi `BEGIN IMMEDIATE`.

    Keamanan:
    - Menolak duplikasi NPM maupun duplikasi URL SCELE secara atomik tanpa race condition.
    - Pesan penolakan dibuat hati-hati agar tidak membocorkan informasi detail akun lain.
    - Menghasilkan Recovery Code unik (disimpan sebagai hash PBKDF2) untuk pemulihan lupa sandi.

    Mengembalikan `(berhasil, pesan, recovery_code_sekali_tampil)`.
    """
    url_enc = enkripsi_rahasia(url_scele, key_path) if url_scele else None
    url_fp = fingerprint_url(url_scele) if url_scele else None

    salt, pw_hash = hash_password(password)
    recovery_plain = buat_recovery_code()
    rec_salt, rec_hash = hash_password(normalisasi_recovery_code(recovery_plain))
    sekarang = datetime.now(timezone.utc).isoformat()

    try:
        with koneksi_db(db_path, write=True) as conn:
            # Cek duplikasi NPM & URL secara atomik dalam transaksi tulis yang sama
            ada_npm = conn.execute(
                "SELECT 1 FROM akun_mahasiswa WHERE npm = ?",
                (npm,),
            ).fetchone()
            if ada_npm is not None:
                return (
                    False,
                    "Pendaftaran tidak dapat diproses. Jika kamu sudah pernah mendaftar "
                    "dengan NPM ini, silakan masuk lewat tab Masuk atau gunakan Reset Kata Sandi.",
                    None,
                )

            if url_fp is not None:
                ada_url = conn.execute(
                    "SELECT 1 FROM akun_mahasiswa WHERE url_fingerprint = ?",
                    (url_fp,),
                ).fetchone()
                if ada_url is not None:
                    return (
                        False,
                        "Pendaftaran tidak dapat diproses karena tautan kalender tidak dapat digunakan.",
                        None,
                    )

            conn.execute("""
                INSERT INTO akun_mahasiswa (
                    npm, password_salt, password_hash, recovery_salt, recovery_hash,
                    prodi, kelas_json, url_terenkripsi, url_fingerprint,
                    terverifikasi_scele, session_version, terakhir_sync, status_sync, dibuat_pada
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, NULL, 'Akun dibuat', ?)
            """, (
                npm,
                salt,
                pw_hash,
                rec_salt,
                rec_hash,
                sanitasi_teks(prodi, 30),
                json.dumps(kelas, ensure_ascii=False),
                url_enc,
                url_fp,
                1 if terverifikasi_scele else 0,
                sekarang,
            ))

            conn.execute(
                "INSERT INTO pengaturan_notifikasi (npm) VALUES (?) ON CONFLICT DO NOTHING",
                (npm,),
            )
            conn.executemany(
                "INSERT INTO aturan_pengingat (npm, menit_sebelum) VALUES (?, ?) ON CONFLICT DO NOTHING",
                [(npm, menit) for menit in DEFAULT_REMINDER_MINUTES],
            )
    except (sqlite3.IntegrityError, DBIntegrityError):
        return (
            False,
            "Pendaftaran tidak dapat diproses. Silakan coba masuk atau periksa kembali data kamu.",
            None,
        )

    return True, "Akun berhasil dibuat.", recovery_plain


def _cek_status_lockout(
    conn: sqlite3.Connection,
    kunci_lock: str,
    sekarang: datetime,
) -> tuple[bool, int, int]:
    """
    Memeriksa apakah sebuah kunci (NPM) sedang dikunci akibat brute-force.
    Jika masa kunci sudah lewat, otomatis mereset `jumlah_gagal` ke 0 agar user
    tidak langsung terkunci lagi hanya karena 1 kali typo setelah masa tunggu habis.

    Mengembalikan `(sedang_terkunci, sisa_menit, jumlah_gagal_saat_ini)`.
    """
    coba = conn.execute(
        "SELECT jumlah_gagal, terkunci_sampai FROM percobaan_login WHERE npm = ?",
        (kunci_lock,),
    ).fetchone()
    if coba is None:
        return False, 0, 0

    if coba["terkunci_sampai"]:
        batas = parse_iso_utc(coba["terkunci_sampai"])
        if batas is not None and sekarang < batas:
            sisa_detik = int((batas - sekarang).total_seconds())
            return True, max(1, (sisa_detik + 59) // 60), int(coba["jumlah_gagal"])
        # Masa kunci sudah berakhir -> reset counter gagal ke 0!
        conn.execute("DELETE FROM percobaan_login WHERE npm = ?", (kunci_lock,))
        return False, 0, 0

    return False, 0, int(coba["jumlah_gagal"])


def _catat_kegagalan_login(
    conn: sqlite3.Connection,
    kunci_lock: str,
    gagal_sebelumnya: int,
    sekarang: datetime,
) -> bool:
    """Mencatat kegagalan autentikasi; mengembalikan True jika akun baru saja terkunci."""
    gagal_baru = gagal_sebelumnya + 1
    terkunci = None
    if gagal_baru >= MAX_FAILED_LOGIN_ATTEMPTS:
        terkunci = (sekarang + timedelta(minutes=LOGIN_LOCKOUT_MINUTES)).isoformat()

    conn.execute("""
        INSERT INTO percobaan_login (npm, jumlah_gagal, terkunci_sampai, terakhir_coba)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(npm) DO UPDATE SET
            jumlah_gagal = excluded.jumlah_gagal,
            terkunci_sampai = excluded.terkunci_sampai,
            terakhir_coba = excluded.terakhir_coba
    """, (kunci_lock, gagal_baru, terkunci, sekarang.isoformat()))
    return terkunci is not None


def autentikasi_akun(
    npm: str,
    password: str,
    sekarang: Optional[datetime] = None,
    db_path: Path = DB_PATH,
) -> tuple[bool, str, int]:
    """
    Memverifikasi NPM & kata sandi dengan:
    - Penolakan panjang berlebih SEBELUM PBKDF2 (anti-CPU DoS).
    - Constant-time dummy verification jika NPM tidak ada (anti timing enumeration).
    - Reset otomatis counter gagal setelah masa lockout berakhir.
    - Transaksi `BEGIN IMMEDIATE` atomik.

    Mengembalikan `(berhasil, pesan, session_version)`.
    """
    if not validasi_panjang_input_rahasia(password):
        return False, "NPM atau PIN/kata sandi salah.", 0

    now = sekarang or datetime.now(timezone.utc)

    with koneksi_db(db_path, write=True) as conn:
        terkunci, sisa_menit, gagal_sebelumnya = _cek_status_lockout(conn, npm, now)
        if terkunci:
            return (
                False,
                f"Terlalu banyak percobaan gagal. Coba lagi dalam {sisa_menit} menit.",
                0,
            )

        akun = conn.execute(
            "SELECT password_salt, password_hash, session_version FROM akun_mahasiswa WHERE npm = ?",
            (npm,),
        ).fetchone()

        if akun is None:
            jalankan_verifikasi_dummy(password)
            baru_kunci = _catat_kegagalan_login(conn, npm, gagal_sebelumnya, now)
            if baru_kunci:
                return (
                    False,
                    f"Terlalu banyak percobaan gagal. Coba lagi dalam {LOGIN_LOCKOUT_MINUTES} menit.",
                    0,
                )
            return False, "NPM atau PIN/kata sandi salah.", 0

        if verifikasi_password(password, akun["password_salt"], akun["password_hash"]):
            conn.execute("DELETE FROM percobaan_login WHERE npm = ?", (npm,))
            return True, "Berhasil masuk.", int(akun["session_version"])

        baru_kunci = _catat_kegagalan_login(conn, npm, gagal_sebelumnya, now)
        if baru_kunci:
            return (
                False,
                f"Terlalu banyak percobaan gagal. Akun dikunci sementara selama {LOGIN_LOCKOUT_MINUTES} menit.",
                0,
            )
        return False, "NPM atau PIN/kata sandi salah.", 0


def reset_password_dengan_recovery_code(
    npm: str,
    recovery_code: str,
    password_baru: str,
    sekarang: Optional[datetime] = None,
    db_path: Path = DB_PATH,
) -> tuple[bool, str, Optional[str]]:
    """
    Mereset PIN/kata sandi menggunakan Kode Pemulihan sekali pakai.
    Otomatis merotasi Kode Pemulihan baru dan menaikkan `session_version`
    agar semua sesi lama langsung kedaluwarsa.
    """
    kode_norm = normalisasi_recovery_code(recovery_code)
    if not validasi_panjang_input_rahasia(kode_norm, 32):
        return False, "NPM atau Kode Pemulihan tidak valid.", None

    now = sekarang or datetime.now(timezone.utc)
    kunci_lock = f"rec:{npm}"

    with koneksi_db(db_path, write=True) as conn:
        terkunci, sisa_menit, gagal_sebelumnya = _cek_status_lockout(conn, kunci_lock, now)
        if terkunci:
            return (
                False,
                f"Terlalu banyak percobaan reset gagal. Coba lagi dalam {sisa_menit} menit.",
                None,
            )

        akun = conn.execute(
            "SELECT recovery_salt, recovery_hash FROM akun_mahasiswa WHERE npm = ?",
            (npm,),
        ).fetchone()

        if akun is None or not akun["recovery_salt"] or not akun["recovery_hash"]:
            jalankan_verifikasi_dummy(kode_norm)
            _catat_kegagalan_login(conn, kunci_lock, gagal_sebelumnya, now)
            return False, "NPM atau Kode Pemulihan tidak valid.", None

        if not verifikasi_password(kode_norm, akun["recovery_salt"], akun["recovery_hash"]):
            baru_kunci = _catat_kegagalan_login(conn, kunci_lock, gagal_sebelumnya, now)
            if baru_kunci:
                return (
                    False,
                    f"Terlalu banyak percobaan reset gagal. Coba lagi dalam {LOGIN_LOCKOUT_MINUTES} menit.",
                    None,
                )
            return False, "NPM atau Kode Pemulihan tidak valid.", None

        # Valid -> ganti password, rotasi recovery code, reset lockout, & naikkan session_version
        pw_salt, pw_hash = hash_password(password_baru)
        rec_baru = buat_recovery_code()
        rec_salt, rec_hash = hash_password(normalisasi_recovery_code(rec_baru))

        conn.execute("""
            UPDATE akun_mahasiswa
            SET password_salt = ?,
                password_hash = ?,
                recovery_salt = ?,
                recovery_hash = ?,
                session_version = session_version + 1
            WHERE npm = ?
        """, (pw_salt, pw_hash, rec_salt, rec_hash, npm))
        conn.execute("DELETE FROM sesi_login WHERE npm = ?", (npm,))
        conn.execute("DELETE FROM percobaan_login WHERE npm IN (?, ?)", (npm, kunci_lock))

    return True, "PIN/kata sandi berhasil direset. Simpan Kode Pemulihan baru di bawah ini.", rec_baru


def verifikasi_sesi_aktif(npm: str, session_version: int, db_path: Path = DB_PATH) -> bool:
    """Memastikan akun masih ada dan kata sandi belum diubah sejak sesi ini dibuat."""
    with koneksi_db(db_path, write=False) as conn:
        row = conn.execute(
            "SELECT session_version FROM akun_mahasiswa WHERE npm = ?",
            (npm,),
        ).fetchone()
    return row is not None and int(row["session_version"]) == int(session_version)


def _hash_token_sesi(token_plain: str) -> str:
    """Menghitung SHA-256 hash dari token sesi persisten agar token mentah tidak tersimpan di DB."""
    return hashlib.sha256(token_plain.encode("utf-8")).hexdigest()


def buat_token_sesi_persisten(
    npm: str,
    session_version: int,
    hari_berlaku: int = PERSISTENT_SESSION_DAYS,
    sekarang: Optional[datetime] = None,
    db_path: Path = DB_PATH,
) -> str:
    """
    Membuat token sesi persisten acak 256-bit untuk fitur 'Tetap Masuk' (login 1 kali saja).
    Hanya hash SHA-256 yang disimpan di tabel `sesi_login`; token mentah dikembalikan sekali.
    """
    now = sekarang or datetime.now(timezone.utc)
    berlaku_sampai = (now + timedelta(days=max(1, int(hari_berlaku)))).isoformat()
    token_plain = secrets.token_urlsafe(32)
    token_hash = _hash_token_sesi(token_plain)

    with koneksi_db(db_path, write=True) as conn:
        # Batasi maksimal 5 perangkat/sesi aktif per NPM (hapus yang paling lama jika lebih)
        conn.execute("""
            DELETE FROM sesi_login
            WHERE npm = ? AND token_hash NOT IN (
                SELECT token_hash FROM sesi_login
                WHERE npm = ?
                ORDER BY dibuat_pada DESC
                LIMIT 4
            )
        """, (npm, npm))
        conn.execute("""
            INSERT INTO sesi_login (token_hash, npm, session_version, berlaku_sampai, dibuat_pada)
            VALUES (?, ?, ?, ?, ?)
        """, (token_hash, npm, int(session_version), berlaku_sampai, now.isoformat()))

    return token_plain


def validasi_token_sesi_persisten(
    token_plain: str,
    sekarang: Optional[datetime] = None,
    db_path: Path = DB_PATH,
) -> Optional[tuple[str, int]]:
    """
    Memvalidasi token sesi persisten terhadap database.
    Mengembalikan `(npm, session_version)` jika sah, belum kedaluwarsa, dan cocok
    dengan `session_version` terbaru akun; selain itu mengembalikan `None`.
    """
    bersih = (token_plain or "").strip()
    if len(bersih) < 20 or len(bersih) > 128:
        return None

    now = sekarang or datetime.now(timezone.utc)
    token_hash = _hash_token_sesi(bersih)

    with koneksi_db(db_path, write=False) as conn:
        row = conn.execute("""
            SELECT s.npm, s.session_version AS sesi_v, s.berlaku_sampai,
                   a.session_version AS akun_v
            FROM sesi_login s
            JOIN akun_mahasiswa a ON a.npm = s.npm
            WHERE s.token_hash = ?
        """, (token_hash,)).fetchone()

    if row is None:
        return None

    batas = parse_iso_utc(row["berlaku_sampai"])
    if batas is None or now >= batas or int(row["sesi_v"]) != int(row["akun_v"]):
        cabut_token_sesi_persisten(bersih, db_path)
        return None

    return row["npm"], int(row["akun_v"])


def cabut_token_sesi_persisten(token_plain: str, db_path: Path = DB_PATH) -> None:
    """Menghapus satu token sesi persisten (dipanggil saat tombol Keluar diklik)."""
    bersih = (token_plain or "").strip()
    if not bersih:
        return
    token_hash = _hash_token_sesi(bersih)
    with koneksi_db(db_path, write=True) as conn:
        conn.execute("DELETE FROM sesi_login WHERE token_hash = ?", (token_hash,))


def cabut_semua_sesi_npm(npm: str, db_path: Path = DB_PATH) -> None:
    """Mencabut seluruh sesi persisten milik satu NPM (dipanggil saat ganti/reset sandi)."""
    with koneksi_db(db_path, write=True) as conn:
        conn.execute("DELETE FROM sesi_login WHERE npm = ?", (npm,))


def ambil_profil_akun(npm: str, db_path: Path = DB_PATH) -> Optional[dict]:
    """Mengambil profil akun secara aman (tanpa hash password & tanpa URL/webhook mentah)."""
    with koneksi_db(db_path, write=False) as conn:
        row = conn.execute("""
            SELECT npm, prodi, kelas_json, url_terenkripsi, discord_webhook_terenkripsi,
                   terverifikasi_scele, session_version, terakhir_sync, status_sync, dibuat_pada
            FROM akun_mahasiswa
            WHERE npm = ?
        """, (npm,)).fetchone()

    if row is None:
        return None

    try:
        kelas = json.loads(row["kelas_json"])
    except json.JSONDecodeError:
        kelas = {}

    return {
        "npm": row["npm"],
        "prodi": row["prodi"],
        "kelas": kelas,
        "punya_url_scele": bool(row["url_terenkripsi"]),
        "punya_discord_webhook": bool(row["discord_webhook_terenkripsi"]),
        "terverifikasi_scele": bool(row["terverifikasi_scele"]),
        "session_version": int(row["session_version"]),
        "terakhir_sync": parse_iso_utc(row["terakhir_sync"]),
        "status_sync": row["status_sync"] or "",
        "dibuat_pada": parse_iso_utc(row["dibuat_pada"]),
    }


def ambil_url_scele_terdekripsi(
    npm: str,
    db_path: Path = DB_PATH,
    key_path: Path = SECRET_KEY_PATH,
) -> Optional[str]:
    """Mendekripsi URL SCELE khusus untuk proses sinkronisasi backend."""
    with koneksi_db(db_path, write=False) as conn:
        row = conn.execute(
            "SELECT url_terenkripsi FROM akun_mahasiswa WHERE npm = ?",
            (npm,),
        ).fetchone()
    if not row or not row["url_terenkripsi"]:
        return None
    return dekripsi_rahasia(row["url_terenkripsi"], key_path)


def ambil_discord_webhook_terdekripsi(
    npm: str,
    db_path: Path = DB_PATH,
    key_path: Path = SECRET_KEY_PATH,
) -> Optional[str]:
    """Mendekripsi URL Discord Webhook privat milik NPM khusus untuk pengirim notifikasi."""
    with koneksi_db(db_path, write=False) as conn:
        row = conn.execute(
            "SELECT discord_webhook_terenkripsi FROM akun_mahasiswa WHERE npm = ?",
            (npm,),
        ).fetchone()
    if not row or not row["discord_webhook_terenkripsi"]:
        return None
    return dekripsi_rahasia(row["discord_webhook_terenkripsi"], key_path)


def simpan_discord_webhook(
    npm: str,
    webhook_url: str,
    db_path: Path = DB_PATH,
    key_path: Path = SECRET_KEY_PATH,
) -> None:
    """Menyimpan (terenkripsi) atau menghapus Discord Webhook privat milik NPM."""
    enc = enkripsi_rahasia(webhook_url.strip(), key_path) if webhook_url.strip() else None
    with koneksi_db(db_path, write=True) as conn:
        conn.execute(
            "UPDATE akun_mahasiswa SET discord_webhook_terenkripsi = ? WHERE npm = ?",
            (enc, npm),
        )


def perbarui_url_scele(
    npm: str,
    url_baru: str,
    prodi_baru: Optional[str] = None,
    kelas_baru: Optional[dict[str, Optional[str]]] = None,
    db_path: Path = DB_PATH,
    key_path: Path = SECRET_KEY_PATH,
) -> tuple[bool, str]:
    """Memperbarui URL kalender SCELE (dan membuka data kelas PDF setelah terverifikasi SCELE)."""
    url_enc = enkripsi_rahasia(url_baru, key_path)
    url_fp = fingerprint_url(url_baru)

    try:
        with koneksi_db(db_path, write=True) as conn:
            ada = conn.execute(
                "SELECT npm FROM akun_mahasiswa WHERE url_fingerprint = ?",
                (url_fp,),
            ).fetchone()
            if ada is not None and ada["npm"] != npm:
                return False, "Tautan kalender SCELE ini tidak dapat digunakan."

            if prodi_baru is not None and kelas_baru is not None:
                conn.execute("""
                    UPDATE akun_mahasiswa
                    SET url_terenkripsi = ?, url_fingerprint = ?,
                        prodi = ?, kelas_json = ?, terverifikasi_scele = 1
                    WHERE npm = ?
                """, (
                    url_enc,
                    url_fp,
                    sanitasi_teks(prodi_baru, 30),
                    json.dumps(kelas_baru, ensure_ascii=False),
                    npm,
                ))
            else:
                conn.execute("""
                    UPDATE akun_mahasiswa
                    SET url_terenkripsi = ?, url_fingerprint = ?, terverifikasi_scele = 1
                    WHERE npm = ?
                """, (url_enc, url_fp, npm))
    except (sqlite3.IntegrityError, DBIntegrityError):
        return False, "Tautan kalender SCELE ini tidak dapat digunakan."

    return True, "URL kalender SCELE berhasil diperbarui."


def perbarui_status_sync(
    npm: str,
    status: str,
    berhasil: bool = True,
    db_path: Path = DB_PATH,
) -> None:
    """Mencatat waktu dan ringkasan hasil sinkronisasi terakhir."""
    sekarang = datetime.now(timezone.utc).isoformat()
    with koneksi_db(db_path, write=True) as conn:
        if berhasil:
            conn.execute("""
                UPDATE akun_mahasiswa
                SET terakhir_sync = ?, status_sync = ?
                WHERE npm = ?
            """, (sekarang, sanitasi_teks(status, 200), npm))
        else:
            conn.execute("""
                UPDATE akun_mahasiswa
                SET status_sync = ?
                WHERE npm = ?
            """, (sanitasi_teks(status, 200), npm))


def ubah_password(
    npm: str,
    password_lama: str,
    password_baru: str,
    db_path: Path = DB_PATH,
) -> tuple[bool, str, int]:
    """Mengubah kata sandi, menaikkan session_version, dan mengembalikan session_version baru."""
    ok, pesan, _ = autentikasi_akun(npm, password_lama, db_path=db_path)
    if not ok:
        return False, pesan, 0

    salt, pw_hash = hash_password(password_baru)
    with koneksi_db(db_path, write=True) as conn:
        conn.execute("""
            UPDATE akun_mahasiswa
            SET password_salt = ?, password_hash = ?, session_version = session_version + 1
            WHERE npm = ?
        """, (salt, pw_hash, npm))
        conn.execute("DELETE FROM sesi_login WHERE npm = ?", (npm,))
        versi_baru = int(
            conn.execute(
                "SELECT session_version FROM akun_mahasiswa WHERE npm = ?",
                (npm,),
            ).fetchone()["session_version"]
        )
    return True, "PIN/kata sandi berhasil diperbarui.", versi_baru


def hapus_akun_permanen(
    npm: str,
    password: str,
    db_path: Path = DB_PATH,
) -> tuple[bool, str]:
    """Menghapus akun beserta seluruh jadwal, aturan, dan riwayat secara permanen (CASCADE)."""
    ok, pesan, _ = autentikasi_akun(npm, password, db_path=db_path)
    if not ok:
        return False, pesan

    with koneksi_db(db_path, write=True) as conn:
        conn.execute("DELETE FROM akun_mahasiswa WHERE npm = ?", (npm,))
        conn.execute(
            "DELETE FROM percobaan_login WHERE npm IN (?, ?)",
            (npm, f"rec:{npm}"),
        )
    return True, "Akun dan seluruh data pribadimu berhasil dihapus permanen."


def ambil_semua_akun_untuk_sync(db_path: Path = DB_PATH) -> list[dict]:
    """Mengambil daftar akun yang memiliki URL SCELE untuk auto-sync paralel."""
    with koneksi_db(db_path, write=False) as conn:
        rows = conn.execute("""
            SELECT a.npm, a.prodi, a.kelas_json, a.terakhir_sync,
                   COALESCE(p.auto_sync_menit, 15) AS auto_sync_menit,
                   COALESCE(p.notif_jadwal_baru, 1) AS notif_jadwal_baru,
                   COALESCE(p.notif_discord_aktif, 1) AS notif_discord_aktif,
                   COALESCE(p.notif_desktop_lokal, 0) AS notif_desktop_lokal
            FROM akun_mahasiswa a
            LEFT JOIN pengaturan_notifikasi p ON p.npm = a.npm
            WHERE a.url_terenkripsi IS NOT NULL
        """).fetchall()

    hasil = []
    for row in rows:
        try:
            kelas = json.loads(row["kelas_json"])
        except json.JSONDecodeError:
            kelas = {}
        hasil.append({
            "npm": row["npm"],
            "prodi": row["prodi"],
            "kelas": kelas,
            "terakhir_sync": parse_iso_utc(row["terakhir_sync"]),
            "auto_sync_menit": int(row["auto_sync_menit"]),
            "notif_jadwal_baru": bool(row["notif_jadwal_baru"]),
            "notif_discord_aktif": bool(row["notif_discord_aktif"]),
            "notif_desktop_lokal": bool(row["notif_desktop_lokal"]),
        })
    return hasil


# =====================================================================
# Manajemen Jadwal (Tugas & Kuis) + Sinkronisasi Cerdas
# =====================================================================

def sinkronkan_jadwal_sumber(
    npm: str,
    daftar_baru: list[JadwalItem],
    sumber: str = "scele",
    hapus_yang_hilang: bool = True,
    db_path: Path = DB_PATH,
) -> dict[str, object]:
    """
    UPSERT jadwal dalam satu transaksi `BEGIN IMMEDIATE`:
    - Menjaga status `selesai` milik pengguna.
    - Mereset `riwayat_notifikasi` jika dosen mengubah waktu mulai/tutup.
    - Menghapus jadwal masa depan yang dibatalkan dosen dari sumber yang sama.
    """
    sekarang = datetime.now(timezone.utc)
    sekarang_iso = sekarang.isoformat()

    item_baru: list[JadwalItem] = []
    item_diubah: list[JadwalItem] = []
    dihapus_jumlah = 0

    with koneksi_db(db_path, write=True) as conn:
        lama_rows = conn.execute("""
            SELECT jadwal_id, waktu_mulai, waktu_selesai, sumber
            FROM jadwal
            WHERE npm = ?
        """, (npm,)).fetchall()
        peta_lama = {r["jadwal_id"]: r for r in lama_rows}
        id_terkini: set[str] = set()

        for item in daftar_baru:
            id_terkini.add(item.jadwal_id)
            mulai_iso = item.waktu_mulai.isoformat() if item.waktu_mulai else None
            selesai_iso = item.waktu_selesai.isoformat()

            lama = peta_lama.get(item.jadwal_id)
            if lama is None:
                item_baru.append(item)
            elif lama["waktu_mulai"] != mulai_iso or lama["waktu_selesai"] != selesai_iso:
                item_diubah.append(item)
                conn.execute(
                    "DELETE FROM riwayat_notifikasi WHERE npm = ? AND jadwal_id = ?",
                    (npm, item.jadwal_id),
                )

            conn.execute("""
                INSERT INTO jadwal (
                    npm, jadwal_id, jenis, nama, kategori,
                    waktu_mulai, waktu_selesai, selesai, sumber, diperbarui_pada
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(npm, jadwal_id) DO UPDATE SET
                    jenis = excluded.jenis,
                    nama = excluded.nama,
                    kategori = excluded.kategori,
                    waktu_mulai = excluded.waktu_mulai,
                    waktu_selesai = excluded.waktu_selesai,
                    sumber = excluded.sumber,
                    diperbarui_pada = excluded.diperbarui_pada
            """, (
                npm,
                item.jadwal_id,
                item.jenis,
                sanitasi_teks(item.nama, 200),
                sanitasi_teks(item.kategori, 120),
                mulai_iso,
                selesai_iso,
                1 if item.selesai else 0,
                sumber,
                sekarang_iso,
            ))

        if hapus_yang_hilang:
            for jadwal_id, lama in peta_lama.items():
                if lama["sumber"] != sumber or jadwal_id in id_terkini:
                    continue
                selesai_lama = parse_iso_utc(lama["waktu_selesai"])
                if selesai_lama and selesai_lama > sekarang:
                    conn.execute(
                        "DELETE FROM jadwal WHERE npm = ? AND jadwal_id = ?",
                        (npm, jadwal_id),
                    )
                    conn.execute(
                        "DELETE FROM riwayat_notifikasi WHERE npm = ? AND jadwal_id = ?",
                        (npm, jadwal_id),
                    )
                    dihapus_jumlah += 1

    return {
        "baru": item_baru,
        "diubah": item_diubah,
        "dihapus_jumlah": dihapus_jumlah,
    }


def tambah_jadwal_manual(
    npm: str,
    item: JadwalItem,
    db_path: Path = DB_PATH,
) -> tuple[bool, str]:
    """
    Menambahkan satu jadwal manual dengan batas maksimal per akun (anti-spam DB)
    dan tanpa menimpa jadwal manual lama secara diam-diam.
    """
    sekarang_iso = datetime.now(timezone.utc).isoformat()
    mulai_iso = item.waktu_mulai.isoformat() if item.waktu_mulai else None
    selesai_iso = item.waktu_selesai.isoformat()

    try:
        with koneksi_db(db_path, write=True) as conn:
            jumlah = conn.execute(
                "SELECT COUNT(*) AS total FROM jadwal WHERE npm = ? AND sumber = 'manual'",
                (npm,),
            ).fetchone()["total"]
            if jumlah >= MAX_MANUAL_ITEMS_PER_USER:
                return (
                    False,
                    f"Batas maksimal {MAX_MANUAL_ITEMS_PER_USER} jadwal manual per akun tercapai.",
                )

            conn.execute("""
                INSERT INTO jadwal (
                    npm, jadwal_id, jenis, nama, kategori,
                    waktu_mulai, waktu_selesai, selesai, sumber, diperbarui_pada
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'manual', ?)
            """, (
                npm,
                item.jadwal_id,
                item.jenis,
                sanitasi_teks(item.nama, 200),
                sanitasi_teks(item.kategori, 120),
                mulai_iso,
                selesai_iso,
                1 if item.selesai else 0,
                sekarang_iso,
            ))
    except (sqlite3.IntegrityError, DBIntegrityError):
        return False, "Jadwal manual dengan judul dan waktu yang persis sama sudah ada."

    return True, f"{item.jenis} '{sanitasi_teks(item.nama, 200)}' berhasil ditambahkan."


def edit_jadwal_manual(
    npm: str,
    jadwal_id: str,
    nama_baru: str,
    kategori_baru: str,
    waktu_mulai_baru: Optional[datetime],
    waktu_selesai_baru: datetime,
    db_path: Path = DB_PATH,
) -> tuple[bool, str]:
    """Mengedit jadwal manual/impor .ics milik NPM dan mereset riwayat notif jika waktu berubah."""
    mulai_iso = waktu_mulai_baru.isoformat() if waktu_mulai_baru else None
    selesai_iso = waktu_selesai_baru.isoformat()
    sekarang_iso = datetime.now(timezone.utc).isoformat()

    with koneksi_db(db_path, write=True) as conn:
        lama = conn.execute(
            "SELECT waktu_mulai, waktu_selesai, sumber FROM jadwal WHERE npm = ? AND jadwal_id = ?",
            (npm, jadwal_id),
        ).fetchone()
        if lama is None or lama["sumber"] == "scele":
            return False, "Jadwal ini tidak dapat diedit (hanya jadwal manual/impor yang bisa diedit)."

        conn.execute("""
            UPDATE jadwal
            SET nama = ?, kategori = ?, waktu_mulai = ?, waktu_selesai = ?, diperbarui_pada = ?
            WHERE npm = ? AND jadwal_id = ?
        """, (
            sanitasi_teks(nama_baru, 200),
            sanitasi_teks(kategori_baru, 120),
            mulai_iso,
            selesai_iso,
            sekarang_iso,
            npm,
            jadwal_id,
        ))
        if lama["waktu_mulai"] != mulai_iso or lama["waktu_selesai"] != selesai_iso:
            conn.execute(
                "DELETE FROM riwayat_notifikasi WHERE npm = ? AND jadwal_id = ?",
                (npm, jadwal_id),
            )
    return True, "Jadwal berhasil diperbarui."


def ambil_jadwal_user(
    npm: str,
    sertakan_berakhir: bool = False,
    sekarang: Optional[datetime] = None,
    db_path: Path = DB_PATH,
) -> list[JadwalItem]:
    """
    Mengambil jadwal milik `npm` terurut dari tenggat terdekat.
    Penyaringan jadwal belum berakhir dilakukan langsung di level SQL (memanfaatkan indeks).
    """
    now = sekarang or datetime.now(timezone.utc)
    now_iso = now.isoformat()

    with koneksi_db(db_path, write=False) as conn:
        if sertakan_berakhir:
            rows = conn.execute("""
                SELECT jadwal_id, jenis, nama, kategori, waktu_mulai, waktu_selesai, selesai, sumber
                FROM jadwal
                WHERE npm = ?
                ORDER BY waktu_selesai ASC
            """, (npm,)).fetchall()
        else:
            rows = conn.execute("""
                SELECT jadwal_id, jenis, nama, kategori, waktu_mulai, waktu_selesai, selesai, sumber
                FROM jadwal
                WHERE npm = ? AND waktu_selesai > ?
                ORDER BY waktu_selesai ASC
            """, (npm, now_iso)).fetchall()

    hasil: list[JadwalItem] = []
    for row in rows:
        waktu_selesai = parse_iso_utc(row["waktu_selesai"])
        if waktu_selesai is None:
            continue
        if not sertakan_berakhir and waktu_selesai <= now:
            continue
        hasil.append(
            JadwalItem(
                jadwal_id=row["jadwal_id"],
                jenis=row["jenis"],
                nama=row["nama"],
                kategori=row["kategori"],
                waktu_mulai=parse_iso_utc(row["waktu_mulai"]),
                waktu_selesai=waktu_selesai,
                selesai=bool(row["selesai"]),
                sumber=row["sumber"],
            )
        )
    return hasil


def ubah_status_selesai(
    npm: str,
    jadwal_id: str,
    selesai: bool,
    db_path: Path = DB_PATH,
) -> None:
    """Menandai tugas/kuis sudah selesai atau membukanya kembali."""
    with koneksi_db(db_path, write=True) as conn:
        conn.execute("""
            UPDATE jadwal
            SET selesai = ?, diperbarui_pada = ?
            WHERE npm = ? AND jadwal_id = ?
        """, (1 if selesai else 0, datetime.now(timezone.utc).isoformat(), npm, jadwal_id))


def hapus_jadwal_manual(npm: str, jadwal_id: str, db_path: Path = DB_PATH) -> bool:
    """Menghapus jadwal non-SCELE (manual / unggah .ics) milik NPM."""
    with koneksi_db(db_path, write=True) as conn:
        cur = conn.execute(
            "DELETE FROM jadwal WHERE npm = ? AND jadwal_id = ? AND sumber != 'scele'",
            (npm, jadwal_id),
        )
        if cur.rowcount > 0:
            conn.execute(
                "DELETE FROM riwayat_notifikasi WHERE npm = ? AND jadwal_id = ?",
                (npm, jadwal_id),
            )
            return True
        return False


# =====================================================================
# Pengaturan & Aturan Notifikasi Custom
# =====================================================================

def _row_ke_pengaturan(row: Any) -> PengaturanNotifikasi:
    return PengaturanNotifikasi(
        npm=row["npm"],
        aktif=bool(row["aktif"]),
        ulang_deadline_menit=int(row["ulang_deadline_menit"]),
        batas_ulang_jam=int(row["batas_ulang_jam"]),
        notif_kuis_berjalan=bool(row["notif_kuis_berjalan"]),
        ulang_kuis_menit=int(row["ulang_kuis_menit"]),
        notif_sebelum_kuis_menit=int(row["notif_sebelum_kuis_menit"]),
        auto_sync_menit=int(row["auto_sync_menit"]),
        notif_jadwal_baru=bool(row["notif_jadwal_baru"]),
        quiet_hours_aktif=bool(row["quiet_hours_aktif"]),
        quiet_start_jam=int(row["quiet_start_jam"]),
        quiet_end_jam=int(row["quiet_end_jam"]),
        kuis_tembus_quiet=bool(row["kuis_tembus_quiet"]),
        notif_discord_aktif=bool(row["notif_discord_aktif"]),
        notif_desktop_lokal=False if SERVER_MODE else bool(row["notif_desktop_lokal"]),
    )


def ambil_pengaturan_notifikasi(npm: str, db_path: Path = DB_PATH) -> PengaturanNotifikasi:
    """Mengambil pengaturan notifikasi milik NPM (membuat default bila belum ada)."""
    with koneksi_db(db_path, write=True) as conn:
        conn.execute(
            "INSERT INTO pengaturan_notifikasi (npm) VALUES (?) ON CONFLICT DO NOTHING",
            (npm,),
        )
        row = conn.execute(
            "SELECT * FROM pengaturan_notifikasi WHERE npm = ?",
            (npm,),
        ).fetchone()
    return _row_ke_pengaturan(row)


def simpan_pengaturan_notifikasi(
    pengaturan: PengaturanNotifikasi,
    db_path: Path = DB_PATH,
) -> None:
    """Menyimpan seluruh preferensi notifikasi milik NPM."""
    with koneksi_db(db_path, write=True) as conn:
        conn.execute("""
            INSERT INTO pengaturan_notifikasi (
                npm, aktif, ulang_deadline_menit, batas_ulang_jam,
                notif_kuis_berjalan, ulang_kuis_menit, notif_sebelum_kuis_menit,
                auto_sync_menit, notif_jadwal_baru,
                quiet_hours_aktif, quiet_start_jam, quiet_end_jam,
                kuis_tembus_quiet, notif_discord_aktif, notif_desktop_lokal
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(npm) DO UPDATE SET
                aktif = excluded.aktif,
                ulang_deadline_menit = excluded.ulang_deadline_menit,
                batas_ulang_jam = excluded.batas_ulang_jam,
                notif_kuis_berjalan = excluded.notif_kuis_berjalan,
                ulang_kuis_menit = excluded.ulang_kuis_menit,
                notif_sebelum_kuis_menit = excluded.notif_sebelum_kuis_menit,
                auto_sync_menit = excluded.auto_sync_menit,
                notif_jadwal_baru = excluded.notif_jadwal_baru,
                quiet_hours_aktif = excluded.quiet_hours_aktif,
                quiet_start_jam = excluded.quiet_start_jam,
                quiet_end_jam = excluded.quiet_end_jam,
                kuis_tembus_quiet = excluded.kuis_tembus_quiet,
                notif_discord_aktif = excluded.notif_discord_aktif,
                notif_desktop_lokal = excluded.notif_desktop_lokal
        """, (
            pengaturan.npm,
            int(pengaturan.aktif),
            max(0, int(pengaturan.ulang_deadline_menit)),
            max(1, int(pengaturan.batas_ulang_jam)),
            int(pengaturan.notif_kuis_berjalan),
            max(0, int(pengaturan.ulang_kuis_menit)),
            max(0, int(pengaturan.notif_sebelum_kuis_menit)),
            max(0, int(pengaturan.auto_sync_menit)),
            int(pengaturan.notif_jadwal_baru),
            int(pengaturan.quiet_hours_aktif),
            int(pengaturan.quiet_start_jam) % 24,
            int(pengaturan.quiet_end_jam) % 24,
            int(pengaturan.kuis_tembus_quiet),
            int(pengaturan.notif_discord_aktif),
            0 if SERVER_MODE else int(pengaturan.notif_desktop_lokal),
        ))


def ambil_aturan_pengingat(npm: str, db_path: Path = DB_PATH) -> list[tuple[int, int]]:
    """Mengembalikan list [(id, menit_sebelum), ...] terurut dari yang paling jauh."""
    with koneksi_db(db_path, write=False) as conn:
        rows = conn.execute("""
            SELECT id, menit_sebelum
            FROM aturan_pengingat
            WHERE npm = ?
            ORDER BY menit_sebelum DESC
        """, (npm,)).fetchall()
    return [(int(r["id"]), int(r["menit_sebelum"])) for r in rows]


def tambah_aturan_pengingat(
    npm: str,
    menit_sebelum: int,
    db_path: Path = DB_PATH,
) -> tuple[bool, str]:
    """Menambahkan titik pengingat H-X custom secara atomik."""
    if not (MIN_REMINDER_MINUTES <= menit_sebelum <= MAX_REMINDER_MINUTES):
        return (
            False,
            f"Waktu pengingat harus antara {MIN_REMINDER_MINUTES} menit hingga 30 hari.",
        )

    try:
        with koneksi_db(db_path, write=True) as conn:
            jumlah = conn.execute(
                "SELECT COUNT(*) AS total FROM aturan_pengingat WHERE npm = ?",
                (npm,),
            ).fetchone()["total"]
            if jumlah >= MAX_REMINDER_RULES_PER_USER:
                return (
                    False,
                    f"Maksimal {MAX_REMINDER_RULES_PER_USER} titik pengingat per akun.",
                )

            conn.execute(
                "INSERT INTO aturan_pengingat (npm, menit_sebelum) VALUES (?, ?)",
                (npm, int(menit_sebelum)),
            )
    except (sqlite3.IntegrityError, DBIntegrityError):
        return False, "Titik pengingat tersebut sudah ada."

    return True, "Titik pengingat ditambahkan."


def hapus_aturan_pengingat(npm: str, aturan_id: int, db_path: Path = DB_PATH) -> None:
    """Menghapus satu titik pengingat milik `npm`."""
    with koneksi_db(db_path, write=True) as conn:
        conn.execute(
            "DELETE FROM aturan_pengingat WHERE id = ? AND npm = ?",
            (aturan_id, npm),
        )


def ambil_semua_pengaturan_aktif(db_path: Path = DB_PATH) -> list[PengaturanNotifikasi]:
    """Mengambil seluruh akun yang mengaktifkan notifikasi otomatis."""
    with koneksi_db(db_path, write=False) as conn:
        rows = conn.execute(
            "SELECT * FROM pengaturan_notifikasi WHERE aktif = 1"
        ).fetchall()
    return [_row_ke_pengaturan(r) for r in rows]


# =====================================================================
# Klaim Notifikasi Atomik (Anti-Duplicate Race) & Log Notifikasi In-App
# =====================================================================

def ambil_peta_riwayat_notifikasi_npm(
    npm: str,
    db_path: Path = DB_PATH,
) -> dict[tuple[str, str], datetime]:
    """
    Mengambil seluruh riwayat notifikasi milik satu NPM dalam 1 query batch
    untuk menghilangkan masalah N+1 query di dalam loop worker.
    """
    with koneksi_db(db_path, write=False) as conn:
        rows = conn.execute("""
            SELECT jadwal_id, kunci_notif, waktu_kirim
            FROM riwayat_notifikasi
            WHERE npm = ?
        """, (npm,)).fetchall()

    peta: dict[tuple[str, str], datetime] = {}
    for row in rows:
        dt = parse_iso_utc(row["waktu_kirim"])
        if dt is not None:
            peta[(row["jadwal_id"], row["kunci_notif"])] = dt
    return peta


def klaim_notifikasi_atomik(
    npm: str,
    jadwal_id: str,
    kunci_notif: str,
    tipe_ui: str,
    judul: str,
    pesan: str,
    ulang_setelah_menit: int = 0,
    waktu: Optional[datetime] = None,
    db_path: Path = DB_PATH,
) -> bool:
    """
    Mengklaim hak kirim notifikasi secara ATOMIK di dalam transaksi `BEGIN IMMEDIATE`
    SEBELUM mengirim pesan keluar (Discord/Toast).

    Cara kerja:
    - Jika `ulang_setelah_menit == 0`: hanya mengembalikan True jika belum pernah ada.
    - Jika `ulang_setelah_menit > 0`: mengembalikan True jika belum pernah ada ATAU
      selisih `(now - waktu_kirim_terakhir) >= ulang_setelah_menit`.
    - Jika klaim berhasil, langsung mencatat `riwayat_notifikasi` dan `log_notifikasi_ui`.
    - Jika 2 worker berpacu di milidetik yang sama, hanya TEPAT 1 worker yang mendapat True!
    """
    now = waktu or datetime.now(timezone.utc)
    stempel = now.isoformat()

    with koneksi_db(db_path, write=True) as conn:
        if getattr(conn, "is_postgres", False):
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(?))",
                (f"notif:{npm}:{jadwal_id}:{kunci_notif}",),
            )
        row = conn.execute("""
            SELECT waktu_kirim FROM riwayat_notifikasi
            WHERE npm = ? AND jadwal_id = ? AND kunci_notif = ?
        """, (npm, jadwal_id, kunci_notif)).fetchone()

        if row is not None:
            if ulang_setelah_menit <= 0:
                return False
            terakhir = parse_iso_utc(row["waktu_kirim"])
            if terakhir is not None and (now - terakhir) < timedelta(minutes=ulang_setelah_menit):
                return False

        conn.execute("""
            INSERT INTO riwayat_notifikasi (npm, jadwal_id, kunci_notif, waktu_kirim)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(npm, jadwal_id, kunci_notif) DO UPDATE SET
                waktu_kirim = excluded.waktu_kirim
        """, (npm, jadwal_id, kunci_notif, stempel))

        conn.execute("""
            INSERT INTO log_notifikasi_ui (npm, tipe, judul, pesan, dibaca, waktu_dibuat)
            VALUES (?, ?, ?, ?, 0, ?)
        """, (npm, tipe_ui, sanitasi_teks(judul, 200), sanitasi_teks(pesan, 500), stempel))
        return True


def catat_log_ui_saja(
    npm: str,
    tipe_ui: str,
    judul: str,
    pesan: str,
    waktu: Optional[datetime] = None,
    db_path: Path = DB_PATH,
) -> None:
    """Mencatat notifikasi informasi (mis. tugas baru / jadwal diubah) ke log in-app."""
    stempel = (waktu or datetime.now(timezone.utc)).isoformat()
    with koneksi_db(db_path, write=True) as conn:
        conn.execute("""
            INSERT INTO log_notifikasi_ui (npm, tipe, judul, pesan, dibaca, waktu_dibuat)
            VALUES (?, ?, ?, ?, 0, ?)
        """, (npm, tipe_ui, sanitasi_teks(judul, 200), sanitasi_teks(pesan, 500), stempel))


def ambil_log_notifikasi_ui(
    npm: str,
    batas: int = 20,
    hanya_belum_dibaca: bool = False,
    db_path: Path = DB_PATH,
) -> list[dict]:
    """Mengambil riwayat notifikasi untuk dashboard Streamlit milik `npm`."""
    with koneksi_db(db_path, write=False) as conn:
        if hanya_belum_dibaca:
            rows = conn.execute("""
                SELECT id, tipe, judul, pesan, dibaca, waktu_dibuat
                FROM log_notifikasi_ui
                WHERE npm = ? AND dibaca = 0
                ORDER BY id DESC
                LIMIT ?
            """, (npm, batas)).fetchall()
        else:
            rows = conn.execute("""
                SELECT id, tipe, judul, pesan, dibaca, waktu_dibuat
                FROM log_notifikasi_ui
                WHERE npm = ?
                ORDER BY id DESC
                LIMIT ?
            """, (npm, batas)).fetchall()

    return [
        {
            "id": int(r["id"]),
            "tipe": r["tipe"],
            "judul": r["judul"],
            "pesan": r["pesan"],
            "dibaca": bool(r["dibaca"]),
            "waktu_dibuat": parse_iso_utc(r["waktu_dibuat"]),
        }
        for r in rows
    ]


def tandai_semua_log_dibaca(npm: str, db_path: Path = DB_PATH) -> None:
    """Menandai seluruh notifikasi in-app milik `npm` sudah dibaca."""
    with koneksi_db(db_path, write=True) as conn:
        conn.execute(
            "UPDATE log_notifikasi_ui SET dibaca = 1 WHERE npm = ? AND dibaca = 0",
            (npm,),
        )
