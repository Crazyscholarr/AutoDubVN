"""Đồng nhất giản/phồn và âm Hán-Việt nhỏ, không cần thư viện nặng."""
from __future__ import annotations

import copy
import re
import unicodedata
from functools import lru_cache
from typing import Any

# Fallback cho tên và từ thường gặp trong phim; OpenCC mở rộng bảng nếu có.
_TRADITIONAL = (
    "攤畝湯藥圖動虛稱時隨顧見識學潛窺萬沒關為樣無總話換來料"
    "緒頓縈淪闖記遲層紛間終幾彷當實並還經將點趕悄漸剛現後"
    "從盡顯確簡許僅願總另問這麼難豈處陳國華龍馬門風雲張劉"
    "葉楊吳趙錦衛軍蘇州馮鄭嚴長樂壽書聽說請讓愛慶貴員宮"
    "廟聖稅財銀錢貪徵縣鄉農田過著滿傳體臺灣漢義親爺敵戰"
    "條數應該務辦協同廣東紅白會復進輸聲輪轉於併開漢譯審"
    "與們體殺護機鳳麗榮萬曆讓麥蔣鄧盧龔龐錢歐孫慕魯貝賈賢"
)
_SIMPLIFIED = (
    "摊亩汤药图动虚称时随顾见识学潜窥万没关为样无总话换来料"
    "绪顿萦沦闯记迟层纷间终几彷当实并还经将点赶悄渐刚现后"
    "从尽显确简许仅愿总另问这么难岂处陈国华龙马门风云张刘"
    "叶杨吴赵锦卫军苏州冯郑严长乐寿书听说请让爱庆贵员宫"
    "庙圣税财银钱贪征县乡农田过着满传体台湾汉义亲爷敌战"
    "条数应该务办协同广东红白会复进输声轮转于并开汉译审"
    "与们体杀护机凤丽荣万历让麦蒋邓卢龚庞钱欧孙慕鲁贝贾贤"
)
assert len(_TRADITIONAL) == len(_SIMPLIFIED)
_FALLBACK = str.maketrans(_TRADITIONAL, _SIMPLIFIED)
_HAN_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")

# Âm thông dụng; chưa đủ để coi một câu Hán dài là bản dịch đạt nghĩa.
HAN_VIET = {
    "嫌": "hiềm", "捅": "thống", "折": "chiết", "算": "toán",
    "一": "nhất", "二": "nhị", "三": "tam", "四": "tứ", "五": "ngũ",
    "六": "lục", "七": "thất", "八": "bát", "九": "cửu", "十": "thập",
    "百": "bách", "千": "thiên", "万": "vạn", "人": "nhân", "天": "thiên",
    "地": "địa", "大": "đại", "小": "tiểu", "明": "minh", "朱": "chu",
    "元": "nguyên", "璋": "chương", "文": "văn", "武": "vũ", "王": "vương",
    "帝": "đế", "君": "quân", "国": "quốc", "民": "dân", "税": "thuế",
    "丁": "đinh", "入": "nhập", "亩": "mẫu", "山": "sơn", "水": "thủy",
    "日": "nhật", "月": "nguyệt", "年": "niên", "金": "kim", "木": "mộc",
    "火": "hỏa", "土": "thổ", "仁": "nhân", "义": "nghĩa", "礼": "lễ",
    "智": "trí", "信": "tín", "学": "học", "生": "sinh", "力": "lực",
    "不": "bất", "无": "vô", "有": "hữu", "中": "trung", "长": "trường",
    "安": "an", "平": "bình", "子": "tử", "女": "nữ", "心": "tâm",
    "口": "khẩu", "手": "thủ", "足": "túc", "东": "đông", "西": "tây",
    "南": "nam", "北": "bắc", "来": "lai", "去": "khứ", "言": "ngôn",
}
# Chỉ cả cụm Hán dài mới cần chờ hết thử; chữ lẻ có âm này sửa trước API.
ISOLATED_FALLBACK = frozenset(HAN_VIET)


@lru_cache(maxsize=1)
def _opencc() -> Any:
    """Dùng OpenCC nếu đã cài; luôn có bảng cục bộ khi thiếu."""
    try:
        from opencc import OpenCC
        return OpenCC("t2s")
    except (ImportError, OSError, ValueError):
        return None


def normalize_han(text: str) -> str:
    """Đưa chữ Hán về giản thể để so khớp, giữ lời Việt và chữ số."""
    out = unicodedata.normalize("NFKC", text or "")
    converter = _opencc()
    if converter is not None:
        out = _HAN_RUN.sub(lambda match: converter.convert(match.group()), out)
    return out.translate(_FALLBACK)


def normalize_glossary(glossary: dict) -> dict:
    """Chuẩn hóa khóa/tên Hán trên bản sao, không sửa glossary đang lưu."""
    result: dict[str, Any] = {}
    for source, raw in (glossary or {}).items():
        if not isinstance(source, str):
            continue
        key, entry = normalize_han(source), copy.deepcopy(raw)
        if isinstance(entry, dict):
            if isinstance(entry.get("vi"), str):
                entry["vi"] = normalize_han(entry["vi"])
            for field in ("aliases", "vi_aliases"):
                aliases = entry.get(field)
                if isinstance(aliases, str):
                    entry[field] = normalize_han(aliases)
                elif isinstance(aliases, list):
                    entry[field] = [normalize_han(alias) if isinstance(alias, str) else alias
                                    for alias in aliases]
        existing = result.get(key)
        if existing is None or (isinstance(entry, dict) and entry.get("locked")
                                and not (isinstance(existing, dict) and existing.get("locked"))):
            result[key] = entry
    return result


def han_viet_run(run: str) -> tuple[str, bool]:
    """Phiên âm cụm; đoạn không có âm được ghi rõ là chưa dịch được."""
    run = normalize_han(run)
    pieces: list[str] = []
    unknown = False
    for glyph in run:
        reading = HAN_VIET.get(glyph)
        if reading:
            pieces.append(reading)
        elif not pieces or pieces[-1] != "(chưa dịch được)":
            pieces.append("(chưa dịch được)")
            unknown = True
    return " ".join(pieces), unknown
