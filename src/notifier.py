"""
Mesin notifikasi otomatis berkeandalan tinggi untuk Panda Ngantuk
(Mendukung mode lokal Windows maupun server multi-user).

Perbaikan keandalan & arsitektur multi-user:
1. Isolasi kanal notifikasi per-user:
   - In-App Notification Center (`log_notifikasi_ui`) per NPM.
   - Discord Webhook privat per NPM (terenkripsi di SQLite, anti-SSRF) agar
     notifikasi tetap sampai ke HP/laptop masing-masing user saat jalan di server.
   - Windows Desktop Toast (`windows-toasts`) otomatis dimatikan saat `SERVER_MODE=1`
     dan bersifat opt-in lokal agar notifikasi privat tidak bocor ke layar server.
2. Anti-duplikat multi-proses (Zero TOCTOU):
   - Menggunakan batch read (`ambil_peta_riwayat_notifikasi_npm`) + klaim atomik
     `klaim_notifikasi_atomik()` (`BEGIN IMMEDIATE`) SEBELUM mengirim notifikasi keluar.
   - Dilindungi distributed database lease (`worker_lease`) untuk mencegah tabrakan
     antara `app.py`, `worker.py`, atau beberapa instance server.
3. Non-blocking parallel auto-sync:
   - Evaluasi notifikasi dijalankan LEBIH DULU sebelum network I/O agar kuis berjalan
     tidak pernah terlambat karena URL lain timeout.
   - `auto_sync_semua_akun()` memakai `ThreadPoolExecutor` terbatas (`MAX_SYNC_WORKERS`).
4. Quiet Hours (Jam Tenang) dengan opsi kuis sedang berjalan tetap menembus.
5. Pembersihan otomatis retensi data kedaluwarsa (`bersihkan_data_kedaluwarsa`).
"""

import json
import logging
import os
import secrets
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from src.calendar_sync import sinkronkan_akun_dari_scele
from src.config import (
    DB_PATH,
    DEFAULT_WORKER_POLL_SECONDS,
    MAX_SYNC_WORKERS,
    SECRET_KEY_PATH,
    SERVER_MODE,
    WORKER_LEASE_SECONDS,
    BASE_DIR
)
from src.database import (
    ambil_aturan_pengingat,
    ambil_discord_webhook_terdekripsi,
    ambil_jadwal_user,
    ambil_peta_riwayat_notifikasi_npm,
    ambil_semua_akun_untuk_sync,
    ambil_semua_pengaturan_aktif,
    bersihkan_data_kedaluwarsa,
    catat_log_ui_saja,
    inisialisasi_db,
    klaim_notifikasi_atomik,
    lepas_lease_worker,
    peroleh_lease_worker,
)
from src.models import (
    PengaturanNotifikasi,
    dalam_quiet_hours,
    format_aturan_menit,
    format_jam_wib,
    format_sisa_waktu,
    format_waktu_wib,
)
from src.security import cek_host_bukan_ip_privat, validasi_url_discord_webhook

JUDUL_PENGINGAT = {
    7 * 1440: "Bangun Dulu, Bestie",
    3 * 1440: "Gas Sebelum Begadang",
    1440: "Snooze Terakhir!",
    12 * 60: "Udah Sampai Mana Nich?",
    6 * 60: "Yuk, Gas Tipis-Tipis Lagi",
    3 * 60: "Saatnya Cek Final",
    60: "Udah Klik Submit Belum?",
}

logger = logging.getLogger("panda_ngantuk.notifier")

try:
    if sys.platform == "win32" and not SERVER_MODE:
        from windows_toasts import Toast, ToastDisplayImage, WindowsToaster
    else:
        Toast = None
        WindowsToaster = None
except ImportError:
    Toast = None
    WindowsToaster = None

_WORKER_LOCK = threading.Lock()
_WORKER_THREAD: Optional[threading.Thread] = None
_WORKER_STOP_EVENT = threading.Event()
_WORKER_ID = f"pid-{os.getpid()}-{secrets.token_hex(4)}"


class _NoRedirectHandler(HTTPRedirectHandler):
    """Menolak seluruh HTTP redirect untuk webhook eksternal (anti-SSRF)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise URLError("Redirect tidak diizinkan untuk pengiriman webhook.")


_PS_WINRT_TOAST = (
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
    "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; "
    "$t = [System.Security.SecurityElement]::Escape($env:PN_TOAST_TITLE); "
    "$l1 = [System.Security.SecurityElement]::Escape($env:PN_TOAST_LINE1); "
    "$l2 = [System.Security.SecurityElement]::Escape($env:PN_TOAST_LINE2); "
    "$img = [System.Security.SecurityElement]::Escape($env:PN_TOAST_IMG); "
    "$imgTag = if ($img) { \"<image placement='appLogoOverride' src='$img'/>\" } else { \"\" }; "
    "$xmlStr = \"<toast><visual><binding template='ToastGeneric'>$imgTag<text>$t</text><text>$l1</text><text>$l2</text></binding></visual>"
    "<audio src='ms-winsoundevent:Notification.Default'/></toast>\"; "
    "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
    "$xml.LoadXml($xmlStr); "
    "$toast = New-Object Windows.UI.Notifications.ToastNotification $xml; "
    "$appId = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'; "
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)"
)

_PS_BALLOON_FALLBACK = (
    "Add-Type -AssemblyName System.Windows.Forms; "
    "Add-Type -AssemblyName System.Drawing; "
    "$n = New-Object System.Windows.Forms.NotifyIcon; "
    "$n.Icon = [System.Drawing.SystemIcons]::Information; "
    "$n.BalloonTipTitle = $env:PN_TOAST_TITLE; "
    "$n.BalloonTipText = ($env:PN_TOAST_LINE1 + \"`n\" + $env:PN_TOAST_LINE2).Trim(); "
    "$n.Visible = $true; "
    "$n.ShowBalloonTip(8000); "
    "Start-Sleep -Milliseconds 1500; "
    "$n.Dispose()"
)


def _kirim_toast_winrt_powershell(judul: str, pesan: str, gambar_path: Optional[Path] = None) -> bool:
    """
    Mengirim notifikasi native Windows 10/11 langsung ke Notification Center
    memakai WinRT bawaan Windows tanpa dependensi pip tambahan.
    Teks diteruskan murni lewat environment variable (nol celah command/XML injection).
    """
    baris = [b.strip() for b in str(pesan or "").splitlines() if b.strip()]
    line1 = baris[0] if len(baris) >= 1 else ""
    line2 = " · ".join(baris[1:]) if len(baris) >= 2 else ""

    env = os.environ.copy()
    env["PN_TOAST_TITLE"] = str(judul or "Panda Ngantuk")[:200]
    env["PN_TOAST_LINE1"] = line1[:240]
    env["PN_TOAST_LINE2"] = line2[:240]
    env["PN_TOAST_IMG"] = (
        gambar_path.resolve().as_uri()
        if gambar_path is not None and gambar_path.is_file()
        else ""
    )

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for skrip in (_PS_WINRT_TOAST, _PS_BALLOON_FALLBACK):
        try:
            res = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-WindowStyle",
                    "Hidden",
                    "-Command",
                    skrip,
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
                shell=False,
                creationflags=flags,
            )
            if res.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError) as err:
            logger.warning("Fallback Windows Toast gagal: %s", type(err).__name__)
    return False

def pilih_path_gambar_urgensi(urgensi: str, sisa_detik: float) -> Optional[Path]:
    if urgensi in ("Selesai", "Berakhir"):
        nama = "No Active Deadline.png"
    elif 0 < sisa_detik < 3 * 3600:
        nama = "less than 3 hours.png"
    else:
        nama = {
            "Dalam 7 hari": "More Then 3 Days.png",
            "Dalam 3 hari": "1-3 dAYS.png",
            "Mendesak": "3-24 haours.png",
            "Sedang Berjalan": "less than 3 hours.png",
            "Mendatang" : "More Then 3 Days.png",
        }.get(urgensi)
    if not nama:
        return None
    p = BASE_DIR / "assets" / nama
    return p if p.is_file() else None

def kirim_desktop_toast(judul: str, pesan: str, gambar_path: Optional[Path] = None) -> bool:
    """
    Mengirim notifikasi desktop langsung ke perangkat Windows (hanya mode lokal non-server):
    1. Coba pustaka `windows-toasts` jika terpasang.
    2. Jika belum terpasang/gagal, otomatis pakai Native Windows 10/11 WinRT Toast
       (dengan fallback BalloonTip) agar selalu muncul langsung di perangkat Windows!
    """
    if SERVER_MODE or sys.platform != "win32":
        return False

    if Toast is not None and WindowsToaster is not None:
        try:
            notifikasi = Toast()
            notifikasi.text_fields = [judul, pesan]
            if gambar_path is not None and gambar_path.is_file():
                notifikasi.AddImage(ToastDisplayImage.fromPath(str(gambar_path)))
            WindowsToaster("Panda Ngantuk").show_toast(notifikasi)
            return True
        except Exception as err:
            logger.warning("windows-toasts gagal (%s), beralih ke WinRT native.", type(err).__name__)

    return _kirim_toast_winrt_powershell(judul, pesan, gambar_path=gambar_path)


def kirim_discord_webhook(webhook_url: str, judul: str, pesan: str) -> bool:
    """Mengirim notifikasi privat ke Discord Webhook milik akun secara aman (anti-SSRF)."""
    ok, _ = validasi_url_discord_webhook(webhook_url)
    if not ok or not webhook_url.strip():
        return False

    host = (urlsplit(webhook_url.strip()).hostname or "").lower()
    ok_dns, _ = cek_host_bukan_ip_privat(host)
    if not ok_dns:
        return False

    payload = json.dumps({
        "username": "Panda Ngantuk",
        "content": f"**{judul}**\n{pesan}",
    }).encode("utf-8")

    req = Request(
        webhook_url.strip(),
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "PandaNgantuk-DeadlineNotifier/2.0",
        },
        method="POST",
    )
    opener = build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except (HTTPError, URLError, TimeoutError, OSError) as err:
        logger.warning("Gagal mengirim Discord Webhook: %s", type(err).__name__)
        return False


def _kirim_melalui_kanal_user(
    npm: str,
    judul: str,
    pesan: str,
    pakai_discord: bool,
    pakai_desktop: bool,
    db_path: Path = DB_PATH,
    key_path: Path = SECRET_KEY_PATH,
    gambar_path: Optional[Path] = None
) -> bool:
    """Mengirim notifikasi melalui kanal eksternal yang diizinkan oleh pengaturan NPM."""
    berhasil = False

    if pakai_discord:
        try:
            webhook = ambil_discord_webhook_terdekripsi(npm, db_path, key_path)
        except (ValueError, RuntimeError):
            webhook = None
        if webhook:
            if kirim_discord_webhook(webhook, judul, pesan):
                berhasil = True

    if pakai_desktop and not SERVER_MODE:
        if kirim_desktop_toast(judul, pesan, gambar_path=gambar_path):
            berhasil = True

    return berhasil


def _sync_satu_akun(
    akun: dict,
    now: datetime,
    db_path: Path,
    key_path: Path,
    pengirim: Optional[Callable[[str, str], bool]] = None,
) -> bool:
    """Menyinkronkan satu akun SCELE; dijalankan di worker pool agar non-blocking."""
    npm = akun["npm"]
    terakhir = akun["terakhir_sync"]

    ok, _, detail = sinkronkan_akun_dari_scele(
        npm=npm,
        db_path=db_path,
        key_path=key_path,
    )
    if not ok or not detail:
        return False

    # Kirim notifikasi perubahan hanya untuk sinkronisasi lanjutan (bukan registrasi awal)
    if terakhir is not None and akun["notif_jadwal_baru"]:
        perubahan = detail["perubahan"]
        for item in perubahan["baru"]:
            judul = f"{item.jenis} Baru di SCELE: {item.nama}"
            pesan = f"{item.kategori}\nTenggat: {format_waktu_wib(item.waktu_selesai)}"
            catat_log_ui_saja(npm, "jadwal_update", judul, pesan, now, db_path)
            if pengirim is not None:
                pengirim(judul, pesan)
            else:
                _kirim_melalui_kanal_user(
                    npm, judul, pesan,
                    pakai_discord=akun["notif_discord_aktif"],
                    pakai_desktop=akun["notif_desktop_lokal"],
                    db_path=db_path,
                    key_path=key_path,
                )

        for item in perubahan["diubah"]:
            judul = f"Jadwal {item.jenis} Diubah: {item.nama}"
            pesan = f"{item.kategori}\nTenggat baru: {format_waktu_wib(item.waktu_selesai)}"
            catat_log_ui_saja(npm, "jadwal_update", judul, pesan, now, db_path)
            if pengirim is not None:
                pengirim(judul, pesan)
            else:
                _kirim_melalui_kanal_user(
                    npm, judul, pesan,
                    pakai_discord=akun["notif_discord_aktif"],
                    pakai_desktop=akun["notif_desktop_lokal"],
                    db_path=db_path,
                    key_path=key_path,
                )

    return True


def auto_sync_semua_akun(
    sekarang: Optional[datetime] = None,
    db_path: Path = DB_PATH,
    key_path: Path = SECRET_KEY_PATH,
    pengirim: Optional[Callable[[str, str], bool]] = None,
) -> int:
    """
    Menarik kalender SCELE secara paralel (ThreadPoolExecutor terbatas) untuk semua
    akun yang sudah melewati interval `auto_sync_menit`.
    """
    now = sekarang or datetime.now(timezone.utc)
    kandidat: list[dict] = []

    for akun in ambil_semua_akun_untuk_sync(db_path):
        interval = akun["auto_sync_menit"]
        if interval <= 0:
            continue
        terakhir = akun["terakhir_sync"]
        if terakhir is not None and (now - terakhir) < timedelta(minutes=interval):
            continue
        kandidat.append(akun)

    if not kandidat:
        return 0

    berhasil = 0
    pekerja = min(MAX_SYNC_WORKERS, len(kandidat))
    with ThreadPoolExecutor(max_workers=pekerja) as pool:
        futures = [
            pool.submit(_sync_satu_akun, akun, now, db_path, key_path, pengirim)
            for akun in kandidat
        ]
        for fut in futures:
            try:
                if fut.result():
                    berhasil += 1
            except Exception as err:
                logger.warning("Error pada salah satu tugas auto-sync: %s", type(err).__name__)

    return berhasil


def cek_dan_kirim_notifikasi(
    sekarang: Optional[datetime] = None,
    db_path: Path = DB_PATH,
    pengirim: Optional[Callable[[str, str], bool]] = None,
    key_path: Path = SECRET_KEY_PATH,
) -> list[dict]:
    """
    Mengevaluasi jadwal aktif semua akun secara hemat kueri (batch read) dan
    aman multi-proses (klaim atomik di DB sebelum mengirim pesan keluar).

    Jika `pengirim` diberikan (mis. mock pada unit test), fungsi tersebut yang dipanggil;
    jika `None`, sistem otomatis mengirim lewat kanal masing-masing NPM (Discord/Toast lokal).
    """
    now = sekarang or datetime.now(timezone.utc)
    terkirim: list[dict] = []

    for pengaturan in ambil_semua_pengaturan_aktif(db_path):
        npm = pengaturan.npm
        aturan_menit = sorted(m for _, m in ambil_aturan_pengingat(npm, db_path))
        daftar_jadwal = ambil_jadwal_user(npm, sertakan_berakhir=False, sekarang=now, db_path=db_path)
        if not daftar_jadwal:
            continue

        # 1 query batch per akun (menghilangkan N+1 query!)
        peta_riwayat = ambil_peta_riwayat_notifikasi_npm(npm, db_path)
        sedang_quiet = dalam_quiet_hours(pengaturan, now)

        def _dispatch(
            jadwal_id: str,
            kunci: str,
            tipe_ui: str,
            judul: str,
            pesan: str,
            ulang_menit: int = 0,
            gambar_path: Optional[Path] = None
        ) -> bool:
            # Klaim atomik di DB: jika 2 worker berpacu, hanya 1 yang menang!
            menang = klaim_notifikasi_atomik(
                npm=npm,
                jadwal_id=jadwal_id,
                kunci_notif=kunci,
                tipe_ui=tipe_ui,
                judul=judul,
                pesan=pesan,
                ulang_setelah_menit=ulang_menit,
                waktu=now,
                db_path=db_path,
            )
            if not menang:
                return False

            peta_riwayat[(jadwal_id, kunci)] = now
            if pengirim is not None:
                pengirim(judul, pesan)
            else:
                _kirim_melalui_kanal_user(
                    npm=npm,
                    judul=judul,
                    pesan=pesan,
                    pakai_discord=pengaturan.notif_discord_aktif,
                    pakai_desktop=pengaturan.notif_desktop_lokal,
                    db_path=db_path,
                    key_path=key_path,
                    gambar_path=gambar_path
                )
            terkirim.append({
                "npm": npm,
                "jadwal_id": jadwal_id,
                "tipe": tipe_ui,
                "judul": judul,
                "pesan": pesan,
            })
            return True

        for item in daftar_jadwal:
            if item.selesai or item.sudah_berakhir(now):
                continue

            sisa = item.sisa_timedelta(now)
            sisa_menit = sisa.total_seconds() / 60.0
            teks_tutup = format_waktu_wib(item.waktu_selesai)
            img_path = pilih_path_gambar_urgensi(
                item.tingkat_urgensi(now),
                sisa.total_seconds(),
            )

            # -----------------------------------------------------------------
            # 1. NOTIFIKASI OTOMATIS: KUIS SEDANG BERJALAN
            # -----------------------------------------------------------------
            if item.jenis == "Kuis" and pengaturan.notif_kuis_berjalan and item.sedang_berjalan(now):
                if not sedang_quiet or pengaturan.kuis_tembus_quiet:
                    terakhir = peta_riwayat.get((item.jadwal_id, "kuis_berjalan"))
                    layak = terakhir is None or (
                        pengaturan.ulang_kuis_menit > 0
                        and (now - terakhir) >= timedelta(minutes=pengaturan.ulang_kuis_menit)
                    )
                    if layak:
                        jam_mulai = format_jam_wib(item.waktu_mulai) if item.waktu_mulai else "-"
                        jam_tutup = format_jam_wib(item.waktu_selesai)
                        judul = f"KUIS SEDANG BERJALAN: {item.nama}"
                        pesan = (
                            f"{item.kategori}\n"
                            f"Waktu: {jam_mulai} - {jam_tutup} (Tutup {teks_tutup})\n"
                            f"Sisa waktu: {format_sisa_waktu(sisa)}"
                        )
                        _dispatch(
                            item.jadwal_id,
                            "kuis_berjalan",
                            "kuis_berjalan",
                            judul,
                            pesan,
                            ulang_menit=pengaturan.ulang_kuis_menit,
                            gambar_path=img_path
                        )
                continue

            # -----------------------------------------------------------------
            # 2. PENGINGAT MENJELANG KUIS DIBUKA
            # -----------------------------------------------------------------
            if (
                item.jenis == "Kuis"
                and item.waktu_mulai is not None
                and pengaturan.notif_sebelum_kuis_menit > 0
                and now < item.waktu_mulai
                and (not sedang_quiet or pengaturan.kuis_tembus_quiet)
            ):
                menuju_mulai = item.waktu_mulai - now
                menit_menuju = menuju_mulai.total_seconds() / 60.0
                if 0 < menit_menuju <= pengaturan.notif_sebelum_kuis_menit:
                    kunci_pra = f"sebelum_kuis:{pengaturan.notif_sebelum_kuis_menit}"
                    if (item.jadwal_id, kunci_pra) not in peta_riwayat:
                        judul = f"Kuis Segera Dibuka: {item.nama}"
                        pesan = (
                            f"{item.kategori}\n"
                            f"Dibuka pukul {format_jam_wib(item.waktu_mulai)} "
                            f"(dalam {format_sisa_waktu(menuju_mulai)})\n"
                            f"Tutup: {teks_tutup}"
                        )
                        _dispatch(item.jadwal_id, kunci_pra, "sebelum_kuis", judul, pesan, gambar_path=img_path)

            # Untuk pengingat deadline rutin, hormati Quiet Hours
            if sedang_quiet:
                continue

            # -----------------------------------------------------------------
            # 3. MILESTONE CUSTOM H-X (anti-banjir: ambil ambang terdekat saja)
            # -----------------------------------------------------------------
            ambang_terlewati = [m for m in aturan_menit if sisa_menit <= m]
            baru_kirim_milestone = False

            if ambang_terlewati:
                ambang_terdekat = min(ambang_terlewati)
                kunci_ms = f"milestone:{ambang_terdekat}"
                if (item.jadwal_id, kunci_ms) not in peta_riwayat:
                    ajakan = JUDUL_PENGINGAT.get(
                        ambang_terdekat, f"Pengingat {item.jenis}"
                    )
                    if sisa_menit < 1440:
                        judul = f"{ajakan} — {item.nama}"
                    else:
                        label = format_aturan_menit(ambang_terdekat)
                        judul = f"{ajakan} ({label}) — {item.nama}"

                    pesan = (
                        f"{item.kategori}\n"
                        f"Sisa waktu: {format_sisa_waktu(sisa)}\n"
                        f"Tenggat: {teks_tutup}"
                    )
                    if _dispatch(item.jadwal_id, kunci_ms, "milestone", judul, pesan, gambar_path=img_path):
                        baru_kirim_milestone = True

            # -----------------------------------------------------------------
            # 4. PENGINGAT BERULANG SAAT DEADLINE DEKAT
            # -----------------------------------------------------------------
            if (
                not baru_kirim_milestone
                and pengaturan.ulang_deadline_menit > 0
                and sisa_menit <= pengaturan.batas_ulang_jam * 60
            ):
                terakhir_ulang = peta_riwayat.get((item.jadwal_id, "ulang_deadline"))
                layak_ulang = terakhir_ulang is None or (
                    (now - terakhir_ulang) >= timedelta(minutes=pengaturan.ulang_deadline_menit)
                )
                if layak_ulang:
                    judul = f"Pengingat Berkala {item.jenis}: {item.nama}"
                    pesan = (
                        f"{item.kategori}\n"
                        f"Sisa waktu: {format_sisa_waktu(sisa)}\n"
                        f"Tenggat: {teks_tutup}"
                    )
                    _dispatch(
                        item.jadwal_id,
                        "ulang_deadline",
                        "ulang_deadline",
                        judul,
                        pesan,
                        ulang_menit=pengaturan.ulang_deadline_menit,
                        gambar_path=img_path
                    )

    return terkirim


def jalankan_satu_siklus_worker(
    db_path: Path = DB_PATH,
    key_path: Path = SECRET_KEY_PATH,
) -> dict:
    """
    Menjalankan 1 siklus worker terkoordinasi dengan database lease lock:
    1. Evaluasi notifikasi dijalankan LEBIH DULU (lokal & cepat, tidak terhalang HTTP).
    2. Auto-sync paralel URL SCELE dijalankan terpisah.
    3. Retensi/pembersihan data lama dijalankan maksimal 1x per jam.
    """
    notifikasi_terkirim = 0
    akun_disinkron = 0

    # 1. Evaluasi notifikasi (prioritas tertinggi agar kuis berjalan tepat waktu)
    if peroleh_lease_worker("siklus_notifikasi", _WORKER_ID, durasi_detik=WORKER_LEASE_SECONDS, db_path=db_path):
        try:
            hasil_notif = cek_dan_kirim_notifikasi(db_path=db_path, key_path=key_path)
            notifikasi_terkirim = len(hasil_notif)
        finally:
            lepas_lease_worker("siklus_notifikasi", _WORKER_ID, db_path=db_path)

    # 2. Auto-sync paralel ke SCELE
    if peroleh_lease_worker("siklus_auto_sync", _WORKER_ID, durasi_detik=180, db_path=db_path):
        try:
            akun_disinkron = auto_sync_semua_akun(db_path=db_path, key_path=key_path)
        finally:
            lepas_lease_worker("siklus_auto_sync", _WORKER_ID, db_path=db_path)

    # 3. Retensi database (maksimal 1x per jam; lease sengaja tidak dilepas sebelum 3600 detik)
    if peroleh_lease_worker("siklus_retensi_harian", _WORKER_ID, durasi_detik=3600, db_path=db_path):
        try:
            bersihkan_data_kedaluwarsa(db_path=db_path)
        except Exception as err:
            logger.warning("Gagal membersihkan data retensi: %s", type(err).__name__)

    return {
        "akun_disinkron": akun_disinkron,
        "notifikasi_terkirim": notifikasi_terkirim,
    }


def _loop_worker(
    interval_detik: int = DEFAULT_WORKER_POLL_SECONDS,
    db_path: Path = DB_PATH,
    key_path: Path = SECRET_KEY_PATH,
) -> None:
    try:
        inisialisasi_db(db_path)
    except Exception as err:
        logger.warning("Inisialisasi awal DB pada worker tertunda: %s", type(err).__name__)
    while not _WORKER_STOP_EVENT.is_set():
        try:
            jalankan_satu_siklus_worker(db_path=db_path, key_path=key_path)
        except Exception as err:
            logger.exception("Kesalahan pada siklus worker notifikasi: %s", err)
        _WORKER_STOP_EVENT.wait(timeout=max(5, int(interval_detik)))


def mulai_worker_background(
    interval_detik: int = DEFAULT_WORKER_POLL_SECONDS,
    db_path: Path = DB_PATH,
    key_path: Path = SECRET_KEY_PATH,
) -> threading.Thread:
    """Memulai tepat 1 background thread per proses (koordinasi antar-proses memakai DB lease)."""
    global _WORKER_THREAD
    with _WORKER_LOCK:
        if _WORKER_THREAD is not None and _WORKER_THREAD.is_alive():
            return _WORKER_THREAD

        _WORKER_STOP_EVENT.clear()
        thread = threading.Thread(
            target=_loop_worker,
            args=(interval_detik, db_path, key_path),
            name="PandaNgantukWorker",
            daemon=True,
        )
        thread.start()
        _WORKER_THREAD = thread
        return thread


def worker_sedang_aktif() -> bool:
    return _WORKER_THREAD is not None and _WORKER_THREAD.is_alive()
