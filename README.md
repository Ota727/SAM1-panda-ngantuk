# Panda Ngantuk — Deadline Notifier & Pemantau Kuis SCELE Fasilkom UI

Aplikasi pemantau tenggat tugas dan kuis berbasis Python untuk mahasiswa Fasilkom UI (`scele.cs.ui.ac.id`). Cukup mendaftar dan menempelkan **URL Kalender SCELE satu kali saja**, aplikasi akan memverifikasi kelas mahasiswa, memperbarui jadwal secara otomatis, mengirim pengingat sesuai interval pilihan pengguna, serta mengirim **notifikasi otomatis setiap kali ada kuis yang sedang berlangsung**.

Mendukung penyimpanan **Neon PostgreSQL** untuk deployment cloud di **Streamlit Community Cloud** serta fallback **SQLite WAL** otomatis untuk penggunaan lokal.

---

## 1. Latar Belakang Masalah
Mahasiswa dalam satu semester mengambil banyak mata kuliah dengan tenggat tugas dan jadwal kuis yang tersebar di halaman SCELE masing-masing mata kuliah. Dua masalah yang paling sering terjadi:
1. Tenggat tugas baru disadari ketika waktu sudah sangat mepet karena pengecekan dilakukan secara manual satu per satu.
2. Kuis di SCELE dibuka pada rentang waktu singkat yang ditentukan dosen (sering kali pada malam hari, mis. `19:30–20:00 WIB`), sehingga mudah terlupa untuk dikerjakan.

**Panda Ngantuk** menyelesaikan masalah ini melalui satu dashboard terpusat bertema resmi **Fasilkom UI** yang menarik *live feed* kalender SCELE secara otomatis, memisahkan kelas mahasiswa dari data PDF resmi, menyimpan data secara persisten di **Neon PostgreSQL**, dan menjalankan pengingat multi-kanal (Browser Web Notification, Discord Webhook privat, serta Windows Toast lokal).

---

## 2. Teknologi & Konsep Baru di Luar Materi Kelas DDP 1

| Teknologi / Konsep | Peran di Fungsi Inti | Alasan Pemilihan & Cara Kerja |
| --- | --- | --- |
| **Streamlit (`@st.fragment`)** | Antarmuka web & pemantau real-time (`app.py`, `src/theme.py`) | Membangun dashboard responsif beridentitas Fasilkom UI, autentikasi persisten 30 hari, pencarian, ekspor CSV, dan pembaruan banner *Kuis Sedang Berjalan* setiap 30 detik secara penuh dengan Python. |
| **Neon PostgreSQL (`psycopg`) + SQLite WAL** | Lapisan database dual-backend (`src/database.py`) | Mendukung **Neon Serverless PostgreSQL** (via `DATABASE_URL` / Streamlit Secrets, SSL wajib `sslmode=require`, transaksi eksplisit, dan `pg_advisory_xact_lock` untuk klaim notifikasi & lease worker) dengan fallback **SQLite WAL** (`BEGIN IMMEDIATE`) otomatis untuk mode lokal & unit test. |
| **iCalendar (`icalendar`)** | Parsing kalender `.ics` SCELE (`src/calendar_sync.py`) | Mengurai standar RFC 5545 secara akurat (*line folding*, variasi zona waktu, penggabungan event kuis `opens` + `closes`) dengan batas 1.000 event dan validasi rentang tahun aman. |
| **PDF Extraction (`pdfplumber`)** | Deteksi otomatis prodi & kelas (`src/pdf_kelas.py`) | Mengekstrak tabel pembagian kelas dari `IK.pdf`, `SI.pdf`, dan `AI.pdf` untuk menyaring tugas/kuis kelas lain (hanya dibuka setelah akun memverifikasi URL SCELE demi privasi). |
| **Parallel Background Worker & Multi-Channel Notifier** | Penjadwal otomatis & pengiriman (`src/notifier.py`, `worker.py`) | Evaluasi notifikasi dijalankan lebih dulu (lokal & cepat) sebelum auto-sync paralel (`ThreadPoolExecutor`), dengan kanal **Browser Web Notification API**, **Discord Webhook privat per NPM** (masuk ke HP/laptop di mode cloud), serta **Windows WinRT Toast** lokal. |
| **Keamanan Kriptografi & Anti-SSRF** | Proteksi akun, privasi, & token (`src/security.py`) | *PBKDF2-HMAC-SHA256* + salt acak, dummy constant-time verification, Recovery Code ter-hash, `session_version` invalidation, *Encrypt-then-MAC* untuk token SCELE/Discord, validasi exact path + DNS anti-IP privat, serta proteksi XSS (`html.escape`). |

---

## 3. Struktur Proyek

```text
panda-ngantuk/
├── app.py                        # Aplikasi web utama Streamlit (Auth + Dashboard Fasilkom UI)
├── worker.py                     # Background worker mandiri (auto-sync & notifikasi)
├── worker_silent.pyw             # Peluncur worker Windows tanpa jendela terminal
├── web_silent.pyw                # Peluncur web lokal Windows tanpa jendela terminal
├── requirements.txt              # Dependensi Python (termasuk psycopg[binary] untuk Neon)
├── DESIGN.md                     # Dokumentasi sistem desain Template Resmi Fasilkom UI
├── .streamlit/
│   └── config.toml               # Konfigurasi tema terang Fasilkom UI & proteksi error
├── assets/
│   └── makara_fasilkom.png       # Emblem resmi Makara Fasilkom UI (header & favicon)
├── data/
│   └── README.md                 # Panduan penempatan PDF pembagian kelas lokal
├── scripts/
│   ├── pasang_background_windows.ps1
│   └── matikan_background_windows.ps1
├── src/
│   ├── config.py                 # Konstanta WIB, peta matkul, & pembaca env/Streamlit Secrets
│   ├── models.py                 # Model JadwalItem, PengaturanNotifikasi, & format WIB
│   ├── security.py               # PBKDF2, Encrypt-then-MAC, Recovery Code, & anti-SSRF
│   ├── database.py               # Dual-backend Neon PostgreSQL + SQLite WAL + lease lock
│   ├── pdf_kelas.py              # Ekstraksi kelas PDF & filter kelas tugas/kuis
│   ├── calendar_sync.py          # Pengunduh URL SCELE aman & parser .ics RFC 5545
│   ├── notifier.py               # Mesin pengingat H-X, kuis berjalan, Quiet Hours, & kanal
│   ├── background_service.py     # Kontrol proses background lokal Windows
│   └── theme.py                  # Sistem tema Fasilkom UI, taskbar tab, & komponen anti-XSS
└── tests/
    └── test_core.py              # Unit test keamanan, konkurensi multi-thread, & adapter DB
```

---

## 4. Fitur Utama
- **Input URL SCELE Sekali (Auto-Sync Paralel)**: Link `Get calendar URL` SCELE adalah *live feed* dinamis. Aplikasi otomatis menarik jadwal terbaru secara berkala: menambah tugas/kuis baru, memperbarui tenggat berubah (+ mereset pengingatnya), dan membersihkan jadwal yang dibatalkan tanpa menghapus status **"Selesai"**.
- **Pengingat Deadline Custom (H-X & Pengulangan)**: Bebas menambah/menghapus titik pengingat dalam hari (`1–30`), jam (`1–720`), maupun menit (`1–43200`) seperti `H-3 hari`, `H-1 hari`, `H-3 jam`, `H-45 menit`, dilengkapi pratinjau *"Pengingat berikutnya"* pada tiap jadwal.
- **Notifikasi Otomatis Kuis Sedang Berjalan & Mode Tenang (Quiet Hours)**: Menyimpan `waktu_mulai` (`opens`) dan `waktu_selesai` (`closes`), mengirim notifikasi sebelum kuis buka dan selama kuis berjalan, dengan opsi menembus *Quiet Hours* untuk kuis malam.
- **Multi-Kanal Notifikasi Perangkat**: Browser Web Notification API, **Discord Webhook privat per akun** (notifikasi sampai ke HP/laptop di mode Streamlit Cloud), serta Windows Desktop Toast lokal.
- **Form Manual Sesuai Prodi, Impor `.ics`, Ekspor CSV, Login Persisten 30 Hari, Recovery Code, & Hapus Akun Permanen**.

---

## 5. Keamanan & Penanganan Error
1. **Isolasi Akun & Anti-Squatting**: Setiap NPM dilindungi PIN/kata sandi (PBKDF2) + Kode Pemulihan sekali pakai. Pendaftaran duplikat NPM/URL ditolak secara atomik dengan pesan non-enumeratif. Data kelas pribadi dari PDF **tidak pernah ditampilkan** sebelum akun memverifikasi URL SCELE yang sah.
2. **Proteksi Brute-Force & Anti-CPU DoS**: Batas panjang kata sandi dicek sebelum PBKDF2; 5x gagal login/reset mengunci sementara 5 menit dan otomatis mereset counter setelah masa tunggu berakhir.
3. **Sesi Aman**: Idle timeout 60 menit, cookie/token sesi persisten 30 hari (hanya hash SHA-256 yang tersimpan di DB), dan pengecekan `session_version` (ubah/reset sandi langsung mengeluarkan sesi perangkat lain).
4. **Enkripsi Token & Kunci Aman**: Mendukung `PANDA_SECRET_KEY` (via Streamlit Secrets / env var) di cloud atau pembuatan `.secret_key` atomik (`O_CREAT | O_EXCL`) di lokal tanpa menimpa kunci rusak.
5. **Anti-SSRF, Anti-SQLi, Anti-XSS**: Exact path `/calendar/export_execute.php`, blokir path traversal (`..`), blokir DNS ke IP privat/loopback, blokir digit Unicode palsu pada NPM/userid, 100% *parameterized queries*, serta `html.escape(..., quote=True)` pada seluruh komponen HTML.
6. **Ketahanan Multi-Worker & Input Ekstrem**: Klaim notifikasi atomik (`klaim_notifikasi_atomik`) + worker lease (`pg_advisory_xact_lock` di PostgreSQL / `BEGIN IMMEDIATE` di SQLite) mencegah notifikasi ganda; validasi rentang tahun (`2020–2035`); batas 5 MB & 1.000 event per `.ics`; batas 200 jadwal manual per akun; pembersihan retensi log otomatis.

---

## 6. Deploy ke Streamlit Community Cloud + Neon PostgreSQL (Gratis)

### Langkah 1 — Buat Database di Neon
1. Masuk ke [neon.tech](https://neon.tech) dan buat *Project* baru (paket gratis / Free Tier).
2. Di dashboard Neon, buka bagian **Connection Details**, aktifkan opsi **Connection pooling** (direkomendasikan), lalu salin **Connection String** berformat:
   ```text
   postgresql://neondb_owner:PASSWORD@ep-xxxx-pooler.region.aws.neon.tech/neondb?sslmode=require
   ```

### Langkah 2 — Buat Kunci Enkripsi Rahasia (Sekali Saja)
Jalankan perintah berikut di terminal untuk menghasilkan `PANDA_SECRET_KEY` (64 karakter hex / 32 byte):
```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

### Langkah 3 — Deploy di Streamlit Community Cloud
1. Pastikan kode sudah di-push ke repositori GitHub tim (Public).
2. Buka [share.streamlit.io](https://share.streamlit.io) → klik **Create app** → **Deploy a public app from GitHub**.
3. Pilih repositori kalian, branch `main`, dan **Main file path**: `app.py`.
4. Klik **Advanced settings…** → isi kotak **Secrets** dengan format TOML berikut:
   ```toml
   DATABASE_URL = "postgresql://neondb_owner:PASSWORD@ep-xxxx-pooler.region.aws.neon.tech/neondb?sslmode=require"
   PANDA_SECRET_KEY = "paste_64_karakter_hex_dari_langkah_2"
   PANDA_SERVER_MODE = "1"
   ```
5. Klik **Deploy!**. Saat pertama kali menyala, `Panda Ngantuk` otomatis membuat seluruh tabel dan indeks di **Neon PostgreSQL** serta menampilkan penanda `DB: Neon PostgreSQL` pada header aplikasi.

> **Tips Notifikasi di Mode Cloud:** Karena aplikasi berjalan di server cloud, hubungkan **Discord Webhook pribadi** di tab *Notifikasi* agar pengingat deadline & kuis masuk langsung ke HP dan laptop, serta izinkan *Notifikasi Browser* pada perangkat yang digunakan.

---

## 7. Instalasi & Cara Menjalankan Secara Lokal

### Menjalankan Secara Lokal (Windows/macOS/Linux)
```bash
git clone <URL_REPO_GITHUB>
cd panda-ngantuk
pip install -r requirements.txt
streamlit run app.py
```
Secara default mode lokal menggunakan database `pengingat.db` (SQLite WAL). Jika ingin menguji koneksi ke **Neon PostgreSQL** langsung dari laptop, buat file `.streamlit/secrets.toml` *(sudah masuk `.gitignore`)* dengan isi yang sama seperti Langkah 3 di atas.

Opsional menjalankan worker mandiri (tetap aktif meski browser ditutup):
```bash
python worker.py
```

### Menjalankan di Background Windows (Tanpa Membuka Website)
Jalankan 1 perintah ini sekali saja di PowerShell (tanpa hak Administrator):
```powershell
cd panda-ngantuk
.\scripts\pasang_background_windows.ps1
```
Perintah ini otomatis memasang autostart saat login Windows tanpa jendela terminal untuk:
- **Background Notifier (`worker_silent.pyw`)**: terus auto-sync SCELE & mengirim Windows Toast langsung ke laptop walau browser ditutup.
- **Website Background (`web_silent.pyw`)**: menjaga website selalu siap dibuka di laptop (`http://localhost:8501`) dan di **HP pada Wi-Fi yang sama** (`http://<IP-Laptop>:8501`).

Untuk mematikan & menghapus autostart kapan saja:
```powershell
.\scripts\matikan_background_windows.ps1
```

### Menjalankan Unit Test & Stress Test Konkurensi
```bash
python -m unittest discover -s tests -v
```
