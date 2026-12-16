# AutoDubVN — App desktop

App mở trong **cửa sổ riêng** (WebView2 có sẵn trên Windows 10/11), không phải tab trình duyệt.
Giao diện nằm ở `ui/`, máy chủ nội bộ `autodub/server` chỉ nghe trên `127.0.0.1`.

## Mở app

| Cách | Khi nào dùng |
|---|---|
| Nhấp đúp **`AutoDubVN.exe`** ở thư mục gốc | Hằng ngày. Không hiện cửa sổ đen; nhật ký ghi ở `logs/app.log`. |
| Nhấp đúp **`run_gui.bat`** | Lần đầu, hoặc khi cần xem log trực tiếp trên console. |

Lỗi khởi động (thiếu ffmpeg, thiếu thư viện, thiếu WebView2…) hiện thành hộp thoại kèm cách sửa.
Lần đầu chạy, `config.yaml` được tạo tự động từ `config.example.yaml`.

## Build `AutoDubVN.exe`

```bat
gui\build_exe.bat
```

Script tự cài PyInstaller vào `venv`, build `gui/AutoDubVN.spec` rồi chép **`AutoDubVN.exe`** (~7 MB) ra
thư mục gốc. File `.exe` chỉ là **trình khởi động**: nó tìm thư mục dự án (nơi có `main.py`) và mở
`gui/app.py` bằng `venv\Scripts\pythonw.exe`. Thư viện AI/model không bị nhồi vào `.exe`, nên sửa mã
nguồn xong không cần build lại. Muốn tạo shortcut: chuột phải `AutoDubVN.exe` → *Send to* → *Desktop*.

## Cấu trúc

```
gui/
├─ app.py            ← cửa sổ pywebview + cầu nối Python↔JS (hộp thoại file, điều khiển cửa sổ)
├─ launcher.py       ← mã nguồn của AutoDubVN.exe
├─ AutoDubVN.spec    ← cấu hình PyInstaller
├─ build_exe.bat     ← build + chép exe ra thư mục gốc
├─ icon.ico
└─ requirements-gui.txt
ui/                  ← giao diện (index.html, style.css, js/*)
```
