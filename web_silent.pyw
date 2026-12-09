"""
Peluncur server website Streamlit di latar belakang tanpa jendela terminal (Windows).

Menjalankan `app.py` secara headless pada port 8501 dan bind 0.0.0.0 sehingga
website selalu siap dibuka di laptop (http://localhost:8501) maupun dari HP
pada jaringan Wi-Fi yang sama (http://<IP-Laptop>:8501), tanpa perlu membuka VS Code.
"""

import os
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)


def _cari_python_exe() -> str:
    """Memakai python.exe (bukan pythonw.exe) dengan flag CREATE_NO_WINDOW untuk Streamlit."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        kandidat = exe.with_name("python.exe")
        if kandidat.is_file():
            return str(kandidat)
    return str(exe)


def main() -> None:
    os.chdir(BASE_DIR)
    log_path = LOG_DIR / "web.log"
    pid_path = LOG_DIR / "web.pid"

    cmd = [
        _cari_python_exe(),
        "-m",
        "streamlit",
        "run",
        str(BASE_DIR / "app.py"),
        "--server.headless",
        "true",
        "--server.address",
        "0.0.0.0",
        "--server.port",
        "8501",
    ]

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with open(log_path, "a", encoding="utf-8") as log_file:
        proc = subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR),
            stdout=log_file,
            stderr=log_file,
            creationflags=creationflags,
        )
        pid_path.write_text(str(proc.pid), encoding="utf-8")


if __name__ == "__main__":
    main()
