# AutoDubVN `v3.2.4`

> Ứng dụng desktop chạy cục bộ trên Windows để **lồng tiếng Việt chuẩn khớp hình**, **dựng video kể chuyện 1 chạm**, **khai thác kho ý tưởng bằng AI** và **xử lý video/phụ đề nhẹ máy**.
>
> *Local Windows desktop studio for accurate Vietnamese video dubbing, 1-click narrated story videos, API-first content ideation, and lightweight CPU video/subtitle tools.*

[Tiếng Việt](#tieng-viet) · [English](#english) · [Cài đặt nhanh](#cai-dat) · [Cấu hình API](#cau-hinh) · [Tài liệu chi tiết](docs/SEMANTIC_PIPELINE.md)

---

<a id="tieng-viet"></a>
## 1. Tổng quan 4 chế độ chính

| Chế độ | Tính năng nổi bật |
| --- | --- |
| **Lồng tiếng video** *(GUI & CLI)* | Hàng đợi nhiều video (file cục bộ hoặc link Bilibili / YouTube / Douyin / TikTok…), nhận dạng thoại **Qwen3-ASR 1.7B + ForcedAligner 0.6B + lọc nhạc AST + đối chiếu chữ cứng RapidOCR** (hoặc **Máy nhẹ · Chỉ CPU** với `faster-whisper`), dịch ngữ cảnh theo câu + glossary qua **API ưu tiên có tự động chuyển dự phòng**, tạo giọng song song trong lúc dịch (**CapCut TTS / Edge TTS / VieNeu**), tách nhạc nền **Demucs**, gắn phụ đề bám nhịp hơi thật, mastering chuẩn **-16 LUFS** không lệch clock, kiểm tra khớp hình & nghiệm thu tự động, render **GPU NVENC / x264 / MP4Box**. |
| **Video kể chuyện** | Nhập kịch bản hoặc viết bằng AI, đề xuất & nghe thử giọng trực tiếp (22 giọng CapCut + 6 giọng Edge), 12 bản nhạc nền CC0 sẵn có kèm tự hạ nền (auto-ducking), dựng slideshow hiệu ứng Ken Burns + hardsub hoặc ghép clip nguồn, tạo prompt ảnh qua API, xuất 1 chạm kèm **thumbnail 16:9 cục bộ (PIL) + mô tả YouTube sinh bằng API**. Hỗ trợ tab đăng nhập tài khoản **Google Flow** riêng (`browser_profile_flow`). |
| **Kho ý tưởng** | Tìm nguồn truyện thật từ web (có bộ lọc trang bắt đăng nhập Zhihu), lưu kho SQLite phản hồi tức thì, phân tích **hook · plot twist · 8 tiêu đề** ưu tiên hoàn toàn qua **API (`auto`)** kèm phương án offline dự phòng, xuất/nhập **Excel & JSON**, chuyển thẳng sang chế độ Kể chuyện với khóa chống trùng. |
| **Công cụ Video & Phụ đề** | 4 thẻ chạy nhẹ hoàn toàn trên CPU: **Tải video/MP3** (`yt-dlp`), **Cắt video 4 chế độ** (chia đoạn, cắt khoảng không nén lại, tách cảnh tự động, bỏ khoảng lặng bằng PyAV+NumPy), **Nối · Nén · Tách âm · Tắt tiếng**, và **Phụ đề** (`SRT / VTT / ASS / TXT`, dọn thẻ rác, dịch mốc thời gian, **tự đồng bộ phụ đề theo giọng bằng FFT**). |

---

## 2. Có gì mới

### v3.2.x (`v3.2.4` — hiện tại)
- **Dịch & phân tích ưu tiên API, tự chuyển dự phòng thông minh:** kiểm tra sức khỏe API chính, tự đổi sang nhà cung cấp dự phòng khỏe mạnh (hỗ trợ vòng dự phòng thứ 3 và lượt vét câu sót), ưu tiên `NVIDIA NIM (qwen/qwen4-35b-a3b)`, `Custom / Local API`, `OpenRouter`, `Intern Discovery`, `Gemini API` — không tự mở trình duyệt web làm gián đoạn.
- **Tăng tốc dựng giọng & xuất phim dài:**
  - `TTSPrefetcher` tổng hợp sẵn clip giọng trong lúc đang dịch.
  - Mastering chuyển sang `volume + alimiter(latency=1)` bảo toàn từng mẫu (0-sample drift), khắc phục lỗi treo/lệch khi xuất phim dài 35+ phút và rút thời gian chuẩn hóa từ ~195 s xuống ~2 s.
  - Cơ chế dự phòng tắt tiếng an toàn (muted fallback) cho tỷ lệ rất nhỏ (≤ 1%) cụm thoại không thể đọc kịp khung hình, giữ nguyên phụ đề không bị lỗi pipeline.
  - Nghiệm thu `verify_measured_pacing.py` hỗ trợ cả **clip ngắn (< 15 cụm thoại, kiểm 100% cụm)** lẫn phim dài (≥ 15 mẫu ngẫu nhiên bổ sung) và báo lỗi tiếng Việt rõ ràng khi chưa đạt.
- **Kho ý tưởng API-first:** mặc định `provider: auto`, nạp danh sách không chặn giao diện (~16 ms), bộ lọc chặn lưu nhầm trang yêu cầu đăng nhập Zhihu, tự động gom đếm thành công cho mọi API provider.
- **Gọn nhẹ YouTube Pack & tách riêng Google Flow:** bỏ hoàn toàn mã/nút đăng nhập ChatGPT web; thumbnail 16:9 tạo cục bộ từ khung hình video + chữ PIL và mô tả YouTube gọi trực tiếp qua API. Tài khoản **Google Flow** có thẻ quản lý riêng trong **Cài đặt → Flow** (`browser_profile_flow`, `login_flow.bat`).
- **Cập nhật Edge TTS:** yêu cầu `edge-tts>=7.4.2` để tương thích giao thức Microsoft mới (khắc phục lỗi HTTP 403 trên bản `7.2.8`).

### v3.1 & v3.0
- **Chế độ 1 chạm cho máy yếu (`Cài đặt → Máy & Xuất`):** chuyển nhanh giữa **💻 Máy nhẹ · Chỉ CPU** (`faster-whisper small int8`, tắt OCR, `x264 superfast`) và **🚀 Máy mạnh · GPU NVIDIA**.
- **Tối ưu CPU bằng PyAV + NumPy (`autodub/audio_fast.py`):** đo độ dài clip nhanh hơn ~9,9× và cắt khoảng lặng nhanh hơn ~2,8× so với gọi tiến trình con `ffprobe`/`ffmpeg`.
- **Phụ đề bám nhịp hơi thật (`acoustic_subtitles`):** phân tích chính clip TTS cuối để đặt ranh giới câu khớp chỗ ngắt hơi thật thay vì chia đều theo số ký tự.
- **Khởi chạy gọn gàng:** hỗ trợ `AutoDubVN.exe` (không hiện cửa sổ console đen, build bằng `gui\build_exe.bat`), chạy cả hàng đợi tuần tự và quét/dọn cache nhanh hơn ~75×.

---

## 3. Luồng xử lý lồng tiếng

```text
File / URL ─► Tải & đo đồng hồ hình/tiếng ─► Tách audio + ASR (Qwen3-ASR / Whisper) + OCR (tùy chọn)
           ─► Dịch theo câu (ngữ cảnh + glossary + cache + tự cứu API dự phòng)
           ─► Tổng hợp giọng TTS song song + cắt lặng + cân nhịp + khóa khớp AV
           ─► Tách nhạc nền Demucs + Mastering (-16 LUFS, auto-ducking)
           ─► Gắn phụ đề bám giọng thật + Render (NVENC / x264 / MP4Box)
           ─► Kiểm tra khớp hình + Nghiệm thu waveform + Xuất video & .vi.srt
```

---

<a id="cai-dat"></a>
## 4. Yêu cầu hệ thống & Cài đặt (Windows)

- **Hệ điều hành:** Windows 10 / 11 (64-bit).
- **Python:** 64-bit Python **3.10 / 3.11** (khuyến nghị `3.11.9`).
- **FFmpeg & FFprobe:** đặt trên `PATH` hoặc khai báo `ffmpeg_dir` trong `config.yaml` (nên dùng bản static tại [gyan.dev/ffmpeg/builds](https://www.gyan.dev/ffmpeg/builds/)).
- **Phần cứng:**
  - *Chế độ GPU (khuyến nghị cho Qwen3-ASR 1.7B + Demucs + NVENC):* GPU NVIDIA RTX 8–12 GB VRAM kèm PyTorch CUDA.
  - *Chế độ CPU (máy văn phòng):* chạy mượt với hồ sơ **Máy nhẹ · Chỉ CPU** (`faster-whisper small int8`, Công cụ Video & Phụ đề, Video kể chuyện).
- **Tùy chọn:** Node.js (chỉ cần khi chạy bộ test giao diện `tests/test_*.cjs`), `tools/capcut-tts-api` cho CapCut TTS, `vieneu` cho VieNeu TTS.

### Cài đặt nhanh bằng PowerShell

```powershell
$env:PYTHONUTF8 = '1'
if (-not (Test-Path -LiteralPath '.\venv\Scripts\python.exe')) { python -m venv venv }
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe -m pip install -r gui\requirements-gui.txt
if (-not (Test-Path -LiteralPath 'config.yaml')) { Copy-Item -LiteralPath config.example.yaml -Destination config.yaml }
ffmpeg -version
ffprobe -version
```

Hoặc chạy `install.bat` để cài trọn bộ môi trường kèm kiểm tra CUDA/dependency, và dùng `tai_model.bat` khi muốn tải trước model về máy.

### Khởi chạy

- **Giao diện Desktop (khuyến nghị):**
  - Nhấp đúp `AutoDubVN.exe` (tạo bằng `gui\build_exe.bat`, xem [gui/README_GUI.md](gui/README_GUI.md)) hoặc `run_gui.bat`.
  - Hoặc chạy trực tiếp từ PowerShell:
    ```powershell
    $env:PYTHONUTF8 = '1'
    .\venv\Scripts\python.exe gui\app.py
    ```
- **Dòng lệnh CLI (lồng tiếng 1 file/URL):**
  ```powershell
  $env:PYTHONUTF8 = '1'
  .\venv\Scripts\python.exe main.py 'D:\Media\video_goc.mp4'
  ```
- **Kho ý tưởng qua CLI:**
  ```powershell
  $env:PYTHONUTF8 = '1'
  .\venv\Scripts\python.exe scripts\content_pipeline.py --help
  ```

---

<a id="cau-hinh"></a>
## 5. Cấu hình & Nhà cung cấp AI

Sao chép [config.example.yaml](config.example.yaml) thành `config.yaml` (hoặc chỉnh trực tiếp trong **⚙ Cài đặt** trên giao diện). **Không commit `config.yaml`, `.env` hay thư mục profile trình duyệt lên Git.**

### Các nhà cung cấp API chính (`autodub/providers.py`)

| Provider | Model mặc định | Ghi chú |
| --- | --- | --- |
| `nvidia` | `qwen/qwen4-35b-a3b` | NVIDIA NIM (`integrate.api.nvidia.com/v1`), nhanh & tự nhiên cho dịch phim và Kho ý tưởng |
| `custom_api` | `gaip/gemini-4-carbon` | Tương thích chuẩn OpenAI cục bộ / proxy riêng (`http://localhost:20127/v1`) |
| `openrouter` | `google/gemma-4-31b-it:free` | Hỗ trợ danh sách model miễn phí (Gemma 4, GLM 5.3, Nemotron 3 Ultra, Muse Ember…) |
| `intern` | `deepseek-v4-pro-0813` | Intern Discovery (`discovery-api.intern-ai.org.cn/v1`, 11 model chọn sẵn) |
| `gemini` | `gemini-3.1-flash` | Google Gemini API trực tiếp |
| `xkiro` / `tokenrouter` / `inferx` / `zenmux` / `tokenharbor` | Xem trong Cài đặt | Các nguồn OpenAI-compatible mở rộng, tự động dùng làm dự phòng nếu có key |

### Một số thiết lập YAML quan trọng

| Khóa YAML | Mục đích | Giá trị tiêu biểu |
| --- | --- | --- |
| `ffmpeg_dir` | Thư mục chứa `ffmpeg.exe`/`ffprobe.exe` (dùng nháy đơn) | `'C:\Tools\ffmpeg\bin'` |
| `asr.backend`, `dialogue_model`, `device` | Động cơ nhận dạng thoại | `dialogue`, `qwen3`, `auto` |
| `translation.provider`, `api_fallback_on_error` | Nguồn dịch & tự chuyển dự phòng API | `custom_api` / `nvidia`, `true` |
| `translation.semantic_translation`, `acoustic_subtitles` | Dịch theo câu + gắn phụ đề bám giọng thật | `true`, `true` |
| `content_pipeline.provider` | Bộ phân tích Kho ý tưởng (`auto` ưu tiên API) | `auto` |
| `tts.engine`, `capcut_voice`, `narrator_voice` | Giọng đọc (`capcut` / `edge` / `vieneu`) | `capcut`, `BV421_vivn_streaming`, `vi-VN-NamMinhNeural` |
| `tts.max_speed`, `sync_mode`, `lock_av` | Giới hạn tăng tốc & khóa khớp hình | `1.35`, `strict`, `true` |
| `video.hardsub_vietnamese`, `use_gpu`, `keep_original_db` | Ghi cứng sub, NVENC, mức giữ âm nền | `true`, `true`, `-30` |

---

## 6. Cấu trúc dự án & Tệp đầu ra

```text
AutoDubVN/
├── main.py                     # Entry point CLI lồng tiếng
├── gui/                        # Trình khởi chạy pywebview desktop + build AutoDubVN.exe
├── autodub/                    # Lõi Python: asr/, translate/, tts/, video/, server/, content_pipeline/, story_images/, youtube_pack/, flow_web.py
├── pacing/                     # Bộ hoạch định & kiểm chuẩn nhịp đọc đo thực tế
├── ui/                         # Giao diện web cục bộ (index.html, style.css, js/*.js)
├── scripts/                    # Công cụ dòng lệnh (verify_measured_pacing.py, benchmark_asr.py, content_pipeline.py)
├── assets/                     # Tài nguyên nhạc nền CC0 mặc định
├── docs/                       # Tài liệu chuyên sâu: SEMANTIC_PIPELINE.md, CONTENT_PIPELINE.md
└── config.example.yaml         # Mẫu cấu hình chuẩn
```

Mỗi video xử lý trong GUI/CLI xuất gọn trong `output/<tên_video>/`:

```text
<stem>.src.srt                  # Phụ đề gốc sau ASR/OCR
<stem>.vi.srt                   # Phụ đề Việt (bám nhịp giọng đọc thật)
<stem>.vietsub_dub.mp4          # Video lồng tiếng hoàn chỉnh
<stem>.kiem_tra_khop.json       # Báo cáo tự kiểm tra khớp hình/tiếng
acceptance_report.json / .md    # Báo cáo nghiệm thu waveform & loudness (khi bật nghiệm thu)
thumbnail.jpg                   # Thumbnail 16:9 tự tạo (khi bật)
<stem>.quy_trinh.log            # Nhật ký chi tiết lượt chạy
```

---

## 7. Kiểm thử & Tài liệu liên quan

Chạy kiểm tra hồi quy toàn bộ dự án:

```powershell
$env:PYTHONUTF8 = '1'
.\venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
.\venv\Scripts\ruff.exe check . --select F,E9 --per-file-ignores "__init__.py:F401"
Get-ChildItem tests\test_*.cjs | ForEach-Object { node $_.FullName }
```

Tài liệu chuyên sâu trong repo:
- [docs/SEMANTIC_PIPELINE.md](docs/SEMANTIC_PIPELINE.md) — Kiến trúc dịch theo câu, glossary và TTS theo nhóm.
- [docs/CONTENT_PIPELINE.md](docs/CONTENT_PIPELINE.md) — Chi tiết quy trình Kho ý tưởng & CLI.
- [gui/README_GUI.md](gui/README_GUI.md) — Hướng dẫn chạy và đóng gói `AutoDubVN.exe`.

---

## 8. Xử lý sự cố & Quyền riêng tư

- **Edge TTS báo lỗi 403 / không tải được giọng:** nâng cấp `edge-tts` lên `>= 7.4.2` (`.\venv\Scripts\python.exe -m pip install -U edge-tts`).
- **Lỗi `UnicodeEncodeError` khi chạy lệnh PowerShell:** đặt `$env:PYTHONUTF8 = '1'` trước khi chạy (các file `.bat` đã bật sẵn).
- **API chính quá tải / lỗi timeout:** thêm tối thiểu 2 key (ví dụ `NVIDIA NIM` + `OpenRouter` hoặc `Custom API`) và bật `api_fallback_on_error: true` để hệ thống tự chuyển mượt sang API khỏe mạnh.
- **Đăng nhập Google Flow:** luôn mở từ **Cài đặt → Flow** (hoặc `login_flow.bat`) — app dùng trình duyệt thường với profile tách biệt `browser_profile_flow` vì Google chặn đăng nhập từ trình duyệt tự động.
- **Không thấy GPU / lỗi NVENC:** chuyển sang hồ sơ **Máy nhẹ · Chỉ CPU** trong **Cài đặt → Máy & Xuất** hoặc đặt `video.use_gpu: false`.
- **Quyền riêng tư:** toàn bộ giao diện chỉ lắng nghe `127.0.0.1` cục bộ. Không đưa `config.yaml`, `.env`, cookie hoặc profile trình duyệt lên kho công khai. Dự án chưa khai báo file `LICENSE` ở thư mục gốc; các thư viện bên thứ ba tuân theo giấy phép gốc của tác giả.

---

<a id="english"></a>
## English Summary

**AutoDubVN `v3.2.4`** is a local Windows studio for Vietnamese video dubbing, narrated story creation, content ideation, and lightweight video/subtitle editing.

### Core Modules
1. **Video Dubbing (GUI & CLI):** Local file or URL queue (`yt-dlp`, Bilibili DASH), **Qwen3-ASR 1.7B + ForcedAligner 0.6B + AST AudioSet + RapidOCR** (or CPU-only `faster-whisper` via the 1-click **CPU Lite** profile), context-aware semantic translation with automatic multi-provider API failover (`NVIDIA NIM`, `Custom/Local API`, `OpenRouter`, `Intern Discovery`, `Gemini API`), parallel TTS prefetching (**CapCut / Edge TTS `>=7.4.2` / VieNeu**), **Demucs** background music separation, acoustic breath-snapped subtitles, sample-exact **-16 LUFS** mastering (`volume + alimiter(latency=1)`, 0-sample drift), automated waveform/pacing acceptance (both short clips and long films), and **NVENC / x264 / MP4Box** rendering.
2. **Narrated Story Video:** Script/AI authoring, voice recommendations and live preview, 12 built-in CC0 BGM tracks with auto-ducking, Ken Burns slideshow + hardsubs or source video muxing, API-based image prompt pack, 1-click export with local 16:9 PIL thumbnail and API YouTube description, plus a dedicated **Google Flow** account tab (`browser_profile_flow`). ChatGPT web login has been removed.
3. **Idea Bank (API-First):** Live web search with Zhihu login-wall filtering, non-blocking SQLite library, API-first AI analysis (`provider: auto`) generating hooks, plot twists, and 8 titles with offline heuristic fallback, Excel/JSON import & export, and duplicate-locked handoff to Story Mode.
4. **Video & Subtitle Tools (CPU-Only):** 4-tab toolkit covering batch video/MP3 download, 4-mode cutting (segment, lossless range trim, 320px scene split, PyAV+NumPy silence removal), media actions (merge, audio extract, lossless mute, MP4 compression), and subtitle tools (`SRT/VTT/ASS/TXT`, cleanup, time/FPS shift, pure-CPU FFT auto-sync).

### Quick Setup (Windows PowerShell)

```powershell
$env:PYTHONUTF8 = '1'
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe -m pip install -r gui\requirements-gui.txt
Copy-Item config.example.yaml config.yaml
.\venv\Scripts\python.exe gui\app.py
```

For CLI dubbing: `.\venv\Scripts\python.exe main.py 'D:\Media\sample.mp4'`.
Keep `config.yaml`, `.env`, cookies, and browser profiles out of Git. No root `LICENSE` file is declared; upstream dependencies retain their respective licenses.
