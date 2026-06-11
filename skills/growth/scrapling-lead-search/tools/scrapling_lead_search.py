#!/usr/bin/env python3
import argparse
import html
import json
import os
import re
import subprocess
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus

HOME = Path.home()
OPENCLAW_CONFIG = HOME / ".openclaw" / "openclaw.json"
BRAVE_USAGE_FILE = HOME / ".openclaw" / "shared" / "leads" / "brave_api_usage.json"
BRAVE_API_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
BRAVE_WEB_ENDPOINT = "https://search.brave.com/search?q={query}"
JINA_DDG_LITE_ENDPOINT = "https://r.jina.ai/http://lite.duckduckgo.com/lite/?q={query}"
JINA_DDG_HTML_ENDPOINT = "https://r.jina.ai/http://html.duckduckgo.com/html/?q={query}"
GOOGLE_NEWS_RSS_ENDPOINT = "https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en"
BING_NEWS_RSS_ENDPOINT = "https://www.bing.com/news/search?q={query}&format=rss&setlang=en-us&mkt=en-US"
PYTHON_BIN = "/Library/Developer/CommandLineTools/usr/bin/python3"
HTTP_PROXY = os.environ.get("WORKFLOW_HTTP_PROXY", "").strip() or os.environ.get("HTTPS_PROXY", "").strip() or os.environ.get("ALL_PROXY", "").strip()
if not HTTP_PROXY and OPENCLAW_CONFIG.exists():
    HTTP_PROXY = "socks5h://127.0.0.1:7890"

BRAVE_MONTHLY_LIMIT = max(0, int(os.environ.get("WORKFLOW_BRAVE_MONTHLY_LIMIT", "1000")))
BRAVE_MONTHLY_RESERVE = max(0, int(os.environ.get("WORKFLOW_BRAVE_MONTHLY_RESERVE", "120")))
SEARCH_TOTAL_TIMEOUT_SECONDS = max(8.0, float(os.environ.get("WORKFLOW_SEARCH_TOTAL_TIMEOUT_SECONDS", "34")))
ALLOW_SCRAPLING_BROWSER_FETCH = (
    os.environ.get("WORKFLOW_SEARCH_ALLOW_SCRAPLING_FETCH", "").strip().lower()
    in {"1", "true", "yes", "on"}
)

SKIP_DOMAINS = {
    "google.com",
    "bing.com",
    "duckduckgo.com",
    "search.brave.com",
    "facebook.com",
    "instagram.com",
    "youtube.com",
    "zhihu.com",
    "wikipedia.org",
}
INTENT_RE = re.compile(r"\b(pet|pets|dog|dogs|cat|cats|distributor|wholesale|wholesaler|importer|dealer|b2b)\b", re.I)


def clean_text(value):
    return " ".join(str(value or "").split()).strip()


def remaining_timeout(deadline_at, cap, floor=3):
    remaining = deadline_at - time.monotonic() - 0.5
    if remaining <= 0:
        raise TimeoutError("search_budget_exhausted")
    return max(1, int(min(float(cap), max(float(floor), remaining))))


def ensure_search_budget(deadline_at, min_seconds=2):
    if (deadline_at - time.monotonic()) < min_seconds:
        raise TimeoutError("search_budget_exhausted")


def normalize_domain(url):
    if not url or "://" not in url:
        return ""
    host = url.split("://", 1)[1].split("/", 1)[0].lower().strip()
    if host.startswith("www."):
        host = host[4:]
    return host


def blocked_domain(domain):
    if not domain:
        return True
    if domain == "news.google.com":
        return False
    if domain in SKIP_DOMAINS:
        return True
    if any(domain.endswith("." + bad) for bad in SKIP_DOMAINS):
        return True
    return False


def looks_like_brave_captcha(html):
    lowered = (html or "").lower()
    if not lowered:
        return False
    markers = (
        "pow captcha - brave search",
        "schedule a captcha",
        "your request has been flagged as being suspicious",
        "challengeSet".lower(),
        "this page needs javascript to function",
    )
    return any(marker in lowered for marker in markers)


def domain_matches(domain, allowed_domains):
    if not allowed_domains:
        return True
    normalized = domain.lower().strip()
    for allowed in allowed_domains:
        candidate = clean_text(allowed).lower()
        if not candidate:
            continue
        if normalized == candidate or normalized.endswith("." + candidate):
            return True
    return False


def monthly_key_utc():
    return datetime.utcnow().strftime("%Y-%m")


def read_brave_usage():
    if not BRAVE_USAGE_FILE.exists():
        return {}
    try:
        payload = json.loads(BRAVE_USAGE_FILE.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def write_brave_usage(payload):
    BRAVE_USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
    BRAVE_USAGE_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def read_secret_file(path_value):
    path_text = clean_text(path_value)
    if not path_text:
        return ""
    path = Path(path_text).expanduser()
    try:
        if path.is_symlink() or not path.is_file():
            return ""
        return path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return ""


def resolve_secret_input(cfg, value):
    if isinstance(value, str):
        return clean_text(value)
    if not isinstance(value, dict):
        return ""
    source = clean_text(value.get("source", "")).lower()
    provider_name = clean_text(value.get("provider", ""))
    secret_id = clean_text(value.get("id", ""))
    if not source or not secret_id:
        return ""
    if source == "env":
        return clean_text(os.environ.get(secret_id, ""))
    if source != "file" or not provider_name:
        return ""
    providers = (((cfg.get("secrets") or {}).get("providers")) or {})
    provider = providers.get(provider_name) if isinstance(providers, dict) else None
    if not isinstance(provider, dict):
        return ""
    if clean_text(provider.get("source", "")).lower() != "file":
        return ""
    raw = read_secret_file(provider.get("path", ""))
    if not raw:
        return ""
    if clean_text(provider.get("mode", "singleValue")) == "singleValue":
        return raw
    try:
        parsed = json.loads(raw)
    except Exception:
        return ""
    if isinstance(parsed, dict):
        resolved = parsed.get(secret_id)
        if resolved is not None:
            return clean_text(resolved)
    return ""


def brave_api_calls_used_month():
    payload = read_brave_usage()
    month = monthly_key_utc()
    return int(((payload.get("months") or {}).get(month) or 0))


def brave_api_calls_remaining():
    used = brave_api_calls_used_month()
    usable_budget = max(BRAVE_MONTHLY_LIMIT - BRAVE_MONTHLY_RESERVE, 0)
    return max(usable_budget - used, 0)


def consume_brave_api_call():
    payload = read_brave_usage()
    month = monthly_key_utc()
    months = payload.get("months") if isinstance(payload.get("months"), dict) else {}
    months[month] = int(months.get(month) or 0) + 1
    payload["months"] = months
    payload["updated_at"] = datetime.utcnow().isoformat() + "Z"
    write_brave_usage(payload)


def load_brave_api_key():
    key = clean_text(os.environ.get("BRAVE_API_KEY", ""))
    if key:
        return key
    if not OPENCLAW_CONFIG.exists():
        return ""
    try:
        cfg = json.loads(OPENCLAW_CONFIG.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return ""
    return clean_text(
        resolve_secret_input(
            cfg,
            ((((cfg.get("plugins") or {}).get("entries") or {}).get("brave") or {})
            .get("config", {})
            .get("webSearch", {})
            .get("apiKey", "")),
        )
    )


def run_scrapling_fetch(url, timeout_seconds=20):
    code = r'''
import json
import sys
from scrapling.fetchers import Fetcher
url = sys.argv[1]
timeout_ms = int(float(sys.argv[2]) * 1000)
page = Fetcher.get(url, timeout=timeout_ms)
html = getattr(page, "html_content", "") or ""
print(html)
'''
    proc = subprocess.run(
        [PYTHON_BIN, "-c", code, url, str(timeout_seconds)],
        text=True,
        capture_output=True,
        timeout=timeout_seconds + 8,
    )
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()
        raise RuntimeError(tail[-1] if tail else f"scrapling_rc_{proc.returncode}")
    return proc.stdout or ""


def run_curl_fetch(url, timeout_seconds=20):
    timeout_seconds = max(1, int(timeout_seconds))
    connect_timeout = min(8, max(1, timeout_seconds))
    cmd = [
        "curl",
        "-ksS",
        "-L",
        "--http1.1",
        "--ipv4",
        "--max-time",
        str(timeout_seconds),
        "--connect-timeout",
        str(connect_timeout),
        "--compressed",
        "-A",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0 Safari/537.36",
    ]
    if HTTP_PROXY:
        cmd.extend(["--proxy", HTTP_PROXY])
    cmd.append(url)
    proc = subprocess.run(cmd, text=True, capture_output=True)
    if proc.returncode != 0:
        tail = (proc.stderr or "").strip().splitlines()
        raise RuntimeError(tail[-1] if tail else f"curl_rc_{proc.returncode}")
    return proc.stdout or ""


def parse_links_from_html(html, max_results=12, skip_intent_filter=False, allowed_domains=None):
    out = []
    seen = set()
    pattern = re.compile(r'(?is)<a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>')
    for href, raw_title in pattern.findall(html or ""):
        url = clean_text(href)
        title = clean_text(re.sub(r"(?s)<[^>]+>", " ", raw_title))
        if not url.startswith("http"):
            continue
        domain = normalize_domain(url)
        if blocked_domain(domain):
            continue
        if not domain_matches(domain, allowed_domains):
            continue
        if not skip_intent_filter and not INTENT_RE.search(f"{title} {url}"):
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append({"url": url, "title": title or domain, "snippet": ""})
        if len(out) >= max_results:
            break
    return out


def strip_html(value):
    raw = value or ""
    raw = re.sub(r"(?is)<[^>]+>", " ", raw)
    return clean_text(html.unescape(raw))


def normalize_google_news_link(link):
    url = clean_text(link)
    if not url:
        return ""
    parsed = urllib.parse.urlparse(url)
    params = urllib.parse.parse_qs(parsed.query or "")
    candidate = clean_text((params.get("url") or [""])[0])
    if candidate.startswith("http://") or candidate.startswith("https://"):
        return candidate
    return url


def normalize_bing_news_link(link):
    url = clean_text(link)
    if not url:
        return ""
    parsed = urllib.parse.urlparse(url)
    params = urllib.parse.parse_qs(parsed.query or "")
    candidate = clean_text((params.get("url") or [""])[0])
    if candidate.startswith("http://") or candidate.startswith("https://"):
        return urllib.parse.unquote(candidate)
    return url


def decode_duckduckgo_redirect(url):
    parsed = urllib.parse.urlparse(url)
    if "duckduckgo.com" not in (parsed.netloc or ""):
        return url
    params = urllib.parse.parse_qs(parsed.query or "")
    candidate = clean_text((params.get("uddg") or [""])[0])
    if candidate.startswith("http://") or candidate.startswith("https://"):
        return urllib.parse.unquote(candidate)
    return url


def parse_jina_duckduckgo_markdown(markdown_text, max_results=12, skip_intent_filter=False, allowed_domains=None):
    out = []
    seen = set()
    lines = (markdown_text or "").splitlines()
    i = 0
    item_re = re.compile(r"^\s*(\d+)\.\[(.*?)\]\((https?://[^)]+)\)\s*$")
    while i < len(lines):
        line = lines[i].strip()
        m = item_re.match(line)
        if not m:
            i += 1
            continue
        title = clean_text(m.group(2))
        raw_url = clean_text(m.group(3))
        url = decode_duckduckgo_redirect(raw_url)
        snippet = clean_text(lines[i + 1] if i + 1 < len(lines) else "")
        domain = normalize_domain(url)
        if not url.startswith("http"):
            i += 1
            continue
        if blocked_domain(domain):
            i += 1
            continue
        if not domain_matches(domain, allowed_domains):
            i += 1
            continue
        if not skip_intent_filter and not INTENT_RE.search(f"{title} {snippet} {url}"):
            i += 1
            continue
        if url in seen:
            i += 1
            continue
        seen.add(url)
        out.append({"url": url, "title": title or domain, "snippet": snippet})
        if len(out) >= max_results:
            break
        i += 1
    return out


def search_google_news_rss(query, max_results=12, skip_intent_filter=False, allowed_domains=None, timeout_seconds=8):
    url = GOOGLE_NEWS_RSS_ENDPOINT.format(query=quote_plus(query))
    xml_text = run_curl_fetch(url, timeout_seconds=timeout_seconds)
    root = ET.fromstring(xml_text)
    out = []
    seen = set()
    for item in root.findall("./channel/item"):
        link = normalize_google_news_link(item.findtext("link", default=""))
        title = clean_text(item.findtext("title", default=""))
        snippet = strip_html(item.findtext("description", default=""))
        source_el = item.find("source")
        source = clean_text(source_el.text if source_el is not None else "")
        if source and source.lower() not in title.lower():
            title = f"{title} - {source}"
        if not link.startswith("http"):
            continue
        domain = normalize_domain(link)
        if blocked_domain(domain):
            continue
        if not domain_matches(domain, allowed_domains):
            continue
        if not skip_intent_filter and not INTENT_RE.search(f"{title} {snippet} {link}"):
            continue
        if link in seen:
            continue
        seen.add(link)
        out.append({"url": link, "title": title or domain, "snippet": snippet})
        if len(out) >= max_results:
            break
    if not out:
        raise RuntimeError("google_news_rss_no_results")
    return out


def search_bing_news_rss(query, max_results=12, skip_intent_filter=False, allowed_domains=None, timeout_seconds=8):
    url = BING_NEWS_RSS_ENDPOINT.format(query=quote_plus(query))
    xml_text = run_curl_fetch(url, timeout_seconds=timeout_seconds)
    root = ET.fromstring(xml_text)
    out = []
    seen = set()
    for item in root.findall("./channel/item"):
        link = normalize_bing_news_link(item.findtext("link", default=""))
        title = clean_text(item.findtext("title", default=""))
        snippet = strip_html(item.findtext("description", default=""))
        source = clean_text(item.findtext("{https://www.bing.com/news/search?q=OpenAI+latest+product+updates&format=rss}Source", default=""))
        if source and source.lower() not in title.lower():
            title = f"{title} - {source}"
        if not link.startswith("http"):
            continue
        domain = normalize_domain(link)
        if blocked_domain(domain):
            continue
        if not domain_matches(domain, allowed_domains):
            continue
        if not skip_intent_filter and not INTENT_RE.search(f"{title} {snippet} {link}"):
            continue
        if link in seen:
            continue
        seen.add(link)
        out.append({"url": link, "title": title or domain, "snippet": snippet})
        if len(out) >= max_results:
            break
    if not out:
        raise RuntimeError("bing_news_rss_no_results")
    return out


def search_jina_duckduckgo(query, max_results=12, skip_intent_filter=False, allowed_domains=None, timeout_seconds=8, deadline_at=None):
    primary_url = JINA_DDG_LITE_ENDPOINT.format(query=quote_plus(query))
    markdown = run_curl_fetch(primary_url, timeout_seconds=timeout_seconds)
    results = parse_jina_duckduckgo_markdown(
        markdown,
        max_results=max_results,
        skip_intent_filter=skip_intent_filter,
        allowed_domains=allowed_domains,
    )
    if results:
        return results
    if deadline_at is not None:
        timeout_seconds = remaining_timeout(deadline_at, timeout_seconds)
    secondary_url = JINA_DDG_HTML_ENDPOINT.format(query=quote_plus(query))
    markdown = run_curl_fetch(secondary_url, timeout_seconds=timeout_seconds)
    results = parse_jina_duckduckgo_markdown(
        markdown,
        max_results=max_results,
        skip_intent_filter=skip_intent_filter,
        allowed_domains=allowed_domains,
    )
    if not results:
        raise RuntimeError("jina_duckduckgo_no_results")
    return results


def search_brave_web(query, max_results=12, skip_intent_filter=False, allowed_domains=None, timeout_seconds=7):
    url = BRAVE_WEB_ENDPOINT.format(query=quote_plus(query))
    try:
        html = run_curl_fetch(url, timeout_seconds=timeout_seconds)
    except Exception:
        if not ALLOW_SCRAPLING_BROWSER_FETCH:
            raise
        html = run_scrapling_fetch(url, timeout_seconds=timeout_seconds)
    if looks_like_brave_captcha(html):
        raise RuntimeError("brave_web_captcha")
    results = parse_links_from_html(
        html,
        max_results=max_results,
        skip_intent_filter=skip_intent_filter,
        allowed_domains=allowed_domains,
    )
    if not results:
        raise RuntimeError("brave_web_no_parseable_results")
    return results


def search_brave_api(query, max_results=12, timeout_seconds=10):
    timeout_seconds = max(1, int(timeout_seconds))
    connect_timeout = min(8, max(1, timeout_seconds))
    if brave_api_calls_remaining() <= 0:
        raise RuntimeError("brave_api_quota_exhausted_or_reserved")
    key = load_brave_api_key()
    if not key:
        raise RuntimeError("brave_api_key_missing")
    consume_brave_api_call()
    url = f"{BRAVE_API_ENDPOINT}?q={quote_plus(query)}&count={max_results}&country=US&search_lang=en"
    cmd = [
        "curl",
        "-ksS",
        "-L",
        "--http1.1",
        "--ipv4",
        "--max-time",
        str(timeout_seconds),
        "--connect-timeout",
        str(connect_timeout),
        "--compressed",
        "-H",
        "Accept: application/json",
        "-H",
        f"X-Subscription-Token: {key}",
    ]
    if HTTP_PROXY:
        cmd.extend(["--proxy", HTTP_PROXY])
    cmd.append(url)
    proc = subprocess.run(cmd, text=True, capture_output=True)
    if proc.returncode != 0:
        err = (proc.stderr or "").strip().splitlines()
        raise RuntimeError(err[-1] if err else f"brave_api_rc_{proc.returncode}")
    payload = json.loads(proc.stdout or "{}")
    items = ((payload.get("web") or {}).get("results") or [])
    out = []
    seen = set()
    for item in items if isinstance(items, list) else []:
        url = clean_text(item.get("url", ""))
        if not url.startswith("http"):
            continue
        domain = normalize_domain(url)
        if blocked_domain(domain):
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append(
            {
                "url": url,
                "title": clean_text(item.get("title", "")) or domain,
                "snippet": clean_text(item.get("description", "")),
            }
        )
        if len(out) >= max_results:
            break
    if not out:
        raise RuntimeError("brave_api_no_parseable_results")
    return out


def main():
    parser = argparse.ArgumentParser(description="Scrapling-based lead search with non-Brave-first fallback chain")
    parser.add_argument("--query", required=True)
    parser.add_argument("--max-results", type=int, default=12)
    parser.add_argument("--no-api-fallback", action="store_true")
    parser.add_argument("--skip-intent-filter", action="store_true")
    parser.add_argument("--allow-domain", action="append", default=[])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    payload = {"ok": False, "engine": "init", "results": []}
    fallback_errors = {}
    max_results = max(1, args.max_results)
    deadline_at = time.monotonic() + SEARCH_TOTAL_TIMEOUT_SECONDS

    # 1) Prefer non-Brave path first.
    try:
        ensure_search_budget(deadline_at)
        results = search_jina_duckduckgo(
            args.query,
            max_results=max_results,
            skip_intent_filter=bool(args.skip_intent_filter),
            allowed_domains=args.allow_domain,
            timeout_seconds=remaining_timeout(deadline_at, 7),
            deadline_at=deadline_at,
        )
        payload = {
            "ok": True,
            "engine": "jina_ddg_lite",
            "results": results,
            "brave_api_remaining": brave_api_calls_remaining(),
        }
    except Exception as ddg_err:
        fallback_errors["jina_ddg_lite"] = str(ddg_err)

    # 2) Fallback to Brave HTML only if non-Brave path fails.
    if not payload.get("ok"):
        try:
            ensure_search_budget(deadline_at)
            results = search_brave_web(
                args.query,
                max_results=max_results,
                skip_intent_filter=bool(args.skip_intent_filter),
                allowed_domains=args.allow_domain,
                timeout_seconds=remaining_timeout(deadline_at, 6),
            )
            payload = {
                "ok": True,
                "engine": "brave_web",
                "results": results,
                "warning": "; ".join(f"{k}={v}" for k, v in fallback_errors.items()),
                "brave_api_remaining": brave_api_calls_remaining(),
            }
        except Exception as brave_err:
            fallback_errors["brave_web"] = str(brave_err)

    # 3) RSS fallbacks.
    if not payload.get("ok"):
        try:
            ensure_search_budget(deadline_at)
            results = search_bing_news_rss(
                args.query,
                max_results=max_results,
                skip_intent_filter=bool(args.skip_intent_filter),
                allowed_domains=args.allow_domain,
                timeout_seconds=remaining_timeout(deadline_at, 6),
            )
            payload = {
                "ok": True,
                "engine": "bing_news_rss",
                "results": results,
                "warning": "; ".join(f"{k}={v}" for k, v in fallback_errors.items()),
                "brave_api_remaining": brave_api_calls_remaining(),
            }
        except Exception as bing_err:
            fallback_errors["bing_news_rss"] = str(bing_err)

    if not payload.get("ok"):
        try:
            ensure_search_budget(deadline_at)
            results = search_google_news_rss(
                args.query,
                max_results=max_results,
                skip_intent_filter=bool(args.skip_intent_filter),
                allowed_domains=args.allow_domain,
                timeout_seconds=remaining_timeout(deadline_at, 6),
            )
            payload = {
                "ok": True,
                "engine": "google_news_rss",
                "results": results,
                "warning": "; ".join(f"{k}={v}" for k, v in fallback_errors.items()),
                "brave_api_remaining": brave_api_calls_remaining(),
            }
        except Exception as google_err:
            fallback_errors["google_news_rss"] = str(google_err)

    # 4) Optional Brave API last.
    if not payload.get("ok"):
        if args.no_api_fallback:
            payload = {
                "ok": False,
                "engine": "fallback_chain",
                "results": [],
                "error": "; ".join(f"{k}={v}" for k, v in fallback_errors.items()),
                "brave_api_remaining": brave_api_calls_remaining(),
            }
        else:
            try:
                ensure_search_budget(deadline_at)
                results = search_brave_api(
                    args.query,
                    max_results=max_results,
                    timeout_seconds=remaining_timeout(deadline_at, 8),
                )
                payload = {
                    "ok": True,
                    "engine": "brave_api",
                    "results": results,
                    "warning": "; ".join(f"{k}={v}" for k, v in fallback_errors.items()),
                    "brave_api_remaining": brave_api_calls_remaining(),
                }
            except Exception as api_err:
                fallback_errors["brave_api"] = str(api_err)
                payload = {
                    "ok": False,
                    "engine": "fallback_chain",
                    "results": [],
                    "error": "; ".join(f"{k}={v}" for k, v in fallback_errors.items()),
                    "brave_api_remaining": brave_api_calls_remaining(),
                }

    text = json.dumps(payload, ensure_ascii=False)
    if args.json:
        print(text)
    else:
        print(text)


if __name__ == "__main__":
    main()
