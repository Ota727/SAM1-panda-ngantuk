"""
Modul keamanan aplikasi Panda Ngantuk (Hardened untuk Multi-User & Server).

Perbaikan keamanan kritis:
1. Validasi NPM & userid wajib ASCII 0-9 (menutup celah digit Unicode seperti '٢٦٠٦').
2. Batas panjang password dicek SEBELUM PBKDF2 baik saat daftar maupun login
   (mencegah serangan PBKDF2 CPU DoS dengan input password raksasa).
3. Validasi URL SCELE pakai exact path `/calendar/export_execute.php`, menolak
   path traversal (`..`), fragment `#`, duplikat query param, dan DNS ke IP privat/loopback.
4. Validasi URL Discord Webhook ketat (khusus channel notifikasi per-user di server).
5. Kunci enkripsi: prioritas env var `PANDA_SECRET_KEY`, pembuatan file `.secret_key`
   secara atomik (`O_CREAT | O_EXCL`), dan menolak menimpa kunci rusak secara diam-diam.
6. Kode pemulihan akun (Recovery Code) acak ter-hash PBKDF2.
7. Helper `escape_markdown()` untuk mencegah Markdown injection / external tracking pixel di UI.
"""

import base64
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import socket
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlsplit

from src.config import (
    ALLOWED_DISCORD_HOSTS,
    ALLOWED_SCELE_EXPORT_PATH,
    ALLOWED_SCELE_HOST,
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    PBKDF2_ITERATIONS,
    SECRET_KEY_PATH,
    baca_konfig,
)

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_ASCII_NPM_RE = re.compile(r"^[0-9]{8,12}$")
_ASCII_DIGITS_RE = re.compile(r"^[0-9]{1,20}$")
_AUTHTOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
_DISCORD_WEBHOOK_PATH_RE = re.compile(r"^/api/webhooks/[0-9]{15,25}/[A-Za-z0-9_-]{30,120}$")
_MARKDOWN_SPECIAL_RE = re.compile(r"([\\`*_{}\[\]()#+\-.!|>~])")

# Dummy salt & hash konstan untuk verifikasi waktu-konstan saat NPM tidak terdaftar
# (mencegah timing side-channel user enumeration saat login).
_DUMMY_SALT = "0" * 32
_DUMMY_HASH = hashlib.pbkdf2_hmac(
    "sha256", b"dummy-password-constant-time", _DUMMY_SALT.encode("utf-8"), PBKDF2_ITERATIONS
).hex()


def sanitasi_teks(teks: str, maks_panjang: int = 200) -> str:
    """Membersihkan karakter kontrol, merapikan spasi, dan membatasi panjang string."""
    bersih = _CONTROL_CHARS_RE.sub(" ", str(teks or ""))
    bersih = " ".join(bersih.split())
    return bersih[:maks_panjang]


def escape_markdown(teks: str) -> str:
    """
    Meng-escape karakter Markdown pada string eksternal (judul tugas/kuis dari .ics
    atau input manual) sebelum dirender di st.markdown/st.error agar tidak bisa
    menyisipkan gambar eksternal (tracking pixel), tautan palsu, atau format rusak.
    """
    return _MARKDOWN_SPECIAL_RE.sub(r"\\\1", sanitasi_teks(teks, 500))


def validasi_npm(npm: str) -> tuple[bool, str]:
    """Memvalidasi NPM wajib 8-12 digit angka ASCII murni (0-9)."""
    nilai = (npm or "").strip()
    if not nilai:
        return False, "NPM tidak boleh kosong."
    if not _ASCII_NPM_RE.fullmatch(nilai):
        return False, "NPM wajib berupa 8–12 digit angka ASCII (0-9) tanpa spasi atau simbol."
    return True, ""


def validasi_password(password: str) -> tuple[bool, str]:
    """Memvalidasi panjang dan kewajaran PIN/kata sandi baru."""
    if not password or not password.strip():
        return False, "PIN/kata sandi tidak boleh kosong."
    if len(password) < MIN_PASSWORD_LENGTH:
        return False, f"PIN/kata sandi minimal {MIN_PASSWORD_LENGTH} karakter."
    if len(password) > MAX_PASSWORD_LENGTH:
        return False, f"PIN/kata sandi maksimal {MAX_PASSWORD_LENGTH} karakter."
    return True, ""


def validasi_panjang_input_rahasia(nilai: str, maks: int = MAX_PASSWORD_LENGTH) -> bool:
    """Pengecekan batas panjang cepat SEBELUM PBKDF2 untuk mencegah CPU DoS saat login/reset."""
    return bool(nilai) and len(nilai) <= maks


def hash_password(password: str) -> tuple[str, str]:
    """Menghasilkan (salt_hex, hash_hex) PBKDF2-HMAC-SHA256 dengan salt acak 16-byte."""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    )
    return salt, digest.hex()


def verifikasi_password(password: str, salt: str, expected_hash: str) -> bool:
    """Memverifikasi password/recovery code secara constant-time."""
    if not validasi_panjang_input_rahasia(password, 128) or not salt or not expected_hash:
        return False
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    ).hex()
    return hmac.compare_digest(digest, expected_hash)


def jalankan_verifikasi_dummy(password: str) -> None:
    """Menyamakan waktu respons login ketika NPM tidak terdaftar (anti timing enumeration)."""
    potong = (password or "")[:MAX_PASSWORD_LENGTH]
    verifikasi_password(potong or "x", _DUMMY_SALT, _DUMMY_HASH)


def buat_recovery_code() -> str:
    """
    Menghasilkan kode pemulihan akun acak berentropi tinggi (format XXXX-XXXX-XXXX)
    yang hanya ditampilkan satu kali saat registrasi atau setelah reset.
    """
    alfabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # Tanpa karakter ambigu (0/O, 1/I)
    bagian = ["".join(secrets.choice(alfabet) for _ in range(4)) for _ in range(3)]
    return "-".join(bagian)


def normalisasi_recovery_code(kode: str) -> str:
    """Menormalisasi input recovery code (huruf besar, rapikan spasi)."""
    return (kode or "").strip().upper()


def _muat_atau_buat_kunci(key_path: Path = SECRET_KEY_PATH) -> bytes:
    """
    Memuat kunci enkripsi 32-byte secara aman untuk multi-proses & server:
    1. Jika `key_path` adalah path default dan env var `PANDA_SECRET_KEY` di-set,
       gunakan kunci dari environment variable (standar produksi).
    2. Jika file `.secret_key` sudah ada, baca dan validasi. JIKA RUSAK, lempar
       RuntimeError (JANGAN menimpa kunci lama secara diam-diam!).
    3. Jika belum ada, buat secara atomik dengan `O_CREAT | O_EXCL` agar kebal
       terhadap race condition dua proses yang start bersamaan.
    """
    env_key = baca_konfig("PANDA_SECRET_KEY")
    if env_key and key_path == SECRET_KEY_PATH:
        try:
            kunci = bytes.fromhex(env_key)
        except ValueError as err:
            raise RuntimeError("Environment variable PANDA_SECRET_KEY bukan hex valid.") from err
        if len(kunci) != 32:
            raise RuntimeError("Environment variable PANDA_SECRET_KEY wajib 64 karakter hex (32 byte).")
        return kunci

    if key_path.exists():
        mentah = key_path.read_text(encoding="utf-8").strip()
        try:
            kunci = bytes.fromhex(mentah)
        except ValueError as err:
            raise RuntimeError(
                "Berkas kunci enkripsi lokal rusak. Periksa atau pulihkan cadangan kunci sebelum melanjutkan."
            ) from err
        if len(kunci) != 32:
            raise RuntimeError("Panjang berkas kunci enkripsi lokal tidak valid (harus 32 byte).")
        return kunci

    kunci_baru = secrets.token_bytes(32)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    try:
        fd = os.open(str(key_path), flags, 0o600)
        try:
            os.write(fd, kunci_baru.hex().encode("ascii"))
        finally:
            os.close(fd)
        return kunci_baru
    except FileExistsError:
        # Proses lain baru saja membuat file kunci tepat di saat bersamaan -> baca kunci yang menang!
        mentah = key_path.read_text(encoding="utf-8").strip()
        kunci = bytes.fromhex(mentah)
        if len(kunci) != 32:
            raise RuntimeError("Berkas kunci enkripsi tidak valid setelah dibuat proses lain.")
        return kunci


def _turunkan_subkunci(master_key: bytes, konteks: bytes) -> bytes:
    return hmac.new(master_key, konteks, hashlib.sha256).digest()


def _keystream_ctr(kunci_enc: bytes, nonce: bytes, panjang: int) -> bytes:
    hasil = bytearray()
    counter = 0
    while len(hasil) < panjang:
        blok = hmac.new(
            kunci_enc,
            nonce + counter.to_bytes(4, "big"),
            hashlib.sha256,
        ).digest()
        hasil.extend(blok)
        counter += 1
    return bytes(hasil[:panjang])


def enkripsi_rahasia(plaintext: str, key_path: Path = SECRET_KEY_PATH) -> str:
    """Mengenkripsi teks sensitif memakai Encrypt-then-MAC (HMAC-SHA256) dengan nonce 16-byte."""
    master = _muat_atau_buat_kunci(key_path)
    k_enc = _turunkan_subkunci(master, b"panda-ngantuk:enc:v1")
    k_mac = _turunkan_subkunci(master, b"panda-ngantuk:mac:v1")

    data = plaintext.encode("utf-8")
    nonce = secrets.token_bytes(16)
    stream = _keystream_ctr(k_enc, nonce, len(data))
    ciphertext = bytes(a ^ b for a, b in zip(data, stream))
    tag = hmac.new(k_mac, b"v1" + nonce + ciphertext, hashlib.sha256).digest()

    payload = base64.urlsafe_b64encode(nonce + tag + ciphertext).decode("ascii")
    return f"v1:{payload}"


def dekripsi_rahasia(token: str, key_path: Path = SECRET_KEY_PATH) -> str:
    """Memverifikasi MAC secara constant-time terlebih dahulu, lalu mendekripsi teks rahasia."""
    if not token or not token.startswith("v1:"):
        raise ValueError("Format data terenkripsi tidak dikenali.")

    try:
        mentah = base64.urlsafe_b64decode(token[3:].encode("ascii"))
    except Exception as err:
        raise ValueError("Payload enkripsi tidak valid.") from err

    if len(mentah) < 48:
        raise ValueError("Data terenkripsi terpotong atau rusak.")

    nonce = mentah[:16]
    tag_tersimpan = mentah[16:48]
    ciphertext = mentah[48:]

    master = _muat_atau_buat_kunci(key_path)
    k_enc = _turunkan_subkunci(master, b"panda-ngantuk:enc:v1")
    k_mac = _turunkan_subkunci(master, b"panda-ngantuk:mac:v1")

    tag_hitung = hmac.new(k_mac, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag_tersimpan, tag_hitung):
        raise ValueError("Verifikasi integritas gagal.")

    stream = _keystream_ctr(k_enc, nonce, len(ciphertext))
    plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream))
    return plaintext.decode("utf-8")


def fingerprint_url(url: str) -> str:
    """Sidik jari SHA-256 kanonik (host + path + userid + authtoken) untuk cegah duplikasi URL."""
    parsed = urlsplit(url.strip())
    qs = parse_qs(parsed.query)
    userid = (qs.get("userid") or [""])[0].strip()
    authtoken = (qs.get("authtoken") or [""])[0].strip()
    kanonik = f"{(parsed.hostname or '').lower()}|{parsed.path}|{userid}|{authtoken}"
    return hashlib.sha256(kanonik.encode("utf-8")).hexdigest()


def cek_host_bukan_ip_privat(hostname: str) -> tuple[bool, str]:
    """
    Resolusi DNS sebelum request HTTP keluar untuk memblokir SSRF / DNS rebinding
    yang mengarah ke IP privat, loopback (127.0.0.1), link-local (169.254.169.254),
    atau reserved IP.
    """
    try:
        infos = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    except OSError:
        return False, "Gagal menyelesaikan alamat server tujuan. Periksa koneksi internet."

    if not infos:
        return False, "Alamat server tujuan tidak ditemukan."

    for _, _, _, _, sockaddr in infos:
        ip_str = sockaddr[0]
        try:
            ip_obj = ipaddress.ip_address(ip_str)
        except ValueError:
            return False, "Alamat IP server tujuan tidak valid."
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            return False, "Koneksi ke alamat jaringan internal ditolak demi keamanan."

    return True, ""


def validasi_url_scele(url: str) -> tuple[bool, str]:
    """
    Validasi ketat URL kalender SCELE Fasilkom UI (anti-SSRF & anti-path-traversal):
    - Wajib HTTPS, host persis `scele.cs.ui.ac.id`, port default/443, tanpa user@host.
    - Path wajib persis `/calendar/export_execute.php` (menolak `/calendar/../...php`).
    - Tidak boleh ada fragment `#...` maupun duplikat parameter `userid`/`authtoken`.
    - `userid` wajib digit ASCII 0-9 dan `authtoken` alfanumerik 8-128 karakter.
    """
    bersih = (url or "").strip()
    if not bersih:
        return False, "URL kalender SCELE tidak boleh kosong."
    if len(bersih) > 1024:
        return False, "URL terlalu panjang."
    if _CONTROL_CHARS_RE.search(bersih) or " " in bersih:
        return False, "URL mengandung spasi atau karakter tidak valid."

    try:
        parsed = urlsplit(bersih)
    except ValueError:
        return False, "Format URL tidak valid."

    if parsed.scheme.lower() != "https":
        return False, "URL wajib menggunakan protokol HTTPS."

    if parsed.username is not None or parsed.password is not None:
        return False, "URL tidak boleh mengandung kredensial sebelum nama host."

    if (parsed.hostname or "").lower() != ALLOWED_SCELE_HOST:
        return False, f"URL wajib berasal dari domain resmi {ALLOWED_SCELE_HOST}."

    try:
        port = parsed.port
    except ValueError:
        return False, "Port pada URL tidak valid."
    if port not in (None, 443):
        return False, "URL hanya diizinkan menggunakan port standar HTTPS (443)."

    if parsed.fragment:
        return False, "URL kalender tidak boleh mengandung fragment (#)."

    if ".." in parsed.path or "//" in parsed.path or parsed.path != ALLOWED_SCELE_EXPORT_PATH:
        return (
            False,
            "URL bukan tautan ekspor kalender SCELE yang valid. "
            "Salin langsung dari tombol 'Get calendar URL' di SCELE.",
        )

    qs = parse_qs(parsed.query, keep_blank_values=True)
    userids = qs.get("userid") or []
    tokens = qs.get("authtoken") or []

    if len(userids) != 1 or not _ASCII_DIGITS_RE.fullmatch(userids[0].strip()):
        return False, "Parameter 'userid' tidak valid pada URL kalender SCELE."
    if len(tokens) != 1 or not _AUTHTOKEN_RE.fullmatch(tokens[0].strip()):
        return False, "Parameter 'authtoken' tidak valid pada URL kalender SCELE."

    return True, ""


def validasi_url_discord_webhook(url: str) -> tuple[bool, str]:
    """
    Validasi ketat URL Discord Webhook pribadi (anti-SSRF) untuk pengiriman
    notifikasi per-user ketika aplikasi dijalankan di server multi-user.
    """
    bersih = (url or "").strip()
    if not bersih:
        return True, ""  # Opsional (boleh dikosongkan untuk menonaktifkan)
    if len(bersih) > 512 or _CONTROL_CHARS_RE.search(bersih) or " " in bersih:
        return False, "Format URL Discord Webhook tidak valid."

    try:
        parsed = urlsplit(bersih)
    except ValueError:
        return False, "Format URL Discord Webhook tidak valid."

    if parsed.scheme.lower() != "https":
        return False, "Discord Webhook wajib menggunakan HTTPS."
    if parsed.username is not None or parsed.password is not None:
        return False, "URL Webhook tidak boleh mengandung kredensial user@host."
    if (parsed.hostname or "").lower() not in ALLOWED_DISCORD_HOSTS:
        return False, "URL Webhook wajib berasal dari domain resmi discord.com."
    try:
        if parsed.port not in (None, 443):
            return False, "Port URL Webhook tidak valid."
    except ValueError:
        return False, "Port URL Webhook tidak valid."
    if parsed.query or parsed.fragment or ".." in parsed.path:
        return False, "URL Discord Webhook mengandung parameter atau path tidak valid."
    if not _DISCORD_WEBHOOK_PATH_RE.fullmatch(parsed.path):
        return False, "Path URL bukan format Discord Webhook resmi (/api/webhooks/...)."

    return True, ""


def cek_peringatan_rentang_url(url: str) -> Optional[str]:
    """Memberi saran ramah jika preset_time pada URL SCELE terlalu sempit."""
    try:
        qs = parse_qs(urlsplit(url.strip()).query)
    except ValueError:
        return None

    preset_time = (qs.get("preset_time") or [""])[0].lower()
    if preset_time and preset_time not in ("recentupcoming", "monthnow", "custom"):
        return (
            "Tips: URL SCELE kamu memakai rentang waktu pendek "
            f"(`{escape_markdown(preset_time)}`). Agar tugas dan kuis bulan depan ikut ter-update otomatis, "
            "disarankan memilih opsi **Recent and next 60 days** saat mengambil URL di SCELE."
        )
    return None
