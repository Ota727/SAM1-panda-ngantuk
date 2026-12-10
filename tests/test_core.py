"""
Suite pengujian otomatis & stress test konkurensi untuk Panda Ngantuk.

Menjalankan pengujian:
    python -m unittest discover -s tests -v

Mencakup pengujian:
1. Keamanan & Input Ekstrem:
   - Penolakan digit Unicode (Arab/superscript) pada NPM & userid.
   - Penolakan path traversal (`/calendar/../login.php`), fragment, duplikat query param.
   - Penolakan Discord Webhook palsu / non-HTTPS / SSRF.
   - Penolakan password raksasa saat login (anti PBKDF2 CPU DoS).
   - Escape Markdown anti-injection / tracking pixel.
   - File `.secret_key` rusak tidak ditimpa diam-diam (anti data loss).
2. Autentikasi, Isolasi NPM, Brute-Force, & Recovery Code:
   - Duplikasi NPM saat registrasi ditolak secara atomik (termasuk balapan multi-thread).
   - Lockout 5x gagal lalu otomatis reset setelah masa tunggu berakhir.
   - Reset kata sandi dengan Recovery Code menaikkan `session_version` (invalidasi sesi lama)
     dan merotasi Recovery Code.
   - Hapus akun permanen (CASCADE).
3. Konkurensi Multi-User & Anti-Duplikat Worker:
   - 8 thread berpacu mendaftarkan NPM yang sama -> tepat 1 menang, 0 database locked.
   - 8 thread worker berpacu memicu notifikasi pada jadwal sama -> TEPAT 1 notifikasi terkirim!
   - Distributed worker lease mencegah 2 worker mengambil tugas bersamaan.
4. Parser .ics & Edge Cases:
   - Line folding, urutan field acak, kuis opens+closes, tahun ekstrem (0001/9999),
     batas 1.000 event per file, serta berkas korup.
5. Mesin Notifikasi:
   - Kuis malam sedang berjalan + pengulangan + status selesai.
   - Quiet Hours menahan milestone tugas rutin, tetapi kuis sedang berjalan tetap menembus.
   - Pratinjau jadwal notifikasi berikutnya & retensi pembersihan log lama.
"""

import contextlib
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.background_service import (
    aktifkan_notifikasi_background,
    baca_pid_worker_aktif,
    cek_status_background_lokal,
)
from src.calendar_sync import parse_kalender_ics
from src.config import DB_PATH, WIB, ambil_database_url
from src.database import (
    DBIntegrityError,
    _KoneksiPostgres,
    _terjemahkan_sql_postgres,
    ambil_aturan_pengingat,
    ambil_jadwal_user,
    ambil_log_notifikasi_ui,
    ambil_url_scele_terdekripsi,
    autentikasi_akun,
    bersihkan_data_kedaluwarsa,
    buat_token_sesi_persisten,
    cabut_token_sesi_persisten,
    daftar_akun,
    edit_jadwal_manual,
    hapus_akun_permanen,
    inisialisasi_db,
    label_backend_db,
    lepas_lease_worker,
    pakai_postgres,
    peroleh_lease_worker,
    reset_password_dengan_recovery_code,
    simpan_pengaturan_notifikasi,
    sinkronkan_jadwal_sumber,
    tambah_aturan_pengingat,
    tambah_jadwal_manual,
    ubah_password,
    ubah_status_selesai,
    validasi_token_sesi_persisten,
    verifikasi_sesi_aktif,
)
from src.models import (
    JadwalItem,
    PengaturanNotifikasi,
    daftar_opsi_matkul_prodi,
    format_waktu_wib,
    hitung_notifikasi_berikutnya,
    label_matkul_dari_kategori,
)
from src.notifier import cek_dan_kirim_notifikasi
from src.pdf_kelas import jadwal_beda_kelas
from src.theme import (
    ambil_css_utama,
    render_auth_header_html,
    render_background_strip_html,
    render_live_quiz_banner_html,
    render_notification_log_html,
    render_schedule_row_html,
    render_topbar_html,
)
from src.security import (
    dekripsi_rahasia,
    enkripsi_rahasia,
    escape_markdown,
    hash_password,
    validasi_npm,
    validasi_password,
    validasi_url_discord_webhook,
    validasi_url_scele,
    verifikasi_password,
)


CONTOH_URL_A = (
    "https://scele.cs.ui.ac.id/calendar/export_execute.php"
    "?userid=12345&authtoken=abcdef1234567890&preset_what=all&preset_time=recentupcoming"
)
CONTOH_URL_B = (
    "https://scele.cs.ui.ac.id/calendar/export_execute.php"
    "?userid=67890&authtoken=fedcba0987654321&preset_what=all&preset_time=recentupcoming"
)
CONTOH_WEBHOOK = (
    "https://discord.com/api/webhooks/123456789012345678/"
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
)


class TestSecurityHardening(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.key_path = Path(self.tmpdir.name) / ".secret_key"

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_validasi_npm_tolak_unicode_dan_injeksi(self):
        self.assertTrue(validasi_npm("2606123456")[0])
        self.assertFalse(validasi_npm("")[0])
        self.assertFalse(validasi_npm("2606ABC456")[0])
        self.assertFalse(validasi_npm("12345")[0])
        # Digit Arab-Indic & superscript Unicode WAJIB ditolak
        self.assertFalse(validasi_npm("٢٦٠٦١٢٣٤٥٦")[0])
        self.assertFalse(validasi_npm("²³⁴⁵⁶⁷⁸⁹⁰¹")[0])
        self.assertFalse(validasi_npm("2606123456; DROP TABLE jadwal;")[0])

    def test_validasi_password_dan_hash(self):
        self.assertFalse(validasi_password("123")[0])
        self.assertFalse(validasi_password("      ")[0])
        self.assertFalse(validasi_password("a" * 65)[0])
        self.assertTrue(validasi_password("rahasia123")[0])

        salt1, h1 = hash_password("rahasia123")
        salt2, h2 = hash_password("rahasia123")
        self.assertNotEqual(salt1, salt2)
        self.assertNotEqual(h1, h2)
        self.assertTrue(verifikasi_password("rahasia123", salt1, h1))
        self.assertFalse(verifikasi_password("salah123", salt1, h1))

    def test_validasi_url_scele_anti_ssrf_dan_path_traversal(self):
        self.assertTrue(validasi_url_scele(CONTOH_URL_A)[0])

        url_berbahaya = [
            "http://scele.cs.ui.ac.id/calendar/export_execute.php?userid=1&authtoken=12345678",
            "https://scele.cs.ui.ac.id.evil.com/calendar/export_execute.php?userid=1&authtoken=12345678",
            "https://user:pass@scele.cs.ui.ac.id/calendar/export_execute.php?userid=1&authtoken=12345678",
            "https://scele.cs.ui.ac.id:8443/calendar/export_execute.php?userid=1&authtoken=12345678",
            "https://127.0.0.1/calendar/export_execute.php?userid=1&authtoken=12345678",
            "file:///etc/passwd",
            # Celah path traversal yang sebelumnya bisa lolos startswith+endswith:
            "https://scele.cs.ui.ac.id/calendar/../login/index.php?userid=123&authtoken=12345678",
            "https://scele.cs.ui.ac.id/calendar/other.php?userid=123&authtoken=12345678",
            # Fragment & duplikat parameter & digit Unicode:
            "https://scele.cs.ui.ac.id/calendar/export_execute.php?userid=123&authtoken=12345678#frag",
            "https://scele.cs.ui.ac.id/calendar/export_execute.php?userid=123&userid=456&authtoken=12345678",
            "https://scele.cs.ui.ac.id/calendar/export_execute.php?userid=١٢٣&authtoken=12345678",
            "https://scele.cs.ui.ac.id/calendar/export_execute.php?userid=123&authtoken=pendek",
        ]
        for u in url_berbahaya:
            self.assertFalse(validasi_url_scele(u)[0], f"Harusnya ditolak: {u}")

    def test_validasi_discord_webhook(self):
        self.assertTrue(validasi_url_discord_webhook("")[0])
        self.assertTrue(validasi_url_discord_webhook(CONTOH_WEBHOOK)[0])
        self.assertFalse(validasi_url_discord_webhook("http://discord.com/api/webhooks/123456789012345678/" + "a" * 40)[0])
        self.assertFalse(validasi_url_discord_webhook("https://evil.com/api/webhooks/123456789012345678/" + "a" * 40)[0])
        self.assertFalse(validasi_url_discord_webhook(CONTOH_WEBHOOK + "?wait=true")[0])

    def test_enkripsi_deteksi_tamper_dan_tolak_timpa_kunci_rusak(self):
        terenkripsi = enkripsi_rahasia(CONTOH_URL_A, self.key_path)
        self.assertNotIn("authtoken", terenkripsi)
        self.assertEqual(dekripsi_rahasia(terenkripsi, self.key_path), CONTOH_URL_A)

        rusak = terenkripsi[:-1] + ("A" if terenkripsi[-1] != "A" else "B")
        with self.assertRaises(ValueError):
            dekripsi_rahasia(rusak, self.key_path)

        # Jika file .secret_key korup, WAJIB lempar RuntimeError dan JANGAN ditimpa diam-diam!
        self.key_path.write_text("bukan-hex-rusak", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            enkripsi_rahasia("tes", self.key_path)
        self.assertEqual(self.key_path.read_text(encoding="utf-8"), "bukan-hex-rusak")

    def test_escape_markdown(self):
        berbahaya = "![pixel](https://evil.com/p.png) **tebal** [klik](https://x.com)"
        aman = escape_markdown(berbahaya)
        self.assertIn(r"\!\[pixel\]", aman)
        self.assertIn(r"\*\*tebal\*\*", aman)

    def test_komponen_html_theme_bebas_xss(self):
        """Seluruh helper HTML di src/theme.py wajib meng-escape payload XSS."""
        now = datetime(2026, 12, 8, 12, 40, tzinfo=timezone.utc)
        xss_judul = '<script>alert("xss")</script><img src=x onerror=alert(1)>'
        xss_kat = '"><svg onload=alert(1)>'
        item = JadwalItem(
            jadwal_id="Kuis::XSS::1",
            jenis="Kuis",
            nama=xss_judul,
            kategori=xss_kat,
            waktu_mulai=now - timedelta(minutes=10),
            waktu_selesai=now + timedelta(minutes=20),
        )

        topbar_html = render_topbar_html("2606123456", xss_kat, True, False, "19:40 WIB", backend_db="Neon PostgreSQL")
        auth_html = render_auth_header_html()
        potongan_tanpa_img = [
            render_live_quiz_banner_html(item, now),
            render_notification_log_html(xss_judul, xss_kat, "19:40 WIB", "kuis_berjalan", False),
            render_background_strip_html(False, None, False, True),
        ]
        potongan_dengan_img = [
            render_schedule_row_html(item, now, (now + timedelta(minutes=5), xss_kat)),
            render_schedule_row_html(item, now, None),  # Tanpa notif_berikutnya -> tidak boleh jadi code block!
        ]
        for frag in potongan_tanpa_img:
            self.assertNotIn("<img ", frag)

        for frag in potongan_tanpa_img + potongan_dengan_img + [topbar_html, auth_html]:
            self.assertNotIn("<script>", frag)
            self.assertNotIn("<img src=x", frag)
            self.assertNotIn("<svg ", frag)
            self.assertNotIn("\n\n", frag)
            for baris in frag.splitlines():
                self.assertFalse(baris.startswith("    "), f"Baris berindentasi 4 spasi rawan code block: {baris!r}")
        self.assertIn("&lt;", potongan_tanpa_img[0])

        # Identitas resmi Makara Fasilkom UI tertanam pada header & halaman login
        for hdr in (topbar_html, auth_html):
            self.assertIn("data:image/png;base64,", hdr)
            self.assertIn("pn-fsk-vbar", hdr)
            self.assertIn("Fakultas Ilmu Komputer", hdr)
        self.assertIn("2606123456", topbar_html)
        self.assertIn("Sync: 19:40 WIB", topbar_html)
        self.assertNotIn("Lokal", topbar_html)
        self.assertNotIn("Worker aktif", topbar_html)
        self.assertNotIn("DB: Neon PostgreSQL", topbar_html)

        # Pastikan palet Fasilkom UI, guard input putih terang, & CSS responsif HP (<= 640px) tersedia
        css = ambil_css_utama(mode_auth=False)
        self.assertIn("#070C9B", css)
        self.assertIn("#E11D1D", css)
        self.assertIn("color-scheme: light !important", css)
        self.assertIn("background-color: #FFFFFF !important", css)
        self.assertIn("@media (max-width: 640px)", css)
        self.assertIn("font-size: 16px !important", css)
        self.assertIn("overflow-x: auto", css)

    def test_background_service_aman_dan_render_banner(self):
        """Pengendali background memvalidasi PID, menghormati SERVER_MODE, & render aman."""
        # PID file tidak ada -> None
        self.assertIsNone(baca_pid_worker_aktif(Path(self.tmpdir.name) / "tidak_ada.pid"))

        # PID file berisi teks rusak -> tidak crash, kembali None
        pid_rusak = Path(self.tmpdir.name) / "rusak.pid"
        pid_rusak.write_text("bukan-angka", encoding="utf-8")
        self.assertIsNone(baca_pid_worker_aktif(pid_rusak))

        # Simulasi SERVER_MODE=True: tombol background lokal WAJIB ditolak demi keamanan server
        import src.background_service as bg_mod

        asli = bg_mod.SERVER_MODE
        try:
            bg_mod.SERVER_MODE = True
            self.assertFalse(cek_status_background_lokal(cek_autostart=False)["didukung"])
            ok, msg = aktifkan_notifikasi_background(pasang_autostart=False)
            self.assertFalse(ok)
            self.assertIn("Discord Webhook", msg)
        finally:
            bg_mod.SERVER_MODE = asli

        # Render HTML untuk ketiga state (belum aktif, aktif, server/non-Windows)
        html_idle = render_background_strip_html(False, None, False, True)
        html_aktif = render_background_strip_html(True, 12345, True, True)
        html_srv = render_background_strip_html(False, None, False, False)
        self.assertIn("tanpa perlu membuka website", html_idle)
        self.assertIn("PID 12345", html_aktif)
        self.assertIn("Discord Webhook", html_srv)


class TestAutentikasiDanRecovery(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test.db"
        self.key_path = Path(self.tmpdir.name) / ".secret_key"
        inisialisasi_db(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_isolasi_npm_lockout_reset_dan_recovery_code(self):
        ok, _, rec_code = daftar_akun(
            npm="2606111111",
            password="passwordA",
            prodi="IK",
            kelas={"Kalkulus 1": "Kalk 1 - E"},
            url_scele=CONTOH_URL_A,
            terverifikasi_scele=True,
            db_path=self.db_path,
            key_path=self.key_path,
        )
        self.assertTrue(ok)
        self.assertIsNotNone(rec_code)

        # URL tidak tersimpan plaintext
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            raw_url = conn.execute(
                "SELECT url_terenkripsi FROM akun_mahasiswa WHERE npm = '2606111111'"
            ).fetchone()[0]
        self.assertNotIn("abcdef1234567890", raw_url)
        self.assertEqual(
            ambil_url_scele_terdekripsi("2606111111", self.db_path, self.key_path),
            CONTOH_URL_A,
        )

        # Password raksasa saat login langsung ditolak cepat (anti-CPU DoS)
        ok_dos, _, _ = autentikasi_akun("2606111111", "x" * 50000, db_path=self.db_path)
        self.assertFalse(ok_dos)

        # Duplikasi NPM & duplikasi URL ditolak
        ok_dup_npm, _, _ = daftar_akun(
            "2606111111", "lain123", "SI", {}, None, False, self.db_path, self.key_path
        )
        self.assertFalse(ok_dup_npm)
        ok_dup_url, _, _ = daftar_akun(
            "2606222222", "lain123", "SI", {}, CONTOH_URL_A, True, self.db_path, self.key_path
        )
        self.assertFalse(ok_dup_url)

        # 5x salah -> lockout
        t0 = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        for _ in range(4):
            sukses, _, _ = autentikasi_akun("2606111111", "salah1", t0, self.db_path)
            self.assertFalse(sukses)
        sukses5, pesan5, _ = autentikasi_akun("2606111111", "salah1", t0, self.db_path)
        self.assertFalse(sukses5)
        self.assertIn("dikunci", pesan5.lower())

        # Setelah 6 menit (masa kunci selesai), 1x salah TIDAK boleh langsung mengunci lagi!
        t_lewat = t0 + timedelta(minutes=6)
        sukses_after, pesan_after, _ = autentikasi_akun("2606111111", "salah1", t_lewat, self.db_path)
        self.assertFalse(sukses_after)
        self.assertNotIn("dikunci", pesan_after.lower())

        # Login benar berhasil dan dapat session_version = 1
        ok_login, _, versi1 = autentikasi_akun("2606111111", "passwordA", t_lewat, self.db_path)
        self.assertTrue(ok_login)
        self.assertEqual(versi1, 1)
        self.assertTrue(verifikasi_sesi_aktif("2606111111", versi1, self.db_path))

        # Reset password memakai Recovery Code -> session_version naik & kode lama hangus!
        ok_res, _, rec_baru = reset_password_dengan_recovery_code(
            "2606111111", rec_code, "sandiBaru99", t_lewat, self.db_path
        )
        self.assertTrue(ok_res)
        self.assertIsNotNone(rec_baru)
        self.assertNotEqual(rec_code, rec_baru)
        self.assertFalse(verifikasi_sesi_aktif("2606111111", versi1, self.db_path))

        # Recovery code lama tidak bisa dipakai ulang
        ok_reuse, _, _ = reset_password_dengan_recovery_code(
            "2606111111", rec_code, "sandiLain88", t_lewat, self.db_path
        )
        self.assertFalse(ok_reuse)

        # Hapus akun permanen
        ok_del, _ = hapus_akun_permanen("2606111111", "sandiBaru99", self.db_path)
        self.assertTrue(ok_del)
        self.assertFalse(verifikasi_sesi_aktif("2606111111", 2, self.db_path))

    def test_sesi_persisten_login_sekali_dan_cabut_saat_logout_atau_ganti_sandi(self):
        ok, _, _ = daftar_akun(
            "2606555555", "sandi555", "IK", {}, db_path=self.db_path, key_path=self.key_path
        )
        self.assertTrue(ok)

        t0 = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        token = buat_token_sesi_persisten("2606555555", 1, hari_berlaku=30, sekarang=t0, db_path=self.db_path)

        # Token mentah tidak tersimpan di SQLite (hanya hash SHA-256)
        with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
            row_hash = conn.execute(
                "SELECT token_hash FROM sesi_login WHERE npm = '2606555555'"
            ).fetchone()[0]
        self.assertNotEqual(row_hash, token)

        # Hari ke-10 masih sah -> otomatis login tanpa ketik sandi lagi
        self.assertEqual(
            validasi_token_sesi_persisten(token, t0 + timedelta(days=10), self.db_path),
            ("2606555555", 1),
        )
        # Hari ke-31 kedaluwarsa -> otomatis ditolak
        self.assertIsNone(
            validasi_token_sesi_persisten(token, t0 + timedelta(days=31), self.db_path)
        )

        # Token baru langsung hangus saat user klik Keluar (cabut)
        token2 = buat_token_sesi_persisten("2606555555", 1, hari_berlaku=30, sekarang=t0, db_path=self.db_path)
        cabut_token_sesi_persisten(token2, self.db_path)
        self.assertIsNone(validasi_token_sesi_persisten(token2, t0, self.db_path))

        # Token baru langsung hangus saat ganti kata sandi!
        token3 = buat_token_sesi_persisten("2606555555", 1, hari_berlaku=30, sekarang=t0, db_path=self.db_path)
        ok_chg, _, _ = ubah_password("2606555555", "sandi555", "sandiBaru777", self.db_path)
        self.assertTrue(ok_chg)
        self.assertIsNone(validasi_token_sesi_persisten(token3, t0, self.db_path))

    def test_migrasi_skema_database_lama(self):
        legacy_db = Path(self.tmpdir.name) / "legacy.db"
        with contextlib.closing(sqlite3.connect(legacy_db)) as conn:
            with conn:
                conn.execute("""
                    CREATE TABLE jadwal (
                        npm TEXT NOT NULL,
                        jenis TEXT NOT NULL,
                        nama TEXT NOT NULL,
                        kategori TEXT NOT NULL,
                        tanggal TEXT NOT NULL
                    )
                """)
                conn.execute(
                    "INSERT INTO jadwal VALUES ('2606111111', 'Tugas', 'TP 1', 'DDP1', 'DTSTART:20261210T120000Z')"
                )

        inisialisasi_db(legacy_db)
        with contextlib.closing(sqlite3.connect(legacy_db)) as conn:
            kolom = {r[1] for r in conn.execute("PRAGMA table_info(jadwal)").fetchall()}
        self.assertIn("jadwal_id", kolom)
        self.assertIn("waktu_mulai", kolom)
        self.assertIn("waktu_selesai", kolom)

    def test_adapter_neon_postgresql_dan_fallback_sqlite(self):
        """Memastikan penerjemahan SQL, isolasi db_path uji, dan konversi IntegrityError Postgres aman."""
        # 1. Translasi placeholder ? -> %s tanpa merusak literal string '...' maupun '%'
        sql_uji = "SELECT 'a?b''c', '100%' FROM jadwal WHERE npm = ? AND sumber = 'manual' AND nama != ?"
        self.assertEqual(
            _terjemahkan_sql_postgres(sql_uji),
            "SELECT 'a?b''c', '100%%' FROM jadwal WHERE npm = %s AND sumber = 'manual' AND nama != %s",
        )

        # 2. Normalisasi postgres:// -> postgresql:// & isolasi db_path khusus unit test
        lama_url = os.environ.get("DATABASE_URL")
        try:
            os.environ["DATABASE_URL"] = "postgres://neondb_owner:pass@ep-demo.aws.neon.tech/neondb?sslmode=require"
            self.assertTrue(ambil_database_url().startswith("postgresql://"))
            self.assertTrue(pakai_postgres(DB_PATH))
            self.assertEqual(label_backend_db(DB_PATH), "Neon PostgreSQL")
            # db_path temp WAJIB tetap memakai SQLite agar unit test tidak menyentuh Neon!
            self.assertFalse(pakai_postgres(self.db_path))
            self.assertEqual(label_backend_db(self.db_path), "SQLite")
        finally:
            if lama_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = lama_url

        # 3. Mock _KoneksiPostgres mengonversi IntegrityError driver -> DBIntegrityError & menutup cursor
        class _FakeIntegrityError(Exception):
            pass

        class _FakeCursor:
            def __init__(self, fail: bool = False):
                self.fail = fail
                self.closed = False
                self.last_sql = ""
                self.last_params = None

            def execute(self, sql, params=None):
                self.last_sql = sql
                self.last_params = params
                if self.fail:
                    raise _FakeIntegrityError("duplicate key")

            def close(self):
                self.closed = True

        class _FakeRawConn:
            def __init__(self):
                self.cursors = []
                self.closed = False
                self.next_fail = False

            def cursor(self):
                c = _FakeCursor(fail=self.next_fail)
                self.cursors.append(c)
                return c

            def commit(self):
                pass

            def rollback(self):
                pass

            def close(self):
                self.closed = True

        raw = _FakeRawConn()
        pg_conn = _KoneksiPostgres(raw, _FakeIntegrityError)
        cur_ok = pg_conn.execute("SELECT * FROM akun_mahasiswa WHERE npm = ?", ("2606111111",))
        self.assertEqual(cur_ok.last_sql, "SELECT * FROM akun_mahasiswa WHERE npm = %s")
        self.assertEqual(cur_ok.last_params, ("2606111111",))

        raw.next_fail = True
        with self.assertRaises(DBIntegrityError):
            pg_conn.execute("INSERT INTO akun_mahasiswa (npm) VALUES (?)", ("2606111111",))

        pg_conn.close()
        self.assertTrue(raw.closed)
        self.assertTrue(all(c.closed for c in raw.cursors))


class TestKonkurensiMultiUser(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "concurrent.db"
        self.key_path = Path(self.tmpdir.name) / ".secret_key"
        inisialisasi_db(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_registrasi_npm_sama_serentak_hanya_satu_menang(self):
        """Simulasi 8 user bersamaan mendaftarkan NPM identik -> tepat 1 sukses, 0 crash DB."""
        def coba_daftar(i: int) -> bool:
            ok, _, _ = daftar_akun(
                npm="2606777777",
                password=f"sandi{i:04d}",
                prodi="IK",
                kelas={},
                db_path=self.db_path,
                key_path=self.key_path,
            )
            return ok

        with ThreadPoolExecutor(max_workers=8) as pool:
            hasil = list(pool.map(coba_daftar, range(8)))

        self.assertEqual(sum(hasil), 1)

    def test_worker_serentak_tidak_kirim_notifikasi_ganda(self):
        """Simulasi 8 proses worker berpacu pada jadwal kuis berjalan -> TEPAT 1 toast terkirim!"""
        ok, _, _ = daftar_akun(
            "2606888888", "pass8888", "IK", {}, db_path=self.db_path, key_path=self.key_path
        )
        self.assertTrue(ok)

        mulai = datetime(2026, 12, 8, 19, 30, tzinfo=WIB).astimezone(timezone.utc)
        tutup = datetime(2026, 12, 8, 20, 0, tzinfo=WIB).astimezone(timezone.utc)
        kuis = JadwalItem("Kuis::DDP1::Kuis Race", "Kuis", "Kuis Race", "DDP 1", tutup, mulai)
        sinkronkan_jadwal_sumber("2606888888", [kuis], "scele", db_path=self.db_path)

        t_live = datetime(2026, 12, 8, 19, 32, tzinfo=WIB).astimezone(timezone.utc)
        lock_list = threading.Lock()
        terkirim_semua: list[str] = []

        def mock_send(judul: str, pesan: str) -> bool:
            with lock_list:
                terkirim_semua.append(judul)
            return True

        def jalankan_worker(_: int) -> int:
            res = cek_dan_kirim_notifikasi(t_live, self.db_path, mock_send, self.key_path)
            return len(res)

        with ThreadPoolExecutor(max_workers=8) as pool:
            counts = list(pool.map(jalankan_worker, range(8)))

        self.assertEqual(sum(counts), 1)
        self.assertEqual(len(terkirim_semua), 1)

    def test_distributed_worker_lease(self):
        now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        self.assertTrue(peroleh_lease_worker("job_sync", "worker-A", 60, now, self.db_path))
        # Worker B gagal mengambil lease selama belum kedaluwarsa
        self.assertFalse(peroleh_lease_worker("job_sync", "worker-B", 60, now + timedelta(seconds=30), self.db_path))
        # Setelah Worker A melepas lease, Worker B langsung bisa mengambilnya
        lepas_lease_worker("job_sync", "worker-A", self.db_path)
        self.assertTrue(peroleh_lease_worker("job_sync", "worker-B", 60, now + timedelta(seconds=31), self.db_path))


class TestFilterKelasDanParserICS(unittest.TestCase):
    def test_filter_kelas_aman_untuk_ai_none_dan_kuis(self):
        kelas_ik = {"Kalkulus 1": "Kalk 1 - E", "MD 1": "MD 1 - A"}
        self.assertTrue(jadwal_beda_kelas("Kuis 2 [Kelas G]", "Kalkulus_1-GSL2027", kelas_ik))
        self.assertFalse(jadwal_beda_kelas("Kuis 2 [Kelas E]", "Kalkulus_1-GSL2027", kelas_ik))
        self.assertFalse(jadwal_beda_kelas("Tugas Umum", "Kalkulus_1-GSL2027", kelas_ik))

        kelas_ai = {"DDP 1": "DDP 1 - G", "Kalkulus 1": None}
        self.assertFalse(jadwal_beda_kelas("PR 1 (Kelas A)", "Kalkulus_1-GSL2027", kelas_ai))

        # Pemetaan kode SCELE (termasuk DDP_1A-GSL2027) & opsi lengkap matkul IK
        self.assertEqual(label_matkul_dari_kategori("DDP_1A-GSL2027"), "DDP 1")
        self.assertEqual(label_matkul_dari_kategori("MatDis_1-GSL2027"), "Matematika Diskret 1 (MD 1)")
        self.assertEqual(label_matkul_dari_kategori("2026-GSL-PSD"), "Pengantar Sistem Digital (PSD)")
        self.assertTrue(jadwal_beda_kelas("Lab [Kelas B]", "DDP_1A-GSL2027", {"DDP 1": "DDP 1 - A"}))

        now = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        contoh_aktif = [
            JadwalItem("1", "Tugas", "TP", "DDP_1A-GSL2027", now + timedelta(days=1)),
            JadwalItem("2", "Tugas", "Essay", "MPK_Inggris-GSL2027", now + timedelta(days=2)),
        ]
        opsi_ik = daftar_opsi_matkul_prodi("IK", contoh_aktif)
        self.assertEqual(
            opsi_ik,
            [
                "Semua",
                "DDP 1",
                "Kalkulus 1",
                "Matematika Diskret 1 (MD 1)",
                "Pengantar Sistem Digital (PSD)",
                "MPK_Inggris-GSL2027",
            ],
        )

    def test_parse_ics_edge_cases_dan_tahun_ekstrem(self):
        sekarang = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
        ics = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "BEGIN:VEVENT\r\n"
            "DTSTART:20261210T100000Z\r\n"
            "CATEGORIES:DDP1-GSL2027\r\n"
            "SUMMARY:Tugas Pemrograman Akhir Sangat Panjang Sekali\r\n"
            "  is due\r\n"
            "END:VEVENT\r\n"
            "BEGIN:VEVENT\r\n"
            "SUMMARY:Event Tahun 9999 Overflow is due\r\n"
            "DTSTART:99991231T235900Z\r\n"
            "END:VEVENT\r\n"
            "BEGIN:VEVENT\r\n"
            "SUMMARY:Kuis Malam [Kelas G] opens\r\n"
            "DTSTART:20261208T123000Z\r\n"
            "CATEGORIES:Kalkulus_1-GSL2027\r\n"
            "END:VEVENT\r\n"
            "BEGIN:VEVENT\r\n"
            "SUMMARY:Kuis Malam [Kelas E] opens\r\n"
            "DTSTART:20261208T123000Z\r\n"
            "CATEGORIES:Kalkulus_1-GSL2027\r\n"
            "END:VEVENT\r\n"
            "BEGIN:VEVENT\r\n"
            "SUMMARY:Kuis Malam [Kelas E] closes\r\n"
            "DTSTART:20261208T130000Z\r\n"
            "CATEGORIES:Kalkulus_1-GSL2027\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )

        kelas_user = {"Kalkulus 1": "Kalk 1 - E", "DDP 1": "DDP 1 - E"}
        items, ringkasan = parse_kalender_ics(ics, kelas_mahasiswa=kelas_user, sekarang=sekarang)

        self.assertEqual(ringkasan.tugas_aktif, 1)
        self.assertEqual(ringkasan.kuis_aktif, 1)
        self.assertEqual(ringkasan.disembunyikan_beda_kelas, 1)
        self.assertGreaterEqual(ringkasan.dilewati_rusak, 1)  # Event tahun 9999 ditolak aman

        # Format waktu tahun 9999 tidak boleh crash OverflowError
        self.assertIsInstance(format_waktu_wib(datetime(9999, 12, 31, 23, 59, tzinfo=timezone.utc)), str)

        with self.assertRaises(ValueError):
            parse_kalender_ics("<html>Bukan kalender</html>")


class TestMesinNotifikasiDanQuietHours(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "notif.db"
        self.key_path = Path(self.tmpdir.name) / ".secret_key"
        inisialisasi_db(self.db_path)

        ok, _, _ = daftar_akun(
            npm="2606999999",
            password="passkuat99",
            prodi="IK",
            kelas={"DDP 1": "DDP 1 - A"},
            url_scele=CONTOH_URL_B,
            terverifikasi_scele=True,
            db_path=self.db_path,
            key_path=self.key_path,
        )
        self.assertTrue(ok)
        self.terkirim_mock: list[tuple[str, str]] = []

    def tearDown(self):
        self.tmpdir.cleanup()

    def _kirim_palsu(self, judul: str, pesan: str) -> bool:
        self.terkirim_mock.append((judul, pesan))
        return True

    def test_kuis_malam_quiet_hours_dan_pengulangan(self):
        # Kuis malam mulai 23:15 WIB, tutup 23:45 WIB (di dalam Quiet Hours 23:00-06:00 WIB)
        mulai = datetime(2026, 12, 8, 23, 15, tzinfo=WIB).astimezone(timezone.utc)
        tutup = datetime(2026, 12, 8, 23, 45, tzinfo=WIB).astimezone(timezone.utc)
        tugas_tenggat = datetime(2026, 12, 9, 1, 0, tzinfo=WIB).astimezone(timezone.utc)

        kuis = JadwalItem("Kuis::DDP1::Kuis Larut", "Kuis", "Kuis Larut", "DDP 1", tutup, mulai)
        tugas = JadwalItem("Tugas::DDP1::Tugas Rutin", "Tugas", "Tugas Rutin", "DDP 1", tugas_tenggat)
        sinkronkan_jadwal_sumber("2606999999", [kuis, tugas], "scele", db_path=self.db_path)

        peng = PengaturanNotifikasi(
            npm="2606999999",
            aktif=True,
            notif_kuis_berjalan=True,
            ulang_kuis_menit=10,
            notif_sebelum_kuis_menit=15,
            quiet_hours_aktif=True,
            quiet_start_jam=23,
            quiet_end_jam=6,
            kuis_tembus_quiet=True,
        )
        simpan_pengaturan_notifikasi(peng, self.db_path)

        # Jam 23:20 WIB: Quiet Hours aktif -> Tugas rutin DITAHAN, tapi Kuis Sedang Berjalan TEMBUS!
        t_2320 = datetime(2026, 12, 8, 23, 20, tzinfo=WIB).astimezone(timezone.utc)
        res = cek_dan_kirim_notifikasi(t_2320, self.db_path, self._kirim_palsu, self.key_path)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["tipe"], "kuis_berjalan")

        # 5 menit kemudian (23:25 WIB) -> belum 10 menit, tidak spam
        res2 = cek_dan_kirim_notifikasi(t_2320 + timedelta(minutes=5), self.db_path, self._kirim_palsu, self.key_path)
        self.assertEqual(len(res2), 0)

        # 12 menit kemudian (23:32 WIB) -> kirim ulang kuis sedang berjalan
        res3 = cek_dan_kirim_notifikasi(t_2320 + timedelta(minutes=12), self.db_path, self._kirim_palsu, self.key_path)
        self.assertEqual(len(res3), 1)
        self.assertEqual(res3[0]["tipe"], "kuis_berjalan")

        # Tandai selesai -> tidak kirim lagi
        ubah_status_selesai("2606999999", kuis.jadwal_id, True, self.db_path)
        res4 = cek_dan_kirim_notifikasi(t_2320 + timedelta(minutes=23), self.db_path, self._kirim_palsu, self.key_path)
        self.assertEqual(len(res4), 0)

    def test_milestone_anti_banjir_edit_manual_pratinjau_dan_retensi(self):
        ok_add, _ = tambah_aturan_pengingat("2606999999", 45, self.db_path)  # H-45 menit!
        self.assertTrue(ok_add)
        aturan = [m for _, m in ambil_aturan_pengingat("2606999999", self.db_path)]
        self.assertIn(45, aturan)

        deadline = datetime(2026, 12, 12, 23, 59, tzinfo=WIB).astimezone(timezone.utc)
        tugas = JadwalItem("Tugas::DDP1::Lab 8", "Tugas", "Lab 8", "DDP 1", deadline)
        sinkronkan_jadwal_sumber("2606999999", [tugas], "scele", db_path=self.db_path)

        # Uji pratinjau notifikasi berikutnya (saat H-5 hari -> terdekat adalah H-3 hari)
        peng = PengaturanNotifikasi(npm="2606999999", aktif=True)
        prev = hitung_notifikasi_berikutnya(tugas, aturan, peng, deadline - timedelta(days=5))
        self.assertIsNotNone(prev)
        self.assertEqual(prev[1], "H-3 hari")

        # Laptop baru nyala saat sisa 2 jam -> kirim 1 notif terdekat (H-3 jam), tidak banjir
        t_2jam = deadline - timedelta(hours=2)
        res1 = cek_dan_kirim_notifikasi(t_2jam, self.db_path, self._kirim_palsu, self.key_path)
        self.assertEqual(len(res1), 1)
        self.assertIn("Saatnya Cek Final", res1[0]["judul"])
        self.assertNotIn("H-", res1[0]["judul"])

        # Masuk H-45 menit (< 24 jam) -> terkirim tanpa label H-X di judul
        res2 = cek_dan_kirim_notifikasi(deadline - timedelta(minutes=40), self.db_path, self._kirim_palsu, self.key_path)
        self.assertEqual(len(res2), 1)
        self.assertIn("Lab 8", res2[0]["judul"])
        self.assertNotIn("H-", res2[0]["judul"])

        # Edit jadwal manual
        manual = JadwalItem("Manual::Tugas::Umum::Belajar", "Tugas", "Belajar", "Umum", deadline, sumber="manual")
        ok_m, _ = tambah_jadwal_manual("2606999999", manual, self.db_path)
        self.assertTrue(ok_m)
        ok_ed, _ = edit_jadwal_manual("2606999999", manual.jadwal_id, "Belajar UAS", "DDP 1", None, deadline + timedelta(days=1), self.db_path)
        self.assertTrue(ok_ed)

        # Retensi data kedaluwarsa membersihkan log > 30 hari
        bersih = bersihkan_data_kedaluwarsa(deadline + timedelta(days=90), self.db_path)
        self.assertGreaterEqual(bersih["log_dihapus"], 2)
        self.assertEqual(len(ambil_log_notifikasi_ui("2606999999", db_path=self.db_path)), 0)


if __name__ == "__main__":
    unittest.main()
