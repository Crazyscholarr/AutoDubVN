"""Phân tích offline: chủ đề, archetype, tiêu đề và hồ sơ sáng tác dự phòng."""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Sequence, Tuple

from .records import count_words


THEME_TERMS: Dict[str, Tuple[str, ...]] = {
    "Cực linh dị · Kinh dị rùng rợn": (
        "trùng tang", "trung tang", "quy tắc kinh dị", "đám cưới ma", "hình nhân",
        "nhà xác", "nhà đại thể", "trực đêm", "bệnh viện ma", "canh xác", "quỷ nhập tràng",
        "đầu thất", "bốc mộ", "cải táng", "bùa ngải", "yểm bùa", "tiểu quỷ", "làng cấm",
        "phòng trọ ma", "nhà ma", "gõ cửa nửa đêm", "ma nhập", "vong theo", "bóng đè",
        "oan hồn", "ma da", "kinh dị", "rùng rợn", "linh dị", "chuyện ma", "truyện ma",
        "规则怪谈", "细思极恐", "中式恐怖", "重丧", "冥婚", "纸人", "太平间", "守灵",
        "头七", "诈尸", "迁坟", "禁忌村", "凶宅", "半夜敲门", "降头", "撞邪", "鬼上身",
        "鬼故事", "灵异", "恐怖", "nosleep", "shortscarystories", "ruleshorror"),
    "Bí ẩn · Trinh thám giật gân": (
        "lỗi thực tại", "người giả mạo", "song trùng", "mất tích", "phòng khóa kín",
        "trinh thám", "án mạng", "rình rập", "nhật ký bí mật", "báo mộng phá án",
        "悬疑", "失踪", "密室", "替身", "平行世界", "尾随", "凶手", "glitch"),
    "Tâm linh ông bà kể": (
        "tâm linh", "ông bà kể", "người âm", "báo mộng",
        "điềm báo", "miếu", "nghĩa địa", "bàn thờ", "ngày giỗ", "hương khói",
        "vàng mã", "rằm tháng bảy", "托梦", "民间怪谈", "乡村怪谈",
        "祖坟", "土地庙", "七月半", "阴间", "显灵", "香火", "古井", "遗照", "鬼节"),
    "Mẹ chồng nàng dâu": (
        "mẹ chồng", "nàng dâu", "婆媳", "mother-in-law", "daughter-in-law"),
    "Con cái bất hiếu": (
        "bất hiếu", "không nuôi", "đuổi bố", "đuổi mẹ", "赡养", "不孝",
        "abandoned parent"),
    "Tình yêu xế chiều": (
        "tái hôn", "tuổi già", "xế chiều", "老年", "中老年", "再婚",
        "widow", "widower"),
    "Tranh chấp thừa kế": (
        "thừa kế", "di chúc", "chia đất", "gia sản", "遗产", "分家",
        "inheritance"),
    "Nghiệp báo ngoại tình": (
        "ngoại tình", "bồ nhí", "phản bội", "出轨", "affair", "cheated"),
    "Cô đơn tuổi già": (
        "cô đơn", "viện dưỡng lão", "sống một mình", "空巢", "养老院",
        "nursing home"),
    "Trọng nam khinh nữ": (
        "trọng nam", "khinh nữ", "重男轻女", "son preference"),
    "Giúp việc và chủ nhà": (
        "giúp việc", "người ở", "bảo mẫu", "保姆", "housekeeper"),
    "Mâu thuẫn con rể mẹ vợ": (
        "con rể", "mẹ vợ", "女婿", "岳母", "son-in-law"),
    "Gia đình và lòng tham": (
        "tham lam", "tiền bạc", "chiếm nhà", "lừa tiền", "贪", "money",
        "greed"),
}

EMOTION_TERMS: Dict[str, Tuple[str, ...]] = {
    "Rùng mình": ("tâm linh", "chuyện ma", "báo mộng", "điềm báo", "灵异", "鬼",
                  "闹鬼", "托梦", "gõ cửa", "nghĩa địa"),
    "Phẫn nộ": ("bất hiếu", "phản bội", "đuổi", "lừa", "đánh", "cướp", "出轨"),
    "Xót xa": ("cô đơn", "khóc", "mất", "bệnh", "nghèo", "qua đời", "孤独"),
    "Nghẹn lòng": ("hy sinh", "nhịn", "chịu đựng", "ân hận", "hối hận"),
    "Hạnh phúc": ("đoàn tụ", "tha thứ", "bình yên", "hạnh phúc", "sum họp"),
    "Sốc": ("bí mật", "sự thật", "không ngờ", "bất ngờ", "真相", "秘密"),
}

ARCHETYPE_TERMS: Dict[str, Tuple[str, ...]] = {
    "Người ông kể chuyện xưa": ("ông kể", "ông nội", "ông ngoại", "老爷爷", "老人讲"),
    "Người bà giữ bí mật làng": ("bà kể", "bà nội", "bà ngoại", "奶奶", "婆婆讲"),
    "Người mẹ chồng khắc nghiệt": ("mẹ chồng", "婆婆"),
    "Nàng dâu chịu thương chịu khó": ("nàng dâu", "con dâu", "儿媳"),
    "Đứa con bất hiếu": ("bất hiếu", "không nuôi", "不孝"),
    "Người mẹ già hy sinh": ("mẹ già", "bà lão", "母亲", "老人"),
    "Người chồng phản bội": ("chồng ngoại tình", "bồ nhí", "丈夫出轨"),
    "Người vợ nhẫn nhịn": ("vợ", "chịu đựng", "妻子"),
    "Kẻ tham gia sản": ("thừa kế", "di chúc", "gia sản", "遗产"),
    "Người hàng xóm biết chuyện": ("hàng xóm", "邻居"),
}

TWIST_TERMS = (
    "bí mật", "sự thật", "hóa ra", "không ngờ", "bất ngờ", "di chúc",
    "xét nghiệm", "đứa con", "đổi tráo", "lật mặt", "真相", "原来", "秘密",
    "báo mộng", "điềm báo", "người âm", "托梦", "灵异",
    "turns out", "secret", "revealed")
HOOK_TERMS = (
    "đuổi", "ngoại tình", "thừa kế", "mất tích", "ly hôn", "đám tang",
    "tái hôn", "bất hiếu", "tranh chấp", "cướp", "lừa", "报应", "出轨",
    "chuyện ma", "tâm linh", "báo mộng", "nghĩa địa", "灵异", "鬼故事",
    "AITA", "inheritance", "divorce")


def _term_score(text: str, terms: Iterable[str]) -> int:
    folded = text.casefold()
    return sum(folded.count(term.casefold()) for term in terms)


def _rank_labels(text: str, groups: Dict[str, Sequence[str]], limit: int) -> List[str]:
    scores = [(name, _term_score(text, terms)) for name, terms in groups.items()]
    found = [name for name, score in sorted(scores, key=lambda item: item[1], reverse=True)
             if score > 0]
    return found[:limit]


def _headline_situation(record: Dict[str, Any], theme: str) -> str:
    localized = str(record.get("title_localized") or "").strip()
    language = str(record.get("language") or "").lower()
    # Chỉ tận dụng tiêu đề nguồn khi nó đã là tiếng Việt. Tiêu đề Trung/Anh
    # không được giả làm "Tiêu đề Việt" trong chế độ dự phòng offline.
    title = localized or (record.get("title_original") if language == "vi" else "") or ""
    title = re.sub(r"[|:—–-]+", " ", str(title)).strip()
    title = re.sub(r"\s+", " ", title)
    if 16 <= len(title) <= 62:
        return title.upper()
    situations = {
        "Cực linh dị · Kinh dị rùng rợn": "3 GIỜ SÁNG TIẾNG GÕ CỬA GỌI ĐÚNG TÊN NGƯỜI ĐÃ CHẾT",
        "Bí ẩn · Trinh thám giật gân": "CAMERA QUAY THẤY BÓNG NGƯỜI ĐI VÀO NHƯNG PHÒNG TRỐNG KHÔNG",
        "Tâm linh ông bà kể": "BÀ NGOẠI KỂ LẠI TIẾNG GÕ CỬA SAU ĐÊM GIỖ",
        "Mẹ chồng nàng dâu": "MẸ CHỒNG ĐUỔI CON DÂU KHỎI NHÀ GIỮA ĐÊM",
        "Con cái bất hiếu": "BA NGƯỜI CON TRANH NHÀ NHƯNG KHÔNG AI NUÔI MẸ",
        "Tình yêu xế chiều": "BÀ 68 TUỔI TÁI HÔN KHIẾN CẢ NHÀ PHẢN ĐỐI",
        "Tranh chấp thừa kế": "TỜ DI CHÚC XUẤT HIỆN NGAY TRƯỚC NGÀY CHIA ĐẤT",
        "Nghiệp báo ngoại tình": "NGƯỜI CHỒNG GIẤU BÍ MẬT SUỐT 20 NĂM",
        "Cô đơn tuổi già": "BỐ GIÀ BỊ BỎ LẠI TRONG CĂN NHÀ TRỐNG",
    }
    return situations.get(theme, "BÍ MẬT GIA ĐÌNH BẤT NGỜ BỊ PHƠI BÀY")


def _make_titles(record: Dict[str, Any], theme: str, emotion: str) -> List[str]:
    situation = _headline_situation(record, theme)
    extreme_horror = theme == "Cực linh dị · Kinh dị rùng rợn"
    mystery = theme == "Bí ẩn · Trinh thám giật gân"
    spiritual = theme == "Tâm linh ông bà kể"
    if extreme_horror:
        hooks = [
            "Truyện Ma Cực Rợn", "Nghe Mà Dựng Tóc Gáy", "Cảnh Báo Không Nghe Một Mình",
            "Linh Dị Có Thật", "Truyện Ma Canh Ba", "Ám Ảnh Đêm Khuya",
            "Quy Tắc Kinh Dị", "Chuyện Ma Cấm Kỵ",
        ]
        tails = [
            "Truyện Ma Đêm Khuya", "Truyện Linh Dị Kinh Dị", "Truyện Ma Có Thật",
            "Truyện Ma Canh Ba", "Truyện Ma Đêm Khuya", "Truyện Linh Dị Kinh Dị",
            "Truyện Ma Có Thật", "Truyện Ma Canh Ba",
        ]
    elif mystery:
        hooks = [
            "Nghe Mà Lạnh Sống Lưng", "Bí Ẩn Chưa Lời Giải", "Càng Nghe Càng Rợn",
            "Sự Thật Kinh Hoàng", "Ám Ảnh Đời Thật", "Lỗi Thực Tại Có Thật",
            "Trinh Thám Xoắn Não", "Nghe Mà Sốc Tận Óc",
        ]
        tails = [
            "Truyện Bí Ẩn Đêm Khuya", "Trinh Thám Giật Gân", "Chuyện Lạ Đời Thật",
            "Truyện Bí Ẩn Đêm Khuya", "Trinh Thám Giật Gân", "Chuyện Lạ Đời Thật",
            "Truyện Bí Ẩn Đêm Khuya", "Trinh Thám Giật Gân",
        ]
    elif spiritual:
        hooks = [
            "Nghe Mà Lạnh Gáy", "Chuyện Ông Bà Kể", "Nghe Mà Rùng Mình",
            "Chuyện Làng Quê Kỳ Bí", "Truyện Ma Dân Gian", "Nghe Mà Sốc",
            "Quả Báo Tâm Linh", "Ám Ảnh Đêm Khuya",
        ]
        tails = [
            "Kể Chuyện Tâm Linh", "Truyện Ma Đêm Khuya", "Kể Chuyện Làng Quê",
            "Kể Chuyện Tâm Linh", "Chuyện Ông Bà Kể", "Truyện Ma Đêm Khuya",
            "Kể Chuyện Làng Quê", "Kể Chuyện Tâm Linh",
        ]
    else:
        hooks = [
            "Nghe Mà Thấm", "Nghe THẤM Tận Xương", "Nghe Là Khóc",
            "Nghe Mà Nghẹn Lòng", "Nghe Mà Rơi Nước Mắt", "Nghe Sướng Lỗ Tai",
            "Nghe Mà Sốc", "Màn Lật Kèo Đỉnh Cao",
        ]
        tails = [
            "Kể Chuyện Đêm Khuya", "Đọc Truyện Đêm Khuya", "Kể Chuyện Tuổi Già",
            "Kể Chuyện Làng Quê", "Kể Chuyện Đêm Khuya", "Chuyện Gia Đình Kịch Tính",
            "Đọc Truyện Đêm Khuya", "Kể Chuyện Làng Quê",
        ]
    variations = [
        situation,
        situation.replace("BÍ MẬT", "SỰ THẬT"),
        situation.replace("NGƯỜI CHỒNG", "CHỒNG GIÀ"),
        situation.replace("CẢ NHÀ", "CÁC CON"),
        situation + " SAU BỮA CƠM GIỖ",
        situation.replace("GIỮA ĐÊM", "TRƯỚC MẶT HỌ HÀNG"),
        situation.replace("20 NĂM", "30 NĂM"),
        situation.replace("BẤT NGỜ", "SAU NGÀY GIỖ"),
    ]
    out: List[str] = []
    for hook, body, tail in zip(hooks, variations, tails):
        value = f"{hook} : {body} | {tail}"
        if len(value) > 100:
            room = max(18, 100 - len(hook) - len(tail) - 7)
            body = body[:room].rsplit(" ", 1)[0]
            value = f"{hook} : {body} | {tail}"
        if value not in out:
            out.append(value)
    while len(out) < 8:
        out.append(f"Nghe Mà Thấm : {situation[:48]} | Kể Chuyện Tuổi Già")
    return out[:8]


def _fallback_rewrite_material(theme: str, archetypes: Sequence[str],
                               situation: str) -> Dict[str, Any]:
    """Hồ sơ an toàn khi chưa gọi được AI: khớp đúng thể loại rùng rợn / bí ẩn / gia đình."""
    lead = archetypes[0] if archetypes else "nhân vật chính"
    if theme == "Cực linh dị · Kinh dị rùng rợn":
        scenes = [
            f"Biến cố rợn người mở màn quanh {situation.lower()}, xảy ra lúc nửa đêm khiến người trong cuộc lạnh sống lưng.",
            "Xuất hiện một quy tắc/dị tượng kỳ quái lặp lại đúng giờ, mọi người cố gạt đi là trùng hợp nhưng dấu vết để lại không thể chối cãi.",
            "Một người trong nhà vô tình phá vỡ điều cấm kỵ, từ đó những hiện tượng tâm linh tấn công trực diện và ngạt thở hơn.",
            "Bầu không khí cô lập hoàn toàn, âm thanh lạ và ánh nhìn vô hình bủa vây, mọi cách lý giải khoa học đều sụp đổ.",
            "Một chi tiết cũ tưởng vô hại từ chương 1 bỗng khớp lại, phơi bày sự thật tâm linh rợn tóc gáy.",
        ]
        twists = [
            "Người vẫn đồng hành, nhắn tin hoặc giúp đỡ nhân vật suốt những đêm kinh hoàng thực chất đã mất từ trước khi chuyện bắt đầu.",
            "Vật trấn yểm hay căn phòng được khóa chặt tưởng để ngăn thứ bên ngoài thực ra đang giam giữ bí mật ngay bên trong.",
        ]
        brief = (
            "[PHONG CÁCH: CỰC LINH DỊ · RÙNG RỢN · CÚ LẬT TÂM LINH]\n"
            "MỤC TIÊU: Viết một truyện ma kinh dị Việt Nam hoàn toàn mới, rùng rợn đặc quánh, "
            "có quy tắc ám ảnh và cú lật siêu nhiên rợn tóc gáy (cấm biến thành kẻ trộm giả ma).\n"
            f"TIỀN ĐỀ MỚI: Mở truyện bằng dị tượng: {situation.lower()}.\n"
            "NHỊP LEO THANG KINH DỊ: " + " ".join(f"({i + 1}) {scene}" for i, scene in enumerate(scenes)) + "\n"
            "CHẤT LIỆU CÚ LẬT RỢN NGƯỜI: " + " ".join(twists) + "\n"
        )
    elif theme == "Bí ẩn · Trinh thám giật gân":
        scenes = [
            f"Nghịch lý khó giải thích mở màn quanh {situation.lower()} khiến mọi chứng cứ đều mâu thuẫn nhau.",
            "Manh mối đầu tiên xuất hiện từ một vật cũ/đoạn ghi hình, nhưng nhân chứng duy nhất lại cố giấu điều gì đó.",
            "Người thân thiết nhất bất ngờ hành xử lệch chuẩn so với ký ức, tạo cảm giác lạnh sống lưng và hoang mang tột độ.",
            "Cuộc điều tra đẩy nhân vật vào góc khuất nguy hiểm, khi kẻ đứng sau bắt đầu xóa dấu vết.",
            "Tất cả mảnh ghép bất ngờ khớp thành một sự thật đảo ngược hoàn toàn nhận thức từ đầu truyện.",
        ]
        twists = [
            "Người đang tỏ ra giúp tìm sự thật chính là kẻ dàn dựng mọi manh mối sai lệch ngay từ đầu.",
            "Mốc thời gian mà mọi người tin chắc bị lệch đúng một đêm, đảo ngược hoàn toàn danh tính nạn nhân.",
        ]
        brief = (
            "[PHONG CÁCH: BÍ ẨN · TRINH THÁM GIẬT GÂN · LẬT KÈO TÂM LÝ]\n"
            "MỤC TIÊU: Viết truyện bí ẩn giật gân Việt Nam hoàn toàn mới, nhịp căng thẳng và cú lật tâm lý 180 độ.\n"
            f"TIỀN ĐỀ MỚI: Mở đầu bằng nghịch lý: {situation.lower()}.\n"
            "NHỊP ĐIỀU TRA: " + " ".join(f"({i + 1}) {scene}" for i, scene in enumerate(scenes)) + "\n"
            "CHẤT LIỆU CÚ LẬT: " + " ".join(twists) + "\n"
        )
    else:
        scenes = [
            f"Biến cố mở màn cụ thể quanh {situation.lower()}, xảy ra trước mặt người thân.",
            f"Một dấu hiệu nhỏ cho thấy {lead.lower()} đang che giấu hoặc chịu đựng điều gì đó.",
            "Một lời nói dối để giữ hòa khí khiến một người bị tổn thương thật.",
            f"Áp lực tiền bạc hoặc lời dị nghị trong xóm làm mâu thuẫn {theme.lower()} bùng lên.",
            "Một vật chứng đời thường xuất hiện, đảo ngược cách mọi người nhìn sự việc.",
        ]
        twists = [
            "Người tưởng là có lỗi lại đang âm thầm bảo vệ một người khác hoặc nắm bằng chứng lật ngược thế cờ.",
            "Quyền lợi tiền bạc chỉ là bề mặt; bí mật chôn giấu nhiều năm mới là cú đánh chí mạng.",
        ]
        brief = (
            "[PHONG CÁCH: GIA ĐÌNH KỊCH TÍNH · PHẢN ĐÒN HẢ HÊ]\n"
            "MỤC TIÊU: Viết một truyện gia đình Việt Nam hoàn toàn mới, kịch tính sắc nét, không dịch và "
            "không kể lại truyện nguồn.\n"
            f"TIỀN ĐỀ MỚI: Khai thác chủ đề {theme.lower()} qua một gia đình Việt Nam. Mở truyện bằng sự việc: {situation.lower()}.\n"
            "NHỊP KỊCH TÍNH: " + " ".join(f"({i + 1}) {scene}" for i, scene in enumerate(scenes)) + "\n"
            "CHẤT LIỆU CÚ LẬT: " + " ".join(twists) + "\n"
        )
    brief += (
        "RÀNG BUỘC SÁNG TÁC: Đổi toàn bộ tên, địa danh, quan hệ, số liệu, vật chứng, "
        "thứ tự sự việc và lời văn; không dùng tên riêng hoặc câu chữ của nguồn."
    )
    if theme == "Tâm linh ông bà kể":
        brief = "[PHONG CÁCH: DÂN GIAN TÂM LINH VIỆT · RÙNG MÌNH & NHÂN QUẢ]\n" + brief
    return {"main_hook": scenes[0], "high_tension_scenes": scenes,
            "plot_twists": twists,
            "must_change": ["tên", "địa danh", "quan hệ", "số liệu",
                            "vật chứng", "diễn biến", "lời văn"],
            "rewrite_brief": brief}


def _make_descriptions(record: Dict[str, Any], theme: str, emotion: str) -> List[str]:
    source_note = "Câu chuyện được sáng tạo lại từ một mô-típ gia đình, toàn bộ nhân vật và bối cảnh đều hư cấu."
    return [
        f"Một biến cố về {theme.lower()} đã đẩy cả gia đình đến lúc phải đối diện sự thật. "
        f"Câu chuyện mang màu sắc {emotion.lower()}, có nhiều lớp mâu thuẫn và những lựa chọn khiến người nghe phải suy ngẫm. "
        f"{source_note} Cô chú, anh chị hãy để lại cảm nhận và đăng ký để đồng hành cùng những câu chuyện mới. #kechuyen #tuoigia #giadinh",
        f"Khi tình thân bị thử thách bởi {theme.lower()}, ai mới là người giữ được nghĩa tình? "
        "Bản kể tập trung vào xung đột đời thường, cách đối nhân xử thế và bài học dành cho mỗi gia đình Việt. "
        f"{source_note} Mời mọi người nghe đến cuối và chia sẻ góc nhìn của mình. #truyendemkhuya #langque #chuyengiadinh",
        f"Từ một tình huống {emotion.lower()}, câu chuyện mở ra những bí mật, hiểu lầm và món nợ tình thân kéo dài nhiều năm. "
        "Nội dung đã được biên tập thành truyện Việt mới, không phải bản dịch nguyên văn. "
        "Nếu thấy ý nghĩa, cô chú anh chị nhớ bật chuông và để lại bình luận. #goctruyen #kechuyentuoiGia #nhanqua",
    ]


def heuristic_analysis(record: Dict[str, Any]) -> Dict[str, Any]:
    text = "\n".join([
        str(record.get("title_original") or ""),
        str(record.get("title_localized") or ""),
        str(record.get("content") or record.get("raw_content") or ""),
    ])
    themes = _rank_labels(text, THEME_TERMS, 4) or ["Gia đình và lòng tham"]
    emotions = _rank_labels(text, EMOTION_TERMS, 2) or ["Nghẹn lòng"]
    archetypes = _rank_labels(text, ARCHETYPE_TERMS, 6) or ["Người thân trong gia đình"]
    hook_hits = _term_score(text, HOOK_TERMS)
    twist_hits = _term_score(text, TWIST_TERMS)
    has_number = bool(re.search(r"\b\d{1,3}\b", text))
    has_quote = bool(re.search(r"[\"“”']", text))
    word_count = int(record.get("word_count") or count_words(text))
    hook = min(10, max(1, 4 + min(4, hook_hits) + int(has_number) + int(has_quote)))
    twist = min(10, max(1, 3 + min(5, twist_hits) + int(has_number)))
    duration = round(max(1, word_count / 150.0), 1)
    ease = "Cao" if 1200 <= word_count <= 15000 else "Trung" if word_count <= 24000 else "Thấp"
    priority = round(hook * .45 + twist * .40 + ({"Cao": 10, "Trung": 6, "Thấp": 3}[ease]) * .15, 1)
    recommendation = "Nên làm" if priority >= 7.2 else "Chờ đợi" if priority >= 5.5 else "Không nên làm"
    theme = themes[0]
    emotion = emotions[0]
    titles = _make_titles(record, theme, emotion)
    situation = _headline_situation(record, theme)
    material = _fallback_rewrite_material(theme, archetypes, situation)
    descriptions = _make_descriptions(record, theme, emotion)
    thumbnails = [
        {"description": f"Cận cảnh hai thế hệ đối đầu trong căn nhà làng quê, chủ đề {theme.lower()}",
         "colors": "đỏ sẫm, vàng ấm, đen", "text": "SỰ THẬT LỘ RA"},
        {"description": "Người mẹ già ngồi bên mâm cơm nguội, phía sau là các con đang tranh cãi",
         "colors": "xanh đêm, cam, trắng", "text": "KHÔNG AI NUÔI MẸ"},
        {"description": "Một tờ giấy quan trọng trên bàn thờ, mọi người bàng hoàng nhìn nhau",
         "colors": "nâu gỗ, đỏ, vàng", "text": "TỜ GIẤY CUỐI CÙNG"},
    ]
    keywords = list(dict.fromkeys(themes + [emotion, "chuyện gia đình", "tuổi già", "nhân quả"]))[:8]
    tags = ["kể chuyện đêm khuya", "chuyện tuổi già", "chuyện làng quê"] + themes[:3]
    if theme == "Tâm linh ông bà kể":
        tags = ["chuyện tâm linh", "chuyện ông bà kể", "chuyện làng quê",
                "kể chuyện đêm khuya"] + themes[:3]
    series = f"Series {theme} · {archetypes[0]}"
    outline = (
        f"Phần 1 — Mở nút: Giới thiệu {archetypes[0].lower()} và biến cố về {theme.lower()}.\n"
        f"Phần 2 — Leo thang: Mâu thuẫn gia đình dồn dập, các nhân vật buộc phải chọn bên.\n"
        "Phần 3 — Cao trào: Một sự thật quan trọng xuất hiện; dừng trước kết cục để biên tập phát triển truyện mới."
    )
    return {
        "title_localized": situation.title(),
        "primary_genre": theme,
        "emotion": emotion,
        "hook_score": hook,
        "plot_twist_score": twist,
        "themes": themes,
        "archetypes": archetypes,
        "keywords": keywords,
        "tags": list(dict.fromkeys(tags)),
        "estimated_duration_minutes": duration,
        "series": series,
        "titles": titles,
        **material,
        "descriptions": descriptions,
        "thumbnails": thumbnails,
        "outline": outline,
        "main_characters": archetypes[:5],
        "production_ease": ease,
        "priority_score": priority,
        "recommendation": recommendation,
        "best_publish_time": "19:30–21:00, ưu tiên Thứ Năm hoặc Chủ Nhật",
        "analysis_provider": "heuristic",
        "analysis_error": "",
        "status": "analyzed",
    }
