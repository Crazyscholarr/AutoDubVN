# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec: AutoDubVN.exe là TRÌNH KHỞI ĐỘNG một file, không console.
# Nó mở gui/app.py bằng venv của dự án (xem gui/launcher.py), nên .exe nhỏ và
# luôn chạy đúng mã nguồn hiện tại. Build: gui\build_exe.bat
import os

GUI_DIR = os.path.abspath(SPECPATH)
ICON = os.path.join(GUI_DIR, 'icon.ico')

a = Analysis(
    [os.path.join(GUI_DIR, 'launcher.py')],
    pathex=[], binaries=[], datas=[], hiddenimports=[],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    # Launcher chỉ dùng thư viện chuẩn; chặn mọi gói nặng lọt vào.
    excludes=['tkinter', 'numpy', 'torch', 'yaml', 'webview', 'autodub', 'pacing',
              'unittest', 'pydoc', 'email', 'http', 'xml'],
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name='AutoDubVN',
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
    runtime_tmpdir=None, console=False, disable_windowed_traceback=False,
    icon=ICON if os.path.exists(ICON) else None,
)
