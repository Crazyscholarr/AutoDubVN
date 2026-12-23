"""Chuẩn hóa truy vấn đa ngôn ngữ (Việt ↔ Trung ↔ Anh), nhận diện chủ đề & lọc rác."""
from __future__ import annotations

import json
import re
import unicodedata
from typing import Dict, Iterable, List, Optional, Sequence, Tuple


def strip_vi_accents(text: str) -> str:
    """Bỏ dấu tiếng Việt và gom chữ thường để so khớp bền với lỗi gõ thiếu dấu."""
    raw = str(text or "").strip().casefold()
    if not raw:
        return ""
    raw = raw.replace("đ", "d")
    decomposed = unicodedata.normalize("NFKD", raw)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", stripped).strip()


def _squash_repeats(token: str) -> str:
    """Rút gọn lỗi gõ đúp phím tiếng Việt như 'ttrung' -> 'trung', 'truyenn' -> 'truyen'."""
    return re.sub(r"([a-z])\1+", r"\1", str(token or ""))


def _compact_norm(text: str) -> str:
    """Chuỗi chuẩn hóa không khoảng trắng (giữ CJK + chữ Latin không dấu + số)."""
    ascii_vi = strip_vi_accents(text)
    return re.sub(r"[^\w\u3400-\u9fff]+", "", ascii_vi)


# Các từ đệm chung chung không đại diện cho chủ đề cụ thể của câu chuyện.
_GENERIC_QUERY_WORDS = {
    # Vietnamese filler
    "truyen", "chuyen", "ke", "doc", "nghe", "tim", "kiem", "hay", "moi", "nhat",
    "co", "that", "doi", "thuong", "dem", "khuya", "audio", "ngan", "dai", "full",
    "tap", "phan", "ve", "cua", "cho", "nguoi", "viet", "nam", "dan", "gian",
    "online", "chu", "video", "kich", "ban", "y", "tuong",
    # Chinese filler
    "故事", "真实经历", "亲身经历", "真实故事", "故事大全", "民间故事", "小说",
    "真实", "经历", "民间", "农村", "乡村", "老人", "讲述", "老人讲", "完整版",
    # English filler
    "story", "stories", "true", "real", "experience", "tale", "reddit",
}


# Bản đồ chủ đề Việt ↔ Trung ↔ Anh phục vụ tìm kiếm chuẩn xác và chấm liên quan cứng.
# Mỗi mục gồm:
# - id: mã khái niệm
# - genre: "spiritual" | "family"
# - triggers: chuỗi nhận diện (không dấu tiếng Việt / chữ Hán / tiếng Anh)
# - vi_queries: cụm tìm trên web truyện & báo Việt
# - zh_queries: cụm tìm chuẩn dân gian / đời thật Trung Quốc
# - en_queries: cụm tìm trên Reddit / nguồn Anh
# - core_terms: từ khóa cốt lõi (trùng 1 cụm là đạt ngưỡng sát chủ đề)
# - related_terms: từ khóa vệ tinh (trùng >= 2 cụm + đúng thể loại vẫn đạt)
TOPIC_CONCEPTS: Tuple[Dict, ...] = (
    {
        "id": "ho_so_tuyet_mat_1978",
        "genre": "spiritual",
        "tone": "classified_archive",
        "triggers": (
            "ho so tuyet mat", "ho so mat", "du an aurora", "project aurora", "nam cuc 1978",
            "mau vat sinh hoc", "phong thi nghiem ngam", "bang vhs", "cuon bang", "giai mat",
            "analog horror", "found footage", "antarctica", "declassified", "biological specimen",
            "绝密档案", "南极", "伪纪录片", "模拟恐怖", "未知生物", "秘密实验",
        ),
        "vi_queries": ("hồ sơ tuyệt mật bí ẩn Nam Cực", "phòng thí nghiệm ngầm bí mật kỳ bí", "bí ẩn rùng rợn chưa lời giải"),
        "zh_queries": ("绝密档案 南极 未知生物 诡异", "伪纪录片 秘密实验 恐怖 档案", "模拟恐怖 异常 录像带"),
        "en_queries": ("declassified antarctica research station horror", "secret underground laboratory specimen nosleep", "found footage classified tape anomaly"),
        "core_terms": (
            "tuyệt mật", "giải mật", "nam cực", "mẫu vật", "phòng thí nghiệm", "băng vhs", "hồ sơ",
            "antarctica", "classified", "declassified", "specimen", "facility", "bunker", "tape", "vhs",
            "绝密", "档案", "南极", "实验", "未知生物", "伪纪录片", "录像",
        ),
        "related_terms": (
            "dị thường", "mất tích", "nhật ký", "tín hiệu", "thực thể", "phong tỏa", "1978",
            "anomaly", "entity", "expedition", "redacted", "outpost", "log", "signal",
            "异常", "诡异", "机密", "封锁", "怪物",
        ),
    },
    {
        "id": "scp_di_thuong_day_bien",
        "genre": "spiritual",
        "tone": "classified_archive",
        "triggers": (
            "scp", "thuc the di thuong", "quan thuc", "day bien sau", "ranh mariana",
            "quai vat day bien", "tin hieu sonar", "backrooms",
            "deep sea", "mariana trench", "sonar", "containment breach", "thalassophobia",
            "异常收容", "深海巨物", "深海恐怖", "收容失效",
        ),
        "vi_queries": ("bí ẩn đáy biển sâu rãnh Mariana", "hồ sơ SCP dị thường kinh dị", "sinh vật kỳ lạ đáy đại dương"),
        "zh_queries": ("深海巨物 未知生物 恐怖 诡异", "SCP 异常收容 诡异 档案", "马里亚纳海沟 神秘生物 真实"),
        "en_queries": ("deep sea anomaly submarine horror", "SCP containment breach entity", "mariana trench creature nosleep"),
        "core_terms": (
            "scp", "dị thường", "quản thúc", "đáy biển", "mariana", "sonar", "tàu lặn", "thực thể",
            "containment", "anomaly", "submarine", "deep sea", "trench", "entity", "creature",
            "深海", "收容", "异常", "巨物", "海沟", "声呐",
        ),
        "related_terms": (
            "khổng lồ", "tín hiệu", "rùng rợn", "biến mất", "hồ sơ", "bí ẩn",
            "abyss", "ocean", "signal", "classified", "classified file", "recording",
            "诡异", "恐怖", "失踪", "未知",
        ),
    },
    {
        "id": "quy_tac_kinh_di",
        "genre": "spiritual",
        "tone": "horror_extreme",
        "triggers": (
            "quy tac kinh di", "luat le kinh di", "cam ky nua dem", "quy tac sinh ton",
            "quy tac phong tro", "quy tac benh vien", "quy tac nha co",
            "规则怪谈", "怪谈规则", "生存规则", "守则", "rules horror", "ruleshorror",
        ),
        "vi_queries": ("quy tắc kinh dị", "truyện ma cấm kỵ nửa đêm", "truyện ma kinh dị có thật"),
        "zh_queries": ("规则怪谈 恐怖 细思极恐", "规则怪谈 诡异 故事", "中式恐怖 禁忌规则"),
        "en_queries": ("rules horror", "list of rules night shift", "rules to survive"),
        "core_terms": (
            "quy tắc kinh dị", "quy tắc", "cấm kỵ", "điều cấm", "không được quay đầu",
            "sau 12 giờ", "nửa đêm", "luật lệ",
            "规则怪谈", "规则", "守则", "禁忌", "细思极恐", "rules", "rule #", "do not look",
        ),
        "related_terms": (
            "rùng rợn", "lạnh gáy", "kinh dị", "quỷ dị", "hành lang", "gõ cửa", "bóng đen",
            "诡异", "恐怖", "灵异", "半夜", "怪谈", "creepy", "entity", "midnight",
        ),
    },
    {
        "id": "nghi_ky_ron_nguoi",
        "genre": "spiritual",
        "tone": "horror_extreme",
        "triggers": (
            "nghi ky ron nguoi", "nghi ky ron toc gay", "cu lat kinh di", "linh di cuc ron",
            "cuc linh di", "truyen ma cuc ron", "rung ron bat ngo", "xoan nao kinh di",
            "细思极恐", "恐怖反转", "中式恐怖", "极度恐怖", "悬疑恐怖",
        ),
        "vi_queries": ("truyện ma kinh dị bất ngờ", "chuyện ma rùng rợn có thật", "truyện ma ám ảnh"),
        "zh_queries": ("细思极恐 恐怖故事 反转", "中式恐怖 灵异 反转", "细思极恐 鬼故事 结局"),
        "en_queries": ("chilling plot twist horror", "scary story twist ending", "nosleep terrifying twist"),
        "core_terms": (
            "kinh dị", "rùng rợn", "lạnh gáy", "ám ảnh", "cú lật", "sự thật kinh hoàng",
            "细思极恐", "反转", "恐怖", "诡异", "吓人", "中式恐怖",
            "twist", "terrifying", "horrifying", "realized", "dead all along",
        ),
        "related_terms": (
            "hồn ma", "quỷ", "nửa đêm", "gương", "bức ảnh", "tiếng gọi", "xác chết",
            "灵异", "鬼故事", "诡异经历", "阴森", "毛骨悚然", "haunted", "ghost", "nightmare",
        ),
    },
    {
        "id": "dam_cuoi_ma_hinh_nhan",
        "genre": "spiritual",
        "tone": "horror_extreme",
        "triggers": (
            "dam cuoi ma", "minh hon", "co dau ma", "hinh nhan giay", "nguoi giay",
            "xe hoa ma", "kieu hoa ma", "ma cuoi",
            "冥婚", "阴婚", "鬼新娘", "纸人", "扎纸人", "红嫁衣", "配阴婚",
        ),
        "vi_queries": ("đám cưới ma", "cô dâu ma", "hình nhân giấy chuyện ma"),
        "zh_queries": ("冥婚 纸人 中式恐怖 灵异", "阴婚 鬼新娘 恐怖故事", "扎纸人 民间恐怖"),
        "en_queries": ("ghost bride horror", "cursed wedding horror", "paper doll haunted"),
        "core_terms": (
            "đám cưới ma", "minh hôn", "cô dâu ma", "hình nhân giấy", "người giấy", "áo cưới đỏ",
            "冥婚", "阴婚", "鬼新娘", "纸人", "扎纸", "红嫁衣", "配阴婚", "ghost bride",
        ),
        "related_terms": (
            "quan tài", "bùa ngải", "đêm tân hôn", "nhà cổ", "oan hồn", "hiến tế",
            "棺材", "诡异", "灵异", "恐怖", "中式恐怖", "咒怨",
        ),
    },
    {
        "id": "nha_xac_benh_vien_dem",
        "genre": "spiritual",
        "tone": "horror_extreme",
        "triggers": (
            "nha xac", "nha dai the", "truc dem benh vien", "benh vien ma", "phong mo",
            "truc ca dem", "bao ve ca dem", "hanh lang benh vien",
            "太平间", "停尸房", "医院夜班", "医院灵异", "值夜班", "尸体",
        ),
        "vi_queries": ("trực đêm nhà xác chuyện ma", "bệnh viện ma ám", "nhà đại thể chuyện ma"),
        "zh_queries": ("太平间 夜班 灵异 恐怖", "医院 停尸房 鬼故事 真实", "夜班 保安 诡异经历"),
        "en_queries": ("morgue night shift horror", "hospital ghost night shift", "security guard horror"),
        "core_terms": (
            "nhà xác", "nhà đại thể", "bệnh viện", "trực đêm", "ca đêm", "phòng mổ", "xác chết",
            "太平间", "停尸房", "医院", "夜班", "值班", "尸体", "morgue", "hospital", "night shift",
        ),
        "related_terms": (
            "hành lang", "thang máy", "băng ca", "phòng 404", "bóng trắng", "lạnh toát",
            "走廊", "电梯", "灵异", "恐怖", "诡异", "撞鬼", "elevator", "corpse",
        ),
    },
    {
        "id": "lang_cam_ky",
        "genre": "spiritual",
        "tone": "horror_extreme",
        "triggers": (
            "lang cam ky", "ngoi lang cam", "lang ma", "tap tuc rung ron", "hiến tế",
            "hien te", "lang co bi nguyen", "thon ma",
            "禁忌村", "鬼村", "诡异习俗", "献祭", "封门村", "深山老村", "怪村",
        ),
        "vi_queries": ("ngôi làng ma ám", "làng cấm kỵ chuyện ma", "tập tục rùng rợn chuyện ma"),
        "zh_queries": ("禁忌村 诡异习俗 恐怖故事", "封门村 鬼村 灵异", "深山 村子 献祭 恐怖"),
        "en_queries": ("cursed village horror", "isolated village ritual horror", "forbidden town nosleep"),
        "core_terms": (
            "ngôi làng", "làng ma", "làng cấm", "tập tục", "hiến tế", "lời nguyền", "thôn hoang",
            "禁忌村", "鬼村", "封门村", "习俗", "献祭", "诅咒", "cursed village", "ritual",
        ),
        "related_terms": (
            "núi rừng", "sương mù", "cấm ra ngoài", "già làng", "miếu cổ", "mất tích",
            "深山", "雾", "恐怖", "灵异", "诡异", "失踪",
        ),
    },
    {
        "id": "loi_thuc_tai_bi_an",
        "genre": "mystery",
        "tone": "thriller_mystery",
        "triggers": (
            "loi thuc tai", "nguoi gia mao", "song trung", "nguoi than khac la",
            "the gioi song song", "hien tuong ky la", "vong lap thoi gian",
            "替身", "平行世界", "时间循环", "细思极恐 真实", "glitch in the matrix", "doppelganger",
        ),
        "vi_queries": ("hiện tượng kỳ lạ không lời giải", "người thân bỗng khác lạ chuyện rợn", "bí ẩn rùng mình"),
        "zh_queries": ("细思极恐 诡异 真实经历 替身", "平行世界 灵异 真实经历", "诡异事件 真相 细思极恐"),
        "en_queries": ("glitch in the matrix", "mimic doppelganger", "uncanny family member"),
        "core_terms": (
            "lỗi thực tại", "giả mạo", "khác lạ", "song trùng", "vòng lặp", "không lời giải",
            "替身", "细思极恐", "诡异", "平行世界", "一模一样", "glitch", "doppelganger", "mimic",
        ),
        "related_terms": (
            "gương", "ký ức", "bức ảnh", "biến mất", "rùng mình", "sởn gai ốc",
            "镜子", "记忆", "照片", "消失", "不对劲", "uncanny", "unexplained",
        ),
    },
    {
        "id": "trinh_tham_mat_tich",
        "genre": "mystery",
        "tone": "thriller_mystery",
        "triggers": (
            "mat tich bi an", "can phong khoa kin", "trinh tham", "an mang bi an",
            "nhat ky bi mat", "rinh rap", "ke la mat", "thoat chet",
            "悬疑", "失踪", "密室", "凶手", "日记 秘密", "尾随", "细思极恐 案件",
        ),
        "vi_queries": ("vụ mất tích bí ẩn", "bí mật rùng rợn trong nhà", "cuốn nhật ký bí mật"),
        "zh_queries": ("悬疑 反转 失踪 真相", "细思极恐 密室 凶手 反转", "真实 诡异 失踪 案件"),
        "en_queries": ("unexplained disappearance mystery", "creepy encounter intruder", "hidden room secret"),
        "core_terms": (
            "mất tích", "phòng khóa kín", "hung thủ", "bí mật", "nhật ký", "rình rập", "án mạng",
            "悬疑", "失踪", "密室", "凶手", "日记", "尾随", "真相", "disappearance", "intruder", "stalker",
        ),
        "related_terms": (
            "cảnh sát", "nhân chứng", "dấu vết", "tầng hầm", "lật mặt", "không ngờ",
            "警方", "目击", "地下室", "反转", "细思极恐", "basement", "locked room",
        ),
    },
    {
        "id": "phan_don_qua_bao_soc",
        "genre": "family",
        "tone": "family_drama",
        "triggers": (
            "phan don ha he", "lat keo", "boc tran am muu", "tra dua cao tay",
            "pro revenge", "revenge", "karma family", "反杀", "拆穿", "反转 报复",
        ),
        "vi_queries": ("phản đòn hả hê gia đình", "bóc trần âm mưu thừa kế", "lật mặt kẻ phản bội"),
        "zh_queries": ("反转 拆穿 报应 真实故事", "反杀 恶婆婆 遗产 反转", "出轨 拆穿 报复 真实"),
        "en_queries": ("pro revenge family", "karma inheritance update", "exposed cheating revenge"),
        "core_terms": (
            "phản đòn", "lật kèo", "bóc trần", "hả hê", "trả giá", "sự thật phơi bày",
            "反杀", "拆穿", "反转", "报应", "打脸", "revenge", "exposed", "karma",
        ),
        "related_terms": (
            "bằng chứng", "camera", "di chúc", "sổ đỏ", "ly hôn", "hối hận",
            "证据", "录音", "遗嘱", "房产", "离婚", "后悔",
        ),
    },
    {
        "id": "trung_tang",
        "genre": "spiritual",
        "tone": "horror_extreme",
        "triggers": (
            "trung tang", "chet trung", "than trung", "tang trung tang",
            "lien tang", "nhap trang", "trung tang lien tang",
            "重丧", "连环丧", "连丧", "伏丧", "三丧", "回煞", "出煞",
        ),
        "vi_queries": ("trùng tang", "chết trùng", "thần trùng"),
        "zh_queries": ("重丧 民间故事", "重丧 灵异故事", "连环丧 丧事 怪事"),
        "en_queries": ("funeral curse", "death curse family", "haunted funeral"),
        "core_terms": (
            "trùng tang", "trung tang", "chết trùng", "chet trung",
            "thần trùng", "than trung", "tang trùng tang", "liên táng",
            "quỷ nhập tràng", "nhập tràng",
            "重丧", "伏丧", "连丧", "连环丧", "三丧", "回煞", "出煞",
            "接连离世", "接连死", "连着死", "funeral curse", "death curse",
        ),
        "related_terms": (
            "đám tang", "tang lễ", "quan tài", "khâm liệm", "thầy cúng",
            "bắt mạng", "cả dòng họ", "chôn cất", "mộ phần", "trùng giờ",
            "丧事", "白事", "守灵", "头七", "出殡", "棺材", "下葬", "入殓",
            "阴阳先生", "风水先生", "纸人", "煞气", "葬礼", "去世",
            "funeral", "coffin", "mortician", "burial", "grave",
        ),
    },
    {
        "id": "thu_linh_dau_that",
        "genre": "spiritual",
        "triggers": (
            "thu linh", "dau that", "canh xac", "canh quan tai", "hoi hon",
            "le cung that", "49 ngay", "bon muoi chin ngay",
            "守灵", "头七", "回魂", "诈尸", "炸尸", "起尸",
        ),
        "vi_queries": ("canh xác đêm tang", "đầu thất hồi hồn", "quỷ nhập tràng"),
        "zh_queries": ("守灵 头七 鬼故事", "守灵 灵异 亲身经历", "头七 回魂 民间故事"),
        "en_queries": ("wake dead body horror", "mortician ghost story", "corpse moved"),
        "core_terms": (
            "thủ linh", "đầu thất", "canh xác", "canh quan tài", "hồi hồn",
            "49 ngày", "nhập tràng", "xác bật dậy",
            "守灵", "头七", "回魂", "诈尸", "炸尸", "起尸", "灵堂",
        ),
        "related_terms": (
            "quan tài", "đám tang", "linh cữu", "bàn thờ", "người chết", "hồn ma",
            "棺材", "丧事", "鬼魂", "灵异", "半夜", "尸变", "白事",
        ),
    },
    {
        "id": "boc_mo_cai_tang",
        "genre": "spiritual",
        "triggers": (
            "boc mo", "cai tang", "sang cat", "mo ma", "nghia dia", "mo co",
            "mo hoang", "mo to", "dao mo", "chon cat",
            "迁坟", "改坟", "祖坟", "起棺", "坟地", "挖坟", "墓地",
        ),
        "vi_queries": ("bốc mộ", "cải táng", "nghĩa địa chuyện ma"),
        "zh_queries": ("迁坟 灵异 民间故事", "改坟 祖坟 怪事", "起棺 民间故事"),
        "en_queries": ("graveyard haunting", "cemetery horror", "exhumed grave"),
        "core_terms": (
            "bốc mộ", "cải táng", "sang cát", "đào mộ", "mộ cổ", "mộ hoang",
            "nghĩa địa", "mồ mả", "quan tài",
            "迁坟", "改坟", "祖坟", "起棺", "坟地", "挖坟", "盗墓", "墓地",
        ),
        "related_terms": (
            "hài cốt", "tiểu sành", "thầy địa lý", "phong thủy", "đất dữ", "oan hồn",
            "棺材", "风水", "尸骨", "报应", "灵异", "鬼故事",
        ),
    },
    {
        "id": "bao_mong",
        "genre": "spiritual",
        "triggers": (
            "bao mong", "mo thay nguoi chet", "mo thay ong ba", "mo thay ma",
            "diem bao", "giac mo ky la",
            "托梦", "亡妻托梦", "亡母托梦", "梦见死人", "梦见去世",
        ),
        "vi_queries": ("báo mộng", "mơ thấy người đã khuất", "điềm báo tâm linh"),
        "zh_queries": ("托梦 真实经历 民间故事", "亡灵托梦 灵异故事", "去世亲人 托梦"),
        "en_queries": ("deceased dream warning", "ghost visited in dream"),
        "core_terms": (
            "báo mộng", "mơ thấy người chết", "mơ thấy người đã khuất",
            "mơ thấy ông", "mơ thấy bà", "điềm báo",
            "托梦", "梦见去世", "梦见死去", "梦中告知", "梦里找",
        ),
        "related_terms": (
            "giấc mơ", "chiêm bao", "linh ứng", "người âm", "mộ phần", "oan khuất",
            "梦境", "灵异", "亲人", "去世", "真实经历", "怪事",
        ),
    },
    {
        "id": "dung_ma_trung_ta",
        "genre": "spiritual",
        "triggers": (
            "dung ma", "trung ta", "ma nhap", "vong nhap", "bi vong theo",
            "gap ma", "ma am", "quy am", "bong de",
            "撞邪", "撞鬼", "中邪", "鬼上身", "鬼压床", "鬼缠身", "附身",
        ),
        "vi_queries": ("ma nhập", "vong theo", "chuyện gặp ma có thật"),
        "zh_queries": ("撞邪 灵异 亲身经历", "鬼上身 中邪 民间故事", "农村 撞鬼 真实经历"),
        "en_queries": ("demonic possession true story", "haunted followed home"),
        "core_terms": (
            "đụng ma", "trúng tà", "ma nhập", "vong nhập", "vong theo",
            "bóng đè", "ma ám", "quỷ ám", "gặp ma",
            "撞邪", "撞鬼", "中邪", "鬼上身", "鬼缠身", "鬼压床", "附身",
        ),
        "related_terms": (
            "thầy pháp", "trừ tà", "bùa chú", "nửa đêm", "người âm", "rùng mình",
            "道士", "驱邪", "灵异", "阴气", "怪事", "邪门",
        ),
    },
    {
        "id": "bua_ngai",
        "genre": "spiritual",
        "triggers": (
            "bua ngai", "yem bua", "thu em", "ngai yeu", "ngai nguoi",
            "hinh nhan", "nuoi tieu quy", "kumanthong", "thay bua", "bua chu",
            "降头", "巫术", "纸人", "扎纸", "养小鬼", "蛊毒", "下蛊", "厌胜",
        ),
        "vi_queries": ("bùa ngải", "yểm bùa", "thư ếm", "nuôi tiểu quỷ"),
        "zh_queries": ("纸人 民间故事 灵异", "降头 巫术 真实经历", "养小鬼 灵异故事"),
        "en_queries": ("black magic curse horror", "voodoo curse true story"),
        "core_terms": (
            "bùa ngải", "yểm bùa", "thư ếm", "ngải", "hình nhân", "tiểu quỷ",
            "bùa yêu", "trấn yểm", "thầy bùa",
            "降头", "巫术", "纸人", "扎纸", "养小鬼", "蛊毒", "下蛊", "厌胜", "符咒",
        ),
        "related_terms": (
            "thầy mo", "thầy pháp", "ma thuật", "nguyền rủa", "giải bùa", "quả báo",
            "纸扎", "诅咒", "邪术", "灵异", "报应", "秘术",
        ),
    },
    {
        "id": "mieu_hoang_cay_co",
        "genre": "spiritual",
        "triggers": (
            "mieu hoang", "mieu co", "mieu lang", "den mieu", "cay da",
            "cay gao", "gieng co", "gieng hoang", "chua hoang",
            "土地庙", "荒庙", "古庙", "破庙", "村口大树", "老槐树", "古井",
        ),
        "vi_queries": ("miếu hoang", "miếu cổ chuyện ma", "giếng hoang chuyện ma"),
        "zh_queries": ("荒庙 土地庙 灵异故事", "古井 闹鬼 民间故事", "老槐树 农村 灵异"),
        "en_queries": ("abandoned shrine horror", "haunted well village"),
        "core_terms": (
            "miếu hoang", "miếu cổ", "miếu làng", "cây đa", "cây gạo",
            "giếng cổ", "giếng hoang", "đình làng",
            "土地庙", "荒庙", "古庙", "破庙", "老槐树", "古井", "枯井", "村口大树",
        ),
        "related_terms": (
            "thần linh", "thổ địa", "đầu làng", "bùa trấn", "đêm khuya", "ma nữ",
            "山神", "庙祝", "香火", "农村", "灵异", "传说",
        ),
    },
    {
        "id": "nha_ma_dat_du",
        "genre": "spiritual",
        "triggers": (
            "nha ma", "nha co", "nha hoang", "dat du", "nha tro ma", "mua nha cu",
            "thua ke nha cu", "phong tro ma",
            "凶宅", "鬼屋", "旧宅", "老宅", "阴宅", "闹鬼", "半夜敲门",
        ),
        "vi_queries": ("nhà ma", "đất dữ chuyện ma", "phòng trọ có ma"),
        "zh_queries": ("凶宅 闹鬼 真实经历", "老宅 旧宅 灵异故事", "半夜敲门 灵异 民间"),
        "en_queries": ("haunted house true story", "cursed house family"),
        "core_terms": (
            "nhà ma", "nhà cổ", "nhà hoang", "đất dữ", "phòng trọ ma",
            "tiếng gõ cửa đêm", "ngôi nhà bị ám",
            "凶宅", "鬼屋", "旧宅", "老宅", "阴宅", "闹鬼", "半夜敲门",
        ),
        "related_terms": (
            "chuyển nhà", "mồ mả dưới nền", "giá rẻ bất ngờ", "bóng người", "ban đêm",
            "搬家", "租房", "诡异", "灵异", "怪声", "地基",
        ),
    },
    {
        "id": "oan_hon_ma_nuoc",
        "genre": "spiritual",
        "triggers": (
            "oan hon", "bao oan", "doi mang", "ma nuoc", "ma da", "ma nu",
            "hon ma", "chet oan", "song nuoc", "ben song", "cau ma",
            "冤魂", "索命", "水鬼", "河边冤魂", "女鬼", "复仇", "厉鬼", "鬼妻",
        ),
        "vi_queries": ("oan hồn đòi mạng", "ma da kéo chân", "ma nữ báo oán"),
        "zh_queries": ("冤魂 索命 民间故事", "水鬼 河边 灵异故事", "厉鬼 复仇 民间"),
        "en_queries": ("vengeful ghost story", "drowned ghost river"),
        "core_terms": (
            "oan hồn", "báo oán", "đòi mạng", "ma nước", "ma da", "ma nữ",
            "chết oan", "vong oan",
            "冤魂", "索命", "水鬼", "女鬼", "厉鬼", "鬼妻", "冤死",
        ),
        "related_terms": (
            "bến sông", "đuối nước", "áo trắng", "trả thù", "án mạng", "nợ máu",
            "河边", "溺水", "报仇", "鬼故事", "灵异", "凄惨",
        ),
    },
    {
        "id": "ram_thang_bay_gio",
        "genre": "spiritual",
        "triggers": (
            "ram thang bay", "co hon", "vang ma", "ngay gio", "ban tho",
            "anh tho", "di anh", "huong khoi", "cung gio", "thang co hon",
            "七月半", "鬼节", "烧纸", "祭祖", "遗照", "香火", "祖宗", "显灵",
        ),
        "vi_queries": ("rằm tháng bảy chuyện ma", "cô hồn", "bàn thờ ngày giỗ chuyện lạ"),
        "zh_queries": ("七月半 鬼节 灵异故事", "烧纸 看见故人 灵异", "祭祖 遗照 怪事"),
        "en_queries": ("hungry ghost festival horror", "ancestral altar haunting"),
        "core_terms": (
            "rằm tháng bảy", "tháng cô hồn", "cô hồn", "vàng mã", "ngày giỗ",
            "bàn thờ", "di ảnh", "ảnh thờ", "hương khói",
            "七月半", "鬼节", "中元节", "烧纸", "祭祖", "遗照", "香火", "显灵",
        ),
        "related_terms": (
            "tổ tiên", "ông bà", "cúng bái", "đốt giấy tiền", "âm binh", "người âm",
            "祖先", "牌位", "灵异", "忌讳", "夜晚",
        ),
    },
    {
        "id": "chuyen_ma_tong_hop",
        "genre": "spiritual",
        "triggers": (
            "chuyen ma", "truyen ma", "tam linh", "linh di", "kinh di",
            "ma lang que", "ong ba ke", "di dem gap ma",
            "鬼故事", "灵异故事", "灵异", "乡村怪谈", "民间怪谈", "夜路遇见",
        ),
        "vi_queries": ("chuyện ma làng quê có thật", "truyện ma dân gian", "chuyện tâm linh"),
        "zh_queries": ("农村老人 灵异故事", "乡村怪谈 民间故事", "亲身经历 灵异事件"),
        "en_queries": ("true ghost story village", "paranormal true experience"),
        "core_terms": (
            "chuyện ma", "truyện ma", "tâm linh", "linh dị", "kinh dị",
            "người âm", "hồn ma", "bóng ma",
            "鬼故事", "灵异", "怪谈", "闹鬼", "鬼魂", "阴间", "怪事",
        ),
        "related_terms": (
            "làng quê", "ông bà kể", "đêm khuya", "rùng mình", "lạnh gáy", "bí ẩn",
            "农村", "乡村", "民间", "诡异", "恐怖", "吓人",
        ),
    },
    # ==================== GIA ĐÌNH / ĐỜI SỐNG 45+ ====================
    {
        "id": "me_chong_nang_dau",
        "genre": "family",
        "triggers": (
            "me chong", "nang dau", "con dau", "o cu", "lam dau",
            "婆媳", "婆媳矛盾", "婆婆", "儿媳", "坐月子",
        ),
        "vi_queries": ("mẹ chồng nàng dâu", "tâm sự mẹ chồng con dâu", "ở cữ mẹ chồng"),
        "zh_queries": ("婆媳矛盾 真实故事", "农村 婆媳 真实经历", "婆婆 儿媳 家庭故事"),
        "en_queries": ("mother in law conflict", "toxic mother in law"),
        "core_terms": (
            "mẹ chồng", "nàng dâu", "con dâu", "nhà chồng", "làm dâu",
            "婆媳", "婆婆", "儿媳", "公婆", "mother-in-law", "mother in law",
        ),
        "related_terms": (
            "ở cữ", "bênh con trai", "đuổi khỏi nhà", "khắc nghiệt", "hối hận", "ly hôn",
            "坐月子", "偏心", "家庭矛盾", "离婚", "委屈", "回娘家",
        ),
    },
    {
        "id": "con_bat_hieu_phung_duong",
        "genre": "family",
        "triggers": (
            "bat hieu", "phung duong", "nuoi cha me", "bo roi cha me",
            "duoi cha", "duoi me", "con cai bat hieu",
            "不孝", "儿女不孝", "赡养", "赡养纠纷", "养老",
        ),
        "vi_queries": ("con cái bất hiếu", "phụng dưỡng cha mẹ già", "bỏ rơi cha mẹ"),
        "zh_queries": ("儿女不孝 老人 真实故事", "赡养纠纷 真实经历", "兄弟姐妹 养老 分摊"),
        "en_queries": ("ungrateful children elderly parents", "abandoned elderly parent"),
        "core_terms": (
            "bất hiếu", "phụng dưỡng", "đuổi bố", "đuổi mẹ", "bỏ rơi cha mẹ",
            "nuôi cha mẹ", "đẩy trách nhiệm",
            "不孝", "赡养", "白眼狼", "啃老", "赶出家门",
        ),
        "related_terms": (
            "cha già", "mẹ già", "lương hưu", "viện dưỡng lão", "hối hận", "anh em",
            "老人", "退休金", "养老院", "分摊", "子女", "寒心",
        ),
    },
    {
        "id": "thua_ke_gia_san",
        "genre": "family",
        "triggers": (
            "thua ke", "di chuc", "chia dat", "chia tai san", "gia san",
            "so do", "ban dat", "tranh chap dat", "tien den bu",
            "遗产", "遗嘱", "分家", "房产纠纷", "拆迁款", "卖房", "重男轻女",
        ),
        "vi_queries": ("tranh chấp thừa kế gia sản", "di chúc chia đất", "ép cha mẹ bán đất"),
        "zh_queries": ("遗产 分家 纠纷 真实故事", "拆迁款 兄弟姐妹 纠纷", "重男轻女 遗产 故事"),
        "en_queries": ("inheritance family drama", "will dispute siblings"),
        "core_terms": (
            "thừa kế", "di chúc", "chia đất", "gia sản", "sổ đỏ", "bán đất",
            "tranh tài sản", "trọng nam khinh nữ", "tiền đền bù",
            "遗产", "遗嘱", "分家", "拆迁款", "房产", "重男轻女", "inheritance",
        ),
        "related_terms": (
            "anh chị em", "từ mặt", "con trưởng", "con gái", "bất ngờ", "lật mặt",
            "兄弟姐妹", "过户", "财产", "老人", "争夺", "翻脸",
        ),
    },
    {
        "id": "ngoai_tinh_phan_boi",
        "genre": "family",
        "triggers": (
            "ngoai tinh", "bo nhi", "tieu tam", "phan boi", "ly hon", "chong phan boi",
            "出轨", "婚外情", "背叛", "小三", "离婚",
        ),
        "vi_queries": ("chồng ngoại tình tâm sự", "phản bội tuổi trung niên", "ly hôn quả báo"),
        "zh_queries": ("出轨 报应 中年 真实故事", "婚姻背叛 真实经历", "离婚 后悔 故事"),
        "en_queries": ("cheating spouse karma", "affair divorce family"),
        "core_terms": (
            "ngoại tình", "bồ nhí", "tiểu tam", "phản bội", "ly hôn", "cặp bồ",
            "出轨", "婚外情", "小三", "背叛", "离婚", "cheating", "affair",
        ),
        "related_terms": (
            "vợ chồng", "20 năm", "bí mật", "trả giá", "hối hận", "nhân quả",
            "夫妻", "报应", "后悔", "真相", "原配",
        ),
    },
    {
        "id": "tuoi_gia_tai_hon_co_don",
        "genre": "family",
        "triggers": (
            "tuoi gia", "xe chieu", "tai hon", "co don tuoi gia", "vien duong lao",
            "vo chong gia", "nghi huu", "luong huu", "nguoi gia bi lua",
            "黄昏恋", "再婚", "二婚", "空巢老人", "养老院", "退休夫妻", "留守老人", "养老钱",
        ),
        "vi_queries": ("tái hôn tuổi già tâm sự", "cô đơn tuổi xế chiều", "viện dưỡng lão tâm sự"),
        "zh_queries": ("黄昏恋 再婚 子女反对 故事", "空巢老人 养老院 真实故事", "老年人被骗 养老钱"),
        "en_queries": ("elderly remarriage family conflict", "nursing home family story"),
        "core_terms": (
            "tuổi già", "xế chiều", "tái hôn", "viện dưỡng lão", "cô đơn",
            "vợ chồng già", "lương hưu", "bạn đời",
            "黄昏恋", "再婚", "二婚", "空巢老人", "养老院", "退休夫妻", "留守老人", "养老钱",
        ),
        "related_terms": (
            "con cái phản đối", "tuổi 60", "tuổi 70", "chăm sóc", "tài sản", "lừa đảo",
            "老伴", "子女反对", "中老年", "财产", "骗局",
        ),
    },
    {
        "id": "giup_viec_bao_mau",
        "genre": "family",
        "triggers": (
            "giup viec", "nguoi o", "bao mau", "osins",
            "保姆", "雇主", "护工",
        ),
        "vi_queries": ("người giúp việc và ông chủ già", "tâm sự thuê người giúp việc"),
        "zh_queries": ("保姆 雇主 老人 真实故事", "保姆 遗嘱 老人 故事"),
        "en_queries": ("caregiver elderly parent inheritance", "housekeeper family drama"),
        "core_terms": (
            "giúp việc", "bảo mẫu", "người ở", "chăm người già",
            "保姆", "护工", "雇主", "caregiver", "housekeeper",
        ),
        "related_terms": (
            "ông chủ", "di chúc", "thừa kế", "con cái", "chăm sóc", "bí mật",
            "老人", "遗嘱", "养老", "真相",
        ),
    },
    {
        "id": "con_re_thong_gia",
        "genre": "family",
        "triggers": (
            "con re", "me vo", "thong gia", "sinh le", "tien cuoi", "nha vo",
            "女婿", "岳母", "亲家", "彩礼",
        ),
        "vi_queries": ("mâu thuẫn con rể mẹ vợ", "hai bên thông gia tâm sự", "sính lễ đám cưới"),
        "zh_queries": ("女婿 岳母 矛盾 真实故事", "亲家 矛盾 彩礼 故事"),
        "en_queries": ("in-laws wedding money conflict", "son in law mother in law"),
        "core_terms": (
            "con rể", "mẹ vợ", "thông gia", "sính lễ", "tiền cưới",
            "女婿", "岳母", "亲家", "彩礼",
        ),
        "related_terms": (
            "nhà vợ", "đám cưới", "khinh nghèo", "mâu thuẫn", "gia đình",
            "婆家", "娘家", "矛盾", "婚礼",
        ),
    },
    {
        "id": "nhan_qua_bao_ung",
        "genre": "spiritual",
        "triggers": (
            "nhan qua", "qua bao", "bao ung", "nghiep bao", "ac gia ac bao",
            "因果报应", "报应", "因果", "善恶有报",
        ),
        "vi_queries": ("nhân quả báo ứng chuyện thật", "nghiệp báo làng quê"),
        "zh_queries": ("民间因果报应 真实故事", "恶有恶报 民间故事"),
        "en_queries": ("instant karma family story", "poetic justice true story"),
        "core_terms": (
            "nhân quả", "quả báo", "báo ứng", "nghiệp báo", "trả giá",
            "因果报应", "报应", "恶有恶报", "现世报",
        ),
        "related_terms": (
            "làng quê", "tham lam", "ác độc", "ân hận", "trời có mắt", "cái kết",
            "民间", "老人", "良心", "结局",
        ),
    },
)


# Dấu hiệu bài rác/lạc đề (giải trí, idol, tin thời sự, công nghệ, học thuật) không phải cốt truyện.
_NOISE_PATTERNS_COMMON = (
    "stackoverflow.com", "studocu.vn", "onthisinhvien.com", "github.com",
    "webketoan.com", "op.gg", "nhaccuatui.com", "loibaihat.me",
    "mã số thuế", "kinh tế vi mô", "bài tập chương", "chứng khoán",
    "giá vàng hôm nay", "thời tiết hôm nay", "bảng giá", "lịch phát sóng",
    "nhận định bóng đá", "xổ số", "dự báo tử vi", "con giáp", "el nino",
    "loại trái cây giàu chất xơ", "món cực ngon", "học bổng quốc gia",
    "toyota innova", "ducati", "cận cảnh", "loạt phim mở màn",
    "360文库", "360图片", "短视频大全", "在线听书",
    "踩组", "爱豆", "男团", "女团", "女团都", "粉丝真是", "电竞",
    "拉皮姨姨", "王力宏", "色戒", "伊能静", "庾澄庆", "李靓蕾",
    "言情小说", "作者文笔", "求推文", "推文", "书荒", "2000章",
    "hrbp", "人力资源", "高考", "研考", "两会", "g20峰会", "总台春晚",
)

_NON_ARTICLE_URL_HINTS = (
    "bilibili.com/video/", "v.qq.com/", "douyin.com/", "ixigua.com/",
    "tv.360kan.com/", "image.so.com/", "wenku.so.com/s?", "kugou.com/",
    "youtube.com/watch", "youtu.be/", "facebook.com/", "tiktok.com/",
    "/rss/", "/tag/", "/category/", "360doc.com/", "360doc.cn/",
)


def is_noise_item(title: str, excerpt: str = "", url: str = "",
                  genre: str = "") -> Tuple[bool, str]:
    """Nhận diện bài rác giải trí/idol/tin tức khô hoặc link video không đọc được văn bản."""
    low_url = str(url or "").casefold()
    for bad in _NON_ARTICLE_URL_HINTS:
        if bad in low_url:
            return True, f"non_article_url:{bad}"
    combined = f"{title or ''} {excerpt or ''}".casefold()
    for marker in _NOISE_PATTERNS_COMMON:
        if marker in combined:
            return True, f"noise:{marker}"
    # Với chủ đề tâm linh, loại tin phim chiếu rạp / giải trí / showbiz / thể thao.
    if genre == "spiritual":
        for marker in ("phim chiếu rạp", "phòng vé", "trailer", "box office",
                       "siêu anh hùng", "picasso", "phim 18+", "chở ma túy",
                       "tuyển sinh", "vũ khí việt nam", "chất dinh dưỡng"):
            if marker in combined:
                return True, f"offtopic_spiritual:{marker}"
    return False, ""


def detect_query_language(keyword: str) -> str:
    text = str(keyword or "").strip()
    if re.search(r"[\u3400-\u9fff]", text):
        return "zh"
    if re.search(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", text, re.I):
        return "vi"
    ascii_norm = strip_vi_accents(text)
    if any(w in ascii_norm.split() for w in ("trung", "tang", "truyen", "chuyen", "ma", "me", "chong", "dau", "bao", "mong", "boc", "mo", "mieu", "bua", "ngai", "thua", "ke", "bat", "hieu")):
        return "vi"
    return "en" if re.search(r"[a-zA-Z]{3,}", text) else "vi"


def _extract_user_tokens(keyword: str) -> List[str]:
    """Tách các cụm/từ mang nghĩa cụ thể từ câu tìm gốc (bỏ từ đệm chung chung)."""
    text = str(keyword or "").strip()
    tokens: List[str] = []
    # Cụm chữ Hán (>= 2 chữ)
    for chunk in re.findall(r"[\u3400-\u9fff]{2,}", text):
        cleaned = chunk
        for filler in ("真实经历", "亲身经历", "真实故事", "故事大全", "民间故事", "故事", "小说", "经历"):
            cleaned = cleaned.replace(filler, "")
        cleaned = cleaned.strip()
        if len(cleaned) >= 2 and cleaned not in _GENERIC_QUERY_WORDS:
            tokens.append(cleaned)
        elif chunk not in _GENERIC_QUERY_WORDS and len(chunk) >= 2:
            tokens.append(chunk)
    # Từ Latin / tiếng Việt (giữ cả bản không dấu và rút lỗi lặp phím)
    vi_norm = strip_vi_accents(text)
    raw_words = [w for w in re.findall(r"[a-z0-9]{2,}", vi_norm)]
    clean_words = []
    for w in raw_words:
        sq = _squash_repeats(w)
        if w in _GENERIC_QUERY_WORDS or sq in _GENERIC_QUERY_WORDS:
            continue
        clean_words.append(sq)
    # Ưu tiên cụm 2-3 từ liên tiếp cho tiếng Việt (vd "trung tang", "me chong")
    if len(clean_words) >= 2:
        tokens.append(" ".join(clean_words[:3]))
        if len(clean_words) >= 2:
            tokens.append(" ".join(clean_words[:2]))
    for w in clean_words:
        if len(w) >= 3:
            tokens.append(w)
    # Deduplicate preserving order
    return list(dict.fromkeys(t for t in tokens if t))


def _phrase_matches(needle_norm: str, needle_comp: str, hay_norm: str, hay_comp: str) -> bool:
    if not needle_comp:
        return False
    if re.search(r"[\u3400-\u9fff]", needle_comp):
        return needle_comp in hay_comp
    return bool(re.search(r"(?<!\w)" + re.escape(needle_norm) + r"(?!\w)", hay_norm))


def _match_concepts(keyword: str) -> List[Dict]:
    """Tìm các khái niệm chủ đề khớp với từ khóa người dùng (bền với thiếu dấu & gõ nhầm)."""
    raw_norm = strip_vi_accents(keyword)
    squashed = " ".join(_squash_repeats(w) for w in re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", raw_norm))
    compact = _compact_norm(keyword)
    compact_sq = re.sub(r"\s+", "", squashed)
    scored: List[Tuple[int, Dict]] = []
    for concept in TOPIC_CONCEPTS:
        best = 0
        for trig in concept["triggers"]:
            t_norm = strip_vi_accents(trig)
            t_comp = _compact_norm(trig)
            if not t_comp:
                continue
            if (_phrase_matches(t_norm, t_comp, raw_norm, compact) or
                    _phrase_matches(t_norm, t_comp, squashed, compact_sq)):
                # Ưu tiên trigger cụ thể hơn (dài hơn) như "trung tang" hơn "chuyen ma"
                weight = len(t_comp) + (20 if concept["id"] != "chuyen_ma_tong_hop" else 0)
                if weight > best:
                    best = weight
        if best > 0:
            scored.append((best, concept))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    # Nếu đã khớp 1 khái niệm tâm linh cụ thể (vd trùng tang / bốc mộ), không gộp thêm
    # khái niệm tổng quát "chuyen_ma_tong_hop" để tránh nới lỏng bộ lọc!
    specific = [c for _, c in scored if c["id"] != "chuyen_ma_tong_hop"]
    if specific:
        return specific[:2]
    return [c for _, c in scored[:2]]


def build_search_plan(keyword: str, source_group: str = "") -> Dict:
    """Lập kế hoạch truy vấn đa ngôn ngữ & bộ quy tắc chấm liên quan cho 1 từ khóa."""
    raw = str(keyword or "").strip()
    if "/" in raw or "|" in raw:
        parts = [p.strip() for p in re.split(r"[/|｜]+", raw) if p.strip()]
        normalized = " ".join(parts[:2]) if parts else raw
    else:
        normalized = raw
    lang = detect_query_language(normalized)
    concepts = _match_concepts(normalized)
    user_tokens = _extract_user_tokens(normalized)

    genre = "general"
    tone = "horror_extreme"
    if concepts:
        genre = str(concepts[0].get("genre") or "general")
        tone = str(concepts[0].get("tone") or (
            "horror_extreme" if genre == "spiritual"
            else "thriller_mystery" if genre == "mystery"
            else "family_drama" if genre == "family"
            else "horror_extreme"
        ))
    elif str(source_group or "") == "classified_1978":
        genre = "spiritual"
        tone = "classified_archive"
    elif str(source_group or "") in ("horror_extreme", "spiritual", "spiritual_vi", "chinese_folklore"):
        genre = "spiritual"
        tone = "horror_extreme"
    elif str(source_group or "") == "mystery_twist":
        genre = "mystery"
        tone = "thriller_mystery"
    elif str(source_group or "") in ("drama_revenge", "chinese_real", "chinese_literary"):
        genre = "family"
        tone = "family_drama"
    else:
        tone = "folklore_karma" if genre == "spiritual" else "family_drama"

    vi_queries: List[str] = []
    zh_queries: List[str] = []
    en_queries: List[str] = []
    core_terms: List[str] = []
    related_terms: List[str] = []

    for c in concepts:
        vi_queries.extend(c.get("vi_queries") or ())
        zh_queries.extend(c.get("zh_queries") or ())
        en_queries.extend(c.get("en_queries") or ())
        core_terms.extend(c.get("core_terms") or ())
        related_terms.extend(c.get("related_terms") or ())

    # Nếu người dùng tự gõ cụm tiếng Việt cụ thể mà vẫn có trong input, giữ cụm chuẩn hóa sạch.
    if lang == "vi":
        clean_vi = re.sub(r"\b(?:truy[eệ]n+n*|chuy[eệ]n+|t[ìi]m|ki[ếe]m)\b", " ", normalized, flags=re.I)
        clean_vi = re.sub(r"\s+", " ", clean_vi).strip()
        if not vi_queries:
            vi_queries.append(clean_vi or normalized)
        elif clean_vi and strip_vi_accents(clean_vi) not in {strip_vi_accents(x) for x in vi_queries}:
            # Chỉ thêm bản người dùng nếu dài hơn khái niệm gốc (vd "trùng tang ở miền tây")
            if len(clean_vi.split()) > len(vi_queries[0].split()):
                vi_queries.insert(0, clean_vi)
        if not zh_queries:
            zh_queries.append(clean_vi or normalized)
        if not en_queries:
            en_queries.append(clean_vi or normalized)
    elif lang == "zh":
        # Ưu tiên chính cụm Hán người dùng nhập làm truy vấn Trung #1
        zh_queries.insert(0, normalized)
        if not vi_queries:
            vi_queries.append(normalized)
        if not en_queries:
            en_queries.append(normalized)
    else:
        en_queries.insert(0, normalized)
        if not vi_queries:
            vi_queries.append(normalized)
        if not zh_queries:
            zh_queries.append(normalized)

    # Luôn bổ sung token cụ thể của người dùng vào core_terms khi không khớp concept sẵn
    if not concepts:
        core_terms.extend(user_tokens)
        if normalized:
            core_terms.append(normalized)

    vi_queries = list(dict.fromkeys(q.strip() for q in vi_queries if q and q.strip()))
    zh_queries = list(dict.fromkeys(q.strip() for q in zh_queries if q and q.strip()))
    en_queries = list(dict.fromkeys(q.strip() for q in en_queries if q and q.strip()))
    core_terms = list(dict.fromkeys(t.strip() for t in core_terms if t and t.strip()))
    related_terms = list(dict.fromkeys(t.strip() for t in related_terms if t and t.strip()))

    # Đề xuất nhóm nguồn tối ưu nhất theo chủ đề (ưu tiên nguồn đã kiểm chứng trả đúng & đọc được toàn văn).
    if tone == "classified_archive":
        recommended_keys = [
            "reddit_classified", "reddit_horror", "reddit_mystery",
            "toutiao_stories", "sohu_stories", "netease_stories",
        ]
    elif genre == "spiritual":
        recommended_keys = [
            "truyenmacothat", "truyenma_net", "metruyenma",
            "toutiao_stories", "sohu_stories", "netease_stories", "reddit_horror",
        ]
    elif genre == "mystery":
        recommended_keys = [
            "truyenmacothat", "vietnamnet_vn",
            "toutiao_stories", "sohu_stories", "douban_groups", "reddit_mystery", "reddit_horror",
        ]
    elif genre == "family":
        recommended_keys = [
            "vietnamnet_vn", "vnexpress_tamsu",
            "toutiao_stories", "sohu_stories", "douban_groups", "reddit_aita",
        ]
    else:
        recommended_keys = [
            "truyenmacothat", "truyenma_net", "vietnamnet_vn", "vnexpress_tamsu",
            "toutiao_stories", "sohu_stories", "douban_groups", "reddit_horror", "reddit_aita",
        ]

    strict_topic = bool(concepts or user_tokens)
    return {
        "raw": raw,
        "normalized": normalized,
        "language": lang,
        "genre": genre,
        "tone": tone,
        "concept_ids": [c["id"] for c in concepts],
        "vi_queries": vi_queries,
        "zh_queries": zh_queries,
        "en_queries": en_queries,
        "core_terms": core_terms,
        "related_terms": related_terms,
        "user_tokens": user_tokens,
        "strict_topic": strict_topic,
        "recommended_source_keys": recommended_keys,
    }


def query_for_source(plan: Dict, source: Dict) -> str:
    """Chọn đúng chuỗi tìm kiếm theo ngôn ngữ nguồn để không bắn tiếng Việt sang web Trung."""
    lang = str(source.get("lang") or "zh").lower()
    if lang == "vi":
        qs = plan.get("vi_queries") or []
    elif lang == "en":
        qs = plan.get("en_queries") or []
    else:
        qs = plan.get("zh_queries") or []
    return str(qs[0] if qs else plan.get("normalized") or "").strip()


def translate_titles_batch(rows: List[Dict], config: Optional[Dict] = None,
                           timeout: int = 22) -> List[Dict]:
    """Dịch nhanh tiêu đề tiếng Trung/Anh sang tiếng Việt qua 1 lượt API gọn nhẹ (tùy chọn).

    Chỉ dịch tiêu đề (payload ngắn) để model trả trong vài giây; nếu không có API
    hoặc quá thời gian chờ thì giữ nguyên kết quả gốc (không làm lỗi tìm kiếm).
    """
    items = [dict(r) for r in (rows or [])]
    targets = []
    for idx, row in enumerate(items):
        lang = str(row.get("language") or "").lower()
        title = str(row.get("title") or "").strip()
        if not title:
            continue
        if lang == "vi" and not re.search(r"[\u3400-\u9fff]", title):
            continue
        if row.get("title_vi"):
            continue
        targets.append((idx, title[:120]))
    if not targets or not isinstance(config, dict):
        return items
    targets = targets[:12]
    try:
        from ..content_pipeline.analyze import _provider_params
        from .. import translate as tr_mod

        provider_name, api_key, model, base_url, _cfg_timeout = _provider_params(
            config, "auto", probe=False)
        if not api_key or provider_name in {"browser", "perplexity_browser", "heuristic", "offline", "none", ""}:
            return items
        payload_in = [{"i": i, "t": t} for i, t in targets]
        prompt = (
            "Dịch nhanh các tiêu đề truyện sau sang tiếng Việt tự nhiên, giữ đúng nghĩa "
            "tâm linh/đời sống. Chỉ trả về ĐÚNG MỘT JSON array, không markdown, không giải thích:\n"
            '[{"i":0,"tv":"Tiêu đề tiếng Việt"}]\n\n'
            + json.dumps(payload_in, ensure_ascii=False)
        )
        raw = tr_mod._api_call(
            prompt, api_key, model, 0.15,
            provider=provider_name, api_base_url=base_url,
            api_timeout=max(10, min(28, int(timeout or 22))),
            api_retries=1, allow_model_fallback=False,
        )
        m = re.search(r"\[[\s\S]*\]", str(raw or ""))
        if not m:
            return items
        parsed = json.loads(m.group(0))
        if not isinstance(parsed, list):
            return items
        for entry in parsed:
            if not isinstance(entry, dict):
                continue
            try:
                idx = int(entry.get("i"))
            except (TypeError, ValueError):
                continue
            if 0 <= idx < len(items):
                tv = str(entry.get("tv") or "").strip()
                if tv:
                    items[idx]["title_vi"] = tv[:180]
    except Exception:
        return items
    return items
