"""
Model data inti dan utilitas perhitungan waktu untuk Panda Ngantuk.

Seluruh waktu disimpan secara internal dalam UTC timezone-aware dengan
validasi rentang tahun wajar (2020-2035) agar kebal terhadap OverflowError
saat konversi ke WIB (UTC+7).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from typing import Optional

from src.config import (
    KATEGORI_SCELE_KE_MATKUL,
    KELAS_DEFAULT_AI,
    MATKUL_PER_PRODI,
    MAX_VALID_YEAR,
    MIN_VALID_YEAR,
    NAMA_LENGKAP_MATKUL,
    SERVER_MODE,
    WIB,
)

NAMA_BULAN_ID = [
    "",
    "Januari",
    "Februari",
    "Maret",
    "April",
    "Mei",
    "Juni",
    "Juli",
    "Agustus",
    "September",
    "Oktober",
    "November",
    "Desember",
]


@dataclass
class JadwalItem:
    """Merepresentasikan satu item Tugas atau Kuis milik mahasiswa."""

    jadwal_id: str
    jenis: str  # "Tugas" atau "Kuis"
    nama: str
    kategori: str
    waktu_selesai: datetime  # Wajib UTC timezone-aware
    waktu_mulai: Optional[datetime] = None  # Khusus Kuis (event 'opens')
    selesai: bool = False
    sumber: str = "scele"  # "scele", "ics_upload", atau "manual"

    def sedang_berjalan(self, sekarang: Optional[datetime] = None) -> bool:
        """True hanya untuk Kuis belum selesai yang memenuhi waktu_mulai <= now < waktu_selesai."""
        if self.jenis != "Kuis" or self.waktu_mulai is None or self.selesai:
            return False
        now = sekarang or datetime.now(timezone.utc)
        return self.waktu_mulai <= now < self.waktu_selesai

    def sudah_berakhir(self, sekarang: Optional[datetime] = None) -> bool:
        """True jika tenggat/waktu tutup sudah terlewati."""
        now = sekarang or datetime.now(timezone.utc)
        return self.waktu_selesai <= now

    def sisa_timedelta(self, sekarang: Optional[datetime] = None) -> timedelta:
        """Menghitung selisih waktu menuju waktu_selesai."""
        now = sekarang or datetime.now(timezone.utc)
        return self.waktu_selesai - now

    def tingkat_urgensi(self, sekarang: Optional[datetime] = None) -> str:
        """Mengelompokkan tingkat urgensi jadwal untuk tampilan dashboard."""
        if self.selesai:
            return "Selesai"
        now = sekarang or datetime.now(timezone.utc)
        if self.sudah_berakhir(now):
            return "Berakhir"
        if self.sedang_berjalan(now):
            return "Sedang Berjalan"

        sisa = self.sisa_timedelta(now)
        if sisa <= timedelta(days=1):
            return "Mendesak"
        if sisa <= timedelta(days=3):
            return "Dalam 3 hari"
        if sisa <= timedelta(days=7):
            return "Dalam 7 hari"
        return "Mendatang"


@dataclass
class PengaturanNotifikasi:
    """Preferensi notifikasi otomatis per NPM."""

    npm: str
    aktif: bool = True
    ulang_deadline_menit: int = 0       # 0 = hanya kirim pada titik H-X custom
    batas_ulang_jam: int = 24           # Mulai pengulangan jika sisa <= X jam
    notif_kuis_berjalan: bool = True
    ulang_kuis_menit: int = 15          # 0 = kirim 1x saja saat kuis mulai
    notif_sebelum_kuis_menit: int = 15  # 0 = nonaktif
    auto_sync_menit: int = 15           # Interval penarikan otomatis URL SCELE
    notif_jadwal_baru: bool = True
    quiet_hours_aktif: bool = False     # Jam tenang (mis. 23:00 - 06:00 WIB)
    quiet_start_jam: int = 23           # 0..23 WIB
    quiet_end_jam: int = 6              # 0..23 WIB
    kuis_tembus_quiet: bool = True      # Kuis sedang berjalan tetap menembus jam tenang
    notif_discord_aktif: bool = True    # Kirim ke Discord Webhook privat user (jika diisi)
    notif_desktop_lokal: bool = not SERVER_MODE  # Otomatis mati saat SERVER_MODE=1


def dalam_rentang_tahun_valid(dt: datetime) -> bool:
    """Memastikan tahun berada dalam rentang aman (mencegah OverflowError & data absurd)."""
    return MIN_VALID_YEAR <= dt.year <= MAX_VALID_YEAR


def dalam_quiet_hours(pengaturan: PengaturanNotifikasi, sekarang: Optional[datetime] = None) -> bool:
    """
    Mengecek apakah waktu `sekarang` (dalam WIB) berada di dalam Jam Tenang (Quiet Hours).
    Mendukung rentang normal (mis. 13-15) maupun lintas tengah malam (mis. 23-06).
    """
    if not pengaturan.quiet_hours_aktif:
        return False
    now_wib = (sekarang or datetime.now(timezone.utc)).astimezone(WIB)
    jam = now_wib.hour
    mulai = int(pengaturan.quiet_start_jam) % 24
    akhir = int(pengaturan.quiet_end_jam) % 24

    if mulai == akhir:
        return False
    if mulai < akhir:
        return mulai <= jam < akhir
    # Lintas tengah malam (mis. 23:00 sampai 06:00)
    return jam >= mulai or jam < akhir


def hitung_notifikasi_berikutnya(
    item: JadwalItem,
    aturan_menit: list[int],
    pengaturan: PengaturanNotifikasi,
    sekarang: Optional[datetime] = None,
) -> Optional[tuple[datetime, str]]:
    """
    Menghitung pratinjau kapan notifikasi terdekat berikutnya akan dipicu
    untuk sebuah jadwal aktif agar pengguna yakin aturannya bekerja.

    Mengembalikan `(waktu_utc, label_keterangan)` atau `None`.
    """
    now = sekarang or datetime.now(timezone.utc)
    if item.selesai or item.sudah_berakhir(now) or not pengaturan.aktif:
        return None

    kandidat: list[tuple[datetime, str]] = []

    if item.jenis == "Kuis" and item.waktu_mulai is not None:
        if item.sedang_berjalan(now) and pengaturan.notif_kuis_berjalan:
            return (now, "Kuis sedang berjalan (aktif sekarang)")
        if now < item.waktu_mulai:
            if pengaturan.notif_sebelum_kuis_menit > 0:
                t_pra = item.waktu_mulai - timedelta(minutes=pengaturan.notif_sebelum_kuis_menit)
                if t_pra > now:
                    kandidat.append((t_pra, f"{pengaturan.notif_sebelum_kuis_menit} menit sebelum kuis buka"))
            if pengaturan.notif_kuis_berjalan:
                kandidat.append((item.waktu_mulai, "Saat kuis mulai berjalan"))

    for menit in aturan_menit:
        t_ms = item.waktu_selesai - timedelta(minutes=menit)
        if t_ms > now:
            kandidat.append((t_ms, format_aturan_menit(menit)))

    if not kandidat:
        return None
    kandidat.sort(key=lambda x: x[0])
    return kandidat[0]


def format_waktu_wib(dt_utc: datetime) -> str:
    """Memformat datetime UTC ke string WIB secara aman dari OverflowError."""
    try:
        dt_wib = dt_utc.astimezone(WIB)
    except OverflowError:
        return "Waktu di luar rentang valid"
    bulan = NAMA_BULAN_ID[dt_wib.month]
    return f"{dt_wib.day:02d} {bulan} {dt_wib.year}, {dt_wib.strftime('%H:%M')} WIB"


def format_jam_wib(dt_utc: datetime) -> str:
    """Memformat jam saja dalam WIB secara aman."""
    try:
        return dt_utc.astimezone(WIB).strftime("%H:%M WIB")
    except OverflowError:
        return "--:-- WIB"


def format_sisa_waktu(sisa: timedelta) -> str:
    """Mengubah objek timedelta menjadi teks sisa waktu dalam bahasa Indonesia."""
    if sisa <= timedelta(0):
        return "Sudah berakhir"

    total_menit = int(sisa.total_seconds() // 60)
    if total_menit == 0:
        return "Kurang dari 1 menit"

    hari, sisa_menit = divmod(total_menit, 1440)
    jam, menit = divmod(sisa_menit, 60)

    bagian = []
    if hari > 0:
        bagian.append(f"{hari} hari")
    if jam > 0:
        bagian.append(f"{jam} jam")
    if menit > 0 or not bagian:
        bagian.append(f"{menit} menit")
    return ", ".join(bagian)


def format_aturan_menit(menit: int) -> str:
    """Mengubah angka menit menjadi label H-X yang rapi (hari/jam/menit)."""
    if menit <= 0:
        return "H-0 menit"
    if menit % 1440 == 0:
        return f"H-{menit // 1440} hari"
    if menit % 60 == 0:
        return f"H-{menit // 60} jam"
    hari, sisa = divmod(menit, 1440)
    jam, mnt = divmod(sisa, 60)
    bagian = []
    if hari:
        bagian.append(f"{hari} hari")
    if jam:
        bagian.append(f"{jam} jam")
    if mnt:
        bagian.append(f"{mnt} menit")
    return "H-" + " ".join(bagian)


def parse_iso_utc(nilai: Optional[str]) -> Optional[datetime]:
    """Memparse string ISO-8601 menjadi datetime UTC dengan validasi rentang tahun."""
    if not nilai:
        return None
    try:
        dt = datetime.fromisoformat(nilai)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        try:
            dt = dt.astimezone(timezone.utc)
        except OverflowError:
            return None
    if not dalam_rentang_tahun_valid(dt):
        return None
    return dt


# Pola pencocokan fleksibel kode kategori SCELE / input manual -> kunci matkul kanonik
_POLA_KATEGORI_MATKUL: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bddp[\s_-]*1[a-z]?\b", re.IGNORECASE), "DDP 1"),
    (re.compile(r"\bkalkulus[\s_-]*1\b", re.IGNORECASE), "Kalkulus 1"),
    (re.compile(r"\b(?:matdis[\s_-]*1?|md[\s_-]*1|matematika\s+diskret(?:\s*1)?)\b", re.IGNORECASE), "MD 1"),
    (re.compile(r"(?:\bpsd\b|pengantar\s+sistem\s+digital)", re.IGNORECASE), "PSD"),
    (re.compile(r"(?:\bmanbis\b|manajemen\s*(?:&|dan)?\s*bisnis)", re.IGNORECASE), "ManBis"),
    (re.compile(r"(?:\bkombistek\b|komunikasi\s+bisnis)", re.IGNORECASE), "Kombistek"),
    (re.compile(r"kalkulus[\s_-]*multivariat", re.IGNORECASE), "Kalkulus Multivariat"),
    (re.compile(r"struktur[\s_-]*linier", re.IGNORECASE), "Struktur Linier"),
    (re.compile(r"logika.*diskret", re.IGNORECASE), "Logika & Struktur Diskret"),
    (re.compile(r"mpk[\s_-]*agama", re.IGNORECASE), "MPK Agama"),
]


def kenali_matkul_dari_kategori(kategori: str) -> Optional[str]:
    """
    Mengenali kunci mata kuliah kanonik (seperti 'DDP 1', 'Kalkulus 1', 'MD 1', 'PSD')
    dari kode kategori SCELE (mis. 'DDP_1A-GSL2027', 'MatDis_1-GSL2027', '2026-GSL-PSD')
    maupun dari input manual.
    """
    teks = (kategori or "").strip()
    if not teks:
        return None

    for potongan in teks.split(","):
        bagian = potongan.strip()
        if bagian in KATEGORI_SCELE_KE_MATKUL:
            return KATEGORI_SCELE_KE_MATKUL[bagian]
        if bagian in NAMA_LENGKAP_MATKUL:
            return bagian

    for pola, matkul in _POLA_KATEGORI_MATKUL:
        if pola.search(teks):
            return matkul
    return None


def label_matkul_dari_kategori(kategori: str) -> str:
    """
    Mengubah kode kategori SCELE menjadi nama mata kuliah yang ramah dibaca.
    Jika bukan termasuk daftar matkul inti prodi, mengembalikan string kategori aslinya.
    """
    matkul = kenali_matkul_dari_kategori(kategori)
    if matkul:
        return NAMA_LENGKAP_MATKUL.get(matkul, matkul)
    return (kategori or "").strip() or "Tanpa kategori"


def daftar_opsi_matkul_prodi(prodi: str, daftar_jadwal: list[JadwalItem]) -> list[str]:
    """
    Membangun daftar opsi filter Mata Kuliah:
    1. Seluruh mata kuliah wajib prodi mahasiswa (IK/SI/AI) selalu ditampilkan
       meskipun sedang tidak ada tugas/kuis aktif.
    2. Ditambah kategori/mata kuliah lain yang muncul pada jadwal (mis. MPK / Manual).
    """
    opsi: list[str] = []
    terlihat: set[str] = set()

    if prodi == "AI":
        kunci_prodi = list(KELAS_DEFAULT_AI.keys())
    else:
        kunci_prodi = list(MATKUL_PER_PRODI.get(prodi, []))

    for kunci in kunci_prodi:
        label = NAMA_LENGKAP_MATKUL.get(kunci, kunci)
        if label not in terlihat:
            opsi.append(label)
            terlihat.add(label)

    tambahan = sorted({
        label_matkul_dari_kategori(item.kategori)
        for item in daftar_jadwal
        if label_matkul_dari_kategori(item.kategori) not in terlihat
    })
    opsi.extend(tambahan)
    return ["Semua"] + opsi
