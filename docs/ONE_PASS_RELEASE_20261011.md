# Hoàn thiện luồng dựng phim — 2026-10-11

Phạm vi: hoàn tất yêu cầu tối ưu để một lần chạy tự dựng giọng, kiểm đồng bộ, xuất video và nghiệm thu. Phim kiểm chứng: `BV1Wmhj6PEDQ`, 4.124 cue nguồn, 2.164 cụm đọc, khoảng 105 phút.

## Các sửa đổi

- Planner tận dụng khoảng trống trước câu để giảm tốc độ, giữ giới hạn dịch start ±0,3 giây, tổng mượn 0,6 giây và khoảng nghỉ 0,15 giây. Không thay đồng hồ nguồn.
- Đưa thời lượng WAV sau biến đổi tempo trở lại planner. Các vòng cứu dùng số đo thực, thử những mức tốc độ đã cấu hình, không cắt lời hay suy ra thời lượng chỉ bằng phép chia.
- Lập chỉ mục số đo tempo một lần, lưu clip biến đổi trong cache và chỉ khóa những tác vụ tạo cùng một file. Giảm thao tác thừa trên toàn bộ 2.164 cụm.
- Mixer FFmpeg đặt trễ và cắt đoạn bằng cùng một mốc mẫu tuyệt đối. Trước sửa, trễ làm tròn mili giây nhưng cắt theo mẫu làm ba cụm lệch waveform khi đi qua biên 120 giây. Bài kiểm tra mới so sánh từng mẫu giữa bản ghép liền và bản nối hai mảnh, gồm cả mốc lẻ và mốc âm.
- Kiểm gain của giọng đã chuẩn hóa sau khi căn waveform. Giữ nguyên các ngưỡng kiểm tương quan, dịch thời gian và đuôi tiếng; lời thiếu, đoạn sai và đuôi mất vẫn bị chặn.
- Kiểm đồng bộ theo các cụm đọc đã đặt thực, phân biệt đệm im lặng cuối phim với mất đuôi thoại, và dùng đúng dung sai dịch start của chính sách.
- Revalidate bản dịch trong cache với glossary hiện tại, chuẩn hóa alias hợp lệ và giữ sửa tay. Kiểm nội dung trước khi tốn thời gian encode.
- Nghiệm thu AAC sau xuất được phép dùng lại số đo loudness chỉ khi format, đồng hồ và SHA-256 của **toàn bộ mẫu giải mã** đều giống bản master đã đo; nếu khác sẽ đo lại.

## Kiểm thử

- Toàn bộ pytest: **1.356 passed, 3 skipped, 531 subtests passed**, 101,09 giây.
- Toàn bộ 10 file kiểm tra giao diện JavaScript đạt.
- Python compile và `git diff --check` đạt.
- Ba cụm lỗi mixer `1826`, `2750`, `3462` sau sửa đạt tương quan >0,999999; không thiếu đuôi, dịch waveform 0 giây ở mức giải mã 16 kHz.
- Kiểm thêm **toàn bộ 2.164 cụm** trên track giọng đã ghép: tất cả đạt, tương quan thấp nhất 0,988063, dịch waveform lớn nhất 0 giây. Bằng chứng chi tiết: `_tmp/all_dub_waveforms_20261011.json`.
- Kiểm lại **toàn bộ 2.164 cụm sau chuẩn hóa âm lượng** cũng đạt, tương quan thấp nhất 0,988063, dịch waveform lớn nhất 0 giây. Bằng chứng: `_tmp/all_normalized_waveforms_20261011.json`.

## Nhịp đọc đo thực

| Chỉ số | Trước tối ưu lần này | Sau tối ưu |
|---|---:|---:|
| Cụm trên 1,5× | 10 | 1 |
| Cụm trên 1,35× | 153 | 68 |
| Cụm ≤1,15× | khoảng 73% | 82,76% |
| Tốc độ trung bình | — | 1,0863× |
| Tốc độ p95 | — | 1,3272× |
| Tràn / cắt lời | 0 / 0 | 0 / 0 |

Cụm duy nhất trên 1,5× là câu cười `Ha ha ha ha ha!` ở mốc nguồn 68,740 giây, có khung nguồn 0,133 giây; dùng mức cứu 2×. Các cụm thoại còn lại tối đa 1,5×. Tỷ lệ 90% ≤1,15× là mục tiêu mềm của cấu hình phim này, không phải tiêu chí chặn xuất.

## Nghiệm thu phim

Lệnh `scripts/recover_cached_tts.py --video BV1Wmhj6PEDQ --render` sau sửa mixer đã chạy đến cuối và trả exit code **0**. Thời gian toàn bộ lần chạy bằng cache: **2.280,586 giây**; không gọi API dịch hay TTS online. Nghiệm thu đạt, video đã được chép vào thư mục giao hàng trong `downloads/<tên phim>/`.

| Nghiệm thu bản xuất | Kết quả |
|---|---:|
| Codec / độ phân giải | H.264, 1280×720; AAC |
| Thời lượng hình | 6.283,720688 giây |
| Khung hình nguồn / xuất | 188.445 / 188.445 |
| Khoảng thoại đã kiểm | 2.164 |
| Mẫu waveform trên bản xuất | 155, gồm 15 ngẫu nhiên |
| Nhóm từng tràn đã kiểm | 93/93; 142/142 cue liên quan |
| Câu đi qua biên mixer đã kiểm | 41 |
| Tràn / cắt lời / lỗi waveform | 0 / 0 / 0 |
| Lệch thời lượng audio/video | 0,020688 giây |
| Giọng / true peak AAC | -16,00 LUFS / -2,85 dBTP |
| Glossary | 579/579 đúng; chữ nguồn lạ 0 |

Toàn bộ mẫu audio giải mã của MP4 trùng bản AAC master đã đo; SHA-256 audio: `bb9c98dcfd54076eb482243e6a03d975a272121688adf36f142702eaa20f19c7`. Kiểm source cue và cache ASR/audio nguồn giữ nguyên. Báo cáo máy: `acceptance_report.json`, `pacing_validation.json` trong thư mục phim; bằng chứng chạy: `docs/optimization_recovery_BV1Wmhj6PEDQ.json`.

Lần kiểm chứng trước khi sửa mixer đã dừng đúng ở gate waveform; sau sửa, lần chạy đầy đủ nói trên tự hoàn tất TTS, kiểm đồng bộ, render, nghiệm thu và giao file. Không bỏ qua gate hoặc hạ ngưỡng tương quan/đuôi tiếng để cho qua.

Kiểm chứng tự động xác nhận thời lượng, mốc, waveform, đuôi tiếng và glossary; không thay thế nghe đánh giá phát âm hoặc cảm giác diễn xuất. Không gọi API dịch hoặc TTS online trong lần kiểm chứng bằng cache này.
