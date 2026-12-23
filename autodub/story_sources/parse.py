"""Catalog nguồn và parser HTML bài tham khảo."""
from __future__ import annotations

import base64
import html
import json
import re
from typing import Dict, Iterable, List, Optional
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from .query_map import build_search_plan, is_noise_item, strip_vi_accents

REFERENCE_SOURCES = [
    {"key": "truyenmacothat", "name": "Truyện Ma Có Thật · Chuyện dài",
     "address": "https://truyenmacothat.net", "type": "Việt - truyện ma chữ",
     "why": "Kho truyện ma làng quê, trùng tang, bốc mộ, bùa ngải toàn văn rất dài (10.000–30.000 chữ).",
     "priority": "Rất cao", "notes": "Chỉ lấy cốt/mô-típ; đổi tên, địa danh và viết lại hoàn toàn.",
     "lang": "vi", "domain": "truyenmacothat.net",
     "narrative_style": "Truyện ma Việt · toàn văn chi tiết", "content_form": "folklore",
     "direct_search": "truyenmacothat"},
    {"key": "truyenma_net", "name": "Truyện Ma Đêm Khuya (truyenma.net)",
     "address": "https://truyenma.net", "type": "Việt - truyện ma audio",
     "why": "Nhiều cốt truyện trùng tang, bùa ngải, miếu hoang, bốc mộ có sẵn lượt xem và tóm tắt kịch tính.",
     "priority": "Rất cao", "notes": "Chỉ dùng tình huống để sáng tác mới; không sao chép lời văn.",
     "lang": "vi", "domain": "truyenma.net",
     "narrative_style": "Truyện ma đêm khuya · hook mạnh", "content_form": "folklore",
     "direct_search": "truyenma_net"},
    {"key": "metruyenma", "name": "Mê Truyện Ma · Dân gian Việt",
     "address": "https://www.metruyenma.net", "type": "Việt - truyện ma dân gian",
     "why": "Kho truyện ma Việt Nam dạng blog toàn văn, tải JSON trực tiếp rất nhanh (5.000–15.000 chữ).",
     "priority": "Cao", "notes": "Chỉ khai thác mô-típ tâm linh làng quê; viết lại hoàn toàn.",
     "lang": "vi", "domain": "metruyenma.net",
     "narrative_style": "Dân gian Việt · đọc nhanh toàn văn", "content_form": "folklore",
     "direct_search": "metruyenma"},
    {"key": "vietnamnet_vn", "name": "VietNamNet · Đời sống & Tâm linh",
     "address": "https://vietnamnet.vn", "type": "Việt - chuyện thật",
     "why": "Tâm sự gia đình, mẹ chồng nàng dâu, thừa kế và ký sự tâm linh/trùng tang tìm trực tiếp rất chuẩn.",
     "priority": "Rất cao", "notes": "Chỉ giữ tình huống đời thực; đổi tên, địa danh và viết mới.",
     "lang": "vi", "domain": "vietnamnet.vn",
     "narrative_style": "Chuyện đời thật · ký sự báo chí", "content_form": "experience",
     "direct_search": "vietnamnet"},
    {"key": "vnexpress_tamsu", "name": "VnExpress Tâm sự",
     "address": "https://vnexpress.net/tam-su", "type": "Việt - chuyện thật",
     "why": "Bạn đọc tự kể chuyện hôn nhân, gia đình, con cái.", "priority": "Cao",
     "notes": "Chỉ giữ tình huống; viết lại hoàn toàn.", "lang": "vi", "domain": "vnexpress.net",
     "narrative_style": "Ngôi thứ nhất · tâm sự gia đình", "content_form": "experience",
     "direct_search": "vnexpress_rss"},
    {"key": "toutiao_stories", "name": "今日头条 · Chuyện dân gian & Đời thật",
     "address": "https://so.toutiao.com", "type": "Trung - truyện ngắn & đời thật",
     "why": "Kho bài dân gian Trung Quốc (trùng tang/重丧, thủ linh, mẹ chồng nàng dâu) có lượt đọc và đọc toàn văn trực tiếp qua API.",
     "priority": "Rất cao", "notes": "Bắt buộc Việt hóa toàn bộ bối cảnh và lời kể; không sao chép bản dịch.",
     "lang": "zh", "domain": "toutiao.com",
     "search_suffix": "民间故事 真实经历", "narrative_style": "Dân gian & đời thật · lượt đọc thật",
     "content_form": "short_story", "direct_search": "toutiao"},
    {"key": "sohu_stories", "name": "搜狐 · Truyện dân gian & Gia đình",
     "address": "https://www.sohu.com", "type": "Trung - truyện ngắn",
     "why": "Rất nhiều truyện dân gian làng quê (重丧, 守灵, 祖坟) và truyện mẹ chồng nàng dâu đọc trực tiếp không cần đăng nhập.",
     "priority": "Rất cao", "notes": "Bắt buộc Việt hóa hoàn toàn; đổi tên nhân vật và làng xã.",
     "lang": "zh", "domain": "sohu.com",
     "search_suffix": "民间故事 真实故事", "narrative_style": "Truyện ngắn Trung · toàn văn rõ",
     "content_form": "short_story", "direct_search": "sohu_web"},
    {"key": "netease_stories", "name": "网易订阅 · Tâm linh & Nhân quả",
     "address": "https://www.163.com", "type": "Trung - truyện ngắn",
     "why": "Nhiều bài dân gian về 重丧, 伏丧, 守灵, 迁坟 và mâu thuẫn gia đình.",
     "priority": "Cao", "notes": "Chỉ lấy chất liệu tình tiết; viết mới thành bối cảnh Việt.",
     "lang": "zh", "domain": "163.com",
     "search_suffix": "民间故事 灵异", "narrative_style": "Kỳ bí · nhân quả · nút thắt rõ",
     "content_form": "short_story", "direct_search": "netease_web"},
    {"key": "dantri_tinhyeu", "name": "Dân trí - Tình yêu Giới tính",
     "address": "https://dantri.com.vn/tinh-yeu-gioi-tinh", "type": "Việt - chuyện thật",
     "why": "Nhiều chất liệu tâm sự gia đình và người lớn tuổi.", "priority": "Cao",
     "notes": "Đổi tên, địa danh và toàn bộ cách kể.", "lang": "vi", "domain": "dantri.com.vn"},
    {"key": "webtretho_honnhan", "name": "Webtretho - Hôn nhân gia đình",
     "address": "https://www.webtretho.vn/f/chuyen-hon-nhan-gia-dinh", "type": "Việt - diễn đàn",
     "why": "Nhiều tình huống mẹ chồng nàng dâu, ngoại tình, ly hôn.", "priority": "Rất cao",
     "notes": "Nội dung diễn đàn cần biên tập nặng.", "lang": "vi", "domain": "webtretho.vn"},
    {"key": "phunuonline", "name": "Phụ nữ Online - Tuổi xế chiều",
     "address": "https://www.phunuonline.com.vn", "type": "Việt - chuyện thật",
     "why": "Tái hôn, cô đơn và tình cảm tuổi 60-70.", "priority": "Trung bình",
     "notes": "Chỉ dùng làm chất liệu tình huống.", "lang": "vi", "domain": "phunuonline.com.vn"},
    {"key": "youtube_comments", "name": "Bình luận khán giả kênh chuyện đời",
     "address": "Kênh Hương Quê Kể Chuyện; Tuổi Già An Nhiên", "type": "Việt - bình luận khán giả",
     "why": "Khán giả tự kể tình huống, đúng tệp tuổi và nhu cầu nghe.", "priority": "Rất cao",
     "notes": "Chỉ đọc để lấy mô-típ; không chép bình luận hay nhận diện người dùng.",
     "lang": "vi", "domain": "youtube.com"},
    {"key": "zhihu_yanxuan", "name": "知乎盐选故事 (Zhihu)",
     "address": "https://www.zhihu.com", "type": "Trung - truyện ngắn",
     "why": "Kho lớn về 婆媳, 中老年 và tranh chấp gia đình.", "priority": "Rất cao",
     "notes": "Bắt buộc Việt hóa mạnh; không sao chép bản dịch.", "lang": "zh", "domain": "zhihu.com",
     "search_suffix": "真实经历 盐选故事", "narrative_style": "Hook nhanh · tâm sự và truyện ngắn",
     "content_form": "short_story"},
    {"key": "douban_groups", "name": "豆瓣小组 · Chuyện đời thật",
     "address": "https://www.douban.com/group/", "type": "Trung - diễn đàn",
     "why": "Nhiều bài ngôi thứ nhất về gia đình, hôn nhân và cha mẹ.", "priority": "Rất cao",
     "notes": "Chỉ lấy tình huống; không sao chép lời kể hay thông tin nhận dạng.",
     "lang": "zh", "domain": "www.douban.com", "search_suffix": "小组 真实经历",
     "narrative_style": "Ngôi thứ nhất · trải nghiệm thật", "content_form": "experience",
     "direct_search": "douban_groups"},
    {"key": "douban_read", "name": "豆瓣阅读 · Truyện gia đình",
     "address": "https://read.douban.com", "type": "Trung - văn học chọn lọc",
     "why": "Truyện gia đình có lớp lang, nhân vật và góc nhìn văn học đa dạng.", "priority": "Cao",
     "notes": "Dùng cấu trúc xung đột; viết lại hoàn toàn thành đời sống Việt.",
     "lang": "zh", "domain": "read.douban.com", "search_suffix": "家庭故事 小说",
     "narrative_style": "Văn học · nhiều lớp nhân vật", "content_form": "literary",
     "direct_search": "douban_read"},
    {"key": "660i_story", "name": "660i 故事大全",
     "address": "https://660i.com/story", "type": "Trung - truyện ngắn",
     "why": "Có kho 民间故事 và 传奇故事 phù hợp nhánh tâm linh ông bà kể.",
     "priority": "Cao", "notes": "Chỉ lấy mô-típ dân gian; kể lại như truyền miệng và không cổ súy mê tín.", "lang": "zh", "domain": "660i.com",
     "search_suffix": "民间故事 鬼故事 老人讲", "narrative_style": "Dân gian · kỳ bí · ông bà kể", "content_form": "folklore",
     "direct_search": "site_listing",
     "article_path_pattern": r"/story/\d+\.html?",
     "listing_urls": ["https://660i.com/story/cat_703.html", "https://660i.com/story/cat_707.html"]},
    {"key": "gushi365", "name": "故事365 · 鬼故事 & Dân gian",
     "address": "https://www.gushi365.com/guigushi/", "type": "Trung - dân gian",
     "why": "Kho 鬼故事 và 民间故事, chuyện ma làng quê đọc trực tiếp không cần đăng nhập.",
     "priority": "Cao", "notes": "Lấy mô-típ dân gian; viết lại giọng ông bà kể, không khẳng định có thật.",
     "lang": "zh", "domain": "gushi365.com",
     "search_suffix": "民间故事 鬼故事 农村传说", "narrative_style": "Dân gian · truyền miệng", "content_form": "folklore",
     "direct_search": "site_listing",
     "article_path_pattern": r"/info/\d+\.html?",
     "listing_urls": ["https://www.gushi365.com/guigushi/", "https://www.gushi365.com/minjiangushi/"]},
    {"key": "minjian6mj", "name": "6mj 恐怖 · 民间故事",
     "address": "https://www.6mj.com/news/gui/", "type": "Trung - dân gian",
     "why": "Chuyên 恐怖鬼故事, 民间故事, nhân quả, miếu làng, nghĩa địa đọc trực tiếp.",
     "priority": "Cao", "notes": "Kể lại như ký ức làng quê; không cổ súy mê tín.",
     "lang": "zh", "domain": "6mj.com",
     "search_suffix": "民间故事 灵异 报应", "narrative_style": "Dân gian · kinh dị · nhân quả", "content_form": "folklore",
     "direct_search": "site_listing",
     "article_path_pattern": r"/news/(?:gui|chuanqi|minjian)/[A-Za-z0-9]{8,}\.html?",
     "listing_urls": ["https://www.6mj.com/news/gui/", "https://www.6mj.com/news/chuanqi/"]},
    {"key": "dantri_tamlinh", "name": "Dân trí · Tâm linh / chuyện lạ",
     "address": "https://dantri.com.vn", "type": "Việt - chuyện lạ",
     "why": "Chuyện lạ, tâm linh, ký ức làng quê gần tệp Gốc Mít.",
     "priority": "Cao", "notes": "Chỉ lấy mô-típ; viết lại giọng ông bà kể, không khẳng định có thật.",
     "lang": "vi", "domain": "dantri.com.vn",
     "search_suffix": "tâm linh chuyện lạ làng quê ông bà",
     "narrative_style": "Ký sự · chuyện lạ · làng quê", "content_form": "folklore"},
    {"key": "vnexpress_tamlinh", "name": "VnExpress · Tâm linh",
     "address": "https://vnexpress.net", "type": "Việt - chuyện lạ",
     "why": "Bài tâm linh, báo mộng, chuyện lạ đời thường.",
     "priority": "Trung bình", "notes": "Đổi tên, địa danh; kể lại như truyền miệng.",
     "lang": "vi", "domain": "vnexpress.net",
     "search_suffix": "tâm linh chuyện lạ báo mộng làng quê",
     "narrative_style": "Ký sự · tâm linh đời thường", "content_form": "folklore"},
    {"key": "fanqie", "name": "番茄小说 (Fanqie)",
     "address": "https://fanqienovel.com", "type": "Trung - truyện dài",
     "why": "Truyện đô thị gia đình dài tập, phù hợp làm series.", "priority": "Thấp",
     "notes": "Chỉ dùng ý tưởng/mô-típ; cần cắt gọn và viết mới.", "lang": "zh", "domain": "fanqienovel.com",
     "search_suffix": "现实 家庭 小说", "narrative_style": "Dài tập · hook dày", "content_form": "serial"},
    {"key": "qidian", "name": "起点中文网 (Qidian)",
     "address": "https://www.qidian.com", "type": "Trung - truyện dài",
     "why": "Truyện hiện thực dài tập, có nhịp chương và tuyến nhân vật rõ.", "priority": "Trung bình",
     "notes": "Chỉ lấy cơ chế xung đột; bỏ mô-típ xa lạ với đời sống Việt.",
     "lang": "zh", "domain": "qidian.com", "search_suffix": "现实 家庭 小说",
     "narrative_style": "Dài tập · nhịp chương rõ", "content_form": "serial",
     "direct_search": "qidian_mobile"},
    {"key": "hongxiu", "name": "红袖读书 (Hongxiu)",
     "address": "https://www.hongxiu.com", "type": "Trung - truyện nữ/gia đình",
     "why": "Mạnh về hôn nhân, mẹ chồng nàng dâu, nuôi con và cảm xúc phụ nữ.", "priority": "Cao",
     "notes": "Giữ mâu thuẫn đời thường; bỏ ngôn tình quá đà và Việt hóa toàn bộ.",
     "lang": "zh", "domain": "hongxiu.com", "search_suffix": "现实 家庭 婚姻 小说",
     "narrative_style": "Nữ tính · tình cảm gia đình", "content_form": "serial",
     "direct_search": "hongxiu"},
    {"key": "qimao", "name": "七猫中文网 (Qimao)",
     "address": "https://www.qimao.com", "type": "Trung - truyện dài miễn phí",
     "why": "Truyện đại chúng có hook sớm, cao trào liên tục và số liệu độ phổ biến.", "priority": "Cao",
     "notes": "Ưu tiên bài có điểm/lượt đọc cao; không bê nguyên tình tiết hay thuật ngữ mạng.",
     "lang": "zh", "domain": "qimao.com", "search_suffix": "家庭 婚姻 小说",
     "narrative_style": "Đại chúng · hook nhanh · nhiều cao trào", "content_form": "serial",
     "direct_search": "qimao"},
    {"key": "zongheng", "name": "纵横中文网 (Zongheng)",
     "address": "https://www.zongheng.com", "type": "Trung - truyện dài",
     "why": "Bổ sung truyện hiện thực, phụng dưỡng và xung đột nhiều thế hệ.", "priority": "Trung bình",
     "notes": "Lọc kỹ thể loại; chỉ dùng chất liệu gia đình phù hợp khán giả 45+.",
     "lang": "zh", "domain": "zongheng.com", "search_suffix": "现实 家庭 养老 小说",
     "narrative_style": "Dài tập · xung đột nhiều thế hệ", "content_form": "serial",
     "direct_search": "zongheng"},
    {"key": "reddit_horror", "name": "Reddit · Kinh dị cú lật mạnh (r/nosleep · shortscarystories)",
     "address": "https://www.reddit.com/r/nosleep", "type": "Anh - kinh dị cú lật cực gắt",
     "why": "Kho truyện kinh dị ngôi thứ nhất hàng đầu thế giới với quy tắc ám ảnh và cú lật rợn tóc gáy; tải sẵn toàn văn JSON.",
     "priority": "Rất cao", "notes": "Lấy cơ chế ám ảnh, bầu không khí rùng rợn và cú lật kinh hoàng; Việt hóa bối cảnh hoàn toàn.",
     "lang": "en", "domain": "reddit.com",
     "narrative_style": "Ngôi thứ nhất · cực rùng rợn & cú lật gắt", "content_form": "folklore",
     "direct_search": "reddit_pullpush", "subreddits": ["nosleep", "shortscarystories", "Ghoststories", "Paranormal"]},
    {"key": "reddit_mystery", "name": "Reddit · Lỗi thực tại & Bí ẩn giật gân (Glitch · LetsNotMeet)",
     "address": "https://www.reddit.com/r/Glitch_in_the_Matrix", "type": "Anh - bí ẩn & rình rập đời thật",
     "why": "Chuyên hiện tượng lỗi thực tại khó lý giải, người giả mạo, suýt chết đời thật — cực cuốn và khác biệt.",
     "priority": "Cao", "notes": "Giữ nguyên độ rùng mình tâm lý và manh mối khó hiểu; Việt hóa hoàn toàn bối cảnh.",
     "lang": "en", "domain": "reddit.com",
     "narrative_style": "Ngôi thứ nhất · bí ẩn lạnh sống lưng", "content_form": "experience",
     "direct_search": "reddit_pullpush", "subreddits": ["Glitch_in_the_Matrix", "LetsNotMeet", "creepyencounters", "UnresolvedMysteries"]},
    {"key": "reddit_aita", "name": "Reddit · Drama gia đình & Phản đòn hả hê (BORU · ProRevenge · AITA)",
     "address": "https://www.reddit.com/r/BestofRedditorUpdates", "type": "Anh - lật kèo & phản đòn sốc",
     "why": "Xung đột mẹ chồng nàng dâu, thừa kế, phản đòn hả hê đa tầng (BestofRedditorUpdates, ProRevenge) nhiều cú lật sốc.",
     "priority": "Rất cao",
     "notes": "Giữ nhịp phản đòn gắt và bằng chứng lật mặt; Việt hóa trọn vẹn đời sống Việt.", "lang": "en", "domain": "reddit.com",
     "narrative_style": "Ngôi thứ nhất · drama đa tầng & phản đòn", "content_form": "experience",
     "direct_search": "reddit_pullpush", "subreddits": ["BestofRedditorUpdates", "ProRevenge", "AmItheAsshole", "JUSTNOMIL"]},
    {"key": "reddit_classified", "name": "Reddit · Hồ Sơ Tuyệt Mật · SCP · Analog Horror",
     "address": "https://www.reddit.com/r/SCP", "type": "Anh - hồ sơ mật & dị thường",
     "why": "Kho ý tưởng hồ sơ tuyệt mật, SCP, Backrooms, Analog Horror, sinh vật dị thường Nam Cực/đáy biển; tải sẵn JSON sạch bản quyền để sáng tác mới.",
     "priority": "Rất cao", "notes": "Chỉ lấy cơ chế dị thường & cấu trúc hồ sơ giải mật; viết mới 100% thành hồ sơ tiếng Việt độc quyền.",
     "lang": "en", "domain": "reddit.com",
     "narrative_style": "Hồ sơ giải mật · SCP · Found Footage", "content_form": "folklore",
     "direct_search": "reddit_pullpush", "subreddits": ["SCP", "nosleep", "TheBackrooms", "analoghorror", "CreepyWikipedia"]},
]

CHINESE_KEYWORDS = [
    # ==================== 1. CỰC LINH DỊ · RÙNG RỢN & CÚ LẬT GẮT ====================
    {"keyword": "trùng tang", "meaning": "Trùng tang liên táng — Lời nguyền bắt mạng cả dòng họ",
     "topic": "Cực linh dị · Trùng tang", "tone": "horror_extreme", "source_group": "horror_extreme",
     "note": "Cực rùng rợn: đồng hồ dừng giờ tử, nhốt trùng thất bại, người sống dần nhận ra danh sách tiếp theo có tên mình (Việt + 重丧 + nosleep)."},
    {"keyword": "quy tắc kinh dị", "meaning": "Quy tắc kinh dị nửa đêm — Phạm 1 điều là mất mạng",
     "topic": "Cực linh dị · Quy tắc ám ảnh", "tone": "horror_extreme", "source_group": "horror_extreme",
     "note": "Thể loại triệu view: tờ giấy nội quy kỳ quái ở nhà trọ / bệnh viện / khu rừng, càng đọc càng rợn khi các điều luật mâu thuẫn nhau (规则怪谈 + nosleep)."},
    {"keyword": "nghĩ kỹ rợn người cú lật kinh dị", "meaning": "Nghĩ kỹ rợn tóc gáy — Cú lật xoắn não lạnh sống lưng",
     "topic": "Cực linh dị · Cú lật rợn người", "tone": "horror_extreme", "source_group": "horror_extreme",
     "note": "Chuyên truyện 细思极恐 & shortscarystories: câu chuyện tưởng bình thường nhưng câu chốt đảo ngược toàn bộ thực tại, nghe xong nổi da gà."},
    {"keyword": "đám cưới ma hình nhân giấy", "meaning": "Đám cưới ma · Hình nhân giấy biết cười · Kinh dị Á Đông",
     "topic": "Cực linh dị · Kinh dị Á Đông", "tone": "horror_extreme", "source_group": "horror_extreme",
     "note": "Đậm chất kinh dị Á Đông (冥婚 / 纸人 / 中式恐怖): kiệu hoa nửa đêm, hình nhân giấy đổi vị trí, hôn lễ với người đã khuất."},
    {"keyword": "trực đêm nhà xác bệnh viện ma", "meaning": "Trực ca đêm nhà xác · Bệnh viện hành lang tầng hầm",
     "topic": "Cực linh dị · Nhà xác ca đêm", "tone": "horror_extreme", "source_group": "horror_extreme",
     "note": "Không gian kín ngạt thở (太平间 / 医院夜班): chuông gọi từ phòng trống, ngăn lạnh mở hé, bóng trắng trong thang máy 2h sáng."},
    {"keyword": "canh xác đầu thất quỷ nhập tràng", "meaning": "Canh xác đêm đầu thất · Quỷ nhập tràng & Tiếng gõ trong quan tài",
     "topic": "Cực linh dị · Đêm canh xác", "tone": "horror_extreme", "source_group": "horror_extreme",
     "note": "Căng thẳng tột độ (守灵 / 头七 / 诈尸): mèo đen nhảy qua linh cữu, đèn dầu tắt 3 lần, tiếng cào từ bên trong nắp ván."},
    {"keyword": "bốc mộ cải táng mộ cổ", "meaning": "Bốc mộ cải táng · Hài cốt nguyên vẹn & Đất dữ",
     "topic": "Cực linh dị · Cải táng nghĩa địa", "tone": "horror_extreme", "source_group": "horror_extreme",
     "note": "Lạnh gáy giữa nghĩa địa 3h sáng (迁坟 / 起棺): mở nắp quan tài thấy điều không thể xảy ra, thầy địa lý bỏ chạy giữa chừng."},
    {"keyword": "ngôi làng cấm kỵ tập tục rùng rợn", "meaning": "Ngôi làng cấm kỵ · Tập tục hiến tế không ai được hỏi",
     "topic": "Cực linh dị · Làng cấm kỵ", "tone": "horror_extreme", "source_group": "horror_extreme",
     "note": "Phong cách phim kinh dị điện ảnh (禁忌村 / 封门村): người lạ lạc vào bản làng hẻo lánh, mọi nhà tắt đèn lúc 8h tối, bí mật rợn người phía sau."},
    {"keyword": "phòng trọ ma nhà hoang gõ cửa nửa đêm", "meaning": "Phòng trọ giá rẻ bất thường · Tiếng gõ cửa đúng 3h sáng",
     "topic": "Cực linh dị · Nhà ma & Phòng trọ", "tone": "horror_extreme", "source_group": "horror_extreme",
     "note": "Sát đời thật cực dễ ám ảnh (凶宅 / 半夜敲门): tờ bùa giấu sau tủ, tiếng bước chân trên gác xép trống, ai đó gọi tên bằng giọng người thân."},
    {"keyword": "bùa ngải yểm bùa nuôi tiểu quỷ", "meaning": "Bùa ngải thư ếm · Hình nhân thế mạng & Quỷ phản chủ",
     "topic": "Cực linh dị · Bùa ngải & Trấn yểm", "tone": "horror_extreme", "source_group": "horror_extreme",
     "note": "Bí thuật rợn người (降头 / 养小鬼 / 巫术): đào gốc cây thấy 3 lá bùa tóc, người dính ngải biến đổi từng đêm, cái giá đẫm máu."},
    {"keyword": "ma nhập vong theo bóng đè", "meaning": "Đụng ma đi đêm · Thứ gì đó đi theo về nhà",
     "topic": "Cực linh dị · Vong theo & Ma nhập", "tone": "horror_extreme", "source_group": "horror_extreme",
     "note": "Trải nghiệm rùng mình (撞邪 / 鬼上身): nhặt nhầm đồ ngoài đường vắng, về nhà thấy thêm 1 đôi dép ướt, giọng nói lạ thoát ra từ người thân."},
    {"keyword": "oan hồn đòi mạng ma da kéo chân", "meaning": "Oan hồn bến sông · Ma da kéo chân & Lời đòi mạng",
     "topic": "Cực linh dị · Oan hồn báo oán", "tone": "horror_extreme", "source_group": "horror_extreme",
     "note": "Căng thẳng & bất ngờ (水鬼 / 冤魂索命): năm nào khúc sông cũng mất một người đúng ngày đó, sự thật đằng sau cái chết oan bị che giấu."},
    {"keyword": "重丧 灵异故事", "meaning": "Trùng tang nguồn Trung (重丧) — Chuyện linh dị tang sự cực rợn",
     "topic": "Cực linh dị · Trùng tang (Trung)", "tone": "horror_extreme", "source_group": "spiritual",
     "note": "Tìm thẳng kho dân gian & kinh dị Trung Quốc bằng chữ Hán chuẩn 重丧 / 连环丧 để lấy cốt lạ không đụng hàng Việt."},
    {"keyword": "撞邪 灵异 亲身经历", "meaning": "Trúng tà · Đụng ma nguồn Trung (撞邪 亲身经历) — Trải nghiệm rợn người",
     "topic": "Cực linh dị · Trúng tà (Trung)", "tone": "horror_extreme", "source_group": "spiritual",
     "note": "Tìm trực tiếp các bài trải nghiệm đụng ma ngôi thứ nhất trên Toutiao / Sohu / 163 / Douban."},

    # ==================== 2. BÍ ẨN · LỖI THỰC TẠI & TRINH THÁM GIẬT GÂN ====================
    {"keyword": "lỗi thực tại người thân khác lạ", "meaning": "Lỗi thực tại · Người thân bỗng hành xử như kẻ giả mạo",
     "topic": "Bí ẩn · Lỗi thực tại", "tone": "thriller_mystery", "source_group": "mystery_twist",
     "note": "Cực cuốn, không nhàm chán (Glitch in the Matrix / 替身): mẹ gọi điện bảo đang về nhà nhưng mẹ đang đứng trong bếp nhìn chằm chằm vào tôi."},
    {"keyword": "vụ mất tích bí ẩn căn phòng khóa kín", "meaning": "Vụ mất tích không dấu vết · Bí mật căn phòng khóa trái",
     "topic": "Trinh thám · Bí ẩn giật gân", "tone": "thriller_mystery", "source_group": "mystery_twist",
     "note": "Mạch điều tra dồn dập (悬疑 失踪 密室): camera quay thấy nạn nhân đi vào nhưng không bao giờ bước ra, cú lật tâm lý lạnh người."},
    {"keyword": "rình rập đời thật thoát chết", "meaning": "Kẻ lạ rình rập · Thoát chết trong gang tấc ngoài đời thật",
     "topic": "Giật gân · Đời thật rợn người", "tone": "thriller_mystery", "source_group": "mystery_twist",
     "note": "Rùng mình vì kẻ đáng sợ nhất là con người (LetsNotMeet / 尾随): phát hiện dấu chân lạ trên gác mái, cuộc gọi cứu mạng đúng giây cuối."},
    {"keyword": "cuốn nhật ký bí mật tội ác quá khứ", "meaning": "Cuốn nhật ký 20 năm · Vạch trần tội ác chôn giấu trong nhà",
     "topic": "Trinh thám · Bí mật gia tộc", "tone": "thriller_mystery", "source_group": "mystery_twist",
     "note": "Đào lại quá khứ đầy cú lật: dọn nhà cũ thấy hộp khóa chứa nhật ký và tấm ảnh chụp một người anh em chưa từng được nhắc tên."},
    {"keyword": "báo mộng kêu oan phá án", "meaning": "Giấc mơ báo oan · Chỉ đúng nơi chôn giấu sự thật",
     "topic": "Bí ẩn · Báo mộng phá án", "tone": "thriller_mystery", "source_group": "horror_extreme",
     "note": "Kết hợp tâm linh và phá án (托梦破案): giấc mơ lặp lại 7 đêm liên tiếp dẫn tới manh mối lật mặt kẻ thân cận nhất."},

    # ==================== 3. GIA ĐÌNH KỊCH TÍNH · LẬT KÈO & PHẢN ĐÒN SỐC ====================
    {"keyword": "mẹ chồng nàng dâu lật mặt quả báo", "meaning": "Mẹ chồng nàng dâu · Màn lật kèo hả hê & Bằng chứng sốc",
     "topic": "Gia đình kịch tính · Lật kèo", "tone": "family_drama", "source_group": "drama_revenge",
     "note": "Không sến, không nhạt: âm mưu vu oan/chiếm tiền bị ghi âm/camera phơi bày đúng ngày giỗ trước mặt cả họ (Việt + 婆媳反转 + BORU)."},
    {"keyword": "tranh chấp thừa kế di chúc bí mật", "meaning": "Di chúc bí mật · Tranh gia sản nhận kết đắng không ngờ",
     "topic": "Gia đình kịch tính · Di chúc lật kèo", "tone": "family_drama", "source_group": "drama_revenge",
     "note": "Cú lật tài sản cực gắt (遗产反转): mấy người con ép sang tên sổ đỏ nhưng không ngờ cha mẹ đã lập di chúc bí mật & thử lòng từ 3 năm trước."},
    {"keyword": "chồng ngoại tình phản đòn hả hê", "meaning": "Ngoại tình bị bóc trần · Màn phản đòn cao tay không ai ngờ",
     "topic": "Gia đình kịch tính · Phản đòn", "tone": "family_drama", "source_group": "drama_revenge",
     "note": "Phản đòn thông minh (出轨反杀 / ProRevenge): thu thập bằng chứng âm thầm, khóa sạch tài sản và bóc trần đúng bữa tiệc lớn."},
    {"keyword": "con cái bất hiếu sự thật tài sản", "meaning": "Con bất hiếu đẩy cha mẹ ra đường & Cú sốc sự thật ẩn giấu",
     "topic": "Gia đình kịch tính · Bất hiếu", "tone": "family_drama", "source_group": "drama_revenge",
     "note": "Giàu cảm xúc nhưng cú lật sắc bén: người con tưởng nghèo hóa ra là người gánh nợ, còn sổ tiết kiệm thật sự thuộc về ai."},
    {"keyword": "người giúp việc bí mật gia chủ", "meaning": "Người giúp việc lặng lẽ & Bí mật chấn động căn nhà cũ",
     "topic": "Gia đình kịch tính · Bí mật gia chủ", "tone": "family_drama", "source_group": "drama_revenge",
     "note": "Góc nhìn mới mẻ (保姆 遗嘱 反转): bà giúp việc bị khinh rẻ lại là người duy nhất biết bí mật đổi tráo 25 năm trước."},
    {"keyword": "tái hôn tuổi già âm mưu chiếm nhà", "meaning": "Tái hôn tuổi xế chiều · Lật mặt âm mưu chiếm nhà dưỡng già",
     "topic": "Gia đình kịch tính · Tuổi già", "tone": "family_drama", "source_group": "drama_revenge",
     "note": "Kịch tính gần gũi đời thật (黄昏恋 财产反转): đằng sau cuộc hôn nhân muộn là ván cờ tiền bạc hay tấm chân tình bị con cái hiểu lầm."},

    # ==================== 4. DÂN GIAN VIỆT · MIẾU CỔ & NGHIỆP BÁO ====================
    {"keyword": "miếu hoang cây đa giếng cổ", "meaning": "Miếu hoang đầu làng · Cây đa cổ thụ & Lời thề bị phá vỡ",
     "topic": "Dân gian · Miếu cổ & Làng quê", "tone": "folklore_karma", "source_group": "horror_extreme",
     "note": "Đậm bản sắc Việt (土地庙 / 古井 / 老槐树): chặt nhầm cây thiêng, phá miếu lấy đất xây nhà và chuỗi tai ương kỳ bí ập xuống."},
    {"keyword": "rằm tháng bảy bàn thờ di ảnh", "meaning": "Rằm tháng Bảy · Điềm lạ bàn thờ & Di ảnh đổi sắc",
     "topic": "Dân gian · Rằm tháng Bảy", "tone": "folklore_karma", "source_group": "horror_extreme",
     "note": "Đậm không khí đêm khuya (七月半 / 遗照): bát nhang tự bốc cháy, ánh mắt trên di ảnh thay đổi, bí mật oan khuất trong dòng họ."},
    {"keyword": "tranh mồ mả tổ tiên gặp quả báo", "meaning": "Tranh đất mồ mả & Quả báo tâm linh nhãn tiền",
     "topic": "Dân gian · Mồ mả & Nghiệp báo", "tone": "folklore_karma", "source_group": "horror_extreme",
     "note": "Giao thoa đất đai + tâm linh (祖坟报应): động mồ mả để chiếm đất phân lô và chuỗi biến cố rợn người nối tiếp."},
    {"keyword": "chuyện ma làng quê có thật", "meaning": "Chuyện ma làng quê Việt Nam — Toàn văn dài rùng mình",
     "topic": "Dân gian · Chuyện ma Việt", "tone": "folklore_karma", "source_group": "spiritual_vi",
     "note": "Tìm trực tiếp trên kho truyện ma chữ Việt Nam dài kỳ (Truyện Ma Có Thật, Truyện Ma Đêm Khuya, Mê Truyện Ma)."},

    # ==================== 5. HỒ SƠ TUYỆT MẬT 1978 · SCP · DỊ THƯỜNG KHOA HỌC ====================
    {"keyword": "hồ sơ tuyệt mật nam cực 1978 mẫu vật sinh học", "meaning": "Hồ sơ tuyệt mật Nam Cực 1978 · Cơ sở mẫu vật sinh học bị phong tỏa",
     "topic": "Hồ sơ mật 1978 · Nam Cực", "tone": "classified_archive", "source_group": "classified_1978",
     "note": "Đúng chất Project Aurora 1978 (Antarctica / Biological Specimen / 南极 绝密档案): trạm khoan băng, sinh vật dị thường dưới tầng băng, cuộn băng VHS giải mật."},
    {"keyword": "hồ sơ scp thực thể dị thường quản thúc", "meaning": "Hồ sơ SCP · Thực thể dị thường & Sự cố vỡ quản thúc",
     "topic": "Hồ sơ mật · SCP Dị thường", "tone": "classified_archive", "source_group": "classified_1978",
     "note": "Khai thác cấu trúc hồ sơ mật kiểu SCP (r/SCP + 异常收容): cấp độ bảo mật, biên bản thẩm vấn, quy tắc đối phó thực thể siêu nhiên."},
    {"keyword": "phòng thí nghiệm ngầm thí nghiệm bí mật băng vhs", "meaning": "Phòng thí nghiệm ngầm 1970s · Cuộn băng VHS bị niêm phong",
     "topic": "Hồ sơ mật · Thí nghiệm ngầm", "tone": "classified_archive", "source_group": "classified_1978",
     "note": "Found-footage / Analog horror (declassified bunker / 伪纪录片 秘密实验): boong-ke bỏ hoang, nhật ký nhà khoa học cuối cùng còn sống."},
    {"keyword": "quái vật đáy biển sâu rãnh mariana tín hiệu sonar", "meaning": "Dị thường đáy biển sâu · Tín hiệu Sonar lạ & Thực thể khổng lồ",
     "topic": "Hồ sơ mật · Đáy biển sâu", "tone": "classified_archive", "source_group": "classified_1978",
     "note": "Độ viral cực cao (deep sea anomaly / 深海巨物 录像带): tàu lặn ghi hình vật thể di chuyển ở độ sâu 9.000m, âm thanh lạ lặp lại giọng người."},
    {"keyword": "绝密档案 伪纪录片 未知生物", "meaning": "Hồ sơ tuyệt mật nguồn Trung (绝密档案 · 伪纪录片) — Kỳ bí dị thường",
     "topic": "Hồ sơ mật · Nguồn Trung", "tone": "classified_archive", "source_group": "classified_1978",
     "note": "Tìm thẳng bài giả tài liệu dị thường & sinh vật lạ tiếng Trung (Toutiao / Sohu / 163 / Douban) để Việt hóa thành series riêng."},
]

def _metric_number(value) -> int:
    text = str(value or "").strip().replace(",", "").replace(" ", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*([万亿kKmM]?)", text)
    if not match:
        return 0
    number = float(match.group(1))
    multiplier = {"万": 10_000, "亿": 100_000_000,
                  "k": 1_000, "K": 1_000, "m": 1_000_000,
                  "M": 1_000_000}.get(match.group(2), 1)
    return max(0, int(number * multiplier))


def _text_metrics(text: str) -> Dict[str, int]:
    raw = str(text or "")
    read_patterns = (
        r"被浏览\s*(?:\*\*)?([\d,.]+\s*[万亿]?)",
        r"(?:阅读量|浏览量|热度|人气|点击量|总点击|views?|viewCount)\D{0,16}([\d,.]+\s*[万亿kKmM]?)",
    )
    vote_patterns = (
        r"([\d,.]+\s*[万亿]?)\s*人赞同",
        r"(?:点赞|总推荐|推荐票|收藏|voteup_count)\D{0,12}([\d,.]+\s*[万亿kKmM]?)",
    )
    comment_patterns = (
        r"([\d,.]+\s*[万亿]?)\s*条评论",
        r"comment_count\D{0,12}([\d,.]+\s*[万亿kKmM]?)",
    )
    reads = max((_metric_number(m.group(1)) for pattern in read_patterns
                 for m in re.finditer(pattern, raw, flags=re.I)), default=0)
    votes = max((_metric_number(m.group(1)) for pattern in vote_patterns
                 for m in re.finditer(pattern, raw, flags=re.I)), default=0)
    comments = max((_metric_number(m.group(1)) for pattern in comment_patterns
                    for m in re.finditer(pattern, raw, flags=re.I)), default=0)
    engagement = votes + comments
    return {"read_count": reads, "engagement_count": engagement}


def reference_catalog() -> List[Dict]:
    """Trả về bản sao catalog để API/UI không sửa dữ liệu gốc."""
    return [dict(row) for row in REFERENCE_SOURCES]


def chinese_keyword_catalog() -> List[Dict]:
    return [dict(row) for row in CHINESE_KEYWORDS]


def _decode_http_response(response) -> str:
    """Giải mã đúng UTF-8 / GB18030 cho web Trung không ghi charset trong header."""
    raw = getattr(response, "content", None)
    if not isinstance(raw, (bytes, bytearray)):
        return str(getattr(response, "text", "") or "")
    header_ct = str((getattr(response, "headers", None) or {}).get("Content-Type") or "")
    for source in (header_ct.encode("ascii", "ignore"), bytes(raw[:4096])):
        m = re.search(rb'charset=["\']?\s*([a-zA-Z0-9_\-]+)', source, flags=re.I)
        if m:
            cs = m.group(1).decode("ascii", "ignore").strip().lower()
            if cs in ("gb2312", "gbk", "x-gbk"):
                cs = "gb18030"
            try:
                return bytes(raw).decode(cs, "replace")
            except LookupError:
                pass
    for enc in ("utf-8", "gb18030"):
        try:
            return bytes(raw).decode(enc)
        except UnicodeDecodeError:
            continue
    return bytes(raw).decode("utf-8", "replace")


def _trim_broken_html_edges(snippet: str) -> str:
    """Cắt bỏ phần thẻ HTML bị xén dở ở hai đầu cửa sổ trích đoạn."""
    text = str(snippet or "")
    if not text:
        return ""
    first_gt = text.find(">")
    first_lt = text.find("<")
    if first_gt != -1 and (first_lt == -1 or first_gt < first_lt):
        text = text[first_gt + 1:]
    last_lt = text.rfind("<")
    if last_lt != -1 and ">" not in text[last_lt:]:
        text = text[:last_lt]
    return text


def _clean_html_fragment(value: str) -> str:
    value = _trim_broken_html_edges(value or "")
    value = re.sub(r"<(script|style)[^>]*>[\s\S]*?</\1>", " ", value,
                   flags=re.I)
    value = re.sub(r"<br\s*/?>|</(?:p|div|li|h[1-6]|tr|td)>", "\n", value,
                   flags=re.I)
    value = re.sub(r"<[^>]+>", " ", value)
    value = html.unescape(value)
    value = re.sub(r"[ \t]+", " ", value)
    return re.sub(r"\n\s*\n+", "\n\n", value).strip()


def _decode_bing_link(value: str) -> str:
    """Giải mã link ``bing.com/ck/a?...&u=a1BASE64`` thành URL nguồn.

    Bing hay để href tương đối ``/ck/l?...``; nếu không gắn host thì không
    giải mã được và mọi kết quả ``site:zhihu.com`` bị lọc mất.
    """
    link = html.unescape(str(value or "")).strip()
    if link.startswith("/ck/") or link.startswith("/cc/"):
        link = "https://www.bing.com" + link
    try:
        parsed = urlparse(link)
        host = (parsed.netloc or "").lower()
        if host and not host.endswith("bing.com"):
            return link
        if not host and not parsed.path.startswith("/ck"):
            return link
        encoded = (parse_qs(parsed.query).get("u") or [""])[0]
        encoded = unquote(encoded)
        if encoded.startswith("a1"):
            encoded = encoded[2:]
        if not encoded:
            return link
        encoded += "=" * ((4 - len(encoded) % 4) % 4)
        decoded = base64.urlsafe_b64decode(encoded).decode("utf-8", "replace")
        return decoded if decoded.startswith(("http://", "https://")) else link
    except Exception:
        return link


def _url_from_cite(cite_html: str, domain: str) -> str:
    """Bing thường ghi URL thật trong ``<cite>zhihu.com › question › 1</cite>``."""
    text = _clean_html_fragment(cite_html)
    text = re.sub(r"\s*[›»·|]\s*", "/", text)
    text = re.sub(r"\s+", "", text).split("...")[0].strip().rstrip("/")
    if not text:
        return ""
    if not text.startswith("http"):
        text = "https://" + text.lstrip("/")
    return text if _domain_matches(text, domain) else ""


def _unwrap_search_href(value: str) -> str:
    """Lấy URL đích từ link theo dõi Bing/DuckDuckGo."""
    link = html.unescape(str(value or "")).strip()
    if "uddg=" in link:
        parsed = urlparse(link)
        encoded = (parse_qs(parsed.query).get("uddg") or [""])[0]
        if encoded:
            return unquote(encoded)
    return _decode_bing_link(link)


def _domain_matches(url: str, domain: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower().strip(".")
        wanted = str(domain or "").lower().strip(".")
        return bool(host and wanted and (host == wanted or host.endswith("." + wanted)))
    except Exception:
        return False


_SKIP_LISTING_PATH = re.compile(
    r"(login|tag|category|author|search|about|contact|privacy|wp-|feed|sitemap)",
    re.I)


def _pick_domain_url(candidates, domain: str) -> str:
    for raw in candidates:
        link = _unwrap_search_href(raw)
        if _domain_matches(link, domain):
            return link
    return ""


def _parse_bing_algo_block(block: str, domain: str) -> Optional[Dict]:
    title = ""
    h2 = re.search(
        r'<h2[^>]*>[\s\S]*?<a[^>]+href=["\']([^"\']+)["\'][^>]*>'
        r'([\s\S]*?)</a>', block, flags=re.I)
    hrefs = re.findall(r'href=["\']([^"\']+)["\']', block)
    if h2:
        title = _clean_html_fragment(h2.group(2))
        hrefs = [h2.group(1)] + hrefs
    if not title:
        titled = re.search(
            r'<a[^>]+class=["\'][^"\']*\b(?:tilk|b_title)\b[^"\']*["\'][^>]*>'
            r'([\s\S]*?)</a>', block, flags=re.I)
        if titled:
            title = _clean_html_fragment(titled.group(1))
    if not title:
        for body in re.findall(
                r'<a[^>]+href=["\'][^"\']+["\'][^>]*>([\s\S]*?)</a>', block, flags=re.I):
            text = _clean_html_fragment(body)
            if len(text) >= 6:
                title = text
                break
    cite = re.search(r"<cite[^>]*>([\s\S]*?)</cite>", block, flags=re.I)
    candidates = list(hrefs)
    if cite:
        reconstructed = _url_from_cite(cite.group(1), domain)
        if reconstructed:
            candidates.append(reconstructed)
    link = _pick_domain_url(candidates, domain)
    if not link or not title:
        return None
    desc_match = re.search(r"<p[^>]*>([\s\S]*?)</p>", block, flags=re.I)
    excerpt = _clean_html_fragment(desc_match.group(1) if desc_match else "")
    return {"kind": "reference", "provider": "bing", "title": title,
            "url": link, "excerpt": excerpt[:700], "channel": domain,
            "duration": 0}


_GENERIC_LINK_LABELS = {
    "阅读全文", "查看全文", "查看详情", "点击查看", "进入阅读", "立即阅读",
    "更多", "查看更多", "下一页", "上一页", "首页", "尾页", "目录", "返回",
}


def _looks_like_article(url: str, title: str) -> bool:
    path = (urlparse(url).path or "").lower()
    clean_title = str(title or "").strip()
    if clean_title in _GENERIC_LINK_LABELS:
        return False
    cjk_chars = len(re.findall(r"[\u3400-\u9fff]", clean_title))
    if len(clean_title) < 4 or (cjk_chars < 4 and len(clean_title) < 8):
        return False
    if path in {"", "/"} or _SKIP_LISTING_PATH.search(path):
        return False
    if re.search(r"/cat_\d+\.html?$", path):
        return False
    return bool(re.search(r"\d|\.html?|story|post|article|chapter|truyen", path))


def _normalize_user_query(keyword: str) -> str:
    """Làm sạch từ khóa khi người dùng nhập nhiều cụm ngăn bằng '/' hoặc '|'."""
    text = str(keyword or "").strip()
    if not text:
        return ""
    if "/" in text or "|" in text:
        parts = [p.strip() for p in re.split(r"[/|｜]+", text) if p.strip()]
        if parts:
            # Dùng tối đa 2 cụm đầu để tránh truy vấn quá hẹp trả 0 kết quả.
            return " ".join(parts[:2])
    return text


def _compact_chinese_query(keyword: str) -> str:
    """Rút cụm chủ đề để ô tìm kiếm nội bộ không bị quá khớp chính xác."""
    normalized = _normalize_user_query(keyword)
    chunks = re.findall(r"[\u3400-\u9fff]+", normalized)
    compact = "".join(chunks)
    for generic in ("真实经历", "故事大全", "故事", "小说", "经历"):
        compact = compact.replace(generic, "")
    return (compact or normalized)[:16]


def _focused_chinese_query(keyword: str) -> str:
    compact = _compact_chinese_query(keyword)
    focus_terms = (
        "重丧", "连环丧", "撞邪", "撞鬼", "中邪", "鬼上身", "守灵", "头七",
        "回魂", "出殡", "棺材", "冥婚", "阴宅", "诡异", "恐怖", "鬼妻", "水鬼",
        "灵异故事", "鬼故事", "乡村怪谈", "托梦", "因果报应", "灵异", "怪事",
        "土地庙", "祖坟", "闹鬼", "祭祖", "古井", "半夜敲门", "亡妻托梦",
        "显灵", "七月半", "改坟", "烧纸", "香火", "风水", "冤魂", "旧宅",
        "遗照", "丧事", "村口大树",
        "婆媳", "儿女不孝", "赡养", "中老年", "老年夫妻", "黄昏恋", "再婚",
        "空巢老人", "遗产", "出轨", "保姆", "养老院", "重男轻女", "女婿",
        "退休夫妻", "兄弟姐妹", "老人卖房", "二婚家庭", "亲家", "拆迁款",
        "留守老人", "老年人被骗",
    )
    return next((term for term in focus_terms if term in compact), compact)


_SPIRITUAL_TERMS = (
    "重丧", "连环丧", "撞邪", "撞鬼", "中邪", "鬼上身", "守灵", "头七",
    "回魂", "出殡", "棺材", "冥婚", "阴宅", "诡异", "邪门", "恐怖",
    "鬼妻", "水鬼", "聊斋", "鬼屋", "闹鬼", "鬼魂", "亡灵", "阴间",
    "冥界", "灵异故事", "鬼故事", "乡村怪谈", "怪谈", "托梦", "因果报应",
    "报应", "灵异", "怪事", "土地庙", "祖坟", "祭祖", "古井", "半夜敲门",
    "显灵", "七月半", "改坟", "烧纸", "香火", "冤魂", "遗照", "丧事",
    "鬼节", "风水", "鬼", "灵异事件",
    "trùngtang", "đụngma", "trúngtà", "thủlinh", "đầuthất", "quantài",
    "tâmlinh", "chuyệnma", "báomộng", "điềmbáo", "ngườiâm",
    "miếulàng", "ngàygiỗ", "nghĩađịa", "hươngkhói", "vàngmã",
    "oanhồn", "bànthờ", "cảitáng",
)
_ORAL_TELLER_TERMS = (
    "老人讲", "奶奶讲", "爷爷讲", "婆婆讲", "老人讲述",
    "奶奶", "爷爷", "祖辈", "ôngbàkể", "bàkể", "ôngkể",
)
_ORAL_RURAL_TERMS = (
    "农村", "乡村", "民间", "老人", "奶奶", "爷爷", "祖辈", "讲述", "老人讲",
    "ôngbà", "ngườigià", "làngquê", "dângian",
)
_TOPIC_TERMS = (
    *_SPIRITUAL_TERMS, *_ORAL_RURAL_TERMS,
    "婆媳矛盾", "婆媳", "矛盾", "赡养纠纷", "赡养", "儿女不孝",
    "中老年", "老年夫妻", "黄昏恋", "再婚", "空巢老人", "遗产",
    "出轨", "保姆", "养老院", "重男轻女", "女婿", "岳母", "退休夫妻",
    "兄弟姐妹", "老人卖房", "二婚家庭", "亲家", "彩礼", "拆迁款",
    "留守老人", "老年人被骗", "养老钱",
)


def _search_text(value: str) -> str:
    return re.sub(r"[^\w\u3400-\u9fff]+", "", str(value or "").casefold())


def _reference_relevance(row: Dict, query: str,
                         article: Optional[Dict] = None) -> Dict:
    """Chấm đúng chủ đề chặt theo khái niệm song ngữ Việt/Trung/Anh và loại bài rác/lạc đề.

    Cổng cứng mới áp dụng cho MỌI chủ đề cụ thể (trùng tang, bốc mộ, báo mộng,
    mẹ chồng nàng dâu, thừa kế...), không chỉ riêng nhóm tâm linh chung chung:
    - Bài idol/gossip/tin tức khô/link video bị loại ngay (relevance_accepted=False).
    - Truy vấn cụ thể buộc phải khớp ít nhất 1 từ khóa cốt lõi (core_terms) hoặc
      >= 2 từ khóa vệ tinh (related_terms) kèm tín hiệu đúng thể loại.
    """
    article = article or {}
    raw_title = " ".join(x for x in (str(row.get("title") or ""),
                                     str(row.get("title_vi") or ""),
                                     str(article.get("title") or "")) if x)
    raw_excerpt = str(row.get("excerpt") or "")
    raw_content = str(article.get("rawContent") or "")
    url = str(row.get("url") or row.get("source_url") or "")

    plan = build_search_plan(query)
    genre = str(plan.get("genre") or "general")
    noisy, noise_reason = is_noise_item(raw_title, raw_excerpt, url, genre=genre)
    if noisy:
        return {
            "relevance_score": 0,
            "relevance_terms": [],
            "relevance_accepted": False,
            "strict_relevance": True,
            "relevance_tier": "rejected",
            "match_label": "Lọc bỏ (lạc đề)",
            "reject_reason": noise_reason,
        }

    title_norm = strip_vi_accents(raw_title)
    excerpt_norm = strip_vi_accents(raw_excerpt)
    content_norm = strip_vi_accents(raw_content)
    title_comp = _search_text(title_norm)
    excerpt_comp = _search_text(excerpt_norm)
    content_comp = _search_text(content_norm)

    def _in_hay(term: str, norm_hay: str, comp_hay: str) -> bool:
        t_norm = strip_vi_accents(term)
        t_comp = _search_text(t_norm)
        if not t_comp:
            return False
        if re.search(r"[\u3400-\u9fff]", t_comp):
            return t_comp in comp_hay
        return bool(re.search(r"(?<!\w)" + re.escape(t_norm) + r"(?!\w)", norm_hay))

    score = 0
    matched: List[str] = []
    core_title_hits = 0
    core_any_hits = 0
    related_title_hits = 0
    related_any_hits = 0
    user_token_hits = 0

    compact = _search_text(strip_vi_accents(query))
    if compact and len(compact) >= 4:
        if compact in title_comp:
            score += 36
        elif compact in excerpt_comp:
            score += 18
        elif compact in content_comp:
            score += 10

    seen_matched = set()

    def _record_match(term: str) -> None:
        key = strip_vi_accents(term)
        if key not in seen_matched:
            seen_matched.add(key)
            matched.append(term)

    for term in plan.get("core_terms") or ():
        hit_t = _in_hay(term, title_norm, title_comp)
        hit_e = _in_hay(term, excerpt_norm, excerpt_comp)
        hit_c = _in_hay(term, content_norm, content_comp)
        if hit_t or hit_e or hit_c:
            core_any_hits += 1
            if hit_t:
                core_title_hits += 1
                score += 48 if core_title_hits == 1 else 14
            elif hit_e:
                score += 28 if core_any_hits == 1 else 10
            else:
                score += 20 if core_any_hits == 1 else 7
            _record_match(term)

    for term in plan.get("related_terms") or ():
        hit_t = _in_hay(term, title_norm, title_comp)
        hit_e = _in_hay(term, excerpt_norm, excerpt_comp)
        hit_c = _in_hay(term, content_norm, content_comp)
        if hit_t or hit_e or hit_c:
            related_any_hits += 1
            if hit_t:
                related_title_hits += 1
                score += 12 if related_title_hits <= 3 else 4
            elif hit_e:
                score += 7 if related_any_hits <= 4 else 2
            else:
                score += 4 if related_any_hits <= 5 else 1
            _record_match(term)

    # Khớp thêm các từ khóa riêng người dùng tự gõ (hữu ích với từ khóa mới ngoài từ điển).
    if not plan.get("concept_ids"):
        for tok in plan.get("user_tokens") or ():
            hit_t = _in_hay(tok, title_norm, title_comp)
            hit_e = _in_hay(tok, excerpt_norm, excerpt_comp)
            hit_c = _in_hay(tok, content_norm, content_comp)
            if hit_t or hit_e or hit_c:
                user_token_hits += 1
                score += 26 if hit_t else (14 if hit_e else 8)
                _record_match(tok)

    hay_all_norm = f"{title_norm} {excerpt_norm} {content_norm}"
    hay_all_comp = title_comp + excerpt_comp + content_comp
    spiritual_query = (genre == "spiritual" or
                       any(term in compact for term in _SPIRITUAL_TERMS))
    spiritual_hit = any(_in_hay(term, hay_all_norm, hay_all_comp)
                        for term in _SPIRITUAL_TERMS)
    teller_hit = any(_in_hay(term, hay_all_norm, hay_all_comp)
                     for term in _ORAL_TELLER_TERMS)
    context_hit = any(_in_hay(term, hay_all_norm, hay_all_comp)
                      for term in _ORAL_RURAL_TERMS)

    if spiritual_query:
        score += 12 if spiritual_hit else 0
        score += 6 if context_hit else 0
        score += 5 if teller_hit else 0

    strict_topic = bool(plan.get("strict_topic") or spiritual_query)
    has_specific_concept = bool(plan.get("concept_ids")) and (
        "chuyen_ma_tong_hop" not in (plan.get("concept_ids") or ())
    )

    # Cổng cứng quyết định nhận/loại bài:
    if has_specific_concept:
        # Truy vấn có chủ đề cụ thể (vd trùng tang, bốc mộ, mẹ chồng nàng dâu):
        # phải có ít nhất 1 từ khóa cốt lõi HOẶC >= 2 từ vệ tinh (ít nhất 1 trên tiêu đề/tóm tắt)
        # và với tâm linh phải có tín hiệu tâm linh/tang sự thật.
        accepted = bool(
            core_any_hits >= 1 or (
                related_any_hits >= 2 and (related_title_hits >= 1 or related_any_hits >= 3)
                and (not spiritual_query or spiritual_hit)
            )
        )
    elif spiritual_query:
        accepted = bool(spiritual_hit and (core_any_hits >= 1 or user_token_hits >= 1 or related_any_hits >= 1))
    elif strict_topic:
        accepted = bool(core_any_hits >= 1 or user_token_hits >= 1 or related_any_hits >= 1)
    else:
        accepted = True

    if not accepted:
        score = min(score, 18)

    if not accepted:
        tier, label = "rejected", "Lọc bỏ (lạc đề)"
    elif core_title_hits >= 1:
        tier, label = "exact", "Khớp sát tiêu đề"
    elif core_any_hits >= 1:
        tier, label = "strong", "Khớp sát nội dung"
    else:
        tier, label = "related", "Đúng mô-típ liên quan"

    return {
        "relevance_score": max(0, min(100, int(score))),
        "relevance_terms": matched[:6],
        "relevance_accepted": bool(accepted),
        "strict_relevance": bool(strict_topic),
        "relevance_tier": tier,
        "match_label": label,
    }


def _rank_direct_rows(rows: Iterable[Dict], query: str, limit: int) -> List[Dict]:
    compact = _compact_chinese_query(query)
    terms = [compact[index:index + 2] for index in range(0, len(compact), 2)
             if len(compact[index:index + 2]) == 2]

    def score(row):
        title = str(row.get("title") or "")
        excerpt = str(row.get("excerpt") or "")
        return (sum(title.count(term) for term in terms) * 10 +
                sum(excerpt.count(term) for term in terms))

    return sorted((dict(row) for row in rows), key=score, reverse=True)[:limit]


def _html_search_links(page: str, base_url: str, domain: str,
                       path_pattern: str, limit: int) -> List[Dict]:
    rows, seen = [], set()
    pattern = re.compile(
        r'<a\b([^>]*?)href=["\']([^"\']+)["\']([^>]*)>([\s\S]*?)</a>', re.I)
    for match in pattern.finditer(page or ""):
        attrs = (match.group(1) or "") + " " + (match.group(3) or "")
        link = html.unescape(match.group(2) or "").strip()
        link = urljoin(base_url, link if not link.startswith("//") else "https:" + link)
        if (not _domain_matches(link, domain) or link in seen or
                not re.search(path_pattern, urlparse(link).path, flags=re.I)):
            continue
        title_attr = re.search(r'\btitle=["\']([^"\']+)["\']', attrs, flags=re.I)
        title = _clean_html_fragment(title_attr.group(1) if title_attr else match.group(4))
        if len(title) < 2 or title in _GENERIC_LINK_LABELS:
            continue
        # Ưu tiên đúng hàng <tr>/<li> chứa link để không lẫn HTML hoặc bài hàng xóm.
        tr_open = page.rfind("<tr", max(0, match.start() - 600), match.start())
        tr_close = page.find("</tr>", match.end(), min(len(page), match.end() + 800))
        if tr_open != -1 and tr_close != -1:
            nearby = page[tr_open:tr_close + 5]
        else:
            li_open = page.rfind("<li", max(0, match.start() - 400), match.start())
            li_close = page.find("</li>", match.end(), min(len(page), match.end() + 600))
            if li_open != -1 and li_close != -1:
                nearby = page[li_open:li_close + 5]
            else:
                nearby = page[max(0, match.start() - 200):
                              min(len(page), match.end() + 450)]
        excerpt = _clean_html_fragment(nearby)
        excerpt = re.sub(r"\s*\n+\s*", " · ", excerpt).strip()
        metrics = _text_metrics(nearby)
        seen.add(link)
        rows.append({
            "kind": "reference", "provider": "site_search", "title": title,
            "url": link, "excerpt": excerpt[:420], "channel": domain,
            "duration": 0, **metrics,
        })
        if len(rows) >= limit:
            break
    return rows


def _json_ld_article(page: str) -> Dict:
    def candidates(value):
        if isinstance(value, list):
            for item in value:
                yield from candidates(item)
        elif isinstance(value, dict):
            yield value
            yield from candidates(value.get("@graph"))

    for raw in re.findall(
            r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>'
            r'([\s\S]*?)</script>', page or "", flags=re.I):
        try:
            payload = json.loads(html.unescape(raw).strip())
        except Exception:
            continue
        for item in candidates(payload):
            body = item.get("articleBody") or item.get("text") or ""
            if len(_clean_html_fragment(str(body))) < 180:
                continue
            author = item.get("author") or ""
            if isinstance(author, list):
                author = ", ".join(str(x.get("name") or "") for x in author
                                   if isinstance(x, dict))
            elif isinstance(author, dict):
                author = author.get("name") or ""
            metrics = _text_metrics(json.dumps(item, ensure_ascii=False))
            interactions = item.get("interactionStatistic") or []
            if isinstance(interactions, dict):
                interactions = [interactions]
            for stat in interactions if isinstance(interactions, list) else []:
                if not isinstance(stat, dict):
                    continue
                count = _metric_number(stat.get("userInteractionCount"))
                kind = str((stat.get("interactionType") or {}).get("@type")
                           if isinstance(stat.get("interactionType"), dict)
                           else stat.get("interactionType") or "").lower()
                if "view" in kind:
                    metrics["read_count"] = max(metrics["read_count"], count)
                else:
                    metrics["engagement_count"] += count
            return {
                "title": _clean_html_fragment(str(
                    item.get("headline") or item.get("name") or "")),
                "content": _clean_html_fragment(str(body)),
                "author": _clean_html_fragment(str(author)),
                "published_at": str(item.get("datePublished") or ""),
                **metrics,
            }
    return {}


def _html_article(page: str) -> Dict:
    structured = _json_ld_article(page)
    if structured:
        return structured
    title = ""
    for pattern in (
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title',
        r'<title[^>]*>([\s\S]*?)</title>',
    ):
        match = re.search(pattern, page or "", flags=re.I)
        if match:
            title = _clean_html_fragment(match.group(1))
            break
    cleaned_page = re.sub(
        r"<(script|style|noscript|nav|header|footer|aside|form)[^>]*>[\s\S]*?</\1>",
        " ", page or "", flags=re.I)
    candidates = []
    for pattern in (
        r'<article\b[^>]*>([\s\S]*?)</article>',
        r'<main\b[^>]*>([\s\S]*?)</main>',
        r'<(?:div|section)[^>]+(?:class|id)=["\'][^"\']*'
        r'(?:RichText|article-body|article-content|maincontent|detail-content|post-content|story-content|entry-content|news_content|art_content|mp-editor|neirong|content|topic-richtext)'
        r'[^"\']*["\'][^>]*>([\s\S]*?)</(?:div|section)>',
    ):
        for value in re.findall(pattern, cleaned_page, flags=re.I):
            text = _clean_html_fragment(value)
            if len(text) >= 180:
                candidates.append(text)
    if not candidates and cleaned_page:
        paras = []
        for p_html in re.findall(r"<p\b[^>]*>([\s\S]*?)</p>", cleaned_page, flags=re.I):
            ptxt = _clean_html_fragment(p_html)
            if len(ptxt) >= 20 and not re.search(r"ICP备|版权所有|免责声明|上一篇|下一篇|相关推荐|返回搜狐", ptxt):
                paras.append(ptxt)
        joined = "\n\n".join(paras).strip()
        if len(joined) >= 220:
            candidates.append(joined)
    content = max(candidates, key=len) if candidates else ""
    return {"title": title, "content": content, "author": "",
            "published_at": "", **_text_metrics(page)}
