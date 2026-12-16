# Semantic subtitle translation / Dịch phụ đề theo câu

## Tiếng Việt

Luồng dịch của CLI và GUI, cả API lẫn Gemini browser, mặc định dùng semantic pipeline khi truyền `translation_cfg`. Hàm thư viện gọi không có cấu hình vẫn giữ hợp đồng cũ. Luồng sửa nguồn đã là tiếng Việt trong browser vẫn dùng proofreading cũ.

1. Đọc cue nguồn và chia nhóm theo khoảng nghỉ (`max_group_gap_ms`, mặc định 1400), speaker đã biết, `hard_boundary` hoặc scene/chapter đã có metadata. Dấu câu ASR Trung đơn lẻ không đủ để kết luận hết ý: dữ liệu thực có `整。 / 晚`. Không tự đoán người nói/cảnh từ SRT.
2. API mặc định 4 worker, lô bắt đầu 30 cue và thích nghi đến 50; browser dùng 1 worker. Ngữ cảnh thường tối đa 10 cue trước/sau, sửa lỗi riêng một cue dùng đúng 2 cue mỗi phía. Cue đã đạt không được gửi lại, kể cả khi thay model hoặc chế độ nhanh.
3. Prompt A trả `cues` với đúng một `text_vi` cho mỗi `id` nguồn. Đọc cả ngữ cảnh để hiểu mảnh câu; cue tiếp nối không tự thêm dấu kết câu/viết hoa. Validator yêu cầu phủ đúng target, đúng thứ tự, không lặp/ngoài context; kiểm tra chữ số, tên đã khóa và chữ Trung ngoài glossary. Cache cũ có `source_ids` vẫn được kiểm tra và đọc lại.
4. Căn chữ Việt bằng bộ chia cục bộ trước; chỉ gọi prompt B nếu không thể chia an toàn. Validator kiểm tra id/start/end/text và chuỗi từ Unicode/số **theo từng câu**, không chỉ toàn batch. Tên glossary nhiều từ phải nằm trọn trong một cue. Không chèn/bỏ từ để lấp cue rỗng.
5. Prompt C (vi_beautify auto/true) chỉ nhận câu còn ngắt đáng ngờ; mặc định tắt để khỏi thêm lượt API. Mỗi cue chỉ có một chủ sở hữu. Có source Trung và glossary. C chỉ được đổi dấu câu/hoa thường hoặc chuyển từ; lỗi nghĩa/tên/xưng hô được ghi warning, không tự viết lại. Kết quả lỗi giữ bản B.
6. TTS tạo Segment âm thanh riêng theo câu/nhóm. Audio dùng strict fitting, không tràn ra ngoài end nhóm. Sau khi đo clip thật, mốc phụ đề hiển thị được gắn lại theo `[placed_start, placed_start+voice_duration]` của cụm, chia theo độ dài chữ Việt — không giữ khoảng nghỉ pack Trung trong cụm. Voice/speaker khác hoặc ranh cứng tách nhóm. Với SRT cũ không có metadata, nhóm được suy ra bảo thủ từ dấu câu/khoảng nghỉ hiện có. ASS burn-in dùng đúng cửa sổ giọng, không cắt theo `read_cps`.

Giới hạn CPS/số ký tự là mục tiêu mềm: không bỏ nghĩa để ép vừa. Còn câu dài được ghi `reading_speed`. Khi bật `tts.natural_pacing`, tốc độ bị giới hạn bởi `natural_max_speed` (mặc định 1,1); câu không vừa thời gian sẽ dừng trước ghép/xuất và lưu báo cáo để chỉnh lời, không cắt mất từ. Giữ timeline không chứng minh từng từ khớp môi; chưa có forced alignment trong nhóm.

Tùy chọn rõ ràng **Giữ nguyên lời và mốc · tự tăng tốc khi cần** (`tts.fit_full_text: true`) ưu tiên giữ toàn bộ lời và đồng hồ nguồn. Chỉ cụm thiếu thời gian được tăng tốc đủ để vừa; không áp trần 1,1 và không cắt đuôi. Clip được đo lại sau atempo, tăng tốc bổ sung nếu có sai số, lỗi xử lý vẫn dừng để giữ clip nguồn. Mảnh nối cực ngắn chỉ ghép vào đơn vị đọc, không đổi cue nguồn/Việt. Clip CapCut tái dùng theo nội dung/giọng/tốc độ, không theo vị trí; clip chuẩn hóa có cache theo file nguồn. Câu có khung chỉ vài chục mili giây có thể phải đọc rất nhanh. Báo cáo TTS có phân trang/tìm kiếm, mở đúng cue để sửa tay và được phục hồi sau restart khi đầu vào còn khớp.

### Cấu hình và cache

Các khóa có chú thích trong [config.example.yaml](../config.example.yaml). Không cần thay key/provider để bật đường đi mới. Các cài đặt quan trọng:

```yaml
translation:
  semantic_translation: true
  keep_source_timing: true
  semantic_workers: 4
  semantic_batch_cues: 30
  semantic_batch_max_cues: 50
  semantic_batch_seconds: 60
  semantic_context_cues: 10
  semantic_run_attempts: 3
  semantic_total_attempts: 4
  semantic_error_threshold: 0.02
  semantic_han_residue_mode: han_viet
  semantic_group_max_cues: 6
  semantic_group_max_seconds: 20
  max_group_gap_ms: 1400
  name_policy: han_viet  # han_viet | pinyin | keep_source
  glossary:
    "七月": {vi: "Thất Nguyệt", type: person, locked: true}
  glossary_path: ""     # JSON glossary series chỉ đọc
  browser_model: "selected-in-browser"
  vi_beautify: false
tts:
  semantic_groups: true
```

`tts.semantic_groups` mặc định theo `translation.semantic_translation`; đặt false để đọc từng cue. Đặt cả hai false để dùng lại cách dịch/đọc cũ. `keep_source_timing` giữ cue sau bước chuẩn bị nguồn; tránh các lựa chọn gộp/chia nguồn nếu cần giữ nguyên cue SRT đầu vào.

Nút **Chạy dịch** của GUI luôn đi qua checkpoint từng cue, kể cả đã có SRT Việt. Không xóa phụ đề gốc. Nút **Dịch lại toàn bộ** có xác nhận tốn token, xóa cache/glossary/bản AI của đúng video hoặc đoạn đang chọn; giữ lời người sửa. `reuse_existing` chỉ giữ cách dùng SRT trực tiếp trong nhánh dịch cũ (`semantic_translation: false`).

Tên mới confidence dưới 0,9 hoặc `needs_review=true` không được khóa. Glossary đã lưu có ưu tiên và chỉ bổ sung tên mới; cấu hình/file glossary dùng chung chỉ thêm mục chưa có. Chương trình không tự sửa file glossary series. Một tên giữ chữ Trung có thể cần người duyệt cách phát âm trước TTS.

Với cache gốc `C` (`<stem>.dich_cache.json` của CLI hoặc `<stem>.translate_cache.json` của GUI):

- `<stem>.dich_cache.jsonl`: journal nối thêm trong output video, flush/fsync sau mỗi lô. Khóa SHA1 của câu gốc sau NFKC + trim + gộp khoảng trắng; không có ID/index, model, prompt, glossary, build hay session. Mỗi bản ghi có nguồn, lời Việt, `ok|warning|failed`, attempts, model, thời điểm và dấu người sửa. Câu nguồn trùng chia sẻ kết quả. Compact ghi file tạm rồi replace nguyên tử; startup không xóa.
- `<stem>.glossary.json`: nạp lại và chỉ bổ sung. Chỉ trích AI khi chưa có file; reset rõ ràng mới cho trích lại.
- `<stem>.translation_review.json`: cue cảnh báo/mốc/nguồn/lời/lý do, tỷ lệ lỗi và ngưỡng. UI sửa tay ghi `human`; AI không ghi đè. Người sửa được giữ khi đổi đoạn cắt và reset cache.
- Snapshot `<stem>.dich_cache.json` cũ được nhập theo `source_text`. SRT Việt/sidecar, project JSON, legacy aligned JSON và log có nguồn/mốc kèm lời Việt được dùng làm seed qua gate cục bộ. Ưu tiên nội dung; nguồn đổi chữ dùng start/end trong 50 ms. Hệ số đã lưu chỉ dùng để so mốc, không đổi đồng hồ nguồn. Loại trường hợp khớp nguồn mơ hồ; không ghép mù theo index.
- `C.semantic-cues.json`: metadata quyền sở hữu câu. Cờ cảnh báo chỉ phục hồi khi lời Việt của chính cue vẫn trùng.

Lệnh chỉ đọc để giải thích cache (5 cue mẫu mặc định):

```powershell
venv\Scripts\python.exe -X utf8 scripts\explain_translation_cache.py --video BV1cee46eEop --ids 1,100,1000,4732,5484
```

Log nạp có dạng `Nạp cache: X đạt từ cache, Y từ bản dịch cũ, Z cần dịch, W cảnh báo`. Z=0 không gọi dịch vụ AI, kể cả rút ngắn/beautify tên đã đạt.

API semantic không tự chuyển Gemini/NVIDIA sang model khác, để cache phản ánh model đã yêu cầu. Browser cần đổi `browser_model` khi người dùng đổi model trên web; app không tự xác minh tên model đang chọn. Browser tạo chat mới sau số request `reset_every`, mỗi request đã có context/glossary cần thiết.

`translation.semantic_compact_api: true` mặc định yêu cầu map `{"id":"bản dịch"}` cho API; vẫn nhận schema object/pair cũ qua cùng validator. Browser giữ schema object và một worker. API mặc định 4 worker, gặp 429/timeout giảm số yêu cầu đồng thời và backoff lũy thừa. Lô bắt đầu 30, ổn định tăng đến 50, lỗi giảm một nửa; JSON bị cắt chỉ chia phần còn thiếu của lô đó.

Trong lô trả thiếu/lỗi, giữ từng cue đã đạt và sửa riêng cue lỗi với ±2 cue ngữ cảnh. Tối đa 3 lần gửi mỗi cue mỗi lượt và tổng 4 lần tự động qua restart, gồm retry vận chuyển; ghi attempts trước khi gửi. Prompt sửa có lần thử, câu trả lời trước, lỗi và chữ còn sót. JSON hỏng/cắt chỉ chia phần còn thiếu của lô đó. Parser một cue nhận map/object đơn/mảng đơn/chuỗi thuần qua cùng gate.

Sửa cục bộ trước/sau gọi AI: đồng nhất giản/phồn, thay thuật ngữ/glossary, chèn tên đã khóa, phiên âm chữ lẻ từ bảng Hán-Việt (hoặc xóa theo cấu hình). Sau hết thử, lời chưa đầy đủ có thể được phiên âm/đánh dấu phần chưa dịch, giữ số nguồn và ghi warning. Không tự gọi lại warning ở lần bấm sau. UI có **Thử lại cue này**, sửa tay và **Tiếp tục dù còn cảnh báo**. Lỗi/cảnh báo vượt 2% vẫn chặn TTS/render; sửa tay để giảm tỷ lệ. Sửa cục bộ không chứng minh đúng nghĩa; lời có đánh dấu chưa dịch phải được người dùng xem lại.

Thông báo đúng số cue đạt và cảnh báo, ví dụ `Đã dịch 5483/5484, 1 cue cảnh báo (4732), có thể tiếp tục`. Lỗi vận chuyển/đĩa dừng với cache đã lưu, không mở retry semantic nhân lên. Log lô có tốc độ/ETA và tổng phản hồi mỗi 10 lô.

Nhánh tự dịch lại chữ Trung trước TTS cũng giữ phần đã đạt và dừng ngay khi provider hết lượt sửa; không mở thêm vòng dịch mới cho các ID này. Lệnh huỷ được truyền ra ngoài ngay thay vì bị coi là lỗi dịch để thử lại.

### Kiểm chứng

OCR CPU dùng các ONNX session riêng cho từng worker và tắt vòng chờ chủ động của pool thread, để CPU có thời gian cấp dữ liệu cho nhận dạng GPU. Giữ nguyên mô hình, số thread thực thi, provider và các ngưỡng OCR. Thử bốn lượt nhận dạng/OCR đồng thời trên mẫu 96 giây giảm trung bình 10,65 xuống 9,22 giây (khoảng 13%), với cùng chữ, mốc token và độ tin cậy OCR. Kiểm tra luồng ASR đầy đủ riêng tạo cùng 61 cue và mốc thời gian. Đây là phép đo mẫu trên RTX 3060/i5-13400F, không phải cam kết thời gian cho cả video.

Nhịp hiển thị Trung dùng packer theo từ; thuật toán, giới hạn và lệnh replay ở
[CAPCUT_CAPTIONS.md](CAPCUT_CAPTIONS.md). Nếu chữ/mốc mâu thuẫn khiến pack chưa
đầy đủ, CLI/GUI lưu bằng chứng và dừng trước dịch/TTS để duyệt nguồn.

Validator token bảo đảm bảo toàn nội dung sau bước dịch Việt, không chứng minh đúng nghĩa Trung–Việt. Các thử nghiệm API đã gặp lỗi schema, chữ Trung sót và timeout; chưa xác nhận chất lượng ngang CapCut. Đọc/nghe so nguồn trước khi render toàn bộ video. Packer và công cụ đối chiếu file vàng được cải tiến riêng; không sửa nghĩa nguồn bằng cách đổi điểm ngắt.

## English

Configured CLI/GUI API and Gemini browser translation now use a sentence-first pipeline by default. Calls without `translation_cfg` retain the legacy contract; Vietnamese browser proofreading is unchanged. Source groups respect known speakers, pauses, explicit boundaries and supplied scene/chapter metadata. Chinese ASR punctuation alone is soft because it can occur inside a word. No speaker/scene inference is performed.

The coordinator uses four API workers and adaptive 30–50 cue batches, with ten context cues per side for ordinary translation and two for single-cue repair. Browser remains serial. IDs, clocks, source digits and glossary names pass local gates; accepted results are persisted immediately and never sent for another AI polish pass. Malformed/truncated batches split only their unresolved targets.

TTS builds separate sentence/group audio segments, strictly fitted to group intervals. After the fitted clip is measured, display cues are retimed onto that spoken interval by Vietnamese character share so on-screen captions follow the voice instead of leftover Chinese screen-pack gaps. Voice changes and hard boundaries split groups. Old SRT files without metadata use conservative punctuation/pause grouping. Fitting can still accelerate/trim overlong speech; intra-group word alignment remains a character-share estimate, not a forced-alignment model. CPS/line-length targets are soft, never permission to drop words.

The YAML example above lists the controls. Set `semantic_translation` and `tts.semantic_groups` false for legacy translation/speech. Name policies are `han_viet`, `pinyin`, `keep_source`. Only explicit `keep_source` permits reviewed Chinese names; other policies require Vietnamese text. Confident suggestions can lock, and persisted locked entries take priority. Shared glossary files are read-only; configuration adds missing entries. Retained Chinese names may require pronunciation review before TTS.

The GUI Translate action resumes the per-cue checkpoint even when a VI SRT exists. A separate confirmed reset clears translation artifacts for the selected video/span. Direct VI SRT reuse is retained for the legacy non-semantic branch.

Per-source results live in `<stem>.dich_cache.jsonl` with append/flush/fsync and atomic compaction. SHA1 keys contain only NFKC-normalized source text with collapsed whitespace; model is metadata. Existing JSON/SRT/project/log translations seed locally by source or unambiguous clocks within 50 ms, using saved scale metadata where available. Manual edits survive reset and model/span changes. Glossary is reused without another AI prepass. Attempts persist with defaults of three per run and four total; exhausted cues become review warnings. Warnings within the 2% threshold can continue, and explicit single-cue retry is the only automatic-budget override. Local transliteration or missing-content markers are not evidence of semantic fidelity.

Token equivalence proves preservation only between Vietnamese translation and redistribution. It cannot prove cross-language fidelity; ID/digit/schema checks are necessary but insufficient, and selective quality windows do not cover every semantic error. Live API probes have encountered schema errors, untranslated Chinese and timeouts; CapCut-level quality has not been verified.
