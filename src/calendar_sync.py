"""
Modul pengambilan dan sinkronisasi kalender SCELE (.ics) — Hardened.

Peningkatan keamanan & ketahanan:
1. Anti-SSRF berlapis: validasi URL ketat + pengecekan DNS anti-IP-privat/loopback
   + redirect handler yang memakai `urljoin` lalu memvalidasi ulang target redirect.
2. Pembatasan ukuran unduhan (5 MB), timeout (15 detik), jumlah event (maks 1000
   VEVENT per file untuk mencegah CPU/SQLite DoS), dan rentang tahun aman (2020–2035).
3. Tidak pernah membocorkan pesan exception internal Python ke pengguna UI
   (detail teknis hanya dicatat di logger backend).
"""

import logging
import re
import ssl
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from src.config import (
    DB_PATH,
    HTTP_TIMEOUT_SECONDS,
    MAX_EVENTS_PER_ICS,
    MAX_ICS_SIZE_BYTES,
    MAX_REDIRECTS,
    SECRET_KEY_PATH,
    WIB,
)
from src.database import (
    ambil_profil_akun,
    ambil_url_scele_terdekripsi,
    perbarui_status_sync,
    sinkronkan_jadwal_sumber,
)
from src.models import JadwalItem, dalam_rentang_tahun_valid
from src.pdf_kelas import jadwal_beda_kelas
from src.security import (
    cek_host_bukan_ip_privat,
    sanitasi_teks,
    validasi_url_scele,
)

logger = logging.getLogger("panda_ngantuk.calendar_sync")

try:
    from icalendar import Calendar
except ImportError:
    Calendar = None


@dataclass
class RingkasanParse:
    """Statistik hasil pembacaan berkas .ics."""

    total_event: int = 0
    tugas_aktif: int = 0
    kuis_aktif: int = 0
    disembunyikan_beda_kelas: int = 0
    sudah_berakhir: int = 0
    dilewati_rusak: int = 0
    terpotong_batas_event: bool = False


class _SafeSceleRedirectHandler(HTTPRedirectHandler):
    """Redirect handler aman yang menyelesaikan relative URL dan memvalidasi host + DNS ulang."""

    def __init__(self) -> None:
        super().__init__()
        self._redirect_count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self._redirect_count += 1
        if self._redirect_count > MAX_REDIRECTS:
            raise URLError("Terlalu banyak pengalihan (redirect).")

        target = urljoin(req.full_url, newurl)
        ok, alasan = validasi_url_scele(target)
        if not ok:
            raise URLError(alasan)

        host = (urlsplit(target).hostname or "").lower()
        ok_dns, err_dns = cek_host_bukan_ip_privat(host)
        if not ok_dns:
            raise URLError(err_dns)

        return super().redirect_request(req, fp, code, msg, headers, target)


def ambil_ics_dari_url(url: str) -> tuple[Optional[str], Optional[str]]:
    """Mengunduh berkas .ics dari URL SCELE secara aman tanpa membocorkan detail internal."""
    ok, alasan = validasi_url_scele(url)
    if not ok:
        return None, alasan

    host = (urlsplit(url.strip()).hostname or "").lower()
    ok_dns, err_dns = cek_host_bukan_ip_privat(host)
    if not ok_dns:
        return None, err_dns

    opener = build_opener(_SafeSceleRedirectHandler())
    permintaan = Request(
        url.strip(),
        headers={"User-Agent": "PandaNgantuk-DeadlineNotifier/2.0"},
    )

    try:
        with opener.open(permintaan, timeout=HTTP_TIMEOUT_SECONDS) as respons:
            mentah = respons.read(MAX_ICS_SIZE_BYTES + 1)
    except HTTPError as err:
        logger.warning("HTTPError %s saat mengambil kalender SCELE", err.code)
        if err.code in (401, 403):
            return (
                None,
                "Akses ditolak oleh SCELE (token kalender mungkin sudah kedaluwarsa). "
                "Salin ulang URL dari tombol 'Get calendar URL' di SCELE.",
            )
        if err.code == 404:
            return None, "Tautan kalender tidak ditemukan. Periksa kembali URL SCELE kamu."
        return None, "Server SCELE sedang mengalami gangguan sementara. Coba lagi nanti."
    except ssl.SSLError:
        logger.warning("SSL verification error saat mengambil kalender SCELE")
        return None, "Verifikasi sertifikat keamanan HTTPS gagal."
    except TimeoutError:
        return None, "Koneksi ke SCELE melebihi batas waktu. Cek internet dan coba lagi."
    except (URLError, OSError):
        logger.warning("URLError/OSError saat mengambil kalender SCELE")
        return None, "Gagal menghubungi SCELE. Cek koneksi internet atau coba lagi beberapa saat."

    if len(mentah) > MAX_ICS_SIZE_BYTES:
        return None, "Ukuran data kalender melebihi batas aman (5 MB)."

    isi = _dekode_bytes_ics(mentah)
    if not _validasi_struktur_ics(isi):
        return (
            None,
            "Tautan ini tidak mengembalikan data kalender (.ics) yang valid. "
            "Pastikan kamu menyalin dari tombol 'Get calendar URL' di SCELE.",
        )

    return isi, None


def _dekode_bytes_ics(mentah: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return mentah.decode(encoding)
        except UnicodeError:
            continue
    return ""


def _validasi_struktur_ics(isi: str) -> bool:
    teks = (isi or "").strip()
    return teks.startswith("BEGIN:VCALENDAR") and "END:VCALENDAR" in teks


def _konversi_ke_utc(nilai_dt) -> Optional[datetime]:
    """Mengubah objek date/datetime ke UTC sambil memvalidasi rentang tahun aman."""
    try:
        if isinstance(nilai_dt, datetime):
            if nilai_dt.tzinfo is None:
                hasil = nilai_dt.replace(tzinfo=WIB).astimezone(timezone.utc)
            else:
                hasil = nilai_dt.astimezone(timezone.utc)
        elif isinstance(nilai_dt, date):
            hasil = datetime.combine(nilai_dt, dt_time(23, 59), tzinfo=WIB).astimezone(timezone.utc)
        else:
            return None
    except (OverflowError, ValueError):
        return None

    return hasil if dalam_rentang_tahun_valid(hasil) else None


def _ekstrak_kategori_ical(komponen) -> str:
    cat = komponen.get("categories")
    if cat is None:
        return "Tanpa kategori"

    daftar = cat if isinstance(cat, list) else [cat]
    hasil: list[str] = []
    for item in daftar:
        if hasattr(item, "cats"):
            hasil.extend(sanitasi_teks(str(x), 80) for x in item.cats)
        else:
            hasil.append(sanitasi_teks(str(item), 80))

    gabungan = ", ".join(x for x in hasil if x)
    return gabungan or "Tanpa kategori"


def _unescape_ics(teks: str) -> str:
    return (
        teks.replace("\\n", " ")
        .replace("\\N", " ")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )


def _unfold_baris_ics(isi_ics: str) -> list[str]:
    baris_mentah = isi_ics.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    hasil: list[str] = []
    for baris in baris_mentah:
        if baris.startswith((" ", "\t")) and hasil:
            hasil[-1] += baris[1:]
        else:
            hasil.append(baris)
    return hasil


def _parse_dt_fallback(nilai: str, params: str) -> Optional[datetime]:
    bersih = nilai.strip()
    try:
        if re.fullmatch(r"\d{8}T\d{6}Z", bersih):
            dt = datetime.strptime(bersih, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        elif re.fullmatch(r"\d{8}T\d{6}", bersih):
            dt_naive = datetime.strptime(bersih, "%Y%m%dT%H%M%S")
            if "UTC" in params.upper() or "GMT" in params.upper():
                dt = dt_naive.replace(tzinfo=timezone.utc)
            else:
                dt = dt_naive.replace(tzinfo=WIB).astimezone(timezone.utc)
        elif re.fullmatch(r"\d{8}", bersih):
            d = datetime.strptime(bersih, "%Y%m%d").date()
            dt = datetime.combine(d, dt_time(23, 59), tzinfo=WIB).astimezone(timezone.utc)
        else:
            return None
    except (ValueError, OverflowError):
        return None

    return dt if dalam_rentang_tahun_valid(dt) else None


def _ekstrak_event_mentah(isi_ics: str) -> tuple[list[dict], int, bool]:
    """
    Mengekstrak daftar event mentah dengan batas keras `MAX_EVENTS_PER_ICS`
    untuk mencegah serangan file .ics dengan puluhan ribu VEVENT palsu.
    """
    events: list[dict] = []
    dilewati_rusak = 0
    terpotong = False

    if Calendar is not None:
        kal = Calendar.from_ical(isi_ics)
        for komponen in kal.walk("VEVENT"):
            if len(events) >= MAX_EVENTS_PER_ICS:
                terpotong = True
                break
            try:
                summary = sanitasi_teks(str(komponen.get("summary", "")), 200)
                dtstart_prop = komponen.get("dtstart")
                if not summary or dtstart_prop is None:
                    dilewati_rusak += 1
                    continue
                waktu_utc = _konversi_ke_utc(dtstart_prop.dt)
                if waktu_utc is None:
                    dilewati_rusak += 1
                    continue
                events.append({
                    "uid": sanitasi_teks(str(komponen.get("uid", "")), 120),
                    "summary": summary,
                    "kategori": _ekstrak_kategori_ical(komponen),
                    "dtstart": waktu_utc,
                })
            except Exception:
                dilewati_rusak += 1
        return events, dilewati_rusak, terpotong

    sedang_di_event = False
    event_aktif: dict[str, object] = {}

    for baris in _unfold_baris_ics(isi_ics):
        if baris == "BEGIN:VEVENT":
            if len(events) >= MAX_EVENTS_PER_ICS:
                terpotong = True
                break
            sedang_di_event = True
            event_aktif = {"uid": "", "summary": "", "kategori": [], "dtstart": None}
            continue

        if baris == "END:VEVENT" and sedang_di_event:
            sedang_di_event = False
            if event_aktif["summary"] and event_aktif["dtstart"] is not None:
                daftar_kat = event_aktif["kategori"]
                kategori_str = ", ".join(daftar_kat) if daftar_kat else "Tanpa kategori"
                events.append({
                    "uid": event_aktif["uid"],
                    "summary": event_aktif["summary"],
                    "kategori": kategori_str,
                    "dtstart": event_aktif["dtstart"],
                })
            else:
                dilewati_rusak += 1
            continue

        if not sedang_di_event or ":" not in baris:
            continue

        bagian_kiri, nilai = baris.split(":", 1)
        nama_field, _, params = bagian_kiri.partition(";")
        nama_field = nama_field.upper().strip()

        if nama_field == "SUMMARY":
            event_aktif["summary"] = sanitasi_teks(_unescape_ics(nilai), 200)
        elif nama_field == "UID":
            event_aktif["uid"] = sanitasi_teks(nilai, 120)
        elif nama_field == "CATEGORIES":
            potongan = [
                sanitasi_teks(_unescape_ics(x), 80)
                for x in nilai.split(",")
                if x.strip()
            ]
            event_aktif["kategori"].extend(potongan)
        elif nama_field == "DTSTART":
            event_aktif["dtstart"] = _parse_dt_fallback(nilai, params)

    return events, dilewati_rusak, terpotong


def parse_kalender_ics(
    isi_ics: str,
    kelas_mahasiswa: Optional[dict[str, Optional[str]]] = None,
    sekarang: Optional[datetime] = None,
    sumber: str = "scele",
    sertakan_berakhir: bool = False,
) -> tuple[list[JadwalItem], RingkasanParse]:
    """Mengubah berkas .ics menjadi list `JadwalItem` terfilter tanpa membocorkan raw error."""
    if not _validasi_struktur_ics(isi_ics):
        raise ValueError("Berkas kalender (.ics) tidak valid.")

    now = sekarang or datetime.now(timezone.utc)
    ringkasan = RingkasanParse()

    try:
        events, dilewati, terpotong = _ekstrak_event_mentah(isi_ics)
    except Exception as err:
        logger.warning("Gagal mengurai berkas .ics: %s", type(err).__name__)
        raise ValueError("Berkas kalender (.ics) rusak atau formatnya tidak didukung.") from err

    ringkasan.total_event = len(events)
    ringkasan.dilewati_rusak = dilewati
    ringkasan.terpotong_batas_event = terpotong

    hasil: list[JadwalItem] = []
    kuis_mentah: dict[tuple[str, str], dict[str, Optional[datetime]]] = {}
    penghitung_tugas_sama: dict[tuple[str, str], int] = {}

    for ev in events:
        judul: str = ev["summary"]
        kategori: str = ev["kategori"]
        waktu_utc: datetime = ev["dtstart"]
        judul_lower = judul.lower()

        if judul_lower.endswith(" is due"):
            nama_tugas = judul[: -len(" is due")].strip()
            if not nama_tugas:
                ringkasan.dilewati_rusak += 1
                continue

            if jadwal_beda_kelas(nama_tugas, kategori, kelas_mahasiswa):
                ringkasan.disembunyikan_beda_kelas += 1
                continue

            if not sertakan_berakhir and waktu_utc <= now:
                ringkasan.sudah_berakhir += 1
                continue

            kunci_nama = (kategori, nama_tugas)
            penghitung_tugas_sama[kunci_nama] = penghitung_tugas_sama.get(kunci_nama, 0) + 1
            if penghitung_tugas_sama[kunci_nama] == 1:
                jadwal_id = f"Tugas::{kategori}::{nama_tugas}"
            else:
                jadwal_id = (
                    f"Tugas::{kategori}::{nama_tugas}::{waktu_utc.strftime('%Y%m%d%H%M')}"
                )

            hasil.append(
                JadwalItem(
                    jadwal_id=jadwal_id,
                    jenis="Tugas",
                    nama=nama_tugas,
                    kategori=kategori,
                    waktu_mulai=None,
                    waktu_selesai=waktu_utc,
                    selesai=False,
                    sumber=sumber,
                )
            )
            ringkasan.tugas_aktif += 1
            continue

        if judul_lower.endswith(" opens") or judul_lower.endswith(" closes"):
            nama_kuis, status_raw = judul.rsplit(" ", 1)
            nama_kuis = nama_kuis.strip()
            status = status_raw.lower()
            if not nama_kuis:
                ringkasan.dilewati_rusak += 1
                continue

            if jadwal_beda_kelas(nama_kuis, kategori, kelas_mahasiswa):
                ringkasan.disembunyikan_beda_kelas += 1
                continue

            kunci_kuis = (kategori, nama_kuis)
            kuis_mentah.setdefault(kunci_kuis, {"opens": None, "closes": None})
            kuis_mentah[kunci_kuis][status] = waktu_utc

    for (kategori, nama_kuis), waktu in kuis_mentah.items():
        waktu_mulai = waktu["opens"]
        waktu_selesai = waktu["closes"]

        if waktu_mulai is not None and waktu_selesai is None:
            waktu_selesai = waktu_mulai + timedelta(hours=1)
        elif waktu_mulai is not None and waktu_selesai is not None and waktu_mulai >= waktu_selesai:
            waktu_mulai = None

        if waktu_selesai is None or not dalam_rentang_tahun_valid(waktu_selesai):
            ringkasan.dilewati_rusak += 1
            continue

        if not sertakan_berakhir and waktu_selesai <= now:
            ringkasan.sudah_berakhir += 1
            continue

        hasil.append(
            JadwalItem(
                jadwal_id=f"Kuis::{kategori}::{nama_kuis}",
                jenis="Kuis",
                nama=nama_kuis,
                kategori=kategori,
                waktu_mulai=waktu_mulai,
                waktu_selesai=waktu_selesai,
                selesai=False,
                sumber=sumber,
            )
        )
        ringkasan.kuis_aktif += 1

    hasil.sort(key=lambda item: item.waktu_selesai)
    return hasil, ringkasan


def sinkronkan_akun_dari_scele(
    npm: str,
    db_path: Path = DB_PATH,
    key_path: Path = SECRET_KEY_PATH,
) -> tuple[bool, str, Optional[dict]]:
    """Menarik dan menyinkronkan jadwal SCELE terbaru tanpa membocorkan error kriptografi/internal."""
    profil = ambil_profil_akun(npm, db_path)
    if profil is None:
        return False, "Akun tidak ditemukan.", None

    try:
        url = ambil_url_scele_terdekripsi(npm, db_path, key_path)
    except (ValueError, RuntimeError):
        logger.error("Gagal mendekripsi URL tersimpan untuk salah satu akun.")
        pesan = "Tautan kalender tersimpan tidak dapat dibuka. Silakan masukkan ulang URL SCELE."
        perbarui_status_sync(npm, pesan, berhasil=False, db_path=db_path)
        return False, pesan, None

    if not url:
        return False, "Akun ini belum menghubungkan URL kalender SCELE.", None

    isi_ics, err_fetch = ambil_ics_dari_url(url)
    if err_fetch or not isi_ics:
        pesan = err_fetch or "Gagal mengambil kalender dari SCELE."
        perbarui_status_sync(npm, pesan, berhasil=False, db_path=db_path)
        return False, pesan, None

    try:
        daftar_jadwal, ringkasan = parse_kalender_ics(
            isi_ics,
            kelas_mahasiswa=profil["kelas"],
            sumber="scele",
        )
    except ValueError as err:
        pesan = str(err)
        perbarui_status_sync(npm, pesan, berhasil=False, db_path=db_path)
        return False, pesan, None

    perubahan = sinkronkan_jadwal_sumber(
        npm=npm,
        daftar_baru=daftar_jadwal,
        sumber="scele",
        hapus_yang_hilang=True,
        db_path=db_path,
    )

    ringkasan_teks = (
        f"Sinkron berhasil ({ringkasan.tugas_aktif} tugas, {ringkasan.kuis_aktif} kuis aktif)"
    )
    perbarui_status_sync(npm, ringkasan_teks, berhasil=True, db_path=db_path)

    return True, ringkasan_teks, {
        "ringkasan": ringkasan,
        "perubahan": perubahan,
    }
