"""
Modul pembacaan pembagian kelas mahasiswa dari file PDF dan penyaring kelas.

Menangani:
1. Membaca file data/IK.pdf, data/SI.pdf, dan data/AI.pdf menggunakan pdfplumber
   dengan penanganan error apabila folder/file PDF tidak tersedia atau rusak.
2. Menyaring tugas MAUPUN kuis milik kelas lain (mis. [Kelas G] / (KELAS E))
   secara aman termasuk untuk mata kuliah yang bernilai None (seperti prodi AI).
"""

import re
from pathlib import Path
from typing import Optional

from src.config import (
    DATA_DIR,
    KELAS_DEFAULT_AI,
    MATKUL_PER_PRODI,
)
from src.models import kenali_matkul_dari_kategori

try:
    import pdfplumber
except ImportError:  # Fallback aman jika pdfplumber belum terpasang
    pdfplumber = None

# Pola pengenalan label kelas pada judul event SCELE, mis.: [Kelas G], (KELAS E), [Kls A]
_POLA_LABEL_KELAS = re.compile(
    r"[\[(]\s*(?:kelas|kls)\s+([A-Z])\s*[\])]",
    re.IGNORECASE,
)

# Pola ekstraksi huruf kelas di akhir nilai PDF, mis.: "Kalk 1 - E" -> "E"
_POLA_KELAS_USER = re.compile(r"-\s*([A-Z])\s*$", re.IGNORECASE)


def cek_ketersediaan_pdf(folder_data: Path = DATA_DIR) -> dict[str, bool]:
    """Mengecek ketersediaan berkas PDF pembagian kelas untuk prodi IK, SI, dan AI."""
    return {
        prodi: (folder_data / f"{prodi}.pdf").is_file()
        for prodi in ("IK", "SI", "AI")
    }


def pdf_tersedia(folder_data: Path = DATA_DIR) -> bool:
    """Mengembalikan True jika pdfplumber terpasang dan minimal satu berkas PDF tersedia."""
    if pdfplumber is None:
        return False
    return any(cek_ketersediaan_pdf(folder_data).values())


def cari_kelas_dari_pdf(
    npm: str,
    folder_data: Path = DATA_DIR,
) -> tuple[Optional[tuple[str, dict[str, Optional[str]]]], Optional[str]]:
    """
    Mencari prodi dan pembagian kelas mahasiswa berdasarkan NPM dari berkas PDF.

    Mengembalikan tuple `(hasil, kode_atau_pesan_error)`:
    - Jika ditemukan: `((prodi, kelas_dict), None)`
    - Jika tidak ada berkas PDF / library: `(None, "PDF_TIDAK_TERSEDIA")`
    - Jika PDF tersedia tetapi NPM tidak ada: `(None, "NPM_TIDAK_DITEMUKAN")`
    - Jika semua PDF gagal dibaca: `(None, "PDF_RUSAK: ...")`
    """
    if pdfplumber is None:
        return None, "PDF_TIDAK_TERSEDIA"

    status = cek_ketersediaan_pdf(folder_data)
    if not any(status.values()):
        return None, "PDF_TIDAK_TERSEDIA"

    npm_bersih = npm.replace(" ", "").strip()
    daftar_error_baca: list[str] = []

    for prodi in ("IK", "SI", "AI"):
        lokasi_pdf = folder_data / f"{prodi}.pdf"
        if not lokasi_pdf.is_file():
            continue

        try:
            with pdfplumber.open(lokasi_pdf) as pdf:
                kolom: dict[str, int] = {}

                for halaman in pdf.pages:
                    tabel_halaman = halaman.extract_tables() or []
                    for tabel in tabel_halaman:
                        if not tabel:
                            continue
                        for baris in tabel:
                            if not baris:
                                continue
                            # Rapikan spasi dan baris baru di setiap sel PDF
                            sel = [" ".join((isi or "").split()) for isi in baris]

                            if "NPM" in sel:
                                kolom = {judul: idx for idx, judul in enumerate(sel)}
                                continue

                            idx_npm = kolom.get("NPM")
                            if idx_npm is None or idx_npm >= len(sel):
                                continue

                            if sel[idx_npm].replace(" ", "") == npm_bersih:
                                if prodi == "AI":
                                    return (prodi, KELAS_DEFAULT_AI.copy()), None

                                kelas: dict[str, Optional[str]] = {}
                                for matkul in MATKUL_PER_PRODI.get(prodi, []):
                                    idx_mk = kolom.get(matkul)
                                    if idx_mk is not None and idx_mk < len(sel) and sel[idx_mk]:
                                        kelas[matkul] = sel[idx_mk]
                                    else:
                                        kelas[matkul] = "Belum tercantum"

                                return (prodi, kelas), None
        except Exception:
            daftar_error_baca.append(prodi)
            continue

    if daftar_error_baca and len(daftar_error_baca) == sum(status.values()):
        return None, "PDF_RUSAK"

    return None, "NPM_TIDAK_DITEMUKAN"


def jadwal_beda_kelas(
    judul: str,
    kategori: str,
    kelas_mahasiswa: Optional[dict[str, Optional[str]]],
) -> bool:
    """
    Menentukan apakah suatu Tugas atau Kuis ditujukan untuk kelas lain.

    Mengembalikan True (artinya harus disembunyikan) HANYA apabila:
    1. Judul secara eksplisit mencantumkan label kelas seperti `[Kelas G]` atau `(KELAS E)`.
    2. Kategori SCELE cocok dengan salah satu mata kuliah pada peta konfigurasi.
    3. Mahasiswa memiliki huruf kelas valid pada mata kuliah tersebut (bukan None/kosong).
    4. Huruf kelas pada judul berbeda dengan huruf kelas mahasiswa.

    Jika salah satu syarat tidak terpenuhi, fungsi mengembalikan False (tetap ditampilkan)
    agar tidak ada tenggat penting yang tidak sengaja tersembunyi.
    """
    if not judul or not kategori or not kelas_mahasiswa:
        return False

    label = _POLA_LABEL_KELAS.search(judul)
    if label is None:
        return False

    matkul = kenali_matkul_dari_kategori(kategori)
    if not matkul:
        return False

    # Gunakan `or ""` untuk mencegah TypeError jika nilai kelas bernilai None (mis. prodi AI)
    kelas_pdf = kelas_mahasiswa.get(matkul) or ""
    if not isinstance(kelas_pdf, str):
        return False

    kelas_user = _POLA_KELAS_USER.search(kelas_pdf)
    if kelas_user is None:
        return False

    return label.group(1).upper() != kelas_user.group(1).upper()
