"""Bộ giọng đối thủ YouTube (Kể chuyện · Truyện ma · Review phim · Reup) & Studio Voice EQ.

Tổng hợp trực tiếp các cấu hình giọng đọc phổ biến nhất trên các kênh YouTube / TikTok
Việt Nam (đều chạy ngay 100% miễn phí bằng CapCut TTS hoặc Edge TTS, không cần API key),
kèm bộ lọc EQ phòng thu FFmpeg để tạo đúng màu âm trầm ma mị / ấm đêm khuya / sắc nét review.
"""
from __future__ import annotations

import os
from typing import Dict, List, Optional

from ..utils import log, run
from ..video.common import media_temp_path

# ---------------------------------------------------------------------------
# 1. Studio Voice EQ Mastering (FFmpeg filter chains)
# ---------------------------------------------------------------------------

VOICE_EQ_PROFILES: Dict[str, Dict[str, str]] = {
    "none": {
        "id": "none",
        "name": "Giữ nguyên giọng gốc",
        "short": "Nguyên bản",
        "description": "Không thêm hiệu ứng EQ hay vang.",
        "filter": "",
    },
    "truyen_ma": {
        "id": "truyen_ma",
        "name": "👻 Radio Truyện Ma Đêm Khuya (Trầm · Vang Nhẹ)",
        "short": "Radio Truyện Ma",
        "description": "Tăng dải trầm ấm 135Hz, làm dịu âm chói 5kHz, thêm vang nhẹ phòng tối kiểu Canh Ba / Đình Soạn.",
        "filter": (
            "highpass=f=55,"
            "equalizer=f=135:width_type=o:width=1.4:g=3.6,"
            "equalizer=f=320:width_type=o:width=1.2:g=-1.4,"
            "equalizer=f=5200:width_type=o:width=1.5:g=-2.6,"
            "aecho=0.88:0.75:26:0.11,"
            "acompressor=threshold=-20dB:ratio=2.8:attack=15:release=180:makeup=2"
        ),
    },
    "dem_khuya": {
        "id": "dem_khuya",
        "name": "🌙 Kể Chuyện Đêm Khuya 45+ (Ấm Mượt · Dễ Ngủ)",
        "short": "Đêm Khuya Ấm Mượt",
        "description": "Làm ấm giọng kể, giảm gắt dải 4.8kHz để khán giả 45+ nghe 1–2 tiếng trước khi ngủ không mệt tai.",
        "filter": (
            "highpass=f=65,"
            "equalizer=f=170:width_type=o:width=1.5:g=2.5,"
            "equalizer=f=4800:width_type=o:width=1.6:g=-2.8,"
            "acompressor=threshold=-20dB:ratio=2.4:attack=18:release=200:makeup=1.5"
        ),
    },
    "review_phim": {
        "id": "review_phim",
        "name": "🎬 Review Phim / Reup (Trong Rõ · Nổi Giọng)",
        "short": "Review Phim Sắc Nét",
        "description": "Cắt ù nền dưới 85Hz, đẩy độ sáng 2.8kHz + nén nhẹ giúp lời thoại cắt xuyên qua nhạc nền phim cực rõ.",
        "filter": (
            "highpass=f=85,"
            "equalizer=f=220:width_type=o:width=1.2:g=-1.2,"
            "equalizer=f=2800:width_type=o:width=1.3:g=3.0,"
            "equalizer=f=7500:width_type=o:width=1.5:g=1.4,"
            "acompressor=threshold=-18dB:ratio=3.2:attack=8:release=120:makeup=2.2"
        ),
    },
    "studio": {
        "id": "studio",
        "name": "🎙 MC Phòng Thu / Phóng Sự (Cân Bằng)",
        "short": "MC Phòng Thu",
        "description": "Chất âm phát thanh viên cân bằng, chắc tiếng cho kênh giải mã bí ẩn, hồ sơ vụ án, lịch sử.",
        "filter": (
            "highpass=f=75,"
            "equalizer=f=160:width_type=o:width=1.3:g=1.8,"
            "equalizer=f=2500:width_type=o:width=1.4:g=2.0,"
            "acompressor=threshold=-19dB:ratio=2.8:attack=10:release=150:makeup=1.8"
        ),
    },
    "ho_so_mat": {
        "id": "ho_so_mat",
        "name": "📁 Hồ Sơ Tuyệt Mật 1978 (Băng Ghi Âm · Phòng Kín Lạnh)",
        "short": "Hồ Sơ Mật 1978",
        "description": "Chất âm băng ghi âm giải mật 1978 / SCP: nén chắc giọng, cắt chói >5.6kHz kiểu băng từ cổ, đẩy trầm lạnh + vang ngắn phòng lưu trữ.",
        "filter": (
            "highpass=f=110,"
            "lowpass=f=5600,"
            "equalizer=f=190:width_type=o:width=1.3:g=2.8,"
            "equalizer=f=2200:width_type=o:width=1.4:g=2.4,"
            "aecho=0.86:0.72:19:0.08,"
            "acompressor=threshold=-20dB:ratio=3.4:attack=10:release=140:makeup=2.2"
        ),
    },
}


def voice_eq_catalog() -> List[Dict[str, str]]:
    return [
        {k: v for k, v in item.items() if k != "filter"}
        for item in VOICE_EQ_PROFILES.values()
    ]


def get_voice_eq_filter(eq_id: Optional[str]) -> str:
    key = str(eq_id or "none").strip().lower()
    return str((VOICE_EQ_PROFILES.get(key) or VOICE_EQ_PROFILES["none"]).get("filter") or "")


def apply_voice_eq(in_path: str, out_path: str, eq_id: Optional[str]) -> str:
    """Apply Studio Voice EQ profile to *in_path* via FFmpeg without cutting duration.

    Supports in-place processing (``in_path == out_path``) safely via atomic replace.
    Returns *out_path* if processed, otherwise *in_path*.
    """
    flt = get_voice_eq_filter(eq_id)
    if not flt or not in_path or not os.path.isfile(in_path):
        return in_path

    ext = os.path.splitext(out_path)[1].lower() or ".mp3"
    tmp_path = media_temp_path(out_path)
    codec_args = (
        ["-c:a", "libmp3lame", "-b:a", "192k"]
        if ext == ".mp3"
        else ["-c:a", "aac", "-b:a", "192k"]
        if ext in {".m4a", ".aac"}
        else ["-c:a", "pcm_s16le"]
    )
    try:
        run(
            [
                "ffmpeg", "-y", "-hide_banner", "-nostdin",
                "-i", in_path,
                "-af", flt,
                "-ar", "48000",
                *codec_args,
                tmp_path,
            ],
            check=True,
            quiet=True,
            timeout=600,
        )
        if os.path.isfile(tmp_path) and os.path.getsize(tmp_path) > 512:
            os.replace(tmp_path, out_path)
            return out_path
    except Exception as exc:
        log(f"Áp dụng Voice EQ '{eq_id}' lỗi ({str(exc)[:140]}); giữ nguyên âm thanh gốc.", "warn")
        if os.path.isfile(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    return in_path


# ---------------------------------------------------------------------------
# 2. YouTube Competitor Voice Presets (Storytelling + Reup / Review Phim)
# ---------------------------------------------------------------------------

COMPETITOR_VOICE_PRESETS: List[Dict[str, str]] = [
    # --- Kể chuyện / Truyện ma / Tâm sự ---
    {
        "id": "canh_ba_horror",
        "category": "story",
        "badge": "HOT #1 TRUYỆN MA",
        "name": "👻 Truyện Ma Đêm Khuya · Canh Ba",
        "competitors": "Canh Ba Kể Chuyện Ma · Hẻm Truyện Ma · Truyện Ma Làng Quê",
        "description": "Giọng Nam Trầm BigTTS nhịp chậm -8% + EQ Radio đêm khuya trầm ấm, vang nhẹ rùng rợn.",
        "engine": "capcut",
        "voice": "multi_male_felipe_uranus_bigtts",
        "pitch": "+0Hz",
        "rate": "-8%",
        "voice_eq": "truyen_ma",
        "sample": "Đêm ba mươi tháng chạp, gió lùa qua rặng tre đầu làng nghe lạnh buốt sống lưng. Trên mâm tro dưới bàn thờ bỗng hiện ra một hàng dấu chân nhỏ xíu.",
    },
    {
        "id": "goc_mit_45plus",
        "category": "story",
        "badge": "HOT #1 TÂM SỰ 45+",
        "name": "🌙 Kể Chuyện Đêm Khuya · Gốc Mít 45+",
        "competitors": "Gốc Mít Kể Chuyện · Tâm Sự Tuổi Già · Đọc Truyện Đêm Khuya",
        "description": "Giọng Nữ Phổ Thông mộc mạc, nhịp -5% + EQ ấm mượt cắt chói, khán giả 45+ nghe 2 tiếng không mỏi tai.",
        "engine": "capcut",
        "voice": "vi_female_huong",
        "pitch": "+0Hz",
        "rate": "-5%",
        "voice_eq": "dem_khuya",
        "sample": "Mười năm trước, bà đuổi con dâu ra khỏi nhà giữa đêm mưa chỉ vì tin lời hàng xóm. Đến hôm nay cầm tờ giấy nợ trên bàn gỗ cũ, nước mắt bà mới trào ra.",
    },
    {
        "id": "tam_su_gia_dinh",
        "category": "story",
        "badge": "GIA ĐÌNH · CẢM XÚC",
        "name": "💛 Mẹ Chồng Nàng Dâu · Tâm Sự Thầm Kín",
        "competitors": "Truyện Ngắn Gia Đình · Tâm Sự Vợ Chồng · Nhân Quả Đời Thường",
        "description": "Giọng Nữ Ngọt Ngào truyền cảm, giàu cảm xúc ở đoạn cao trào và đoạn khóc nghẹn.",
        "engine": "capcut",
        "voice": "BV421_vivn_streaming",
        "pitch": "+0Hz",
        "rate": "-4%",
        "voice_eq": "dem_khuya",
        "sample": "Đêm đó cả xóm đều đã tắt đèn, chỉ còn căn bếp nhỏ nhà bà Tư vẫn le lói ánh lửa vàng. Con dâu lặng lẽ đặt bát cháo nóng xuống bàn rồi quay đi.",
    },
    {
        "id": "chuyen_lang_que",
        "category": "story",
        "badge": "LÀNG QUÊ · MIỀN NAM",
        "name": "🌾 Chuyện Làng Quê · Giọng Ấm Miền Nam",
        "competitors": "Chuyện Ông Bà Kể · Truyện Dân Gian Miền Tây · Chuyện Quê Xưa",
        "description": "Giọng Mai trầm ấm, gần gũi kiểu người thân ngồi kể chuyện đêm bên hiên nhà.",
        "engine": "capcut",
        "voice": "BV562_streaming",
        "pitch": "+0Hz",
        "rate": "-5%",
        "voice_eq": "dem_khuya",
        "sample": "Hồi xưa xóm Cồn Gió tối tới là vắng tanh, ngoài sông chỉ nghe tiếng mái chèo khua nước đều đều dưới ánh đèn dầu leo lét.",
    },
    {
        "id": "kiem_hiep_huyen_huyen",
        "category": "story",
        "badge": "TIÊN HIỆP · SỬ THI",
        "name": "⚔️ Truyện Tiên Hiệp · Kiếm Hiệp (Nam Uy Lực)",
        "competitors": "Audio Tiên Hiệp · Huyền Huyễn · Trọng Sinh · Cổ Trang",
        "description": "Giọng Nam Trầm Mạnh (Alex Đại Đế) có lực và khí thế, cực hợp các pha giao đấu và tu luyện.",
        "engine": "capcut",
        "voice": "BV560_streaming",
        "pitch": "+0Hz",
        "rate": "+4%",
        "voice_eq": "truyen_ma",
        "sample": "Giữa đỉnh núi mây mù cuồn cuộn, thanh cổ kiếm bỗng rung lên từng hồi chấn động cả bầu trời đêm.",
    },
    {
        "id": "ho_so_mat_vieneu",
        "category": "story",
        "badge": "MỚI · HỒ SƠ 1978",
        "name": "📁 Hồ Sơ Tuyệt Mật 1978 · VieNeu Minh Đức (Giọng Thật)",
        "competitors": "Project Aurora 1978 · SCP Giải Mật · Hồ Sơ Dị Thường · Analog Horror",
        "description": "Giọng nam tin tức người thật VieNeu-TTS (Minh Đức) nhịp -5% + EQ băng ghi âm giải mật 1978, cực có uy tín và rợn lạnh.",
        "engine": "vieneu",
        "voice": "Minh Đức",
        "pitch": "+0Hz",
        "rate": "-5%",
        "voice_eq": "ho_so_mat",
        "sample": "Hồ sơ giải mật số bảy tám A. Cơ sở mẫu vật sinh học Nam Cực. Toàn bộ dữ liệu ghi hình sau hai giờ sáng ngày mười hai tháng mười một năm một chín bảy tám đã bị niêm phong tuyệt đối.",
    },
    {
        "id": "edge_horror_fast",
        "category": "story",
        "badge": "SIÊU NHANH · 2 GIỜ",
        "name": "⚡ Truyện Ma Siêu Nhanh (Edge Nam Trầm -12Hz)",
        "competitors": "Sách Nói Dài 1–3 Giờ · Xuất Tốc Độ Cao Không Giới Hạn",
        "description": "Edge Nam Minh hạ cao độ -12Hz + EQ Radio truyện ma; tổng hợp cực nhanh cho truyện dài hàng vạn chữ.",
        "engine": "edge",
        "voice": "vi-VN-NamMinhNeural|-12Hz",
        "pitch": "-12Hz",
        "rate": "-6%",
        "voice_eq": "truyen_ma",
        "sample": "Đêm ba mươi tháng chạp, tiếng gõ cửa vang lên đúng ba nhịp khô khốc giữa con hẻm không một bóng người.",
    },

    # --- Reup / Review Phim / Shorts / Giải Mã ---
    {
        "id": "review_ban_mai",
        "category": "reup",
        "badge": "HOT #1 REVIEW PHIM",
        "name": "🎬 Review Phim Quốc Dân · Kiểu Ban Mai",
        "competitors": "Review Phim Hay · Tóm Tắt Phim Chiếu Rạp · Phim Trung Dài Tập",
        "description": "Giọng Ban Mai BigTTS sáng rõ, tròn chữ kiểu FPT Ban Mai huyền thoại, tốc độ +8% cuốn hút liên tục.",
        "engine": "capcut",
        "voice": "multi_female_yangguangnv_uranus_bigtts",
        "pitch": "+0Hz",
        "rate": "+8%",
        "voice_eq": "review_phim",
        "sample": "Chàng trai này tưởng mình chỉ nhặt được một chiếc đồng hồ cũ, nào ngờ vừa bấm nút thì cả thành phố xung quanh bỗng đứng yên.",
    },
    {
        "id": "review_drama_nu",
        "category": "reup",
        "badge": "DRAMA · CUNG ĐẤU",
        "name": "🔥 Review Phim Drama · Kịch Tính Sắc Sảo",
        "competitors": "Review Phim Ngôn Tình · Báo Thù · Phim Tâm Lý Tội Phạm",
        "description": "Giọng Nữ Review Phim BigTTS sắc nét, nhấn nhá plot twist cực cuốn cho phim kịch tính.",
        "engine": "capcut",
        "voice": "multi_female_richgirl_uranus_bigtts",
        "pitch": "+0Hz",
        "rate": "+8%",
        "voice_eq": "review_phim",
        "sample": "Cô gái mỉm cười rót chén trà cho mẹ chồng, nhưng không ai biết suốt ba năm qua cô đã âm thầm thu thập đủ mọi bằng chứng.",
    },
    {
        "id": "review_phim_dien_anh",
        "category": "reup",
        "badge": "BOM TẤN · SCI-FI",
        "name": "🎥 Thuyết Minh Phim Điện Ảnh · Bom Tấn",
        "competitors": "Tóm Tắt Phim Khoa Học Viễn Tưởng · Hành Động · Sinh Tồn",
        "description": "Giọng Review Phim 3 dày dặn, sang trọng và có khí thế cho các bộ phim điện ảnh lớn.",
        "engine": "capcut",
        "voice": "multi_female_daqi_uranus_bigtts",
        "pitch": "+0Hz",
        "rate": "+6%",
        "voice_eq": "review_phim",
        "sample": "Năm hai nghìn năm trăm, toàn bộ nhân loại buộc phải sống dưới lòng đất sau thảm họa mặt trời đen kéo dài suốt một thế kỷ.",
    },
    {
        "id": "reup_nam_tu_tin",
        "category": "reup",
        "badge": "HOT #1 NAM REUP",
        "name": "⚡ Reup Phim Hành Động / Tokusatsu (Nam Tự Tin)",
        "competitors": "Reup Bilibili · Kamen Rider / Siêu Nhân · Review Anime Hành Động",
        "description": "Thanh Niên Tự Tin tốc độ +8% + EQ rõ giọng — cực hợp lồng tiếng phim hành động, võ thuật, anime nam.",
        "engine": "capcut",
        "voice": "BV075_streaming",
        "pitch": "+0Hz",
        "rate": "+8%",
        "voice_eq": "review_phim",
        "sample": "Đúng lúc con quái vật chuẩn bị tung đòn kết liễu, thanh niên áo đen rút thắt lưng biến hình khiến cả chiến trường vỡ òa.",
    },
    {
        "id": "reup_shorts_tiktok",
        "category": "reup",
        "badge": "HOT #1 TIKTOK / SHORTS",
        "name": "🚀 Reup TikTok · Shorts · Anime (Hoạt Ngôn)",
        "competitors": "TikTok Review 60s · YouTube Shorts · Reels Hài Hước / Đời Sống",
        "description": "Cô Gái Hoạt Ngôn nhịp nhanh +12% — chất giọng quốc dân giữ chân người xem ngay 3 giây đầu.",
        "engine": "capcut",
        "voice": "BV074_streaming",
        "pitch": "+0Hz",
        "rate": "+12%",
        "voice_eq": "review_phim",
        "sample": "Khoan đã đừng lướt qua! Bạn sẽ không tin nổi thứ người đàn ông này tìm thấy phía sau bức tường gạch cũ đâu.",
    },
    {
        "id": "giai_ma_bi_an",
        "category": "reup",
        "badge": "KỲ ÁN · TÀI LIỆU",
        "name": "🔎 Giải Mã Bí Ẩn · Hồ Sơ Vụ Án · Lịch Sử",
        "competitors": "Hồ Sơ Vụ Án · Bí Ẩn Thế Giới · Phóng Sự Tài Liệu",
        "description": "Giọng Nam Bản Tin đĩnh đạc + EQ MC phòng thu, tạo độ tin cậy cao cho kênh kiến thức và kỳ án.",
        "engine": "capcut",
        "voice": "multi_female_xinwenjieshuo_uranus_bigtts",
        "pitch": "+0Hz",
        "rate": "+2%",
        "voice_eq": "studio",
        "sample": "Hồ sơ vụ mất tích năm một nghìn chín trăm chín mươi tư đến nay vẫn còn ba chi tiết chưa từng được công bố.",
    },
    {
        "id": "ho_so_mat_1978",
        "category": "reup",
        "badge": "MỚI · HỒ SƠ 1978",
        "name": "📁 Hồ Sơ Tuyệt Mật 1978 · Nam Trầm Lạnh (SCP / Nam Cực)",
        "competitors": "Project Aurora 1978 · Found Footage 1970s · SCP · Bí Ẩn Đáy Biển",
        "description": "Giọng Nam Trầm BigTTS nhịp chậm -6% + EQ băng ghi âm giải mật 1978, lý tưởng để lồng tiếng hoặc thuyết minh hồ sơ mật.",
        "engine": "capcut",
        "voice": "multi_male_felipe_uranus_bigtts",
        "pitch": "+0Hz",
        "rate": "-6%",
        "voice_eq": "ho_so_mat",
        "sample": "Cuộn băng này được thu hồi từ trạm tiền tiêu khu vực mười hai tại Nam Cực năm một chín bảy tám. Những gì xuất hiện phía sau lớp băng dày hai cây số không tồn tại trong bất kỳ sách sinh học nào.",
    },
]


def list_competitor_presets(category: str = "") -> List[Dict[str, str]]:
    cat = str(category or "").strip().lower()
    if cat in {"story", "reup"}:
        return [dict(p) for p in COMPETITOR_VOICE_PRESETS if p["category"] == cat]
    return [dict(p) for p in COMPETITOR_VOICE_PRESETS]


def get_competitor_preset(preset_id: str) -> Optional[Dict[str, str]]:
    wanted = str(preset_id or "").strip().lower()
    for p in COMPETITOR_VOICE_PRESETS:
        if p["id"] == wanted:
            return dict(p)
    return None


# Enriched Vietnamese niche metadata + display sort order for CapCut voices
CAPCUT_VOICE_NICHE: Dict[str, tuple[int, str]] = {
    "multi_male_felipe_uranus_bigtts": (1, "Truyện ma · Đêm khuya · Canh Ba"),
    "vi_female_huong": (2, "Kể chuyện đêm khuya 45+ · Gốc Mít"),
    "BV421_vivn_streaming": (3, "Tâm sự gia đình · Truyền cảm"),
    "BV562_streaming": (4, "Chuyện làng quê · Ấm miền Nam"),
    "multi_female_yangguangnv_uranus_bigtts": (5, "Review phim quốc dân · Kiểu FPT Ban Mai"),
    "multi_female_richgirl_uranus_bigtts": (6, "Review phim drama · Kịch tính"),
    "BV075_streaming": (7, "Reup hành động · Nam tự tin"),
    "BV074_streaming": (8, "TikTok / Shorts · Nữ hoạt ngôn"),
    "multi_female_daqi_uranus_bigtts": (9, "Thuyết minh phim điện ảnh"),
    "multi_female_xyf04auto_uranus_bigtts": (10, "Review phim tổng hợp"),
    "multi_female_stokie_uranus_bigtts": (11, "Kể phim / Truyện có lực"),
    "multi_female_tianmeijieshuo_uranus_bigtts": (12, "Thuyết minh ngôn tình / nhẹ nhàng"),
    "BV560_streaming": (13, "Tiên hiệp · Kiếm hiệp · Nam trầm mạnh"),
    "multi_female_xinwenjieshuo_uranus_bigtts": (14, "Giải mã bí ẩn · Hồ sơ vụ án"),
    "multi_female_quanweinv_uranus_bigtts": (15, "Bản tin · Tài liệu"),
    "multi_female_sisi_uranus_bigtts": (16, "Tin tức · Giới thiệu"),
    "multi_female_peiqi_uranus_bigtts": (17, "Nhân vật nữ trẻ"),
    "BV074_streaming_dsp": (90, "Hiệu ứng · Giọng bé"),
    "multi_female_kiwi_uranus_bigtts": (91, "Hiệu ứng · Idol"),
    "BV075_streaming_demon_dsp": (92, "Hiệu ứng · Quỷ / Đại đế"),
    "BV075_streaming_vibrato_dsp": (93, "Hiệu ứng · Méo tiếng"),
    "BV075_streaming_robot_dsp": (94, "Hiệu ứng · Robot"),
}
