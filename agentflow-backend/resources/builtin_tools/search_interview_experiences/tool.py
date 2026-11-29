"""检索目标岗位的真实面经线索。

数据源：
- 牛客：直接请求站内搜索页，解析讨论帖卡片（标题、摘要、链接）。
- 小红书：通过 360 搜索的站内结果拿公开笔记摘要与真实链接（不登录、不抓取私域）。

只返回搜索页公开展示的信息，不伪装成原文全文；调用方必须把 `snippet`
当作“搜索摘要”，把 `url` 当作可核验的原始入口。
"""
from __future__ import annotations

import html
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

NOWCODER_SEARCH = "https://www.nowcoder.com/search"
SO_SEARCH = "https://www.so.com/s"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)
HTTP_TIMEOUT = 20
MAX_RESULTS = 10

_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")
_NOWCODER_CARD_RE = re.compile(
    r'<a href="(/discuss/\d+)\?sourceSSR=search"[^>]*class="tw-cursor-pointer po"[^>]*>'
    r"(.*?)</a>.*?<div class=\"placeholder-text\"[^>]*>(.*?)</div>",
    re.S,
)
_NOWCODER_FALLBACK_RE = re.compile(
    r'<a href="(/discuss/\d+)[^"]*"[^>]*>(.*?)</a>.*?<p[^>]*>(.*?)</p>', re.S
)
_SO_CARD_RE = re.compile(
    r'<li[^>]*class="[^"]*res-list[^"]*"[^>]*>.*?</li>', re.S
)
_SO_TITLE_RE = re.compile(r"<h3[^>]*>(.*?)</h3>", re.S)
_SO_URL_RE = re.compile(r'data-mdurl="([^"]+)"')
_SO_HREF_RE = re.compile(r'<a[^>]*href="([^"]+)"')
_SO_SNIPPET_RE = re.compile(r"<span data-result-summary>(.*?)</span>", re.S)


class SearchError(RuntimeError):
    def __init__(self, message: str, code: str = "INTERVIEW_SEARCH_FAILED") -> None:
        super().__init__(message)
        self.code = code


def _text(raw: str) -> str:
    value = html.unescape(html.unescape(raw or ""))
    value = value.replace("\xa0", " ")
    value = _TAG_RE.sub(" ", value)
    return _SPACE_RE.sub(" ", value).strip()


def _clip(value: str, limit: int) -> str:
    value = value.strip()
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def _fetch(url: str) -> str:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Accept": "text/html,application/xhtml+xml",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            raw = response.read()
            charset = response.headers.get_content_charset() or "utf-8"
            return raw.decode(charset, errors="replace")
    except urllib.error.HTTPError as exc:
        raise SearchError(f"搜索源返回 HTTP {exc.code}", "INTERVIEW_SOURCE_HTTP") from exc
    except urllib.error.URLError as exc:
        raise SearchError(f"无法连接搜索源: {exc.reason}", "INTERVIEW_SOURCE_NETWORK") from exc
    except TimeoutError as exc:
        raise SearchError("搜索源请求超时", "INTERVIEW_SOURCE_TIMEOUT") from exc


def _clean_query_part(value: Any) -> str:
    text = str(value or "").strip()
    text = re.sub(r"\s+", " ", text)
    return text[:80]


def _nowcoder(query: str, limit: int, role: str) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({"type": "post", "query": query})
    page = _fetch(f"{NOWCODER_SEARCH}?{params}")
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for match in _NOWCODER_CARD_RE.finditer(page):
        path, raw_title, raw_snippet = match.groups()
        url = urllib.parse.urljoin("https://www.nowcoder.com", path)
        if url in seen:
            continue
        seen.add(url)
        title = _text(raw_title)
        snippet = _text(raw_snippet)
        if (
            not title
            or not _title_is_useful(role, title)
            or not _is_relevant(role, title, snippet)
            or _title_conflicts(role, title)
        ):
            continue
        items.append(
            {
                "platform": "nowcoder",
                "platformLabel": "牛客",
                "title": _clip(title, 120),
                "url": url,
                "snippet": _clip(snippet, 900),
                "evidenceLevel": "search_card",
                "query": query,
            }
        )
        if len(items) >= limit:
            return items

    if items:
        return items

    # 页面结构变化时的降级解析：只取标题和邻近年份/摘要文本，不编造内容。
    for match in _NOWCODER_FALLBACK_RE.finditer(page):
        path, raw_title, raw_snippet = match.groups()
        url = urllib.parse.urljoin("https://www.nowcoder.com", path)
        if url in seen:
            continue
        seen.add(url)
        title = _text(raw_title)
        snippet = _text(raw_snippet)
        if (
            not title
            or len(title) < 4
            or not _title_is_useful(role, title)
            or not _is_relevant(role, title, snippet)
            or _title_conflicts(role, title)
        ):
            continue
        items.append(
            {
                "platform": "nowcoder",
                "platformLabel": "牛客",
                "title": _clip(title, 120),
                "url": url,
                "snippet": _clip(snippet, 500),
                "evidenceLevel": "search_card_fallback",
                "query": query,
            }
        )
        if len(items) >= limit:
            break
    return items


def _xiaohongshu(query: str, limit: int, role: str) -> list[dict[str, Any]]:
    queries = [query]
    generic = f"{role} 面经"
    if generic not in queries:
        queries.append(generic)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for candidate in queries:
        params = urllib.parse.urlencode({"q": f"site:xiaohongshu.com {candidate}"})
        page = _fetch(f"{SO_SEARCH}?{params}")
        for card in _SO_CARD_RE.finditer(page):
            block = card.group(0)
            title_match = _SO_TITLE_RE.search(block)
            if not title_match:
                continue
            title = _text(title_match.group(1))
            url_match = _SO_URL_RE.search(block)
            href_match = _SO_HREF_RE.search(block)
            url = (url_match.group(1) if url_match else href_match.group(1) if href_match else "").strip()
            if not url.startswith("http"):
                continue
            if "xiaohongshu.com" not in urllib.parse.urlparse(url).netloc:
                continue
            if url in seen:
                continue
            snippet_match = _SO_SNIPPET_RE.search(block)
            snippet = _text(snippet_match.group(1)) if snippet_match else ""
            if not title or not _is_relevant(role, title, snippet):
                continue
            seen.add(url)
            items.append(
                {
                    "platform": "xiaohongshu",
                    "platformLabel": "小红书",
                    "title": _clip(title, 120),
                    "url": url,
                    "snippet": _clip(snippet, 500),
                    "evidenceLevel": "search_snippet",
                    "query": candidate,
                }
            )
            if len(items) >= limit:
                return items
    return items


_INTERVIEW_TERMS = ("面经", "面试", "求职", "offer", "校招", "社招", "八股", "复盘", "笔试", "一面", "二面", "三面")
_OTHER_ROLE_TERMS = ("后端", "算法", "商家运营", "产品经理", "数据分析", "客户端", "测试开发", "运维", "安全工程师", "设计师")


def _role_tokens(role: str) -> list[str]:
    cleaned = re.sub(r"(开发|工程师|岗位|方向)", " ", role.lower())
    tokens = [item for item in re.split(r"[\s/、,，]+", cleaned) if len(item) >= 2]
    return tokens[:4]


def _is_relevant(role: str, title: str, snippet: str) -> bool:
    merged = f"{title} {snippet}".lower()
    if not any(term in merged for term in _INTERVIEW_TERMS):
        return False
    tokens = _role_tokens(role)
    return not tokens or any(token in merged for token in tokens)


def _title_conflicts(role: str, title: str) -> bool:
    lowered = title.lower()
    tokens = _role_tokens(role)
    if any(token in lowered for token in tokens):
        return False
    return any(term in lowered for term in _OTHER_ROLE_TERMS)


def _title_is_useful(role: str, title: str) -> bool:
    lowered = title.lower()
    if any(term in lowered for term in _INTERVIEW_TERMS):
        return True
    return any(token in lowered for token in _role_tokens(role))


def _query_terms(role: str, company: str, technologies: list[str]) -> list[str]:
    tech = " ".join(technologies[:4])
    core = " ".join(part for part in (company, role, tech) if part)
    queries = [f"{core} 面经".strip()]
    if company:
        queries.append(f"{company} {role} 面试".strip())
    else:
        queries.append(f"{role} 面试 项目".strip())
    return list(dict.fromkeys(query for query in queries if query))


def run(args: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    role = _clean_query_part(args.get("role"))
    if not role:
        raise SearchError("role 不能为空：请先识别目标岗位或技术方向", "INTERVIEW_ARGS_INVALID")
    company = _clean_query_part(args.get("company"))
    technologies = [
        _clean_query_part(item)
        for item in (args.get("technologies") or [])
        if _clean_query_part(item)
    ][:6]
    try:
        limit = int(args.get("limit") or 6)
    except (TypeError, ValueError):
        limit = 6
    limit = max(2, min(limit, MAX_RESULTS))
    platforms = [
        str(item).strip().lower()
        for item in (args.get("platforms") or ["nowcoder", "xiaohongshu"])
    ]
    platforms = [item for item in dict.fromkeys(platforms) if item in {"nowcoder", "xiaohongshu"}]
    if not platforms:
        platforms = ["nowcoder", "xiaohongshu"]

    queries = _query_terms(role, company, technologies)
    results: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    notes: list[str] = []
    for query in queries:
        for platform in platforms:
            if any(item["platform"] == platform for item in results):
                continue
            try:
                if platform == "nowcoder":
                    batch = _nowcoder(query, limit, role)
                else:
                    batch = _xiaohongshu(query, min(limit, 5), role)
            except SearchError as exc:
                notes.append(f"{platform} 检索失败：{exc}")
                continue
            if batch:
                for item in batch:
                    if item["url"] in seen_urls:
                        continue
                    seen_urls.add(item["url"])
                    results.append(item)
                notes.append(f"{platform} 使用查询：{query}")
            else:
                notes.append(f"{platform} 查询「{query}」没有拿到公开结果")
        if len([item for item in results if item["platform"] == "nowcoder"]) >= 2 and len(
            [item for item in results if item["platform"] == "xiaohongshu"]
        ) >= 2:
            break

    if not results:
        raise SearchError(
            "牛客 / 小红书都没有返回公开面经结果。请换更具体的目标岗位、公司或技术关键词后重试。",
            "INTERVIEW_RESULTS_EMPTY",
        )

    # 平台内按查询顺序保留，最多 limit 条；不假装搜索结果就是完整面经原文。
    final: list[dict[str, Any]] = []
    for platform in platforms:
        group = [item for item in results if item["platform"] == platform][:limit]
        final.extend(group)
    return {
        "ok": True,
        "role": role,
        "company": company,
        "technologies": technologies,
        "queries": queries,
        "resultCount": len(final),
        "results": final,
        "notes": notes,
        "retrievedAt": time.strftime("%Y-%m-%dT%H:%M:%S+08:00", time.localtime()),
        "usageNote": (
            "snippet 只是搜索页摘要，不是面经原文全文；写报告时必须保留 url 供用户核验，"
            "不得把摘要里没有的面试题、公司流程或结论编造成事实。"
        ),
    }
