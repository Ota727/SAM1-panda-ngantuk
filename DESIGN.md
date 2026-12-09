# Design System — Panda Ngantuk (`Template Resmi Fasilkom UI`)

Dokumentasi desain antarmuka **Panda Ngantuk**, disusun mengikuti pedoman **`pbakaus/impeccable` (Mode: *Operate*)** dan identitas visual resmi **Fakultas Ilmu Komputer Universitas Indonesia (Fasilkom UI)** agar cepat dipindai, bersih, dan bebas dari pola generik *"AI slop"*.

---

## 1. Prinsip Inti (Impeccable — *Operate Mode*)

1. **Task-First Clarity (*Earned Familiarity*)**: Daftar **KUIS** dan **TUGAS** langsung tampil di bagian paling atas dashboard tanpa perlu menggulir ke bawah. Jadwal yang belum selesai selalu diletakkan di atas jadwal yang sudah selesai.
2. **Identitas Resmi Fasilkom UI yang Terkendali**:
   - Menggunakan emblem **Makara Fasilkom UI** resmi (`assets/makara_fasilkom.png`, biru `#070C9B` di kiri dan merah `#E11D1D` di kanan) beserta garis vertikal biru-merah khas Fasilkom UI pada header putih bersih.
   - **Dilarang** gradien ungu-biru, efek *glow* neon, *glassmorphism* dekoratif, atau tumpukan kartu di dalam kartu (*cards-in-cards*).
   - Seluruh animasi mikro menghormati `prefers-reduced-motion: reduce`.
3. **Keterbacaan Input Mutlak (*Light Input Guard*)**:
   - Seluruh formulir, kolom teks, *dropdown* (`selectbox`), pemilih tanggal/jam, dan kotak unggah berkas `.ics` dipaksa menggunakan `color-scheme: light !important`, latar putih bersih (`#FFFFFF`), dan teks gelap (`#0F172A`) sehingga tidak pernah berubah menjadi kotak abu-abu gelap/hitam meskipun Windows atau browser berada di mode gelap.
4. **Kepadatan Terstruktur (*Scannable Density*)**: Baris jadwal disusun ramping dengan rel status kiri (`3px`) sehingga prioritas (Kuis Sedang Berjalan → Mendesak → 3 Hari → 7 Hari → Mendatang → Selesai) terbaca dalam 2 detik.
5. **Keamanan UI Wajib**: Setiap string dinamis (judul tugas/kuis, kategori, log notifikasi) wajib melalui `html.escape(..., quote=True)` (`_e()`) untuk mencegah XSS dan `_rapikan_html()` agar parser CommonMark tidak pernah merender HTML sebagai blok kode.

---

## 2. Palet Warna (Makara Fasilkom UI)

| Peran Token | Nilai Hex | Penggunaan |
| --- | --- | --- |
| `--bg-canvas` | `#F6F7FA` | Latar belakang utama aplikasi (abu terang netral, nyaman di mata) |
| `--bg-surface` | `#FFFFFF` | Header Fasilkom UI, baris jadwal, formulir, dan seluruh kotak input |
| `--bg-subtle` | `#EEF0F5` | Lapisan netral kedua (rel taskbar tab, hover tombol sekunder) |
| `--border-hairline` | `#DDE2EC` | Garis pemisah tipis `1px` |
| `--border-strong` | `#CBD5E1` | Garis batas kotak input & hover |
| `--ink-primary` | `#0F172A` | Teks utama & teks input (kontras > 15:1, WCAG AAA) |
| `--ink-secondary` | `#475569` | Label input, waktu WIB, subjudul (kontras > 7:1, WCAG AA) |
| `--ink-muted` | `#64748B` | Metadata sekunder (sumber, pratinjau notifikasi) |
| `--fsk-blue` | `#070C9B` | **Biru Makara Fasilkom UI** — tombol primer, tab aktif, tag matkul, heading seksi |
| `--fsk-blue-hover` | `#05087A` | State hover tombol primer |
| `--fsk-blue-soft` | `#EEF0FF` | Latar tag mata kuliah, chip prodi, & pilihan aktif dropdown |
| `--fsk-red` | `#E11D1D` | **Merah Makara Fasilkom UI** — pita identitas, banner kuis berjalan, & status mendesak |

### Semantik Status Urgensi (State-Rich Vocabulary)

| Status | Teks (`fg`) | Latar Pill (`bg`) | Garis Kiri (`rail`) |
| --- | --- | --- | --- |
| **Kuis Sedang Berjalan / Mendesak (< 24 jam)** | `#B91C1C` | `#FEF2F2` | `#E11D1D` |
| **Dalam 3 Hari** | `#9A3412` | `#FFF7ED` | `#EA580C` |
| **Dalam 7 Hari** | `#070C9B` | `#EEF0FF` | `#070C9B` |
| **Sudah Selesai** | `#15803D` | `#F0FDF4` | `#16A34A` |
| **Mendatang / Berakhir** | `#334155` | `#F1F5F9` | `#94A3B8` |

---

## 3. Tipografi (Skala Rapat, Tanpa `clamp()`)

- **Keluarga Font Tunggal**: `Inter` (dengan fallback `-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif`).
- **Angka & Kode**: `JetBrains Mono` / `ui-monospace` dengan `font-variant-numeric: tabular-nums` khusus untuk hitung mundur, jam WIB, NPM, metrik KPI, dan Kode Pemulihan agar angka tidak bergeser saat diperbarui.
- **Skala Tetap (`rem`)**:
  - Wordmark / Judul Aplikasi: `1.28rem` (weight `700`, letter-spacing `-0.025em`)
  - Eyebrow Fakultas: `0.72rem` (weight `600`, uppercase, `Fakultas Ilmu Komputer · UI`)
  - Judul Seksi: `0.84rem` (weight `700`, uppercase, Biru Makara `#070C9B`)
  - Judul Tugas / Kuis: `0.94rem` (weight `600`, line-height `1.35`)
  - Teks Tubuh & Input: `0.875rem` (14px di desktop, otomatis `16px` di layar HP `<= 640px` anti-zoom iOS)
  - Pill, Badge, & Metadata: `0.75rem` (12px, weight `500`)

---

## 4. Layout & Komponen Utama

- **Lebar Maksimum Konten**: `1060px` terpusat untuk dashboard; `500px` terpusat untuk halaman autentikasi.
- **Header Putih Resmi Fasilkom UI (`.pn-topbar`)**: Pita atas `4px` terbelah 50% Biru Makara + 50% Merah Makara, emblem Makara + garis vertikal biru-merah, chip NPM/Prodi/Mode/Worker/Sync, serta tombol `Sinkronkan` dan `Keluar`.
- **Navigasi Tab Bergaya Windows 11 Taskbar**: Rel netral terang (`#EAECEF`) dengan tombol tab mengambang putih saat aktif dan indikator pil biru-merah `24px × 3px` di bagian bawah.
- **Form Tambah Manual**: Latar putih bersih, pilihan mata kuliah otomatis mengikuti prodi pengguna (`IK`, `SI`, atau `AI`) plus opsi mata kuliah kustom, seluruh input berkontras tinggi.
- **Strip Ringkasan (KPI Bar) & Layanan Background**: Diletakkan rapi di bawah daftar tugas agar tugas & kuis selalu menjadi fokus utama sejak halaman dibuka.
