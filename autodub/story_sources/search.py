"""Tìm Bing/DuckDuckGo, listing website và video Bilibili/YouTube/Douyin."""
from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional
from urllib.parse import quote, quote_plus, urljoin, urlparse
from urllib.request import Request, urlopen

import requests

from .. import downloader
from ..download_site import (
    detect_site, normalise_search_provider, site_ytdlp_args,
)
from ..utils import log
from .fetch import seed_reference_cache
from .parse import (
    REFERENCE_SOURCES,
    _SPIRITUAL_TERMS,
    _TOPIC_TERMS,
    _clean_html_fragment,
    _compact_chinese_query,
    _decode_http_response,
    _domain_matches,
    _focused_chinese_query,
    _html_search_links,
    _looks_like_article,
    _normalize_user_query,
    _parse_bing_algo_block,
    _pick_domain_url,
    _rank_direct_rows,
    _reference_relevance,
    _search_text,
    _text_metrics,
    _unwrap_search_href,
    _url_from_cite,
)
from .query_map import (
    build_search_plan,
    is_noise_item,
    query_for_source,
    strip_vi_accents,
)

_SO360_LOCK = threading.Lock()
_SO360_LAST_CALL = 0.0
_SO360_COOLDOWN_UNTIL = 0.0

_SEARCH_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 Chrome/127 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/rss+xml",
    "Accept-Language": "zh-CN,zh;q=0.9,vi;q=0.8,en;q=0.7",
}


def _fetch_search_page(url: str, timeout: int = 8) -> str:
    request = Request(url, headers=_SEARCH_HEADERS)
    with urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def _bing_reference_search(keyword: str, domain: str, limit: int) -> List[Dict]:
    """Tìm bài bằng trang HTML Bing; chấp nhận href mới (tilk) và URL trong cite."""
    query = "site:%s %s" % (domain, keyword)
    url = ("https://www.bing.com/search?setlang=zh-hans&count=%d&q=%s" %
           (max(10, min(50, int(limit or 10) * 2)), quote_plus(query)))
    page = _fetch_search_page(url)
    blocks = re.findall(
        r'<li[^>]+class=["\'][^"\']*\bb_algo\b[^"\']*["\'][^>]*>'
        r'([\s\S]*?)</li>', page, flags=re.I)
    if not blocks:
        blocks = [page]
    rows, seen = [], set()
    for block in blocks:
        row = _parse_bing_algo_block(block, domain)
        if not row or row["url"] in seen:
            continue
        seen.add(row["url"])
        rows.append(row)
        if len(rows) >= limit:
            break
    return rows


def _bing_rss_search(keyword: str, domain: str, limit: int) -> List[Dict]:
    query = "site:%s %s" % (domain, keyword)
    url = "https://www.bing.com/search?format=rss&q=" + quote_plus(query)
    page = _fetch_search_page(url)
    rows, seen = [], set()
    for item in re.findall(r"<item>([\s\S]*?)</item>", page, flags=re.I):
        title_m = re.search(r"<title>([\s\S]*?)</title>", item, flags=re.I)
        title = _clean_html_fragment(title_m.group(1) if title_m else "")
        link_m = re.search(r"<link>([\s\S]*?)</link>", item, flags=re.I)
        desc_m = re.search(r"<description>([\s\S]*?)</description>", item, flags=re.I)
        raw_link = _clean_html_fragment(link_m.group(1) if link_m else "")
        link = _pick_domain_url(
            [raw_link, _url_from_cite(desc_m.group(1) if desc_m else "", domain)],
            domain)
        if not title or not link or link in seen:
            continue
        seen.add(link)
        rows.append({"kind": "reference", "provider": "bing_rss", "title": title,
                     "url": link,
                     "excerpt": _clean_html_fragment(desc_m.group(1) if desc_m else "")[:700],
                     "channel": domain, "duration": 0})
        if len(rows) >= limit:
            break
    return rows


def _ddg_reference_search(keyword: str, domain: str, limit: int) -> List[Dict]:
    """DuckDuckGo HTML: Bing hay bỏ ``site:`` hoặc đổi class kết quả."""
    query = "site:%s %s" % (domain, keyword)
    url = "https://html.duckduckgo.com/html/?q=" + quote_plus(query)
    page = _fetch_search_page(url)
    rows, seen = [], set()
    pattern = re.compile(
        r'<a[^>]+class=["\'][^"\']*result__a[^"\']*["\'][^>]*href=["\']([^"\']+)["\']'
        r'[^>]*>([\s\S]*?)</a>', re.I)
    for match in pattern.finditer(page or ""):
        link = _unwrap_search_href(match.group(1))
        if not _domain_matches(link, domain) or link in seen:
            continue
        title = _clean_html_fragment(match.group(2))
        if len(title) < 4:
            continue
        nearby = page[max(0, match.start() - 80):min(len(page), match.end() + 400)]
        excerpt = _clean_html_fragment(nearby)
        seen.add(link)
        rows.append({"kind": "reference", "provider": "duckduckgo", "title": title,
                     "url": link, "excerpt": excerpt[:700], "channel": domain,
                     "duration": 0})
        if len(rows) >= limit:
            break
    return rows


def _toutiao_reference_search(keyword: str, domain: str, limit: int,
                              pd: str = "information") -> List[Dict]:
    """Tìm bài trên so.toutiao.com (trả JSON sạch trong script, có lượt đọc thật)."""
    query = f"site:{domain} {keyword}".strip() if domain and domain != "toutiao.com" else str(keyword or "").strip()
    if not query:
        return []
    params = {"dvpf": "pc", "keyword": query}
    if pd and (not domain or domain == "toutiao.com"):
        params["pd"] = pd
    headers = {
        "User-Agent": _SEARCH_HEADERS["User-Agent"],
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    resp = requests.get("https://so.toutiao.com/search", params=params, headers=headers, timeout=12)
    resp.raise_for_status()
    page = _decode_http_response(resp)
    rows, seen = [], set()
    for raw in re.findall(r'<script[^>]+type=["\']application/json["\'][^>]*>([\s\S]*?)</script>', page or "", flags=re.I):
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        data = obj.get("data") if isinstance(obj, dict) else None
        if not isinstance(data, dict):
            continue
        disp = data.get("display") if isinstance(data.get("display"), dict) else {}
        emph = disp.get("emphasized") if isinstance(disp.get("emphasized"), dict) else {}
        info = disp.get("info") if isinstance(disp.get("info"), dict) else {}
        title = _clean_html_fragment(str(emph.get("title") or data.get("title") or disp.get("title") or ""))
        summary = _clean_html_fragment(str(emph.get("summary") or data.get("abstract") or disp.get("summary") or ""))
        url = str(data.get("article_url") or data.get("source_url") or data.get("url") or info.get("url") or "").strip()
        if not url and isinstance(info.get("preload"), dict):
            htmls = info["preload"].get("html") or []
            if htmls:
                url = str(htmls[0])
        if not title or len(title) < 4 or not url.startswith("http"):
            continue
        if domain and not _domain_matches(url, domain):
            continue
        noisy, _reason = is_noise_item(title, summary, url)
        if noisy or url in seen:
            continue
        seen.add(url)
        reads = int(data.get("read_count") or data.get("show_pv") or 0)
        eng = int(data.get("digg_count") or 0) + int(data.get("comment_count") or 0)
        rows.append({
            "kind": "reference", "provider": "toutiao_search", "title": title,
            "url": url, "excerpt": summary[:600],
            "channel": (urlparse(url).hostname or domain or "toutiao.com"),
            "duration": 0, "read_count": reads, "engagement_count": eng,
        })
        if len(rows) >= limit:
            break
    return rows


def _so360_reference_search(keyword: str, domain: str, limit: int) -> List[Dict]:
    """Tìm trên Qihoo 360 (so.com) có khóa tiết lưu để tránh bị captcha hàng loạt."""
    global _SO360_LAST_CALL, _SO360_COOLDOWN_UNTIL
    now = time.monotonic()
    if now < _SO360_COOLDOWN_UNTIL:
        return []
    query = f"site:{domain} {keyword}".strip() if domain else str(keyword or "").strip()
    if not query:
        return []
    with _SO360_LOCK:
        now = time.monotonic()
        if now < _SO360_COOLDOWN_UNTIL:
            return []
        wait = 0.55 - (now - _SO360_LAST_CALL)
        if wait > 0:
            time.sleep(wait)
        _SO360_LAST_CALL = time.monotonic()
        headers = {
            "User-Agent": _SEARCH_HEADERS["User-Agent"],
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        resp = requests.get("https://www.so.com/s", params={"q": query}, headers=headers, timeout=10)
        resp.raise_for_status()
        page = _decode_http_response(resp)
        if len(page) < 15000 and ("验证" in page or "captcha" in page.lower()):
            _SO360_COOLDOWN_UNTIL = time.monotonic() + 180.0
            return []
    blocks = re.findall(r'<li[^>]+class=["\'][^"\']*\bres-list\b[^"\']*["\'][^>]*>([\s\S]*?)</li>', page, flags=re.I)
    rows, seen = [], set()
    for block in blocks:
        m = re.search(r'<h3[^>]*>[\s\S]*?<a[^>]+href=["\']([^"\']+)["\']([^>]*)>([\s\S]*?)</a>', block, flags=re.I)
        if not m:
            continue
        href, attrs, raw_title = m.group(1), m.group(2), m.group(3)
        md = re.search(r'data-mdurl=["\']([^"\']+)["\']', attrs + " " + block, flags=re.I)
        link = md.group(1) if md else href
        title = _clean_html_fragment(raw_title)
        if not title or not link.startswith("http"):
            continue
        if domain and not _domain_matches(link, domain):
            continue
        p = re.search(r'<p[^>]+class=["\'][^"\']*res-desc[^"\']*["\'][^>]*>([\s\S]*?)</p>', block, flags=re.I)
        if not p:
            p = re.search(r'<div[^>]+class=["\'][^"\']*res-comm-con[^"\']*["\'][^>]*>([\s\S]*?)</div>', block, flags=re.I)
        excerpt = _clean_html_fragment(p.group(1)) if p else ""
        noisy, _reason = is_noise_item(title, excerpt, link)
        if noisy or link in seen:
            continue
        seen.add(link)
        rows.append({
            "kind": "reference", "provider": "so360", "title": title,
            "url": link, "excerpt": excerpt[:600], "channel": domain or (urlparse(link).hostname or "so.com"),
            "duration": 0,
        })
        if len(rows) >= limit:
            break
    return rows


def _filter_decoy_rows(rows: List[Dict], domain: str) -> List[Dict]:
    """Loại kết quả mồi chống bot (StackOverflow, bài tập kinh tế, sai domain...)."""
    out = []
    for row in rows or []:
        url = str(row.get("url") or "")
        if domain and not _domain_matches(url, domain):
            continue
        noisy, _ = is_noise_item(str(row.get("title") or ""), str(row.get("excerpt") or ""), url)
        if noisy:
            continue
        out.append(row)
    return out


def _web_reference_search(keyword: str, domain: str, limit: int) -> List[Dict]:
    """Ưu tiên Toutiao/360 cho nguồn Trung; Bing HTML/RSS & DDG có chống kết quả mồi."""
    last_error = ""
    is_cn_domain = any(domain.endswith(d) for d in (
        "zhihu.com", "sohu.com", "163.com", "douban.com", "toutiao.com",
        "660i.com", "gushi365.com", "6mj.com", "qidian.com", "qimao.com", "zongheng.com",
    ))
    engines = (
        (_toutiao_reference_search, _so360_reference_search, _bing_reference_search, _ddg_reference_search)
        if is_cn_domain
        else (_bing_reference_search, _bing_rss_search, _ddg_reference_search)
    )
    for fn in engines:
        try:
            rows = _filter_decoy_rows(fn(keyword, domain, limit), domain)
        except Exception as exc:
            last_error = "%s: %s" % (fn.__name__, exc)
            rows = []
        if rows:
            return rows
    if last_error:
        log("Tìm web %s tạm lỗi: %s" % (domain, last_error[:180]), "warn")
    return []


def _truyenmacothat_search(query: str, limit: int) -> List[Dict]:
    """Tìm truyện ma toàn văn (10.000–30.000 chữ) trên truyenmacothat.net."""
    url = f"https://truyenmacothat.net/?s={quote_plus(query)}&post_type=truyen"
    headers = {"User-Agent": _SEARCH_HEADERS["User-Agent"], "Accept-Language": "vi-VN,vi;q=0.9"}
    resp = requests.get(url, headers=headers, timeout=14)
    resp.raise_for_status()
    page = _decode_http_response(resp)
    rows, seen = [], set()
    for match in re.finditer(
        r'<a\b[^>]+href=["\'](https?://(?:www\.)?truyenmacothat\.net/truyen/[^"\']+)["\'][^>]*>([\s\S]*?)</a>',
        page, flags=re.I,
    ):
        link = match.group(1).strip()
        title = _clean_html_fragment(match.group(2))
        if not title or len(title) < 4 or link in seen:
            continue
        if title.casefold() in {"đọc tiếp", "xem thêm", "chi tiết"}:
            continue
        nearby = page[max(0, match.start() - 180):min(len(page), match.end() + 500)]
        excerpt = _clean_html_fragment(nearby)
        seen.add(link)
        rows.append({
            "kind": "reference", "provider": "truyenmacothat_search", "title": title,
            "url": link, "excerpt": excerpt[:420], "channel": "truyenmacothat.net",
            "duration": 0,
        })
        if len(rows) >= limit:
            break
    return rows


def _truyenma_net_search(query: str, limit: int) -> List[Dict]:
    """Tìm truyện ma có lượt xem và mô tả cốt truyện trên truyenma.net."""
    url = f"https://truyenma.net/?s={quote_plus(query)}"
    headers = {"User-Agent": _SEARCH_HEADERS["User-Agent"], "Accept-Language": "vi-VN,vi;q=0.9"}
    resp = requests.get(url, headers=headers, timeout=14)
    resp.raise_for_status()
    page = _decode_http_response(resp)
    rows, seen = [], set()
    for match in re.finditer(
        r'<h[23][^>]*>[\s\S]*?<a\b[^>]+href=["\'](https?://(?:www\.)?truyenma\.net/[^"\']+)["\'][^>]*>([\s\S]*?)</a>',
        page, flags=re.I,
    ):
        link = match.group(1).strip()
        title = _clean_html_fragment(match.group(2))
        path = (urlparse(link).path or "").strip("/")
        if not title or len(title) < 6 or not path or "/" in path or link in seen:
            continue
        nearby = page[max(0, match.start() - 120):min(len(page), match.end() + 650)]
        excerpt = _clean_html_fragment(nearby)
        metrics = _text_metrics(nearby)
        seen.add(link)
        rows.append({
            "kind": "reference", "provider": "truyenma_net_search", "title": title,
            "url": link, "excerpt": excerpt[:420], "channel": "truyenma.net",
            "duration": 0, **metrics,
        })
        if len(rows) >= limit:
            break
    return rows


def _metruyenma_search(query: str, limit: int) -> List[Dict]:
    """Tìm trên metruyenma.net qua Blogger JSON Feed (kèm sẵn toàn văn, nạp cache tức thì)."""
    headers = {"User-Agent": _SEARCH_HEADERS["User-Agent"], "Accept": "application/json"}
    q_param = f'"{query}"' if " " in query else query
    resp = requests.get(
        "https://www.metruyenma.net/feeds/posts/default",
        params={"q": q_param, "alt": "json", "max-results": max(8, min(20, limit * 2))},
        headers=headers, timeout=12,
    )
    resp.raise_for_status()
    entries = ((resp.json() or {}).get("feed") or {}).get("entry") or []
    rows, seen = [], set()
    for entry in entries:
        title = _clean_html_fragment(str((entry.get("title") or {}).get("$t") or ""))
        link = next((str(x.get("href") or "") for x in (entry.get("link") or [])
                     if x.get("rel") == "alternate"), "")
        raw_html = str((entry.get("content") or entry.get("summary") or {}).get("$t") or "")
        body = _clean_html_fragment(raw_html)
        if not title or not link or link in seen:
            continue
        seen.add(link)
        if len(body) >= 280:
            seed_reference_cache(link, {
                "title": title, "rawContent": body, "source": "Mê Truyện Ma · Dân gian Việt",
                "sourceUrl": link, "author": "", "publishedAt": str((entry.get("published") or {}).get("$t") or ""),
                "language": "vi", "tags": [query],
                "notes": "Chỉ dùng làm chất liệu; phải viết lại hoàn toàn. Cách lấy nội dung: blogger_json.",
                "narrative_style": "Dân gian Việt · đọc nhanh toàn văn", "content_form": "folklore",
                "fetch_mode": "blogger_json", "read_count": 0, "engagement_count": 0,
            })
        rows.append({
            "kind": "reference", "provider": "metruyenma_json", "title": title,
            "url": link, "excerpt": body[:420], "channel": "metruyenma.net",
            "duration": 0,
        })
        if len(rows) >= limit:
            break
    return rows


def _vietnamnet_search(query: str, limit: int) -> List[Dict]:
    """Tìm bài đời sống, gia đình & tâm linh trực tiếp trên vietnamnet.vn."""
    url = "https://vietnamnet.vn/tim-kiem?q=" + quote_plus(query)
    headers = {"User-Agent": _SEARCH_HEADERS["User-Agent"], "Accept-Language": "vi-VN,vi;q=0.9"}
    resp = requests.get(url, headers=headers, timeout=14)
    resp.raise_for_status()
    page = _decode_http_response(resp)
    rows = _html_search_links(page, resp.url, "vietnamnet.vn", r"-\d+\.html$", max(12, limit * 2))
    out, seen = [], set()
    for row in rows:
        noisy, _ = is_noise_item(row.get("title", ""), row.get("excerpt", ""), row.get("url", ""))
        if noisy or row["url"] in seen:
            continue
        seen.add(row["url"])
        row["provider"] = "vietnamnet_search"
        out.append(row)
        if len(out) >= limit:
            break
    return out


def _vnexpress_rss_search(query: str, limit: int) -> List[Dict]:
    """Quét RSS Tâm sự & Đời sống của VnExpress, chỉ giữ bài khớp từ khóa."""
    headers = {"User-Agent": _SEARCH_HEADERS["User-Agent"], "Accept": "application/rss+xml,text/xml"}
    plan = build_search_plan(query)
    needles = [strip_vi_accents(t) for t in (plan.get("core_terms") or []) + (plan.get("related_terms") or []) + (plan.get("user_tokens") or [])]
    needles = [n for n in dict.fromkeys(needles) if len(n) >= 3]
    rows, seen = [], set()
    for feed_url in ("https://vnexpress.net/rss/tam-su.rss", "https://vnexpress.net/rss/gia-dinh.rss"):
        try:
            resp = requests.get(feed_url, headers=headers, timeout=10)
            resp.raise_for_status()
            xml = _decode_http_response(resp)
        except Exception:
            continue
        for item in re.findall(r"<item>([\s\S]*?)</item>", xml, flags=re.I):
            tm = re.search(r"<title>(?:<!\[CDATA\[)?([\s\S]*?)(?:\]\]>)?</title>", item, flags=re.I)
            lm = re.search(r"<link>([\s\S]*?)</link>", item, flags=re.I)
            dm = re.search(r"<description>(?:<!\[CDATA\[)?([\s\S]*?)(?:\]\]>)?</description>", item, flags=re.I)
            title = _clean_html_fragment(tm.group(1) if tm else "")
            link = _clean_html_fragment(lm.group(1) if lm else "")
            desc = _clean_html_fragment(dm.group(1) if dm else "")
            if not title or not link.startswith("http") or link in seen:
                continue
            hay = strip_vi_accents(title + " " + desc)
            hits = sum(1 for n in needles if n in hay)
            if needles and hits == 0:
                continue
            seen.add(link)
            rows.append({
                "kind": "reference", "provider": "vnexpress_rss", "title": title,
                "url": link, "excerpt": desc[:420], "channel": "vnexpress.net",
                "duration": 0, "_rss_hits": hits,
            })
    rows.sort(key=lambda r: int(r.pop("_rss_hits", 0)), reverse=True)
    return rows[:limit]


def _douban_rexxar_search(query: str, limit: int) -> List[Dict]:
    """Tìm trên Douban qua mobile JSON API Rexxar (đọc sạch, không vỡ thẻ HTML)."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
        ),
        "Referer": "https://m.douban.com/search/",
        "Accept": "application/json",
    }
    resp = requests.get(
        "https://m.douban.com/rexxar/api/v2/search",
        params={"q": query, "count": max(10, min(20, limit * 2))},
        headers=headers, timeout=12,
    )
    resp.raise_for_status()
    items = (((resp.json() or {}).get("contents") or {}).get("items")) or []
    rows, seen = [], set()
    for it in items:
        tgt = it.get("target") if isinstance(it.get("target"), dict) else {}
        title = _clean_html_fragment(str(tgt.get("title") or ""))
        abstract = _clean_html_fragment(str(tgt.get("abstract") or ""))
        uri = str(tgt.get("url") or tgt.get("uri") or "")
        m_topic = re.search(r"/group/topic/(\d+)", uri)
        m_note = re.search(r"/note/(\d+)", uri)
        if m_topic:
            link = f"https://www.douban.com/group/topic/{m_topic.group(1)}/"
        elif m_note:
            link = f"https://www.douban.com/note/{m_note.group(1)}/"
        else:
            continue
        noisy, _ = is_noise_item(title, abstract, link)
        if not title or noisy or link in seen:
            continue
        seen.add(link)
        rows.append({
            "kind": "reference", "provider": "douban_rexxar_search", "title": title,
            "url": link, "excerpt": abstract[:420], "channel": "www.douban.com",
            "duration": 0,
        })
        if len(rows) >= limit:
            break
    return rows


def _reddit_pullpush_search(query: str, subreddits: List[str], limit: int,
                            source: Dict) -> List[Dict]:
    """Tìm truyện ngôi thứ nhất trên Reddit qua Pullpush JSON API (kèm sẵn toàn văn, không 403)."""
    subs = [str(s).strip() for s in (subreddits or ["nosleep"]) if str(s).strip()]
    rows, seen = [], set()
    per_sub = max(4, (limit + len(subs) - 1) // max(1, len(subs)) + 2)
    for sub in subs[:3]:
        try:
            resp = requests.get(
                "https://api.pullpush.io/reddit/search/submission/",
                params={"subreddit": sub, "q": query, "size": min(15, per_sub * 2),
                        "sort": "desc", "sort_type": "score"},
                headers={"User-Agent": "AutoDubVN/3.2 content-research"},
                timeout=12,
            )
            resp.raise_for_status()
            posts = (resp.json() or {}).get("data") or []
        except Exception:
            continue
        for post in posts:
            title = str(post.get("title") or "").strip()
            body = str(post.get("selftext") or "").strip()
            permalink = str(post.get("permalink") or "").strip()
            if not title or len(body) < 350 or body in {"[removed]", "[deleted]"}:
                continue
            link = ("https://www.reddit.com" + permalink) if permalink.startswith("/") else str(post.get("full_link") or "")
            if not link.startswith("http") or link in seen:
                continue
            seen.add(link)
            score = int(post.get("score") or 0)
            comments = int(post.get("num_comments") or 0)
            seed_reference_cache(link, {
                "title": title, "rawContent": body,
                "source": str(source.get("name") or f"Reddit r/{sub}"),
                "sourceUrl": link, "author": str(post.get("author") or ""),
                "publishedAt": str(post.get("created_utc") or ""),
                "language": "en", "tags": [query, f"r/{sub}"],
                "notes": "Chỉ lấy cốt truyện và cú lật; bắt buộc Việt hóa hoàn toàn. Cách lấy nội dung: pullpush_json.",
                "narrative_style": str(source.get("narrative_style") or "Ngôi thứ nhất"),
                "content_form": str(source.get("content_form") or "experience"),
                "fetch_mode": "pullpush_json", "read_count": 0,
                "engagement_count": score + comments,
            })
            rows.append({
                "kind": "reference", "provider": "reddit_pullpush", "title": title,
                "url": link, "excerpt": body[:420], "channel": f"reddit.com/r/{sub}",
                "duration": 0, "read_count": 0, "engagement_count": score + comments,
            })
            if len(rows) >= limit:
                return rows
    return rows


def _site_listing_search(keyword: str, source: Dict, limit: int) -> List[Dict]:
    """Lấy bài từ trang mục lục website dân gian — TUYỆT ĐỐI không chèn bài 0 điểm lạc đề."""
    domain = str(source.get("domain") or "")
    plan = build_search_plan(keyword)
    query = query_for_source(plan, source) or _focused_chinese_query(keyword) or keyword
    encoded = quote_plus(query)
    urls = [str(template).replace("{query}", encoded)
            for template in (source.get("listing_urls") or []) if template]
    if not urls:
        return []
    headers = {
        "User-Agent": _SEARCH_HEADERS["User-Agent"],
        "Accept-Language": "zh-CN,zh;q=0.9,vi;q=0.8",
    }
    rows, seen = [], set()
    match_terms = [t for t in (plan.get("core_terms") or []) + (plan.get("related_terms") or []) if t]
    if not match_terms:
        compact = _search_text(query)
        match_terms = [term for term in _TOPIC_TERMS if term in compact] or ([compact] if compact else [])
    for page_url in urls:
        try:
            response = requests.get(page_url, headers=headers, timeout=15)
            response.raise_for_status()
            page = _decode_http_response(response)
        except Exception:
            continue
        path_pat = str(source.get("article_path_pattern") or ".+")
        found = _html_search_links(
            page, page_url, domain,
            path_pat, max(40, int(limit or 8) * 6))
        scored = []
        for row in found:
            if row["url"] in seen or not _looks_like_article(row["url"], row["title"]):
                continue
            rel = _reference_relevance({"title": row["title"], "url": row["url"]}, keyword)
            if rel.get("relevance_accepted"):
                scored.append((int(rel.get("relevance_score") or 0), row))
        scored.sort(key=lambda item: item[0], reverse=True)
        for _score, row in scored:
            if row["url"] in seen:
                continue
            seen.add(row["url"])
            row["provider"] = "site_listing"
            rows.append(row)
            if len(rows) >= limit:
                return rows
    return rows


def _direct_reference_search(keyword: str, source: Dict, limit: int,
                             spiritual_context: bool = False,
                             plan: Optional[Dict] = None) -> List[Dict]:
    """Dùng ô tìm kiếm/API chính chủ theo đúng ngôn ngữ nguồn; lọc chặt trước khi trả."""
    strategy = str(source.get("direct_search") or "").strip()
    if not strategy:
        return []
    plan = plan or build_search_plan(keyword)
    src_query = query_for_source(plan, source)
    if strategy == "truyenmacothat":
        return _truyenmacothat_search(src_query, limit)
    if strategy == "truyenma_net":
        return _truyenma_net_search(src_query, limit)
    if strategy == "metruyenma":
        return _metruyenma_search(src_query, limit)
    if strategy == "vietnamnet":
        return _vietnamnet_search(src_query, limit)
    if strategy == "vnexpress_rss":
        return _vnexpress_rss_search(src_query, limit)
    if strategy == "toutiao":
        # Tìm chủ yếu bài viết (pd=information); nếu ít quá thì gộp thêm tìm tổng hợp.
        rows = _toutiao_reference_search(src_query, "toutiao.com", limit, pd="information")
        if len(rows) < max(3, limit // 2):
            extra = _toutiao_reference_search(src_query, "", limit, pd="")
            seen = {r["url"] for r in rows}
            for item in extra:
                if item["url"] not in seen:
                    seen.add(item["url"])
                    rows.append(item)
                if len(rows) >= limit:
                    break
        return rows
    if strategy in {"sohu_web", "netease_web"}:
        dom = str(source.get("domain") or "")
        rows = _toutiao_reference_search(src_query, dom, limit, pd="")
        if not rows:
            rows = _so360_reference_search(src_query, dom, limit)
        return rows
    if strategy == "reddit_pullpush":
        return _reddit_pullpush_search(
            src_query, list(source.get("subreddits") or ["AmItheAsshole"]), limit, source)
    if strategy == "site_listing":
        return _site_listing_search(keyword, source, limit)

    normalized = _normalize_user_query(src_query or keyword)
    compact = _compact_chinese_query(normalized)
    spiritual = (plan.get("genre") == "spiritual" or
                 any(term in compact for term in _SPIRITUAL_TERMS))
    query = (_compact_chinese_query(normalized) if strategy in {
        "douban_groups", "douban_read", "hongxiu"
    } and not spiritual else _focused_chinese_query(normalized))
    if strategy == "douban_groups":
        if (spiritual_context or spiritual) and not any(w in query for w in ("灵异", "鬼", "怪谈", "恐怖", "撞邪", "撞鬼")):
            query = f"{query} 灵异".strip()
        try:
            rexxar_rows = _douban_rexxar_search(query, limit)
            if rexxar_rows:
                return _rank_direct_rows(rexxar_rows, query, limit)
        except Exception:
            pass
    headers = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 Chrome/127 Safari/537.36"),
        "Accept-Language": "zh-CN,zh;q=0.9,vi;q=0.8",
    }
    if strategy == "qimao":
        response = requests.get("https://www.qimao.com/api/search/result",
                                params={"keyword": query, "page": 1},
                                headers=headers, timeout=15)
        response.raise_for_status()
        items = ((response.json().get("data") or {}).get("search_list") or [])
        rows = [{
            "kind": "reference", "provider": "qimao_search",
            "title": _clean_html_fragment(str(item.get("title") or "")),
            "url": str(item.get("read_url") or
                       "https://www.qimao.com/shuku/%s/" % item.get("book_id")),
            "excerpt": _clean_html_fragment(str(item.get("intro") or ""))[:700],
            "channel": source["domain"], "duration": 0,
            "author": str(item.get("author") or ""),
            "word_count_label": str(item.get("words_num") or ""),
        } for item in items if item.get("title") and item.get("book_id")]
        return _rank_direct_rows(rows, query, limit)
    if strategy == "zongheng":
        response = requests.get("https://search.zongheng.com/search/book",
                                params={"keyword": query, "pageNo": 1,
                                        "pageNum": max(10, limit * 3),
                                        "sort": "totalClick"},
                                headers={**headers, "Referer": "https://search.zongheng.com/"},
                                timeout=15)
        response.raise_for_status()
        payload = response.json()
        items = ((((payload.get("data") or {}).get("datas") or {}).get("list")) or [])
        rows = [{
            "kind": "reference", "provider": "zongheng_search",
            "title": _clean_html_fragment(str(item.get("name") or "")),
            "url": "https://book.zongheng.com/book/%s.html" % item.get("bookId"),
            "excerpt": _clean_html_fragment(str(item.get("description") or ""))[:700],
            "channel": source["domain"], "duration": 0,
            "author": str(item.get("authorName") or ""),
            "word_count": int(item.get("totalWord") or 0),
            "read_count": int(item.get("totalClick") or 0),
            "engagement_count": int(item.get("totalRecommend") or 0),
        } for item in items if item.get("name") and item.get("bookId")]
        return _rank_direct_rows(rows, query, limit)

    if strategy == "douban_groups":
        url = ("https://www.douban.com/group/search?cat=1013&sort=relevance&q=" +
               quote_plus(query))
        path_pattern = r"/group/topic/\d+"
    elif strategy == "douban_read":
        url = "https://read.douban.com/search?q=" + quote_plus(query)
        path_pattern = r"/(?:ebook|column)/\d+"
    elif strategy == "hongxiu":
        url = "https://www.hongxiu.com/search?kw=" + quote_plus(query)
        path_pattern = r"/book/\d+"
    elif strategy == "qidian_mobile":
        url = "https://m.qidian.com/soushu/%s.html" % quote(query, safe="")
        path_pattern = r"/(?:book|chapter)/\d+"
    else:
        return []
    response = requests.get(url, headers=headers, timeout=15)
    response.raise_for_status()
    rows = _html_search_links(_decode_http_response(response), url, source["domain"],
                              path_pattern, max(10, limit * 3))
    return _rank_direct_rows(rows, query, limit)


def search_web_references(keyword: str, source_keys=None, limit: int = 20) -> List[Dict]:
    """Tìm bài tham khảo theo kế hoạch song ngữ Việt ↔ Trung ↔ Anh, lọc chặt lạc đề."""
    keyword = _normalize_user_query(keyword)
    if not keyword:
        raise ValueError("Hãy nhập từ khóa tham khảo.")
    plan = build_search_plan(keyword)
    selected_raw = [str(x).strip() for x in (source_keys or []) if str(x).strip()]
    if not selected_raw or "auto" in selected_raw or "auto_best" in selected_raw:
        selected = set(plan["recommended_source_keys"])
    else:
        selected = set(selected_raw)
    sources = [x for x in REFERENCE_SOURCES if not selected or x["key"] in selected]
    folklore_keys = {"660i_story", "gushi365", "minjian6mj", "truyenmacothat", "truyenma_net", "metruyenma"}
    spiritual_context = bool((selected and (selected & folklore_keys)) or plan.get("genre") == "spiritual")
    wanted = max(1, min(50, int(limit or 20)))
    each_cap = 14 if spiritual_context else 10
    each = max(4, min(each_cap, (wanted + max(1, len(sources)) - 1) // max(1, len(sources)) + 3))

    def search_one(source):
        src_query = query_for_source(plan, source)
        suffix = str(source.get("search_suffix") or "").strip()
        # Không nối thêm suffix nếu truy vấn đã chứa từ khóa ngữ cảnh rồi.
        web_query = src_query
        if suffix and not any(w in src_query for w in suffix.split()):
            web_query = f"{src_query} {suffix}".strip()
        direct_error = ""
        try:
            direct = _direct_reference_search(
                keyword, source, each, spiritual_context=spiritual_context, plan=plan)
        except Exception as exc:
            direct, direct_error = [], str(exc)

        # Lọc sơ bộ bằng cổng liên quan cứng: KHÔNG nhả lại bài rác/lạc đề từ direct_fallback!
        if direct and plan.get("strict_topic"):
            accepted_direct = []
            for row in direct:
                rel = _reference_relevance(row, keyword)
                if rel["relevance_accepted"]:
                    row.update(rel)
                    accepted_direct.append(row)
            direct = accepted_direct
        if direct:
            return source, direct, ""

        # Nếu nguồn chuyên trực tiếp (Việt / Reddit / Toutiao) không có bài khớp thì không bắn
        # sang Bing dễ sinh kết quả mồi lạc đề.
        if source.get("direct_search") in {
            "truyenmacothat", "truyenma_net", "metruyenma", "vietnamnet",
            "vnexpress_rss", "reddit_pullpush", "toutiao", "site_listing",
        }:
            return source, [], direct_error

        try:
            web_rows = _web_reference_search(web_query, source["domain"], each)
            if web_rows and plan.get("strict_topic"):
                filtered = []
                for row in web_rows:
                    rel = _reference_relevance(row, keyword)
                    if rel["relevance_accepted"]:
                        row.update(rel)
                        filtered.append(row)
                web_rows = filtered
            return source, web_rows, ""
        except Exception as exc:
            error = str(exc)
            if direct_error:
                error = "tìm trực tiếp: %s; web: %s" % (direct_error, error)
            return source, [], error

    results = []
    workers = max(1, min(6, len(sources)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(search_one, source): index
                   for index, source in enumerate(sources)}
        for future in as_completed(futures):
            source, found, error = future.result()
            results.append((futures[future], source, found, error))

    rows, seen_urls, seen_titles = [], set(), set()
    for _index, source, found, error in sorted(results, key=lambda value: value[0]):
        if error:
            log("Nguồn tham khảo %s tạm không truy cập được: %s" %
                (source["name"], error), "warn")
            continue
        for row in found:
            url = str(row.get("url") or "").strip()
            norm_title = _search_text(strip_vi_accents(str(row.get("title") or "")))[:48]
            if not url or url in seen_urls or (norm_title and norm_title in seen_titles):
                continue
            seen_urls.add(url)
            if norm_title:
                seen_titles.add(norm_title)
            row["source_key"] = source["key"]
            row["source_name"] = source["name"]
            row["language"] = source["lang"]
            row["source_priority"] = source.get("priority", "")
            row["narrative_style"] = source.get("narrative_style", "")
            row["content_form"] = source.get("content_form", "")
            row["source_notes"] = source.get("notes", "")
            if "relevance_score" not in row:
                row.update(_reference_relevance(row, keyword))
            rows.append(row)

    tier_order = {"exact": 0, "strong": 1, "related": 2, "rejected": 3}
    rows.sort(key=lambda r: (
        tier_order.get(str(r.get("relevance_tier") or "related"), 2),
        -int(r.get("relevance_score") or 0),
        -int(r.get("read_count") or 0),
        -int(r.get("engagement_count") or 0),
    ))
    return rows[:wanted]

def _run_metadata(cmd: List[str]):
    """Chạy truy vấn yt-dlp; cookie browser bị khóa thì lui về nguồn công khai."""
    try:
        return downloader.run(cmd, quiet=True)
    except RuntimeError as exc:
        if (downloader._browser_cookie_failed(exc) and
                "--cookies-from-browser" in cmd):
            log("Không đọc được cookie trình duyệt; tìm lại trong nguồn video công khai.",
                "warn")
            return downloader.run(
                downloader._without_option_value(cmd, "--cookies-from-browser"),
                quiet=True)
        raise


def _entry_url(entry: Dict) -> str:
    url = str(entry.get("webpage_url") or entry.get("original_url") or
              entry.get("url") or "").strip()
    if url.startswith("http"):
        return url
    ident = str(entry.get("id") or "").strip()
    if ident:
        extractor = str(entry.get("extractor_key") or entry.get("extractor") or "").lower()
        if "youtube" in extractor:
            return "https://www.youtube.com/watch?v=" + ident
        if "douyin" in extractor:
            return "https://www.douyin.com/video/" + ident
        if "tiktok" in extractor:
            return "https://www.tiktok.com/video/" + ident
        if "ixigua" in extractor:
            return "https://www.ixigua.com/" + ident
        return "https://www.bilibili.com/video/" + ident
    return ""


def _normalise_entry(entry: Dict, index: int = 0) -> Dict:
    url = _entry_url(entry)
    extractor = str(entry.get("extractor_key") or entry.get("extractor") or "").lower()
    provider = detect_site(url)
    if provider == "other":
        if "youtube" in extractor:
            provider = "youtube"
        elif "douyin" in extractor:
            provider = "douyin"
        elif "tiktok" in extractor:
            provider = "tiktok"
        else:
            provider = "bilibili"
    return {
        "index": int(index or entry.get("playlist_index") or 0),
        "id": str(entry.get("id") or ""),
        "title": str(entry.get("title") or entry.get("fulltitle") or "").strip(),
        "url": url,
        "duration": float(entry.get("duration") or 0),
        "thumbnail": str(entry.get("thumbnail") or ""),
        "channel": str(entry.get("channel") or entry.get("uploader") or ""),
        "provider": provider,
    }


def _duration_seconds(value) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    parts = str(value or "").strip().split(":")
    try:
        total = 0.0
        for part in parts:
            total = total * 60 + float(part)
        return total
    except (TypeError, ValueError):
        return 0.0


def _search_bilibili_api(keyword: str, limit: int) -> List[Dict]:
    """Fallback chính chủ khi yt-dlp không nhận trang search.bilibili.com."""
    url = ("https://api.bilibili.com/x/web-interface/search/type?"
           "search_type=video&page=1&page_size=%d&keyword=%s" %
           (limit, quote_plus(keyword)))
    request = Request(url, headers={
        "User-Agent": "Mozilla/5.0 AutoDubVN/2.5",
        "Referer": "https://search.bilibili.com/",
        "Accept": "application/json",
    })
    with urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8", errors="replace"))
    items = ((payload.get("data") or {}).get("result") or []) if isinstance(payload, dict) else []
    rows = []
    for index, item in enumerate(items[:limit], 1):
        bvid = str(item.get("bvid") or item.get("id") or "").strip()
        if not bvid:
            continue
        title = re.sub(r"<[^>]+>", "", str(item.get("title") or "")).strip()
        thumb = str(item.get("pic") or "")
        if thumb.startswith("//"):
            thumb = "https:" + thumb
        rows.append({
            "index": index, "id": bvid, "title": title,
            "url": "https://www.bilibili.com/video/" + bvid,
            "duration": _duration_seconds(item.get("duration")),
            "thumbnail": thumb,
            "channel": str(item.get("author") or "Bilibili"),
            "provider": "bilibili",
        })
    return rows


def search_bilibili(keyword: str, limit: int = 10,
                    cookies_from_browser: Optional[str] = None,
                    cookies_file: Optional[str] = None) -> List[Dict]:
    """Tìm tối đa ``limit`` video trên trang tìm kiếm Bilibili."""
    keyword = str(keyword or "").strip()
    if not keyword:
        raise ValueError("Hãy nhập từ khóa tìm video Bilibili.")
    cookies_from_browser = downloader._normalise_cookie_browser(cookies_from_browser)
    limit = max(1, min(50, int(limit or 10)))
    cmd = [
        *downloader._ytdlp_cmd(), "--flat-playlist", "--dump-single-json",
        "--skip-download", "--playlist-end", str(limit), "--no-warnings",
        "--ignore-errors", "https://search.bilibili.com/all?keyword=" +
        quote_plus(keyword),
    ]
    if cookies_from_browser:
        cmd[cmd.index("--no-warnings"):cmd.index("--no-warnings")] = [
            "--cookies-from-browser", str(cookies_from_browser)]
    if cookies_file:
        cmd[cmd.index("--no-warnings"):cmd.index("--no-warnings")] = [
            "--cookies", str(cookies_file)]
    try:
        result = _run_metadata(cmd)
    except RuntimeError as exc:
        if "unsupported url" in str(exc).lower():
            return _search_bilibili_api(keyword, limit)
        raise
    raw = str(result.stdout or "").strip()
    if not raw:
        return []
    payloads: List[Dict] = []
    try:
        payload = json.loads(raw)
        payloads = list(payload.get("entries") or []) if isinstance(payload, dict) else []
    except json.JSONDecodeError:
        for line in raw.splitlines():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict):
                payloads.append(item)
    out = []
    seen = set()
    for i, item in enumerate(payloads[:limit], 1):
        row = _normalise_entry(item, i)
        if not row["url"] or row["url"] in seen:
            continue
        seen.add(row["url"])
        out.append(row)
    return out


def search_youtube(keyword: str, limit: int = 10,
                   cookies_from_browser: Optional[str] = None,
                   cookies_file: Optional[str] = None) -> List[Dict]:
    """Tìm video YouTube bằng ytsearch của yt-dlp, không cần API key."""
    keyword = str(keyword or "").strip()
    if not keyword:
        raise ValueError("Hãy nhập từ khóa tìm video YouTube.")
    cookies_from_browser = downloader._normalise_cookie_browser(cookies_from_browser)
    limit = max(1, min(50, int(limit or 10)))
    cmd = [*downloader._ytdlp_cmd(), "--flat-playlist", "--dump-single-json",
           "--skip-download", "--no-warnings", "--ignore-errors",
           *site_ytdlp_args("https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
           "ytsearch%d:%s" % (limit, keyword)]
    if cookies_from_browser:
        cmd[cmd.index("--no-warnings"):cmd.index("--no-warnings")] = [
            "--cookies-from-browser", str(cookies_from_browser)]
    if cookies_file:
        cmd[cmd.index("--no-warnings"):cmd.index("--no-warnings")] = [
            "--cookies", str(cookies_file)]
    result = _run_metadata(cmd)
    try:
        payload = json.loads(str(result.stdout or "").strip() or "{}")
    except json.JSONDecodeError:
        return []
    entries = list(payload.get("entries") or []) if isinstance(payload, dict) else []
    return [_normalise_entry(item, i) for i, item in enumerate(entries[:limit], 1)
            if isinstance(item, dict) and _entry_url(item)]


_WEB_VIDEO_SITES = {
    "douyin": {
        "site": "www.douyin.com/video",
        "pattern": re.compile(
            r"https?://(?:www\.)?douyin\.com/video/\d+", re.I),
        "label": "Douyin",
    },
    "tiktok": {
        "site": "www.tiktok.com",
        "pattern": re.compile(
            r"https?://(?:www\.)?tiktok\.com/@[^/\s]+/video/\d+", re.I),
        "label": "TikTok",
    },
    "kuaishou": {
        "site": "www.kuaishou.com",
        "pattern": re.compile(
            r"https?://(?:www\.)?kuaishou\.com/(?:short-video|f)/[\w.-]+", re.I),
        "label": "Kuaishou",
    },
    "ixigua": {
        "site": "www.ixigua.com",
        "pattern": re.compile(
            r"https?://(?:www\.)?ixigua\.com/(?:video/)?\d+", re.I),
        "label": "Ixigua",
    },
}


def _html_video_links(page: str, pattern: re.Pattern, provider: str,
                      limit: int) -> List[Dict]:
    rows, seen = [], set()
    hrefs = re.findall(r'href=["\']([^"\']+)["\']', page or "", flags=re.I)
    hrefs += re.findall(r'https?://[^\s<>"\']+', page or "", flags=re.I)
    for raw in hrefs:
        link = _unwrap_search_href(raw)
        match = pattern.search(link or "")
        if not match:
            continue
        url = match.group(0).rstrip(".,;)]}")
        if url in seen:
            continue
        seen.add(url)
        title = url.rsplit("/", 1)[-1]
        nearby = (page or "")
        title_m = re.search(
            r'href=["\'][^"\']*' + re.escape(url.split("://", 1)[-1][:40]) +
            r'[^"\']*["\'][^>]*>([\s\S]*?)</a>', nearby, flags=re.I)
        if title_m:
            cleaned = _clean_html_fragment(title_m.group(1)).strip()
            if len(cleaned) >= 4:
                title = cleaned
        rows.append({
            "index": len(rows) + 1, "id": url.rsplit("/", 1)[-1],
            "title": title, "url": url, "duration": 0.0, "thumbnail": "",
            "channel": "", "provider": provider,
        })
        if len(rows) >= limit:
            break
    return rows


def _search_web_videos(keyword: str, provider: str, limit: int) -> List[Dict]:
    meta = _WEB_VIDEO_SITES[provider]
    query = "site:%s %s" % (meta["site"], keyword)
    pages = []
    bing = ("https://www.bing.com/search?setlang=zh-hans&count=%d&q=%s" %
            (max(10, min(50, int(limit or 10) * 3)), quote_plus(query)))
    ddg = "https://html.duckduckgo.com/html/?q=" + quote_plus(query)
    last_error = ""
    for url in (bing, ddg):
        try:
            pages.append(_fetch_search_page(url))
        except Exception as exc:
            last_error = str(exc)
            continue
        rows = _html_video_links(pages[-1], meta["pattern"], provider, limit)
        if rows:
            return rows
    if last_error:
        log("Tìm %s tạm lỗi: %s" % (meta["label"], last_error[:180]), "warn")
    return []


def search_douyin(keyword: str, limit: int = 10,
                  cookies_from_browser: Optional[str] = None,
                  cookies_file: Optional[str] = None) -> List[Dict]:
    keyword = str(keyword or "").strip()
    if not keyword:
        raise ValueError("Hãy nhập từ khóa tìm video Douyin.")
    return _search_web_videos(keyword, "douyin", max(1, min(50, int(limit or 10))))


def search_tiktok(keyword: str, limit: int = 10,
                  cookies_from_browser: Optional[str] = None,
                  cookies_file: Optional[str] = None) -> List[Dict]:
    keyword = str(keyword or "").strip()
    if not keyword:
        raise ValueError("Hãy nhập từ khóa tìm video TikTok.")
    return _search_web_videos(keyword, "tiktok", max(1, min(50, int(limit or 10))))


def search_kuaishou(keyword: str, limit: int = 10,
                    cookies_from_browser: Optional[str] = None,
                    cookies_file: Optional[str] = None) -> List[Dict]:
    keyword = str(keyword or "").strip()
    if not keyword:
        raise ValueError("Hãy nhập từ khóa tìm video Kuaishou.")
    return _search_web_videos(keyword, "kuaishou", max(1, min(50, int(limit or 10))))


def search_ixigua(keyword: str, limit: int = 10,
                  cookies_from_browser: Optional[str] = None,
                  cookies_file: Optional[str] = None) -> List[Dict]:
    keyword = str(keyword or "").strip()
    if not keyword:
        raise ValueError("Hãy nhập từ khóa tìm video Ixigua.")
    return _search_web_videos(keyword, "ixigua", max(1, min(50, int(limit or 10))))


def search(keyword: str, limit: int = 10, provider: str = "bilibili",
           cookies_from_browser: Optional[str] = None,
           cookies_file: Optional[str] = None) -> List[Dict]:
    """Tìm một hoặc nhiều nguồn và gộp kết quả theo đúng giới hạn."""
    provider = normalise_search_provider(provider, default="bilibili")
    fns = {
        "youtube": search_youtube,
        "bilibili": search_bilibili,
        "douyin": search_douyin,
        "tiktok": search_tiktok,
        "kuaishou": search_kuaishou,
        "ixigua": search_ixigua,
    }
    fn = fns.get(provider)
    if fn is not None:
        return fn(keyword, limit, cookies_from_browser, cookies_file)
    rows = []
    wanted = max(1, int(limit or 10))
    for name in ("bilibili", "youtube", "douyin"):
        if len(rows) >= wanted:
            break
        try:
            rows += fns[name](
                keyword, wanted - len(rows), cookies_from_browser, cookies_file)
        except Exception as exc:
            log("%s tạm chặn tìm kiếm; thử nguồn khác: %s" % (name, exc), "warn")
            if not rows and name == "douyin":
                raise
    return rows[:wanted]
