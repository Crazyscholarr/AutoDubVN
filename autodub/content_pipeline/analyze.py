"""Phân tích một bản ghi bằng heuristic và (khi có) AI / trình duyệt."""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import re
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .heuristic import heuristic_analysis
from .json_ai import _extract_json, _slice_balanced
from .records import DEFAULT_OUTPUT_DIR, ROOT, _list_value, count_words, normalize_record


IDEA_TONE_CATALOG: List[Dict[str, str]] = [
    {
        "id": "auto",
        "name": "🎯 Tự động khớp đúng thể loại bài",
        "short": "Tự động",
        "description": "Bài ma/linh dị tự phân tích kiểu Cực rùng rợn; bài bí ẩn theo kiểu Trinh thám; bài gia đình theo kiểu Phản đòn lật kèo.",
    },
    {
        "id": "horror_extreme",
        "name": "👻 Cực linh dị · Rùng rợn & Cú lật gắt",
        "short": "Cực linh dị",
        "description": "Không khí kinh dị đặc quánh, quy tắc ám ảnh rợn người, cú lật tâm linh/siêu nhiên lạnh sống lưng — cấm biến thành chuyện trộm giả ma.",
    },
    {
        "id": "thriller_mystery",
        "name": "🩸 Bí ẩn · Lỗi thực tại & Trinh thám lật kèo",
        "short": "Bí ẩn giật gân",
        "description": "Manh mối phi logic, người thân khác lạ, mất tích không dấu vết, cú lật tâm lý đảo ngược 180 độ.",
    },
    {
        "id": "family_drama",
        "name": "🔥 Gia đình kịch tính · Lật kèo & Phản đòn sốc",
        "short": "Gia đình lật kèo",
        "description": "Mâu thuẫn sắc bén, bằng chứng thật bóc trần âm mưu, màn phản đòn hả hê không sến, không nhạt.",
    },
    {
        "id": "folklore_karma",
        "name": "🌙 Dân gian Việt · Miếu cổ & Nghiệp báo",
        "short": "Dân gian tâm linh",
        "description": "Truyền thuyết làng quê Việt sâu thẳm (miếu hoang, cải táng, bàn thờ, bùa ngải) vừa rợn người vừa thấm đẫm nhân quả.",
    },
    {
        "id": "classified_archive",
        "name": "📁 Hồ Sơ Tuyệt Mật 1978 · SCP · Dị Thường",
        "short": "Hồ sơ tuyệt mật",
        "description": "Phong cách băng ghi hình giải mật thập niên 1970–1980, cơ sở sinh học ngầm, Nam Cực, đáy biển sâu, SCP và cú lật khoa học rợn người.",
    },
]

TONE_BRIEF_HEADERS: Dict[str, str] = {
    "horror_extreme": "[PHONG CÁCH: CỰC LINH DỊ · RÙNG RỢN · CÚ LẬT TÂM LINH]",
    "thriller_mystery": "[PHONG CÁCH: BÍ ẨN · TRINH THÁM GIẬT GÂN · LẬT KÈO TÂM LÝ]",
    "family_drama": "[PHONG CÁCH: GIA ĐÌNH KỊCH TÍNH · PHẢN ĐÒN HẢ HÊ]",
    "folklore_karma": "[PHONG CÁCH: DÂN GIAN TÂM LINH VIỆT · RÙNG MÌNH & NHÂN QUẢ]",
    "classified_archive": "[PHONG CÁCH: HỒ SƠ TUYỆT MẬT 1978 · GIẢI MẬT · DỊ THƯỜNG KHOA HỌC]",
}

_HORROR_EXTREME_SIGNALS = (
    "trùng tang", "trung tang", "quy tắc kinh dị", "quy tac kinh di", "đám cưới ma",
    "dam cuoi ma", "hình nhân", "hinh nhan", "nhà xác", "nha xac", "nhà đại thể",
    "trực đêm", "bệnh viện ma", "canh xác", "quỷ nhập tràng", "nhập tràng", "đầu thất",
    "bốc mộ", "cải táng", "bùa ngải", "yểm bùa", "tiểu quỷ", "làng cấm", "ngôi làng ma",
    "phòng trọ ma", "nhà ma", "gõ cửa nửa đêm", "ma nhập", "vong theo", "bóng đè",
    "oan hồn", "ma da", "đòi mạng", "rùng rợn", "kinh dị", "linh dị", "chuyện ma",
    "truyện ma", "truyenmacothat", "truyenma.net", "metruyenma", "nosleep",
    "shortscarystories", "ghoststories", "ruleshorror", "paranormal",
    "规则怪谈", "细思极恐", "中式恐怖", "重丧", "连环丧", "冥婚", "阴婚", "纸人",
    "太平间", "停尸房", "守灵", "头七", "诈尸", "迁坟", "起棺", "禁忌村", "封门村",
    "凶宅", "半夜敲门", "降头", "养小鬼", "撞邪", "鬼上身", "水鬼", "冤魂", "鬼故事",
    "灵异", "恐怖", "诡异",
)
_MYSTERY_SIGNALS = (
    "lỗi thực tại", "song trùng", "người giả mạo", "mất tích", "phòng khóa kín",
    "trinh thám", "án mạng", "rình rập", "nhật ký bí mật", "báo mộng phá án",
    "glitch_in_the_matrix", "letsnotmeet", "creepyencounters", "unresolvedmysteries",
    "悬疑", "失踪", "密室", "替身", "平行世界", "尾随", "凶手", "破案",
)
_FOLKLORE_SIGNALS = (
    "miếu hoang", "miếu cổ", "cây đa", "giếng cổ", "rằm tháng bảy", "bàn thờ",
    "di ảnh", "tranh mồ mả", "tổ tiên", "quả báo", "nhân quả",
    "土地庙", "老槐树", "古井", "七月半", "遗照", "祭祖", "祖坟", "因果报应",
)
_FAMILY_SIGNALS = (
    "mẹ chồng", "nàng dâu", "con dâu", "di chúc", "thừa kế", "chia đất", "ngoại tình",
    "tiểu tam", "ly hôn", "bất hiếu", "phụng dưỡng", "tái hôn", "giúp việc", "thông gia",
    "phản đòn", "lật kèo", "amitheasshole", "justnomil", "prorevenge", "bestofredditorupdates",
    "婆媳", "遗产", "遗嘱", "分家", "出轨", "不孝", "赡养", "保姆", "黄昏恋", "彩礼", "反杀",
)
_CLASSIFIED_SIGNALS = (
    "hồ sơ tuyệt mật", "hồ sơ mật", "giải mật", "dự án aurora", "project aurora", "1978",
    "nam cực", "antarctica", "mẫu vật sinh học", "phòng thí nghiệm ngầm", "cơ sở ngầm",
    "scp", "backrooms", "analog horror", "found footage", "băng vhs", "cuộn băng",
    "dị thường", "thực thể", "quản thúc", "rãnh mariana", "sinh vật đáy biển",
    "declassified", "classified", "specimen", "containment", "redacted", "bunker",
    "绝密档案", "机密", "伪纪录片", "模拟恐怖", "异常收容", "南极科考", "未知生物", "深海巨物",
)


def infer_record_tone(record: Dict[str, Any], requested_tone: str = "auto") -> str:
    """Xác định phong cách phân tích chuẩn xác nhất cho bản ghi."""
    req = str(requested_tone or "auto").strip().lower()
    if req in TONE_BRIEF_HEADERS:
        return req
    rec_tone = str(record.get("tone") or "").strip().lower()
    if rec_tone in TONE_BRIEF_HEADERS:
        return rec_tone
    hay = " ".join(
        [
            str(record.get("primary_genre") or ""),
            str(record.get("topic") or ""),
            str(record.get("source") or ""),
            str(record.get("source_url") or ""),
            str(record.get("title_localized") or ""),
            str(record.get("title_original") or ""),
            " ".join(_list_value(record.get("themes"))),
            str(record.get("content") or record.get("raw_content") or "")[:2200],
        ]
    ).casefold()
    h_score = sum(2 if tok in hay[:380] else 1 for tok in _HORROR_EXTREME_SIGNALS if tok in hay)
    m_score = sum(2 if tok in hay[:380] else 1 for tok in _MYSTERY_SIGNALS if tok in hay)
    f_score = sum(2 if tok in hay[:380] else 1 for tok in _FAMILY_SIGNALS if tok in hay)
    k_score = sum(2 if tok in hay[:380] else 1 for tok in _FOLKLORE_SIGNALS if tok in hay)
    c_score = sum(2 if tok in hay[:380] else 1 for tok in _CLASSIFIED_SIGNALS if tok in hay)
    if c_score >= max(h_score, m_score, f_score, k_score, 2):
        return "classified_archive"
    if h_score >= max(m_score, f_score, 2):
        # Nếu chỉ là chủ đề dân gian miếu/rằm tháng 7 nhẹ hơn thì vẫn giữ độ rợn dân gian
        if k_score >= h_score + 2 and not any(
            x in hay for x in ("trùng tang", "quy tắc", "nhà xác", "đám cưới ma", "canh xác", "quỷ nhập tràng", "bùa ngải", "规则怪谈", "细思极恐", "重丧", "冥婚", "太平间")
        ):
            return "folklore_karma"
        return "horror_extreme"
    if m_score >= max(f_score, k_score, 2):
        return "thriller_mystery"
    if f_score >= max(k_score, 1):
        return "family_drama"
    if k_score >= 1:
        return "folklore_karma"
    return "horror_extreme"


TITLE_PROMPT = """Bạn đặt tiêu đề video YouTube tiếng Việt cực cuốn, độ dài mỗi tiêu đề không quá 100 ký tự, không đưa tên kênh hoặc số tập vào tiêu đề, không tiết lộ kết thúc, không dịch nguyên văn tiêu đề nguồn.

NỘI DUNG TRUYỆN: [DÁN TÓM TẮT]

Hãy tạo đúng 8 tiêu đề theo công thức 3 phần:
[MÓC CẢM XÚC] : [MỆNH ĐỀ VIẾT HOA TOÀN BỘ] | [ĐUÔI TỪ KHÓA]

Mệnh đề viết hoa phải nêu đúng tình huống sốc/rợn nhất, dài 8 đến 14 từ, viết hoa toàn bộ, là một sự việc/hiện tượng cụ thể có con số hoặc chi tiết ám ảnh chứ không nói chung chung."""

DESCRIPTION_PROMPT = """Tạo 3 mô tả YouTube tiếng Việt giàu kịch tính, mỗi mô tả 80-130 từ. Mở bằng 1 tình huống gây tò mò/lạnh gáy mạnh nhất, dẫn dắt đúng bầu không khí của truyện, đặt 1 câu hỏi kích thích bình luận và kết bằng 3-5 hashtag đúng chủ đề. Tuyệt đối không tiết lộ cú lật kết thúc."""

_JSON_SCHEMA_BLOCK = """Hãy trả về MỘT JSON thuần, không markdown, theo đúng schema:
{
  "title_localized":"Tên làm việc tiếng Việt cực sắc, cụ thể, không dịch máy",
  "primary_genre":"...", "emotion":"...", "hook_score":1,
  "plot_twist_score":1, "themes":["..."], "archetypes":["..."],
  "main_hook":"Một câu móc mở đầu cực mạnh, nghe 5 giây đầu là không rời được",
  "high_tension_scenes":["6-7 cảnh leo thang căng thẳng cụ thể giàu giác quan (âm thanh, ánh sáng, đối thoại, dị tượng)"],
  "plot_twists":["2-4 cú lật bất ngờ cực gắt kèm manh mối gieo sẵn từ đầu"],
  "must_change":["tên", "địa danh", "quan hệ", "số liệu", "diễn biến", "lời văn"],
  "rewrite_brief":"Hồ sơ sáng tác tiếng Việt 600-1000 từ bắt đầu bằng dòng [PHONG CÁCH: ...], ghi rõ: (1) Tiền đề mở màn lạnh gáy/kịch tính, (2) Bối cảnh Việt Nam đa dạng khớp chất truyện, (3) Quy tắc ám ảnh / Cơ chế xung đột xuyên suốt, (4) 3 nhịp leo thang nghẹt thở, (5) Cú lật bất ngờ kèm manh mối gieo từ chương 1, (6) Dư âm kết truyện. Yêu cầu viết mới 100%, không dịch hay chép nguồn.",
  "keywords":["..."], "tags":["..."], "series":"...",
  "titles":[đúng 8 chuỗi], "descriptions":[3 chuỗi],
  "thumbnails":[{"description":"...","colors":"...","text":"..."}, ...3],
  "outline":"Phần 1: ...\nPhần 2: ...\nPhần 3: ...",
  "main_characters":["..."], "production_ease":"Cao|Trung|Thấp",
  "recommendation":"Nên làm|Chờ đợi|Không nên làm",
  "best_publish_time":"..."
}

Điểm Hook/Plot Twist là số nguyên 1-10 (chấm khắt khe, chỉ cho 9-10 nếu thực sự rợn/bất ngờ đỉnh cao)."""

_TONE_INSTRUCTIONS: Dict[str, str] = {
    "horror_extreme": (
        "Bạn là biên kịch bậc thầy dòng TRUYỆN MA CỰC LINH DỊ — KINH DỊ Á ĐÔNG — QUY TẮC KINH DỊ — "
        "TRUYỆN MA CANH BA triệu view tại Việt Nam.\n"
        "NHIỆM VỤ: Đọc nguồn (Việt/Trung/Anh) chỉ để RÚT CHẤT LIỆU ÁM ẢNH, CƠ CHẾ MA QUÁI VÀ CÚ LẬT KINH HOÀNG, "
        "sau đó kiến tạo một hồ sơ sáng tác truyện ma Việt Nam HOÀN TOÀN MỚI — ĐẠT ĐỘ RÙNG RỢN TỐI ĐA.\n"
        "NGUYÊN TẮC CỐT LÕI (BẮT BUỘC ĐỂ KHÔNG ĐƠN ĐIỆU):\n"
        "1. CỰC LINH DỊ & BẦU KHÔNG KHÍ NGẠT THỞ: Dùng chi tiết giác quan rợn người (âm thanh lạ giữa tĩnh lặng 2h sáng, "
        "mùi bùn tanh/nhang tàn lạnh ngắt, tấm gương phản chiếu chậm 1 nhịp, ảnh chụp thừa 1 bóng người, "
        "đồng hồ đứng kim đúng giờ tử, tiếng gọi bắt chước đúng giọng người thân đang đứng ngay cạnh mình).\n"
        "2. ĐA DẠNG BỐI CẢNH VIỆT NAM: Không lặp mãi một khuôn làng quê hiền lành! Tùy chất liệu nguồn mà đặt vào "
        "khu trọ cũ cuối hẻm Sài Gòn/Hà Nội, bệnh viện/nhà đại thể trực đêm, nghĩa địa cải táng đêm mưa gió, "
        "bản làng miền núi sương mù có tập tục cấm kỵ, nhà cổ khóa phòng tầng áp mái, hoặc làng sông nước miền Tây u ám.\n"
        "3. PHẢI CÓ 'QUY TẮC KINH DỊ / CƠ CHẾ ÁM ẢNH' XUYÊN SUỐT: Một điều cấm kỵ hoặc quy luật quái dị mà nhân vật "
        "vô tình phạm phải, khiến cảm giác bất an tăng dần theo từng mốc thời gian.\n"
        "4. CÚ LẬT RỢN TÓC GÁY (TUYỆT ĐỐI CẤM CÚ LẬT NHẠT!): CẤM biến truyện ma thành 'kẻ trộm giả ma / hiểu lầm đời thường / "
        "bài học đạo lý sến'. Cú lật BẮT BUỘC là sự thật siêu nhiên / tâm linh rợn người khiến người nghe nổi da gà "
        "khi xâu chuỗi lại toàn bộ manh mối đã gieo từ đầu truyện (vd: người vẫn nhắn tin/nấu cơm suốt 3 đêm thực ra đã chết; "
        "vật trấn yểm tưởng để bảo vệ lại đang nhốt chính linh hồn người sống; tiếng gõ cửa ngoài sân là lời cảnh báo về thứ đã ở sẵn trong phòng...).\n"
        "5. DƯ ÂM ÁM ẢNH: Kết truyện phải để lại một chi tiết lạnh sống lưng kéo dài.\n"
        "6. Dòng đầu tiên của `rewrite_brief` BẮT BUỘC ghi đúng: `[PHONG CÁCH: CỰC LINH DỊ · RÙNG RỢN · CÚ LẬT TÂM LINH]`.\n"
        "7. 8 TIÊU ĐỀ BẮT BUỘC dùng móc kinh dị mạnh trong nhóm: Truyện Ma Cực Rợn / Nghe Mà Dựng Tóc Gáy / "
        "Cảnh Báo Không Nghe Một Mình / Linh Dị Có Thật / Truyện Ma Canh Ba / Ám Ảnh Đêm Khuya / Quy Tắc Kinh Dị / Chuyện Ma Cấm Kỵ; "
        "đuôi chọn trong: Truyện Ma Đêm Khuya / Truyện Linh Dị Kinh Dị / Truyện Ma Có Thật / Truyện Ma Canh Ba."
    ),
    "thriller_mystery": (
        "Bạn là biên kịch chuyên dòng BÍ ẨN ĐỜI THẬT — LỖI THỰC TẠI — TRINH THÁM GIẬT GÂN & XOẮN NÃO triệu view.\n"
        "NHIỆM VỤ: Rút cấu trúc bí ẩn, manh mối phi logic và cú lật tâm lý từ nguồn để kiến tạo hồ sơ truyện Việt Nam MỚI 100%.\n"
        "NGUYÊN TẮC CỐT LÕI:\n"
        "1. MỞ MÀN BẰNG NGHỊCH LÝ KHÓ TIN: Một sự việc phá vỡ logic bình thường ngay 10 giây đầu (vd: camera quay thấy người đi vào nhưng không bao giờ bước ra; "
        "mẹ gọi điện bảo đang kẹt xe nhưng bóng mẹ vẫn đang đứng trong bếp; cuốn nhật ký ghi ngày xảy ra sự việc trước tận 10 năm).\n"
        "2. CĂNG THẲNG TÂM LÝ NGHẸT THỞ: Mỗi chương hé lộ 1 manh mối đối lập khiến người nghe đoán sai liên tục, nghi ngờ cả người thân nhất.\n"
        "3. CÚ LẬT TÂM LÝ ĐẢO NGƯỢC 180 ĐỘ: Sự thật cuối cùng hợp lý đến lạnh người, đảo ngược hoàn toàn vai trò nạn nhân — kẻ đứng sau hoặc phá vỡ nhận thức thực tại.\n"
        "4. Dòng đầu tiên của `rewrite_brief` BẮT BUỘC ghi đúng: `[PHONG CÁCH: BÍ ẨN · TRINH THÁM GIẬT GÂN · LẬT KÈO TÂM LÝ]`.\n"
        "5. 8 TIÊU ĐỀ dùng móc giật gân: Nghe Mà Lạnh Sống Lưng / Bí Ẩn Chưa Lời Giải / Nghe Mà Sốc Tận Óc / "
        "Càng Nghe Càng Rợn / Ám Ảnh Đời Thật / Lỗi Thực Tại Có Thật / Sự Thật Kinh Hoàng / Trinh Thám Xoắn Não; "
        "đuôi chọn trong: Truyện Bí Ẩn Đêm Khuya / Trinh Thám Giật Gân / Chuyện Lạ Đời Thật."
    ),
    "family_drama": (
        "Bạn là biên kịch bậc thầy dòng GIA ĐÌNH KỊCH TÍNH — LẬT KÈO TÀI SẢN — PHẢN ĐÒN HẢ HÊ triệu view.\n"
        "NHIỆM VỤ: Rút cơ chế xung đột, bẫy lợi ích và màn phản đòn từ nguồn để tạo hồ sơ truyện gia đình Việt Nam MỚI 100%, SẮC BÉN, KHÔNG SẾN, KHÔNG ĐƠN ĐIỆU.\n"
        "NGUYÊN TẮC CỐT LÕI:\n"
        "1. XUNG ĐỘT THỰC TẾ SẮC LẸM: Con số tiền bạc, sổ đỏ, di chúc, camera giấu kín, sao kê ngân hàng, giấy xét nghiệm cụ thể.\n"
        "2. KHÔNG NHU NHƯỢC, KHÔNG GIẢNG ĐẠO SẾN: Nhân vật chính có đầu óc, âm thầm thu thập bằng chứng giữa lúc bị khinh rẻ/vu oan.\n"
        "3. MÀN LẬT KÈO HẢ HÊ ĐA TẦNG: Cú lật nổ tung đúng nơi đông đủ nhất (ngày giỗ, lễ cưới, buổi đọc di chúc) khiến kẻ tham lam/phản bội trả giá đích đáng.\n"
        "4. Dòng đầu tiên của `rewrite_brief` BẮT BUỘC ghi đúng: `[PHONG CÁCH: GIA ĐÌNH KỊCH TÍNH · PHẢN ĐÒN HẢ HÊ]`.\n"
        "5. 8 TIÊU ĐỀ dùng móc sắc bén: Nghe Mà Sốc / Màn Lật Kèo Đỉnh Cao / Nghe Sướng Lỗ Tai / Nghe THẤM Tận Xương / "
        "Đừng Khinh Thường Người Già / Quả Báo Nhãn Tiền / Nghe Mà Nghẹn Lòng / Nghe Là Khóc; "
        "đuôi chọn trong: Kể Chuyện Đêm Khuya / Chuyện Gia Đình Kịch Tính / Kể Chuyện Đời Thường / Đọc Truyện Đêm Khuya."
    ),
    "folklore_karma": (
        "Bạn là biên kịch chuyên dòng DÂN GIAN TÂM LINH VIỆT NAM — MIẾU CỔ — MỒ MẢ — NGHIỆP BÁO ĐÊM KHUYA.\n"
        "NHIỆM VỤ: Rút mô-típ dân gian và nút thắt nghiệp báo từ nguồn để xây dựng hồ sơ truyện Việt Nam MỚI 100%, vừa ĐẬM CHẤT RÙNG MÌNH DÂN GIAN vừa có CÚ LẬT BẤT NGỜ.\n"
        "NGUYÊN TẮC CỐT LÕI:\n"
        "1. ĐẬM BẢN SẮC TÂM LINH VIỆT: Miếu cổ đầu làng, cây đa hàng trăm năm, đêm cải táng 3h sáng, di ảnh trên bàn thờ, lời thề dòng tộc.\n"
        "2. PHẢI RÙNG MÌNH & CÓ DỊ TƯỢNG THẬT SỰ: Cấm kể nhạt như bài văn đạo đức; phải có những điềm báo lạnh gáy nối tiếp nhau.\n"
        "3. CÚ LẬT NGHIỆP BÁO BẤT NGỜ: Quá khứ bị chôn giấu nhiều thập kỷ bật mở, khiến người nghe vừa sởn gai ốc vừa thấm thía luật nhân quả.\n"
        "4. Dòng đầu tiên của `rewrite_brief` BẮT BUỘC ghi đúng: `[PHONG CÁCH: DÂN GIAN TÂM LINH VIỆT · RÙNG MÌNH & NHÂN QUẢ]`.\n"
        "5. 8 TIÊU ĐỀ dùng móc: Nghe Mà Lạnh Gáy / Chuyện Làng Quê Kỳ Bí / Nghe Mà Rùng Mình / Truyện Ma Dân Gian / "
        "Chuyện Ông Bà Kể / Quả Báo Tâm Linh / Nghe Mà Sốc / Ám Ảnh Đêm Khuya; "
        "đuôi chọn trong: Kể Chuyện Tâm Linh / Truyện Ma Đêm Khuya / Kể Chuyện Làng Quê."
    ),
    "classified_archive": (
        "Bạn là biên kịch bậc thầy dòng HỒ SƠ TUYỆT MẬT 1978 — GIẢ TÀI LIỆU GIẢI MẬT (DECLASSIFIED ARCHIVE) — "
        "ANALOG HORROR — SCP — DỊ THƯỜNG KHOA HỌC triệu view (phong cách Project Aurora 1978 / Gemini Home Entertainment / SCP).\n"
        "NHIỆM VỤ: Đọc nguồn chỉ để RÚT CƠ CHẾ DỊ THƯỜNG, BÍ MẬT KHOA HỌC VÀ CÚ LẬT LẠNH NGƯỜI, "
        "sau đó kiến tạo một HỒ SƠ GIẢI MẬT HOÀN TOÀN MỚI 100% — ĐẠT ĐỘ CHÂN THỰC & RÙNG RỢN TỐI ĐA.\n"
        "NGUYÊN TẮC CỐT LÕI:\n"
        "1. VĂN PHONG HỒ SƠ GIẢI MẬT LẠNH LÙNG: Mở bằng mã hồ sơ, tọa độ bị xóa mờ, ngày tháng thập niên 1970–1990, "
        "bản ghi âm thẩm vấn nhân chứng / nhật ký trạm nghiên cứu / quy trình quản thúc bị phá vỡ.\n"
        "2. BỐI CẢNH KỲ BÍ ĐA DẠNG: Trạm khoan băng Nam Cực, cơ sở mẫu vật sinh học dưới lòng đất, tàu lặn rãnh đại dương sâu, "
        "đài ra-đa bỏ hoang giữa rừng sâu, hoặc boong-ke thử nghiệm tín hiệu vô tuyến bị niêm phong.\n"
        "3. LEO THANG BẰNG DỮ LIỆU & CHI TIẾT GIÁC QUAN: Tín hiệu sonar lặp lại đúng nhịp tim người, máy đo phóng xạ kêu dồn, "
        "mẫu vật tưởng đã đông cứng 10.000 năm bỗng đổi vị trí giữa hai khung hình, giọng nói qua bộ đàm bắt chước đúng đội trưởng đã mất tích.\n"
        "4. CÚ LẬT KHOA HỌC / DỊ THƯỜNG RỢN TÓC GÁY: Cuối hồ sơ phơi bày sự thật đảo ngược hoàn toàn mục đích thật của dự án "
        "(vd: họ không phải người phát hiện mẫu vật mà chính trạm nghiên cứu được xây để nhốt thứ bên ngoài — hoặc người đang đọc băng giải mật không còn là con người).\n"
        "5. Dòng đầu tiên của `rewrite_brief` BẮT BUỘC ghi đúng: `[PHONG CÁCH: HỒ SƠ TUYỆT MẬT 1978 · GIẢI MẬT · DỊ THƯỜNG KHOA HỌC]`.\n"
        "6. 8 TIÊU ĐỀ BẮT BUỘC dùng móc kiểu giải mật: Hồ Sơ Tuyệt Mật 1978 / Băng Ghi Hình Bị Niêm Phong / "
        "Giải Mật Tối Mật / Nhật Ký Cuối Cùng / Sự Thật Bị Xóa Sổ / Hồ Sơ Dị Thường / Cảnh Báo Mức Độ 5 / Cuộn Băng Thất Lạc; "
        "đuôi chọn trong: Hồ Sơ Tuyệt Mật / Giải Mã Bí Ẩn / Truyện Kỳ Bí Đêm Khuya / Hồ Sơ SCP."
    ),
}

ANALYSIS_PROMPT = (
    _TONE_INSTRUCTIONS["horror_extreme"]
    + "\n\n"
    + _JSON_SCHEMA_BLOCK
    + "\n"
    + TITLE_PROMPT
    + "\n\nMô tả tuân thủ:\n"
    + DESCRIPTION_PROMPT
)


def build_analysis_prompt(record: Dict[str, Any], tone: str = "auto") -> Tuple[str, str]:
    """Tạo prompt phân tích chuyên sâu khớp đúng thể loại & độ rùng rợn của bài."""
    resolved = infer_record_tone(record, tone)
    inst = _TONE_INSTRUCTIONS.get(resolved, _TONE_INSTRUCTIONS["horror_extreme"])
    prompt = (
        inst
        + "\n\n"
        + _JSON_SCHEMA_BLOCK
        + "\nTiêu đề tuân thủ công thức sau (thay [DÁN TÓM TẮT] bằng chính rewrite_brief vừa tạo):\n"
        + TITLE_PROMPT
        + "\n\nMô tả tuân thủ:\n"
        + DESCRIPTION_PROMPT
    )
    return resolved, prompt


def _browser_json_correction_prompt(response: str) -> str:
    """Yêu cầu model tự định dạng lại câu vừa trả, không phân tích nguồn lần hai."""
    previous = str(response or "").strip()
    return (
        "Câu trả lời vừa rồi chưa đọc được bằng JSON. Hãy XUẤT LẠI TOÀN BỘ "
        "kết quả phân tích thành đúng MỘT JSON object theo schema tôi đã yêu cầu. "
        "Ký tự đầu tiên phải là { và ký tự cuối cùng phải là }. Không dùng khối "
        "```json, không lời dẫn, không chú thích, không dấu phẩy thừa. Mọi xuống "
        "dòng bên trong chuỗi phải viết thành \\n. Không phân tích lại và không bỏ trường.\n\n"
        "CÂU TRẢ LỜI CẦN ĐỊNH DẠNG LẠI (có thể đang cụt — xuất lại ĐỦ trường):\n"
        + previous[:6000]
    )


def _save_invalid_ai_response(config: Dict[str, Any], provider: str,
                              model: str, response: str) -> str:
    """Giữ câu trả lời lỗi gần nhất để lần sau không phải đoán từ log."""
    cp = config.get("content_pipeline") if isinstance(
        config.get("content_pipeline"), dict) else {}
    configured = str(cp.get("output_dir") or DEFAULT_OUTPUT_DIR).strip()
    folder = os.path.abspath(
        configured if os.path.isabs(configured) else os.path.join(ROOT, configured))
    path = os.path.join(folder, "_phan_hoi_ai_json_loi.txt")
    try:
        os.makedirs(folder, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(
                f"Thời gian: {datetime.now().isoformat(timespec='seconds')}\n"
                f"Provider: {provider}\nModel: {model}\n\n{str(response or '')}")
        return path
    except OSError:
        return ""


def _score(value: Any, fallback: int) -> int:
    try:
        return max(1, min(10, int(round(float(value)))))
    except (TypeError, ValueError):
        return fallback


def _normalize_ai_result(ai: Dict[str, Any], fallback: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(fallback)
    scalar = (
        "title_localized", "primary_genre", "emotion", "series", "outline",
        "main_hook", "rewrite_brief", "production_ease", "recommendation",
        "best_publish_time")
    for key in scalar:
        value = str(ai.get(key) or "").strip()
        if value:
            out[key] = value
    out["hook_score"] = _score(ai.get("hook_score"), fallback["hook_score"])
    out["plot_twist_score"] = _score(
        ai.get("plot_twist_score"), fallback["plot_twist_score"])
    for key, wanted in (("themes", 4), ("archetypes", 6), ("keywords", 10),
                        ("tags", 10), ("main_characters", 8),
                        ("high_tension_scenes", 7), ("plot_twists", 4),
                        ("must_change", 12)):
        values = _list_value(ai.get(key))
        if values:
            out[key] = values[:wanted]
    titles = _list_value(ai.get("titles"))
    if titles:
        out["titles"] = list(dict.fromkeys(titles + fallback["titles"]))[0:8]
    descriptions = _list_value(ai.get("descriptions"))
    if descriptions:
        out["descriptions"] = (descriptions + fallback["descriptions"])[0:3]
    thumbs = ai.get("thumbnails")
    if isinstance(thumbs, list):
        clean_thumbs = []
        for item in thumbs[:3]:
            if isinstance(item, dict):
                clean_thumbs.append({
                    "description": str(item.get("description") or "").strip(),
                    "colors": str(item.get("colors") or "").strip(),
                    "text": str(item.get("text") or "").strip(),
                })
            elif str(item).strip():
                clean_thumbs.append({"description": str(item).strip(),
                                     "colors": "", "text": ""})
        if clean_thumbs:
            out["thumbnails"] = (clean_thumbs + fallback["thumbnails"])[:3]
    hook, twist = out["hook_score"], out["plot_twist_score"]
    ease_value = {"Cao": 10, "Trung": 6, "Thấp": 3}.get(out["production_ease"], 6)
    out["priority_score"] = round(hook * .45 + twist * .40 + ease_value * .15, 1)
    out["analysis_provider"] = "ai"
    out["analysis_error"] = ""
    out["status"] = "analyzed"
    return out


_BROWSER_ANALYSIS_PROVIDERS = {"browser", "perplexity_browser"}


def _browser_profile_path(value: Any, fallback: str) -> str:
    raw = os.path.expandvars(os.path.expanduser(str(value or fallback).strip().strip('"')))
    return os.path.abspath(raw if os.path.isabs(raw) else os.path.join(ROOT, raw))


def _perplexity_tool_settings(config: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    section = config.get("tao_kich_ban") if isinstance(
        config.get("tao_kich_ban"), dict) else {}
    tool_dir = _browser_profile_path(
        section.get("tool_dir"), os.path.join(os.pardir, "Tạo kịch bản"))
    config_path = os.path.join(tool_dir, "config.json")
    settings: Dict[str, Any] = {}
    if os.path.isfile(config_path):
        with open(config_path, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
        if isinstance(loaded, dict):
            settings.update(loaded)
    cp = config.get("content_pipeline") if isinstance(
        config.get("content_pipeline"), dict) else {}
    settings.setdefault("site_url", "https://www.perplexity.ai/")
    settings.setdefault("browser_channel", "chrome")
    settings.setdefault("preferred_model", str(
        cp.get("perplexity_model") or "Claude Sonnet 5"))
    settings.setdefault("model_reasoning", True)
    settings.setdefault("answer_timeout_sec", 420)
    settings.setdefault("first_token_timeout_sec", 180)
    settings.setdefault("empty_fail_seconds", 90)
    settings.setdefault("stable_seconds", 6.0)
    settings.setdefault("poll_interval_sec", 1.5)
    profile = str(settings.get("user_data_dir") or "browser_profile_perplexity")
    settings["user_data_dir"] = os.path.abspath(
        profile if os.path.isabs(profile) else os.path.join(tool_dir, profile))
    return tool_dir, settings


@contextmanager
def _browser_analysis_session(config: Dict[str, Any], provider: str):
    """Mở một phiên web đã đăng nhập và trả hàm hỏi; không dùng API/key."""
    from .. import translate

    provider_name = str(provider or "browser").strip().lower()
    if provider_name == "browser":
        tr = config.get("translation") if isinstance(
            config.get("translation"), dict) else {}
        profile = _browser_profile_path(
            tr.get("browser_profile"), "browser_profile")
        channel = str(tr.get("browser_channel") or "msedge")
        url = str(tr.get("browser_url") or "https://gemini.google.com/app")
        wait_reply = max(60, int(tr.get("wait_reply") or 240))
        with translate.phien_gemini_trinh_duyet(
                profile, channel=channel, url=url, wait_reply=wait_reply) as ask:
            yield ask
        return

    tool_dir, settings = _perplexity_tool_settings(config)
    driver_path = os.path.join(tool_dir, "app", "perplexity.py")
    if not os.path.isfile(driver_path):
        raise RuntimeError(
            "Không thấy bộ điều khiển Perplexity tại %s" % driver_path)
    module_name = "_autodub_perplexity_browser"
    module = sys.modules.get(module_name)
    if module is None:
        spec = importlib.util.spec_from_file_location(module_name, driver_path)
        if spec is None or spec.loader is None:
            raise RuntimeError("Không nạp được bộ điều khiển Perplexity.")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
    driver = module.PerplexityDriver(settings, translate.log)
    try:
        driver.start()
        driver.goto_home()
        if not driver.is_logged_in():
            translate.log(
                "Perplexity chưa nhận phiên Pro; hãy đăng nhập trong cửa sổ Chrome vừa mở. "
                "Chương trình sẽ tự tiếp tục sau khi đăng nhập.",
                "warn")
            deadline = time.time() + 300
            while time.time() < deadline and not driver.is_logged_in():
                driver._sleep(3)
            if not driver.is_logged_in():
                raise RuntimeError(
                    "Sau 5 phút vẫn chưa thấy phiên đăng nhập Perplexity Pro; "
                    "không dùng tài khoản khách thay cho Claude đã chọn.")
        driver.wait_for_input(timeout=180)
        driver.ensure_model()

        def ask(prompt: str) -> str:
            return driver.ask(prompt, new_thread=True,
                              label="phân tích ý tưởng bằng Claude/Perplexity")

        yield ask
    finally:
        driver.close()


def _active_browser_session():
    """Dùng tên trên package để ``patch.object(content_pipeline, ...)`` vẫn có hiệu lực."""
    pkg = sys.modules.get("autodub.content_pipeline")
    factory = getattr(pkg, "_browser_analysis_session", None) if pkg is not None else None
    return factory if factory is not None else _browser_analysis_session


def _provider_params(config: Dict[str, Any], requested: str = "auto",
                     *, probe: bool = False
                     ) -> Tuple[str, str, str, Optional[str], int]:
    from ..providers import api_params_for_provider, nvidia_model_for_ideas
    tr = config.get("translation") if isinstance(config.get("translation"), dict) else {}
    cp = config.get("content_pipeline") if isinstance(config.get("content_pipeline"), dict) else {}
    provider = str(requested or cp.get("provider") or "auto").strip().lower()
    if provider == "auto":
        chosen = _healthy_api(tr, exclude=(), probe=probe)
        provider = chosen or str(tr.get("provider") or "browser").strip().lower()
    elif provider == "browser" and cp.get("allow_browser") is not True:
        # API-first: Gemini Web automation breaks whenever Google changes the
        # page ("conversation root not found"). Use a configured API instead.
        chosen = _healthy_api(tr, exclude=(), probe=probe)
        if chosen is not None:
            provider = chosen
    if provider == "browser":
        return "browser", "", "Gemini Web", None, max(
            60, int(tr.get("wait_reply") or 240))
    if provider == "perplexity_browser":
        _tool_dir, settings = _perplexity_tool_settings(config)
        model = str(settings.get("preferred_model") or "Claude trên Perplexity")
        return "perplexity_browser", "", model, None, int(
            settings.get("answer_timeout_sec") or 420)
    if provider in {"", "none", "heuristic", "offline"}:
        return provider or "heuristic", "", "", None, 420
    key, model, base_url, timeout = api_params_for_provider(tr, provider)
    if provider == "nvidia":
        fast = nvidia_model_for_ideas(tr, cp)
        if fast:
            model = fast
    return provider, str(key or ""), str(model or ""), base_url, int(timeout or 420)


def _healthy_api(tr: Dict[str, Any], exclude=(), *, probe: bool = False) -> Optional[str]:
    """Pick a configured API. When probe=False (HTTP status/UI paths), use only
    cached health so the UI never freezes waiting on a dead endpoint."""
    from ..providers import api_params_for_provider
    from ..translate.pipeline import _BACKUP_API_ORDER, _HEALTH_CACHE, _api_healthy
    preferred = str(tr.get("provider") or "").strip().lower()
    order = ([preferred] if preferred and preferred != "browser" else []) + [
        name for name in _BACKUP_API_ORDER if name != preferred]
    candidates = []
    for name in order:
        if name in exclude:
            continue
        key, model, base_url, timeout = api_params_for_provider(tr, name)
        if key:
            candidates.append((name, key, model, base_url, timeout))
    if not candidates:
        return None
    if not probe:
        now = time.monotonic()
        # Prefer one already known healthy; otherwise skip ones already known dead.
        for name, _key, model, base_url, _timeout in candidates:
            cached = _HEALTH_CACHE.get((name, model, base_url))
            if cached and now - cached[1] < 600 and cached[0] is True:
                return name
        for name, _key, model, base_url, _timeout in candidates:
            cached = _HEALTH_CACHE.get((name, model, base_url))
            if not (cached and now - cached[1] < 600 and cached[0] is False):
                return name
        return candidates[0][0]
    for name, key, model, base_url, timeout in candidates:
        if _api_healthy(name, key, model, base_url, timeout):
            return name
    return candidates[0][0]


def _analysis_error_message(provider: str, model: str, exc: Exception) -> str:
    """Bien loi API thanh thong bao co huong sua, khong lam lo credential."""
    raw = str(exc or "Lỗi không xác định").strip()
    lowered = raw.casefold()
    label = str(provider or "AI").upper()
    model_note = f" / {model}" if model else ""
    if any(token in lowered for token in ("401", "unauthorized", "invalid api key",
                                           "incorrect api key")):
        advice = "API key sai hoặc hết hiệu lực; mở Cài đặt → API, nhập lại key rồi Kiểm tra kết nối."
    elif any(token in lowered for token in ("403", "forbidden", "permission")):
        advice = "Tài khoản/key chưa được cấp quyền dùng model này; đổi model hoặc key."
    elif any(token in lowered for token in ("429", "rate limit", "quota", "too many")):
        advice = "API hết hạn mức hoặc bị giới hạn tốc độ; chờ rồi thử lại, hoặc đổi dịch vụ AI."
    elif any(token in lowered for token in ("404", "model_not_found", "model not found")):
        advice = "Không tìm thấy model; kiểm tra lại tên model trong Cài đặt → API."
    elif any(token in lowered for token in ("timeout", "timed out", "time out")):
        advice = "API chờ quá lâu; kiểm tra mạng, giảm số tác vụ đồng thời hoặc đổi dịch vụ AI."
    elif any(token in lowered for token in ("connection", "dns", "ssl", "network")):
        advice = "Không kết nối được dịch vụ AI; kiểm tra mạng, proxy/tường lửa rồi thử lại."
    elif "json" in lowered:
        advice = "AI trả sai định dạng; thử lại hoặc đổi model ổn định hơn."
    else:
        advice = "Mở Cài đặt → API, Kiểm tra kết nối; nếu vẫn lỗi hãy đổi model/dịch vụ AI."
    return f"{label}{model_note} lỗi: {raw[:220]}. Cách sửa: {advice}"


def analyze_record(record: Dict[str, Any], config: Optional[Dict[str, Any]] = None,
                   use_ai: bool = True, provider: str = "auto",
                   progress: Optional[Callable[[str, str, float], None]] = None,
                   browser_ask: Optional[Callable[[str], str]] = None,
                   tone: str = "auto",
                   ) -> Dict[str, Any]:
    def notify(stage: str, message: str, pct: float) -> None:
        if progress:
            progress(stage, message, max(0.0, min(100.0, float(pct))))

    resolved_tone, prompt_header = build_analysis_prompt(record, tone=tone)
    base = heuristic_analysis(record)
    merged = dict(record)
    if not use_ai:
        notify("offline", "Đang phân tích offline (không gọi API AI).", 40)
        merged.update(base)
        notify("done", "Đã phân tích offline.", 100)
        return merged
    cfg = config or {}
    provider_name, api_key, model, base_url, timeout = _provider_params(
        cfg, provider, probe=True)
    is_browser = provider_name in _BROWSER_ANALYSIS_PROVIDERS
    if not api_key and not is_browser:
        if provider_name == "nvidia":
            base["analysis_error"] = (
                "NVIDIA chưa có API key trong Cài đặt > API; "
                "đã dùng phân tích offline.")
        else:
            base["analysis_error"] = (
                "Không có API key cho provider %s; đã dùng phân tích offline."
                % provider_name)
        merged.update(base)
        notify("warning", base["analysis_error"], 100)
        return merged
    content = str(record.get("content") or record.get("raw_content") or "")
    if len(content) <= 24000:
        excerpt = content
    else:
        middle = max(8000, len(content) // 2 - 4000)
        excerpt = (content[:8000] + "\n\n[ĐOẠN GIỮA NGUỒN]\n" +
                   content[middle:middle + 8000] +
                   "\n\n[ĐOẠN CUỐI NGUỒN]\n" + content[-8000:])
    prompt = (
        prompt_header + "\n\nDỮ LIỆU NGUỒN:\n"
        + json.dumps({
            "title": record.get("title_localized") or record.get("title_original"),
            "source": record.get("source"),
            "language": record.get("language"),
            "tone": resolved_tone,
            "word_count": record.get("word_count"),
            "content_excerpt_begin_middle_end": excerpt,
        }, ensure_ascii=False)
    )
    try:
        from .. import translate
        ai_label = str(provider_name or "AI").upper()
        notify("sending", f"Đang gửi nội dung tới {ai_label} · model {model or 'mặc định'}…", 20)
        notify("waiting", f"Đang chờ {ai_label} trả hook, plot twist và 8 tiêu đề…", 45)
        heartbeat_stop = threading.Event()
        wait_started = time.monotonic()

        def heartbeat() -> None:
            while not heartbeat_stop.wait(20):
                waited = int(time.monotonic() - wait_started)
                notify("waiting", (f"Vẫn đang chờ {ai_label} · {model or 'model mặc định'} "
                                   f"phản hồi ({waited} giây)…"), 45)

        if progress:
            threading.Thread(target=heartbeat, daemon=True).start()
        response = ""

        def parse_or_retry(ask_fn, first_response: str) -> Dict[str, Any]:
            nonlocal response
            response = first_response
            notify("parsing", f"{ai_label} đã trả lời; đang kiểm tra JSON và lưu kết quả…", 85)
            try:
                return _extract_json(response)
            except ValueError as first_parse_error:
                cp = cfg.get("content_pipeline") if isinstance(
                    cfg.get("content_pipeline"), dict) else {}
                try:
                    configured_retries = int(cp.get("browser_json_retries", 1) or 0)
                except (TypeError, ValueError):
                    configured_retries = 1
                json_retries = max(0, min(2, configured_retries))
                if not is_browser or json_retries <= 0 or ask_fn is None:
                    raise
                last_parse_error: Exception = first_parse_error
                for retry_index in range(json_retries):
                    notify(
                        "parsing",
                        f"{ai_label} trả chưa đúng JSON; đang yêu cầu xuất lại "
                        f"({retry_index + 1}/{json_retries})…",
                        88,
                    )
                    response = ask_fn(_browser_json_correction_prompt(response))
                    try:
                        return _extract_json(response)
                    except ValueError as retry_error:
                        last_parse_error = retry_error
                debug_path = _save_invalid_ai_response(
                    cfg, provider_name, model, response)
                suffix = f" Phản hồi lỗi đã lưu tại: {debug_path}" if debug_path else ""
                message = str(last_parse_error).rstrip(".") + "."
                raise ValueError(f"{message}{suffix}") from last_parse_error

        def _has_real_analysis(parsed: Dict[str, Any]) -> bool:
            if not isinstance(parsed, dict):
                return False
            filled = sum(1 for key in ("title_localized", "main_hook", "outline", "rewrite_brief")
                         if str(parsed.get(key) or "").strip())
            if _list_value(parsed.get("titles")):
                filled += 1
            return filled >= 2

        try:
            if is_browser:
                if browser_ask is not None:
                    parsed_response = parse_or_retry(browser_ask, browser_ask(prompt))
                else:
                    with _active_browser_session()(cfg, provider_name) as ask:
                        parsed_response = parse_or_retry(ask, ask(prompt))
                if not _has_real_analysis(parsed_response):
                    raise ValueError("AI trả JSON thiếu các trường chính (tiêu đề/hook/tóm tắt).")
            else:
                tried = []
                while True:
                    try:
                        response = translate._api_call(
                            prompt, api_key, model, 0.25, provider=provider_name,
                            api_base_url=base_url,
                            # Phân tích một ý tưởng có heuristic dự phòng. NVIDIA NIM hay
                            # kẹt TCP; hạn tường Flash 45s nên 3 lần gọi lại ~2 phút,
                            # không còn 5×504 thành 25 phút như trước.
                            api_timeout=min(int(timeout or 420), 180),
                            api_retries=3 if provider_name == "nvidia" else None)
                        parsed_response = parse_or_retry(None, response)
                        if not _has_real_analysis(parsed_response):
                            raise ValueError("AI trả JSON thiếu các trường chính (tiêu đề/hook/tóm tắt).")
                        break
                    except Exception:
                        # One more API before falling back to offline analysis.
                        tried.append(provider_name)
                        tr_cfg = cfg.get("translation") if isinstance(cfg.get("translation"), dict) else {}
                        nxt = (_healthy_api(tr_cfg, exclude=tuple(tried), probe=True)
                               if len(tried) < 3 else None)
                        if not nxt or nxt in tried:
                            raise
                        provider_name, api_key, model, base_url, timeout = _provider_params(
                            cfg, nxt, probe=False)
                        ai_label = str(provider_name or "AI").upper()
                        notify("sending", f"Thử lại bằng {ai_label} · {model or 'mặc định'}…", 50)
        finally:
            heartbeat_stop.set()
        analysis = _normalize_ai_result(parsed_response, base)
        brief_header = TONE_BRIEF_HEADERS.get(resolved_tone, "")
        if brief_header and brief_header not in str(analysis.get("rewrite_brief") or ""):
            analysis["rewrite_brief"] = f"{brief_header}\n" + str(analysis.get("rewrite_brief") or "").strip()
        analysis["analysis_provider"] = f"{provider_name}:{model}"
        notify("done", f"{ai_label} · {model or 'model mặc định'} phân tích thành công.", 100)
    except Exception as exc:
        analysis = base
        analysis["analysis_error"] = _analysis_error_message(
            provider_name, model, exc) + " Đã dùng kết quả offline thay thế."
        analysis["analysis_provider"] = "heuristic-fallback"
        notify("error", analysis["analysis_error"], 100)
    merged.update(analysis)
    return merged


async def analyze_many(records: Sequence[Dict[str, Any]], config: Dict[str, Any],
                       use_ai: bool = True, provider: str = "auto",
                       concurrency: int = 3,
                       progress: Optional[Callable[[int, int, Dict[str, Any]], None]] = None,
                       activity: Optional[Callable[[int, int, str, str, float], None]] = None,
                       tone: str = "auto",
                       ) -> List[Dict[str, Any]]:
    resolved_provider = _provider_params(config, provider)[0]
    if use_ai and resolved_provider in _BROWSER_ANALYSIS_PROVIDERS:
        def browser_batch() -> List[Dict[str, Any]]:
            results: List[Dict[str, Any]] = []
            try:
                with _active_browser_session()(config, resolved_provider) as ask:
                    for index, source in enumerate(records):
                        def report(stage: str, message: str, pct: float,
                                   item_index: int = index) -> None:
                            if activity:
                                activity(item_index + 1, len(records), stage, message, pct)

                        result = analyze_record(
                            dict(source), config, True, resolved_provider, report,
                            browser_ask=ask, tone=tone)
                        results.append(result)
                        if progress:
                            progress(len(results), len(records), result)
                return results
            except Exception as exc:
                # Không mở được profile/Playwright vẫn phải giữ đủ kết quả local.
                failed: List[Dict[str, Any]] = []
                for index, source in enumerate(records):
                    result = analyze_record(
                        dict(source), config, use_ai=False, provider="heuristic", tone=tone)
                    result["analysis_provider"] = "heuristic-fallback"
                    result["analysis_error"] = _analysis_error_message(
                        resolved_provider, _provider_params(config, resolved_provider)[2],
                        exc) + " Đã dùng kết quả offline thay thế."
                    failed.append(result)
                    if activity:
                        activity(index + 1, len(records), "error",
                                 result["analysis_error"], 100)
                    if progress:
                        progress(index + 1, len(records), result)
                return failed

        return await asyncio.to_thread(browser_batch)

    sem = asyncio.Semaphore(max(1, min(8, int(concurrency or 3))))
    done = 0
    lock = asyncio.Lock()

    async def one(index: int, record: Dict[str, Any]) -> Dict[str, Any]:
        nonlocal done
        def report(stage: str, message: str, pct: float) -> None:
            if activity:
                activity(index + 1, len(records), stage, message, pct)

        async with sem:
            result = await asyncio.to_thread(
                analyze_record, record, config, use_ai, provider, report, None, tone)
        async with lock:
            done += 1
            if progress:
                progress(done, len(records), result)
        return result

    return list(await asyncio.gather(*(
        one(index, dict(record)) for index, record in enumerate(records))))


def _extract_json_array(raw: str) -> List[Dict[str, Any]]:
    """Tách mảng JSON các ý tưởng từ phản hồi AI (chịu được wrapper object hoặc markdown)."""
    text = str(raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
    text = re.sub(r"\s*```$", "", text).strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return [x for x in parsed if isinstance(x, dict)]
        if isinstance(parsed, dict):
            for key in ("ideas", "items", "stories", "results", "data"):
                val = parsed.get(key)
                if isinstance(val, list):
                    return [x for x in val if isinstance(x, dict)]
            return [parsed]
    except Exception:
        pass
    # Thử cắt cặp [ ... ] cân bằng đầu tiên
    lb = text.find("[")
    if lb >= 0:
        sliced = _slice_balanced(text, lb, "[", "]")
        if sliced:
            try:
                arr = json.loads(sliced)
                if isinstance(arr, list):
                    return [x for x in arr if isinstance(x, dict)]
            except Exception:
                pass
    # Fallback: tách từng object { ... }
    obj = _extract_json(text)
    if isinstance(obj, dict):
        for key in ("ideas", "items", "stories", "results"):
            if isinstance(obj.get(key), list):
                return [x for x in obj[key] if isinstance(x, dict)]
        return [obj]
    raise ValueError("AI chưa trả về đúng danh sách JSON ý tưởng.")


def brainstorm_ideas(
    topic_seed: str = "",
    *,
    tone: str = "horror_extreme",
    count: int = 3,
    config: Optional[Dict[str, Any]] = None,
    provider: str = "auto",
    progress: Optional[Callable[[str, str, float], None]] = None,
) -> List[Dict[str, Any]]:
    """Dùng AI sáng tạo trực tiếp 1–5 bộ ý tưởng độc bản cực rùng rợn / cực cuốn và chuẩn hóa để lưu SQLite."""
    def notify(stage: str, message: str, pct: float) -> None:
        if progress:
            progress(stage, message, max(0.0, min(100.0, float(pct))))

    n = max(1, min(5, int(count or 3)))
    resolved_tone = tone if tone in TONE_BRIEF_HEADERS else "horror_extreme"
    seed = str(topic_seed or "").strip()
    cfg = config or {}

    provider_name, api_key, model, base_url, timeout = _provider_params(cfg, provider, probe=True)
    if not api_key or provider_name in _BROWSER_ANALYSIS_PROVIDERS or provider_name in {"", "none", "heuristic", "offline"}:
        raise RuntimeError(
            "Chưa có API AI hoạt động để sáng tạo ý tưởng độc quyền. "
            "Hãy kiểm tra Cài đặt → API (9Router / NVIDIA / OpenRouter)."
        )

    inst = _TONE_INSTRUCTIONS[resolved_tone]
    brief_tag = TONE_BRIEF_HEADERS[resolved_tone]
    seed_block = (
        f"CHỦ ĐỀ / ĐỀ BÀI NGƯỜI DÙNG MUỐN KHAI THÁC: {seed}\n"
        if seed
        else "NGƯỜI DÙNG ĐỂ TRỐNG ĐỀ BÀI: Hãy tự chọn những mô-típ ĐẮT GIÁ, MỚI LẠ VÀ GÂY ÁM ẢNH NHẤT thuộc phong cách trên.\n"
    )
    prompt = (
        f"{inst}\n\n"
        f"{seed_block}"
        f"YÊU CẦU SÁNG TẠO ĐỘC BẢN:\n"
        f"- Tạo ĐÚNG {n} bộ ý tưởng kịch bản audio dài 60–90 phút HOÀN TOÀN ĐỘC LẬP.\n"
        f"- CẤM TRÙNG MÔ-TÍP GIỮA {n} Ý TƯỞNG: mỗi ý tưởng phải có BỐI CẢNH KHÁC NHAU, CƠ CHẾ ÁM ẢNH/XUNG ĐỘT KHÁC NHAU, "
        f"và CÚ LẬT BẤT NGỜ KHÁC NHAU HOÀN TOÀN (không lặp đi lặp lại cùng 1 mô-típ).\n"
        f"- Mỗi `rewrite_brief` dài 450–750 từ, BẮT ĐẦU BẰNG `{brief_tag}`, đủ 6 phần: "
        f"Tiền đề lạnh gáy/kịch tính, Bối cảnh Việt Nam cụ thể, Quy tắc ám ảnh/Cơ chế xung đột, 3 nhịp leo thang, "
        f"Cú lật bất ngờ kèm manh mối gieo từ chương 1, Kết & dư âm.\n"
        f"- Mỗi ý tưởng có ĐÚNG 8 `titles` theo công thức `[MÓC] : [MỆNH ĐỀ VIẾT HOA 8–14 TỪ] | [ĐUÔI]`, "
        f"3 `descriptions`, 3 `thumbnails`, 5–6 `high_tension_scenes`, 2–3 `plot_twists`.\n\n"
        f'CHỈ TRẢ VỀ ĐÚNG MỘT JSON OBJECT DẠNG `{{"ideas": [ ... {n} object theo schema dưới đây ... ]}}`, '
        f"KHÔNG markdown, KHÔNG lời dẫn:\n"
        + _JSON_SCHEMA_BLOCK
    )

    from .. import translate

    ai_label = str(provider_name or "AI").upper()
    notify("sending", f"Đang yêu cầu {ai_label} · {model or 'mặc định'} sáng tạo {n} ý tưởng độc quyền…", 20)
    tried: List[str] = []
    raw_reply = ""
    while True:
        try:
            raw_reply = translate._api_call(
                prompt,
                api_key,
                model,
                0.75,
                provider=provider_name,
                api_base_url=base_url,
                api_timeout=min(int(timeout or 420), 240),
                api_retries=2,
            )
            items = _extract_json_array(raw_reply)
            if not items:
                raise ValueError("AI không trả về ý tưởng nào.")
            break
        except Exception:
            tried.append(provider_name)
            tr_cfg = cfg.get("translation") if isinstance(cfg.get("translation"), dict) else {}
            nxt = _healthy_api(tr_cfg, exclude=tuple(tried), probe=True) if len(tried) < 3 else None
            if not nxt or nxt in tried:
                raise
            provider_name, api_key, model, base_url, timeout = _provider_params(cfg, nxt, probe=False)
            ai_label = str(provider_name or "AI").upper()
            notify("sending", f"Thử lại sáng tạo ý tưởng bằng {ai_label} · {model or 'mặc định'}…", 45)

    notify("parsing", f"Đã nhận {len(items[:n])} ý tưởng độc quyền; đang chuẩn hóa và lưu kho…", 80)
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    records: List[Dict[str, Any]] = []
    for idx, ai_obj in enumerate(items[:n], 1):
        title_loc = str(ai_obj.get("title_localized") or "").strip() or (
            (_list_value(ai_obj.get("titles")) or [f"Ý tưởng độc quyền #{idx}"])[0]
        )
        brief = str(ai_obj.get("rewrite_brief") or "").strip()
        if brief_tag and brief_tag not in brief:
            brief = f"{brief_tag}\n{brief}".strip()
        scenes_txt = "\n".join(f"- {s}" for s in _list_value(ai_obj.get("high_tension_scenes")))
        twists_txt = "\n".join(f"- {t}" for t in _list_value(ai_obj.get("plot_twists")))
        synth_content = (
            f"{title_loc}\n\n"
            f"HOOK: {str(ai_obj.get('main_hook') or '').strip()}\n\n"
            f"HỒ SƠ SÁNG TÁC:\n{brief}\n\n"
            + (f"CÁC CẢNH CAO TRÀO:\n{scenes_txt}\n\n" if scenes_txt else "")
            + (f"CÚ LẬT:\n{twists_txt}\n" if twists_txt else "")
        ).strip()
        uniq_hash = hashlib.sha1(f"{stamp}:{idx}:{title_loc}".encode("utf-8")).hexdigest()[:12]
        raw_rec = normalize_record({
            "id": f"ai_idea_{uniq_hash}",
            "title": title_loc,
            "title_localized": title_loc,
            "source": f"AI Sáng Tạo · {resolved_tone}",
            "sourceUrl": f"autodub://ai-brainstorm/{resolved_tone}/{uniq_hash}",
            "language": "vi",
            "rawContent": synth_content,
            "notes": f"Ý tưởng độc quyền AI tạo theo phong cách {resolved_tone}" + (f" · Đề bài: {seed}" if seed else ""),
        })
        raw_rec["word_count"] = max(count_words(synth_content), 900)
        fallback = heuristic_analysis(raw_rec)
        normalized = _normalize_ai_result(ai_obj, fallback)
        if brief_tag and brief_tag not in str(normalized.get("rewrite_brief") or ""):
            normalized["rewrite_brief"] = f"{brief_tag}\n" + str(normalized.get("rewrite_brief") or "").strip()
        normalized["analysis_provider"] = f"{provider_name}:{model}"
        normalized["recommendation"] = normalized.get("recommendation") or "Nên làm"
        raw_rec.update(normalized)
        records.append(raw_rec)

    notify("done", f"Đã sáng tạo xong {len(records)} ý tưởng độc quyền bằng {ai_label}!", 100)
    return records
