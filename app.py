"""
Antarmuka utama Streamlit untuk aplikasi Panda Ngantuk
(Deadline Notifier & Pemantau Kuis SCELE Fasilkom UI).

Desain mengikuti pedoman `pbakaus/impeccable` (Mode: Operate) dengan Template
Resmi Fasilkom UI (lihat `DESIGN.md` dan `src/theme.py`).

Jalankan secara lokal:
    streamlit run app.py

Jalankan di server multi-user:
    PANDA_SERVER_MODE=1 PANDA_SECRET_KEY=<64_hex_chars> streamlit run app.py
"""

import csv
import io
import json
import os
import secrets
from datetime import date, datetime, timedelta, timezone
from src.theme import _rapikan_html

import streamlit as st
import streamlit.components.v1 as components

from src.background_service import (
    aktifkan_notifikasi_background,
    cek_status_background_lokal,
    matikan_notifikasi_background,
)
from src.calendar_sync import (
    ambil_ics_dari_url,
    parse_kalender_ics,
    sinkronkan_akun_dari_scele,
)
from src.config import (
    BASE_DIR,
    DB_PATH,
    DEFAULT_WORKER_POLL_SECONDS,
    KELAS_DEFAULT_AI,
    LOCAL_SESSION_PATH,
    MATKUL_PER_PRODI,
    MAX_ICS_SIZE_BYTES,
    MAX_PASSWORD_LENGTH,
    MAX_REPEAT_INTERVAL_MINUTES,
    MAX_VALID_YEAR,
    MIN_VALID_YEAR,
    PERSISTENT_SESSION_DAYS,
    SERVER_MODE,
    SESSION_COOKIE_NAME,
    SESSION_IDLE_TIMEOUT_MINUTES,
    WIB,
)
from src.database import (
    akun_sudah_terdaftar,
    ambil_aturan_pengingat,
    ambil_discord_webhook_terdekripsi,
    ambil_jadwal_user,
    ambil_log_notifikasi_ui,
    ambil_pengaturan_notifikasi,
    ambil_profil_akun,
    autentikasi_akun,
    buat_token_sesi_persisten,
    cabut_token_sesi_persisten,
    daftar_akun,
    edit_jadwal_manual,
    hapus_akun_permanen,
    hapus_aturan_pengingat,
    hapus_jadwal_manual,
    inisialisasi_db,
    label_backend_db,
    perbarui_status_sync,
    perbarui_url_scele,
    reset_password_dengan_recovery_code,
    simpan_discord_webhook,
    simpan_pengaturan_notifikasi,
    sinkronkan_jadwal_sumber,
    tambah_aturan_pengingat,
    tambah_jadwal_manual,
    tandai_semua_log_dibaca,
    ubah_password,
    ubah_status_selesai,
    url_sudah_dipakai_npm_lain,
    validasi_token_sesi_persisten,
    verifikasi_sesi_aktif,
)
from src.models import (
    JadwalItem,
    PengaturanNotifikasi,
    daftar_opsi_matkul_prodi,
    format_aturan_menit,
    format_jam_wib,
    format_sisa_waktu,
    format_waktu_wib,
    hitung_notifikasi_berikutnya,
    label_matkul_dari_kategori,
)
from src.notifier import (
    cek_dan_kirim_notifikasi,
    kirim_desktop_toast,
    kirim_discord_webhook,
    mulai_worker_background,
    pilih_path_gambar_urgensi,
    worker_sedang_aktif,
)
from src.pdf_kelas import cari_kelas_dari_pdf, pdf_tersedia
from src.security import (
    cek_peringatan_rentang_url,
    escape_markdown,
    sanitasi_teks,
    validasi_npm,
    validasi_password,
    validasi_url_discord_webhook,
    validasi_url_scele,
)
from src.theme import (
    _ambil_asset_data_uri,
    ambil_css_utama,
    render_auth_header_html,
    render_background_strip_html,
    render_empty_state_html,
    render_kpi_strip_html,
    render_live_quiz_banner_html,
    render_notification_log_html,
    render_rule_row_html,
    render_schedule_row_html,
    render_section_header_html,
    render_topbar_html,
)

# ---------------------------------------------------------------------------
# Inisialisasi Halaman, Database, & Background Worker
# ---------------------------------------------------------------------------

LOGO = BASE_DIR / "assets" / "More Then 3 Days.png"

st.set_page_config(
    page_title="Panda Ngantuk — Fasilkom UI",
    page_icon=str(LOGO) if LOGO.is_file() else None,
    layout="wide",
    initial_sidebar_state="collapsed",
)

@st.cache_resource
def inisialisasi_db_sekali(target_db: str) -> bool:
    """Menginisialisasi skema database sekali per server boot (hemat latensi Neon PostgreSQL)."""
    inisialisasi_db()
    return True

inisialisasi_db_sekali(f"{label_backend_db()}:{DB_PATH}")

@st.cache_resource
def jalankan_worker_sekali():
    """Memulai background worker per proses (terkoordinasi lintas proses via SQLite lease)."""
    return mulai_worker_background(interval_detik=DEFAULT_WORKER_POLL_SECONDS)


@st.cache_data(ttl=300)
def cari_kelas_cached(npm: str):
    """Membaca kelas dari PDF dengan cache 5 menit."""
    return cari_kelas_dari_pdf(npm)


def _ambil_status_background(paksa_segarkan: bool = False) -> dict:
    """
    Mengambil status layanan background notifikasi (dengan cache sesi 30 detik untuk
    cek Task Scheduler agar dashboard tetap instan setiap rerun).
    """
    now_ts = datetime.now(timezone.utc).timestamp()
    cache = st.session_state.get("_bg_status_cache")
    if not paksa_segarkan and cache and (now_ts - cache["ts"]) < 30:
        # PID dicek cepat (~0.1 ms) setiap render agar status hidup/mati selalu akurat
        status_cepat = cek_status_background_lokal(cek_autostart=False)
        status_cepat["autostart_terpasang"] = cache["data"]["autostart_terpasang"]
        return status_cepat

    data = cek_status_background_lokal(cek_autostart=True)
    st.session_state["_bg_status_cache"] = {"ts": now_ts, "data": data}
    return data


def _render_kontrol_background(prefix_key: str, tampilkan_opsi_autostart: bool = False) -> None:
    """
    Menampilkan informasi bahwa notifikasi bisa berjalan di background tanpa membuka
    website sama sekali, lengkap dengan tombol 1-klik Aktifkan / Matikan.
    """
    status = _ambil_status_background()

    if "flash_bg_ok" in st.session_state and prefix_key == "dash":
        st.success(st.session_state.pop("flash_bg_ok"))
    if "flash_bg_err" in st.session_state and prefix_key == "dash":
        st.error(st.session_state.pop("flash_bg_err"))

    if not status["didukung"]:
        st.markdown(
            render_background_strip_html(False, None, False, False),
            unsafe_allow_html=True,
        )
        return

    kol_info, kol_btn = st.columns([7.8, 2.7])
    kol_info.markdown(
        render_background_strip_html(
            proses_aktif=status["proses_aktif"],
            pid=status["pid"],
            autostart_terpasang=status["autostart_terpasang"],
            didukung=True,
        ),
        unsafe_allow_html=True,
    )

    pasang_auto = True
    if tampilkan_opsi_autostart:
        pasang_auto = kol_btn.checkbox(
            "Autostart saat login Windows",
            value=True,
            key=f"chk_auto_{prefix_key}",
        )

    if not status["proses_aktif"]:
        if kol_btn.button(
            "Jalankan Notif di Background",
            type="primary",
            key=f"btn_start_bg_{prefix_key}",
            use_container_width=True,
            help="Menyalakan pengecek notifikasi tanpa jendela terminal. Browser boleh ditutup.",
        ):
            ok, pesan = aktifkan_notifikasi_background(pasang_autostart=pasang_auto)
            st.session_state.pop("_bg_status_cache", None)
            if ok:
                st.session_state["flash_bg_ok"] = pesan
            else:
                st.session_state["flash_bg_err"] = pesan
            st.rerun()
    else:
        if kol_btn.button(
            "Matikan Notif Background",
            key=f"btn_stop_bg_{prefix_key}",
            use_container_width=True,
            help="Menghentikan layanan notifikasi background mandiri dan menghapus autostart.",
        ):
            ok, pesan = matikan_notifikasi_background()
            st.session_state.pop("_bg_status_cache", None)
            if ok:
                st.session_state["flash_bg_ok"] = pesan
            else:
                st.session_state["flash_bg_err"] = pesan
            st.rerun()

    if tampilkan_opsi_autostart and status["proses_aktif"] and not status["autostart_terpasang"]:
        if kol_btn.button(
            "Pasang Autostart Windows",
            key=f"btn_auto_bg_{prefix_key}",
            use_container_width=True,
        ):
            ok, pesan = aktifkan_notifikasi_background(pasang_autostart=True)
            st.session_state.pop("_bg_status_cache", None)
            if ok:
                st.session_state["flash_bg_ok"] = pesan
            else:
                st.session_state["flash_bg_err"] = pesan
            st.rerun()


jalankan_worker_sekali()

_MIN_DATE = date(MIN_VALID_YEAR, 1, 1)
_MAX_DATE = date(MAX_VALID_YEAR, 12, 31)


def _baca_token_cookie_browser() -> str | None:
    """Membaca token sesi persisten dari cookie browser secara aman (bekerja di Laptop & HP)."""
    try:
        ctx = getattr(st, "context", None)
        if ctx is None:
            return None
        peta = getattr(ctx, "cookies", None)
        if peta is None:
            return None
        nilai = peta.get(SESSION_COOKIE_NAME)
        if isinstance(nilai, str) and nilai.strip():
            return nilai.strip()
        return None
    except Exception:
        return None


def _baca_token_lokal() -> str | None:
    """
    Fallback sesi persisten khusus laptop pribadi (`not SERVER_MODE`).
    Dimatikan total pada mode server multi-user agar akun tidak pernah tertukar.
    """
    if SERVER_MODE or not LOCAL_SESSION_PATH.is_file():
        return None
    try:
        return LOCAL_SESSION_PATH.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _simpan_token_lokal(token: str) -> None:
    """Menyimpan token sesi lokal khusus mode laptop pribadi (masuk `.gitignore`)."""
    if SERVER_MODE:
        return
    try:
        LOCAL_SESSION_PATH.write_text(token, encoding="utf-8")
        try:
            os.chmod(LOCAL_SESSION_PATH, 0o600)
        except OSError:
            pass
    except OSError:
        pass


def _hapus_token_lokal() -> None:
    """Menghapus berkas token sesi lokal saat logout."""
    try:
        if LOCAL_SESSION_PATH.exists():
            LOCAL_SESSION_PATH.unlink()
    except OSError:
        pass


def _render_js_tersembunyi(html_script: str) -> None:
    """Menjalankan potongan JS kecil tak terlihat (st.iframe di Streamlit baru, fallback components.html)."""
    if hasattr(st, "iframe"):
        st.iframe(html_script, height=1, width=1)
    else:
        components.html(html_script, height=0, width=0)


def _kirim_notifikasi_browser(judul: str, pesan: str, minta_izin: bool = False, icon_uri: str | None = None) -> None:
    """
    Memicu Web Notification API bawaan browser agar notifikasi muncul langsung di
    sistem perangkat (Windows, macOS, maupun browser HP) ketika izin diberikan.
    Seluruh teks di-encode memakai `json.dumps` agar bebas JS injection.
    """
    j_json = json.dumps(sanitasi_teks(judul, 180)).replace("<", "\\u003c")
    p_json = json.dumps(sanitasi_teks(pesan, 360)).replace("<", "\\u003c")
    icon_json = json.dumps(icon_uri) if icon_uri else "undefined"
    minta_js = "true" if minta_izin else "false"
    _render_js_tersembunyi(
        f"""
        <script>
        (function() {{
            var targetWin = window;
            try {{
                if (window.parent && 'Notification' in window.parent) {{
                    targetWin = window.parent;
                }}
            }} catch (e) {{}}
            if (!('Notification' in targetWin)) return;
            var N = targetWin.Notification;
            var show = function() {{
                try {{
                    new N({j_json}, {{ body: {p_json}, icon: {icon_json}, tag: 'panda-ngantuk' }});
                }} catch (e) {{}}
            }};
            if (N.permission === 'granted') {{
                show();
            }} else if ({minta_js} && N.permission !== 'denied') {{
                N.requestPermission().then(function(perm) {{
                    if (perm === 'granted') show();
                }});
            }}
        }})();
        </script>
        """
    )


def _sinkronkan_cookie_browser() -> None:
    """
    Menulis atau menghapus cookie `pn_session` pada browser (Laptop/HP) setelah
    login/logout menggunakan skrip kecil nol-tinggi tanpa dependensi pihak ketiga.
    """
    token_baru = st.session_state.pop("pending_cookie_set", None)
    hapus_cookie = st.session_state.pop("pending_cookie_clear", False)
    nama_json = json.dumps(SESSION_COOKIE_NAME)

    if token_baru:
        max_age = PERSISTENT_SESSION_DAYS * 86400
        tok_json = json.dumps(token_baru)
        _render_js_tersembunyi(
            f"""
            <script>
            (function() {{
                var secure = window.location.protocol === 'https:' ? '; Secure' : '';
                var cookieStr = {nama_json} + '=' + encodeURIComponent({tok_json})
                    + '; path=/; max-age={max_age}; SameSite=Lax' + secure;
                try {{ window.parent.document.cookie = cookieStr; }} catch (e) {{}}
                try {{ document.cookie = cookieStr; }} catch (e) {{}}
            }})();
            </script>
            """
        )
    elif hapus_cookie:
        _render_js_tersembunyi(
            f"""
            <script>
            (function() {{
                var cookieStr = {nama_json} + '=; path=/; max-age=0; SameSite=Lax';
                try {{ window.parent.document.cookie = cookieStr; }} catch (e) {{}}
                try {{ document.cookie = cookieStr; }} catch (e) {{}}
            }})();
            </script>
            """
        )


def _bersihkan_sesi(cabut_persisten: bool = True) -> None:
    """Menghapus sesi aktif, mencabut token di SQLite, menghapus cookie & file lokal."""
    if cabut_persisten:
        for kandidat in (
            st.session_state.get("auth_session_token"),
            _baca_token_cookie_browser(),
            _baca_token_lokal(),
        ):
            if kandidat:
                cabut_token_sesi_persisten(kandidat)
        _hapus_token_lokal()
        st.session_state["pending_cookie_clear"] = True
        st.session_state.pop("pending_cookie_set", None)

    for kunci in (
        "auth_npm",
        "auth_session_version",
        "auth_last_active",
        "auth_persistent",
        "auth_session_token",
        "toast_terakhir_id",
        "recovery_code_sekali",
    ):
        st.session_state.pop(kunci, None)


def _mulai_sesi(npm: str, session_version: int, ingat_saya: bool = True) -> None:
    """Menginisialisasi sesi terautentikasi (dan menerbitkan token persisten 30 hari jika dipilih)."""
    st.session_state["auth_npm"] = npm
    st.session_state["auth_session_version"] = int(session_version)
    st.session_state["auth_last_active"] = datetime.now(timezone.utc).isoformat()
    st.session_state["auth_persistent"] = bool(ingat_saya)
    st.session_state.pop("toast_terakhir_id", None)

    if ingat_saya:
        token = buat_token_sesi_persisten(npm, session_version)
        st.session_state["auth_session_token"] = token
        st.session_state["pending_cookie_set"] = token
        st.session_state.pop("pending_cookie_clear", None)
        _simpan_token_lokal(token)
    else:
        st.session_state.pop("auth_session_token", None)


def _pastikan_sesi_masih_sah() -> str | None:
    """
    Memvalidasi sesi aktif atau memulihkan login otomatis dari cookie browser /
    token lokal (sehingga pengguna cukup login 1 kali saja selama 30 hari).
    """
    npm = st.session_state.get("auth_npm")
    now = datetime.now(timezone.utc)

    # 1. Jika belum ada di session_state, pulihkan dari cookie browser terlebih dulu, lalu token lokal
    if not npm:
        token_cookie = _baca_token_cookie_browser()
        if token_cookie:
            hasil = validasi_token_sesi_persisten(token_cookie, sekarang=now)
            if hasil is not None:
                npm_pulih, versi_pulih = hasil
                st.session_state["auth_npm"] = npm_pulih
                st.session_state["auth_session_version"] = versi_pulih
                st.session_state["auth_last_active"] = now.isoformat()
                st.session_state["auth_persistent"] = True
                st.session_state["auth_session_token"] = token_cookie
                return npm_pulih
            st.session_state["pending_cookie_clear"] = True

        token_lokal = _baca_token_lokal()
        if token_lokal:
            hasil = validasi_token_sesi_persisten(token_lokal, sekarang=now)
            if hasil is not None:
                npm_pulih, versi_pulih = hasil
                st.session_state["auth_npm"] = npm_pulih
                st.session_state["auth_session_version"] = versi_pulih
                st.session_state["auth_last_active"] = now.isoformat()
                st.session_state["auth_persistent"] = True
                st.session_state["auth_session_token"] = token_lokal
                st.session_state["pending_cookie_set"] = token_lokal
                st.session_state.pop("pending_cookie_clear", None)
                return npm_pulih
            _hapus_token_lokal()
        return None

    # 2. Idle timeout hanya berlaku jika pengguna TIDAK memilih 'Tetap masuk'
    if not st.session_state.get("auth_persistent", False):
        terakhir_str = st.session_state.get("auth_last_active")
        if terakhir_str:
            try:
                terakhir = datetime.fromisoformat(terakhir_str)
                if (now - terakhir) > timedelta(minutes=SESSION_IDLE_TIMEOUT_MINUTES):
                    _bersihkan_sesi(cabut_persisten=False)
                    st.session_state["auth_notice"] = (
                        "Sesi kamu berakhir otomatis karena tidak aktif. Silakan masuk kembali."
                    )
                    return None
            except ValueError:
                pass

    # 3. Verifikasi `session_version` di DB (tetap langsung keluar jika sandi diubah!)
    versi = st.session_state.get("auth_session_version", 1)
    if not verifikasi_sesi_aktif(npm, versi):
        _bersihkan_sesi(cabut_persisten=True)
        st.session_state["auth_notice"] = (
            "Sesi kamu tidak lagi valid (kata sandi diubah atau akun keluar). Silakan masuk kembali."
        )
        return None

    st.session_state["auth_last_active"] = now.isoformat()
    return npm


# ---------------------------------------------------------------------------
# Halaman Autentikasi: Masuk, Daftar Akun Baru, & Reset Kata Sandi
# ---------------------------------------------------------------------------

def render_halaman_autentikasi() -> None:
    """Halaman autentikasi terpusat (500px), tenang, dan langsung ke tugas inti."""
    st.markdown(render_auth_header_html(), unsafe_allow_html=True)

    if "auth_notice" in st.session_state:
        st.warning(st.session_state.pop("auth_notice"))

    tab_masuk, tab_daftar, tab_reset = st.tabs([
        "Masuk",
        "Daftar Baru",
        "Reset Sandi",
    ])

    # --- TAB 1: LOGIN ---
    with tab_masuk:
        with st.form("form_login"):
            npm_login = st.text_input(
                "NPM",
                placeholder="2606123456",
                max_chars=12,
            ).strip()
            pw_login = st.text_input(
                "PIN / Kata Sandi",
                type="password",
                max_chars=MAX_PASSWORD_LENGTH,
            )
            ingat_saya = st.checkbox(
                f"Tetap masuk di perangkat ini ({PERSISTENT_SESSION_DAYS} hari — cukup login 1 kali)",
                value=True,
            )
            tombol_masuk = st.form_submit_button("Masuk ke Dashboard", use_container_width=True)

        if tombol_masuk:
            ok_npm, err_npm = validasi_npm(npm_login)
            if not ok_npm:
                st.warning(err_npm)
            elif not pw_login:
                st.warning("Masukkan PIN/kata sandi kamu.")
            else:
                berhasil, pesan, versi_sesi = autentikasi_akun(npm_login, pw_login)
                if berhasil:
                    _mulai_sesi(npm_login, versi_sesi, ingat_saya=ingat_saya)
                    st.rerun()
                else:
                    st.error(pesan)

        st.caption(
            "Setiap NPM dilindungi PIN/kata sandi pribadi serta penguncian otomatis "
            "setelah 5 percobaan login gagal."
        )

    # --- TAB 2: REGISTRASI ---
    with tab_daftar:
        with st.form("form_daftar"):
            npm_baru = st.text_input(
                "NPM",
                placeholder="2606123456",
                max_chars=12,
            ).strip()
            pw_baru = st.text_input(
                "Buat PIN / Kata Sandi (6–64 karakter)",
                type="password",
                max_chars=MAX_PASSWORD_LENGTH,
            )
            pw_konfirmasi = st.text_input(
                "Ulangi PIN / Kata Sandi",
                type="password",
                max_chars=MAX_PASSWORD_LENGTH,
            )
            url_scele = st.text_input(
                "URL Kalender SCELE (cukup sekali — opsional jika mode manual)",
                type="password",
                max_chars=1024,
                help=(
                    "Pilih All events → Recent and next 60 days "
                    "→ Get calendar URL, lalu salin URL tersebut."
                ),
            ).strip()

            st.caption(
                "Belum memiliki URL kalender? "
                "[Ambil di SCeLe ↗](https://scele.cs.ui.ac.id/calendar/export.php)"
            )
            prodi_manual = st.selectbox(
                "Program Studi (dipakai jika tanpa URL SCELE / tanpa PDF kelas)",
                ["IK", "SI", "AI", "Umum"], filter_mode=None
            )
            tombol_daftar = st.form_submit_button("Daftar & Sinkronkan", use_container_width=True)

        if tombol_daftar:
            _proses_registrasi(
                npm=npm_baru,
                password=pw_baru,
                konfirmasi=pw_konfirmasi,
                url_scele=url_scele,
                prodi_manual=prodi_manual,
            )

        st.caption(
            "URL SCELE dienkripsi sebelum disimpan dan hanya perlu dimasukkan sekali. "
            "Data kelas PDF hanya dibuka setelah URL SCELE terverifikasi."
        )

    # --- TAB 3: RESET KATA SANDI VIA RECOVERY CODE ---
    with tab_reset:
        with st.form("form_reset_sandi"):
            npm_reset = st.text_input("NPM", placeholder="2606123456", max_chars=12).strip()
            kode_reset = st.text_input(
                "Kode Pemulihan (XXXX-XXXX-XXXX)",
                placeholder="A7K9-M2P4-Q8R3",
                max_chars=24,
            ).strip()
            pw_reset_baru = st.text_input(
                "PIN / Kata Sandi Baru (6–64 karakter)",
                type="password",
                max_chars=MAX_PASSWORD_LENGTH,
            )
            pw_reset_konf = st.text_input(
                "Ulangi PIN / Kata Sandi Baru",
                type="password",
                max_chars=MAX_PASSWORD_LENGTH,
            )
            tombol_reset = st.form_submit_button("Reset Kata Sandi", use_container_width=True)

        if tombol_reset:
            ok_npm, err_npm = validasi_npm(npm_reset)
            ok_pw, err_pw = validasi_password(pw_reset_baru)
            if not ok_npm:
                st.warning(err_npm)
            elif not kode_reset:
                st.warning("Masukkan Kode Pemulihan kamu.")
            elif not ok_pw:
                st.warning(err_pw)
            elif pw_reset_baru != pw_reset_konf:
                st.warning("Konfirmasi kata sandi baru tidak cocok.")
            else:
                ok_res, pesan_res, rec_baru = reset_password_dengan_recovery_code(
                    npm_reset, kode_reset, pw_reset_baru
                )
                if ok_res and rec_baru:
                    st.success(pesan_res)
                    st.code(rec_baru, language=None)
                    st.warning("Catat Kode Pemulihan baru ini sekarang. Kode lama sudah hangus.")
                else:
                    st.error(pesan_res)


def _proses_registrasi(
    npm: str,
    password: str,
    konfirmasi: str,
    url_scele: str,
    prodi_manual: str,
) -> None:
    """Validasi registrasi ketat: tolak NPM duplikat sebelum fetch dan lindungi data kelas PDF."""
    ok_npm, err_npm = validasi_npm(npm)
    if not ok_npm:
        st.warning(err_npm)
        return

    ok_pw, err_pw = validasi_password(password)
    if not ok_pw:
        st.warning(err_pw)
        return

    if password != konfirmasi:
        st.warning("Konfirmasi PIN/kata sandi tidak cocok.")
        return

    if akun_sudah_terdaftar(npm):
        st.error(
            "Pendaftaran tidak dapat diproses. Jika kamu sudah pernah mendaftar dengan NPM ini, "
            "silakan masuk lewat tab Masuk atau gunakan tab Reset Sandi."
        )
        return

    prodi = prodi_manual
    kelas: dict[str, str | None] = {}
    daftar_jadwal_awal: list[JadwalItem] = []
    peringatan_rentang = None
    terverifikasi_scele = False

    if url_scele:
        ok_url, err_url = validasi_url_scele(url_scele)
        if not ok_url:
            st.error(err_url)
            return

        if url_sudah_dipakai_npm_lain(url_scele, npm):
            st.error("Pendaftaran tidak dapat diproses karena tautan kalender tidak dapat digunakan.")
            return

        peringatan_rentang = cek_peringatan_rentang_url(url_scele)

        with st.spinner("Memverifikasi dan mengunduh kalender dari SCELE..."):
            isi_ics, err_fetch = ambil_ics_dari_url(url_scele)

        if err_fetch or not isi_ics:
            st.error(err_fetch or "Kalender belum bisa diambil dari SCELE.")
            return

        terverifikasi_scele = True
        if pdf_tersedia():
            hasil_pdf, _ = cari_kelas_cached(npm)
            if hasil_pdf is not None:
                prodi, kelas = hasil_pdf

        try:
            daftar_jadwal_awal, _ = parse_kalender_ics(
                isi_ics,
                kelas_mahasiswa=kelas,
                sumber="scele",
            )
        except ValueError as err:
            st.error(str(err))
            return
    else:
        if prodi == "AI":
            kelas = {mk: None for mk in KELAS_DEFAULT_AI}
        elif prodi in MATKUL_PER_PRODI:
            kelas = {mk: "Belum diverifikasi SCELE" for mk in MATKUL_PER_PRODI[prodi]}

    ok_daftar, pesan_daftar, recovery_plain = daftar_akun(
        npm=npm,
        password=password,
        prodi=prodi,
        kelas=kelas,
        url_scele=url_scele or None,
        terverifikasi_scele=terverifikasi_scele,
    )
    if not ok_daftar:
        st.error(pesan_daftar)
        return

    if url_scele:
        sinkronkan_jadwal_sumber(
            npm=npm,
            daftar_baru=daftar_jadwal_awal,
            sumber="scele",
            hapus_yang_hilang=True,
        )
        perbarui_status_sync(
            npm,
            f"Sinkron awal berhasil ({len(daftar_jadwal_awal)} jadwal aktif)",
            berhasil=True,
        )

    _mulai_sesi(npm, session_version=1, ingat_saya=True)
    if recovery_plain:
        st.session_state["recovery_code_sekali"] = recovery_plain
    if peringatan_rentang:
        st.session_state["flash_warning"] = peringatan_rentang
    st.session_state["flash_success"] = "Akun berhasil dibuat. Auto-sync dan notifikasi aktif."
    st.rerun()


# ---------------------------------------------------------------------------
# Panel Live Monitor & Dashboard Utama
# ---------------------------------------------------------------------------

def _tampilkan_banner_kuis_berjalan_dan_toast(npm: str) -> None:
    sekarang = datetime.now(timezone.utc)
    daftar_aktif = ambil_jadwal_user(
        npm, sertakan_berakhir=False, sekarang=sekarang
    )
    kuis_live = [
        item for item in daftar_aktif
        if item.sedang_berjalan(sekarang)
    ]

    def ambil_ikon_notifikasi(log):
        judul = log["judul"]
        pesan = sanitasi_teks(log["pesan"], 500)

        kandidat = [
            item for item in daftar_aktif
            if not item.selesai
            and pesan.startswith(sanitasi_teks(item.kategori, 120) + " ")
            and judul.endswith(
                (" — " + item.nama, ": " + item.nama)
            )
        ]

        if len(kandidat) == 1:
            item = kandidat[0]
            gambar = pilih_path_gambar_urgensi(
                item.tingkat_urgensi(sekarang),
                item.sisa_timedelta(sekarang).total_seconds(),
            )

            if gambar:
                return _ambil_asset_data_uri(gambar.name)

        return _ambil_asset_data_uri("More Then 3 Days.png")

    for kuis in kuis_live:
        st.markdown(
            render_live_quiz_banner_html(kuis, sekarang),
            unsafe_allow_html=True,
        )

    belum_dibaca = ambil_log_notifikasi_ui(
        npm, batas=5, hanya_belum_dibaca=True
    )
    terakhir_id = st.session_state.get("toast_terakhir_id")

    if belum_dibaca:
        id_terbaru = belum_dibaca[0]["id"]

        if terakhir_id is None:
            entri = belum_dibaca[0]

            if entri["waktu_dibuat"] and (
                sekarang - entri["waktu_dibuat"]
            ) <= timedelta(minutes=10):

                st.toast(f"{entri['judul']}\n{entri['pesan']}")

                _kirim_notifikasi_browser(
                    entri["judul"],
                    entri["pesan"],
                    minta_izin=False,
                    icon_uri=ambil_ikon_notifikasi(entri),
                )

            st.session_state["toast_terakhir_id"] = id_terbaru

        elif id_terbaru > terakhir_id:
            for item_log in reversed(belum_dibaca):
                if item_log["id"] > terakhir_id:
                    st.toast(
                        f"{item_log['judul']}\n{item_log['pesan']}"
                    )

                    _kirim_notifikasi_browser(
                        item_log["judul"],
                        item_log["pesan"],
                        minta_izin=False,
                        icon_uri=ambil_ikon_notifikasi(item_log),
                    )

            st.session_state["toast_terakhir_id"] = id_terbaru
if hasattr(st, "fragment"):

    @st.fragment(run_every="30s")
    def panel_live_monitor(npm: str) -> None:
        _tampilkan_banner_kuis_berjalan_dan_toast(npm)

else:

    def panel_live_monitor(npm: str) -> None:
        _tampilkan_banner_kuis_berjalan_dan_toast(npm)


def _buat_csv_jadwal(daftar: list[JadwalItem]) -> str:
    """Ekspor daftar jadwal menjadi CSV rapi."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Jenis", "Judul", "Mata Kuliah/Kategori", "Mulai (WIB)", "Tenggat/Tutup (WIB)", "Status", "Sumber"])
    for item in daftar:
        writer.writerow([
            item.jenis,
            item.nama,
            item.kategori,
            format_waktu_wib(item.waktu_mulai) if item.waktu_mulai else "-",
            format_waktu_wib(item.waktu_selesai),
            "Selesai" if item.selesai else "Belum Selesai",
            item.sumber,
        ])
    return buf.getvalue()


def render_tab_jadwal(npm: str, prodi: str) -> None:
    """
    Dashboard operasional jadwal (task-first):
    - Daftar KUIS dan TUGAS langsung tampil di bagian paling atas tanpa perlu scroll.
    - Jadwal yang belum selesai selalu ditaruh di atas jadwal yang sudah selesai.
    - Filter & pencarian diringkas dalam 1 expander tipis; ringkasan KPI & kontrol
      notifikasi background diletakkan rapi di bagian bawah daftar.
    """
    sekarang = datetime.now(timezone.utc)
    pengaturan = ambil_pengaturan_notifikasi(npm)
    aturan_menit = [m for _, m in ambil_aturan_pengingat(npm)]

    # Ambil seluruh jadwal termasuk yang selesai untuk statistik ringkas
    tampilkan_berakhir_awal = bool(st.session_state.get("flt_berakhir", False))
    semua_jadwal = ambil_jadwal_user(npm, sertakan_berakhir=tampilkan_berakhir_awal, sekarang=sekarang)
    opsi_matkul = daftar_opsi_matkul_prodi(prodi, semua_jadwal)

    # 1. Baris Filter & Pencarian ringkas (tertutup default agar KUIS & TUGAS langsung di atas!)
    mk_terpilih_state = st.session_state.get("flt_matkul", "Semua")
    cari_state = (st.session_state.get("flt_cari", "") or "").strip()
    label_filter = "Filter, Pencarian, & Ekspor CSV"
    if mk_terpilih_state != "Semua" or cari_state:
        bagian_aktif = []
        if mk_terpilih_state != "Semua":
            bagian_aktif.append(mk_terpilih_state)
        if cari_state:
            bagian_aktif.append(f'"{cari_state}"')
        label_filter += f" (Aktif: {', '.join(bagian_aktif)})"

    with st.expander(label_filter, expanded=False, key="exp_filter"):
        kol_cari, kol_kat, kol_jenis, kol_urut = st.columns([3.0, 2.4, 1.5, 2.0])
        kata_kunci = kol_cari.text_input(
            "Cari judul atau mata kuliah",
            placeholder="Ketik mis. DDP, Diskret, PSD, Kuis 2...",
            max_chars=100,
            key="flt_cari",
        ).strip().lower()
        pilih_kategori = kol_kat.selectbox("Mata Kuliah", opsi_matkul, key="flt_matkul", filter_mode=None)
        pilih_jenis = kol_jenis.selectbox("Jenis", ["Semua", "Kuis", "Tugas"], key="flt_jenis", filter_mode=None)
        pilih_urut = kol_urut.selectbox(
            "Urutkan",
            ["Tenggat Terdekat", "Tenggat Terjauh", "Nama (A-Z)"],
            key="flt_urut", filter_mode=None
        )

        c_opt1, c_opt2, c_opt3 = st.columns(3)
        tampilkan_berakhir = c_opt1.checkbox("Sertakan yang berakhir", value=False, key="flt_berakhir")
        tampilkan_selesai = c_opt2.checkbox("Sertakan yang selesai", value=True, key="flt_selesai")
        hanya_7_hari = c_opt3.checkbox("Fokus 7 hari ke depan", value=False, key="flt_7hari")

        if tampilkan_berakhir != tampilkan_berakhir_awal:
            semua_jadwal = ambil_jadwal_user(npm, sertakan_berakhir=tampilkan_berakhir, sekarang=sekarang)

        slot_csv = st.empty()

    terfilter: list[JadwalItem] = []
    batas_7_hari = sekarang + timedelta(days=7)
    for item in semua_jadwal:
        label_mk = label_matkul_dari_kategori(item.kategori)
        if not tampilkan_selesai and item.selesai:
            continue
        if pilih_kategori != "Semua" and label_mk != pilih_kategori:
            continue
        if pilih_jenis != "Semua" and item.jenis != pilih_jenis:
            continue
        if hanya_7_hari and item.waktu_selesai > batas_7_hari:
            continue
        if kata_kunci and (
            kata_kunci not in item.nama.lower()
            and kata_kunci not in item.kategori.lower()
            and kata_kunci not in label_mk.lower()
        ):
            continue
        terfilter.append(item)

    # Prioritaskan item BELUM SELESAI di atas, baru urutkan sesuai pilihan user
    if pilih_urut == "Tenggat Terjauh":
        terfilter.sort(key=lambda x: (x.selesai, -x.waktu_selesai.timestamp()))
    elif pilih_urut == "Nama (A-Z)":
        terfilter.sort(key=lambda x: (x.selesai, x.nama.lower()))
    else:
        terfilter.sort(key=lambda x: (x.selesai, x.waktu_selesai))

    if terfilter:
        slot_csv.download_button(
            label="Ekspor Jadwal ke CSV",
            data=_buat_csv_jadwal(terfilter),
            file_name=f"jadwal_panda_ngantuk_{npm}.csv",
            mime="text/csv",
        )

    daftar_kuis = [j for j in terfilter if j.jenis == "Kuis"]
    daftar_tugas = [j for j in terfilter if j.jenis == "Tugas"]
    ket_mk = f" untuk {pilih_kategori}" if pilih_kategori != "Semua" else ""

    # 2. KUIS & TUGAS LANGSUNG DI PALING ATAS (tanpa perlu scroll!)
    if pilih_jenis in ("Semua", "Kuis"):
        st.markdown(render_section_header_html("Kuis", len(daftar_kuis)), unsafe_allow_html=True)
        if not daftar_kuis:
            st.markdown(
                render_empty_state_html(f"Tidak ada kuis aktif{ket_mk}."),
                unsafe_allow_html=True,
            )
        else:
            for item in daftar_kuis:
                _render_baris_jadwal(npm, item, sekarang, aturan_menit, pengaturan)

    if pilih_jenis in ("Semua", "Tugas"):
        st.markdown(render_section_header_html("Tugas", len(daftar_tugas)), unsafe_allow_html=True)
        if not daftar_tugas:
            st.markdown(
                render_empty_state_html(f"Tidak ada tugas aktif{ket_mk}."),
                unsafe_allow_html=True,
            )
        else:
            for item in daftar_tugas:
                _render_baris_jadwal(npm, item, sekarang, aturan_menit, pengaturan)

    # 3. Ringkasan Statistik (KPI Strip) & Mode Background di bawah daftar jadwal
    aktif_belum_selesai = [
        j for j in semua_jadwal if not j.selesai and not j.sudah_berakhir(sekarang)
    ]
    jml_kuis_live = sum(1 for j in aktif_belum_selesai if j.sedang_berjalan(sekarang))
    jml_mendesak = sum(1 for j in aktif_belum_selesai if j.tingkat_urgensi(sekarang) == "Mendesak")
    jml_selesai = sum(1 for j in semua_jadwal if j.selesai)

    st.markdown(render_section_header_html("Ringkasan & Layanan Background", 4), unsafe_allow_html=True)
    st.markdown(
        render_kpi_strip_html(jml_kuis_live, jml_mendesak, len(aktif_belum_selesai), jml_selesai),
        unsafe_allow_html=True,
    )
    _render_kontrol_background(prefix_key="dash", tampilkan_opsi_autostart=False)


def _render_baris_jadwal(
    npm: str,
    item: JadwalItem,
    sekarang: datetime,
    aturan_menit: list[int],
    pengaturan: PengaturanNotifikasi,
) -> None:
    """Merender satu baris jadwal datar (rel 3px) + aksi Selesai / Edit / Hapus di kanan."""
    berikutnya = hitung_notifikasi_berikutnya(item, aturan_menit, pengaturan, sekarang)
    kol_row, kol_aksi = st.columns([9.5, 1.8])

    kol_row.markdown(
        render_schedule_row_html(item, sekarang, berikutnya),
        unsafe_allow_html=True,
    )

    status_baru = kol_aksi.checkbox(
        "Selesai",
        value=item.selesai,
        key=f"selesai_{item.jadwal_id}",
    )
    if status_baru != item.selesai:
        ubah_status_selesai(npm, item.jadwal_id, status_baru)
        st.rerun()

    if item.sumber != "scele":
        if kol_aksi.button("Hapus", key=f"hapus_item_{item.jadwal_id}", use_container_width=True):
            hapus_jadwal_manual(npm, item.jadwal_id)
            st.rerun()

        with st.expander(f"Edit: {escape_markdown(item.nama)}", expanded=False):
            selesai_wib = item.waktu_selesai.astimezone(WIB)
            mulai_wib = (
                item.waktu_mulai.astimezone(WIB)
                if item.waktu_mulai
                else selesai_wib - timedelta(hours=1)
            )
            with st.form(f"form_edit_{item.jadwal_id}"):
                e_nama = st.text_input("Judul", value=item.nama, max_chars=200).strip()
                e_kat = st.text_input("Kategori", value=item.kategori, max_chars=120).strip()
                e_tgl_mulai = mulai_wib.date()
                e_jam_mulai = mulai_wib.time().replace(second=0, microsecond=0)
                if item.jenis == "Kuis":
                    em1, em2 = st.columns(2)
                    e_tgl_mulai = em1.date_input(
                        "Tanggal Mulai (WIB)",
                        value=e_tgl_mulai,
                        min_value=_MIN_DATE,
                        max_value=_MAX_DATE,
                    )
                    e_jam_mulai = em2.time_input("Jam Mulai (WIB)", value=e_jam_mulai)
                es1, es2 = st.columns(2)
                e_tgl_selesai = es1.date_input(
                    "Tanggal Tenggat/Tutup (WIB)",
                    value=selesai_wib.date(),
                    min_value=_MIN_DATE,
                    max_value=_MAX_DATE,
                )
                e_jam_selesai = es2.time_input(
                    "Jam Tenggat/Tutup (WIB)",
                    value=selesai_wib.time().replace(second=0, microsecond=0),
                )
                simpan_edit = st.form_submit_button("Simpan Perubahan")

            if simpan_edit:
                if not sanitasi_teks(e_nama, 200):
                    st.warning("Judul tidak boleh kosong.")
                else:
                    dt_selesai = datetime.combine(
                        e_tgl_selesai, e_jam_selesai, tzinfo=WIB
                    ).astimezone(timezone.utc)
                    dt_mulai = None
                    valid = True
                    if item.jenis == "Kuis":
                        dt_mulai = datetime.combine(
                            e_tgl_mulai, e_jam_mulai, tzinfo=WIB
                        ).astimezone(timezone.utc)
                        if dt_selesai <= dt_mulai:
                            st.error("Waktu tutup kuis harus lebih akhir dari waktu mulai.")
                            valid = False
                    if valid:
                        ok_e, msg_e = edit_jadwal_manual(
                            npm,
                            item.jadwal_id,
                            e_nama,
                            e_kat or "Input Manual",
                            dt_mulai,
                            dt_selesai,
                        )
                        if ok_e:
                            st.success(msg_e)
                            st.rerun()
                        else:
                            st.error(msg_e)


def render_tab_pengaturan_notifikasi(npm: str, profil: dict) -> None:
    """Pengaturan background notifier, H-X custom, interval ulang, Kuis Berjalan, & Kanal."""
    st.markdown(
        render_section_header_html("Mode Background (Notifikasi Tanpa Buka Website)", 1),
        unsafe_allow_html=True,
    )
    _render_kontrol_background(prefix_key="notif_tab", tampilkan_opsi_autostart=True)
    daftar_aturan = ambil_aturan_pengingat(npm)
    pengaturan = ambil_pengaturan_notifikasi(npm)

    kol_wh, kol_tes = st.columns([1.4, 1])
    with kol_wh:
        st.markdown(render_section_header_html("Discord Webhook Pribadi", 1 if profil["punya_discord_webhook"] else 0), unsafe_allow_html=True)
        st.caption(
            "Status: "
            + ("Terhubung (terenkripsi)." if profil["punya_discord_webhook"] else "Belum diatur.")
            + " Channel Discord → Integrations → Webhooks → Copy Webhook URL."
        )
        with st.form("form_discord_webhook"):
            wh_baru = st.text_input(
                "URL Discord Webhook (kosongkan untuk hapus)",
                type="password",
                max_chars=512,
            ).strip()
            simpan_wh = st.form_submit_button("Simpan Webhook")

        if simpan_wh:
            ok_wh, err_wh = validasi_url_discord_webhook(wh_baru)
            if not ok_wh:
                st.error(err_wh)
            else:
                simpan_discord_webhook(npm, wh_baru)
                st.success("Discord Webhook disimpan terenkripsi." if wh_baru else "Discord Webhook dihapus.")
                st.rerun()

    with kol_tes:
        st.markdown(render_section_header_html("Uji Coba Notifikasi Perangkat", 3), unsafe_allow_html=True)
        st.caption("Tes notifikasi langsung ke perangkat Windows/Browser atau evaluasi aturan sekarang.")
        if st.button("Tes Notifikasi ke Perangkat", type="primary", use_container_width=True):
            jadwal_aktif = [
                j for j in ambil_jadwal_user(npm, sertakan_berakhir=False) if not j.selesai
            ]
            if not jadwal_aktif:
                judul = "Panda Ngantuk — Tes Notifikasi Perangkat"
                isi = "Notifikasi langsung ke perangkat berhasil aktif dan siap mengingatkan tenggatmu."
                gambar_path = BASE_DIR / "assets" / "No Active Deadline.png"
            else:
                terdekat = jadwal_aktif[0]
                sekarang_tes = datetime.now(timezone.utc)
                judul = f"Pengingat {terdekat.jenis}: {terdekat.nama}"
                isi = (
                    f"{terdekat.kategori}\n"
                    f"Sisa waktu: {format_sisa_waktu(terdekat.sisa_timedelta(sekarang_tes))}\n"
                    f"Tenggat: {format_waktu_wib(terdekat.waktu_selesai)}"
                )
                gambar_path = pilih_path_gambar_urgensi(
                    terdekat.tingkat_urgensi(sekarang_tes),
                    terdekat.sisa_timedelta(sekarang_tes).total_seconds(),
                )
            st.toast(f"{judul}\n{isi}")
            icon_uri = _ambil_asset_data_uri(gambar_path.name) if gambar_path else None
            _kirim_notifikasi_browser(judul, isi, minta_izin=True, icon_uri=icon_uri)
            kanal_ok = ["Toast Browser"]
            if not SERVER_MODE and pengaturan.notif_desktop_lokal:
                if kirim_desktop_toast(judul, isi, gambar_path=gambar_path):
                        kanal_ok.insert(0, "Notifikasi Windows (Perangkat)")
                else:
                    st.warning(
                        "Notifikasi Windows gagal dipicu. Pastikan mode Do Not Disturb / "
                        "Focus Assist Windows mati dan notifikasi aktif di Windows Settings."
                )
            if pengaturan.notif_discord_aktif and profil["punya_discord_webhook"]:
                try:
                    wh = ambil_discord_webhook_terdekripsi(npm)
                    if wh and kirim_discord_webhook(wh, judul, isi):
                        kanal_ok.append("Discord")
                except (ValueError, RuntimeError):
                    pass
            st.success(f"Terkirim via: {', '.join(kanal_ok)}.")

        if st.button("Izinkan Notifikasi Browser (HP/Laptop)", use_container_width=True):
            _kirim_notifikasi_browser(
                "Panda Ngantuk — Izin Aktif",
                "Notifikasi browser di perangkat ini berhasil diaktifkan.",
                minta_izin=True,
            )
            st.info("Jika muncul pop-up izin di browser, pilih 'Allow / Izinkan'.")

        if st.button("Cek Aturan Notifikasi Sekarang", use_container_width=True):
            terkirim = cek_dan_kirim_notifikasi()
            terkirim_user = [n for n in terkirim if n["npm"] == npm]
            if terkirim_user:
                st.success(f"{len(terkirim_user)} notifikasi baru dipicu dan dikirim.")
                st.rerun()
            else:
                st.info("Belum ada notifikasi baru yang jatuh tempo saat ini.")

    if "buka_pengaturan_lanjutan_notif" not in st.session_state:
        st.session_state["buka_pengaturan_lanjutan_notif"] = False

    status_notif = "Aktif" if pengaturan.aktif else "Nonaktif"
    status_quiet = (
        f"{pengaturan.quiet_start_jam:02d}:00–{pengaturan.quiet_end_jam:02d}:00 WIB"
        if pengaturan.quiet_hours_aktif
        else "Nonaktif"
    )
    st.write("")
    st.caption(
        f"Ringkasan saat ini: Notifikasi {status_notif} · "
        f"{len(daftar_aturan)} aturan H-X · Jam Tenang: {status_quiet}"
    )

    ikon_panah = "▲ Tutup" if st.session_state["buka_pengaturan_lanjutan_notif"] else "▼ Buka"
    if st.button(
        f"⚙️ Pengaturan Lanjutan Notifikasi ({ikon_panah})",
        key="btn_pengaturan_lanjutan_notif",
        use_container_width=True,
    ):
        st.session_state["buka_pengaturan_lanjutan_notif"] = not st.session_state[
            "buka_pengaturan_lanjutan_notif"
        ]
        st.rerun()

    if st.session_state["buka_pengaturan_lanjutan_notif"]:
        with st.container(border=True):

            st.markdown(
                render_section_header_html("Titik Pengingat Sebelum Deadline (H-X)", len(daftar_aturan)),
                unsafe_allow_html=True,
            )
            st.caption(
                "Tambahkan kapan saja notifikasi muncul sebelum tenggat—misalnya H-3 hari, H-2 hari, "
                "H-1 hari, H-3 jam, atau H-45 menit."
            )

            k1, k2, k3 = st.columns([2.4, 2.2, 1.4])
            satuan = k2.selectbox("Satuan", ["hari", "jam", "menit"], filter_mode=None)
            batas_maks = {"hari": 30, "jam": 720, "menit": 43200}[satuan]
            nilai_default = {"hari": 3, "jam": 3, "menit": 30}[satuan]
            angka = k1.number_input(
                "Waktu sebelum tenggat",
                min_value=1,
                max_value=batas_maks,
                value=min(nilai_default, batas_maks),
                step=1,
            )
            k3.write("")  # Penyejajar vertikal label input
            if k3.button("Tambah Aturan", type="primary", use_container_width=True):
                pengali = {"hari": 1440, "jam": 60, "menit": 1}[satuan]
                ok, pesan = tambah_aturan_pengingat(npm, int(angka) * pengali)
                if ok:
                    st.session_state["flash_aturan_ok"] = pesan
                    st.rerun()
                else:
                    st.warning(pesan)

            if "flash_aturan_ok" in st.session_state:
                st.success(st.session_state.pop("flash_aturan_ok"))
            if "flash_aturan_warn" in st.session_state:
                st.warning(st.session_state.pop("flash_aturan_warn"))

            p1, p2, p3, p4 = st.columns(4)
            for kol, label_btn, mnt in [
                (p1, "+ H-7 hari", 7 * 1440),
                (p2, "+ H-12 jam", 12 * 60),
                (p3, "+ H-1 jam", 60),
                (p4, "+ H-30 menit", 30),
            ]:
                if kol.button(label_btn, use_container_width=True):
                    ok_p, msg_p = tambah_aturan_pengingat(npm, mnt)
                    if ok_p:
                        st.session_state["flash_aturan_ok"] = msg_p
                    else:
                        st.session_state["flash_aturan_warn"] = msg_p
                    st.rerun()

            if not daftar_aturan:
                st.markdown(
                    render_empty_state_html("Belum ada titik pengingat H-X. Tambahkan minimal satu aturan di atas."),
                    unsafe_allow_html=True,
                )
            else:
                for aturan_id, menit in daftar_aturan:
                    c1, c2 = st.columns([8.8, 1.4])
                    c1.markdown(
                        render_rule_row_html(format_aturan_menit(menit), menit),
                        unsafe_allow_html=True,
                    )
                    if c2.button("Hapus", key=f"del_rule_{aturan_id}", use_container_width=True):
                        hapus_aturan_pengingat(npm, aturan_id)
                        st.rerun()

            st.markdown(
                render_section_header_html("Kuis Sedang Berjalan, Pengulangan, & Jam Tenang", 4),
                unsafe_allow_html=True,
            )

            with st.form("form_pengaturan_notifikasi"):
                aktif = st.checkbox("Aktifkan notifikasi otomatis di latar belakang", value=pengaturan.aktif)

                col_a, col_b = st.columns(2)
                with col_a:
                    st.markdown("**Kuis Sedang Berjalan**")
                    notif_kuis_berjalan = st.checkbox(
                        "Notifikasi otomatis saat ada kuis sedang berlangsung",
                        value=pengaturan.notif_kuis_berjalan,
                    )
                    ulang_kuis_menit = st.number_input(
                        "Ulangi selama kuis buka setiap (menit; 0 = sekali saat mulai)",
                        min_value=0,
                        max_value=MAX_REPEAT_INTERVAL_MINUTES,
                        value=pengaturan.ulang_kuis_menit,
                        step=5,
                    )
                    notif_sebelum_kuis = st.number_input(
                        "Pengingat persiapan sebelum kuis buka (menit; 0 = nonaktif)",
                        min_value=0,
                        max_value=180,
                        value=pengaturan.notif_sebelum_kuis_menit,
                        step=5,
                    )

                with col_b:
                    st.markdown("**Pengulangan Deadline & Auto-Sync**")
                    ulang_deadline_menit = st.number_input(
                        "Ulangi pengingat deadline setiap (menit; 0 = hanya titik H-X)",
                        min_value=0,
                        max_value=MAX_REPEAT_INTERVAL_MINUTES,
                        value=pengaturan.ulang_deadline_menit,
                        step=15,
                    )
                    batas_ulang_jam = st.number_input(
                        "Mulai pengulangan jika sisa waktu <= (jam)",
                        min_value=1,
                        max_value=168,
                        value=pengaturan.batas_ulang_jam,
                        step=1,
                    )
                    auto_sync_menit = st.number_input(
                        "Auto-sync URL SCELE setiap (menit; 0 = manual saja)",
                        min_value=0,
                        max_value=720,
                        value=pengaturan.auto_sync_menit,
                        step=5,
                    )

                st.markdown("**Mode Tenang (Quiet Hours) & Kanal**")
                q_col1, q_col2, q_col3 = st.columns([2, 1.2, 1.2])
                quiet_aktif = q_col1.checkbox(
                    "Aktifkan Jam Tenang untuk tugas rutin",
                    value=pengaturan.quiet_hours_aktif,
                )
                quiet_start = q_col2.number_input("Mulai (WIB)", min_value=0, max_value=23, value=pengaturan.quiet_start_jam)
                quiet_end = q_col3.number_input("Selesai (WIB)", min_value=0, max_value=23, value=pengaturan.quiet_end_jam)

                kuis_tembus = st.checkbox(
                    "Izinkan Kuis Sedang Berjalan / Kuis Malam tetap menembus Jam Tenang",
                    value=pengaturan.kuis_tembus_quiet,
                )
                notif_jadwal_baru = st.checkbox(
                    "Kirim notifikasi jika auto-sync menemukan tugas/kuis baru atau perubahan jadwal",
                    value=pengaturan.notif_jadwal_baru,
                )
                notif_discord_aktif = st.checkbox(
                    "Kirim ke Discord Webhook pribadi (disarankan untuk HP & server multi-user)",
                    value=pengaturan.notif_discord_aktif,
                )
                if SERVER_MODE:
                    st.caption("Mode Server Multi-User aktif: Windows Toast lokal dimatikan demi privasi.")
                    notif_desktop_lokal = False
                else:
                    notif_desktop_lokal = st.checkbox(
                        "Kirim Windows Desktop Toast lokal (untuk laptop pribadimu sendiri)",
                        value=pengaturan.notif_desktop_lokal,
                    )

                simpan = st.form_submit_button("Simpan Pengaturan Notifikasi")

            if simpan:
                simpan_pengaturan_notifikasi(
                    PengaturanNotifikasi(
                        npm=npm,
                        aktif=aktif,
                        ulang_deadline_menit=int(ulang_deadline_menit),
                        batas_ulang_jam=int(batas_ulang_jam),
                        notif_kuis_berjalan=notif_kuis_berjalan,
                        ulang_kuis_menit=int(ulang_kuis_menit),
                        notif_sebelum_kuis_menit=int(notif_sebelum_kuis),
                        auto_sync_menit=int(auto_sync_menit),
                        notif_jadwal_baru=notif_jadwal_baru,
                        quiet_hours_aktif=quiet_aktif,
                        quiet_start_jam=int(quiet_start),
                        quiet_end_jam=int(quiet_end),
                        kuis_tembus_quiet=kuis_tembus,
                        notif_discord_aktif=notif_discord_aktif,
                        notif_desktop_lokal=notif_desktop_lokal,
                    )
                )
                st.success("Pengaturan notifikasi berhasil disimpan.")

def render_tab_manual_dan_ics(npm: str, profil: dict) -> None:
    """Tab tambah jadwal manual (validasi tanggal ekstrem & masa lalu) serta impor .ics."""
    kol_kiri, kol_kanan = st.columns([1.2, 1])

    with kol_kiri:
        st.markdown(render_section_header_html("Tambah Tugas / Kuis Manual", 1), unsafe_allow_html=True)
        sekarang_wib = datetime.now(WIB)
        default_selesai = sekarang_wib + timedelta(hours=1)

        opsi_mk_manual = [
            m for m in daftar_opsi_matkul_prodi(profil["prodi"], []) if m != "Semua"
        ] + ["Lainnya (ketik di bawah)"]

        r1, r2 = st.columns([1, 2])
        jenis = r1.selectbox("Jenis", ["Tugas", "Kuis"], filter_mode=None)
        pilihan_mk = r2.selectbox("Mata Kuliah", opsi_mk_manual, filter_mode=None)

        with st.form("form_tambah_manual"):
            nama = st.text_input(
                "Judul Tugas / Kuis",
                placeholder="Contoh: Kuis 5 Matematika Diskret",
                max_chars=200,
            ).strip()
            kategori_kustom = ""
            if pilihan_mk == "Lainnya (ketik di bawah)":
                kategori_kustom = st.text_input(
                    "Nama Mata Kuliah Lainnya",
                    placeholder="Contoh: MPK Bahasa Inggris",
                    max_chars=120,
                ).strip()

            st.caption("Waktu Mulai (khusus Kuis untuk deteksi Kuis Sedang Berjalan):")
            km1, km2 = st.columns(2)
            tgl_mulai = km1.date_input(
                "Tanggal Mulai (WIB)",
                value=sekarang_wib.date(),
                min_value=_MIN_DATE,
                max_value=_MAX_DATE,
            )
            jam_mulai = km2.time_input(
                "Jam Mulai (WIB)",
                value=sekarang_wib.time().replace(second=0, microsecond=0),
            )

            st.caption("Waktu Tenggat / Tutup:")
            ks1, ks2 = st.columns(2)
            tgl_selesai = ks1.date_input(
                "Tanggal Tenggat/Tutup (WIB)",
                value=default_selesai.date(),
                min_value=_MIN_DATE,
                max_value=_MAX_DATE,
            )
            jam_selesai = ks2.time_input(
                "Jam Tenggat/Tutup (WIB)",
                value=default_selesai.time().replace(second=0, microsecond=0),
            )
            izinkan_masa_lalu = st.checkbox(
                "Izinkan menyimpan jadwal yang waktunya sudah lewat",
                value=False,
            )
            simpan_manual = st.form_submit_button("Simpan Jadwal Manual", use_container_width=True)

        if simpan_manual:
            nama_bersih = sanitasi_teks(nama, 200)
            if pilihan_mk == "Lainnya (ketik di bawah)":
                kat_mentah = kategori_kustom
            else:
                kat_mentah = kategori_kustom or pilihan_mk
            kat_bersih = sanitasi_teks(kat_mentah, 120)

            if not nama_bersih:
                st.warning("Judul tugas/kuis tidak boleh kosong.")
            elif pilihan_mk == "Lainnya (ketik di bawah)" and not kat_bersih:
                st.warning("Isi nama mata kuliah pada kolom 'Mata Kuliah Lainnya'.")
            else:
                kat_bersih = kat_bersih or "Input Manual"
                dt_selesai_utc = datetime.combine(
                    tgl_selesai, jam_selesai, tzinfo=WIB
                ).astimezone(timezone.utc)
                dt_mulai_utc = None
                valid_waktu = True

                if not izinkan_masa_lalu and dt_selesai_utc <= datetime.now(timezone.utc):
                    st.warning(
                        "Waktu tenggat/tutup sudah lewat. Perbaiki waktunya atau centang opsi di atas."
                    )
                    valid_waktu = False

                if valid_waktu and jenis == "Kuis":
                    dt_mulai_utc = datetime.combine(
                        tgl_mulai, jam_mulai, tzinfo=WIB
                    ).astimezone(timezone.utc)
                    if dt_selesai_utc <= dt_mulai_utc:
                        st.error("Untuk Kuis, waktu tutup harus lebih akhir dari waktu mulai.")
                        valid_waktu = False

                if valid_waktu:
                    uid_unik = secrets.token_hex(4)
                    item_baru = JadwalItem(
                        jadwal_id=(
                            f"Manual::{jenis}::{kat_bersih}::{nama_bersih}::"
                            f"{dt_selesai_utc.strftime('%Y%m%d%H%M')}::{uid_unik}"
                        ),
                        jenis=jenis,
                        nama=nama_bersih,
                        kategori=kat_bersih,
                        waktu_mulai=dt_mulai_utc,
                        waktu_selesai=dt_selesai_utc,
                        selesai=False,
                        sumber="manual",
                    )
                    ok_add, msg_add = tambah_jadwal_manual(npm, item_baru)
                    if ok_add:
                        st.success(msg_add)
                        st.rerun()
                    else:
                        st.error(msg_add)

    with kol_kanan:
        st.markdown(render_section_header_html("Impor Berkas Kalender (.ics)", 1), unsafe_allow_html=True)
        st.caption(
            "Alternatif offline untuk mengimpor file `.ics` hasil ekspor SCELE "
            "(maksimal 5 MB dan 1.000 event)."
        )
        berkas = st.file_uploader("Pilih file .ics", type=["ics"])
        if berkas is not None and st.button("Impor Berkas .ics", type="primary", use_container_width=True):
            if berkas.size > MAX_ICS_SIZE_BYTES:
                st.error("Ukuran berkas melebihi batas 5 MB.")
            else:
                mentah = berkas.getvalue()
                try:
                    teks = mentah.decode("utf-8-sig")
                except UnicodeError:
                    teks = mentah.decode("latin-1", errors="replace")

                try:
                    daftar_item, ringkasan = parse_kalender_ics(
                        teks,
                        kelas_mahasiswa=profil["kelas"],
                        sumber="ics_upload",
                    )
                except ValueError as err:
                    st.error(str(err))
                else:
                    sinkronkan_jadwal_sumber(
                        npm=npm,
                        daftar_baru=daftar_item,
                        sumber="ics_upload",
                        hapus_yang_hilang=False,
                    )
                    pesan_ok = (
                        f"Impor berhasil: {ringkasan.tugas_aktif} tugas dan "
                        f"{ringkasan.kuis_aktif} kuis aktif ditambahkan "
                        f"({ringkasan.disembunyikan_beda_kelas} event beda kelas disaring)."
                    )
                    if ringkasan.terpotong_batas_event:
                        pesan_ok += " Catatan: hanya 1.000 event pertama yang diproses."
                    st.success(pesan_ok)
                    st.rerun()


def render_tab_riwayat_dan_keamanan(npm: str, profil: dict) -> None:
    """Tab riwayat notifikasi in-app, pembaruan URL SCELE, ubah sandi, dan hapus akun."""
    log_notif = ambil_log_notifikasi_ui(npm, batas=30)
    st.markdown(
        render_section_header_html("Riwayat Notifikasi Terkirim", len(log_notif)),
        unsafe_allow_html=True,
    )

    if log_notif:
        if any(not e["dibaca"] for e in log_notif):
            if st.button("Tandai Semua Dibaca"):
                tandai_semua_log_dibaca(npm)
                st.rerun()

        for entri in log_notif:
            waktu_str = format_waktu_wib(entri["waktu_dibuat"]) if entri["waktu_dibuat"] else "-"
            st.markdown(
                render_notification_log_html(
                    judul=entri["judul"],
                    pesan=entri["pesan"],
                    waktu_str=waktu_str,
                    tipe=entri["tipe"],
                    dibaca=entri["dibaca"],
                ),
                unsafe_allow_html=True,
            )
    else:
        st.markdown(
            render_empty_state_html("Belum ada riwayat notifikasi terkirim untuk akun ini."),
            unsafe_allow_html=True,
        )

    kol1, kol2 = st.columns(2)
    with kol1:
        st.markdown(render_section_header_html("URL Kalender SCELE", 1 if profil["punya_url_scele"] else 0), unsafe_allow_html=True)
        st.caption(
            "Status: "
            + ("Terhubung & terenkripsi." if profil["punya_url_scele"] else "Belum terhubung.")
            + " URL lama tidak pernah ditampilkan kembali demi keamanan token."
        )
        with st.form("form_update_url"):
            url_baru = st.text_input(
                "URL Kalender SCELE Baru",
                type="password",
                max_chars=1024,
            ).strip()
            kirim_url = st.form_submit_button("Simpan & Sinkronkan URL Baru")

        if kirim_url:
            ok_url, err_url = validasi_url_scele(url_baru)
            if not ok_url:
                st.error(err_url)
            elif url_sudah_dipakai_npm_lain(url_baru, npm):
                st.error("Tautan kalender SCELE ini tidak dapat digunakan.")
            else:
                with st.spinner("Memverifikasi URL baru dari SCELE..."):
                    isi, err_fetch = ambil_ics_dari_url(url_baru)
                if err_fetch or not isi:
                    st.error(err_fetch or "Gagal memverifikasi URL baru.")
                else:
                    prodi_pdf = None
                    kelas_pdf = None
                    if pdf_tersedia():
                        hasil_pdf, _ = cari_kelas_cached(npm)
                        if hasil_pdf is not None:
                            prodi_pdf, kelas_pdf = hasil_pdf

                    ok_upd, pesan_upd = perbarui_url_scele(
                        npm, url_baru, prodi_baru=prodi_pdf, kelas_baru=kelas_pdf
                    )
                    if ok_upd:
                        sinkronkan_akun_dari_scele(npm)
                        st.success(pesan_upd)
                        peringatan = cek_peringatan_rentang_url(url_baru)
                        if peringatan:
                            st.info(peringatan)
                        st.rerun()
                    else:
                        st.error(pesan_upd)

    with kol2:
        st.markdown(render_section_header_html("Ubah PIN / Kata Sandi", 1), unsafe_allow_html=True)
        with st.form("form_ubah_password"):
            pw_lama = st.text_input("PIN / Kata Sandi Lama", type="password", max_chars=MAX_PASSWORD_LENGTH)
            pw_baru = st.text_input(
                "PIN / Kata Sandi Baru (6–64 karakter)",
                type="password",
                max_chars=MAX_PASSWORD_LENGTH,
            )
            pw_ulang = st.text_input(
                "Ulangi PIN / Kata Sandi Baru",
                type="password",
                max_chars=MAX_PASSWORD_LENGTH,
            )
            kirim_pw = st.form_submit_button("Simpan Kata Sandi Baru")

        if kirim_pw:
            ok_pw, err_pw = validasi_password(pw_baru)
            if not ok_pw:
                st.warning(err_pw)
            elif pw_baru != pw_ulang:
                st.warning("Konfirmasi kata sandi baru tidak cocok.")
            else:
                ok_ubah, pesan_ubah, versi_baru = ubah_password(npm, pw_lama, pw_baru)
                if ok_ubah:
                    _mulai_sesi(
                        npm,
                        versi_baru,
                        ingat_saya=st.session_state.get("auth_persistent", True),
                    )
                    st.success(pesan_ubah + " Sesi lama di perangkat lain otomatis dikeluarkan.")
                else:
                    st.error(pesan_ubah)

    st.write("")
    with st.expander("Zona Berbahaya: Hapus Akun Permanen", expanded=False):
        st.warning(
            "Menghapus akun akan menghapus permanen profil, URL SCELE terenkripsi, jadwal, "
            "pengaturan notifikasi, dan seluruh riwayat milik NPM ini."
        )
        with st.form("form_hapus_akun"):
            pw_hapus = st.text_input(
                "Masukkan PIN / Kata Sandi untuk Konfirmasi",
                type="password",
                max_chars=MAX_PASSWORD_LENGTH,
            )
            konfirm_hapus = st.checkbox("Saya paham seluruh data akan terhapus permanen.")
            btn_hapus = st.form_submit_button("Hapus Akun Permanen")

        if btn_hapus:
            if not konfirm_hapus:
                st.warning("Centang kotak konfirmasi terlebih dahulu.")
            else:
                ok_del, msg_del = hapus_akun_permanen(npm, pw_hapus)
                if ok_del:
                    _bersihkan_sesi()
                    st.session_state["auth_notice"] = msg_del
                    st.rerun()
                else:
                    st.error(msg_del)


def render_dashboard(npm: str) -> None:
    """Merender dashboard utama Clean Daylight Academic."""
    profil = ambil_profil_akun(npm)
    if profil is None:
        _bersihkan_sesi()
        st.rerun()
        return

    # Tampilkan Recovery Code SEKALI SAJA setelah pendaftaran baru
    if "recovery_code_sekali" in st.session_state:
        st.warning(
            "Simpan **Kode Pemulihan** ini di tempat aman (hanya tampil satu kali) "
            "untuk mereset PIN/kata sandi bila lupa:"
        )
        st.code(st.session_state["recovery_code_sekali"], language=None)
        if st.button("Saya sudah mencatat Kode Pemulihan", type="primary"):
            st.session_state.pop("recovery_code_sekali", None)
            st.rerun()

    if "flash_success" in st.session_state:
        st.success(st.session_state.pop("flash_success"))
    if "flash_warning" in st.session_state:
        st.info(st.session_state.pop("flash_warning"))

    terakhir_sync_teks = (
        format_jam_wib(profil["terakhir_sync"]) if profil["terakhir_sync"] else None
    )

    h1, h2, h3 = st.columns([7.2, 1.8, 1.0], vertical_alignment="center")
    h1.markdown(
        render_topbar_html(
        npm=profil["npm"],
        prodi=profil["prodi"],
        terakhir_sync_teks=terakhir_sync_teks,
    ),
    unsafe_allow_html=True,
)

    if h2.button(
        "Sinkronkan",
        type="primary" if profil["punya_url_scele"] else "secondary",
        use_container_width=True,
    ):
        if not profil["punya_url_scele"]:
            st.warning("Hubungkan URL SCELE di tab Riwayat & Keamanan terlebih dahulu.")
        else:
            with st.spinner("Mengambil jadwal terbaru dari SCELE..."):
                ok, pesan, _ = sinkronkan_akun_dari_scele(npm)
            if ok:
                st.success(pesan)
                st.rerun()
            else:
                st.error(pesan)

    if h3.button("Keluar", use_container_width=True):
        _bersihkan_sesi()
        st.rerun()

    # Banner Kuis Sedang Berjalan (hanya muncul bila ada kuis aktif saat ini)
    panel_live_monitor(npm)

    # Hitung cepat jumlah jadwal belum selesai untuk badge di tab Jadwal
    jml_belum_selesai = sum(
        1 for j in ambil_jadwal_user(npm, sertakan_berakhir=False) if not j.selesai
    )
    label_tab_jadwal = f"Jadwal ({jml_belum_selesai})" if jml_belum_selesai > 0 else "Jadwal"

    t_jadwal, t_notif, t_manual, t_riwayat = st.tabs([
        label_tab_jadwal,
        "Notifikasi",
        "+ Tambah / .ics",
        "Riwayat & Akun",
    ])

    with t_jadwal:
        render_tab_jadwal(npm, profil["prodi"])
    with t_notif:
        render_tab_pengaturan_notifikasi(npm, profil)
    with t_manual:
        render_tab_manual_dan_ics(npm, profil)
    with t_riwayat:
        with st.expander("Info Kelas & Status Sinkronisasi", expanded=False):
            if profil["terakhir_sync"]:
                st.write(f"**Sinkronisasi terakhir:** {format_waktu_wib(profil['terakhir_sync'])}")
            if profil["status_sync"]:
                st.write(f"**Status:** {escape_markdown(profil['status_sync'])}")

            if not profil["terverifikasi_scele"]:
                st.info(
                    "Hubungkan URL Kalender SCELE kamu di bawah untuk mengaktifkan "
                    "auto-sync dan verifikasi pembagian kelas otomatis."
                )
            elif profil["kelas"]:
                st.write(f"**Daftar Kelas ({escape_markdown(profil['prodi'])}):**")
                for matkul, nama_kelas in profil["kelas"].items():
                    if nama_kelas is None:
                        st.write(f"- **{escape_markdown(matkul)}**")
                    else:
                        st.write(f"- **{escape_markdown(matkul)}:** {escape_markdown(nama_kelas)}")
        render_tab_riwayat_dan_keamanan(npm, profil)

def _baca_tema_cookie() -> bool:
    try:
        cookies = getattr(getattr(st, "context", None), "cookies", None)
        if cookies is None:
            return False
        return str(cookies.get("pn_theme") or "").strip().lower() == "dark"
    except Exception:
        return False


def _simpan_tema_cookie(gelap: bool) -> None:
    nilai = "dark" if gelap else "light"
    _render_js_tersembunyi(
        f"""
        <script>
        (function() {{
            var secure = window.location.protocol === 'https:' ? '; Secure' : '';
            var c = 'pn_theme={nilai}; path=/; max-age=31536000; SameSite=Lax' + secure;
            try {{ window.parent.document.cookie = c; }} catch (e) {{}}
            try {{ document.cookie = c; }} catch (e) {{}}
        }})();
        </script>
        """
    )


def _baca_tema_cookie() -> bool:
    try:
        cookies = getattr(getattr(st, "context", None), "cookies", None)
        if cookies is None:
            return False
        return str(cookies.get("pn_theme") or "").strip().lower() == "dark"
    except Exception:
        return False


def _simpan_tema_cookie(gelap: bool) -> None:
    nilai = "dark" if gelap else "light"
    _render_js_tersembunyi(
        f"""
        <script>
        (function() {{
            var secure = window.location.protocol === 'https:' ? '; Secure' : '';
            var c = 'pn_theme={nilai}; path=/; max-age=31536000; SameSite=Lax' + secure;
            try {{ window.parent.document.cookie = c; }} catch (e) {{}}
            try {{ document.cookie = c; }} catch (e) {{}}
        }})();
        </script>
        """
    )


def tampilkan_tema(mode_auth: bool) -> None:
    if "mode_gelap" not in st.session_state:
        st.session_state["mode_gelap"] = _baca_tema_cookie()
        st.session_state["_tema_cookie_tersimpan"] = st.session_state["mode_gelap"]

    with st.container(key="pilihan_tema"):
        gelap = st.toggle("🌙 Mode gelap", key="mode_gelap")

    if st.session_state.get("_tema_cookie_tersimpan") != gelap:
        _simpan_tema_cookie(gelap)
        st.session_state["_tema_cookie_tersimpan"] = gelap

    css = ambil_css_utama(mode_auth=mode_auth)

    if gelap:
        # Warna kiri berasal dari tema asli, warna kanan untuk mode gelap.
        palet = {
            "#F6F7FA": "#101520",  # Latar halaman
            "#FFFFFF": "#1B2332",  # Kartu, form, dan input
            "#EEF0F5": "#242E40",
            "#EAECEF": "#242E40",  # Latar navigasi tab
            "#F8FAFC": "#222C3D",
            "#FCFDFF": "#1B2332",
            "#FCFDFC": "#192D26",
            "#DDE2EC": "#364155",  # Garis tepi
            "#D5DCE6": "#455168",
            "#CBD5E1": "#526077",
            "#0F172A": "#EDF1FA",  # Teks utama
            "#475569": "#C2CCDD",  # Teks pendukung
            "#64748B": "#ABB8CB",
            "#070C9B": "#ADB9FF",  # Aksen biru
            "#05087A": "#C8D0FF",
            "#EEF0FF": "#252F51",
            "#C7D2FE": "#485780",
            "#B91C1C": "#FFADB5",  # Mendesak
            "#FEF2F2": "#392029",
            "#FECACA": "#754151",
            "#9A3412": "#FFC58F",  # Peringatan
            "#FFF7ED": "#39291D",
            "#FED7AA": "#785238",
            "#15803D": "#9BE4B2",  # Selesai
            "#F0FDF4": "#192F29",
            "#BBF7D0": "#375D4D",
            "#334155": "#D1DBEA",  # Status netral
            "#F1F5F9": "#253042",
            "#E2E8F0": "#414F64",
        }

        for warna_terang, warna_gelap in palet.items():
            css = css.replace(warna_terang, warna_gelap)

        css = css.replace("color-scheme: light", "color-scheme: dark")
        css = css.replace(
            "rgba(255, 255, 255, 0.78)",
            "rgba(45, 56, 78, 0.95)",
        )

        css += """
<style>
.stApp {
    --text-color: #EDF1FA;
    --background-color: #101520;
    --secondary-background-color: #242E40;
}
/* Judul Tab (Masuk, Daftar Baru, Reset Sandi, Jadwal, Notifikasi, dll.) */
.stTabs [data-baseweb="tab-list"] {
    background-color: #1E2738 !important;
    border-color: #455168 !important;
}
.stTabs button[data-baseweb="tab"],
.stTabs button[data-baseweb="tab"] div,
.stTabs button[data-baseweb="tab"] p,
.stTabs button[data-baseweb="tab"] span {
    color: #CBD5E1 !important;
    -webkit-text-fill-color: #CBD5E1 !important;
}
.stTabs button[data-baseweb="tab"]:hover,
.stTabs button[data-baseweb="tab"]:hover div,
.stTabs button[data-baseweb="tab"]:hover p,
.stTabs button[data-baseweb="tab"]:hover span {
    background-color: rgba(255, 255, 255, 0.08) !important;
    color: #FFFFFF !important;
    -webkit-text-fill-color: #FFFFFF !important;
}
.stTabs button[data-baseweb="tab"][aria-selected="true"] {
    background-color: #2A364D !important;
    border-color: #64748B !important;
}
.stTabs button[data-baseweb="tab"][aria-selected="true"],
.stTabs button[data-baseweb="tab"][aria-selected="true"] div,
.stTabs button[data-baseweb="tab"][aria-selected="true"] p,
.stTabs button[data-baseweb="tab"][aria-selected="true"] span {
    color: #FFFFFF !important;
    -webkit-text-fill-color: #FFFFFF !important;
}

/* Kolom Pengisian (Input, Password, Number, Date/Time, Selectbox) agar kontras dengan form */
[data-testid="stTextInputRootElement"],
[data-testid="stNumberInputContainer"],
[data-baseweb="input"],
[data-baseweb="base-input"],
[data-baseweb="select"] > div {
    background-color: #253045 !important;
    border: 1px solid #64748B !important;
}
input,
select,
textarea,
.stTextInput input,
.stNumberInput input,
.stDateInput input,
.stTimeInput input,
.stTextArea textarea,
[data-baseweb="input"] input,
[data-baseweb="base-input"] input,
[data-baseweb="select"] input {
    background-color: #253045 !important;
    color: #F8FAFC !important;
    -webkit-text-fill-color: #F8FAFC !important;
    caret-color: #ADB9FF !important;
}
[data-baseweb="select"] > div > div,
[data-baseweb="select"] span {
    color: #F8FAFC !important;
    -webkit-text-fill-color: #F8FAFC !important;
}
[data-baseweb="input"] button svg,
[data-baseweb="select"] svg {
    fill: #CBD5E1 !important;
    color: #CBD5E1 !important;
}
.stTextInput input::placeholder,
.stNumberInput input::placeholder,
.stTextArea textarea::placeholder {
    color: #94A3B8 !important;
    -webkit-text-fill-color: #94A3B8 !important;
}
[data-baseweb="input"]:focus-within,
[data-baseweb="base-input"]:focus-within,
[data-baseweb="select"] > div:focus-within {
    border-color: #ADB9FF !important;
    box-shadow: 0 0 0 2px rgba(173, 185, 255, 0.25) !important;
}

/* Teks markdown umum, list, spinner, & checkbox/toggle */
[data-testid="stMarkdownContainer"] > p,
[data-testid="stMarkdownContainer"] > ul li,
[data-testid="stMarkdownContainer"] > ol li,
[data-testid="stMarkdownContainer"] > p strong,
[data-testid="stSpinner"] p,
[data-testid="stCheckbox"] label p,
[data-testid="stRadio"] label p {
    color: #EDF1FA !important;
}
/* Caption & label form */
[data-testid="stCaptionContainer"],
[data-testid="stCaptionContainer"] *,
[data-testid="stWidgetLabel"],
[data-testid="stWidgetLabel"] p,
[data-testid="stWidgetLabel"] label {
    color: #C2CCDD !important;
}
/* Expander */
[data-testid="stExpander"] summary {
    background-color: #242E40 !important;
    border-color: #364155 !important;
}

[data-testid="stExpander"] summary:hover {
    background-color: #313E56 !important;
}

[data-testid="stExpander"] summary p,
[data-testid="stExpander"] summary span,
[data-testid="stExpander"] summary svg {
    color: #EDF1FA !important;
    fill: #EDF1FA !important;
    -webkit-text-fill-color: #EDF1FA !important;
}

/* Fix dropdown dark mode */
[data-testid="stSelectbox"] [role="group"] {
    background-color: #253045 !important;
    border-color: #64748B !important;
    color-scheme: dark !important;
}

[data-testid="stSelectbox"] button {
    background: #253045 !important;
    color: #EDF1FA !important;
    border: none !important;
}

[data-testid="stSelectbox"] button:hover {
    background: #313E56 !important;
}

[data-testid="stSelectbox"] button svg {
    background: transparent !important;
    color: #CBD5E1 !important;
    fill: #CBD5E1 !important;
}

/* Dropdown options menu */
[data-testid="stSelectboxVirtualDropdown"],
[data-testid="stSelectboxVirtualDropdown"] [role="listbox"],
[data-testid="stSelectboxVirtualDropdown"] [role="option"] {
    background-color: #253045 !important;
    color: #EDF1FA !important;
}

[data-testid="stSelectboxVirtualDropdown"] [role="option"]:hover,
[data-testid="stSelectboxVirtualDropdown"] [role="option"][aria-selected="true"] {
    background-color: #384761 !important;
}

/* Fix dropdown menu borders in dark mode */
[data-testid="stSelectboxVirtualDropdown"],
[data-testid="stSelectboxVirtualDropdown"] [role="listbox"] {
    border: 1px solid #64748B !important;
    border-radius: 8px !important;
    background-color: #253045 !important;
    box-shadow: none !important;
    outline: none !important;
}

/* Fix Date & Time Input Dark Mode */
[data-testid="stDateInputField"],
[data-testid="stTimeInputField"],
[data-testid="stDateInput"] [role="group"],
[data-testid="stTimeInput"] [role="group"] {
    background: #253045 !important;
    border-color: #64748B !important;
    color-scheme: dark !important;
}

/* Date and time segments */
[data-testid="stDateInput"] [role="spinbutton"],
[data-testid="stTimeInput"] [role="spinbutton"],
[data-testid="stDateInputField"] span,
[data-testid="stTimeInputField"] span {
    background: transparent !important;
    color: #EDF1FA !important;
    -webkit-text-fill-color: #EDF1FA !important;
}

/* Calendar and clock buttons */
[data-testid="stDateInput"] button,
[data-testid="stTimeInput"] button {
    background: #253045 !important;
    color: #CBD5E1 !important;
}

/* Calendar and clock icons */
[data-testid="stDateInput"] svg,
[data-testid="stTimeInput"] svg {
    background: transparent !important;
    color: #CBD5E1 !important;
    fill: #CBD5E1 !important;
}
/* Fix remaining Time Input white edges */
[data-testid="stTimeInput"] [role="group"],
[data-testid="stTimeInputField"] {
    background: #253045 !important;
    border: 1px solid #64748B !important;
    border-radius: 8px !important;
    box-shadow: none !important;
    outline: none !important;
    overflow: hidden;
}

[data-testid="stTimeInput"] [role="group"]:focus-within {
    border-color: #ADB9FF !important;
}
/* Fix outer Time Input container */
[data-testid="stTimeInputTimeDisplay"],
[data-testid="stTimeInputTimeDisplay"] > div {
    background-color: #253045 !important;
    border: none !important;
    box-shadow: none !important;
    outline: none !important;
    border-radius: 8px !important;
}

/* Keep only one visible border */
[data-testid="stTimeInputTimeDisplay"] [role="group"] {
    border: 1px solid #64748B !important;
}

[data-testid="stTimeInputTimeDisplay"] [role="group"]:focus-within {
    border-color: #ADB9FF !important;
}

/* Fix inner containers and time separator */
[data-testid="stTimeInputField"] *,
[data-testid="stTimeInput"] [role="group"] * {
    background-color: transparent !important;
    color: #EDF1FA !important;
    -webkit-text-fill-color: #EDF1FA !important;
}

/* Fix focus appearance */
[data-testid="stTimeInput"] [role="group"]:focus-within {
    border-color: #ADB9FF !important;
}
/* Tombol unggah file, st.code, & kalender */
[data-testid="stFileUploaderDropzone"] button {
    background-color: #242E40 !important;
    color: #EDF1FA !important;
    border-color: #526077 !important;
}
[data-testid="stCode"] pre,
[data-testid="stCode"] code {
    background-color: #161E2E !important;
    color: #EDF1FA !important;
}
/* Calendar popup dark mode */
[data-testid="stDateInputCalendar"],
[role="dialog"]:has([data-testid="stDateInputCalendar"]),
.react-aria-Popover:has([data-testid="stDateInputCalendar"]) {
    background-color: #253045 !important;
    color: #EDF1FA !important;
    border-color: #64748B !important;
    color-scheme: dark !important;
}

/* Calendar text and dates */
[data-testid="stDateInputCalendar"] * {
    color: #EDF1FA !important;
    -webkit-text-fill-color: #EDF1FA !important;
}

/* Calendar buttons */
[data-testid="stDateInputCalendar"] button {
    background-color: transparent !important;
}

/* Hovered dates */
[data-testid="stDateInputCalendar"] button:hover,
[data-testid="stDateInputCalendar"] [data-hovered="true"] {
    background-color: #384761 !important;
    border-radius: 6px !important;
}

/* Selected date */
[data-testid="stDateInputCalendar"] [data-selected="true"] {
    background-color: #4F60C4 !important;
    border-radius: 6px !important;
    color: #FFFFFF !important;
}

/* Disabled and unavailable dates */
[data-testid="stDateInputCalendar"] [data-disabled="true"],
[data-testid="stDateInputCalendar"] [data-outside-month="true"] {
    opacity: 0.4 !important;
}
/* Tombol sekunder & download (termasuk yang punya tooltip help=...) agar kontras di mode gelap */
.stButton button[data-testid="stBaseButton-secondary"],
.stButton button:not([kind="primary"]):not([data-testid="stBaseButton-primary"]),
.stDownloadButton button {
    background-color: #242E40 !important;
    border: 1px solid #64748B !important;
    color: #F8FAFC !important;
}
.stButton button[data-testid="stBaseButton-secondary"] *,
.stButton button:not([kind="primary"]):not([data-testid="stBaseButton-primary"]) *,
.stDownloadButton button * {
    color: #F8FAFC !important;
    -webkit-text-fill-color: #F8FAFC !important;
}
.stButton button[data-testid="stBaseButton-secondary"]:hover,
.stButton button:not([kind="primary"]):not([data-testid="stBaseButton-primary"]):hover,
.stDownloadButton button:hover {
    background-color: #313E56 !important;
    border-color: #94A3B8 !important;
}

/* Tooltip pop-up (hover help), ikon ?, isi expander, file uploader, & toast */
[data-baseweb="tooltip"],
[role="tooltip"],
[data-testid="stTooltipContent"],
[data-testid="stToast"] {
    background-color: #0F172A !important;
    border: 1px solid #64748B !important;
    color: #F8FAFC !important;
}
[data-baseweb="tooltip"] *,
[role="tooltip"] *,
[data-testid="stTooltipContent"] *,
[data-testid="stToast"] * {
    color: #F8FAFC !important;
    -webkit-text-fill-color: #F8FAFC !important;
}
[data-testid="stTooltipIcon"] svg {
    color: #CBD5E1 !important;
    fill: #CBD5E1 !important;
}
[data-testid="stExpanderDetails"] p,
[data-testid="stExpanderDetails"] li,
[data-testid="stExpanderDetails"] span,
[data-testid="stFileUploaderFileName"],
[data-testid="stFileUploaderDropzone"] small,
[data-testid="stFileUploaderDropzone"] span {
    color: #EDF1FA !important;
}
/* Alert bawaan Streamlit punya latar terang sendiri */
[data-testid="stAlert"] [data-testid="stMarkdownContainer"],
[data-testid="stAlert"] [data-testid="stMarkdownContainer"] * {
    color: #172033 !important;
    -webkit-text-fill-color: #172033 !important;
}
</style>
"""

    # Desktop: pojok kanan atas. Layar sempit: rata kanan di atas konten.
    css += """
<style>
/* Hide invisible JavaScript iframe */
[data-testid="stElementContainer"][width="1px"][height="1px"] {
    opacity: 0 !important;
    pointer-events: none !important;
}
.st-key-pilihan_tema {
    width: fit-content !important;
    margin-left: auto;
}
.st-key-pilihan_tema label {
    padding: 0.35rem 0.75rem;
    border: 1px solid var(--border-hairline);
    border-radius: 999px;
    background: var(--bg-surface);
}
.st-key-pilihan_tema label p {
    color: var(--ink-primary) !important;
}
@media (min-width: 800px) {
    .st-key-pilihan_tema {
        position: fixed !important;
        top: 2.7rem;
        right: 1rem;
        left: auto;
        z-index: 20;
    }
    .block-container {
        padding-top: 5.8rem !important;
    }
}
</style>
"""
    st.html(css)

def main() -> None:
    npm_login = _pastikan_sesi_masih_sah()
    # Suntikkan CSS Template Resmi Fasilkom UI (lebar 500px untuk Auth, 1060px untuk Dashboard)
    tampilkan_tema(mode_auth=(npm_login is None))
    # Sinkronkan cookie browser bila ada aksi login/logout tertunda
    _sinkronkan_cookie_browser()

    if not npm_login:
        render_halaman_autentikasi()
    else:
        render_dashboard(npm_login)


if __name__ == "__main__":
    main()
