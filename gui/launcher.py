"""AutoDubVN.exe - trình khởi động gọn nhẹ cho app desktop.

File .exe này KHÔNG chứa thư viện AI. Nó chỉ tìm thư mục dự án (nơi có
``main.py`` và ``gui/app.py``), rồi mở app bằng Python trong ``venv`` của dự án
mà không hiện cửa sổ console. Nhờ vậy .exe chỉ vài MB, build trong vài chục
giây và luôn chạy đúng mã nguồn mới nhất của dự án.

Đặt ``AutoDubVN.exe`` ở thư mục gốc AutoDubVN (build_exe.bat tự chép ra đó)
hoặc trong ``dist/`` / ``gui/`` bên trong dự án.
"""
from __future__ import annotations

import os
import subprocess
import sys

TITLE = "AutoDubVN"


def _message(text: str, error: bool = True) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10 if error else 0x40)
    except Exception:
        print(text)


def _here() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def find_project_root(start: str) -> str | None:
    """Nearest folder at or above ``start`` that contains the app sources."""
    folder = os.path.abspath(start)
    for _ in range(4):
        if (os.path.isfile(os.path.join(folder, "main.py"))
                and os.path.isfile(os.path.join(folder, "gui", "app.py"))):
            return folder
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return None


def find_python(root: str) -> str | None:
    scripts = os.path.join(root, "venv", "Scripts")
    for name in ("pythonw.exe", "python.exe"):
        path = os.path.join(scripts, name)
        if os.path.isfile(path):
            return path
    return None


def main() -> int:
    root = find_project_root(_here())
    if not root:
        _message("Không tìm thấy mã nguồn AutoDubVN cạnh file .exe.\n\n"
                 "Hãy đặt AutoDubVN.exe trong thư mục AutoDubVN (cùng chỗ với main.py).")
        return 1
    python = find_python(root)
    if not python:
        _message("Chưa cài đặt môi trường chạy (thư mục venv).\n\n"
                 f"Hãy chạy install.bat trong:\n{root}")
        return 1
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen([python, os.path.join(root, "gui", "app.py")], cwd=root, env=env,
                         creationflags=flags, close_fds=True)
    except OSError as exc:
        _message(f"Không mở được AutoDubVN:\n{exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
