"""
Sistem desain dan komponen antarmuka Template Resmi Fasilkom UI untuk Panda Ngantuk.

Disusun mengikuti pedoman `pbakaus/impeccable` (Mode: Operate) dan identitas
resmi Makara Fakultas Ilmu Komputer Universitas Indonesia:
- Biru Makara Fasilkom UI (`#070C9B`) untuk aksi utama, penanda aktif, & heading.
- Merah Makara Fasilkom UI (`#E11D1D` / `#B91C1C`) untuk status Kuis Berjalan & Mendesak.
- Kanvas terang (`#F6F7FA`) + permukaan & seluruh kotak input putih bersih (`#FFFFFF`)
  dengan `color-scheme: light` agar teks input selalu terbaca jelas meski OS/browser
  dalam mode gelap.
- Navigasi tab bergaya Windows 11 Taskbar dengan indikator pil biru-merah di bawah.
- Keamanan XSS mutlak (`_e()`) & bebas code-block CommonMark (`_rapikan_html()`).
"""

import base64
import html
from datetime import datetime
from functools import lru_cache
from typing import Optional

from src.config import BASE_DIR
from src.models import (
    JadwalItem,
    format_jam_wib,
    format_sisa_waktu,
    format_waktu_wib,
    label_matkul_dari_kategori,
)
from src.security import sanitasi_teks

_LOGO_PATH = BASE_DIR / "assets" / "More Then 3 Days.png"


def _e(nilai: object, maks: int = 300) -> str:
    """Sanitasi karakter kontrol lalu escape penuh HTML/atribut untuk mencegah XSS."""
    return html.escape(sanitasi_teks(str(nilai or ""), maks), quote=True)


def _rapikan_html(fragment: str) -> str:
    """
    Menghapus baris kosong dan indentasi spasi di awal setiap baris agar parser
    CommonMark pada Streamlit tidak pernah salah mengira HTML sebagai code block.
    """
    return "\n".join(baris.strip() for baris in fragment.splitlines() if baris.strip())


@lru_cache(maxsize=1)
def _ambil_makara_data_uri() -> Optional[str]:
    """Memuat logo resmi Makara Fasilkom UI dari assets/ sebagai base64 data URI."""
    if not _LOGO_PATH.is_file():
        return None
    try:
        b64 = base64.b64encode(_LOGO_PATH.read_bytes()).decode("ascii")
        return f"data:image/png;base64,{b64}"
    except OSError:
        return None

@lru_cache(maxsize=8)
def _ambil_asset_data_uri(nama_file: str) -> Optional[str]:
    path = BASE_DIR / "assets" / nama_file
    if not path.is_file():
        return None
    try:
        ext = path.suffix.lower().lstrip(".")
        mime = "image/jpeg" if ext in ("jpg", "jpeg") else f"image/{ext}"
        b64 = base64.b64encode(path.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{b64}"
    except OSError:
        return None


def _pilih_gambar_urgensi(urgensi: str, sisa_detik: float) -> Optional[str]:
    if urgensi in ("Selesai", "Berakhir"):
        return _ambil_asset_data_uri("No Active Deadline.png")
    if 0 < sisa_detik < 3 * 3600:
        return _ambil_asset_data_uri("less than 3 hours.png")
    peta_gambar = {
        "Dalam 7 hari": "More Then 3 Days.png",
        "Dalam 3 hari": "1-3 dAYS.png",
        "Mendesak": "3-24 haours.png",
        "Sedang Berjalan": "less than 3 hours.png",
        "Mendatang": "More Then 3 Days.png",
    }
    nama = peta_gambar.get(urgensi)
    return _ambil_asset_data_uri(nama) if nama else None
def _render_emblem_makara_html() -> str:
    """Mengembalikan elemen logo resmi Makara Fasilkom UI + garis vertikal biru-merah."""
    uri = _ambil_makara_data_uri()
    if uri:
        logo_tag = f'<img src="{uri}" alt="Makara Fasilkom UI" class="pn-makara-img" />'
    else:
        logo_tag = '<span class="pn-brand-mark" aria-hidden="true">PN</span>'

    return (
        f'<span class="pn-makara-wrap">{logo_tag}</span>'
        '<span class="pn-fsk-vbar" aria-hidden="true">'
        '<span class="pn-fsk-vhair"></span>'
        '<span class="pn-fsk-vblue"></span>'
        '<span class="pn-fsk-vred"></span>'
        '<span class="pn-fsk-vhair"></span>'
        '</span>'
    )


def ambil_css_utama(mode_auth: bool = False) -> str:
    """Mengembalikan blok <style> CSS statis Template Fasilkom UI (Impeccable Operate)."""
    lebar_maks = "500px" if mode_auth else "1060px"
    padding_atas = "4.0rem" if mode_auth else "3.35rem"

    return f"""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap');

:root {{
    color-scheme: light !important;
    --bg-canvas: #F6F7FA;
    --bg-surface: #FFFFFF;
    --bg-subtle: #EEF0F5;
    --border-hairline: #DDE2EC;
    --border-strong: #CBD5E1;
    --ink-primary: #0F172A;
    --ink-secondary: #475569;
    --ink-muted: #64748B;
    --fsk-blue: #070C9B;
    --fsk-blue-hover: #05087A;
    --fsk-blue-soft: #EEF0FF;
    --fsk-blue-border: #C7D2FE;
    --fsk-red: #E11D1D;
    --danger-fg: #B91C1C;
    --danger-bg: #FEF2F2;
    --danger-border: #FECACA;
    --danger-rail: #E11D1D;
    --warn-fg: #9A3412;
    --warn-bg: #FFF7ED;
    --warn-border: #FED7AA;
    --warn-rail: #EA580C;
    --info-fg: #070C9B;
    --info-bg: #EEF0FF;
    --info-border: #C7D2FE;
    --info-rail: #070C9B;
    --ok-fg: #15803D;
    --ok-bg: #F0FDF4;
    --ok-border: #BBF7D0;
    --ok-rail: #16A34A;
    --neutral-fg: #334155;
    --neutral-bg: #F1F5F9;
    --neutral-border: #E2E8F0;
    --neutral-rail: #94A3B8;
    --font-sans: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    --font-mono: 'JetBrains Mono', ui-monospace, SFMono-Regular, Consolas, monospace;
}}

/* Global Canvas & Typography */
html, body, [data-testid="stAppViewContainer"], .stApp {{
    color-scheme: light !important;
    background-color: var(--bg-canvas) !important;
    color: var(--ink-primary) !important;
    font-family: var(--font-sans);
    -webkit-font-smoothing: antialiased;
    overflow-x: hidden;
}}

/* Sembunyikan chrome bawaan Streamlit agar tidak menimpa header aplikasi */
#MainMenu, footer {{
    visibility: hidden;
}}
header[data-testid="stHeader"] {{
    background: transparent !important;
    backdrop-filter: none !important;
    border-bottom: none !important;
    height: 2.4rem;
}}

/* Kontainer utama terpusat & disiplin */
.block-container {{
    max-width: {lebar_maks} !important;
    padding-top: {padding_atas} !important;
    padding-bottom: 3.5rem !important;
    padding-left: 1.5rem !important;
    padding-right: 1.5rem !important;
}}

h1, h2, h3 {{
    font-family: var(--font-sans) !important;
    color: var(--ink-primary) !important;
    letter-spacing: -0.02em;
}}
p, label, span, div {{
    font-family: var(--font-sans);
}}

/* Tabs bergaya Windows 11 Taskbar dengan indikator biru-merah Makara Fasilkom UI */
.stTabs [data-baseweb="tab-list"] {{
    display: flex !important;
    align-items: center !important;
    gap: 0.35rem !important;
    background-color: #EAECEF !important;
    border: 1px solid var(--border-hairline) !important;
    border-radius: 10px !important;
    padding: 0.3rem !important;
    margin-bottom: 0.9rem !important;
    width: fit-content !important;
    max-width: 100% !important;
}}
.stTabs button[data-baseweb="tab"] {{
    position: relative !important;
    height: 2.38rem !important;
    padding: 0 1.05rem !important;
    margin: 0 !important;
    background-color: transparent !important;
    border: 1px solid transparent !important;
    border-radius: 7px !important;
    color: var(--ink-secondary) !important;
    font-size: 0.875rem !important;
    font-weight: 500 !important;
    transition: background-color 140ms ease, color 140ms ease, border-color 140ms ease, box-shadow 140ms ease !important;
}}
.stTabs button[data-baseweb="tab"] p,
.stTabs button[data-baseweb="tab"] span {{
    color: inherit !important;
    font-weight: inherit !important;
    font-size: 0.875rem !important;
}}
.stTabs button[data-baseweb="tab"]::after {{
    content: "";
    position: absolute;
    left: 50%;
    bottom: 3px;
    transform: translateX(-50%);
    width: 0;
    height: 3px;
    border-radius: 999px;
    background: linear-gradient(90deg, var(--fsk-blue) 0%, var(--fsk-blue) 50%, var(--fsk-red) 50%, var(--fsk-red) 100%);
    opacity: 0;
    transition: width 150ms ease, opacity 150ms ease;
}}
.stTabs button[data-baseweb="tab"]:hover {{
    background-color: rgba(255, 255, 255, 0.78) !important;
    color: var(--fsk-blue) !important;
}}
.stTabs button[data-baseweb="tab"]:hover::after {{
    width: 10px;
    opacity: 0.4;
}}
.stTabs button[data-baseweb="tab"][aria-selected="true"] {{
    background-color: var(--bg-surface) !important;
    border: 1px solid #D5DCE6 !important;
    border-radius: 7px !important;
    color: var(--fsk-blue) !important;
    font-weight: 600 !important;
    box-shadow: 0 1px 2px rgba(7, 12, 155, 0.09) !important;
}}
.stTabs button[data-baseweb="tab"][aria-selected="true"]::after {{
    width: 24px;
    opacity: 1;
}}
.stTabs [data-baseweb="tab-highlight"],
.stTabs [data-baseweb="tab-border"] {{
    display: none !important;
}}

/* Form & Permukaan Input — DIPAKSA PUTIH BERSIH + TEKS GELAP (anti kotak hitam di dark-mode OS) */
[data-testid="stForm"] {{
    color-scheme: light !important;
    background-color: var(--bg-surface) !important;
    border: 1px solid var(--border-hairline) !important;
    border-radius: 10px !important;
    padding: 1.25rem 1.35rem !important;
}}

input,
select,
textarea,
.stTextInput input,
.stNumberInput input,
.stDateInput input,
.stTimeInput input,
.stTextArea textarea,
[data-testid="stTextInputRootElement"],
[data-testid="stNumberInputContainer"],
[data-baseweb="input"],
[data-baseweb="base-input"],
[data-baseweb="input"] input,
[data-baseweb="base-input"] input,
[data-baseweb="select"] > div,
[data-baseweb="select"] input {{
    color-scheme: light !important;
    background-color: #FFFFFF !important;
    color: #0F172A !important;
    -webkit-text-fill-color: #0F172A !important;
    caret-color: #070C9B !important;
    font-size: 0.875rem !important;
}}

[data-baseweb="select"] > div > div,
[data-baseweb="select"] span {{
    background-color: transparent !important;
    color: #0F172A !important;
    -webkit-text-fill-color: #0F172A !important;
}}

[data-baseweb="select"] svg {{
    fill: #475569 !important;
    color: #475569 !important;
}}

[data-baseweb="input"],
[data-baseweb="base-input"],
[data-baseweb="select"] > div {{
    border: 1px solid var(--border-strong) !important;
    border-radius: 6px !important;
    transition: border-color 120ms ease, box-shadow 120ms ease;
}}

[data-baseweb="input"]:focus-within,
[data-baseweb="base-input"]:focus-within,
[data-baseweb="select"] > div:focus-within {{
    border-color: var(--fsk-blue) !important;
    box-shadow: 0 0 0 3px rgba(7, 12, 155, 0.14) !important;
}}

.stTextInput input::placeholder,
.stNumberInput input::placeholder,
.stTextArea textarea::placeholder {{
    color: #94A3B8 !important;
    -webkit-text-fill-color: #94A3B8 !important;
    opacity: 1 !important;
}}

/* Menu dropdown select & popover tanggal/jam tetap putih bersih */
[data-baseweb="popover"],
[data-baseweb="popover"] > div,
[data-baseweb="menu"],
[data-baseweb="calendar"],
[role="listbox"] {{
    color-scheme: light !important;
    background-color: #FFFFFF !important;
    color: #0F172A !important;
    border-color: var(--border-hairline) !important;
}}
[role="option"] {{
    background-color: #FFFFFF !important;
    color: #0F172A !important;
}}
[role="option"]:hover,
[role="option"][aria-selected="true"] {{
    background-color: var(--fsk-blue-soft) !important;
    color: var(--fsk-blue) !important;
}}

.stCheckbox p,
.stRadio p {{
    color: var(--ink-primary) !important;
}}

/* Tombol stepper + / - pada number input & area unggah .ics tetap terang */
.stNumberInput button {{
    background-color: #F8FAFC !important;
    color: #0F172A !important;
    border-color: var(--border-hairline) !important;
}}
[data-testid="stFileUploaderDropzone"] {{
    background-color: #F8FAFC !important;
    border: 1px dashed var(--border-strong) !important;
    color: var(--ink-secondary) !important;
}}
[data-testid="stFileUploaderDropzone"] small,
[data-testid="stFileUploaderDropzone"] span {{
    color: var(--ink-secondary) !important;
}}

.stTextInput label, .stNumberInput label, .stSelectbox label,
.stDateInput label, .stTimeInput label, .stCheckbox label, .stFileUploader label {{
    font-size: 0.8125rem !important;
    font-weight: 500 !important;
    color: var(--ink-secondary) !important;
}}

[data-testid="InputInstructions"] {{
    display: none !important;
}}

/* Ubah pointer ketik menjadi pointer klik pada dropdown & pemilih tanggal/jam */
[data-testid="stSelectbox"] [data-baseweb="select"],
[data-testid="stSelectbox"] [data-baseweb="select"] > div,
[data-testid="stSelectbox"] [data-baseweb="select"] > div > div,
[data-testid="stSelectbox"] [data-baseweb="select"] span,
[data-testid="stSelectbox"] [data-baseweb="select"] svg,
.stDateInput input,
.stTimeInput input {{
    cursor: pointer !important;
    caret-color: transparent !important;
    user-select: none !important;
}}
[data-testid="stSelectbox"] input {{
    pointer-events: none !important;
    cursor: pointer !important;
    caret-color: transparent !important;
}}

/* Tombol Primer (Biru Makara Fasilkom) & Sekunder */
.stButton button,
.stFormSubmitButton button,
.stDownloadButton button {{
    border-radius: 6px !important;
    font-size: 0.84rem !important;
    font-weight: 500 !important;
    padding: 0.45rem 0.9rem !important;
    border: 1px solid var(--border-strong) !important;
    background-color: var(--bg-surface) !important;
    color: var(--ink-primary) !important;
    transition: background-color 120ms ease, border-color 120ms ease, color 120ms ease;
    box-shadow: 0 1px 1px rgba(15, 23, 42, 0.04);
}}
.stButton > button:hover,
.stDownloadButton > button:hover {{
    background-color: var(--bg-subtle) !important;
    border-color: #94A3B8 !important;
}}
.stButton > button[kind="primary"],
.stFormSubmitButton > button {{
    background-color: var(--fsk-blue) !important;
    border-color: var(--fsk-blue) !important;
    color: #FFFFFF !important;
}}
.stButton > button[kind="primary"]:hover,
.stFormSubmitButton > button:hover {{
    background-color: var(--fsk-blue-hover) !important;
    border-color: var(--fsk-blue-hover) !important;
}}
.stButton > button[kind="primary"] p,
.stFormSubmitButton > button p {{
    color: #FFFFFF !important;
}}
.stButton > button p,
.stButton > button span,
.stDownloadButton > button p,
.stDownloadButton > button span {{
    color: inherit !important;
}}
[data-baseweb="tooltip"],
[role="tooltip"],
[data-testid="stTooltipContent"] {{
    background-color: #1E293B !important;
    color: #F8FAFC !important;
    border: 1px solid #334155 !important;
    border-radius: 6px !important;
}}
[data-baseweb="tooltip"] *,
[role="tooltip"] *,
[data-testid="stTooltipContent"] * {{
    color: #F8FAFC !important;
    -webkit-text-fill-color: #F8FAFC !important;
}}
/* Expander bersih */
[data-testid="stExpander"] {{
    background-color: var(--bg-surface) !important;
    border: 1px solid var(--border-hairline) !important;
    border-radius: 8px !important;
}}
[data-testid="stExpander"] summary {{
    font-size: 0.85rem !important;
    font-weight: 500 !important;
    color: var(--ink-secondary) !important;
}}

[data-testid="stAlert"] {{
    border-radius: 8px !important;
    font-size: 0.86rem !important;
}}

/* --- Identitas Visual Makara Fasilkom UI --- */
.pn-fsk-ribbon {{
    height: 4px;
    width: 100%;
    border-radius: 999px;
    background: linear-gradient(90deg, var(--fsk-blue) 0%, var(--fsk-blue) 50%, var(--fsk-red) 50%, var(--fsk-red) 100%);
    margin-bottom: 0.85rem;
}}

.pn-brand-row {{
    display: flex;
    align-items: center;
    gap: 0.65rem;
}}
.pn-makara-wrap {{
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 64px;
    height: 64px;
    flex-shrink: 0;
}}
.pn-makara-img {{
    width: 64px;
    height: 64px;
    object-fit: contain;
    border-radius: 0;
    display: block;
}}
.pn-brand-mark {{
    width: 34px;
    height: 34px;
    border-radius: 7px;
    background-color: var(--fsk-blue);
    color: #FFFFFF;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-family: var(--font-mono);
    font-size: 0.82rem;
    font-weight: 700;
    flex-shrink: 0;
}}
.pn-fsk-vbar {{
    display: inline-flex;
    flex-direction: column;
    align-items: center;
    flex-shrink: 0;
}}
.pn-fsk-vhair {{
    width: 1px;
    height: 4px;
    background-color: #CBD5E1;
}}
.pn-fsk-vblue {{
    width: 4px;
    height: 16px;
    background-color: var(--fsk-blue);
    border-radius: 1px 1px 0 0;
}}
.pn-fsk-vred {{
    width: 4px;
    height: 16px;
    background-color: var(--fsk-red);
    border-radius: 0 0 1px 1px;
}}
.pn-eyebrow {{
    font-size: 0.72rem;
    font-weight: 600;
    letter-spacing: 0.05em;
    text-transform: uppercase;
    color: var(--ink-muted);
    line-height: 1.2;
}}
.pn-brand-title {{
    font-size: 1.28rem;
    font-weight: 700;
    letter-spacing: -0.025em;
    color: var(--ink-primary);
    line-height: 1.2;
}}

/* Auth Header */
.pn-auth-header {{
    background-color: var(--bg-surface);
    border: 1px solid var(--border-hairline);
    border-radius: 10px;
    padding: 1.05rem 1.2rem;
    margin-bottom: 1.05rem;
}}
.pn-auth-sub {{
    font-size: 0.84rem;
    color: var(--ink-secondary);
    line-height: 1.48;
    margin: 0.65rem 0 0 0;
}}

/* Dashboard Top Bar (Header Putih Resmi Fasilkom UI) */
.pn-topbar {{
    background-color: var(--bg-surface);
    border: 1px solid var(--border-hairline);
    border-radius: 10px;
    padding: 0.95rem 1.05rem 0.85rem 1.05rem;
    margin-bottom: 0.4rem;
    position: relative;
    overflow: hidden;
}}
.pn-topbar::before {{
    content: "";
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    height: 4px;
    background: linear-gradient(90deg, var(--fsk-blue) 0%, var(--fsk-blue) 50%, var(--fsk-red) 50%, var(--fsk-red) 100%);
}}
.pn-meta-strip {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.42rem;
    margin-top: 0.65rem;
    padding-top: 0.55rem;
    border-top: 1px solid var(--border-hairline);
}}
.pn-chip {{
    display: inline-flex;
    align-items: center;
    gap: 0.35rem;
    padding: 0.16rem 0.54rem;
    border-radius: 999px;
    background-color: #F8FAFC;
    border: 1px solid var(--border-hairline);
    color: var(--ink-secondary);
    font-size: 0.75rem;
    font-weight: 500;
    line-height: 1.3;
}}
.pn-chip-prodi {{
    background-color: var(--fsk-blue-soft);
    border-color: var(--fsk-blue-border);
    color: var(--fsk-blue);
    font-weight: 600;
}}
.pn-chip-mono {{
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
}}
.pn-dot {{
    width: 7px;
    height: 7px;
    border-radius: 999px;
    display: inline-block;
    flex-shrink: 0;
}}
.pn-dot-ok {{ background-color: var(--ok-rail); }}
.pn-dot-muted {{ background-color: var(--neutral-rail); }}
.pn-dot-live {{
    background-color: var(--danger-rail);
    animation: pn-pulse 1.8s ease-in-out infinite;
}}

@keyframes pn-pulse {{
    0%, 100% {{ opacity: 1; transform: scale(1); }}
    50% {{ opacity: 0.45; transform: scale(0.88); }}
}}
@media (prefers-reduced-motion: reduce) {{
    .pn-dot-live {{ animation: none; }}
}}

/* Banner Kuis Sedang Berjalan (Merah Makara Fasilkom) */
.pn-live-banner {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.75rem;
    padding: 0.85rem 1.05rem;
    margin-bottom: 0.75rem;
    background-color: var(--danger-bg);
    border: 1px solid var(--danger-border);
    border-left: 4px solid var(--fsk-red);
    border-radius: 8px;
}}
.pn-live-left {{
    display: flex;
    flex-direction: column;
    gap: 0.2rem;
}}
.pn-live-eyebrow {{
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    font-size: 0.72rem;
    font-weight: 700;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    color: var(--danger-fg);
}}
.pn-live-title {{
    font-size: 0.98rem;
    font-weight: 650;
    color: var(--ink-primary);
}}
.pn-live-meta {{
    font-size: 0.8rem;
    color: var(--ink-secondary);
}}
.pn-live-timer {{
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
    font-size: 0.9rem;
    font-weight: 600;
    color: var(--danger-fg);
    background: #FFFFFF;
    border: 1px solid var(--danger-border);
    border-radius: 6px;
    padding: 0.32rem 0.65rem;
    white-space: nowrap;
}}

/* Strip KPI Datar 4 Kolom */
.pn-kpi-strip {{
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    background-color: var(--bg-surface);
    border: 1px solid var(--border-hairline);
    border-radius: 10px;
    overflow: hidden;
    margin: 0.5rem 0 0.9rem 0;
}}
.pn-kpi-cell {{
    padding: 0.85rem 1.05rem;
    border-right: 1px solid var(--border-hairline);
}}
.pn-kpi-cell:last-child {{
    border-right: none;
}}
.pn-kpi-label {{
    font-size: 0.75rem;
    font-weight: 500;
    color: var(--ink-muted);
    margin-bottom: 0.25rem;
}}
.pn-kpi-val {{
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
    font-size: 1.45rem;
    font-weight: 600;
    line-height: 1.15;
    color: var(--fsk-blue);
}}
.pn-kpi-val-danger {{ color: var(--danger-fg); }}
.pn-kpi-val-ok {{ color: var(--ok-fg); }}

@media (max-width: 720px) {{
    .pn-kpi-strip {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
    .pn-kpi-cell:nth-child(2) {{ border-right: none; }}
    .pn-kpi-cell:nth-child(1), .pn-kpi-cell:nth-child(2) {{
        border-bottom: 1px solid var(--border-hairline);
    }}
}}

/* Header Seksi */
.pn-sec-head {{
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    margin: 0.7rem 0 0.45rem 0;
    padding-bottom: 0.3rem;
    border-bottom: 1px solid var(--border-hairline);
}}
.pn-sec-title {{
    font-size: 0.84rem;
    font-weight: 700;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    color: var(--fsk-blue);
}}
.pn-sec-count {{
    font-family: var(--font-mono);
    font-size: 0.76rem;
    color: var(--ink-muted);
}}

/* Baris Jadwal (Flat Surface + 3px Left Semantic Rail) */
.pn-row {{
    display: flex;
    flex-wrap: wrap;
    align-items: flex-start;
    justify-content: space-between;
    gap: 0.75rem;
    background-color: var(--bg-surface);
    border: 1px solid var(--border-hairline);
    border-left-width: 3px;
    border-radius: 8px;
    padding: 0.8rem 1rem;
    margin-bottom: 0.45rem;
    transition: border-color 120ms ease;
}}
.pn-row:hover {{
    border-color: var(--border-strong);
}}
.pn-row-danger {{ border-left-color: var(--danger-rail); }}
.pn-row-warn {{ border-left-color: var(--warn-rail); }}
.pn-row-info {{ border-left-color: var(--info-rail); }}
.pn-row-ok {{ border-left-color: var(--ok-rail); background-color: #FCFDFC; }}
.pn-row-neutral {{ border-left-color: var(--neutral-rail); }}

.pn-row-main {{
    flex: 1 1 320px;
    min-width: 0;
}}
.pn-row-top {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.45rem;
    margin-bottom: 0.3rem;
}}
.pn-row-title {{
    font-size: 0.94rem;
    font-weight: 600;
    color: var(--ink-primary);
    line-height: 1.35;
    word-break: break-word;
}}
.pn-row-title-done {{
    text-decoration: line-through;
    color: var(--ink-muted);
}}
.pn-badge {{
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    padding: 0.12rem 0.48rem;
    border-radius: 5px;
    font-size: 0.71rem;
    font-weight: 600;
    letter-spacing: 0.015em;
    border: 1px solid transparent;
    white-space: nowrap;
}}
.pn-badge-danger {{ color: var(--danger-fg); background: var(--danger-bg); border-color: var(--danger-border); }}
.pn-badge-warn {{ color: var(--warn-fg); background: var(--warn-bg); border-color: var(--warn-border); }}
.pn-badge-info {{ color: var(--info-fg); background: var(--info-bg); border-color: var(--info-border); }}
.pn-badge-ok {{ color: var(--ok-fg); background: var(--ok-bg); border-color: var(--ok-border); }}
.pn-badge-neutral {{ color: var(--neutral-fg); background: var(--neutral-bg); border-color: var(--neutral-border); }}

.pn-row-sub {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.45rem;
    font-size: 0.77rem;
    color: var(--ink-muted);
}}
.pn-course-tag {{
    color: var(--fsk-blue);
    background-color: var(--fsk-blue-soft);
    padding: 0.08rem 0.45rem;
    border-radius: 4px;
    font-weight: 600;
}}
.pn-row-next {{
    margin-top: 0.32rem;
    font-size: 0.75rem;
    color: var(--ink-muted);
}}

.pn-row-time {{
    text-align: right;
    flex: 0 0 auto;
}}
.pn-time-main {{
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
    font-size: 0.8rem;
    font-weight: 500;
    color: var(--ink-primary);
    line-height: 1.45;
}}
.pn-time-sub {{
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
    font-size: 0.75rem;
    color: var(--ink-muted);
    line-height: 1.4;
}}
.pn-countdown {{
    display: inline-block;
    margin-top: 0.25rem;
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
    font-size: 0.76rem;
    font-weight: 600;
}}
.pn-countdown-danger {{ color: var(--danger-fg); }}
.pn-countdown-warn {{ color: var(--warn-fg); }}
.pn-countdown-info {{ color: var(--info-fg); }}
.pn-countdown-ok {{ color: var(--ok-fg); }}
.pn-countdown-neutral {{ color: var(--ink-muted); }}

/* Empty State Bersih */
.pn-empty {{
    background-color: var(--bg-surface);
    border: 1px dashed var(--border-strong);
    border-radius: 8px;
    padding: 0.72rem 0.95rem;
    text-align: center;
    color: var(--ink-muted);
    font-size: 0.84rem;
}}

/* Rule Chip Baris Pengingat H-X */
.pn-rule-item {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    background: var(--bg-surface);
    border: 1px solid var(--border-hairline);
    border-radius: 7px;
    padding: 0.52rem 0.8rem;
    margin-bottom: 0.35rem;
}}
.pn-rule-label {{
    font-size: 0.875rem;
    font-weight: 600;
    color: var(--ink-primary);
}}
.pn-rule-min {{
    font-family: var(--font-mono);
    font-variant-numeric: tabular-nums;
    font-size: 0.76rem;
    color: var(--ink-muted);
}}

/* Log Notifikasi In-App */
.pn-log-item {{
    background: var(--bg-surface);
    border: 1px solid var(--border-hairline);
    border-left: 3px solid var(--border-strong);
    border-radius: 7px;
    padding: 0.7rem 0.9rem;
    margin-bottom: 0.45rem;
}}
.pn-log-unread {{
    border-left-color: var(--fsk-blue);
    background-color: #FCFDFF;
}}
.pn-log-head {{
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 0.5rem;
    margin-bottom: 0.2rem;
}}
.pn-log-title {{
    font-size: 0.87rem;
    font-weight: 600;
    color: var(--ink-primary);
}}
.pn-log-time {{
    font-family: var(--font-mono);
    font-size: 0.73rem;
    color: var(--ink-muted);
    white-space: nowrap;
}}
.pn-log-body {{
    font-size: 0.81rem;
    color: var(--ink-secondary);
    white-space: pre-line;
    line-height: 1.45;
    word-break: break-word;
}}

/* Panel Info & Status Notifikasi Background */
.pn-bg-strip {{
    background-color: var(--bg-surface);
    border: 1px solid var(--border-hairline);
    border-left: 3px solid var(--fsk-blue);
    border-radius: 8px;
    padding: 0.78rem 0.98rem;
    margin-bottom: 0.55rem;
}}
.pn-bg-strip-active {{
    border-left-color: var(--ok-rail);
    background-color: #FCFDFC;
}}
.pn-bg-head {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.45rem;
    margin-bottom: 0.25rem;
}}
.pn-bg-title {{
    font-size: 0.9rem;
    font-weight: 600;
    color: var(--ink-primary);
}}
.pn-bg-desc {{
    font-size: 0.8rem;
    color: var(--ink-secondary);
    line-height: 1.45;
    margin: 0;
}}
.pn-status-thumb {{
    width: 72px;
    height: 72px;
    border: none;
    border-radius: 0;
    background: transparent;
    object-fit: contain;
    object-position: center;
    flex-shrink: 0;
    box-shadow: none;
    transform: translateY(-3px);
}}
/* --- Responsif Layar HP (<= 640px) --- */
@media (max-width: 640px) {{
    .block-container {{
        padding-top: 3.15rem !important;
        padding-left: 0.85rem !important;
        padding-right: 0.85rem !important;
        padding-bottom: 2.5rem !important;
    }}

    .stTabs [data-baseweb="tab-list"] {{
        overflow-x: auto !important;
        overflow-y: hidden !important;
        flex-wrap: nowrap !important;
        scrollbar-width: none !important;
        -webkit-overflow-scrolling: touch !important;
        width: 100% !important;
        gap: 0.25rem !important;
        padding: 0.25rem !important;
    }}
    .stTabs [data-baseweb="tab-list"]::-webkit-scrollbar {{
        display: none;
    }}
    .stTabs button[data-baseweb="tab"] {{
        white-space: nowrap !important;
        flex-shrink: 0 !important;
        padding: 0 0.85rem !important;
        font-size: 0.83rem !important;
        height: 2.3rem !important;
    }}

    .stTextInput input,
    .stNumberInput input,
    .stDateInput input,
    .stTimeInput input {{
        font-size: 16px !important;
    }}

    .stButton > button,
    .stFormSubmitButton > button,
    .stDownloadButton > button {{
        min-height: 42px !important;
        font-size: 0.86rem !important;
    }}

    [data-testid="stForm"] {{
        padding: 1rem 0.9rem !important;
    }}

    .pn-brand-title {{
        font-size: 1.15rem;
    }}
    .pn-makara-wrap {{
        width: 48px;
        height: 48px;
    }}
    .pn-makara-img {{
        width: 48px;
        height: 48px;
    }}

    .pn-live-banner {{
        padding: 0.78rem 0.88rem;
    }}
    .pn-live-timer {{
        width: 100%;
        text-align: center;
    }}

    .pn-kpi-cell {{
        padding: 0.7rem 0.8rem;
    }}
    .pn-kpi-val {{
        font-size: 1.28rem;
    }}

    .pn-row {{
        padding: 0.75rem 0.85rem;
        gap: 0.55rem;
    }}
    .pn-row-main {{
        flex: 1 1 100%;
    }}
    .pn-row-time {{
        text-align: left;
        width: 100%;
        padding-top: 0.48rem;
        border-top: 1px solid var(--border-hairline);
        display: flex;
        flex-wrap: wrap;
        align-items: baseline;
        justify-content: space-between;
        gap: 0.35rem;
    }}
    .pn-countdown {{
        margin-top: 0;
    }}

    .pn-rule-item {{
        flex-wrap: wrap;
        gap: 0.25rem;
        padding: 0.55rem 0.75rem;
    }}
    .pn-log-head {{
        flex-wrap: wrap;
    }}
}}
</style>
"""


def render_auth_header_html() -> str:
    """Header halaman autentikasi dengan Makara Fasilkom UI & pita biru-merah."""
    emblem = _render_emblem_makara_html()
    return _rapikan_html(f"""
<div class="pn-auth-header">
    <div class="pn-fsk-ribbon"></div>
    <div class="pn-brand-row">
        {emblem}
        <div>
            <div class="pn-eyebrow">Fakultas Ilmu Komputer · UI</div>
            <div class="pn-brand-title">Panda Ngantuk</div>
        </div>
    </div>
    <p class="pn-auth-sub">
        Pemantau tenggat tugas, kuis sedang berjalan, dan pengingat otomatis
        SCELE Fasilkom UI.
    </p>
</div>
""")


def render_topbar_html(
    npm: str,
    prodi: str,
    worker_aktif: bool = False,
    mode_server: bool = False,
    terakhir_sync_teks: Optional[str] = None,
    backend_db: Optional[str] = None,
) -> str:
    """Header putih resmi Fasilkom UI dengan Makara, garis vertikal biru-merah, & chip status."""
    emblem = _render_emblem_makara_html()
    prodi_label = {
        "IK": "Ilmu Komputer (IK)",
        "SI": "Sistem Informasi (SI)",
        "AI": "Kecerdasan Artifisial (AI)",
    }.get(prodi, prodi)
    sync_chip = (
        f'<span class="pn-chip pn-chip-mono">Sync: {_e(terakhir_sync_teks, 60)}</span>'
        if terakhir_sync_teks
        else '<span class="pn-chip">Belum sync SCELE</span>'
    )

    return _rapikan_html(f"""
<div class="pn-topbar">
    <div class="pn-brand-row">
        {emblem}
        <div>
            <div class="pn-eyebrow">Fakultas Ilmu Komputer · UI</div>
            <div class="pn-brand-title">Panda Ngantuk</div>
        </div>
    </div>
    <div class="pn-meta-strip">
        <span class="pn-chip pn-chip-mono">{_e(npm, 20)}</span>
        <span class="pn-chip pn-chip-prodi">{_e(prodi_label, 40)}</span>
        {sync_chip}
    </div>
</div>
""")


def render_live_quiz_banner_html(kuis: JadwalItem, sekarang: datetime) -> str:
    """Banner tegas untuk Kuis Sedang Berjalan (seluruh string dinamis di-escape)."""
    jam_mulai = format_jam_wib(kuis.waktu_mulai) if kuis.waktu_mulai else "-"
    jam_tutup = format_jam_wib(kuis.waktu_selesai)
    sisa = format_sisa_waktu(kuis.sisa_timedelta(sekarang))
    label_mk = label_matkul_dari_kategori(kuis.kategori)

    return _rapikan_html(f"""
<div class="pn-live-banner" role="alert">
    <div class="pn-live-left">
        <span class="pn-live-eyebrow">
            <span class="pn-dot pn-dot-live"></span>Kuis Sedang Berjalan
        </span>
        <span class="pn-live-title">{_e(kuis.nama, 200)}</span>
        <span class="pn-live-meta">{_e(label_mk, 120)} · {_e(jam_mulai, 20)} s.d. {_e(jam_tutup, 20)}</span>
    </div>
    <div class="pn-live-timer">Sisa {_e(sisa, 60)}</div>
</div>
""")


def render_kpi_strip_html(
    kuis_live: int,
    mendesak: int,
    total_aktif: int,
    selesai: int,
) -> str:
    """Strip 4 metrik datar tanpa kartu bertumpuk."""
    cls_live = "pn-kpi-val-danger" if kuis_live > 0 else ""
    cls_mendesak = "pn-kpi-val-danger" if mendesak > 0 else ""
    cls_selesai = "pn-kpi-val-ok" if selesai > 0 else ""

    return _rapikan_html(f"""
<div class="pn-kpi-strip">
    <div class="pn-kpi-cell">
        <div class="pn-kpi-label">Kuis Sedang Berjalan</div>
        <div class="pn-kpi-val {cls_live}">{int(kuis_live)}</div>
    </div>
    <div class="pn-kpi-cell">
        <div class="pn-kpi-label">Mendesak (&lt; 24 Jam)</div>
        <div class="pn-kpi-val {cls_mendesak}">{int(mendesak)}</div>
    </div>
    <div class="pn-kpi-cell">
        <div class="pn-kpi-label">Total Jadwal Aktif</div>
        <div class="pn-kpi-val">{int(total_aktif)}</div>
    </div>
    <div class="pn-kpi-cell">
        <div class="pn-kpi-label">Sudah Selesai</div>
        <div class="pn-kpi-val {cls_selesai}">{int(selesai)}</div>
    </div>
</div>
""")


def render_section_header_html(judul: str, jumlah: int) -> str:
    """Header tipis pemisah bagian Kuis / Tugas."""
    return _rapikan_html(f"""
<div class="pn-sec-head">
    <span class="pn-sec-title">{_e(judul, 60)}</span>
    <span class="pn-sec-count">{int(jumlah)} item</span>
</div>
""")


def render_empty_state_html(pesan: str) -> str:
    """Kotak kondisi kosong yang tenang dan jelas."""
    return _rapikan_html(f'<div class="pn-empty">{_e(pesan, 200)}</div>')


def render_schedule_row_html(
    item: JadwalItem,
    sekarang: datetime,
    notif_berikutnya: Optional[tuple[datetime, str]] = None,
) -> str:
    """
    Merender 1 baris Tugas/Kuis yang cepat dipindai dengan rel status kiri 3px.
    Seluruh teks dinamis dijamin aman dari XSS via `_e()` dan bebas code-block
    CommonMark via `_rapikan_html()`.
    """
    urgensi = item.tingkat_urgensi(sekarang)
    sisa = item.sisa_timedelta(sekarang)
    sisa_teks = format_sisa_waktu(sisa)
    img_uri = _pilih_gambar_urgensi(urgensi, sisa.total_seconds())
    img_html = (
        f'<img src="{img_uri}" alt="{_e(urgensi, 40)}" class="pn-status-thumb" />'
        if img_uri
        else ""
    )

    peta_gaya = {
        "Mendatang": ("neutral", "Panda Pantau Dulu 👀"),
        "Dalam 7 hari": ("info", "Bangun Dulu, Bestie 🐼"),
        "Dalam 3 hari": ("warn", "Gas Sebelum Begadang ⚡"),
        "Mendesak": ("danger", "Snooze Terakhir!"),
        "Sedang Berjalan": ("danger", "Kuisnya Live, Gas Masuk! 🎯"),
        "Selesai": ("ok", "Beres, Boleh Rebahan 😎"),
        "Berakhir": ("neutral", "Waktunya Udah Lewat 💤"),
    }

    nada, label_badge = peta_gaya.get(urgensi, ("neutral", urgensi.upper()))

    dot_live = '<span class="pn-dot pn-dot-live"></span>' if urgensi == "Sedang Berjalan" else ""
    cls_title = "pn-row-title pn-row-title-done" if item.selesai else "pn-row-title"

    sumber_label = {
        "scele": "SCELE",
        "manual": "Manual",
        "ics_upload": "Impor .ics",
    }.get(item.sumber, item.sumber)

    if item.jenis == "Kuis" and item.waktu_mulai is not None:
        waktu_html = (
            f'<div class="pn-time-sub">Mulai: {_e(format_waktu_wib(item.waktu_mulai), 50)}</div>'
            f'<div class="pn-time-main">Tutup: {_e(format_waktu_wib(item.waktu_selesai), 50)}</div>'
        )
    else:
        prefix = "Tutup" if item.jenis == "Kuis" else "Tenggat"
        waktu_html = (
            f'<div class="pn-time-main">{prefix}: {_e(format_waktu_wib(item.waktu_selesai), 50)}</div>'
        )

    if item.selesai:
        countdown_teks = "Selesai"
    elif urgensi == "Berakhir":
        countdown_teks = "Sudah berakhir"
    else:
        countdown_teks = f"Sisa {sisa_teks}"

    notif_html = ""
    if notif_berikutnya is not None and not item.selesai:
        t_notif, ket_notif = notif_berikutnya
        notif_html = (
            f'<div class="pn-row-next">Pengingat berikutnya: '
            f'{_e(format_waktu_wib(t_notif), 50)} ({_e(ket_notif, 60)})</div>'
        )

    label_matkul = label_matkul_dari_kategori(item.kategori)
    kode_asli_html = (
        f'<span>·</span><span>{_e(item.kategori, 80)}</span>'
        if label_matkul != item.kategori.strip()
        else ""
    )

    return _rapikan_html(f"""
<div class="pn-row pn-row-{nada}">
    <div class="pn-row-main">
        <div class="pn-row-top">
            {img_html}
            <span class="{cls_title}">{_e(item.nama, 200)}</span>
            <span class="pn-badge pn-badge-{nada}">{dot_live}{_e(label_badge, 30)}</span>
        </div>
        <div class="pn-row-sub">
            <span class="pn-course-tag">{_e(label_matkul, 120)}</span>
            {kode_asli_html}
            <span>·</span>
            <span>{_e(item.jenis, 20)}</span>
            <span>·</span>
            <span>{_e(sumber_label, 20)}</span>
        </div>
        {notif_html}
    </div>
    <div class="pn-row-time">
        <div class="pn-time-group">{waktu_html}</div>
        <span class="pn-countdown pn-countdown-{nada}">{_e(countdown_teks, 60)}</span>
    </div>
</div>
""")


def render_rule_row_html(label: str, menit: int) -> str:
    """Baris daftar titik pengingat H-X yang rapi dengan angka tabular."""
    return _rapikan_html(f"""
<div class="pn-rule-item">
    <span class="pn-rule-label">{_e(label, 50)}</span>
    <span class="pn-rule-min">{int(menit)} menit sebelum tenggat</span>
</div>
""")


def render_notification_log_html(
    judul: str,
    pesan: str,
    waktu_str: str,
    tipe: str,
    dibaca: bool,
) -> str:
    """Baris riwayat notifikasi in-app yang bersih dan tahan XSS."""
    cls = "pn-log-item" if dibaca else "pn-log-item pn-log-unread"
    badge_baru = '<span class="pn-badge pn-badge-info" style="margin-right:0.35rem;">BARU</span>' if not dibaca else ""

    return _rapikan_html(f"""
<div class="{cls}">
    <div class="pn-log-head">
        <span class="pn-log-title">{badge_baru}{_e(judul, 200)}</span>
        <span class="pn-log-time">{_e(waktu_str, 50)}</span>
    </div>
    <div class="pn-log-body">{_e(pesan, 500)}</div>
</div>
""")


def render_background_strip_html(
    proses_aktif: bool,
    pid: Optional[int],
    autostart_terpasang: bool,
    didukung: bool,
) -> str:
    """Panel status notifikasi background tanpa membuka website."""
    if not didukung:
        return _rapikan_html("""
<div class="pn-bg-strip">
    <div class="pn-bg-head">
        <span class="pn-bg-title">Notifikasi Tanpa Buka Website</span>
        <span class="pn-badge pn-badge-info">Mode Server / Non-Windows</span>
    </div>
    <p class="pn-bg-desc">
        Agar notifikasi deadline dan kuis sedang berjalan tetap masuk ke HP/laptop walaupun
        website ditutup, hubungkan <strong>Discord Webhook pribadi</strong> di tab <strong>Notifikasi</strong>.
    </p>
</div>
""")

    if proses_aktif:
        cls = "pn-bg-strip pn-bg-strip-active"
        badge_proses = f'<span class="pn-badge pn-badge-ok"><span class="pn-dot pn-dot-ok"></span>Aktif di Background (PID {int(pid)})</span>'
        desc = (
            "Layanan notifikasi latar belakang sedang berjalan. Kamu boleh menutup browser—"
            "pengingat deadline &amp; kuis sedang berjalan tetap muncul otomatis di laptop."
        )
    else:
        cls = "pn-bg-strip"
        badge_proses = '<span class="pn-badge pn-badge-neutral"><span class="pn-dot pn-dot-muted"></span>Belum Aktif</span>'
        desc = (
            "Program ini bisa berjalan diam-diam di latar belakang khusus untuk mengirim notifikasi "
            "ke laptop <strong>tanpa perlu membuka website sama sekali</strong>."
        )

    badge_auto = (
        '<span class="pn-badge pn-badge-ok">Autostart Windows: Aktif</span>'
        if autostart_terpasang
        else '<span class="pn-badge pn-badge-neutral">Autostart Windows: Nonaktif</span>'
    )

    return _rapikan_html(f"""
<div class="{cls}">
    <div class="pn-bg-head">
        <span class="pn-bg-title">Notifikasi Background (Tanpa Buka Website)</span>
        <div style="display:flex;flex-wrap:wrap;gap:0.35rem;">{badge_proses}{badge_auto}</div>
    </div>
    <p class="pn-bg-desc">{desc}</p>
</div>
""")
