#!/usr/bin/env python3
import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import math
import os
from pathlib import Path
import statistics
import time
from typing import Dict, List, Optional
from urllib.parse import urlencode

import requests

SKILL_VERSION = "0.1.1"
YQ = "https://query1.finance.yahoo.com/v7/finance/quote"
YH_CHART = "https://query1.finance.yahoo.com/v8/finance/chart"
YH_SUMMARY = "https://query2.finance.yahoo.com/v10/finance/quoteSummary"
SEC_COMPANY_FACTS = "https://data.sec.gov/api/xbrl/companyfacts"
SEC_TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers.json"
OPENCLAW_DIR = Path.home() / ".openclaw"
YAHOO_CACHE_DIR = OPENCLAW_DIR / "cache" / "yahoo-finance"
YAHOO_STATE_PATH = OPENCLAW_DIR / "shared" / "us-stock-analysis" / "yahoo_state.json"
SEC_CACHE_DIR = OPENCLAW_DIR / "cache" / "sec-companyfacts"
YAHOO_CACHE_TTL_SECONDS = int(os.getenv("US_STOCK_YAHOO_CACHE_TTL_SECONDS", "21600"))
YAHOO_STALE_TTL_SECONDS = int(os.getenv("US_STOCK_YAHOO_STALE_TTL_SECONDS", "259200"))
YAHOO_COOLDOWN_SECONDS = int(os.getenv("US_STOCK_YAHOO_COOLDOWN_SECONDS", "3600"))
YAHOO_MIN_INTERVAL_SECONDS = float(os.getenv("US_STOCK_YAHOO_MIN_INTERVAL_SECONDS", "2.5"))
YAHOO_ENABLE_QUOTE = os.getenv("US_STOCK_YAHOO_ENABLE_QUOTE", "0") == "1"
YAHOO_ENABLE_SUMMARY = os.getenv("US_STOCK_YAHOO_ENABLE_SUMMARY", "0") == "1"
STOOQ_ENABLE = os.getenv("US_STOCK_ENABLE_STOOQ", "0") == "1"
SEC_ENABLE = os.getenv("US_STOCK_ENABLE_SEC_FUNDAMENTALS", "1") == "1"
SEC_CACHE_TTL_SECONDS = int(os.getenv("US_STOCK_SEC_CACHE_TTL_SECONDS", "86400"))
SEC_STALE_TTL_SECONDS = int(os.getenv("US_STOCK_SEC_STALE_TTL_SECONDS", "2592000"))
SEC_MAP_TTL_SECONDS = int(os.getenv("US_STOCK_SEC_MAP_TTL_SECONDS", "604800"))
SEC_MIN_INTERVAL_SECONDS = float(os.getenv("US_STOCK_SEC_MIN_INTERVAL_SECONDS", "0.35"))
SEC_USER_AGENT = os.getenv("SEC_USER_AGENT") or os.getenv("US_STOCK_SEC_USER_AGENT") or "OpenClawStockAnalysis/0.1 contact@example.com"
SEC_STATIC_CIKS = {
    "AAPL": 320193,
    "MSFT": 789019,
    "NVDA": 1045810,
    "AMZN": 1018724,
    "GOOG": 1652044,
    "GOOGL": 1652044,
    "META": 1326801,
    "TSLA": 1318605,
    "AVGO": 1730168,
    "AMD": 2488,
    "ORCL": 1341439,
    "CRM": 1108524,
    "COST": 909832,
    "JPM": 19617,
    "V": 1403161,
    "MA": 1141391,
    "UNH": 731766,
    "LLY": 59478,
    "XOM": 34088,
}
_SEC_LAST_REQUEST_AT = 0.0
PUBLIC_SOURCES = [
    "Yahoo Finance quote API: /v7/finance/quote",
    "Yahoo Finance chart API: /v8/finance/chart",
    "Yahoo Finance quoteSummary API: /v10/finance/quoteSummary",
    "SEC EDGAR Company Facts API: /api/xbrl/companyfacts/CIK##########.json",
    "Stooq public quote/history CSV endpoints (fallback)",
]


class YahooRateLimited(RuntimeError):
    pass


def load_yahoo_state() -> Dict:
    try:
        return json.loads(YAHOO_STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_yahoo_state(state: Dict) -> None:
    try:
        YAHOO_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        YAHOO_STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def yahoo_cooldown_remaining() -> int:
    until = float(load_yahoo_state().get("cooldown_until", 0) or 0)
    return max(0, int(until - time.time()))


def set_yahoo_cooldown(reason: str) -> None:
    state = load_yahoo_state()
    state["cooldown_until"] = time.time() + YAHOO_COOLDOWN_SECONDS
    state["cooldown_reason"] = reason
    state["updated_at_utc"] = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    save_yahoo_state(state)


def yahoo_cache_key(url: str, params: Dict = None) -> str:
    raw = url + "?" + urlencode(sorted((params or {}).items()))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def yahoo_cache_path(key: str) -> Path:
    return YAHOO_CACHE_DIR / f"{key}.json"


def sec_cache_path(name: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)
    return SEC_CACHE_DIR / f"{safe}.json"


def read_yahoo_cache(key: str, max_age_seconds: int) -> Optional[Dict]:
    path = yahoo_cache_path(key)
    try:
        age = time.time() - path.stat().st_mtime
        if age > max_age_seconds:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def read_json_cache(path: Path, max_age_seconds: int) -> Optional[Dict]:
    try:
        age = time.time() - path.stat().st_mtime
        if age > max_age_seconds:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def write_yahoo_cache(key: str, payload: Dict) -> None:
    try:
        YAHOO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        yahoo_cache_path(key).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def write_json_cache(path: Path, payload: Dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def throttle_yahoo() -> None:
    state = load_yahoo_state()
    last = float(state.get("last_request_at", 0) or 0)
    wait = YAHOO_MIN_INTERVAL_SECONDS - (time.time() - last)
    if wait > 0:
        time.sleep(wait)
    state["last_request_at"] = time.time()
    save_yahoo_state(state)


def throttle_sec() -> None:
    global _SEC_LAST_REQUEST_AT
    wait = SEC_MIN_INTERVAL_SECONDS - (time.time() - _SEC_LAST_REQUEST_AT)
    if wait > 0:
        time.sleep(wait)
    _SEC_LAST_REQUEST_AT = time.time()


def req_json(url: str, params: Dict = None, timeout: int = 12):
    key = yahoo_cache_key(url, params)
    cached = read_yahoo_cache(key, YAHOO_CACHE_TTL_SECONDS)
    if cached is not None:
        return cached

    if yahoo_cooldown_remaining() > 0:
        stale = read_yahoo_cache(key, YAHOO_STALE_TTL_SECONDS)
        if stale is not None:
            return stale
        raise YahooRateLimited(f"yahoo_cooldown_active:{yahoo_cooldown_remaining()}s")

    throttle_yahoo()
    try:
        r = requests.get(url, params=params or {}, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code == 429 or "Too Many Requests" in (r.text or "")[:200]:
            set_yahoo_cooldown("http_429")
            stale = read_yahoo_cache(key, YAHOO_STALE_TTL_SECONDS)
            if stale is not None:
                return stale
            raise YahooRateLimited("http_429")
        r.raise_for_status()
        payload = r.json()
        write_yahoo_cache(key, payload)
        return payload
    except YahooRateLimited:
        raise
    except Exception:
        stale = read_yahoo_cache(key, YAHOO_STALE_TTL_SECONDS)
        if stale is not None:
            return stale
        raise


def sec_req_json(url: str, cache_name: str, fresh_ttl: int, timeout: int = 16) -> Dict:
    path = sec_cache_path(cache_name)
    cached = read_json_cache(path, fresh_ttl)
    if cached is not None:
        return cached

    throttle_sec()
    try:
        r = requests.get(
            url,
            timeout=timeout,
            headers={
                "User-Agent": SEC_USER_AGENT,
                "Accept-Encoding": "gzip, deflate",
                "Host": "data.sec.gov" if "data.sec.gov" in url else "www.sec.gov",
            },
        )
        text_start = (r.text or "")[:160]
        if r.status_code in (403, 429) or "Request Rate Threshold Exceeded" in text_start:
            raise RuntimeError(f"sec_rate_limited:{r.status_code}")
        r.raise_for_status()
        payload = r.json()
        write_json_cache(path, payload)
        return payload
    except Exception:
        stale = read_json_cache(path, SEC_STALE_TTL_SECONDS)
        if stale is not None:
            return stale
        raise


def detect_language(text: str) -> str:
    return "zh" if any("\u4e00" <= c <= "\u9fff" for c in text) else "en"


def sma(values: List[float], n: int) -> Optional[float]:
    if len(values) < n:
        return None
    return statistics.mean(values[-n:])


def calc_rsi(values: List[float], period: int = 14) -> Optional[float]:
    if len(values) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(values)):
        d = values[i] - values[i - 1]
        gains.append(max(0, d))
        losses.append(max(0, -d))
    avg_gain = statistics.mean(gains[-period:])
    avg_loss = statistics.mean(losses[-period:])
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def val_or_raw(x):
    if isinstance(x, dict):
        return x.get("raw", x.get("fmt"))
    return x


def fetch_stooq_quote(ticker: str, gaps: List[str]) -> Dict:
    if not STOOQ_ENABLE:
        gaps.append(f"{ticker.upper()}_stooq_quote_skipped")
        return {}
    sym = f"{ticker.lower()}.us"
    url = f"https://stooq.com/q/l/?s={sym}&i=d"
    try:
        r = requests.get(url, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        txt = r.text.strip()
        rows = list(csv.DictReader(io.StringIO(txt)))
        if not rows:
            gaps.append(f"{ticker.upper()}_stooq_quote_empty")
            return {}
        row = rows[0]
        try:
            close = float(row.get("Close", "") or "nan")
        except Exception:
            close = None
        return {
            "symbol": ticker.upper(),
            "regularMarketPrice": None if close is None or math.isnan(close) else close,
            "regularMarketVolume": None,
            "marketCap": None,
            "_source": "stooq_quote_fallback",
        }
    except Exception:
        gaps.append(f"{ticker.upper()}_stooq_quote_unavailable")
        return {}


def fetch_quote(ticker: str, gaps: List[str]) -> Dict:
    if not YAHOO_ENABLE_QUOTE:
        gaps.append(f"{ticker.upper()}_yahoo_quote_skipped")
        return {}
    try:
        j = req_json(YQ, {"symbols": ticker})
        arr = j.get("quoteResponse", {}).get("result", [])
        if arr:
            out = arr[0]
            out["_source"] = "yahoo_quote"
            return out
        gaps.append(f"{ticker.upper()}_yahoo_quote_empty")
    except YahooRateLimited as exc:
        gaps.append(f"{ticker.upper()}_yahoo_quote_rate_limited:{exc}")
    except Exception:
        gaps.append(f"{ticker.upper()}_yahoo_quote_unavailable")
    return fetch_stooq_quote(ticker, gaps)


def fetch_stooq_history(ticker: str, gaps: List[str]) -> Dict:
    if not STOOQ_ENABLE:
        gaps.append(f"{ticker.upper()}_stooq_history_skipped")
        return {"closes": [], "volumes": [], "_source": "stooq_history_skipped"}
    sym = f"{ticker.lower()}.us"
    url = f"https://stooq.com/q/d/l/?s={sym}&i=d"
    try:
        r = requests.get(url, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        rows = list(csv.DictReader(io.StringIO(r.text)))
        closes, vols = [], []
        for row in rows:
            try:
                c = float(row.get("Close", "") or "nan")
                v = float(row.get("Volume", "") or "nan")
                if not math.isnan(c):
                    closes.append(c)
                if not math.isnan(v):
                    vols.append(v)
            except Exception:
                continue
        if not closes:
            gaps.append(f"{ticker.upper()}_stooq_history_empty")
        return {"closes": closes, "volumes": vols, "_source": "stooq_history_fallback"}
    except Exception:
        gaps.append(f"{ticker.upper()}_stooq_history_unavailable")
        return {"closes": [], "volumes": [], "_source": "stooq_history_fallback"}


def fetch_chart(ticker: str, rng: str, interval: str, gaps: List[str]) -> Dict:
    try:
        j = req_json(f"{YH_CHART}/{ticker}", {"range": rng, "interval": interval})
        result = j.get("chart", {}).get("result", [])
        if result:
            r0 = result[0]
            meta = r0.get("meta") or {}
            quotes = r0.get("indicators", {}).get("quote", [{}])[0]
            closes = [x for x in (quotes.get("close") or []) if x is not None]
            vols = [x for x in (quotes.get("volume") or []) if x is not None]
            if closes:
                return {"closes": closes, "volumes": vols, "meta": meta, "_source": "yahoo_chart"}
        gaps.append(f"{ticker.upper()}_yahoo_chart_empty")
    except YahooRateLimited as exc:
        gaps.append(f"{ticker.upper()}_yahoo_chart_rate_limited:{exc}")
    except Exception:
        gaps.append(f"{ticker.upper()}_yahoo_chart_unavailable")
    return fetch_stooq_history(ticker, gaps)


def fetch_summary(ticker: str, gaps: List[str]) -> Dict:
    if not YAHOO_ENABLE_SUMMARY:
        gaps.append(f"{ticker.upper()}_yahoo_summary_skipped")
        return {}
    modules = "financialData,defaultKeyStatistics,summaryDetail,price,assetProfile"
    try:
        j = req_json(f"{YH_SUMMARY}/{ticker}", {"modules": modules})
        res = j.get("quoteSummary", {}).get("result", [])
        if res:
            out = res[0]
            out["_source"] = "yahoo_summary"
            return out
        gaps.append(f"{ticker.upper()}_yahoo_summary_empty")
    except YahooRateLimited as exc:
        gaps.append(f"{ticker.upper()}_yahoo_summary_rate_limited:{exc}")
    except Exception:
        gaps.append(f"{ticker.upper()}_yahoo_summary_unavailable")
    return {}


def safe_float(value) -> Optional[float]:
    try:
        if value is None:
            return None
        out = float(value)
        if math.isnan(out) or math.isinf(out):
            return None
        return out
    except Exception:
        return None


def duration_days(item: Dict) -> Optional[int]:
    try:
        if not item.get("start") or not item.get("end"):
            return None
        start = dt.date.fromisoformat(item["start"])
        end = dt.date.fromisoformat(item["end"])
        return (end - start).days
    except Exception:
        return None


def fact_entries(payload: Dict, taxonomy: str, tag: str, units: List[str]) -> List[Dict]:
    node = (((payload.get("facts") or {}).get(taxonomy) or {}).get(tag) or {}).get("units") or {}
    rows = []
    for unit in units:
        for item in node.get(unit, []) or []:
            value = safe_float(item.get("val"))
            if value is None:
                continue
            rows.append({**item, "val": value, "tag": tag, "unit": unit})
    return rows


def sort_fact_key(item: Dict):
    return (str(item.get("filed") or ""), str(item.get("end") or ""), int(item.get("fy") or 0))


def fact_is_recent(item: Dict, max_age_days: int = 900) -> bool:
    raw = item.get("filed") or item.get("end")
    if not raw:
        return False
    try:
        day = dt.date.fromisoformat(str(raw))
        return (dt.date.today() - day).days <= max_age_days
    except Exception:
        return False


def annual_series(payload: Dict, tags: List[str]) -> List[Dict]:
    candidates: List[List[Dict]] = []
    for tag in tags:
        rows = []
        for item in fact_entries(payload, "us-gaap", tag, ["USD"]):
            days = duration_days(item)
            if item.get("form") != "10-K" or item.get("fp") != "FY":
                continue
            if days is not None and not (300 <= days <= 410):
                continue
            rows.append(item)
        deduped: Dict[str, Dict] = {}
        for item in sorted(rows, key=sort_fact_key):
            key = str(item.get("fy") or item.get("end") or len(deduped))
            deduped[key] = item
        series = sorted(deduped.values(), key=sort_fact_key)
        if series:
            candidates.append(series)
    if not candidates:
        return []
    return max(candidates, key=lambda s: sort_fact_key(s[-1]))


def duration_series(payload: Dict, taxonomy: str, tags: List[str], units: List[str], min_days: int = 60, max_days: int = 410) -> List[Dict]:
    rows = []
    for tag in tags:
        for item in fact_entries(payload, taxonomy, tag, units):
            if item.get("form") not in {"10-K", "10-Q", "10-K/A", "10-Q/A"}:
                continue
            days = duration_days(item)
            if days is None or not (min_days <= days <= max_days):
                continue
            rows.append(item)
    deduped: Dict[str, Dict] = {}
    for item in sorted(rows, key=sort_fact_key):
        key = f"{item.get('tag')}:{item.get('start')}:{item.get('end')}"
        deduped[key] = item
    return sorted(deduped.values(), key=sort_fact_key)


def instant_series(payload: Dict, taxonomy: str, tags: List[str], units: List[str]) -> List[Dict]:
    rows = []
    for tag in tags:
        for item in fact_entries(payload, taxonomy, tag, units):
            if item.get("form") not in {"10-K", "10-Q", "10-K/A", "10-Q/A"}:
                continue
            rows.append(item)
    deduped: Dict[str, Dict] = {}
    for item in sorted(rows, key=sort_fact_key):
        key = f"{item.get('tag')}:{item.get('end')}"
        deduped[key] = item
    return sorted(deduped.values(), key=sort_fact_key)


def latest_value(series: List[Dict]) -> Optional[float]:
    return series[-1]["val"] if series else None


def previous_value(series: List[Dict]) -> Optional[float]:
    return series[-2]["val"] if len(series) >= 2 else None


def latest_recent_item(series: List[Dict], max_age_days: int = 900) -> Optional[Dict]:
    for item in reversed(series):
        if fact_is_recent(item, max_age_days=max_age_days):
            return item
    return None


def lookup_sec_cik(ticker: str, gaps: List[str]) -> Optional[int]:
    t = ticker.upper().replace(".", "-")
    if t in SEC_STATIC_CIKS:
        return SEC_STATIC_CIKS[t]
    try:
        mapping = sec_req_json(SEC_TICKER_MAP_URL, "company_tickers", SEC_MAP_TTL_SECONDS)
        for item in (mapping or {}).values():
            if str(item.get("ticker", "")).upper() == t:
                return int(item.get("cik_str"))
        gaps.append(f"{ticker.upper()}_sec_cik_not_found")
    except Exception as exc:
        gaps.append(f"{ticker.upper()}_sec_cik_lookup_unavailable:{str(exc)[:80]}")
    return None


def sum_latest_debt(payload: Dict) -> Optional[float]:
    current = latest_value(instant_series(payload, "us-gaap", [
        "LongTermDebtCurrent",
        "LongTermDebtAndFinanceLeaseObligationsCurrent",
        "DebtCurrent",
        "ShortTermBorrowings",
    ], ["USD"]))
    noncurrent = latest_value(instant_series(payload, "us-gaap", [
        "LongTermDebtNoncurrent",
        "LongTermDebtAndFinanceLeaseObligationsNoncurrent",
    ], ["USD"]))
    parts = [x for x in [current, noncurrent] if x is not None]
    if parts:
        return sum(parts)
    return latest_value(instant_series(payload, "us-gaap", [
        "LongTermDebt",
        "DebtInstrumentCarryingAmount",
    ], ["USD"]))


def derive_sec_fundamentals(ticker: str, price: Optional[float], payload: Dict) -> Dict:
    revenue = annual_series(payload, [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "SalesRevenueNet",
        "Revenues",
    ])
    net_income = annual_series(payload, ["NetIncomeLoss", "ProfitLoss"])
    gross_profit = annual_series(payload, ["GrossProfit"])
    operating_income = annual_series(payload, ["OperatingIncomeLoss"])
    equity = instant_series(payload, "us-gaap", [
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        "PartnersCapital",
    ], ["USD"])
    shares = instant_series(payload, "dei", ["EntityCommonStockSharesOutstanding"], ["shares"])
    if not latest_recent_item(shares):
        shares = instant_series(payload, "us-gaap", [
            "CommonStockSharesOutstanding",
            "CommonStockSharesIssued",
        ], ["shares"])
    if not latest_recent_item(shares):
        shares = duration_series(payload, "us-gaap", [
            "WeightedAverageNumberOfDilutedSharesOutstanding",
            "WeightedAverageNumberOfSharesOutstandingBasic",
        ], ["shares"])
    public_float = instant_series(payload, "dei", ["EntityPublicFloat"], ["USD"])

    revenue_latest = latest_value(revenue)
    revenue_previous = previous_value(revenue)
    net_income_latest = latest_value(net_income)
    gross_profit_latest = latest_value(gross_profit)
    operating_income_latest = latest_value(operating_income)
    equity_latest = latest_value(equity)
    equity_previous = previous_value(equity)
    shares_item = latest_recent_item(shares)
    public_float_item = latest_recent_item(public_float)
    shares_latest = shares_item.get("val") if shares_item else None
    public_float_latest = public_float_item.get("val") if public_float_item else None
    debt_latest = sum_latest_debt(payload)

    market_cap = None
    market_cap_source = None
    share_count_source = None
    if price is not None and shares_latest and shares_latest > 0:
        market_cap = float(price) * shares_latest
        market_cap_source = "price_times_sec_shares"
        share_count_source = shares_item.get("tag") if shares_item else None
    elif public_float_latest and public_float_latest > 0:
        market_cap = public_float_latest
        market_cap_source = "sec_public_float"

    avg_equity = None
    if equity_latest and equity_previous and equity_latest > 0 and equity_previous > 0:
        avg_equity = (equity_latest + equity_previous) / 2
    elif equity_latest and equity_latest > 0:
        avg_equity = equity_latest

    revenue_growth = None
    if revenue_latest and revenue_previous and revenue_previous > 0:
        revenue_growth = (revenue_latest / revenue_previous) - 1

    pe = None
    if market_cap and net_income_latest and net_income_latest > 0:
        pe = market_cap / net_income_latest

    pb = None
    if market_cap and equity_latest and equity_latest > 0:
        pb = market_cap / equity_latest

    roe = None
    if net_income_latest is not None and avg_equity and avg_equity > 0:
        roe = net_income_latest / avg_equity

    gross_margin = None
    if gross_profit_latest is not None and revenue_latest and revenue_latest > 0:
        gross_margin = gross_profit_latest / revenue_latest

    operating_margin = None
    if operating_income_latest is not None and revenue_latest and revenue_latest > 0:
        operating_margin = operating_income_latest / revenue_latest

    debt_to_equity = None
    if debt_latest is not None and equity_latest and equity_latest > 0:
        debt_to_equity = (debt_latest / equity_latest) * 100

    used = [series[-1] for series in [revenue, net_income, equity, shares] if series]
    filed_dates = [str(x.get("filed")) for x in used if x.get("filed")]
    end_dates = [str(x.get("end")) for x in used if x.get("end")]
    metrics = {
        "market_cap": round(market_cap) if market_cap else None,
        "pe": round(pe, 2) if pe is not None else None,
        "pb": round(pb, 2) if pb is not None else None,
        "roe": round(roe, 4) if roe is not None else None,
        "debt_to_equity": round(debt_to_equity, 2) if debt_to_equity is not None else None,
        "gross_margin": round(gross_margin, 4) if gross_margin is not None else None,
        "operating_margin": round(operating_margin, 4) if operating_margin is not None else None,
        "revenue_growth": round(revenue_growth, 4) if revenue_growth is not None else None,
        "fundamentals_source": "sec_companyfacts",
        "fundamentals_period_end": max(end_dates) if end_dates else None,
        "fundamentals_filed_at": max(filed_dates) if filed_dates else None,
        "market_cap_source": market_cap_source,
        "share_count_source": share_count_source,
        "_source": "sec_companyfacts",
    }
    if not any(metrics.get(k) is not None for k in ["pe", "pb", "roe", "revenue_growth", "market_cap"]):
        return {}
    return metrics


def fetch_sec_fundamentals(ticker: str, price: Optional[float], gaps: List[str]) -> Dict:
    if not SEC_ENABLE:
        gaps.append(f"{ticker.upper()}_sec_fundamentals_skipped")
        return {}
    cik = lookup_sec_cik(ticker, gaps)
    if cik is None:
        return {}
    try:
        payload = sec_req_json(
            f"{SEC_COMPANY_FACTS}/CIK{cik:010d}.json",
            f"companyfacts_CIK{cik:010d}",
            SEC_CACHE_TTL_SECONDS,
        )
        metrics = derive_sec_fundamentals(ticker, price, payload)
        if not metrics:
            gaps.append(f"{ticker.upper()}_sec_fundamentals_insufficient")
        return metrics
    except Exception as exc:
        gaps.append(f"{ticker.upper()}_sec_fundamentals_unavailable:{str(exc)[:80]}")
        return {}


def gap_is_degrading(gap: str) -> bool:
    if gap.endswith("_yahoo_quote_skipped") or gap.endswith("_yahoo_summary_skipped"):
        return False
    if gap.endswith("_sec_fundamentals_skipped"):
        return False
    if "_missing_estimates:" in gap:
        return False
    if "_missing_fundamentals:" in gap:
        missing = gap.split(":", 1)[1].split(",")
        return len([x for x in missing if x]) >= 3
    return True


def build_metrics(ticker: str) -> Dict:
    gaps: List[str] = []
    q = fetch_quote(ticker, gaps)
    c = fetch_chart(ticker, "6mo", "1d", gaps)
    s = fetch_summary(ticker, gaps)

    closes = c.get("closes", [])
    vols = c.get("volumes", [])

    meta = c.get("meta") or {}
    price = q.get("regularMarketPrice") or meta.get("regularMarketPrice")
    if price is None and closes:
        price = closes[-1]
        gaps.append(f"{ticker.upper()}_price_from_history_fallback")
    ma20 = sma(closes, 20)
    ma50 = sma(closes, 50)
    rsi14 = calc_rsi(closes, 14)

    vol_now = vols[-1] if vols else None
    vol_avg20 = statistics.mean(vols[-20:]) if len(vols) >= 20 else None
    vol_spike = (vol_now / vol_avg20) if (vol_now and vol_avg20 and vol_avg20 > 0) else None

    fin = s.get("financialData", {})
    detail = s.get("summaryDetail", {})
    profile = s.get("assetProfile", {})
    sec = fetch_sec_fundamentals(ticker, price, gaps)

    pe = val_or_raw(detail.get("trailingPE") or q.get("trailingPE")) or sec.get("pe")
    fpe = val_or_raw(detail.get("forwardPE") or q.get("forwardPE"))
    pb = val_or_raw(detail.get("priceToBook") or q.get("priceToBook")) or sec.get("pb")
    roe = val_or_raw(fin.get("returnOnEquity")) or sec.get("roe")
    debt_to_equity = val_or_raw(fin.get("debtToEquity")) or sec.get("debt_to_equity")
    gross_margin = val_or_raw(fin.get("grossMargins")) or sec.get("gross_margin")
    op_margin = val_or_raw(fin.get("operatingMargins")) or sec.get("operating_margin")
    rev_growth = val_or_raw(fin.get("revenueGrowth")) or sec.get("revenue_growth")

    missing_fundamentals = []
    for key, value in {
        "pe": pe,
        "pb": pb,
        "roe": roe,
        "revenue_growth": rev_growth,
    }.items():
        if value is None:
            missing_fundamentals.append(key)

    if missing_fundamentals:
        gaps.append(f"{ticker.upper()}_missing_fundamentals:" + ",".join(missing_fundamentals))
    if fpe is None:
        gaps.append(f"{ticker.upper()}_missing_estimates:forward_pe")

    return {
        "ticker": ticker.upper(),
        "price": price,
        "market_cap": q.get("marketCap") or sec.get("market_cap"),
        "sector": q.get("sector") or profile.get("sector"),
        "industry": q.get("industry") or profile.get("industry"),
        "pe": pe,
        "forward_pe": fpe,
        "pb": pb,
        "roe": roe,
        "debt_to_equity": debt_to_equity,
        "gross_margin": gross_margin,
        "operating_margin": op_margin,
        "revenue_growth": rev_growth,
        "rsi14": round(rsi14, 2) if rsi14 is not None else None,
        "ma20": round(ma20, 2) if ma20 is not None else None,
        "ma50": round(ma50, 2) if ma50 is not None else None,
        "vol_spike_20d": round(vol_spike, 2) if vol_spike is not None else None,
        "above_ma50": bool(price and ma50 and price > ma50),
        "availability": {
            "quote": bool(q),
            "chart": bool(closes),
            "summary": bool(s),
            "sec_fundamentals": bool(sec),
            "fundamentals_present": sum(
                value is not None for value in [pe, fpe, pb, roe, rev_growth]
            ) >= 3,
        },
        "data_gaps": sorted(set(gaps)),
        "degraded_mode": any(gap_is_degrading(g) for g in gaps),
        "sources_used": sorted(set(x for x in [q.get("_source"), c.get("_source"), s.get("_source"), sec.get("_source")] if x)),
        "fundamentals_source": sec.get("fundamentals_source") or (s.get("_source") if s else None),
        "fundamentals_period_end": sec.get("fundamentals_period_end"),
        "fundamentals_filed_at": sec.get("fundamentals_filed_at"),
        "market_cap_source": sec.get("market_cap_source") if sec else (q.get("_source") if q.get("marketCap") else None),
        "share_count_source": sec.get("share_count_source"),
    }


def score_signal(m: Dict, event_mode: str = "normal") -> Dict:
    score = 0
    reasons = []

    pe_max = 35 if event_mode == "high-alert" else 40
    rsi_low, rsi_high = (35, 68) if event_mode == "high-alert" else (30, 70)

    if m.get("pe") is not None and 5 <= m["pe"] <= pe_max:
        score += 1
        reasons.append("reasonable PE range")
    if m.get("rsi14") is not None and rsi_low <= m["rsi14"] <= rsi_high:
        score += 1
        reasons.append("RSI in healthy trend zone")
    if m.get("vol_spike_20d") is not None and m["vol_spike_20d"] >= 1.3:
        score += 1
        reasons.append("volume expansion")
    if m.get("above_ma50"):
        score += 1
        reasons.append("price above MA50")
    if m.get("revenue_growth") is not None and m["revenue_growth"] > 0.08:
        score += 1
        reasons.append("solid revenue growth")
    if m.get("roe") is not None and m["roe"] > 0.12:
        score += 1
        reasons.append("healthy ROE")

    label = "A" if score >= 5 else "B" if score >= 4 else "C" if score >= 2 else "D"
    return {"score": score, "label": label, "reasons": reasons}


def confidence_for_metric(m: Dict) -> Dict:
    score = 40
    avail = m.get("availability", {})
    if avail.get("quote"):
        score += 15
    if avail.get("chart"):
        score += 20
    if avail.get("summary"):
        score += 15
    if avail.get("sec_fundamentals"):
        score += 15
    if avail.get("fundamentals_present"):
        score += 10
    if m.get("degraded_mode"):
        score -= 15
    if m.get("price") is None:
        score -= 20
    score = max(0, min(100, score))
    level = "high" if score >= 75 else "medium" if score >= 50 else "low"
    return {"score": score, "level": level}


def aggregate_availability(rows: List[Dict]) -> Dict:
    usable = [r for r in rows if r.get("ticker")]
    return {
        "tickers_requested": len(rows),
        "tickers_with_price": sum(1 for r in usable if r.get("price") is not None),
        "tickers_with_chart": sum(1 for r in usable if r.get("availability", {}).get("chart")),
        "tickers_with_summary": sum(1 for r in usable if r.get("availability", {}).get("summary")),
        "tickers_with_sec_fundamentals": sum(1 for r in usable if r.get("availability", {}).get("sec_fundamentals")),
    }


def aggregate_data_gaps(rows: List[Dict]) -> List[str]:
    gaps = []
    for r in rows:
        gaps.extend(r.get("data_gaps", []))
        if r.get("error"):
            gaps.append(f"{r.get('ticker','UNKNOWN')}_runtime_error")
    return sorted(set(gaps))


def aggregate_confidence(rows: List[Dict]) -> Dict:
    scores = [r.get("confidence", {}).get("score") for r in rows if r.get("confidence", {}).get("score") is not None]
    if not scores:
        return {"score": 0, "level": "low"}
    score = round(statistics.mean(scores))
    level = "high" if score >= 75 else "medium" if score >= 50 else "low"
    return {"score": score, "level": level}


def mode_screener(tickers: List[str], event_mode: str) -> Dict:
    rows = []
    for t in tickers:
        try:
            m = build_metrics(t)
            sig = score_signal(m, event_mode=event_mode)
            conf = confidence_for_metric(m)
            rows.append({**m, **sig, "confidence": conf})
        except Exception as e:
            rows.append({"ticker": t.upper(), "error": str(e)[:120], "data_gaps": [f"{t.upper()}_runtime_error"], "degraded_mode": True})
    ranked = sorted([r for r in rows if "score" in r], key=lambda x: (x["score"], x.get("confidence", {}).get("score", 0)), reverse=True)
    return {
        "mode": "screener",
        "ranked": ranked,
        "raw": rows,
        "availability": aggregate_availability(rows),
        "data_gaps": aggregate_data_gaps(rows),
        "degraded_mode": any(r.get("degraded_mode") for r in rows),
        "confidence": aggregate_confidence(rows),
    }


def mode_deep_dive(ticker: str, event_mode: str) -> Dict:
    m = build_metrics(ticker)
    sig = score_signal(m, event_mode=event_mode)
    conf = confidence_for_metric(m)
    return {
        "mode": "deep-dive",
        "ticker": ticker.upper(),
        "metrics": m,
        "signal": sig,
        "availability": m.get("availability", {}),
        "data_gaps": m.get("data_gaps", []),
        "degraded_mode": m.get("degraded_mode", False),
        "confidence": conf,
    }


def mode_watchlist(tickers: List[str], event_mode: str) -> Dict:
    out = mode_screener(tickers, event_mode=event_mode)
    alerts = []
    for r in out["ranked"]:
        if r.get("label") in ["A", "B"] and r.get("vol_spike_20d") and r["vol_spike_20d"] >= 1.5:
            alerts.append({"ticker": r["ticker"], "type": "momentum", "why": "high score + volume spike"})
        if r.get("rsi14") is not None and r["rsi14"] < 30:
            alerts.append({"ticker": r["ticker"], "type": "oversold", "why": "RSI < 30"})
    return {
        "mode": "watchlist",
        "alerts": alerts,
        "ranked": out["ranked"],
        "availability": out["availability"],
        "data_gaps": out["data_gaps"],
        "degraded_mode": out["degraded_mode"],
        "confidence": out["confidence"],
    }


def compact_gaps(gaps: List[str], limit: int = 8) -> Dict:
    quote_skipped = sum(1 for g in gaps if "yahoo_quote_skipped" in g)
    summary_skipped = sum(1 for g in gaps if "yahoo_summary_skipped" in g)
    rate_limited = [g for g in gaps if "rate_limited" in g or "http_429" in g or "cooldown" in g]
    unavailable = [g for g in gaps if "unavailable" in g or "empty" in g]
    missing_fundamentals = [g for g in gaps if "missing_fundamentals" in g]
    missing_estimates = [g for g in gaps if "missing_estimates" in g]
    diagnostic_only = [g for g in gaps if "yahoo_quote_skipped" in g or "yahoo_summary_skipped" in g]
    actual_gaps = [g for g in gaps if g not in diagnostic_only]
    return {
        "quote_endpoint_intentionally_skipped_count": quote_skipped,
        "summary_endpoint_intentionally_skipped_count": summary_skipped,
        "actual_rate_limit_signals": rate_limited[:limit],
        "unavailable_signals": unavailable[:limit],
        "missing_fundamentals_count": len(missing_fundamentals),
        "missing_estimates_count": len(missing_estimates),
        "sample": actual_gaps[:limit],
        "total": len(gaps),
    }


def compact_row(row: Dict) -> Dict:
    conf = row.get("confidence") or {}
    return {
        "ticker": row.get("ticker"),
        "price": row.get("price"),
        "market_cap": row.get("market_cap"),
        "grade": row.get("label"),
        "score": row.get("score"),
        "confidence": conf.get("score"),
        "confidence_level": conf.get("level"),
        "pe": row.get("pe"),
        "forward_pe": row.get("forward_pe"),
        "pb": row.get("pb"),
        "roe": row.get("roe"),
        "revenue_growth": row.get("revenue_growth"),
        "rsi14": row.get("rsi14"),
        "ma20": row.get("ma20"),
        "ma50": row.get("ma50"),
        "above_ma50": row.get("above_ma50"),
        "vol_spike_20d": row.get("vol_spike_20d"),
        "reasons": row.get("reasons", []),
        "availability": row.get("availability", {}),
        "sources_used": row.get("sources_used", []),
        "fundamentals_source": row.get("fundamentals_source"),
        "fundamentals_period_end": row.get("fundamentals_period_end"),
        "fundamentals_filed_at": row.get("fundamentals_filed_at"),
        "market_cap_source": row.get("market_cap_source"),
        "share_count_source": row.get("share_count_source"),
        "degraded": row.get("degraded_mode", False),
        "data_gaps": compact_gaps(row.get("data_gaps", []), limit=4),
    }


def compact_payload(payload: Dict) -> Dict:
    data = payload.get("data", {})
    compact = {
        "as_of_utc": payload.get("as_of_utc"),
        "version": payload.get("version"),
        "read_only": payload.get("read_only"),
        "authenticated": payload.get("authenticated"),
        "event_mode": payload.get("event_mode"),
        "mode": data.get("mode"),
        "availability": data.get("availability", {}),
        "degraded": data.get("degraded_mode", False),
        "confidence": data.get("confidence", {}),
        "data_gaps": compact_gaps(data.get("data_gaps", [])),
        "notes": [
            "quote_skipped and summary_skipped mean endpoints were intentionally disabled to reduce Yahoo 429 risk",
            "sec_companyfacts is a cached fallback for reported fundamentals, not a forward-estimate source",
            "call this Yahoo rate-limited only when actual_rate_limit_signals is non-empty",
        ],
    }
    if data.get("mode") == "deep-dive":
        compact["ticker"] = data.get("ticker")
        compact["result"] = compact_row({**data.get("metrics", {}), **data.get("signal", {}), "confidence": data.get("confidence")})
    else:
        ranked = data.get("ranked", [])
        compact["ranked"] = [compact_row(r) for r in ranked[:5]]
        if "alerts" in data:
            compact["alerts"] = data.get("alerts", [])[:10]
    return compact


def explain_beginner(lang: str, payload: Dict) -> str:
    data = payload["data"]
    if data.get("mode") == "deep-dive":
        m = data["metrics"]
        s = data["signal"]
        conf = data["confidence"]
        gaps = data.get("data_gaps", [])
        if lang == "zh":
            tail = f" 数据缺口: {', '.join(gaps)}。" if gaps else ""
            return (
                f"小白版：{m['ticker']} 当前信号等级 {s['label']}（{s['score']}分，置信度 {conf['score']}/100）。"
                f"PE={m.get('pe')}，RSI={m.get('rsi14')}，是否站上MA50={m.get('above_ma50')}，"
                f"量能放大倍数={m.get('vol_spike_20d')}。"
                f"这表示它目前处于{'偏强' if s['label'] in ['A','B'] else '偏弱/中性'}状态。{tail}"
            )
        tail = f" Data gaps: {', '.join(gaps)}." if gaps else ""
        return (
            f"Beginner view: {m['ticker']} has signal grade {s['label']} ({s['score']} points, confidence {conf['score']}/100). "
            f"PE={m.get('pe')}, RSI={m.get('rsi14')}, above MA50={m.get('above_ma50')}, volume spike={m.get('vol_spike_20d')}x. "
            f"This implies a {'stronger' if s['label'] in ['A','B'] else 'weaker/neutral'} setup right now.{tail}"
        )
    if lang == "zh":
        return f"小白版：A/B 通常代表信号更完整，C/D 代表条件不够，先观察再行动。整体置信度 {data.get('confidence',{}).get('score')} /100。"
    return f"Beginner view: A/B means stronger alignment of conditions; C/D means incomplete setup, watch first. Overall confidence {data.get('confidence',{}).get('score')}/100."


def explain_pro(lang: str, payload: Dict) -> str:
    data = payload["data"]
    mode = data.get("mode")
    if mode == "screener":
        top = data.get("ranked", [])[:5]
        if lang == "zh":
            return "Screener 完成。Top名单: " + ", ".join([f"{x['ticker']}({x['label']}/{x['score']},c{x.get('confidence',{}).get('score')})" for x in top])
        return "Screener complete. Top candidates: " + ", ".join([f"{x['ticker']}({x['label']}/{x['score']},c{x.get('confidence',{}).get('score')})" for x in top])
    if mode == "watchlist":
        alerts = data.get("alerts", [])
        if lang == "zh":
            return f"Watchlist 完成。触发提醒 {len(alerts)} 条，整体置信度 {data.get('confidence',{}).get('score')}/100。"
        return f"Watchlist complete. {len(alerts)} alerts triggered, overall confidence {data.get('confidence',{}).get('score')}/100."
    if mode == "deep-dive":
        m = data["metrics"]
        s = data["signal"]
        conf = data["confidence"]
        if lang == "zh":
            return f"{m['ticker']} 信号 {s['label']}({s['score']})；核心：PE={m.get('pe')}, RSI={m.get('rsi14')}, RevGrowth={m.get('revenue_growth')}；置信度 {conf['score']}/100。"
        return f"{m['ticker']} signal {s['label']}({s['score']}); core: PE={m.get('pe')}, RSI={m.get('rsi14')}, RevGrowth={m.get('revenue_growth')}; confidence {conf['score']}/100."
    return ""


def main():
    ap = argparse.ArgumentParser(description="US Stock Radar: screener / deep-dive / watchlist")
    ap.add_argument("--mode", choices=["screener", "deep-dive", "watchlist"], default="screener")
    ap.add_argument("--tickers", default="AAPL,MSFT,NVDA,AMZN,GOOGL,META,TSLA")
    ap.add_argument("--ticker", default="AAPL")
    ap.add_argument("--event-mode", choices=["normal", "high-alert"], default="normal")
    ap.add_argument("--audience", choices=["pro", "beginner"], default="pro")
    ap.add_argument("--lang", choices=["auto", "en", "zh"], default="auto")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--compact-json", action="store_true", help="Print compact JSON for agent context")
    ap.add_argument("--sources", action="store_true", help="Print public data sources and exit")
    ap.add_argument("--version", action="store_true", help="Print script version and exit")
    args = ap.parse_args()

    if args.version:
        print(SKILL_VERSION)
        return

    if args.sources:
        print(json.dumps({
            "version": SKILL_VERSION,
            "read_only": True,
            "authenticated": False,
            "public_sources": PUBLIC_SOURCES,
        }, ensure_ascii=False, indent=2))
        return

    tickers = [x.strip().upper() for x in args.tickers.split(",") if x.strip()]
    if args.mode == "screener":
        data = mode_screener(tickers, args.event_mode)
    elif args.mode == "deep-dive":
        data = mode_deep_dive(args.ticker.upper(), args.event_mode)
    else:
        data = mode_watchlist(tickers, args.event_mode)

    payload = {
        "as_of_utc": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "version": SKILL_VERSION,
        "read_only": True,
        "authenticated": False,
        "event_mode": args.event_mode,
        "sources": PUBLIC_SOURCES,
        "notes": [
            "Free public endpoints can be rate-limited or partially unavailable",
            "SEC Company Facts can fill reported fundamentals but not forward PE or analyst estimates",
            "Signal grades are heuristic, not investment advice",
            "Missing fundamentals reduce confidence and may activate degraded_mode",
        ],
        "data": data,
    }

    lang = detect_language(args.prompt) if args.lang == "auto" else args.lang
    text = explain_beginner(lang, payload) if args.audience == "beginner" else explain_pro(lang, payload)

    if args.compact_json:
        print(json.dumps(compact_payload(payload), ensure_ascii=False, separators=(",", ":")))
    elif args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(text)
        print("\n--- JSON ---")
        print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
