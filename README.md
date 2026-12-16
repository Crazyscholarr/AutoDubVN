# AutoDubVN

Lồng tiếng Việt cho video, dựng video kể chuyện và quản lý ý tưởng nội dung trên máy local. / Local Vietnamese dubbing, narrated videos and content planning.

[Tiếng Việt](#tieng-viet) | [English](#english)

**v3.1 (2026-12-16):** chế độ 1 chạm **Máy nhẹ · Chỉ CPU**, bộ **Công cụ Video & Phụ đề** 4 thẻ gọn nhẹ (cắt không nén lại, tách cảnh, bỏ khoảng lặng, ghép/nén/tách âm, dọn & tự đồng bộ phụ đề bằng FFT), tăng tốc mastering ~4× và xử lý audio PyAV in-process — xem [Có gì mới trong v3.1](#v31) / [What's new in v3.1](#v31-en).

**v3.0 (2026-12-16):** mở app bằng `AutoDubVN.exe`, nút chạy cả hàng đợi, giao diện gọn hơn — xem [Có gì mới trong v3.0](#v3) / [What's new](#v3-en).

**2026-12-16:** Phụ đề bám giọng đọc thật / Captions pinned to the measured voice — xem [Đồng bộ phụ đề theo lời](#dong-bo-phu-de) / see [Caption sync](#caption-sync).

**2026-09-14:** [Dịch theo câu, glossary và TTS theo nhóm / Sentence-first translation, glossary and grouped TTS](docs/SEMANTIC_PIPELINE.md). Có thay đổi mặc định và giới hạn kiểm chứng live; xem tài liệu trước khi dịch lại video dài. / Defaults have changed; read the live-validation limits before retranslating a long video.

<a id="tieng-viet"></a>
## Tiếng Việt

### Phạm vi và tính năng

Ứng dụng dùng các package trong `autodub/` và giao diện `ui/`. Bộ kiểm thử gồm unit, HTTP/UI và E2E CLI/GUI với media thật; phản hồi ASR/dịch/TTS được mock. Chất lượng dịch thực tế phụ thuộc nguồn và provider.

- **Lồng tiếng:** file/URL, hàng đợi, ASR, sửa phụ đề, dịch theo lô, reflow/beautify, TTS, đồng bộ và render.
- **Download:** yt-dlp, Bilibili DASH; xử lý link/cookie cho YouTube, Douyin, TikTok, Kuaishou, Ixigua. Live phụ thuộc nguồn/quyền truy cập.
- **ASR:** `dialogue` (Qwen3 + căn thời gian + lọc nhạc/tiếng hát + đối chiếu phụ đề cứng), cùng Paraformer, SenseVoice, faster-whisper, WhisperX; checkpoint, speech map và nhận dạng lại từng đoạn.
- **Dịch:** Gemini browser/API, Intern Discovery, TokenRouter, TokenRouter Gemini, InferX, NVIDIA, ZenMux, TokenHarbor; context, gợi ý nhân vật, cache lô và retry/fallback.
- **TTS/media:** Edge, CapCut, VieNeu; narrator/alternate/per-speaker, rate/pitch, trim/fitting; trộn âm gốc, nhạc/ducking kể chuyện, blur/logo/ASS hardsub; NVENC/CPU, stream copy và GUI render theo mảnh.
- **Video kể chuyện:** TXT/MD, công cụ kịch bản ngoài, ảnh/video nguồn, ảnh AI, slideshow, giọng nhân vật, metadata/thumbnail/mô tả YouTube. Chưa xác minh upload YouTube tự động.
- **Kho ý tưởng:** tìm/nhập JSON/SQLite, AI hoặc heuristic offline, lưu tiến độ, xuất Excel/JSON, chuyển sang kể chuyện.
- **Công cụ Video & Phụ đề:** 4 thẻ chạy nhẹ hoàn toàn bằng CPU — tải video/MP3 (`yt-dlp`), cắt chia đoạn / cắt khoảng / tách cảnh tự động / cắt bỏ khoảng lặng, nối nhiều video / tách âm thanh / tắt tiếng gốc không nén lại / nén nhẹ MP4, và đổi định dạng SRT·VTT·ASS·TXT / dọn rác / dịch lệch / tự đồng bộ phụ đề theo giọng bằng FFT; progress/cancel/lịch sử job/cấu hình/project sidecar. Resume tùy stage/cache, không khôi phục mọi phép tính dang dở.

```text
File/URL → download nếu cần → probe/extract → ASR/subtitle có sẵn
→ cue nguồn → nhóm ý/context/glossary/cache → câu Việt hoàn chỉnh
→ căn cue → quality gate vùng lỗi → validator/fallback → .vi.srt/dòng GUI
→ TTS theo nhóm riêng → fitting/timeline → mix/duration lock/sync check
→ video + .vi.srt giữ cue hiển thị + sidecar tùy chọn
```

GUI dùng dòng `{start,end,src,vi,speaker,...}`; TTS nhận `vi` đã cập nhật. CLI truyền cùng danh sách `Segment` sau làm đẹp sang `build_voice_track`. E2E kiểm tra cả hai đường đi.

### Nhận dạng thoại Trung v2

Trong thẻ **Nhận dạng**, chọn **Thoại Trung v2 → Qwen3-ASR 1.7B → Tự chọn GPU / CPU**. Tắt **Dùng lại SRT cũ** khi thay kết quả nhận dạng trước. Model tải lần đầu; khi đã có cache, dùng trực tiếp tại máy. Qwen3 đã chạy thật trên RTX 3060 12 GB; CPU có thể chậm, có lựa chọn Paraformer nhẹ hơn.

Pipeline mới nghe toàn bộ audio theo cửa sổ 24 giây kèm ngữ cảnh, căn thời gian bằng model riêng, tự chia nhỏ đoạn khó. Nhạc nền không đủ để bỏ thoại; chỉ bỏ token khi toàn bộ khoảng đó có bằng chứng nhạc/tiếng hát/im lặng rõ. Bật **Lấy cả lời bài hát** nếu cần. VAD chỉ là tín hiệu kiểm tra, không bắt phụ đề phủ kín cả khoảng có tiếng và không kéo câu lân cận để lấp khoảng trống.

Với nhạc không lời có điểm phân loại nhạc chưa cao, bộ lọc đòi hỏi thêm bằng chứng nhạc cụ liên tục ít nhất 12 giây, đồng thời điểm thoại và tiếng hát rất thấp. Các đoạn thiếu bằng chứng hoặc có giọng nói vẫn được giữ. Quyết định lọc và bản chữ trước khi lọc được lưu để kiểm tra lại.

**Đối chiếu chữ trên video** đọc vùng dưới hình bằng OCR. Chỉ sửa câu gần khớp audio, xuất hiện rõ trên nhiều khung: ưu tiên chữ đồng âm/tên riêng và một số tiểu từ bị thiếu, sau đó căn thời gian lại. Chữ trang trí hoặc câu không có lời tương ứng không được thêm vào. Có thể tắt để chạy nhanh hơn hoặc khi video không có phụ đề Trung. Không có model nào bảo đảm đúng mọi chữ; tiếng chồng nhau, lời hát lẫn thoại, phụ đề sai hoặc đặt ở nơi khác vẫn cần kiểm tra.

Checkpoint và báo cáo nằm ở `_tmp/dialogue_v2/<hash>/`: bản nhận dạng từng cửa sổ, lựa chọn thay thế, điểm phân loại, chữ bị loại, sửa đổi OCR và thời gian từng bước. Hash phụ thuộc audio, model, thiết lập và nguồn video khi dùng OCR; đổi nguồn không tái dùng nhận dạng cũ. Huỷ rồi chạy lại sẽ tiếp tục các cửa sổ hoàn tất. Nhận dạng lại một đoạn giữ các cảnh khác và giữ nguyên chữ cũ nếu kết quả mới rỗng nhưng chưa xác nhận được phi thoại. Lỗi chỉ do giới hạn độ dài hiển thị trở thành cảnh báo, không xoá chữ đã nhận ra.

Khi nghe một đoạn và chọn **Không phải thoại**, quyết định được lưu theo nguồn video và khoảng thời gian. Đây là cơ chế chung cho mọi video, mọi vị trí đầu/giữa/cuối và các backend ASR; tên lỗi cục bộ, kể cả `recognition_clock_failure` hoặc tên mới, không ngăn xác nhận của người dùng. Quyết định đã lưu từ bản cũ cũng được áp dụng. Giao diện nhận trạng thái đã lưu từ backend, giữ kết quả khi mở lại project và khi một đoạn khác vẫn cần kiểm tra. Với video đã cắt đoạn, nút tua nghe và thời gian hiển thị quy về đúng video gốc; quyết định vẫn dùng mốc của đoạn cắt. Sau khi xác nhận hết, **Tiếp tục dịch** dùng phụ đề đã nhận dạng, không chạy ASR lại. Dòng nằm trọn trong khoảng tạp âm được loại khỏi nguồn dịch; dòng vượt ranh giới được giữ để không mất lời bên cạnh. Lỗi file nguồn, dữ liệu kiểm tra hoặc mốc thời gian không hợp lệ cần sửa nguồn. Đổi video không mang quyết định của video cũ sang nguồn mới.

Nguồn triển khai: [Qwen3-ASR/ForcedAligner](https://github.com/QwenLM/Qwen3-ASR), [AST AudioSet](https://github.com/YuanGongND/ast), [RapidOCR](https://github.com/RapidAI/RapidOCR), [FunASR](https://github.com/modelscope/FunASR). Qwen/FunASR/RapidOCR công bố Apache-2.0; AST BSD-3-Clause. Các model và thư viện giữ giấy phép riêng của upstream.

**Dùng lại SRT cũ** giữ nguyên các dòng đã chia và mốc thời gian, trên cả GUI và CLI. Bản chữ/mốc ASR gốc được lưu riêng ở `_tmp/caption_artifacts.json`, gắn với nguồn video và nội dung SRT đã xuất. Nhận dạng lại một đoạn chỉ thay và chia dòng trong khoảng đó; các dòng ngoài khoảng giữ nguyên. Project cũ có thể khôi phục bản ASR gốc từ báo cáo có phụ đề đầu ra khớp chính xác, tránh đưa SRT đã chia qua bộ chia mốc lần thứ hai rồi sinh hàng loạt lỗi `missing_speech_marks`. Các lỗi nhận dạng thật và quyết định của người dùng vẫn được kiểm tra.

<a id="v31"></a>
### Có gì mới trong v3.1

- **Chế độ 1 chạm cho máy yếu (`Cài đặt → Máy & Xuất`):** chọn **💻 Máy nhẹ · Chỉ CPU** để tự bật `faster-whisper small` (`cpu`/`int8`), tắt OCR kiểm tra khung hình, trộn âm ít RAM theo khối FFmpeg và xuất `x264 superfast` (hoặc chọn **🚀 Máy mạnh · GPU NVIDIA** khi có card rời).
- **Tăng tốc pipeline CPU-friendly:**
  - Mastering chuyển từ 3 lượt đo `loudnorm` sang `ebur128` + `-aac_coder fast`: đo trên 10 phút audio lồng tiếng thật giảm từ **45,3 s → 11,4 s (~4,0× nhanh hơn)**, giữ sai lệch loudness/true-peak chỉ 0,01 dB (`-15,98` vs `-15,99 LUFS`, `-2,72` vs `-2,73 dBTP`).
  - `autodub/audio_fast.py` dùng PyAV + NumPy ngay trong tiến trình thay cho hàng nghìn tiến trình con `ffprobe`/`ffmpeg`: đo trên 300 clip CapCut thật, đọc độ dài nhanh hơn **9,9×** (4,1 ms vs 40,6 ms/clip, sai số 0,00 ms) và cắt khoảng lặng nhanh hơn **2,8×** (sai số 0,0 ms so với `silenceremove`); trộn audio theo khối chạy song song tối đa 4 luồng.
  - Cắt hàng loạt video nguồn trong *Video kể chuyện* chạy song song tối đa 3 luồng và dừng tức thì khi bấm Huỷ.
- **Bộ Công cụ Video & Phụ đề 4 thẻ (tham khảo các dự án mã nguồn mở nhẹ máy):**
  - **⇩ Tải video / MP3:** tìm kiếm & tải hàng loạt (chọn 1–3 luồng thật, thêm tuỳ chọn chỉ tải âm thanh MP3).
  - **✂ Cắt · Tách cảnh · Bỏ lặng:** hỗ trợ 4 chế độ — chia đều từng đoạn, cắt khoảng `từ → đến` không nén lại (*LosslessCut*), tách cảnh tự động theo thay đổi khung hình thu nhỏ 320px (*PySceneDetect*), và tự cắt bỏ khoảng lặng không tiếng nói bằng PyAV+NumPy (*Auto-Editor*).
  - **⚡ Nối · Nén · Tách âm:** nối nhiều video (tự thử stream-copy siêu nhanh, tự chuẩn hoá khi khác độ phân giải), tách âm thanh MP3/M4A/WAV/FLAC, tắt tiếng gốc không nén lại, và nén nhẹ MP4 (720p/1080p).
  - **♪ Phụ đề & Tự đồng bộ:** đọc/xuất `SRT / VTT / ASS / TXT`, dọn thẻ rác HTML/ASS + sửa chồng mốc + gộp dòng trùng (*SubtitleEdit*), dịch lệch thời gian / đổi tốc độ khung hình, và **tự đồng bộ phụ đề theo giọng đọc** bằng tương quan chéo FFT trên phong bì năng lượng 8 kHz (*ffsubsync* — đo trên 10 phút phim thật lệch +3,45 s: chạy **1,16 s** trên CPU, tìm ra `-3,490 s` với sai số 40 ms, khớp tiếng tăng 53,5% → 81,8%).
- **Ghi chú Google Flow:** thẻ **🎬 Flow** trong *Cài đặt* đã được sửa chuyển thẻ và dùng trình duyệt thường (`msedge`/`chrome`) vì Google từ chối đăng nhập trong trình duyệt điều khiển tự động (`accounts.google.com/v3/signin/rejected`). Người dùng có thể tạo clip trên Flow ở trình duyệt thường rồi nhập thư mục clip vào *Video kể chuyện → Nguồn Video*.

<a id="v3"></a>
### Có gì mới trong v3.0

- **Mở app bằng `AutoDubVN.exe`** ở thư mục gốc: không hiện cửa sổ đen, lỗi khởi động hiện thành hộp thoại kèm cách sửa, nhật ký ở `logs/app.log`. Build lại bằng `gui\build_exe.bat` (xem [gui/README_GUI.md](gui/README_GUI.md)). `run_gui.bat` vẫn dùng được.
- **Chạy cả hàng đợi:** khi hàng đợi có từ 2 video cần xử lý, nút chính đổi thành **▶ CHẠY CẢ HÀNG ĐỢI (n)** và chạy lần lượt từng video; video lỗi hoặc cần kiểm tra được bỏ qua để chạy tiếp, **Huỷ** dừng cả hàng đợi. Nút **Chỉ chạy video đang chọn** giữ cách chạy cũ. Trước đây nút "CHẠY TẤT CẢ" chỉ chạy video đang chọn.
- **Giao diện:** bỏ ô "Hồ sơ" không có tác dụng và nút "Dữ liệu mẫu kiểm thử"; thanh trên không còn đẩy nút **Cài đặt** ra khỏi màn hình; tab bên phải thành lưới 4×2 có chữ và chú thích; công cụ chỉnh hình tự khoá khi chưa chọn video; ô NVIDIA chỉ hiện khi chọn NVIDIA; tên giọng CapCut dễ đọc (bỏ mã kỹ thuật và tên thử nghiệm); Video kể chuyện chỉ còn một nút chính, nút dính đáy không che nội dung.
- **Dọn cache** tính dung lượng nhanh hơn ~75 lần (103.369 file / 20 GB: 15,8 s → 0,21 s).
- Lần đầu chạy app tự tạo `config.yaml` từ mẫu; `tools/tai_model.py` (dùng bởi `tai_model.bat`) đã có trong repo.

<a id="dong-bo-phu-de"></a>
### Đồng bộ phụ đề theo lời (2026-12-16)

Sau khi dựng giọng, app **nghe lại chính clip TTS cuối** (đã cắt lặng, đã đổi tốc độ) để gắn mốc phụ đề, thay vì chia đều theo số ký tự:

1. Đo vùng có tiếng trong clip (năng lượng 10 ms, ngưỡng tương đối theo đỉnh; khoảng ngắt dưới 80 ms trong từ được nối lại).
2. Ước lượng ranh giới cue theo **số âm tiết đọc ra** (số/đơn vị/viết tắt được đọc thành chữ) và chỉ trải trên thời gian có tiếng, bỏ qua khoảng nghỉ.
3. Mỗi ranh giới được **gắn vào chỗ ngắt hơi thật** gần nhất (quy hoạch động, giữ thứ tự; ưu tiên ranh giới có dấu câu). Dòng sau hiện đúng lúc giọng bắt đầu đọc, dòng trước tắt ở chỗ ngắt; ngắt dưới 0,3 giây thì giữ chữ để không nháy.
4. Khi hardsub tách một câu ghép thành nhiều dòng, điểm tách dùng lại mốc đo được của từng cue thay vì đoán theo độ dài chữ. Xem trước (preview) và render theo mảnh dùng cùng đồng hồ với bản xuất cuối.
5. Phụ đề theo mốc lời gốc (không bám giọng) giữ trọn khoảng người nói còn nói, không bị tắt sớm theo tốc độ đọc.

Đo trên 5.176 clip CapCut thật của các project trong `output/`: 93% ranh giới tại dấu phẩy/chấm khớp đúng chỗ ngắt hơi; so với cách chia theo ký tự cũ, mốc được sửa trung vị 157 ms, p90 357 ms, tối đa ~1,3 s. Không đọc được audio (file thiếu/hỏng) thì tự quay về cách chia theo âm tiết. Tắt bằng `translation.acoustic_subtitles: false`. Sau cập nhật, chạy lại **Dựng giọng đọc** (CapCut dùng lại cache clip khi bật `reuse_existing`) rồi **Xuất video** để áp mốc mới.

### Tối ưu RTX 3060 12GB

Phụ đề Việt và giọng đọc ghép các mảnh nối thành câu ngắn, ví dụ “thành trò” + “cười.”. `translation.sentence_captions: true` giữ nguyên chữ, giới hạn 84 ký tự / 8 giây / khoảng hở 0,7 giây; ranh giới nhân vật, cảnh và câu hoàn chỉnh vẫn được giữ. SRT xuất cho người xem khác số cue nội bộ: file `.vi.srt.cues.json` giữ ánh xạ gốc để chạy lại không mất hay lặp lời. Khi nạp lại SRT, sửa chữ với cùng mốc/số dòng sẽ dùng lời mới và bỏ mốc audio cũ. Nếu sửa mốc/số dòng hoặc rút ngắn còn ít từ hơn số cue gốc, app báo không thể khôi phục ánh xạ. Với project đang mở, sửa qua bảng từng dòng để lời mới được lưu vào project trước khi dựng lại giọng.

`tts.natural_pacing: true` giới hạn tăng tốc thêm ở 1,1×, kể cả project cũ từng lưu 1,6×. Giọng được dùng tối đa 0,75 giây khoảng nghỉ kế tiếp, dừng trước câu sau. Câu vẫn quá dài sẽ được liệt kê trong `.tts_overflow.json` và dừng dựng giọng để sửa, thay vì cắt mất cuối lời. Sau cập nhật, mở lại app rồi chạy **Dựng giọng đọc** và **Xuất video**; có thể dùng lại ASR/bản dịch cũ.

Cấu hình cho thoại Trung: `asr.backend: dialogue`, `dialogue_model: qwen3`, `device: auto`, `visual_verify: true`, `reuse_existing: false`. Giữ Qwen3 1.7B, căn từng từ và kiểm tra đoạn khó; **Kỹ** thêm OCR khi video có phụ đề Trung. **Nhanh** bỏ OCR, phù hợp video không có chữ để đối chiếu. Không giảm model hoặc bỏ kiểm tra thiếu lời để lấy tốc độ. Checkpoint vẫn tiếp tục được khi tắt tái sử dụng SRT cũ.

`dialogue_batch_size: 4` cho Qwen3 GPU nhận dạng theo lô tối đa 4 cửa sổ; chọn 1–4 trong giao diện. Căn thời gian vẫn chạy riêng từng cửa sổ: phép đo video thật phát hiện BF16 căn theo lô có thể làm mốc lệch 80–240 ms dù chữ giống nhau. Backend tự giảm lô theo VRAM và bộ nhớ allocator có thể dùng lại, giảm tiếp sau lỗi hết bộ nhớ, giữ kết quả hợp lệ của các cửa sổ khác; CPU vẫn chạy tuần tự. Aligner không tạo KV cache dùng cho sinh tiếp token, còn nhận dạng vẫn giữ cache đó.

Chế độ Kỹ dùng các bộ OCR độc lập chạy cùng lô GPU: tối đa bốn bộ trên máy có ít nhất 16 luồng CPU, hai bộ khi có ít nhất 8 luồng, một bộ trên máy nhỏ hơn. FFmpeg truyền từng JPEG thẳng tới OCR qua hàng đợi giới hạn hai ảnh; giữ chất lượng JPEG, pixel, thứ tự khung và căn mốc như cách ghi file cũ. Chỉ khung hình có pixel giống hệt mới dùng lại kết quả OCR; cache chung giữa các bộ OCR bị giới hạn 128 mục / 32 MiB. Mỗi khung vẫn giữ mốc, số lần quan sát và ngưỡng đối chiếu. Sau khi cập nhật mã, mở lại app để nạp tối ưu; lượt đang chạy vẫn dùng mã đã nạp. Huỷ và tiếp tục cùng thiết lập sẽ giữ các cửa sổ đã hoàn tất.

Bilibili tải đồng thời hình và tiếng, dùng lại kết nối HTTP/TLS, gom lần ghi checkpoint và tránh đọc lại toàn bộ file thêm một lượt. `download.concurrent_fragments: 8` là tổng ngân sách kết nối truyền dữ liệu cho hai luồng; CDN chậm/lỗi tự hạ số kết nối. Kiểm tra Range, kích thước và SHA256 vẫn chạy. YouTube để yt-dlp chọn client phù hợp, bỏ các lượt client và chờ tải dư thừa. Tốc độ mạng thực tế phụ thuộc CDN, tài khoản, đường truyền và proxy.

Audio được tách và đo mức âm lượng trong cùng lượt FFmpeg; vẫn cứu audio ngược pha. GPU tự cân lô phân loại âm thanh, tái sử dụng mẫu audio trong RAM cho nhận dạng/căn thời gian và quản lý bộ nhớ giữa các model. `compute_type: auto` chọn float16 trên GPU và int8 trên CPU cho Whisper; giá trị đặt rõ như `int8_float16` được tôn trọng trên GPU. `beam_size: 5` áp dụng cả GUI và CLI. `batch_size` là tùy chọn WhisperX, không phải số video Qwen chạy đồng thời.

Dịch giữ ngữ cảnh, glossary và cache từng lô. `semantic_fast_mode: true` bỏ lượt biên tập độ dài tùy chọn nhưng vẫn kiểm tra thiếu câu/số liệu/tên; không tự bật thêm yêu cầu API song song làm mất ngữ cảnh. Độ chính xác cần đo bằng phụ đề chuẩn do người kiểm tra, không suy ra từ tốc độ hoặc độ phủ audio.

Đo trên video của bạn, mặc định lấy 120 giây, tạo thư mục riêng, không ghi đè phụ đề project:

```powershell
.\venv\Scripts\python.exe scripts\benchmark_asr.py "D:\Video\phim.mp4" --device cuda --duration 120 --visual-verify --output-root _tmp\benchmarks

# So sánh GPU Qwen xử lý từng cửa sổ và theo lô, đều giữ OCR/căn thời gian:
.\venv\Scripts\python.exe scripts\benchmark_asr.py "D:\Video\phim.mp4" --device cuda --duration 120 --visual-verify --dialogue-batch-size 1 --output-root _tmp\benchmarks
.\venv\Scripts\python.exe scripts\benchmark_asr.py "D:\Video\phim.mp4" --device cuda --duration 120 --visual-verify --dialogue-batch-size 4 --output-root _tmp\benchmarks
```

Báo cáo JSON ghi thời gian tách audio/ASR, RTF (thời gian xử lý chia thời lượng audio), số cue, timestamp lỗi và VRAM do PyTorch quản lý (không gồm CTranslate2). Bỏ `--visual-verify` để đo chế độ Nhanh. Thêm `--reference "D:\Video\phim.chuan.srt"` nếu có phụ đề gốc đã kiểm tra để tính tỷ lệ lỗi ký tự; chọn ranh giới mẫu trùng cue để phép so sánh công bằng. Chỉ dùng `--resume <thư_mục_benchmark>` khi muốn đo lượt tiếp tục từ cache; không so tốc độ cache với lượt nghe mới.

Kiểm chứng ngày 30/09/2026 trên RTX 3060 12GB: mẫu 48 giây không OCR giảm từ 28,88 xuống 18,56 giây (1,56×), toàn bộ chữ và timestamp trùng bản trước. Mẫu 150 giây có OCR chạy 57,91 giây, trùng 68 cue của bản đối chiếu trước; phép đo này dùng lại cache phân loại âm thanh, vẫn nghe/căn thời gian/OCR mới. Chạy CLI với mẫu 24 giây và cache hoàn toàn mới mất 17,78 giây ASR, 20,02 giây cả quy trình, đỉnh VRAM PyTorch khoảng 5,73 GiB; lượt resume ASR 0,60 giây. Đây là kiểm tra hồi quy trên mẫu local, chưa phải phép đo độ chính xác với bản chép tay hoặc cam kết cho mọi video. Tải thật đã xác minh Range 2 MiB từ CDN Bilibili; chưa đo thời gian tải trọn video dài.

### Yêu cầu và cài đặt Windows

Windows 10/11, Python 64-bit; đã thử **3.11.9**, Windows build **26200**. Launcher đề cập 3.10/3.11; chưa kiểm thử nền tảng khác. Cần FFmpeg **và FFprobe** trên PATH hoặc `ffmpeg_dir`; đã thử **9.0**, CPU H.264/NVENC. Desktop cần pywebview/pythonnet và WebView2; browser translation cần Playwright, Edge/Chrome và phiên đăng nhập. Model ASR phải tải đủ; GPU tùy chọn. CPU faster-whisper dùng `device: cpu`, `compute_type: int8`; GPU cần CUDA/PyTorch phù hợp. CapCut cần SDK/dịch vụ trong `tools/capcut-tts-api`; VieNeu/WhisperX/pyannote tùy chọn. Kịch bản ngoài dùng `tao_kich_ban.tool_dir`. Chưa có RAM/disk tối thiểu đã đo; video/model/PCM có thể lớn. Node chỉ cần cho test JavaScript, đã thử **24.16.0**.

PowerShell tại root local, giữ venv/config hiện có:

```powershell
$env:PYTHONUTF8 = '1'
if (-not (Test-Path -LiteralPath '.\venv\Scripts\python.exe')) { python -m venv venv }
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe -m pip install -r gui\requirements-gui.txt
if (-not (Test-Path -LiteralPath 'config.yaml')) { Copy-Item -LiteralPath config.example.yaml -Destination config.yaml }
.\venv\Scripts\python.exe -m pip check
ffmpeg -version
ffprobe -version
```

Đã kiểm tra requirements/entry point; pip check pass trong venv hiện có. Không tái tạo môi trường sạch/tải lại toàn bộ model; chưa có lockfile. `install.bat` cài đầy đủ requirements (Qwen3, ForcedAligner, OCR), giữ runtime CUDA đang hoạt động và kiểm tra dependency sau cài; nếu chưa có CUDA thì dùng cặp torch/torchaudio 2.5.1+cu121 đã chạy trên máy này. Nếu thiếu FFmpeg, lấy Windows static từ [nguồn launcher chỉ dẫn](https://www.gyan.dev/ffmpeg/builds/), thêm `bin` vào PATH hoặc YAML:

```yaml
ffmpeg_dir: 'C:\Tools\ffmpeg\bin'
```

### Cấu hình

Dựa trên [config.example.yaml](config.example.yaml), không ghi đè credential. Key rút gọn cùng hàng thuộc section đầu hàng.

| Key YAML | Mục đích/yêu cầu | Ví dụ |
| --- | --- | --- |
| `ffmpeg_dir` | Tùy chọn nếu có PATH | `'C:\Tools\ffmpeg\bin'` |
| `asr.backend`, `device`, `compute_type`, `model_size` | ASR | `faster-whisper`, `cpu`, `int8`, `large-v3` |
| `translation.provider` | Đường dịch | `browser` hoặc `nvidia` |
| `translation.<provider>_api_key`, `<provider>_model` | Key bắt buộc cho API/model | `YOUR_API_KEY`; xem dưới |
| `translation.chunk_size`, `context_lines` | Lô/context API CLI | `25`, `3` |
| `translation.keep_source_timing`, `reuse_existing` | Giữ cue/tái sử dụng bản dịch phù hợp | `true`, `true` |
| `translation.vi_reflow`, `vi_beautify` | Rule/AI chia chữ | `true`, `false` |
| `translation.vi_beautify_window`, `vi_beautify_overlap` | Cửa sổ/context AI | `10`, `2` |
| `translation.browser_profile`, `browser_channel`, `wait_reply` | Phiên/chờ browser | `browser_profile`, `msedge`, `120` |
| `tts.engine`, `narrator_voice`, `narrator_pitch`, `base_rate` | Giọng/SSML Edge | `edge`, `vi-VN-NamMinhNeural`, `+0Hz`, `+0%` |
| `tts.max_speed`, `sync_mode`, `lock_av` | Fitting/khóa start | `1.6`, `strict`, `true` |
| `tts.max_retries`, `retry_delay`, `concurrency` | Retry/số luồng | `2`, `1.2`, `4` |
| `video.hardsub_vietnamese`, `use_gpu`, `keep_original_muted` | Render/âm gốc | `false`, `true`, `false` |
| `output.dir`, `suffix`, `keep_temp` | Output CLI/file tạm | `output`, `.vietsub_dub`, `false` |
| `tao_kich_ban.tool_dir` | Công cụ kịch bản ngoài | Đường dẫn cài đặt của bạn |
| `content_pipeline.database` | Kho SQLite | `data/content_ideas.sqlite` |

Provider → model mặc định trong `autodub/providers.py`: `gemini` → `gemini-3.6-flash`; `tokenrouter` → `moonshotai/kimi-k3-free`; `tokenrouter_gemini` → `google/gemini-3.6-flash`; `inferx` → `deepseek-v4-flash`; `nvidia` → `google/gemma-4-31b-it`; `zenmux` → `z-ai/glm-4.7-flash-free`; `tokenharbor` → `deepseek-v4-flash:free`. Đây là giá trị code, chỉ model NVIDIA trên được smoke live. Base URL/timeout tùy provider ánh xạ qua `api_params_for_provider`. Edge còn có `vi-VN-HoaiMyNeural`; CapCut/VieNeu dùng catalog riêng.

CLI đọc `.env` và điền YAML key rỗng từ `GEMINI_API_KEY`, `TOKENROUTER_API_KEY`, `TOKENROUTER_GEMINI_API_KEY`, `INFERX_API_KEY`, `NVIDIA_API_KEY`. `.env` ghi đè biến process; YAML không rỗng ưu tiên hơn. GUI chỉ đọc YAML, không có cùng loader `.env`; ZenMux/TokenHarbor dùng YAML. Option project GUI có thể ưu tiên hơn config chung.

### Quick Start và thao tác

```powershell
$env:PYTHONUTF8 = '1'
.\venv\Scripts\python.exe gui\app.py
```

Hoặc nhấp đúp `AutoDubVN.exe` (sau khi build bằng `gui\build_exe.bat`) / `run_gui.bat`. Desktop đã mở với config QA riêng. Chọn **Lồng tiếng video**, thêm file/link và chọn video; xem **Nhận dạng → Dịch → Giọng đọc → Xuất file**. **Làm mờ/Phụ đề/Logo/Cắt video** chỉnh lớp hình/khoảng xử lý. Duyệt bản dịch trước TTS và nghe câu vượt slot.

CLI chỉ nhận một file/URL, không có flag provider hay `--help`:

```powershell
$env:PYTHONUTF8 = '1'
.\venv\Scripts\python.exe main.py 'C:\Media\video mẫu.mp4'
```

Thay placeholder; entry point đã chạy E2E, video riêng cần model/provider cấu hình. `run.bat` gọi cùng CLI, hỏi input nếu thiếu đối số. **Video kể chuyện** nhận TXT/MD hoặc gọi công cụ kịch bản rồi dựng giọng/ảnh/video. **Kho ý tưởng** tìm/nhập/phân tích/xuất; **Công cụ Video** tìm/tải/cắt hàng loạt.

```powershell
$env:PYTHONUTF8 = '1'
.\venv\Scripts\python.exe scripts\content_pipeline.py --help
```

Help đã chạy. `import`, `analyze`, `export`, `run`, `sample` dùng database cấu hình và có thể thay đổi kho; `--output-dir` chỉ đổi nơi xuất. Xem [tài liệu kho nội dung](docs/CONTENT_PIPELINE.md).

### Dịch, làm đẹp và output

**Intern Discovery:** chọn **Intern Discovery** trong **Cài đặt → API** hoặc tab **Dịch**. Endpoint OpenAI là `https://discovery-api.intern-ai.org.cn/v1`; có 11 model trong bộ chọn, mặc định `deepseek-v4-pro-0813`. Điền key trong cấu hình cục bộ `intern_api_key` (CLI cũng nhận `INTERN_API_KEY` khi YAML rỗng). DeepSeek V4 dùng `reasoning_effort: low`; GLM-5.3 dùng thinking enabled và mức low theo giao thức hỗ trợ. Timeout chỉnh được trên giao diện. Ngày 2026-10-15 đã kiểm trực tiếp danh sách model, nút kiểm tra kết nối, lưu/đọc cấu hình HTTP và một lô 6 cue qua semantic validator; DeepSeek Pro đạt đủ 6 cue. Đây là kiểm chứng mẫu dịch, không phải xếp hạng chất lượng tổng quát của mọi model.

**Xkiro:** vào **Cài đặt → API Dịch & AI → Xkiro** hoặc tab **Dịch** để chọn model miễn phí theo hãng. Danh sách lấy từ [catalog chính thức](https://docs.xkiro.com/models/), lọc `access_tier: free` và `modality: chat` (kể cả ID không có đuôi `:free`). App có sẵn 58 model từ catalog ngày 2026-09-28, tự cập nhật khi mở bộ chọn và có nút **Cập nhật danh sách model**. Mất mạng vẫn dùng danh sách đã có; cập nhật không đổi model đang chọn. Nhập API key và bấm **Kiểm tra kết nối API** trước khi dịch. Hạn mức phụ thuộc tài khoản Xkiro; danh sách đầy đủ không có nghĩa mọi model đã được kiểm thử chất lượng dịch.

Mặc định mới: dịch thành câu hoàn chỉnh cùng `source_ids`, rồi căn nguyên văn vào cue và chỉ gọi quality gate cho vùng ngắt xấu. Mỗi batch có context hai phía, summary và glossary xuyên video. `keep_source_timing: true` giữ cue/timestamp. Bản đã qua semantic validator không chạy lại cleanup cũ. Đặt `semantic_translation: false` để dùng luồng legacy mô tả dưới đây; xem [SEMANTIC_PIPELINE](docs/SEMANTIC_PIPELINE.md) về config, cache, retry và giới hạn.

Ở đường legacy, validator giữ số cue/index/start/end; text không rỗng/markdown/whitespace thừa. Chuỗi từ Unicode và số phải giữ nguyên thứ tự, cho phép đổi hoa/thường/dấu câu. Nghỉ trên 1,4 giây hoặc người nói khác đã xác định là ranh cứng. Overlap giữ cue đã áp dụng; merge mất/lặp chữ hoàn tác cửa sổ. Timeout/rate limit/JSON lỗi giữ bản trước AI; tín hiệu hủy job được truyền lên pipeline. Rule là heuristic; glossary “vòng → điểm” cần dấu hiệu bắn đích gần cue, vẫn cần duyệt thuật ngữ.

TTS semantic đọc theo nhóm bằng Segment âm thanh riêng; sau khi đo clip, `.vi.srt` và ASS được gắn lại theo giọng đo thật (xem [Đồng bộ phụ đề theo lời](#dong-bo-phu-de)), không giữ khoảng nghỉ pack Trung trong cụm. Với TTS legacy (`semantic_groups: false`), `use_placed=True` đổi end theo độ dài giọng từng cue. Fitting có thể tăng tốc/cắt đuôi. Sync check có thể báo `fail` nhưng vẫn render: đọc báo cáo/nghe lại.

CLI ghi `<output.dir>/<stem>/`; GUI ghi `output/<stem chuẩn hóa>/`, không dùng `output.dir` như CLI; khoảng cắt có stem riêng. Artifact tùy stage:

```text
<stem>.asr.srt                  ASR trước chuẩn bị dịch
<stem>.src.srt                  cue nguồn trong pipeline
<stem>.vi.srt                   bản Việt; sau TTS bám giọng đọc
<stem>.dich_cache.json          cache CLI
<stem>.translate_cache.json     cache GUI
<stem>.quy_trinh.log            log lượt chạy
<stem>.tts_loi.txt              nếu còn lỗi TTS
<stem>.project.json             trạng thái GUI
<stem>.vietsub_dub.mp4          video; suffix CLI tùy chỉnh
_tmp/                          audio trích, clip, mix, render
```

Có sidecar speech-map/media-clock/sync-check, thumbnail tùy chọn. CLI chỉ xóa `_tmp` do lượt chạy tạo khi `keep_temp` tắt; thư mục có sẵn được giữ. Chạy lại cùng stem có thể thay artifact: sao lưu/dùng QA output riêng. Job history ở `data/background_jobs.json`, nội dung ở SQLite cấu hình.

### Mã nguồn và dữ liệu cục bộ

Repository chỉ chứa mã ứng dụng và hướng dẫn sử dụng. Bộ kiểm thử, benchmark, báo cáo chẩn đoán và log được lưu riêng ngoài dự án; không đưa lên GitHub. Cấu hình cá nhân, video và kết quả xử lý nằm trong các thư mục được Git bỏ qua.

### Troubleshooting, giới hạn và riêng tư

- **FFmpeg/path:** kiểm tra cả binary/PATH/`ffmpeg_dir`; Unicode/dấu cách đã test, dùng nháy đơn YAML. Giới hạn path Windows vẫn áp dụng.
- **UnicodeEncodeError khi redirect help/log:** đặt `$env:PYTHONUTF8 = '1'`; batch launcher đã đặt UTF-8.
- **Key/timeout/rate limit:** kiểm tra provider/key/model, giảm cỡ lô/concurrency, xem cache/log. Fallback không chứng minh provider khác chạy live.
- **ASR thiếu model.bin:** cache chưa đủ; chọn model đủ hoặc tải lại bằng công cụ model/ASR. QA gặp ở `small`, còn `large-v3` đã nhận dạng thật CPU.
- **Render:** xem log, thử `use_gpu: false`, kiểm tra đủ hình/tiếng. MP4Box chỉ cho thay audio phù hợp; blur/hardsub cần encode.
- **TTS lệch/quá nhanh:** xem sync/`.tts_loi.txt`, lock/offset, độ dài câu/max speed. Lỗi một phần có thể để cue câm; lỗi toàn bộ dừng trước render.
- **SRT:** dùng reflow/beautify/audit rồi duyệt; metric không chứng minh mọi câu tự nhiên/tên/quan hệ dịch đúng. Parser chính SRT, ASS cho render; chưa xác minh nhập VTT/ASS hay tải subtitle tự động.
- **Chưa kiểm chứng đầy đủ:** Gemini browser, CapCut, VieNeu, Paraformer/SenseVoice/WhisperX, pyannote, tải nguồn live, công cụ kịch bản ngoài; chưa stress nhiều giờ/hết disk/quyền ghi mọi stage.

Giữ `config.yaml`, `.env`, cookie/profile ngoài Git. Dịch/beautify gửi subtitle ra provider; Edge/CapCut nhận text giọng; ảnh/nguồn có thể dùng dịch vụ ngoài. ASR/VieNeu có đường local nhưng model ban đầu có thể cần mạng. HTTP UI bind localhost, không phải dịch vụ đa người dùng có xác thực. Kiểm tra log/output trước chia sẻ.

Khi đóng góp: giữ tương thích config/project/cache, dùng fixture tạm, thêm regression, chạy suite và `git diff --check`; không commit dữ liệu/media QA. **Không có LICENSE ở root: chưa khai báo license.** Code dùng FFmpeg, yt-dlp, Playwright, pywebview, FunASR, faster-whisper, Edge TTS và dependency trong requirements; license upstream không tự cấp quyền cho project này.

<a id="english"></a>
## English

### Scope and features

The application uses the `autodub/` packages and `ui/` frontend. Tests cover units, HTTP/UI and CLI/GUI E2E with real media and mocked ASR/translation/TTS responses. Live translation quality depends on the source and provider.

- **Dubbing:** files/URLs, queue, ASR, subtitle editing, batch translation, reflow/beautification, TTS, synchronization and rendering.
- **Downloads:** yt-dlp, Bilibili DASH; URL/cookie handling for YouTube, Douyin, TikTok, Kuaishou and Ixigua. Live access depends on the source/permissions.
- **ASR:** `dialogue` (Qwen3, forced alignment, music/singing evidence, optional hard-subtitle corroboration), plus Paraformer, SenseVoice, faster-whisper and WhisperX; checkpoints, speech maps and focused retries.
- **Translation:** Gemini browser/API, Intern Discovery, TokenRouter, TokenRouter Gemini, InferX, NVIDIA, ZenMux, TokenHarbor; context, character hints, batch caches and retry/fallback.
- **TTS/media:** Edge, CapCut, VieNeu; narrator/alternate/per-speaker, rate/pitch, trim/fitting; original-audio mixing, story music/ducking, blur/logos/ASS hardsubs; NVENC/CPU, stream copy and GUI chunked rendering.
- **Narrated videos:** TXT/MD, external script tool, source images/videos, AI images, slideshows, character voices, YouTube metadata/thumbnails/descriptions. Automatic YouTube upload is unverified.
- **Content planning:** search/import JSON/SQLite, AI or offline heuristic analysis, incremental storage, Excel/JSON export, story handoff.
- **Video & subtitle tools:** 4 CPU-only tabs — batch search & video/MP3 download (`yt-dlp`), split/lossless range trim/scene split/silence removal, video merge/audio extraction/lossless mute/MP4 compression, and SRT·VTT·ASS·TXT conversion/cleanup/time-shift/FFT auto-sync; progress/cancellation/job history/settings/project sidecars. Resume depends on stage/cache, not restoration of every interrupted computation.

```text
File/URL → optional download → probe/extract → ASR/existing subtitles
→ source cues → semantic groups/context/glossary/cache → complete Vietnamese sentences
→ cue allocation → selective quality gate → validator/fallback → .vi.srt/GUI rows
→ separate grouped TTS → fitting/timeline → mix/duration lock/sync check
→ video + .vi.srt preserving display cues + optional sidecars
```

GUI rows use `{start,end,src,vi,speaker,...}`; TTS receives updated `vi`. The CLI passes its beautified `Segment` list to `build_voice_track`. E2E verifies both paths.

### Requirements and Windows installation

Windows 10/11, 64-bit Python; tested with **3.11.9**, Windows build **26200**. The launcher mentions 3.10/3.11; other platforms were not tested. Both **FFmpeg and FFprobe** are required on PATH or through `ffmpeg_dir`; tested with **9.0**, CPU H.264/NVENC. Desktop needs pywebview/pythonnet and WebView2; browser translation needs Playwright, Edge/Chrome and a signed-in session. ASR model files must be complete; GPU is optional. CPU faster-whisper uses `device: cpu`, `compute_type: int8`; GPU needs compatible CUDA/PyTorch. CapCut requires its SDK/service in `tools/capcut-tts-api`; VieNeu/WhisperX/pyannote are optional. External scripts use `tao_kich_ban.tool_dir`. No minimum RAM/disk figure was measured; media/models/PCM can be large. Node is only for JavaScript tests, tested with **24.16.0**.

PowerShell at the local root; preserve an existing venv/config:

```powershell
$env:PYTHONUTF8 = '1'
if (-not (Test-Path -LiteralPath '.\venv\Scripts\python.exe')) { python -m venv venv }
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe -m pip install -r gui\requirements-gui.txt
if (-not (Test-Path -LiteralPath 'config.yaml')) { Copy-Item -LiteralPath config.example.yaml -Destination config.yaml }
.\venv\Scripts\python.exe -m pip check
ffmpeg -version
ffprobe -version
```

Requirements/entry points were inspected; pip check and offline dry-runs of both requirement files passed in the existing venv. QA did not rebuild a clean environment/download all models; no lockfile exists. The older `install.bat` has a separate CUDA step and omits some current dependencies; use the requirements above. For missing FFmpeg, obtain Windows static binaries from the [source referenced by the launcher](https://www.gyan.dev/ffmpeg/builds/), add `bin` to PATH or use YAML:

```yaml
ffmpeg_dir: 'C:\Tools\ffmpeg\bin'
```

### Configuration

Use [config.example.yaml](config.example.yaml), preserving credentials. Abbreviated keys in a row belong to its first section.

| YAML key | Purpose/requirement | Example |
| --- | --- | --- |
| `ffmpeg_dir` | Optional when on PATH | `'C:\Tools\ffmpeg\bin'` |
| `asr.backend`, `device`, `compute_type`, `model_size` | ASR | `faster-whisper`, `cpu`, `int8`, `large-v3` |
| `translation.provider` | Translation route | `browser` or `nvidia` |
| `translation.<provider>_api_key`, `<provider>_model` | Required API key/model | `YOUR_API_KEY`; see below |
| `translation.chunk_size`, `context_lines` | Batch/CLI API context | `25`, `3` |
| `translation.keep_source_timing`, `reuse_existing` | Preserve cues/reuse suitable translation | `true`, `true` |
| `translation.vi_reflow`, `vi_beautify` | Rule/AI redistribution | `true`, `false` |
| `translation.vi_beautify_window`, `vi_beautify_overlap` | AI window/context | `10`, `2` |
| `translation.browser_profile`, `browser_channel`, `wait_reply` | Browser session/timeout | `browser_profile`, `msedge`, `120` |
| `tts.engine`, `narrator_voice`, `narrator_pitch`, `base_rate` | Voice/Edge SSML | `edge`, `vi-VN-NamMinhNeural`, `+0Hz`, `+0%` |
| `tts.max_speed`, `sync_mode`, `lock_av` | Fitting/start locking | `1.6`, `strict`, `true` |
| `tts.max_retries`, `retry_delay`, `concurrency` | Retry/concurrency | `2`, `1.2`, `4` |
| `video.hardsub_vietnamese`, `use_gpu`, `keep_original_muted` | Render/original audio | `false`, `true`, `false` |
| `output.dir`, `suffix`, `keep_temp` | CLI output/temp files | `output`, `.vietsub_dub`, `false` |
| `tao_kich_ban.tool_dir` | External script tool | Your installation path |
| `content_pipeline.database` | SQLite library | `data/content_ideas.sqlite` |

Provider → default model in `autodub/providers.py`: `gemini` → `gemini-3.6-flash`; `tokenrouter` → `moonshotai/kimi-k3-free`; `tokenrouter_gemini` → `google/gemini-3.6-flash`; `inferx` → `deepseek-v4-flash`; `nvidia` → `google/gemma-4-31b-it`; `zenmux` → `z-ai/glm-4.7-flash-free`; `tokenharbor` → `deepseek-v4-flash:free`. These are code values; only that NVIDIA model received a live smoke test. Provider-specific base URL/timeouts are mapped by `api_params_for_provider`. Edge also has `vi-VN-HoaiMyNeural`; CapCut/VieNeu use separate catalogs.

CLI reads `.env`, filling empty YAML keys from `GEMINI_API_KEY`, `TOKENROUTER_API_KEY`, `TOKENROUTER_GEMINI_API_KEY`, `INFERX_API_KEY`, `NVIDIA_API_KEY`. `.env` overrides process variables; nonempty YAML wins. GUI reads YAML without the same `.env` loader; ZenMux/TokenHarbor use YAML. GUI project options may override global configuration.

### Quick Start and workflow

```powershell
$env:PYTHONUTF8 = '1'
.\venv\Scripts\python.exe gui\app.py
```

Or use `run_gui.bat`. Desktop startup passed with isolated QA settings. Select **Lồng tiếng video**, add a file/link and select the video; review **Nhận dạng → Dịch → Giọng đọc → Xuất file**. **Làm mờ/Phụ đề/Logo/Cắt video** control image layers/processing intervals. Review translations before TTS and listen to lines exceeding their slots.

CLI accepts one file/URL, without provider flags or `--help`:

```powershell
$env:PYTHONUTF8 = '1'
.\venv\Scripts\python.exe main.py 'C:\Media\video mẫu.mp4'
```

Replace the placeholder; the entry point ran through E2E, while your media requires configured models/providers. `run.bat` calls the same CLI, prompting if no argument is supplied. **Video kể chuyện** accepts TXT/MD or invokes the script tool before voices/images/video. **Kho ý tưởng** searches/imports/analyzes/exports; **Công cụ Video** performs batch search/download/cut.

```powershell
$env:PYTHONUTF8 = '1'
.\venv\Scripts\python.exe scripts\content_pipeline.py --help
```

Help was executed. `import`, `analyze`, `export`, `run`, `sample` use the configured database and can modify it; `--output-dir` changes only export location. See the [content workflow document](docs/CONTENT_PIPELINE.md).

<a id="v31-en"></a>
### What's new in v3.1

- **1-click Low-Spec CPU profile (`Settings → Hardware & Export`):** switch between **CPU Lite** (`faster-whisper small` `cpu`/`int8`, visual OCR off, low-RAM FFmpeg chunked mix, `x264 superfast`) and **NVIDIA GPU** with one click.
- **CPU-friendly pipeline speedups:**
  - Replaced three full-track `loudnorm` analysis passes with `ebur128` + `-aac_coder fast`: benchmarked on 10 min of real dubbed audio from **45.3 s → 11.4 s (~4.0× faster)** at identical integrated loudness/true-peak (`-15.98` vs `-15.99 LUFS`, `-2.72` vs `-2.73 dBTP`).
  - Added in-process PyAV + NumPy audio fast path (`autodub/audio_fast.py`): on 300 real CapCut clips, duration probing is **9.9× faster** (4.1 ms vs 40.6 ms/clip, 0.00 ms diff) and silence trimming is **2.8× faster** (0.0 ms diff vs FFmpeg `silenceremove`), with parallel 4-thread FFmpeg chunk mixing and parallel story source cutting.
- **4-tab lightweight Video & Subtitle toolkit (inspired by CPU-friendly open-source projects):**
  - Batch video/MP3 downloader (`yt-dlp`, real 1–3 concurrency selector).
  - 4-mode cutter: equal segments, lossless range trim (*LosslessCut*-style), 320 px scene-cut splitting (*PySceneDetect*-style), and PyAV+NumPy silence removal (*Auto-Editor*-style).
  - Fast media actions: merge (lossless stream-copy with auto-normalize fallback), audio extraction (MP3/M4A/WAV/FLAC), lossless mute, and 720p/1080p MP4 compression.
  - Subtitle tools (*SubtitleEdit* / *ffsubsync*-style): SRT/VTT/ASS/TXT conversion, tag/overlap cleanup, time shift/FPS scaling, and pure-CPU FFT cross-correlation auto-sync (benchmarked on 10 min of real dubbed film with +3.45 s artificial drift: **1.16 s on CPU**, detected `-3.490 s` / 40 ms error, voiced overlap 53.5% → 81.8%).
- **Google Flow note:** the Settings **Flow** tab navigation bug is fixed and launches a normal browser instead of an automated browser (Google rejects sign-in in Playwright-driven browsers); generate clips in your regular browser and import them under *Narrated Video → Video Sources*.

<a id="v3-en"></a>
### What's new in v3.0

Launch with the root `AutoDubVN.exe` (a ~7 MB launcher built by `gui\build_exe.bat` that starts `gui/app.py` with the project venv, no console, startup errors shown as dialogs, log in `logs/app.log`). The main button now runs the **whole queue** sequentially when two or more videos are pending (failures/reviews are skipped, Cancel stops the batch); "run selected video only" keeps the old behaviour. UI cleanup: removed the non-functional profile selector and the test-data button, top bar never pushes Settings off-screen, labelled 4×2 step tabs, editing tools disabled until a video is loaded, NVIDIA fields only when NVIDIA is selected, readable CapCut voice names, a single primary action in the story wizard. Cache size scan is ~75× faster.

<a id="caption-sync"></a>
### Caption sync (2026-12-16)

After synthesis the app **analyses the final TTS clip** (trimmed and tempo-adjusted) instead of spreading captions by character count: it detects voiced spans, estimates cue boundaries by spoken syllables over voiced time only, then snaps every boundary to the nearest real breath pause with a monotonic DP that favours punctuation. Each caption appears when its phrase starts and clears at the following pause; breaths under 0.3 s keep the text on screen. Hardsub sentence splits reuse the measured per-cue anchors, and preview/chunked render use the same clock as the final export. Source-timed captions now stay up for the whole spoken interval. On 5,176 real CapCut clips 93% of comma/period boundaries landed on a measured pause, correcting the old timing by a median 157 ms (p90 357 ms). Unreadable audio falls back to syllable-proportional timing; disable with `translation.acoustic_subtitles: false`. Re-run **voice build** (CapCut reuses cached clips with `reuse_existing`) and **export** to apply.

### Translation, beautification and outputs

New default: translate complete sentences with `source_ids`, redistribute their unchanged words into cues, then quality-check flagged windows. Batches carry context on both sides, a running summary and glossary. `keep_source_timing: true` preserves display cues/clocks. Validated semantic text skips legacy cleanup. Set `semantic_translation: false` for the legacy path described below; see [SEMANTIC_PIPELINE](docs/SEMANTIC_PIPELINE.md) for configuration, caches, retries and limits.

Validation preserves cue count/index/start/end; text must be nonempty without markdown/excess whitespace. Ordered Unicode words and numbers must match exactly, allowing case/punctuation changes. Pauses over 1.4 seconds or known speaker changes are hard boundaries. Overlap preserves applied cues; word loss/repetition rolls back the window. Timeout/rate limit/bad JSON keeps pre-AI text; job cancellation propagates to the pipeline. Rules are heuristic; the “vòng → điểm” glossary needs nearby target-shooting evidence and terminology still needs review.

Semantic TTS reads groups through separate audio Segments, then pins on-screen cues to the measured voice (see [Caption sync](#caption-sync)) so `.vi.srt`/ASS follow it. Legacy TTS (`semantic_groups: false`) can change cue ends through `use_placed=True`. Fitting may accelerate/trim speech. Sync checks can report `fail` and still render: inspect reports/listen again.

CLI uses `<output.dir>/<stem>/`; GUI uses `output/<normalized stem>/`, without honoring `output.dir` like CLI; trimmed intervals get separate stems. Artifacts depend on stage:

```text
<stem>.asr.srt                  ASR before translation preparation
<stem>.src.srt                  source cues in pipeline
<stem>.vi.srt                   Vietnamese; after TTS follows spoken audio
<stem>.dich_cache.json          CLI batch cache
<stem>.translate_cache.json     GUI batch cache
<stem>.quy_trinh.log            run log
<stem>.tts_loi.txt              when TTS failures remain
<stem>.project.json             GUI state
<stem>.vietsub_dub.mp4          video; CLI suffix configurable
_tmp/                          extracted audio, clips, mix, render
```

Optional speech-map/media-clock/sync-check sidecars and thumbnails are produced. CLI deletes `_tmp` only if this invocation created it and `keep_temp` is false; existing directories are preserved. Re-running a stem may replace artifacts: back up/use separate QA output. Job history is in `data/background_jobs.json`; content uses configured SQLite storage.

### Source code and local data

This repository contains application code and user documentation. The measured pacing work includes `pacing/`, local tests and captured regression fixtures in `tests/fixtures/pacing`, and evidence documentation in `docs/PACING_ARCHITECTURE.md` and `docs/PACING_BEFORE_AFTER.md`. Other benchmarks, diagnostics and logs remain separate from application code. Personal configuration, media and generated outputs remain in Git-ignored locations.

Measured pacing uses one immutable `PacingConfig` through translation, TTS and validation: the default cap is 1.25×, soft maximum 1.35×, protected gap 0.15 s and borrowing limit 1.2 s. Edit the corresponding UI/file values once before a run, then run `run_checks.bat`; the real rerun script also checks the suite before changing translation/TTS caches. Inspect the measured values, source-preservation evidence and export gate in the pacing and acceptance reports. `scripts/pacing_comparison.py` rebuilds the before/after evidence summary. A blocked run or missing `accepted_pipeline.json` fixture remains incomplete acceptance; retain its full source clocks, measured audio and reports when adding a regression.

The 2026-10-08 [GUI/CLI configuration fix](docs/PACING_CONFIG_FIX_20261008.md) adds logged compatibility for saved legacy speed limits and speed-up disabled at 1.0×. Runtime preflight happens before media/ASR work; explicit canonical conflicts still fail. Restart the source app with `run_gui.bat` to load the update.

The subsequent [TTS resume fix and cached-audio evidence](docs/PACING_TTS_RESUME_FIX_20261008.md) binds GUI budgets/TTS to that frozen policy, stops exhausted or unchanged rebuilds, and preserves numeric tokens while removing repeated clauses. Cached audio still exposes unresolved timing constraints; passing the code checks does not constitute film acceptance.

### Troubleshooting, limitations and privacy

- **FFmpeg/paths:** check both binaries/PATH/`ffmpeg_dir`; Unicode/spaces were tested, use single-quoted YAML. Windows path-length limits still apply.
- **UnicodeEncodeError with redirected help/logs:** set `$env:PYTHONUTF8 = '1'`; batch launchers already enable UTF-8.
- **Key/timeout/rate limit:** verify provider/key/model, reduce batch size/concurrency, inspect cache/logs. Fallback does not prove another provider ran live.
- **Missing ASR model.bin:** incomplete cache; select a complete model or download through model/ASR tooling. QA encountered this with `small`, while `large-v3` performed real CPU recognition.
- **Rendering:** inspect logs, try `use_gpu: false`, verify video/audio. MP4Box is for suitable audio replacement; blur/hardsubs need encoding.
- **TTS drift/excessive speed:** inspect sync/`.tts_loi.txt`, locking/offset, text length/speed limit. Partial failure may leave silent cues; total failure stops before render.
- **SRT:** use reflow/beautify/audit then review; metrics do not prove every sentence natural or names/relationships correctly translated. Primary parser is SRT, ASS is for rendering; VTT/ASS import and automatic subtitle downloads are unverified.
- **Not fully verified:** Gemini browser, CapCut, VieNeu, Paraformer/SenseVoice/WhisperX, pyannote, live downloads, external script tool; no multi-hour/disk-exhaustion/every-stage permission stress.

Keep `config.yaml`, `.env`, cookies/profiles out of Git. Translation/beautification sends subtitles to providers; Edge/CapCut receive speech text; images/sources may use external services. ASR/VieNeu have local paths but initial models may require network access. HTTP UI binds localhost and is not an authenticated multi-user service. Inspect logs/outputs before sharing.

Contributions should preserve config/project/cache compatibility, use temporary fixtures, add regressions, run the suite and `git diff --check`; do not commit user data/QA media. **No root LICENSE exists: no project license has been declared.** Code uses FFmpeg, yt-dlp, Playwright, pywebview, FunASR, faster-whisper, Edge TTS and requirements-file dependencies; upstream licenses do not grant rights to this project itself.
