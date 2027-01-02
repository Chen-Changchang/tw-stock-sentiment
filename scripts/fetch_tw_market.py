#!/usr/bin/env python3
"""
TW PULSE｜台股市場情緒儀表板 - 全功能免費公開 API 真實資料抓取與計算腳本
零外部相依（僅使用 Python 3 標準函式庫），可直接於本機或 GitHub Actions 執行。

整合免費真實資料來源：
1. FinMind API：加權指數 TAIEX（近 1 年用於趨勢圖＋歷史回測）、三大法人買賣超、大盤融資餘額
2. 證交所 OpenAPI (TWSE)：上市全市場漲跌家數、漲跌停家數、類股漲跌、焦點個股、自選股報價索引
3. 期交所 OpenAPI (TAIFEX)：選擇權 Put/Call Ratio、外資台指期淨未平倉口數、小台散戶多空比
4. Yahoo Finance 公開報價：費城半導體 (^SOX)、台積電 ADR (TSM + 溢價率)、VIX (^VIX)、美元台幣 (TWD=X)、美債10年 (^TNX)
5. 財經新聞即時輿情：鉅亨網 API + Yahoo 奇摩股市 RSS + Google News 台股 RSS（利多／利空占比、題材雷達、熱門焦點個股）
6. PTT Stock 版公開網頁：散戶即時情緒分數、爆文數、多空比與熱門討論串
"""

from __future__ import annotations

import datetime as dt
import email.utils
import html
import json
import math
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

TAIPEI_TZ = dt.timezone(dt.timedelta(hours=8))
NOW_TW = dt.datetime.now(TAIPEI_TZ)

ROOT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_PATH = ROOT_DIR / "public" / "data" / "market-sentiment.json"
SNAPSHOT_PATH = ROOT_DIR / "public" / "data" / "last-snapshot.json"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


# ---------------------------------------------------------------------------
# HTTP & Numeric Helpers
# ---------------------------------------------------------------------------

def http_get_text(url: str, timeout: int = 18, headers: Optional[Dict[str, str]] = None) -> str:
    req_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, application/xml, text/html, */*;q=0.8",
        "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.5",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        try:
            return raw.decode(charset, errors="replace")
        except LookupError:
            return raw.decode("utf-8", errors="replace")


def http_get_json(url: str, timeout: int = 18) -> Any:
    return json.loads(http_get_text(url, timeout=timeout).lstrip("\ufeff"))


def http_post_json(url: str, body: Dict[str, Any], timeout: int = 45, headers: Optional[Dict[str, str]] = None) -> Any:
    req_headers = {
        "User-Agent": USER_AGENT,
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
    }
    if headers:
        req_headers.update(headers)
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        raw = resp.read().decode("utf-8", errors="replace").lstrip("\ufeff")
        return json.loads(raw)


def safe_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val) if not math.isnan(val) else default
    s = str(val).strip().replace(",", "").replace("%", "").replace("+", "")
    if not s or s in ("--", "-", "N/A", "X", "除息", "除權"):
        return default
    try:
        return float(s)
    except ValueError:
        return default


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def clean_html_text(text: str) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def parse_rss_pubdate(pub_str: str) -> Optional[dt.datetime]:
    if not pub_str:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(pub_str)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(TAIPEI_TZ)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 1. FinMind API (TAIEX 1Y, Institutional Investors 1Y, Margin)
# ---------------------------------------------------------------------------

def fetch_finmind(dataset: str, start_date: str, data_id: Optional[str] = None) -> List[Dict[str, Any]]:
    params = {"dataset": dataset, "start_date": start_date}
    if data_id:
        params["data_id"] = data_id
    token = os.environ.get("FINMIND_TOKEN", "").strip()
    if token:
        params["token"] = token
    url = "https://api.finmindtrade.com/api/v4/data?" + urllib.parse.urlencode(params)
    payload = http_get_json(url, timeout=22)
    if isinstance(payload, dict) and payload.get("status") == 200:
        return payload.get("data", []) or []
    raise RuntimeError(f"FinMind {dataset} 回傳異常: {payload.get('msg') if isinstance(payload, dict) else 'unknown'}")


# ---------------------------------------------------------------------------
# 2. TWSE & TAIFEX OpenAPI
# ---------------------------------------------------------------------------

def fetch_twse_stock_day_all() -> List[Dict[str, Any]]:
    data = http_get_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", timeout=22)
    return data if isinstance(data, list) else []


def fetch_twse_mi_index() -> List[Dict[str, Any]]:
    data = http_get_json("https://openapi.twse.com.tw/v1/exchangeReport/MI_INDEX", timeout=22)
    return data if isinstance(data, list) else []


def fetch_twse_fmtqik() -> List[Dict[str, Any]]:
    data = http_get_json("https://openapi.twse.com.tw/v1/exchangeReport/FMTQIK", timeout=20)
    return data if isinstance(data, list) else []


def fetch_taifex_pcr() -> List[Dict[str, Any]]:
    data = http_get_json("https://openapi.taifex.com.tw/v1/PutCallRatio", timeout=15)
    return data if isinstance(data, list) else []


def fetch_taifex_pcr_finmind_fallback() -> List[Dict[str, Any]]:
    start_d = (NOW_TW - dt.timedelta(days=10)).strftime("%Y-%m-%d")
    rows = fetch_finmind("TaiwanOptionDaily", start_d, "TXO")
    by_date: Dict[str, Dict[str, float]] = {}
    for r in rows:
        if str(r.get("trading_session", "")).strip() != "position":
            continue
        d = str(r.get("date", "")).strip()
        cp = str(r.get("call_put", "")).strip().lower()
        if not d or cp not in ("put", "call"):
            continue
        oi = safe_float(r.get("open_interest"))
        vol = safe_float(r.get("volume"))
        bucket = by_date.setdefault(d, {"put_oi": 0.0, "call_oi": 0.0, "put_vol": 0.0, "call_vol": 0.0})
        if cp == "put":
            bucket["put_oi"] += oi
            bucket["put_vol"] += vol
        else:
            bucket["call_oi"] += oi
            bucket["call_vol"] += vol
    out: List[Dict[str, Any]] = []
    for d in sorted(by_date.keys()):
        b = by_date[d]
        if b["call_oi"] > 0:
            out.append({
                "Date": d.replace("-", ""),
                "PutCallOIRatio%": round((b["put_oi"] / b["call_oi"]) * 100.0, 2),
                "PutCallVolumeRatio%": round((b["put_vol"] / b["call_vol"]) * 100.0, 2) if b["call_vol"] > 0 else 0.0,
            })
    return out


def fetch_taifex_inst_futures() -> List[Dict[str, Any]]:
    url = "https://openapi.taifex.com.tw/v1/MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate"
    data = http_get_json(url, timeout=15)
    return data if isinstance(data, list) else []


def fetch_taifex_inst_futures_finmind_fallback() -> List[Dict[str, Any]]:
    start_d = (NOW_TW - dt.timedelta(days=10)).strftime("%Y-%m-%d")
    out: List[Dict[str, Any]] = []
    for fid, cname in (("TX", "臺股期貨"), ("MTX", "小型臺指期貨")):
        rows = fetch_finmind("TaiwanFuturesInstitutionalInvestors", start_d, fid)
        if not rows:
            continue
        latest_d = max(str(r.get("date", "")) for r in rows if r.get("date"))
        for r in rows:
            if str(r.get("date", "")) != latest_d:
                continue
            net_oi = safe_float(r.get("long_open_interest_balance_volume")) - safe_float(r.get("short_open_interest_balance_volume"))
            out.append({
                "Date": latest_d.replace("-", ""),
                "ContractCode": cname,
                "Item": str(r.get("institutional_investors", "")).strip(),
                "OpenInterest(Net)": int(round(net_oi)),
            })
    return out


def fetch_taifex_daily_futures() -> List[Dict[str, Any]]:
    data = http_get_json("https://openapi.taifex.com.tw/v1/DailyMarketReportFut", timeout=18)
    return data if isinstance(data, list) else []


def fetch_taifex_daily_futures_finmind_fallback() -> List[Dict[str, Any]]:
    start_d = (NOW_TW - dt.timedelta(days=10)).strftime("%Y-%m-%d")
    rows = fetch_finmind("TaiwanFuturesDaily", start_d, "MTX")
    valid = [
        r for r in rows
        if str(r.get("trading_session", "")).strip() == "position"
        and "/" not in str(r.get("contract_date", ""))
        and safe_float(r.get("open_interest")) > 0
    ]
    if not valid:
        return []
    latest_d = max(str(r.get("date", "")) for r in valid if r.get("date"))
    return [
        {
            "Date": latest_d.replace("-", ""),
            "Contract": "MTX",
            "TradingSession": "一般",
            "ContractMonth(Week)": str(r.get("contract_date", "")),
            "OpenInterest": int(round(safe_float(r.get("open_interest")))),
        }
        for r in valid if str(r.get("date", "")) == latest_d
    ]


# ---------------------------------------------------------------------------
# 3. Yahoo Finance Global Leading Indicators (SOX, TSM ADR, VIX, USD/TWD, TNX)
# ---------------------------------------------------------------------------

def fetch_yahoo_quote(symbol: str) -> Optional[Dict[str, Any]]:
    encoded = urllib.parse.quote(symbol)
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?range=5d&interval=1d"
    payload = http_get_json(url, timeout=15)
    result = (payload.get("chart", {}).get("result") or [None])[0]
    if not result:
        return None
    meta = result.get("meta", {})
    closes = [
        c for c in (result.get("indicators", {}).get("quote", [{}])[0].get("close") or [])
        if isinstance(c, (int, float))
    ]
    price = safe_float(meta.get("regularMarketPrice"), closes[-1] if closes else 0.0)
    prev = safe_float(meta.get("previousClose"))
    if prev <= 0 and len(closes) >= 2:
        prev = float(closes[-2])
    elif prev <= 0:
        prev = safe_float(meta.get("chartPreviousClose"), price)
    change = price - prev
    change_pct = (change / prev * 100.0) if prev > 0 else 0.0
    return {
        "symbol": symbol,
        "price": round(price, 2),
        "prevClose": round(prev, 2),
        "change": round(change, 2),
        "changePct": round(change_pct, 2),
    }


def fetch_global_indicators(tsmc_tw_close: Optional[float]) -> Tuple[Dict[str, Any], str]:
    specs = [
        ("sox", "^SOX", "費城半導體", "SOX"),
        ("tsm", "TSM", "台積電 ADR", "TSM"),
        ("vix", "^VIX", "VIX 恐慌指數", "VIX"),
        ("usdtwd", "TWD=X", "美元 / 台幣", "USD/TWD"),
        ("tnx", "^TNX", "美債 10 年殖利率", "US10Y"),
    ]
    items: List[Dict[str, Any]] = []
    by_key: Dict[str, Dict[str, Any]] = {}
    ok_count = 0

    for key, sym, label, short_sym in specs:
        try:
            q = fetch_yahoo_quote(sym)
            if q and q["price"] > 0:
                entry = {
                    "key": key,
                    "symbol": short_sym,
                    "name": label,
                    "price": q["price"],
                    "change": q["change"],
                    "changePct": q["changePct"],
                    "unit": "%" if key == "tnx" else ("元" if key == "usdtwd" else ""),
                }
                items.append(entry)
                by_key[key] = entry
                ok_count += 1
        except Exception as e:
            print(f"[警告] 全球指標 {label} ({sym}) 失敗: {e}")

    # Compute TSMC ADR premium vs TW 2330 (1 ADR = 5 ordinary TW shares)
    adr_premium_pct = None
    adr_twd_price = None
    if tsmc_tw_close and tsmc_tw_close > 0 and "tsm" in by_key and "usdtwd" in by_key:
        adr_twd_price = round((by_key["tsm"]["price"] * by_key["usdtwd"]["price"]) / 5.0, 2)
        adr_premium_pct = round((adr_twd_price / tsmc_tw_close - 1.0) * 100.0, 2)
        by_key["tsm"]["adrPremiumPct"] = adr_premium_pct
        by_key["tsm"]["adrTwdEquiv"] = adr_twd_price

    status = f"OK ({ok_count}/{len(specs)})" if ok_count > 0 else "FAIL"
    return {
        "items": items,
        "tsmAdrPremiumPct": adr_premium_pct,
        "tsmAdrTwdEquiv": adr_twd_price,
        "tsmcTwClose": tsmc_tw_close,
    }, status


# ---------------------------------------------------------------------------
# 4. News Sources (cnyes, Yahoo RSS, Google News RSS)
# ---------------------------------------------------------------------------

def fetch_cnyes_news(limit: int = 35) -> List[Dict[str, Any]]:
    url = f"https://api.cnyes.com/media/api/v1/newslist/category/tw_stock?limit={limit}"
    payload = http_get_json(url, timeout=18)
    items = payload.get("items", {}).get("data", []) if isinstance(payload, dict) else []
    results = []
    for item in items:
        title = clean_html_text(item.get("title", ""))
        if not title:
            continue
        news_id = item.get("newsId")
        pub_ts = item.get("publishAt")
        pub_dt = (
            dt.datetime.fromtimestamp(pub_ts, tz=TAIPEI_TZ)
            if isinstance(pub_ts, (int, float))
            else NOW_TW
        )
        summary = clean_html_text(item.get("summary", ""))[:180]
        results.append({
            "title": title,
            "summary": summary,
            "source": "鉅亨網",
            "url": f"https://news.cnyes.com/news/id/{news_id}" if news_id else "https://news.cnyes.com/news/cat/tw_stock",
            "publishedAt": pub_dt.isoformat(),
            "publishedTs": pub_dt.timestamp(),
        })
    return results


def fetch_rss_feed(url: str, default_source: str, limit: int = 28) -> List[Dict[str, Any]]:
    xml_text = http_get_text(url, timeout=18)
    root = ET.fromstring(xml_text.encode("utf-8"))
    results = []
    for item in root.findall(".//item")[:limit]:
        raw_title = clean_html_text(item.findtext("title", ""))
        if not raw_title:
            continue
        link = (item.findtext("link", "") or "").strip()
        pub_dt = parse_rss_pubdate(item.findtext("pubDate", "")) or NOW_TW
        desc = clean_html_text(item.findtext("description", ""))[:180]
        source_el = item.find("source")
        source_name = clean_html_text(source_el.text) if (source_el is not None and source_el.text) else default_source

        title = raw_title
        if default_source == "Google 新聞" and " - " in raw_title:
            parts = raw_title.rsplit(" - ", 1)
            if len(parts[1]) <= 24:
                title = parts[0].strip()
                if not source_name or source_name == default_source:
                    source_name = parts[1].strip()

        results.append({
            "title": title,
            "summary": desc if desc != title else "",
            "source": source_name or default_source,
            "url": link,
            "publishedAt": pub_dt.isoformat(),
            "publishedTs": pub_dt.timestamp(),
        })
    return results


def collect_all_news() -> Tuple[List[Dict[str, Any]], List[str]]:
    all_items: List[Dict[str, Any]] = []
    active_sources: List[str] = []

    try:
        items = fetch_cnyes_news(limit=35)
        if items:
            all_items.extend(items)
            active_sources.append(f"鉅亨網 ({len(items)})")
    except Exception as e:
        print(f"[警告] 鉅亨網新聞失敗: {e}")

    for label, rss_url in [
        ("Yahoo 奇摩股市", "https://tw.stock.yahoo.com/rss?category=tw-market"),
        ("Yahoo 財經", "https://tw.stock.yahoo.com/rss?category=news"),
    ]:
        try:
            items = fetch_rss_feed(rss_url, label, limit=25)
            if items:
                all_items.extend(items)
                active_sources.append(f"{label} ({len(items)})")
        except Exception as e:
            print(f"[警告] {label} RSS 失敗: {e}")

    for label, q in [
        ("Google 台股快訊", "台股 OR 加權指數 OR 台積電 when:3d"),
        ("Google 多空焦點", "台股 利多 OR 利空 OR 外資 OR 法說 OR 營收 when:3d"),
    ]:
        gn_url = f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
        try:
            items = fetch_rss_feed(gn_url, "Google 新聞", limit=25)
            if items:
                all_items.extend(items)
                active_sources.append(f"{label} ({len(items)})")
        except Exception as e:
            print(f"[警告] {label} RSS 失敗: {e}")

    seen = set()
    deduped = []
    all_items.sort(key=lambda x: x["publishedTs"], reverse=True)
    for item in all_items:
        norm = re.sub(r"[\W_]+", "", item["title"]).lower()
        if len(norm) < 6:
            continue
        key = norm[:24]
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)

    return deduped[:95], active_sources


# ---------------------------------------------------------------------------
# 5. Sentiment Lexicon, Topic Classifier & News Analysis
# ---------------------------------------------------------------------------

BULLISH_LEXICON: List[Tuple[str, float]] = [
    ("漲停", 3.2), ("創歷史新高", 3.2), ("歷史新高", 3.0), ("創天價", 3.0),
    ("營收創高", 2.9), ("營收創新高", 2.9), ("獲利創高", 2.9), ("狂飆", 2.8),
    ("大漲", 2.6), ("飆漲", 2.8), ("噴出", 2.6), ("井噴", 2.6), ("報喜", 2.5),
    ("上修財測", 3.0), ("調升評等", 2.8), ("調高目標價", 2.7), ("外資大買", 2.8),
    ("外資狂買", 2.8), ("外資回補", 2.4), ("法人搶進", 2.5), ("三大法人買超", 2.4),
    ("訂單滿手", 2.7), ("獲大單", 2.7), ("奪大單", 2.7), ("大單入袋", 2.7),
    ("毛利率攀升", 2.5), ("優於預期", 2.6), ("超預期", 2.5),
    ("利多出盡", -1.6), ("利空出盡", 2.3), ("由黑翻紅", 2.4),
    ("秒填息", 2.5), ("火速填息", 2.4), ("填息達陣", 2.1),
    ("強勢反彈", 2.4), ("絕地反攻", 2.5), ("爆量上攻", 2.5), ("爆量上漲", 2.4),
    ("價量齊揚", 2.4), ("站上月線", 2.0), ("站上季線", 2.2), ("突破新高", 2.6),
    ("再創新高", 2.7), ("創新高", 2.4), ("創波段新高", 2.4), ("創今年新高", 2.4),
    ("開門紅", 2.2), ("衝過前高", 2.2), ("多點開花", 2.0), ("噴發", 2.3),
    ("利多", 2.0), ("看旺", 2.0), ("看好", 1.7), ("樂觀", 1.7), ("買超", 1.8),
    ("加碼", 1.6), ("搶進", 1.8), ("領漲", 1.9), ("走揚", 1.6), ("收紅", 1.6),
    ("翻紅", 1.7), ("上攻", 1.7), ("反彈", 1.5), ("回溫", 1.6), ("復甦", 1.7),
    ("成長", 1.3), ("大增", 2.0), ("年增", 1.4), ("月增", 1.2), ("倍增", 2.2),
    ("轉盈", 2.3), ("轉虧為盈", 2.6), ("擴產", 1.8), ("量產", 1.4), ("旺季", 1.4),
    ("漲價", 1.6), ("供不應求", 2.2), ("缺貨", 1.5), ("降息", 1.7), ("庫藏股", 1.8),
    ("高殖利率", 1.6), ("配息大方", 1.8), ("受惠", 1.5), ("帶旺", 1.8), ("吸金", 1.7),
    ("強彈", 2.0), ("勁揚", 2.1), ("揚升", 1.6), ("紅盤", 1.5), ("多頭", 1.8),
    ("偏多", 1.5), ("點火", 1.6), ("助攻", 1.4), ("超旺", 2.0), ("看漲", 1.8),
    ("目標價上看", 2.0), ("喊買", 2.0), ("力挺", 1.4), ("止跌", 1.4),
    ("走強", 1.7), ("買盤", 1.4), ("上漲", 1.3), ("大賺", 2.0), ("湧現買盤", 2.0),
    ("強攻", 2.0), ("回補", 1.5), ("創高", 2.1), ("看升", 1.6), ("發威", 1.6),
]

BEARISH_LEXICON: List[Tuple[str, float]] = [
    ("跌停", -3.2), ("重挫", -3.0), ("崩跌", -3.2), ("慘崩", -3.1), ("暴跌", -3.1),
    ("血洗", -3.1), ("跳水", -2.8), ("殺盤", -2.8), ("倒貨", -2.7), ("崩盤", -3.0),
    ("外資提款", -2.8), ("外資大賣", -2.8), ("外資狂賣", -2.9), ("三大法人賣超", -2.4),
    ("下修財測", -3.0), ("砍財測", -3.0), ("調降評等", -2.8), ("調降目標價", -2.7),
    ("低於預期", -2.6), ("不如預期", -2.5), ("營收衰退", -2.6), ("獲利腰斬", -3.0),
    ("虧損擴大", -2.9), ("由盈轉虧", -2.9), ("轉虧", -2.5), ("砍單", -2.7),
    ("掉單", -2.7), ("破底", -2.7), ("創新低", -2.6), ("創波段新低", -2.6),
    ("違約交割", -2.8), ("由紅翻黑", -2.4), ("開高走低", -2.2), ("爆量下殺", -2.7),
    ("失守月線", -2.2), ("失守季線", -2.4), ("跌破季線", -2.4), ("跌破年線", -2.7),
    ("股災", -3.0), ("恐慌", -2.5), ("斷頭", -2.8), ("融資斷頭", -3.0),
    ("關稅衝擊", -2.6), ("重稅", -2.3), ("禁令", -2.3), ("制裁", -2.2),
    ("通膨升溫", -2.2), ("升息", -1.9), ("放鷹", -2.1), ("賣超居冠", -2.2),
    ("縮水", -2.1), ("首縮水", -2.3),
    ("利空", -2.0), ("大跌", -2.5), ("重跌", -2.5), ("走跌", -1.7), ("收黑", -1.6),
    ("翻黑", -1.7), ("下挫", -2.0), ("回檔", -1.4), ("拉回", -1.3), ("修正", -1.3),
    ("承壓", -1.6), ("賣壓", -1.8), ("賣超", -1.8), ("減碼", -1.5), ("調節", -1.3),
    ("出脫", -1.7), ("獲利了結", -1.4), ("衰退", -2.0), ("年減", -1.5), ("月減", -1.2),
    ("下滑", -1.6), ("萎縮", -1.8), ("疲軟", -1.7), ("低迷", -1.7), ("保守", -1.4),
    ("警戒", -1.5), ("風險", -1.2), ("隱憂", -1.7), ("衝擊", -1.6), ("受創", -2.0),
    ("拖累", -1.8), ("領跌", -2.0), ("失守", -1.8), ("跌破", -1.8), ("偏空", -1.6),
    ("空頭", -2.0), ("空軍", -1.6), ("看空", -2.0), ("降溫", -1.4), ("套牢", -1.8),
    ("貼息", -1.8), ("庫存過高", -2.2), ("去化緩慢", -1.9), ("停工", -2.2),
    ("裁員", -2.1), ("黑盤", -1.6), ("震盪走低", -1.8), ("熄火", -1.6), ("退燒", -1.6),
    ("走弱", -1.7), ("下跌", -1.3), ("跌勢", -1.6), ("遭砍", -2.1), ("出貨", -1.4),
    ("重貶", -1.9), ("提款", -2.0), ("受壓", -1.6), ("失血", -2.0), ("下探", -1.7),
    ("探底", -1.8), ("示警", -1.8),
]

# Extra slang specifically for PTT Stock board
PTT_SLANG_LEXICON: List[Tuple[str, float]] = [
    ("歐印", 2.0), ("All in", 2.0), ("數錢", 2.2), ("噴噴", 2.4), ("嘎空", 2.4),
    ("軋空", 2.4), ("多蛙", 1.2), ("抄底", 1.5), ("賺翻", 2.4), ("財富自由", 2.2),
    ("起飛", 2.0), ("發大財", 2.0), ("直噴", 2.4), ("上看", 1.6), ("穩了", 1.2),
    ("丸子", -2.4), ("睡公園", -2.8), ("住套房", -2.4), ("畢業", -2.8), ("畢業文", -3.0),
    ("韭菜", -1.8), ("割韭菜", -2.2), ("慘賠", -2.8), ("崩了", -2.8), ("救命", -2.4),
    ("逃命", -2.6), ("空蛙", -1.2), ("接刀", -1.8), ("套爆", -2.4), ("人踩人", -2.8),
    ("法會", -2.2), ("變法會", -2.5), ("跌爛", -2.8), ("快逃", -2.5), ("出貨文", -2.0),
]

REVERSAL_RULES: List[Tuple[str, float, str]] = [
    ("無懼利空", 2.0, "無懼利空"), ("擺脫利空", 2.0, "擺脫利空"),
    ("不怕利空", 1.8, "不怕利空"), ("不跌反漲", 2.4, "不跌反漲"),
    ("抗跌", 1.4, "抗跌"), ("逆勢上漲", 2.4, "逆勢上漲"),
    ("逆勢走揚", 2.2, "逆勢走揚"), ("逆勢收紅", 2.2, "逆勢收紅"),
    ("逆勢抗跌", 1.9, "逆勢抗跌"), ("逆勢重挫", -2.6, "逆勢重挫"),
    ("逆勢下跌", -2.2, "逆勢下跌"), ("逆勢收黑", -2.0, "逆勢收黑"),
    ("未創高", -1.4, "未創高"), ("不再看好", -2.0, "不再看好"),
    ("漲多拉回", -1.4, "漲多拉回"),
]

TOPIC_RULES: List[Tuple[str, str, Tuple[str, ...]]] = [
    ("ai_semi", "AI / 半導體", (
        "AI", "輝達", "NVIDIA", "台積電", "半導體", "晶片", "CoWoS", "伺服器", "GB200", "GB300",
        "矽光子", "CPO", "聯發科", "鴻海", "廣達", "緯創", "晶圓", "IC設計", "記憶體", "HBM", "機器人", "PCB", "載板",
    )),
    ("inst_flow", "外資與籌碼", (
        "外資", "投信", "三大法人", "自營商", "買超", "賣超", "空單", "融資", "融券", "當沖",
        "主力", "籌碼", "大戶", "提款", "回補", "權值", "台指期",
    )),
    ("earnings", "營收與財報", (
        "營收", "財報", "EPS", "獲利", "毛利率", "法說", "財測", "淨利", "純益", "轉盈",
        "虧損", "訂單", "出貨", "擴產", "量產", "旺季", "年增", "月增", "年減",
    )),
    ("etf_div", "高股息 / ETF", (
        "ETF", "0050", "0056", "00878", "00919", "00929", "00940", "0098", "配息", "除息",
        "填息", "殖利率", "股利", "高股息", "受益人", "成分股", "換股", "存股",
    )),
    ("macro_fx", "總經與匯率", (
        "聯準會", "Fed", "降息", "升息", "通膨", "CPI", "關稅", "匯率", "台幣", "新台幣",
        "美元", "美債", "美股", "費半", "那斯達克", "道瓊", "央行", "GDP", "地緣", "川普",
    )),
]

ALL_LEXICON = sorted(BULLISH_LEXICON + BEARISH_LEXICON, key=lambda x: len(x[0]), reverse=True)
PTT_COMBINED_LEXICON = sorted(BULLISH_LEXICON + BEARISH_LEXICON + PTT_SLANG_LEXICON, key=lambda x: len(x[0]), reverse=True)


def detect_topics(title: str, summary: str) -> List[str]:
    text = f"{title} {summary}"
    matched = []
    for key, _label, kws in TOPIC_RULES:
        if any(kw.lower() in text.lower() for kw in kws):
            matched.append(key)
    return matched


def score_text(title: str, summary: str = "", lexicon: List[Tuple[str, float]] = ALL_LEXICON) -> Tuple[float, List[Tuple[str, float]]]:
    score = 0.0
    matched_tags: List[Tuple[str, float]] = []
    consumed_spans: List[Tuple[int, int]] = []

    def is_overlapping(start: int, end: int) -> bool:
        for s, e in consumed_spans:
            if not (end <= s or start >= e):
                return True
        return False

    for phrase, weight, tag in REVERSAL_RULES:
        idx = title.find(phrase)
        if idx != -1 and not is_overlapping(idx, idx + len(phrase)):
            score += weight
            matched_tags.append((tag, weight))
            consumed_spans.append((idx, idx + len(phrase)))

    for kw, weight in lexicon:
        idx = title.find(kw)
        if idx != -1 and not is_overlapping(idx, idx + len(kw)):
            prefix = title[max(0, idx - 2):idx]
            adj_weight = weight
            label = kw
            if any(neg in prefix for neg in ("不", "未", "非", "無")):
                if not kw.startswith(("不如", "不")):
                    adj_weight = -weight * 0.7
                    label = f"非{kw}"
            score += adj_weight
            matched_tags.append((label, adj_weight))
            consumed_spans.append((idx, idx + len(kw)))

    if summary and abs(score) < 1.5:
        summary_hits = 0
        for kw, weight in lexicon:
            if kw in summary and all(kw != t[0] for t in matched_tags):
                score += weight * 0.35
                matched_tags.append((kw, round(weight * 0.35, 2)))
                summary_hits += 1
                if summary_hits >= 3:
                    break

    for p in re.findall(r"(?:漲|飆|揚|增|升)[^\d]{0,3}(\d+(?:\.\d+)?)%", title):
        val = safe_float(p)
        score += 1.2 if val >= 5 else (0.6 if val >= 2 else 0.0)
    for p in re.findall(r"(?:跌|挫|崩|減|降)[^\d]{0,3}(\d+(?:\.\d+)?)%", title):
        val = safe_float(p)
        score -= 1.2 if val >= 5 else (0.6 if val >= 2 else 0.0)

    return score, matched_tags


def score_news_item(item: Dict[str, Any]) -> Dict[str, Any]:
    title = item["title"]
    summary = item.get("summary", "")
    score, matched_tags = score_text(title, summary, ALL_LEXICON)

    age_hours = max(0.0, (NOW_TW.timestamp() - item["publishedTs"]) / 3600.0)
    if age_hours <= 6:
        recency_weight = 1.3
    elif age_hours <= 18:
        recency_weight = 1.1
    elif age_hours <= 36:
        recency_weight = 0.9
    else:
        recency_weight = 0.65

    if score >= 2.6:
        sentiment, intensity = "bullish", "強利多"
    elif score >= 0.9:
        sentiment, intensity = "bullish", "偏多"
    elif score <= -2.6:
        sentiment, intensity = "bearish", "強利空"
    elif score <= -0.9:
        sentiment, intensity = "bearish", "偏空"
    else:
        sentiment, intensity = "neutral", "中性"

    matched_tags.sort(key=lambda x: abs(x[1]), reverse=True)
    if sentiment == "bullish":
        aligned = [t[0] for t in matched_tags if t[1] > 0]
        top_tags = aligned[:4] if aligned else [t[0] for t in matched_tags[:4]]
    elif sentiment == "bearish":
        aligned = [t[0] for t in matched_tags if t[1] < 0]
        top_tags = aligned[:4] if aligned else [t[0] for t in matched_tags[:4]]
    else:
        top_tags = [t[0] for t in matched_tags[:3]]

    return {
        "title": title,
        "summary": summary,
        "source": item["source"],
        "url": item["url"],
        "publishedAt": item["publishedAt"],
        "ageHours": round(age_hours, 1),
        "sentiment": sentiment,
        "intensity": intensity,
        "rawScore": round(score, 2),
        "score": round(clamp((score / 6.0) * 100.0, -100.0, 100.0), 1),
        "recencyWeight": recency_weight,
        "effectivePower": round(abs(score) * recency_weight, 3),
        "tags": top_tags,
        "topics": detect_topics(title, summary),
    }


def extract_hot_stocks_from_news(
    scored_news: List[Dict[str, Any]],
    stock_lookup: Dict[str, Dict[str, Any]],
) -> List[Dict[str, Any]]:
    # Build searchable candidate list: high-recognition stocks & ETFs + all TWSE 4-digit stocks (name len >= 2)
    # Exclude overly generic 2-char stock names that cause false positives in Chinese prose
    STOP_NAMES = {
        "統一", "中興", "大同", "冠軍", "大統", "台灣", "世紀", "聯邦", "第一", "合作",
        "開發", "遠東", "中華", "新光", "味全", "味王", "黑松", "大成", "全國", "巨大",
        "建國", "國建", "中工", "太設", "皇翔", "長虹", "興富", "榮運", "萬海", "陽明",
        "長榮", "華航", "台航", "台灣大", "中鋼", "台泥", "亞泥", "台塑", "南亞", "台化",
        "正新", "豐泰", "寶成", "宏碁", "華碩", "技嘉", "微星", "仁寶", "英業達", "廣達",
        "緯創", "鴻海", "台積電", "聯電", "聯發科", "日月光", "台達電", "光寶科", "國巨",
        "聯詠", "瑞昱", "世芯", "創意", "智邦", "奇鋐", "雙鴻", "台光電", "欣興", "南電",
        "景碩", "富邦金", "國泰金", "中信金", "兆豐金", "玉山金", "元大金", "凱基金", "永豐金",
        "台新金", "華南金", "第一金", "合庫金",
    }
    # Actually only exclude ambiguous common words, NOT famous stocks!
    AMBIGUOUS_WORDS = {
        "統一", "冠軍", "世紀", "第一", "合作", "開發", "遠東", "中華", "全國", "巨大",
        "建國", "大同", "中興", "大成", "黑松", "宏泰", "東元", "大亞", "正峰", "中視",
        "地球", "信義", "鄉林", "隆大", "皇普", "大將", "力山", "直得", "高力", "中砂",
        "精誠", "零壹", "訊連", "宏達", "世界", "全新", "穩懋", "精測", "材料", "長興",
        "美時", "保瑞", "藥華", "大樹", "寶雅", "全家", "王品", "雄獅", "晶華", "雲品",
    }
    # Keep a curated whitelist of major TWSE stocks that even if 2 chars should match cleanly
    ALLOW_2CHAR = {
        "鴻海", "廣達", "緯創", "聯電", "長榮", "陽明", "萬海", "華航", "中鋼", "台塑",
        "南亞", "台化", "台泥", "華碩", "宏碁", "技嘉", "微星", "仁寶", "欣興", "國巨",
        "聯詠", "瑞昱", "世芯", "創意", "智邦", "奇鋐", "雙鴻", "南電", "景碩", "盟立",
        "麗臺", "環科", "富喬", "群創", "友達", "南茂", "京元", "漢唐", "亞翔", "川湖",
        "健策", "緯穎", "文曄", "大聯", "祥碩", "信驊", "力旺", "大立", "玉晶", "貿聯",
        "東陽", "裕隆", "和泰", "漢翔", "雷虎", "神達", "金寶", "泰金", "華通", "燿華",
        "金像", "臻鼎", "健鼎", "台燿", "聯茂", "波若", "上詮", "華星", "聯鈞", "矽統",
    }

    candidates: List[Tuple[str, str]] = []
    for code, info in stock_lookup.items():
        name = info["name"]
        clean_name = re.sub(r"-KY創?$", "", name).strip()
        if len(clean_name) >= 3 and clean_name not in AMBIGUOUS_WORDS:
            candidates.append((code, clean_name))
        elif len(clean_name) == 2 and clean_name in ALLOW_2CHAR:
            candidates.append((code, clean_name))

    # Add major Taiwan ETFs explicitly
    MAJOR_ETFS = [
        ("0050", "元大台灣50"), ("0056", "元大高股息"), ("00878", "國泰永續高股息"),
        ("00919", "群益台灣精選高息"), ("00929", "復華台灣科技優息"), ("00940", "元大台灣價值高息"),
        ("006208", "富邦台50"), ("00713", "元大台灣高息低波"), ("00915", "凱基優選高股息30"),
    ]

    mentions: Dict[str, Dict[str, Any]] = {}

    def record_mention(code: str, name: str, sentiment: str, power: float):
        if code not in mentions:
            q = stock_lookup.get(code, {})
            mentions[code] = {
                "code": code,
                "name": q.get("name") or name,
                "close": q.get("close"),
                "changePct": q.get("changePct"),
                "total": 0,
                "bullish": 0,
                "neutral": 0,
                "bearish": 0,
                "bullPower": 0.0,
                "bearPower": 0.0,
            }
        m = mentions[code]
        m["total"] += 1
        m[sentiment] += 1
        if sentiment == "bullish":
            m["bullPower"] += power
        elif sentiment == "bearish":
            m["bearPower"] += power

    for item in scored_news:
        text = f"{item['title']} {item.get('summary', '')}"
        hit_codes = set()

        # Match explicit 4-6 digit codes in parentheses or ETF codes like 00878, 00919
        for code_match in re.findall(r"(?:\(|（)(\d{4,6}[A-Z]?)(?:\)|）)", text):
            if code_match in stock_lookup:
                hit_codes.add((code_match, stock_lookup[code_match]["name"]))
        for etf_code, etf_name in MAJOR_ETFS:
            if etf_code in text:
                hit_codes.add((etf_code, etf_name))

        # Match stock names
        for code, cname in candidates:
            if cname in text:
                hit_codes.add((code, cname))

        for code, cname in hit_codes:
            record_mention(code, cname, item["sentiment"], item["effectivePower"])

    ranked = sorted(
        mentions.values(),
        key=lambda x: (x["total"], x["bullPower"] + x["bearPower"]),
        reverse=True,
    )[:10]

    for m in ranked:
        tot = max(1, m["total"])
        m["bullishPct"] = round(m["bullish"] / tot * 100, 1)
        m["bearishPct"] = round(m["bearish"] / tot * 100, 1)
        m["neutralPct"] = round(max(0.0, 100.0 - m["bullishPct"] - m["bearishPct"]), 1)
        m.pop("bullPower", None)
        m.pop("bearPower", None)

    return ranked


def analyze_news_sentiment(
    raw_news: List[Dict[str, Any]],
    stock_lookup: Dict[str, Dict[str, Any]],
) -> Dict[str, Any]:
    scored = [score_news_item(item) for item in raw_news]

    bullish = [n for n in scored if n["sentiment"] == "bullish"]
    bearish = [n for n in scored if n["sentiment"] == "bearish"]
    neutral = [n for n in scored if n["sentiment"] == "neutral"]

    total_count = len(scored)
    if total_count == 0:
        return {
            "score": 50.0,
            "totalCount": 0,
            "counts": {"bullish": 0, "neutral": 0, "bearish": 0},
            "countShare": {"bullishPct": 0.0, "neutralPct": 100.0, "bearishPct": 0.0},
            "weightedShare": {"bullishPct": 50.0, "neutralPct": 0.0, "bearishPct": 50.0},
            "netSentimentPct": 0.0,
            "topBullishKeywords": [],
            "topBearishKeywords": [],
            "topics": [],
            "hotStocks": [],
            "bullishList": [],
            "bearishList": [],
            "neutralList": [],
            "allNews": [],
        }

    bullish_count_pct = round(len(bullish) / total_count * 100, 1)
    bearish_count_pct = round(len(bearish) / total_count * 100, 1)
    neutral_count_pct = round(max(0.0, 100.0 - bullish_count_pct - bearish_count_pct), 1)

    bull_power = sum(n["effectivePower"] for n in bullish)
    bear_power = sum(n["effectivePower"] for n in bearish)
    neut_power = sum(0.65 * n["recencyWeight"] for n in neutral)
    total_power = bull_power + bear_power + neut_power

    w_bull_pct = round(bull_power / total_power * 100, 1) if total_power > 0 else 0.0
    w_bear_pct = round(bear_power / total_power * 100, 1) if total_power > 0 else 0.0
    w_neut_pct = round(max(0.0, 100.0 - w_bull_pct - w_bear_pct), 1)

    denom = bull_power + bear_power + 0.35 * neut_power
    net_ratio = (bull_power - bear_power) / denom if denom > 0 else 0.0
    news_score = round(clamp(50.0 + net_ratio * 50.0, 5.0, 95.0), 1)
    net_sentiment_pct = round(w_bull_pct - w_bear_pct, 1)

    directional_power = bull_power + bear_power
    for n in scored:
        if n["sentiment"] == "bullish" and bull_power > 0:
            n["sideSharePct"] = round(n["effectivePower"] / bull_power * 100, 1)
            n["overallSentimentSharePct"] = round(n["effectivePower"] / directional_power * 100, 1) if directional_power > 0 else 0.0
        elif n["sentiment"] == "bearish" and bear_power > 0:
            n["sideSharePct"] = round(n["effectivePower"] / bear_power * 100, 1)
            n["overallSentimentSharePct"] = round(n["effectivePower"] / directional_power * 100, 1) if directional_power > 0 else 0.0
        else:
            n["sideSharePct"] = 0.0
            n["overallSentimentSharePct"] = 0.0

    bullish.sort(key=lambda x: (x["effectivePower"], -x["ageHours"]), reverse=True)
    bearish.sort(key=lambda x: (x["effectivePower"], -x["ageHours"]), reverse=True)
    neutral.sort(key=lambda x: x["ageHours"])

    def count_keywords(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        freq: Dict[str, int] = {}
        for it in items:
            for tag in it["tags"]:
                freq[tag] = freq.get(tag, 0) + 1
        ranked = sorted(freq.items(), key=lambda x: x[1], reverse=True)[:8]
        return [{"keyword": k, "count": c} for k, c in ranked]

    # Topic breakdown
    topics_summary = []
    for key, label, _kws in TOPIC_RULES:
        t_items = [n for n in scored if key in n.get("topics", [])]
        t_tot = len(t_items)
        t_bull = sum(1 for n in t_items if n["sentiment"] == "bullish")
        t_bear = sum(1 for n in t_items if n["sentiment"] == "bearish")
        t_neut = t_tot - t_bull - t_bear
        topics_summary.append({
            "key": key,
            "name": label,
            "total": t_tot,
            "bullish": t_bull,
            "neutral": t_neut,
            "bearish": t_bear,
            "bullishPct": round(t_bull / t_tot * 100, 1) if t_tot > 0 else 0.0,
            "neutralPct": round(t_neut / t_tot * 100, 1) if t_tot > 0 else 0.0,
            "bearishPct": round(t_bear / t_tot * 100, 1) if t_tot > 0 else 0.0,
        })
    topics_summary.sort(key=lambda x: x["total"], reverse=True)

    hot_stocks = extract_hot_stocks_from_news(scored, stock_lookup)

    return {
        "score": news_score,
        "totalCount": total_count,
        "counts": {"bullish": len(bullish), "neutral": len(neutral), "bearish": len(bearish)},
        "countShare": {"bullishPct": bullish_count_pct, "neutralPct": neutral_count_pct, "bearishPct": bearish_count_pct},
        "weightedShare": {"bullishPct": w_bull_pct, "neutralPct": w_neut_pct, "bearishPct": w_bear_pct},
        "netSentimentPct": net_sentiment_pct,
        "topBullishKeywords": count_keywords(bullish),
        "topBearishKeywords": count_keywords(bearish),
        "topics": topics_summary,
        "hotStocks": hot_stocks,
        "bullishList": bullish[:30],
        "bearishList": bearish[:30],
        "neutralList": neutral[:18],
        "allNews": scored[:90],
    }


# ---------------------------------------------------------------------------
# 6. PTT Stock Board Retail Sentiment Scraper
# ---------------------------------------------------------------------------

def parse_ptt_push(push_str: str) -> int:
    s = clean_html_text(push_str)
    if not s:
        return 0
    if s == "爆":
        return 100
    if s == "XX":
        return -100
    if s.startswith("X"):
        d = safe_float(s[1:], 1.0)
        return int(-d * 10)
    return int(safe_float(s, 0.0))


def fetch_ptt_stock(pages: int = 4) -> Tuple[Dict[str, Any], str]:
    base = "https://www.ptt.cc"
    url = f"{base}/bbs/Stock/index.html"
    headers = {"Cookie": "over18=1"}
    posts: List[Dict[str, Any]] = []
    seen_urls = set()

    try:
        for _ in range(pages):
            html_doc = http_get_text(url, timeout=15, headers=headers)
            # Split out pinned announcements below r-list-sep on the first page
            main_part = html_doc.split('<div class="r-list-sep">')[0]
            blocks = re.findall(r'<div class="r-ent">(.*?)<div class="mark">', main_part, re.S)
            for b in blocks:
                link_m = re.search(r'<div class="title">.*?<a href="([^"]+)">(.*?)</a>', b, re.S)
                if not link_m:
                    continue
                href, raw_title = link_m.group(1), clean_html_text(link_m.group(2))
                if not raw_title or raw_title.startswith("Re:") and len(raw_title) < 8:
                    continue
                if "[公告]" in raw_title or "閒聊" in raw_title:
                    continue
                full_url = base + href
                if full_url in seen_urls:
                    continue
                seen_urls.add(full_url)

                push_m = re.search(r'<div class="nrec">(.*?)</div>', b, re.S)
                push_raw = clean_html_text(push_m.group(1)) if push_m else ""
                push_num = parse_ptt_push(push_raw)

                date_m = re.search(r'<div class="date">(.*?)</div>', b, re.S)
                date_str = clean_html_text(date_m.group(1)) if date_m else ""

                cat_m = re.match(r"^(?:Re:\s*)?\[([^\]]+)\]", raw_title)
                category = cat_m.group(1) if cat_m else "討論"

                raw_score, matched = score_text(raw_title, "", PTT_COMBINED_LEXICON)
                # Boost by push heat (爆文 = 2.0x, >30推 = 1.4x)
                heat_weight = 2.0 if push_num >= 99 else (1.45 if push_num >= 30 else (1.15 if push_num >= 10 else 0.85))
                if push_num <= -20:
                    raw_score -= 0.8  # Heavy X-push generally reflects negativity/backlash

                if raw_score >= 0.9:
                    sent, intensity = "bullish", "偏多熱議" if push_num >= 30 else "偏多"
                elif raw_score <= -0.9:
                    sent, intensity = "bearish", "偏空熱議" if push_num >= 30 else "偏空"
                else:
                    sent, intensity = "neutral", "中性討論"

                matched.sort(key=lambda x: abs(x[1]), reverse=True)
                posts.append({
                    "title": raw_title,
                    "url": full_url,
                    "pushRaw": push_raw or "0",
                    "pushNum": push_num,
                    "date": date_str,
                    "category": category,
                    "sentiment": sent,
                    "intensity": intensity,
                    "rawScore": round(raw_score, 2),
                    "power": round(abs(raw_score) * heat_weight, 2),
                    "tags": [t[0] for t in matched[:3]],
                })

            prev_m = re.search(r'<a class="btn wide" href="([^"]+)">&lsaquo; 上頁</a>', html_doc)
            if not prev_m:
                break
            url = base + prev_m.group(1)
    except Exception as e:
        print(f"[警告] PTT Stock 抓取異常: {e}")

    total = len(posts)
    if total == 0:
        return {
            "score": 50.0,
            "totalPosts": 0,
            "boomCount": 0,
            "counts": {"bullish": 0, "neutral": 0, "bearish": 0},
            "share": {"bullishPct": 0.0, "neutralPct": 100.0, "bearishPct": 0.0},
            "hotPosts": [],
        }, "FAIL"

    bull_posts = [p for p in posts if p["sentiment"] == "bullish"]
    bear_posts = [p for p in posts if p["sentiment"] == "bearish"]
    neut_posts = [p for p in posts if p["sentiment"] == "neutral"]
    boom_count = sum(1 for p in posts if p["pushNum"] >= 99)

    bull_w = sum(p["power"] for p in bull_posts)
    bear_w = sum(p["power"] for p in bear_posts)
    neut_w = sum(0.55 for _ in neut_posts)
    tot_w = bull_w + bear_w + neut_w

    b_pct = round(bull_w / tot_w * 100, 1) if tot_w > 0 else 0.0
    r_pct = round(bear_w / tot_w * 100, 1) if tot_w > 0 else 0.0
    n_pct = round(max(0.0, 100.0 - b_pct - r_pct), 1)

    denom = bull_w + bear_w + 0.3 * neut_w
    ptt_score = round(clamp(50.0 + ((bull_w - bear_w) / denom) * 50.0, 8.0, 92.0), 1) if denom > 0 else 50.0

    # Top hot posts sorted by push heat then sentiment power
    hot_posts = sorted(posts, key=lambda x: (x["pushNum"], x["power"]), reverse=True)[:12]

    return {
        "score": ptt_score,
        "totalPosts": total,
        "boomCount": boom_count,
        "counts": {"bullish": len(bull_posts), "neutral": len(neut_posts), "bearish": len(bear_posts)},
        "share": {"bullishPct": b_pct, "neutralPct": n_pct, "bearishPct": r_pct},
        "hotPosts": hot_posts,
    }, f"OK ({total} 篇 · 爆文 {boom_count})"


# ---------------------------------------------------------------------------
# 6B. FinGPT-Style Gemini LLM Semantic Sentiment Engine (Zero-Dep REST API)
# ---------------------------------------------------------------------------

def discover_gemini_flash_models(api_key: str) -> List[str]:
    """
    Dynamically discover the newest available Gemini Flash / Lite text models for this API key,
    putting optional GEMINI_MODEL override first, followed by highest-version Flash models and
    reliable Lite fallbacks.
    """
    ordered: List[str] = []
    seen = set()

    def add_model(m: str) -> None:
        m = (m or "").strip().replace("models/", "")
        if m and m not in seen:
            seen.add(m)
            ordered.append(m)

    env_model = os.environ.get("GEMINI_MODEL", "").strip()
    if env_model:
        add_model(env_model)

    # 1. Dynamically query available models on this key so newest generations are picked automatically
    exclude_tokens = ("tts", "image", "imagen", "veo", "embedding", "aqa", "audio", "robotics", "computer-use", "live")
    try:
        listing = http_get_json(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={urllib.parse.quote(api_key)}",
            timeout=12,
        )
        discovered: List[Tuple[Tuple[int, int, int, int], str]] = []
        for m in listing.get("models", []) or []:
            name = str(m.get("name", "")).replace("models/", "")
            low = name.lower()
            methods = m.get("supportedGenerationMethods", []) or []
            if "generateContent" not in methods:
                continue
            if any(tok in low for tok in exclude_tokens):
                continue
            # Prioritize Flash & Lite families (fast, generous free tier)
            if "flash" not in low and "lite" not in low:
                continue
            ver_m = re.search(r"gemini-(\d+)(?:\.(\d+))?", low)
            major = int(ver_m.group(1)) if ver_m else 0
            minor = int(ver_m.group(2)) if (ver_m and ver_m.group(2)) else 0
            is_not_lite = 0 if "lite" in low else 1
            is_stable = 0 if ("exp" in low or "preview" in low or "latest" in low) else 1
            discovered.append(((major, minor, is_not_lite, is_stable), name))

        # Sort highest version first, standard flash before flash-lite, stable before preview
        discovered.sort(key=lambda x: x[0], reverse=True)
        for _rank, name in discovered:
            add_model(name)
    except Exception as e:
        print(f"[警告] Gemini 動態模型清單查詢失敗，改用內建優先順序: {e}")

    # 2. Static fallback candidates (newest first)
    for fallback in (
        "gemini-3.5-flash",
        "gemini-3.5-flash-lite",
        "gemini-3-flash",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-2.0-flash",
    ):
        add_model(fallback)

    return ordered


def extract_json_object(raw_text: str) -> Dict[str, Any]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            return json.loads(m.group(0))
        raise


def recompute_news_aggregates(
    scored: List[Dict[str, Any]],
    stock_lookup: Dict[str, Dict[str, Any]],
    use_event_dedup: bool = False,
) -> Dict[str, Any]:
    total_count = len(scored)
    if total_count == 0:
        return {
            "score": 50.0,
            "totalCount": 0,
            "counts": {"bullish": 0, "neutral": 0, "bearish": 0},
            "countShare": {"bullishPct": 0.0, "neutralPct": 100.0, "bearishPct": 0.0},
            "weightedShare": {"bullishPct": 50.0, "neutralPct": 0.0, "bearishPct": 50.0},
            "netSentimentPct": 0.0,
            "topBullishKeywords": [],
            "topBearishKeywords": [],
            "topics": [],
            "hotStocks": [],
            "bullishList": [],
            "bearishList": [],
            "neutralList": [],
            "allNews": [],
            "dedupedEventsCount": 0,
        }

    # Optional event-group deduplication weighting (prevents 5 outlets copying 1 headline from inflating share 5x)
    group_counts: Dict[str, int] = {}
    if use_event_dedup:
        for n in scored:
            g = (n.get("eventGroup") or "").strip().lower()
            if g:
                group_counts[g] = group_counts.get(g, 0) + 1

    scope_mult_map = {"大盤級": 1.70, "產業級": 1.20, "個股級": 0.72}
    for n in scored:
        if use_event_dedup and n.get("aiRated"):
            scope_w = scope_mult_map.get(n.get("scope", "個股級"), 1.0)
            g = (n.get("eventGroup") or "").strip().lower()
            dedup_w = 1.0 / math.sqrt(group_counts[g]) if (g and group_counts.get(g, 1) > 1) else 1.0
            base_mag = abs(safe_float(n.get("score"), 0.0)) / 18.0
            n["effectivePower"] = round(max(0.15, base_mag) * n.get("recencyWeight", 1.0) * scope_w * dedup_w, 3)

    bullish = [n for n in scored if n["sentiment"] == "bullish"]
    bearish = [n for n in scored if n["sentiment"] == "bearish"]
    neutral = [n for n in scored if n["sentiment"] == "neutral"]

    bullish_count_pct = round(len(bullish) / total_count * 100, 1)
    bearish_count_pct = round(len(bearish) / total_count * 100, 1)
    neutral_count_pct = round(max(0.0, 100.0 - bullish_count_pct - bearish_count_pct), 1)

    bull_power = sum(n["effectivePower"] for n in bullish)
    bear_power = sum(n["effectivePower"] for n in bearish)
    neut_power = sum(0.65 * n.get("recencyWeight", 1.0) for n in neutral)
    total_power = bull_power + bear_power + neut_power

    w_bull_pct = round(bull_power / total_power * 100, 1) if total_power > 0 else 0.0
    w_bear_pct = round(bear_power / total_power * 100, 1) if total_power > 0 else 0.0
    w_neut_pct = round(max(0.0, 100.0 - w_bull_pct - w_bear_pct), 1)

    denom = bull_power + bear_power + 0.35 * neut_power
    net_ratio = (bull_power - bear_power) / denom if denom > 0 else 0.0
    news_score = round(clamp(50.0 + net_ratio * 50.0, 5.0, 95.0), 1)
    net_sentiment_pct = round(w_bull_pct - w_bear_pct, 1)

    directional_power = bull_power + bear_power
    for n in scored:
        if n["sentiment"] == "bullish" and bull_power > 0:
            n["sideSharePct"] = round(n["effectivePower"] / bull_power * 100, 1)
            n["overallSentimentSharePct"] = round(n["effectivePower"] / directional_power * 100, 1) if directional_power > 0 else 0.0
        elif n["sentiment"] == "bearish" and bear_power > 0:
            n["sideSharePct"] = round(n["effectivePower"] / bear_power * 100, 1)
            n["overallSentimentSharePct"] = round(n["effectivePower"] / directional_power * 100, 1) if directional_power > 0 else 0.0
        else:
            n["sideSharePct"] = 0.0
            n["overallSentimentSharePct"] = 0.0

    bullish.sort(key=lambda x: (x["effectivePower"], -x.get("ageHours", 0.0)), reverse=True)
    bearish.sort(key=lambda x: (x["effectivePower"], -x.get("ageHours", 0.0)), reverse=True)
    neutral.sort(key=lambda x: x.get("ageHours", 0.0))

    def count_keywords(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        freq: Dict[str, int] = {}
        for it in items:
            for tag in it.get("tags", []):
                freq[tag] = freq.get(tag, 0) + 1
        ranked = sorted(freq.items(), key=lambda x: x[1], reverse=True)[:8]
        return [{"keyword": k, "count": c} for k, c in ranked]

    topics_summary = []
    for key, label, _kws in TOPIC_RULES:
        t_items = [n for n in scored if key in n.get("topics", [])]
        t_tot = len(t_items)
        t_bull = sum(1 for n in t_items if n["sentiment"] == "bullish")
        t_bear = sum(1 for n in t_items if n["sentiment"] == "bearish")
        t_neut = t_tot - t_bull - t_bear
        topics_summary.append({
            "key": key,
            "name": label,
            "total": t_tot,
            "bullish": t_bull,
            "neutral": t_neut,
            "bearish": t_bear,
            "bullishPct": round(t_bull / t_tot * 100, 1) if t_tot > 0 else 0.0,
            "neutralPct": round(t_neut / t_tot * 100, 1) if t_tot > 0 else 0.0,
            "bearishPct": round(t_bear / t_tot * 100, 1) if t_tot > 0 else 0.0,
        })
    topics_summary.sort(key=lambda x: x["total"], reverse=True)

    hot_stocks = extract_hot_stocks_from_news(scored, stock_lookup)

    return {
        "score": news_score,
        "totalCount": total_count,
        "counts": {"bullish": len(bullish), "neutral": len(neutral), "bearish": len(bearish)},
        "countShare": {"bullishPct": bullish_count_pct, "neutralPct": neutral_count_pct, "bearishPct": bearish_count_pct},
        "weightedShare": {"bullishPct": w_bull_pct, "neutralPct": w_neut_pct, "bearishPct": w_bear_pct},
        "netSentimentPct": net_sentiment_pct,
        "topBullishKeywords": count_keywords(bullish),
        "topBearishKeywords": count_keywords(bearish),
        "topics": topics_summary,
        "hotStocks": hot_stocks,
        "bullishList": bullish[:30],
        "bearishList": bearish[:30],
        "neutralList": neutral[:18],
        "allNews": scored[:90],
        "dedupedEventsCount": sum(1 for c in group_counts.values() if c > 1),
    }


def enrich_with_gemini_fingpt(
    news_info: Dict[str, Any],
    ptt_info: Dict[str, Any],
    stock_lookup: Dict[str, Dict[str, Any]],
    market_context: Dict[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], str]:
    """
    FinGPT-inspired semantic sentiment analysis via Gemini Flash REST API.
    Falls back cleanly to lexicon engine if GEMINI_API_KEY is unset or call fails.
    """
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return news_info, ptt_info, {
            "enabled": False,
            "engine": "lexicon",
            "model": None,
            "marketRegime": None,
            "aiSummary": None,
            "pttInsight": None,
            "pttMoodLabel": None,
            "sarcasmDetectedCount": 0,
            "dedupedEventsCount": 0,
            "ratedNewsCount": 0,
            "keyDrivers": [],
        }, "未設定 GEMINI_API_KEY（使用規則詞典）"

    all_news = news_info.get("allNews", [])
    hot_ptt = ptt_info.get("hotPosts", [])
    if not all_news:
        return news_info, ptt_info, {"enabled": False, "engine": "lexicon", "keyDrivers": []}, "無新聞可分析"

    # Select up to 65 freshest news items for single-call batch semantic scoring
    batch_news = all_news[:65]
    news_lines = [
        f"{idx}|[{n.get('source', '')}] {n.get('title', '')}"
        for idx, n in enumerate(batch_news)
    ]
    ptt_lines = [
        f"{idx}|[推:{p.get('pushRaw', '0')}] {p.get('title', '')}"
        for idx, p in enumerate(hot_ptt[:12])
    ]

    prompt = f"""你是台灣大型投信的資深量化分析師，請參考 FinGPT 金融情感評分標準，針對以下台灣股市即時新聞與 PTT 股版熱門貼文進行語意級多空判讀，並回傳**嚴格合法 JSON**（不要加任何說明文字）。

【今日市場硬數據背景】
{json.dumps(market_context, ensure_ascii=False)}

【即時財經新聞清單（格式：id|[來源] 標題）】
{chr(10).join(news_lines)}

【PTT Stock 股版熱門貼文（格式：id|[推數] 標題）】
{chr(10).join(ptt_lines)}

【評分原則（務必嚴格過濾軟文與樂觀偏差）】
1. 真正理解台股語境、轉折詞與主客體（例如「台積電創高但傳產疲軟」對大盤仍偏多；「利空出盡」偏多；「開高走低吐回千點漲幅」為大盤級強利空）。
2. **嚴格過濾媒體樂觀偏差與業配軟文（極重要）**：
   - 投顧／名嘴喊進文、理財教學文（如「鎖定被錯殺飆股」「現在逢低買進是明智之舉」「專家曝3買法」「這幾檔上看」）、展會活動公關新聞（如「科技展十週年」「推新品牌」）、一般換股或配息提醒 ➔ **一律歸為 `neutral`（score 介於 -10 到 +10）且 `scope` 最多 `個股級`**，絕不可給「大盤級」利多高分！
   - 單一中小型公司的例行月營收公告，除非引發整個族群共振，否則 `scope` 一律為 `個股級`，不可標為 `大盤級`。
3. **重視實質系統性風險**：大盤單日收黑重挫、劇烈震盪翻黑、外資期貨空單創高、選擇權避險升溫、通膨／升息／關稅／地緣政治風險 ➔ 務必給予 `大盤級` 實質負分（-55 到 -95）。
4. 將重複報導同一事件的新聞給予相同的簡短 `eventGroup`（4~10字），讓系統自動去重防灌票；獨立事件可留空字串。
5. 區分 `scope`：「大盤級」（實質影響加權指數、總經、外資大盤期現貨、台積電等權值核心）、「產業級」（影響特定族群基本面）、「個股級」（僅限單一公司或一般評論）。
6. PTT 貼文請特別辨識台灣股版反串文化（例如「穩了」「睡公園」「丸子」「數錢」「空蛙/多蛙」反諷），標記 `isSarcasm: true/false` 並給出真實散戶情緒分數。
7. 請為每則新聞輸出 `sentiment`（"bullish" / "neutral" / "bearish"）、`score`（-100 到 +100 整數，中性介於 -15 到 +15）、`scope`、`eventGroup`、`reason`（12字內精簡理由）。

【必須輸出的 JSON 結構】
{{
  "marketRegime": "4~10字盤勢定調（如：權值領軍偏多震盪）",
  "aiSummary": "2~3句繁體中文機構級盤勢歸因摘要，指出今日核心利多、主要風險，以及新聞情緒與法人籌碼／PTT散戶的背離或共振意義",
  "keyDrivers": [
    {{
      "event": "合併重複新聞後的單一核心事件名稱（15字內）",
      "polarity": "bullish 或 bearish 或 neutral",
      "scope": "大盤級 或 產業級 或 個股級",
      "impact": 1到10整數,
      "reason": "25字內說明此事件對台股情緒的實質影響"
    }}
  ],
  "newsRatings": [
    {{
      "id": 0,
      "sentiment": "bullish 或 neutral 或 bearish",
      "score": 65,
      "scope": "大盤級 或 產業級 或 個股級",
      "eventGroup": "簡短事件名或空字串",
      "reason": "12字內判定理由"
    }}
  ],
  "pttAnalysis": {{
    "retailMoodScore": 0到100數值,
    "moodLabel": "4~8字散戶心態標籤（如：半信半疑觀望）",
    "summary": "一句話解讀PTT散戶真實情緒與是否出現反串/FOMO/恐慌",
    "postRatings": [
      {{
        "id": 0,
        "sentiment": "bullish 或 neutral 或 bearish",
        "isSarcasm": false,
        "intensity": "偏多熱議 或 偏空熱議 或 反串偏空 或 反串偏多 或 中性討論"
      }}
    ]
  }}
}}
請確保 `keyDrivers` 產出 4~6 個今日最重要事件，`newsRatings` 涵蓋所有新聞 id，`postRatings` 涵蓋所有 PTT id。"""

    models = discover_gemini_flash_models(api_key)
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.15,
            "responseMimeType": "application/json",
        },
    }

    ai_json = None
    used_model = None
    last_err = None

    for model_name in models[:6]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={urllib.parse.quote(api_key)}"
        stop_all = False
        # Retry transient 503/500/timeout once after 3.5s before stepping down to next fallback model
        for attempt in range(2):
            try:
                resp = http_post_json(url, payload, timeout=60)
                candidates = resp.get("candidates") or []
                if not candidates:
                    raise RuntimeError("Gemini 回傳空 candidates")
                parts = candidates[0].get("content", {}).get("parts", [])
                raw_text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
                ai_json = extract_json_object(raw_text)
                used_model = model_name
                break
            except urllib.error.HTTPError as he:
                last_err = f"HTTP {he.code} ({model_name})"
                print(f"[警告] Gemini {model_name} 第 {attempt + 1} 次失敗: {last_err}")
                if he.code in (401, 403):
                    stop_all = True
                    break
                if he.code in (500, 503) and attempt == 0:
                    time.sleep(3.5)
                    continue
                # For 404 (not found) or 429 (quota on this model), step directly to next candidate model
                break
            except Exception as e:
                last_err = f"{model_name}: {e}"
                print(f"[警告] Gemini {model_name} 第 {attempt + 1} 次失敗: {e}")
                if attempt == 0:
                    time.sleep(2.5)
                    continue
                break
        if ai_json or stop_all:
            break

    if not ai_json or not used_model:
        return news_info, ptt_info, {
            "enabled": False,
            "engine": "lexicon_fallback",
            "model": None,
            "error": str(last_err or "unknown"),
            "keyDrivers": [],
        }, f"備援詞典（Gemini 失敗: {last_err}）"

    # --- Apply Gemini ratings to news items ---
    rating_map: Dict[int, Dict[str, Any]] = {}
    for r in ai_json.get("newsRatings", []) or []:
        if isinstance(r, dict) and isinstance(r.get("id"), int):
            rating_map[r["id"]] = r

    rated_count = 0
    for idx, n in enumerate(batch_news):
        r = rating_map.get(idx)
        if not r:
            continue
        sent = str(r.get("sentiment", "")).lower().strip()
        if sent not in ("bullish", "neutral", "bearish"):
            continue
        sc = clamp(safe_float(r.get("score"), 0.0), -100.0, 100.0)
        scope = str(r.get("scope", "個股級")).strip()
        if scope not in ("大盤級", "產業級", "個股級"):
            scope = "個股級"

        if sent == "bullish":
            intensity = "強利多" if sc >= 58 else "偏多"
        elif sent == "bearish":
            intensity = "強利空" if sc <= -58 else "偏空"
        else:
            intensity = "中性"

        n["sentiment"] = sent
        n["score"] = round(sc, 1)
        n["intensity"] = intensity
        n["scope"] = scope
        n["eventGroup"] = str(r.get("eventGroup", "") or "").strip()[:24]
        n["aiReason"] = str(r.get("reason", "") or "").strip()[:48]
        n["aiRated"] = True
        rated_count += 1

    upgraded_news = recompute_news_aggregates(all_news, stock_lookup, use_event_dedup=True)

    # --- Apply Gemini PTT analysis ---
    ptt_ai = ai_json.get("pttAnalysis") or {}
    sarcasm_count = 0
    if isinstance(ptt_ai, dict):
        ai_ptt_score = ptt_ai.get("retailMoodScore")
        if isinstance(ai_ptt_score, (int, float)):
            ptt_info["score"] = round(clamp(float(ai_ptt_score), 5.0, 95.0), 1)
        ptt_info["aiMoodLabel"] = str(ptt_ai.get("moodLabel", "") or "").strip()
        ptt_info["aiSummary"] = str(ptt_ai.get("summary", "") or "").strip()

        post_rmap = {
            r["id"]: r
            for r in (ptt_ai.get("postRatings") or [])
            if isinstance(r, dict) and isinstance(r.get("id"), int)
        }
        for idx, p in enumerate(hot_ptt[:12]):
            pr = post_rmap.get(idx)
            if not pr:
                continue
            ps = str(pr.get("sentiment", "")).lower().strip()
            if ps in ("bullish", "neutral", "bearish"):
                p["sentiment"] = ps
            if pr.get("intensity"):
                p["intensity"] = str(pr["intensity"]).strip()[:10]
            p["isSarcasm"] = bool(pr.get("isSarcasm", False))
            if p["isSarcasm"]:
                sarcasm_count += 1

    # Sanitize keyDrivers
    key_drivers = []
    for kd in (ai_json.get("keyDrivers") or [])[:6]:
        if not isinstance(kd, dict) or not kd.get("event"):
            continue
        pol = str(kd.get("polarity", "neutral")).lower().strip()
        if pol not in ("bullish", "bearish", "neutral"):
            pol = "neutral"
        key_drivers.append({
            "event": str(kd.get("event", "")).strip()[:36],
            "polarity": pol,
            "scope": str(kd.get("scope", "大盤級")).strip()[:6],
            "impact": int(clamp(safe_float(kd.get("impact"), 5.0), 1, 10)),
            "reason": str(kd.get("reason", "")).strip()[:80],
        })

    ai_analysis = {
        "enabled": True,
        "engine": "gemini-fingpt",
        "model": used_model,
        "marketRegime": str(ai_json.get("marketRegime", "") or "").strip()[:24],
        "aiSummary": str(ai_json.get("aiSummary", "") or "").strip(),
        "pttInsight": ptt_info.get("aiSummary") or "",
        "pttMoodLabel": ptt_info.get("aiMoodLabel") or "",
        "sarcasmDetectedCount": sarcasm_count,
        "dedupedEventsCount": upgraded_news.get("dedupedEventsCount", 0),
        "ratedNewsCount": rated_count,
        "keyDrivers": key_drivers,
    }
    return upgraded_news, ptt_info, ai_analysis, f"OK ({used_model} · {rated_count} 則語意評分)"


# ---------------------------------------------------------------------------
# 7. Hard Market Indicators (TAIEX, Breadth, Inst, Margin, Futures, PCR)
# ---------------------------------------------------------------------------

def score_taiex_momentum(taiex_rows: List[Dict[str, Any]]) -> Tuple[float, Dict[str, Any]]:
    if not taiex_rows:
        return 50.0, {
            "close": None, "change": 0.0, "changePct": 0.0,
            "ma20": None, "biasMa20Pct": 0.0, "return5dPct": 0.0,
            "intradayRange": 0.0, "closePosPct": 50.0,
            "date": NOW_TW.strftime("%Y-%m-%d"),
        }
    closes = [safe_float(r.get("close")) for r in taiex_rows if safe_float(r.get("close")) > 0]
    latest = taiex_rows[-1]
    latest_close = closes[-1]
    prev_close = closes[-2] if len(closes) >= 2 else latest_close
    change = round(latest_close - prev_close, 2)
    change_pct = round((change / prev_close * 100.0), 2) if prev_close > 0 else 0.0

    # Intraday K-bar position (detects sharp gap-up fade / long upper shadow reversal)
    day_high = safe_float(latest.get("max"), latest_close)
    day_low = safe_float(latest.get("min"), latest_close)
    intraday_range = round(max(0.0, day_high - day_low), 2)
    close_pos = ((latest_close - day_low) / (day_high - day_low)) if day_high > day_low else 0.5
    close_pos_pct = round(close_pos * 100.0, 1)

    ma20 = round(sum(closes[-20:]) / len(closes[-20:]), 2)
    bias_ma20_pct = round((latest_close - ma20) / ma20 * 100.0, 2) if ma20 > 0 else 0.0
    ref_5d = closes[-6] if len(closes) >= 6 else closes[0]
    ret_5d_pct = round((latest_close - ref_5d) / ref_5d * 100.0, 2) if ref_5d > 0 else 0.0

    # Calibrated responsive momentum: 35% today's return + 15% intraday close position + 30% MA20 bias + 20% 5d return
    s_day = clamp(50.0 + (change_pct / 2.2) * 40.0, 5.0, 95.0)
    s_bar = clamp(close_pos * 100.0, 10.0, 90.0)
    s_ma = clamp(50.0 + (bias_ma20_pct / 6.0) * 35.0, 5.0, 95.0)
    s_5d = clamp(50.0 + (ret_5d_pct / 6.0) * 32.0, 5.0, 95.0)

    # Extra penalty for violent intraday reversal (range > 2.2% of index & closed in bottom 35%)
    reversal_penalty = 8.0 if (latest_close > 0 and (intraday_range / latest_close) >= 0.022 and close_pos < 0.35) else 0.0

    score = round(clamp(0.35 * s_day + 0.15 * s_bar + 0.30 * s_ma + 0.20 * s_5d - reversal_penalty, 5.0, 95.0), 1)
    return score, {
        "close": round(latest_close, 2),
        "change": change,
        "changePct": change_pct,
        "ma20": ma20,
        "biasMa20Pct": bias_ma20_pct,
        "return5dPct": ret_5d_pct,
        "intradayRange": intraday_range,
        "closePosPct": close_pos_pct,
        "date": latest.get("date", NOW_TW.strftime("%Y-%m-%d")),
    }


def score_market_breadth(stock_rows: List[Dict[str, Any]]) -> Tuple[float, Dict[str, Any], Dict[str, Dict[str, Any]]]:
    adv = dec = flat = limit_up = limit_down = 0
    movers = []
    stock_lookup: Dict[str, Dict[str, Any]] = {}

    for r in stock_rows:
        code = str(r.get("Code", "")).strip()
        name = str(r.get("Name", "")).strip()
        close = safe_float(r.get("ClosingPrice"))
        change = safe_float(r.get("Change"))
        if close <= 0 or not code:
            continue
        prev = close - change
        pct = round((change / prev * 100.0), 2) if prev > 0 else 0.0

        # Store 4-digit common stocks & popular 00xxx ETFs in lookup for Watchlist & Hot Stocks
        if re.match(r"^\d{4}$", code) or re.match(r"^00\d{2,4}[A-Z]?$", code):
            stock_lookup[code] = {
                "name": name,
                "close": round(close, 2),
                "changePct": pct,
            }

        if not re.match(r"^\d{4}$", code):
            continue

        vol = safe_float(r.get("TradeVolume"))
        if change > 0:
            adv += 1
            if pct >= 9.4:
                limit_up += 1
        elif change < 0:
            dec += 1
            if pct <= -9.4:
                limit_down += 1
        else:
            flat += 1

        movers.append({
            "code": code,
            "name": name,
            "close": round(close, 2),
            "change": round(change, 2),
            "changePct": pct,
            "volumeLots": int(round(vol / 1000.0)),
        })

    active = adv + dec
    adv_ratio = (adv / active * 100.0) if active > 0 else 50.0
    limit_adj = clamp((limit_up - limit_down) * 0.6, -12.0, 12.0)
    score = round(clamp(adv_ratio + limit_adj, 5.0, 95.0), 1)

    return score, {
        "advancing": adv,
        "declining": dec,
        "unchanged": flat,
        "limitUp": limit_up,
        "limitDown": limit_down,
        "advanceRatioPct": round(adv_ratio, 1),
        "topGainers": sorted(movers, key=lambda x: (x["changePct"], x["volumeLots"]), reverse=True)[:6],
        "topLosers": sorted(movers, key=lambda x: (x["changePct"], -x["volumeLots"]))[:6],
    }, stock_lookup


def score_institutional(inst_rows: List[Dict[str, Any]]) -> Tuple[float, Dict[str, Any], Dict[str, float]]:
    by_date: Dict[str, Dict[str, float]] = {}
    for r in inst_rows:
        d = r.get("date")
        name = r.get("name", "")
        if not d or name == "total":
            continue
        net = safe_float(r.get("buy")) - safe_float(r.get("sell"))
        by_date.setdefault(d, {"foreign": 0.0, "trust": 0.0, "dealer": 0.0, "total": 0.0})
        if "Foreign" in name:
            by_date[d]["foreign"] += net
        elif "Investment_Trust" in name:
            by_date[d]["trust"] += net
        elif "Dealer" in name:
            by_date[d]["dealer"] += net
        by_date[d]["total"] += net

    dates = sorted(by_date.keys())
    daily_total_billion = {d: round(by_date[d]["total"] / 1e8, 2) for d in dates}
    if not dates:
        return 50.0, {
            "date": None, "latestForeignBillion": 0.0, "latestTrustBillion": 0.0,
            "latestDealerBillion": 0.0, "latestTotalBillion": 0.0, "sum5dTotalBillion": 0.0,
        }, daily_total_billion

    latest_d = dates[-1]
    latest = by_date[latest_d]
    latest_total_b = latest["total"] / 1e8
    sum_5d_billion = sum(by_date[d]["total"] for d in dates[-5:]) / 1e8
    # Blend today's spot flow (35%) with 5-day cumulative flow (65%) so sudden institutional turns reflect immediately
    s_1d = clamp(50.0 + (latest_total_b / 250.0) * 40.0, 5.0, 95.0)
    s_5d = clamp(50.0 + (sum_5d_billion / 750.0) * 42.0, 5.0, 95.0)
    score = round(clamp(0.35 * s_1d + 0.65 * s_5d, 5.0, 95.0), 1)
    return score, {
        "date": latest_d,
        "latestForeignBillion": round(latest["foreign"] / 1e8, 2),
        "latestTrustBillion": round(latest["trust"] / 1e8, 2),
        "latestDealerBillion": round(latest["dealer"] / 1e8, 2),
        "latestTotalBillion": round(latest["total"] / 1e8, 2),
        "sum5dTotalBillion": round(sum_5d_billion, 2),
    }, daily_total_billion


def parse_margin_data(margin_rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    money_rows = [r for r in margin_rows if r.get("name") == "MarginPurchaseMoney"]
    money_rows.sort(key=lambda x: x.get("date", ""))
    if not money_rows:
        return {"date": None, "balanceBillion": None, "changeBillion": None, "change5dBillion": None}
    latest = money_rows[-1]
    today_b = safe_float(latest.get("TodayBalance")) / 1e8
    yes_b = safe_float(latest.get("YesBalance")) / 1e8
    ref_5d_b = safe_float(money_rows[-6].get("TodayBalance")) / 1e8 if len(money_rows) >= 6 else safe_float(money_rows[0].get("TodayBalance")) / 1e8
    return {
        "date": latest.get("date"),
        "balanceBillion": round(today_b, 2),
        "changeBillion": round(today_b - yes_b, 2),
        "change5dBillion": round(today_b - ref_5d_b, 2),
    }


def parse_futures_chips(
    inst_fut_rows: List[Dict[str, Any]],
    daily_fut_rows: List[Dict[str, Any]],
) -> Dict[str, Any]:
    tx_foreign = tx_trust = tx_dealer = None
    mtx_inst_net = 0.0
    mtx_inst_found = False
    fut_date = None

    for r in inst_fut_rows:
        code = str(r.get("ContractCode", "")).strip()
        item = str(r.get("Item", "")).strip()
        net_oi = safe_float(r.get("OpenInterest(Net)"))
        if not fut_date and r.get("Date"):
            d_raw = re.sub(r"\D", "", str(r.get("Date")))
            if len(d_raw) == 8:
                fut_date = f"{d_raw[:4]}-{d_raw[4:6]}-{d_raw[6:8]}"

        if code == "臺股期貨":
            if "外資" in item:
                tx_foreign = int(round(net_oi))
            elif "投信" in item:
                tx_trust = int(round(net_oi))
            elif "自營" in item:
                tx_dealer = int(round(net_oi))
        elif code == "小型臺指期貨":
            if any(k in item for k in ("外資", "投信", "自營")):
                mtx_inst_net += net_oi
                mtx_inst_found = True

    # Total MTX open interest (Regular session, non-spread contracts)
    mtx_total_oi = 0
    for r in daily_fut_rows:
        if str(r.get("Contract", "")).strip() != "MTX":
            continue
        if str(r.get("TradingSession", "")).strip() != "一般":
            continue
        if "/" in str(r.get("ContractMonth(Week)", "")):
            continue
        mtx_total_oi += int(round(safe_float(r.get("OpenInterest"))))

    mtx_retail_net = int(round(-mtx_inst_net)) if mtx_inst_found else None
    mtx_retail_ratio = (
        round((mtx_retail_net / mtx_total_oi) * 100.0, 2)
        if (mtx_retail_net is not None and mtx_total_oi > 0)
        else None
    )

    # Contrarian interpretation of MTX retail ratio
    if mtx_retail_ratio is None:
        retail_signal = "尚無最新期交所數據"
    elif mtx_retail_ratio >= 15:
        retail_signal = "散戶偏多（反指標留意高檔震盪）"
    elif mtx_retail_ratio <= -15:
        retail_signal = "散戶偏空（反指標具備軋空力道）"
    else:
        retail_signal = "散戶多空力道相對平衡"

    return {
        "date": fut_date,
        "txForeignNetOi": tx_foreign,
        "txTrustNetOi": tx_trust,
        "txDealerNetOi": tx_dealer,
        "mtxTotalOi": mtx_total_oi if mtx_total_oi > 0 else None,
        "mtxRetailNetOi": mtx_retail_net,
        "mtxRetailRatioPct": mtx_retail_ratio,
        "retailSignal": retail_signal,
    }


def score_options_and_futures(
    pcr_rows: List[Dict[str, Any]],
    futures_info: Dict[str, Any],
) -> Tuple[float, Dict[str, Any], Dict[str, float]]:
    parsed: List[Tuple[str, float, float]] = []
    for r in pcr_rows:
        raw_d = str(r.get("Date", "")).strip()
        pcr_oi = safe_float(r.get("PutCallOIRatio%") or r.get("PutCallRatio"))
        pcr_vol = safe_float(r.get("PutCallVolumeRatio%") or r.get("PutCallVolumeRatio"))
        if not raw_d or pcr_oi <= 0:
            continue
        digits = re.sub(r"\D", "", raw_d)
        if len(digits) == 8:
            parsed.append((f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}", pcr_oi, pcr_vol))

    parsed.sort(key=lambda x: x[0])
    pcr_map = {d: val for d, val, _ in parsed}

    pcr_score = 50.0
    pcr_info: Dict[str, Any] = {"date": None, "oiPutCallRatio": None, "volPutCallRatio": None}
    if parsed:
        latest_d, oi_pcr, vol_pcr = parsed[-1]
        pcr_score = clamp(50.0 + ((oi_pcr - 100.0) / 35.0) * 40.0, 5.0, 95.0)
        pcr_info = {"date": latest_d, "oiPutCallRatio": round(oi_pcr, 2), "volPutCallRatio": round(vol_pcr, 2)}

    # Blend with Foreign TX Net OI (35%) & contrarian MTX Retail ratio (20%) & Options P/C (45%)
    parts = [pcr_score]
    weights = [0.45]
    if futures_info.get("txForeignNetOi") is not None:
        # Calibrated TX foreign net OI: -100,000 extreme hedging (~10), -40,000 cautious (~38), 0 bullish (~66)
        s_tx = clamp(66.0 + (futures_info["txForeignNetOi"] / 100000.0) * 56.0, 5.0, 95.0)
        parts.append(s_tx)
        weights.append(0.35)
    if futures_info.get("mtxRetailRatioPct") is not None:
        # Contrarian: negative retail ratio -> bullish (+), positive retail ratio -> bearish (-)
        s_retail = clamp(50.0 - (futures_info["mtxRetailRatioPct"] / 25.0) * 35.0, 8.0, 92.0)
        parts.append(s_retail)
        weights.append(0.20)

    blended = round(sum(p * w for p, w in zip(parts, weights)) / sum(weights), 1)
    return blended, pcr_info, pcr_map


def parse_sectors(mi_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    sectors = []
    wanted_keywords = (
        "半導體", "電子", "電腦及週邊", "光電", "通信網路", "金融保險",
        "航運", "電機機械", "鋼鐵", "生技醫療", "建材營造", "塑膠",
        "觀光餐旅", "貿易百貨", "汽車", "水泥",
    )
    seen = set()
    for r in mi_rows:
        name = str(r.get("指數", "")).strip()
        if not name or not name.endswith("類指數"):
            continue
        short = name.replace("類指數", "")
        if not any(k in short for k in wanted_keywords) or short in seen:
            continue
        seen.add(short)
        pct = safe_float(r.get("漲跌百分比") or r.get("漲跌百分比(%)"))
        direction = str(r.get("漲跌") or r.get("漲跌(+/-)") or "").strip()
        if direction == "-" and pct > 0:
            pct = -pct
        sectors.append({
            "name": short,
            "close": round(safe_float(r.get("收盤指數")), 2),
            "changePct": round(pct, 2),
        })
    sectors.sort(key=lambda x: x["changePct"], reverse=True)
    return sectors[:14]


def get_sentiment_label(score: float) -> Dict[str, str]:
    if score >= 75:
        return {"level": "extreme_greed", "label": "極度貪婪", "desc": "市場與新聞氣氛高度樂觀，留意短線過熱與追高風險"}
    if score >= 60:
        return {"level": "greed", "label": "偏多樂觀", "desc": "利多消息與資金動能佔上風，盤面維持偏多格局"}
    if score >= 45:
        return {"level": "neutral", "label": "中性觀望", "desc": "多空消息與籌碼力道拉鋸，市場等待下一個催化劑"}
    if score >= 28:
        return {"level": "fear", "label": "偏空警戒", "desc": "利空訊息與賣壓較重，投資人風險偏好轉趨保守"}
    return {"level": "extreme_fear", "label": "極度恐懼", "desc": "市場悲觀情緒濃厚，短線波動加劇但常伴隨反指標契機"}


# ---------------------------------------------------------------------------
# 8. History Series + 1-Year Extreme Sentiment Backtest
# ---------------------------------------------------------------------------

def build_history_and_backtest(
    taiex_rows: List[Dict[str, Any]],
    inst_map: Dict[str, float],
    pcr_map: Dict[str, float],
    today_composite: float,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    if not taiex_rows:
        return [], {"sampleDays": 0, "zones": []}

    closes = [safe_float(r.get("close")) for r in taiex_rows]
    full_series: List[Dict[str, Any]] = []

    for i in range(len(taiex_rows)):
        d = taiex_rows[i].get("date")
        c = closes[i]
        if not d or c <= 0:
            continue
        ma_slice = closes[max(0, i - 19):i + 1]
        ma20 = sum(ma_slice) / len(ma_slice)
        bias = (c - ma20) / ma20 * 100.0 if ma20 > 0 else 0.0
        s_mom = clamp(50.0 + (bias / 6.0) * 38.0, 8.0, 92.0)

        recent_dates = [taiex_rows[j].get("date") for j in range(max(0, i - 4), i + 1)]
        inst_5d = sum(inst_map.get(rd, 0.0) for rd in recent_dates)
        s_inst = clamp(50.0 + (inst_5d / 750.0) * 42.0, 8.0, 92.0)

        pcr_val = pcr_map.get(d)
        if pcr_val:
            s_pcr = clamp(50.0 + ((pcr_val - 100.0) / 35.0) * 40.0, 8.0, 92.0)
            hist_score = round(0.45 * s_mom + 0.35 * s_inst + 0.20 * s_pcr, 1)
        else:
            hist_score = round(0.55 * s_mom + 0.45 * s_inst, 1)

        full_series.append({
            "date": d,
            "taiex": round(c, 2),
            "sentiment": hist_score,
            "instBillion": inst_map.get(d, 0.0),
        })

    # Compute 1-year backtest (skip first 19 days for MA20 warmup, exclude last 20 days for forward 20d return)
    buckets = {
        "fear": {"key": "fear", "label": "恐懼區 (< 38分)", "r5": [], "r20": []},
        "neutral": {"key": "neutral", "label": "中性區 (38–62分)", "r5": [], "r20": []},
        "greed": {"key": "greed", "label": "樂觀區 (> 62分)", "r5": [], "r20": []},
    }
    n = len(full_series)
    for i in range(20, max(20, n - 5)):
        s = full_series[i]["sentiment"]
        c0 = full_series[i]["taiex"]
        if c0 <= 0:
            continue
        bkey = "fear" if s < 38 else ("greed" if s > 62 else "neutral")
        r5 = (full_series[i + 5]["taiex"] / c0 - 1.0) * 100.0
        buckets[bkey]["r5"].append(r5)
        if i + 20 < n:
            r20 = (full_series[i + 20]["taiex"] / c0 - 1.0) * 100.0
            buckets[bkey]["r20"].append(r20)

    def summarize_zone(b: Dict[str, Any]) -> Dict[str, Any]:
        r5, r20 = b["r5"], b["r20"]
        return {
            "key": b["key"],
            "label": b["label"],
            "days": len(r5),
            "avg5dPct": round(sum(r5) / len(r5), 2) if r5 else None,
            "win5dPct": round(sum(1 for x in r5 if x > 0) / len(r5) * 100, 1) if r5 else None,
            "avg20dPct": round(sum(r20) / len(r20), 2) if r20 else None,
            "win20dPct": round(sum(1 for x in r20 if x > 0) / len(r20) * 100, 1) if r20 else None,
        }

    backtest = {
        "periodStart": full_series[20]["date"] if n > 20 else (full_series[0]["date"] if n else None),
        "periodEnd": full_series[-1]["date"] if n else None,
        "sampleDays": max(0, n - 25),
        "zones": [summarize_zone(buckets["fear"]), summarize_zone(buckets["neutral"]), summarize_zone(buckets["greed"])],
    }

    # Keep latest 32 trading days for trend chart, setting today's point to live composite score
    recent_history = [dict(row) for row in full_series[-32:]]
    if recent_history:
        recent_history[-1]["sentiment"] = today_composite

    return recent_history, backtest


def compute_deltas(
    composite: float,
    news_bull_pct: float,
    history: List[Dict[str, Any]],
) -> Dict[str, Any]:
    prev_day_score = history[-2]["sentiment"] if len(history) >= 2 else None
    vs_prev_day = round(composite - prev_day_score, 1) if prev_day_score is not None else None

    vs_prev_bull_pct = None
    prev_snapshot_date = None
    if SNAPSHOT_PATH.exists():
        try:
            snap = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
            if snap.get("date") != NOW_TW.strftime("%Y-%m-%d"):
                if isinstance(snap.get("newsBullPct"), (int, float)):
                    vs_prev_bull_pct = round(news_bull_pct - float(snap["newsBullPct"]), 1)
                if isinstance(snap.get("compositeScore"), (int, float)):
                    vs_prev_day = round(composite - float(snap["compositeScore"]), 1)
                prev_snapshot_date = snap.get("date")
            else:
                # Same day: preserve stored previous-day baseline if present
                if isinstance(snap.get("prevDayNewsBullPct"), (int, float)):
                    vs_prev_bull_pct = round(news_bull_pct - float(snap["prevDayNewsBullPct"]), 1)
                prev_snapshot_date = snap.get("prevDayDate")
        except Exception:
            pass

    # Persist today's snapshot for tomorrow's comparison
    try:
        prev_snap = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8")) if SNAPSHOT_PATH.exists() else {}
        new_snap = {
            "date": NOW_TW.strftime("%Y-%m-%d"),
            "compositeScore": composite,
            "newsBullPct": news_bull_pct,
            "prevDayDate": prev_snap.get("date") if prev_snap.get("date") != NOW_TW.strftime("%Y-%m-%d") else prev_snap.get("prevDayDate"),
            "prevDayNewsBullPct": prev_snap.get("newsBullPct") if prev_snap.get("date") != NOW_TW.strftime("%Y-%m-%d") else prev_snap.get("prevDayNewsBullPct"),
        }
        SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT_PATH.write_text(json.dumps(new_snap, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass

    return {
        "scoreVsPrevDay": vs_prev_day,
        "newsBullPctVsPrevDay": vs_prev_bull_pct,
        "prevSnapshotDate": prev_snapshot_date,
    }


def build_daily_summary(
    composite: float,
    label_info: Dict[str, str],
    taiex_info: Dict[str, Any],
    news_info: Dict[str, Any],
    ptt_info: Dict[str, Any],
    inst_info: Dict[str, Any],
    futures_info: Dict[str, Any],
) -> str:
    parts = []
    if taiex_info.get("close"):
        sign = "+" if taiex_info["change"] >= 0 else ""
        parts.append(f"加權指數收 {taiex_info['close']:,.2f}（{sign}{taiex_info['change']:.2f} / {sign}{taiex_info['changePct']:.2f}%）")
    ws = news_info["weightedShare"]
    parts.append(f"財經新聞加權占比為 利多 {ws['bullishPct']}% vs 利空 {ws['bearishPct']}%（共 {news_info['totalCount']} 則）")
    if ptt_info.get("totalPosts", 0) > 0:
        parts.append(f"PTT 股版散戶情緒 {ptt_info['score']:.1f} 分（爆文 {ptt_info['boomCount']} 篇）")
    if futures_info.get("txForeignNetOi") is not None:
        parts.append(f"外資台指期淨未平倉 {futures_info['txForeignNetOi']:+,d} 口")
    if futures_info.get("mtxRetailRatioPct") is not None:
        parts.append(f"小台散戶多空比 {futures_info['mtxRetailRatioPct']:+.1f}%")
    elif inst_info.get("date"):
        f_val = inst_info["latestForeignBillion"]
        parts.append(f"外資現貨{'買超' if f_val >= 0 else '賣超'} {abs(f_val):.1f} 億元")

    return f"台股綜合情緒 {composite:.1f} 分（{label_info['label']}）。" + "；".join(parts) + "。"


# ---------------------------------------------------------------------------
# Main Orchestrator
# ---------------------------------------------------------------------------

def main() -> int:
    print(f"=== 開始抓取台股全功能真實公開資料 ({NOW_TW.strftime('%Y-%m-%d %H:%M:%S')} TST) ===")
    start_1y = (NOW_TW - dt.timedelta(days=390)).strftime("%Y-%m-%d")
    start_30d = (NOW_TW - dt.timedelta(days=35)).strftime("%Y-%m-%d")
    api_status: Dict[str, str] = {}

    # 1. FinMind TAIEX (1 year for chart + backtest)
    taiex_rows: List[Dict[str, Any]] = []
    try:
        taiex_rows = fetch_finmind("TaiwanStockPrice", start_1y, data_id="TAIEX")
        api_status["FinMind TAIEX"] = f"OK ({len(taiex_rows)} 交易日)"
        print(f"[OK] FinMind TAIEX: {len(taiex_rows)} 筆")
    except Exception as e:
        api_status["FinMind TAIEX"] = f"FAIL ({e})"
        print(f"[警告] FinMind TAIEX 失敗: {e}")

    if not taiex_rows:
        try:
            for r in fetch_twse_fmtqik():
                raw_d = str(r.get("Date", "")).strip()
                if len(raw_d) == 7 and raw_d.isdigit():
                    iso_d = f"{int(raw_d[:3]) + 1911}-{raw_d[3:5]}-{raw_d[5:7]}"
                    c = safe_float(r.get("TAIEX"))
                    if c > 0:
                        taiex_rows.append({"date": iso_d, "close": c})
            api_status["TWSE FMTQIK"] = f"OK ({len(taiex_rows)} 筆)"
        except Exception as e:
            print(f"[警告] TWSE FMTQIK 備援失敗: {e}")

    # 2. FinMind Institutional Investors (1 year for backtest)
    inst_rows: List[Dict[str, Any]] = []
    try:
        inst_rows = fetch_finmind("TaiwanStockTotalInstitutionalInvestors", start_1y)
        api_status["FinMind 三大法人"] = f"OK ({len(inst_rows)} 筆)"
        print(f"[OK] FinMind 三大法人: {len(inst_rows)} 筆")
    except Exception as e:
        api_status["FinMind 三大法人"] = f"FAIL"
        print(f"[警告] FinMind 三大法人失敗: {e}")

    # 3. FinMind Margin Balance
    margin_rows: List[Dict[str, Any]] = []
    try:
        margin_rows = fetch_finmind("TaiwanStockTotalMarginPurchaseShortSale", start_30d)
        api_status["FinMind 融資餘額"] = f"OK ({len(margin_rows)} 筆)"
        print(f"[OK] FinMind 融資餘額: {len(margin_rows)} 筆")
    except Exception as e:
        api_status["FinMind 融資餘額"] = "FAIL"
        print(f"[警告] FinMind 融資餘額失敗: {e}")

    # 4. TWSE STOCK_DAY_ALL (Market Breadth + Stock Lookup)
    stock_rows: List[Dict[str, Any]] = []
    try:
        stock_rows = fetch_twse_stock_day_all()
        api_status["TWSE 全市場報價"] = f"OK ({len(stock_rows)} 檔)"
        print(f"[OK] TWSE STOCK_DAY_ALL: {len(stock_rows)} 檔")
    except Exception as e:
        api_status["TWSE 全市場報價"] = "FAIL"
        print(f"[警告] TWSE STOCK_DAY_ALL 失敗: {e}")

    # 5. TWSE MI_INDEX (Sectors)
    sectors: List[Dict[str, Any]] = []
    try:
        sectors = parse_sectors(fetch_twse_mi_index())
        api_status["TWSE 產業類股"] = f"OK ({len(sectors)} 類)"
        print(f"[OK] TWSE MI_INDEX: {len(sectors)} 類股")
    except Exception as e:
        api_status["TWSE 產業類股"] = "FAIL"
        print(f"[警告] TWSE MI_INDEX 失敗: {e}")

    # 6. TAIFEX Put/Call Ratio + Institutional Futures + Daily Futures (with automatic FinMind fallback for overseas runners)
    pcr_rows: List[Dict[str, Any]] = []
    inst_fut_rows: List[Dict[str, Any]] = []
    daily_fut_rows: List[Dict[str, Any]] = []
    try:
        pcr_rows = fetch_taifex_pcr()
        if not pcr_rows:
            raise RuntimeError("TAIFEX P/C 回傳空陣列")
        api_status["TAIFEX 選擇權 P/C"] = f"OK ({len(pcr_rows)} 筆)"
        print(f"[OK] TAIFEX P/C Ratio: {len(pcr_rows)} 筆")
    except Exception as e:
        print(f"[警告] TAIFEX P/C 失敗，切換 FinMind 備援: {e}")
        try:
            pcr_rows = fetch_taifex_pcr_finmind_fallback()
            if pcr_rows:
                api_status["TAIFEX 選擇權 P/C"] = f"OK (FinMind 備援 · {len(pcr_rows)} 筆)"
                print(f"[OK] FinMind P/C 備援成功: {len(pcr_rows)} 筆")
            else:
                api_status["TAIFEX 選擇權 P/C"] = "FAIL"
        except Exception as e2:
            api_status["TAIFEX 選擇權 P/C"] = "FAIL"
            print(f"[警告] FinMind P/C 備援亦失敗: {e2}")

    try:
        inst_fut_rows = fetch_taifex_inst_futures()
        daily_fut_rows = fetch_taifex_daily_futures()
        if not inst_fut_rows or not daily_fut_rows:
            raise RuntimeError("TAIFEX 期貨回傳空陣列")
        api_status["TAIFEX 期貨籌碼"] = f"OK ({len(inst_fut_rows)}/{len(daily_fut_rows)})"
        print(f"[OK] TAIFEX 期貨籌碼: {len(inst_fut_rows)} / {len(daily_fut_rows)}")
    except Exception as e:
        print(f"[警告] TAIFEX 期貨籌碼失敗，切換 FinMind 備援: {e}")
        try:
            inst_fut_rows = fetch_taifex_inst_futures_finmind_fallback()
            daily_fut_rows = fetch_taifex_daily_futures_finmind_fallback()
            if inst_fut_rows and daily_fut_rows:
                api_status["TAIFEX 期貨籌碼"] = f"OK (FinMind 備援 · {len(inst_fut_rows)}/{len(daily_fut_rows)})"
                print(f"[OK] FinMind 期貨籌碼備援成功: {len(inst_fut_rows)} / {len(daily_fut_rows)}")
            else:
                api_status["TAIFEX 期貨籌碼"] = "FAIL"
        except Exception as e2:
            api_status["TAIFEX 期貨籌碼"] = "FAIL"
            print(f"[警告] FinMind 期貨籌碼備援亦失敗: {e2}")

    # Process Breadth & Stock Lookup early so TSMC 2330 & Hot Stocks can use it
    breadth_score, breadth_info, stock_lookup = score_market_breadth(stock_rows)
    tsmc_tw_close = stock_lookup.get("2330", {}).get("close")

    # 7. Global Leading Indicators (SOX, TSM ADR, VIX, USD/TWD, US10Y)
    global_info, global_status = fetch_global_indicators(tsmc_tw_close)
    api_status["美股與匯率"] = global_status
    print(f"[OK] 全球領先指標: {global_status} (TSM ADR 溢價: {global_info.get('tsmAdrPremiumPct')}%)")

    # 8. News Sentiment (cnyes + Yahoo + Google News)
    raw_news, active_news_sources = collect_all_news()
    api_status["台股財經新聞"] = f"OK ({len(raw_news)} 則)" if raw_news else "FAIL"
    print(f"[OK] 財經新聞去重: {len(raw_news)} 則 ({', '.join(active_news_sources)})")
    news_info = analyze_news_sentiment(raw_news, stock_lookup)

    # 9. PTT Stock Retail Sentiment
    ptt_info, ptt_status = fetch_ptt_stock(pages=4)
    api_status["PTT 股版風向"] = ptt_status
    print(f"[OK] PTT Stock 版: {ptt_status} (散戶分數: {ptt_info['score']})")

    # --- Compute Remaining Scores ---
    mom_score, taiex_info = score_taiex_momentum(taiex_rows)
    inst_score, inst_info, inst_map = score_institutional(inst_rows)
    margin_info = parse_margin_data(margin_rows)
    futures_info = parse_futures_chips(inst_fut_rows, daily_fut_rows)
    deriv_score, pcr_info, pcr_map = score_options_and_futures(pcr_rows, futures_info)

    # Calibrated Hard Market Score (50% total: 12% Momentum + 10% Breadth + 10% Spot Inst + 18% Derivatives/Hedging)
    hard_score = round((0.12 * mom_score + 0.10 * breadth_score + 0.10 * inst_score + 0.18 * deriv_score) / 0.50, 1)

    # 10. Optional FinGPT-Style Gemini Semantic Sentiment Upgrade (Auto-fallback to lexicon if unset)
    market_context = {
        "taiexClose": taiex_info.get("close"),
        "taiexChangePct": taiex_info.get("changePct"),
        "taiexIntradayRange": taiex_info.get("intradayRange"),
        "taiexClosePosPct": taiex_info.get("closePosPct"),
        "taiexDate": taiex_info.get("date"),
        "advancing": breadth_info.get("advancing"),
        "declining": breadth_info.get("declining"),
        "instLatestBillion": inst_info.get("latestTotalBillion"),
        "inst5dBillion": inst_info.get("sum5dTotalBillion"),
        "txForeignNetOi": futures_info.get("txForeignNetOi"),
        "mtxRetailRatioPct": futures_info.get("mtxRetailRatioPct"),
        "oiPutCallRatio": pcr_info.get("oiPutCallRatio"),
        "tsmAdrPremiumPct": global_info.get("tsmAdrPremiumPct"),
        "hardMarketScore": hard_score,
    }
    news_info, ptt_info, ai_analysis, ai_status = enrich_with_gemini_fingpt(
        news_info, ptt_info, stock_lookup, market_context
    )
    api_status["AI 語意引擎"] = ai_status
    print(f"[OK] AI 語意情緒引擎: {ai_status}")

    news_score = news_info["score"]
    ptt_score = ptt_info["score"]

    # Calibrated 6-factor composite:
    # Sentiment Pillar (50%): 35% AI News + 15% PTT Retail
    # Hard Pillar (50%): 12% TAIEX Momentum/Reversal + 10% Breadth + 10% Spot Inst + 18% Derivatives/Hedging
    raw_composite = (
        0.35 * news_score
        + 0.15 * ptt_score
        + 0.12 * mom_score
        + 0.10 * breadth_score
        + 0.10 * inst_score
        + 0.18 * deriv_score
    )

    # Transparent Hedging Risk Penalty: when options/futures hedging flashes red (< 35), dampen excessive optimism
    risk_penalty = round(min(8.0, (35.0 - deriv_score) * 0.35), 1) if deriv_score < 35.0 else 0.0
    composite_score = round(clamp(raw_composite - risk_penalty, 0.0, 100.0), 1)
    label_info = get_sentiment_label(composite_score)

    # Alpha-Seeker V37 L1 Macro Risk Envelope & DCS (Data Credibility Score)
    core_api_keys = [k for k in api_status.keys() if k != "AI 語意引擎"]
    ok_apis = sum(1 for k in core_api_keys if str(api_status.get(k, "")).startswith("OK"))
    dcs_pct = round((ok_apis / max(1, len(core_api_keys))) * 100.0, 1)

    vix_item = next((x for x in (global_info.get("items") or []) if x.get("key") == "vix"), None)
    vix_val = safe_float(vix_item.get("price"), 18.0) if vix_item else 18.0
    g3_vix_triggered = vix_val > 30.0

    if g3_vix_triggered or composite_score < 42.0:
        l1_status = "偏空"
        env_coef = 0.55 if g3_vix_triggered else 0.65
    elif composite_score >= 60.0 and deriv_score >= 40.0 and vix_val < 25.0:
        l1_status = "偏多"
        env_coef = 1.00 if deriv_score >= 48.0 else 0.90
    else:
        l1_status = "中性"
        env_coef = 0.75 if deriv_score < 35.0 else 0.85

    alpha_l1 = {
        "l1Status": l1_status,
        "envCoef": env_coef,
        "dcsPct": dcs_pct,
        "dcsDegraded": dcs_pct < 60.0,
        "vixValue": round(vix_val, 2),
        "g3VixTriggered": g3_vix_triggered,
        "derivScore": deriv_score,
        "compositeScore": composite_score,
        "updatedAt": NOW_TW.strftime("%Y-%m-%d"),
    }

    history, backtest = build_history_and_backtest(taiex_rows, inst_map, pcr_map, composite_score)
    deltas = compute_deltas(composite_score, news_info["weightedShare"]["bullishPct"], history)

    factors = [
        {
            "key": "news",
            "name": "AI 財經新聞情緒" if ai_analysis.get("enabled") else "財經新聞情緒",
            "category": "輿情面",
            "weightPct": 35.0,
            "score": news_score,
            "contribution": round(news_score * 0.35, 1),
            "detail": (
                f"利多 {news_info['weightedShare']['bullishPct']}% / 利空 {news_info['weightedShare']['bearishPct']}% · "
                + ("已過濾軟文並事件去重" if ai_analysis.get("enabled") else "規則詞典加權")
            ),
        },
        {
            "key": "ptt",
            "name": "PTT 股版散戶情緒",
            "category": "輿情面",
            "weightPct": 15.0,
            "score": ptt_score,
            "contribution": round(ptt_score * 0.15, 1),
            "detail": (
                f"{ptt_info.get('aiMoodLabel') or '散戶即時風向'} · 爆文 {ptt_info.get('boomCount', 0)} 篇"
                + (f" · 反串 {ai_analysis.get('sarcasmDetectedCount', 0)} 篇" if ai_analysis.get("enabled") else "")
            ),
        },
        {
            "key": "options",
            "name": "期權籌碼與避險警戒",
            "category": "硬指標",
            "weightPct": 18.0,
            "score": deriv_score,
            "contribution": round(deriv_score * 0.18, 1),
            "detail": " · ".join(
                p for p in [
                    f"外資期貨 {futures_info['txForeignNetOi']:+,d} 口" if futures_info.get("txForeignNetOi") is not None else "",
                    f"P/C {pcr_info['oiPutCallRatio']:.1f}%" if pcr_info.get("oiPutCallRatio") is not None else "",
                    f"小台散戶 {futures_info['mtxRetailRatioPct']:+.1f}%" if futures_info.get("mtxRetailRatioPct") is not None else "",
                ] if p
            ) or "期交所衍生品綜合評分",
        },
        {
            "key": "momentum",
            "name": "大盤動能與日內反轉",
            "category": "硬指標",
            "weightPct": 12.0,
            "score": mom_score,
            "contribution": round(mom_score * 0.12, 1),
            "detail": f"今日 {taiex_info['changePct']:+.2f}% · 月線乖離 {taiex_info['biasMa20Pct']:+.2f}% · 震幅 {taiex_info.get('intradayRange', 0):.0f} 點",
        },
        {
            "key": "breadth",
            "name": "上市漲跌廣度",
            "category": "硬指標",
            "weightPct": 10.0,
            "score": breadth_score,
            "contribution": round(breadth_score * 0.10, 1),
            "detail": f"上漲 {breadth_info['advancing']} 家 / 下跌 {breadth_info['declining']} 家（漲停 {breadth_info['limitUp']}）",
        },
        {
            "key": "institutional",
            "name": "三大法人現貨籌碼",
            "category": "硬指標",
            "weightPct": 10.0,
            "score": inst_score,
            "contribution": round(inst_score * 0.10, 1),
            "detail": f"今日 {inst_info['latestTotalBillion']:+.1f} 億 · 近5日 {inst_info['sum5dTotalBillion']:+.1f} 億",
        },
    ]

    rule_summary = build_daily_summary(
        composite_score, label_info, taiex_info, news_info, ptt_info, inst_info, futures_info
    )
    summary_text = ai_analysis.get("aiSummary") or rule_summary

    output = {
        "meta": {
            "market": "TW",
            "marketName": "台灣股市 (TWSE / TAIFEX / PTT / 美股連動)",
            "updatedAt": NOW_TW.isoformat(),
            "updatedAtDisplay": NOW_TW.strftime("%Y/%m/%d %H:%M (台北時間)"),
            "weights": {"newsSentimentPct": 50, "hardMarketPct": 50},
            "aiEngine": ai_analysis.get("model") if ai_analysis.get("enabled") else "lexicon",
            "apiStatus": api_status,
        },
        "overview": {
            "compositeScore": composite_score,
            "newsSentimentScore": news_score,
            "pttSentimentScore": ptt_score,
            "hardMarketScore": hard_score,
            "riskPenalty": risk_penalty,
            "level": label_info["level"],
            "label": label_info["label"],
            "description": label_info["desc"],
            "summary": summary_text,
            "ruleSummary": rule_summary,
            "delta": deltas,
        },
        "aiAnalysis": ai_analysis,
        "alphaSeekerL1": alpha_l1,
        "globalIndicators": global_info,
        "factors": factors,
        "market": {
            "taiex": taiex_info,
            "breadth": breadth_info,
            "institutional": inst_info,
            "margin": margin_info,
            "futures": futures_info,
            "options": pcr_info,
            "sectors": sectors,
        },
        "news": news_info,
        "ptt": ptt_info,
        "history": history,
        "backtest": backtest,
        "stockLookup": stock_lookup,
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n=== 完成！已輸出至 {OUTPUT_PATH} ({OUTPUT_PATH.stat().st_size / 1024:.1f} KB) ===")
    print(f"綜合情緒: {composite_score} ({label_info['label']}) | 新聞: {news_score} | 硬指標: {hard_score} | PTT 散戶: {ptt_info['score']}")
    print(f"外資期貨淨未平倉: {futures_info.get('txForeignNetOi')} 口 | 小台散戶多空比: {futures_info.get('mtxRetailRatioPct')}% | 融資餘額: {margin_info.get('balanceBillion')} 億 ({margin_info.get('changeBillion')} 億)")
    print(f"熱門焦點個股數: {len(news_info['hotStocks'])} | 歷史回測樣本數: {backtest['sampleDays']} 交易日")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
