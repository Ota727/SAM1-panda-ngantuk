"""
Peluncur background notifier tanpa jendela terminal (khusus Windows `pythonw.exe`).

Klik dua kali berkas ini (atau jalankan `scripts/pasang_background_windows.ps1`)
agar Panda Ngantuk terus mengecek SCELE & mengirim notifikasi Windows Toast
di latar belakang walaupun browser dan VS Code ditutup.
"""

import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
os.chdir(BASE_DIR)
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from worker import main

if __name__ == "__main__":
    main()
