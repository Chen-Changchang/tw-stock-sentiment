#!/usr/bin/env python3
"""
TW PULSE｜台股個股情緒與籌碼儀表板 - 精選追蹤池真實資料抓取腳本
零外部相依（僅使用 Python 3 標準函式庫），重用 fetch_tw_market.py 之共用連線與 Gemini AI 模組。

每檔個股抓取 5 大真實維度：
1. 技術價量動能（FinMind TaiwanStockPrice 近 100 交易日 -> 60日走勢、MA5/20/60、RSI14、量能比）
2. 三大法人籌碼（FinMind TaiwanStockInstitutionalInvestorsBuySell 近 45 日 -> 外資/投信/自營張數、連買賣天數）
3. 資券籌碼健康度（FinMind TaiwanStockMarginPurchaseShortSale 近 30 日 -> 融資餘額、融券餘額、券資比）
4. 基本面月營收（FinMind TaiwanStockMonthRevenue 近 26 個月 -> 12 個月營收與 YoY%；ETF 自動重分配權重）
5. 個股專屬新聞多空情緒（Google News RSS 個股查詢 + Gemini AI 批次語意判讀、去重與摘要；無 Key 時退回詞典）

輸出：
- public/data/stocks/index.json（13 檔精選池總覽與情緒排行）
- public/data/stocks/{code}.json（各檔完整深度資料）
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import fetch_tw_market as base  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

ROOT_DIR = SCRIPT_DIR.parent
TRACKED_PATH = SCRIPT_DIR / "tracked_stocks.json"
OUT_DIR = ROOT_DIR / "public" / "data" / "stocks"
NOW_TW = dt.datetime.now(base.TAIPEI_TZ)


# ---------------------------------------------------------------------------
# Technical Indicators
# ---------------------------------------------------------------------------

def compute_rsi(closes: List[float], period: int = 14) -> Optional[float]:
    if len(closes) < period + 1:
        return None
    gains = []
    losses = []
    for i in range(len(closes) - period, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(0.0, diff))
        losses.append(max(0.0, -diff))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100.0 - (100.0 / (1.0 + rs)), 1)


def analyze_price_and_tech(price_rows: List[Dict[str, Any]]) -> Tuple[float, Dict[str, Any], List[Dict[str, Any]], float]:
    valid = [r for r in price_rows if base.safe_float(r.get("close")) > 0]
    valid.sort(key=lambda x: x.get("date", ""))
    if not valid:
        return 50.0, {
            "date": NOW_TW.strftime("%Y-%m-%d"),
            "close": None, "change": 0.0, "changePct": 0.0,
            "volumeLots": 0, "avgVol20Lots": 1.0, "volRatio": 1.0,
            "ma5": None, "ma20": None, "ma60": None,
            "biasMa20Pct": 0.0, "return5dPct": 0.0, "return20dPct": 0.0,
            "rsi14": None,
        }, [], 1.0

    closes = [base.safe_float(r.get("close")) for r in valid]
    vols_lots = [base.safe_float(r.get("Trading_Volume")) / 1000.0 for r in valid]

    latest = valid[-1]
    c = closes[-1]
    prev = closes[-2] if len(closes) >= 2 else c
    chg = round(c - prev, 2)
    chg_pct = round((chg / prev * 100.0), 2) if prev > 0 else 0.0

    ma5 = round(sum(closes[-5:]) / len(closes[-5:]), 2)
    ma20 = round(sum(closes[-20:]) / len(closes[-20:]), 2)
    ma60 = round(sum(closes[-60:]) / len(closes[-60:]), 2) if len(closes) >= 20 else ma20
    bias20 = round((c - ma20) / ma20 * 100.0, 2) if ma20 > 0 else 0.0

    ref5 = closes[-6] if len(closes) >= 6 else closes[0]
    ref20 = closes[-21] if len(closes) >= 21 else closes[0]
    ret5 = round((c - ref5) / ref5 * 100.0, 2) if ref5 > 0 else 0.0
    ret20 = round((c - ref20) / ref20 * 100.0, 2) if ref20 > 0 else 0.0

    rsi14 = compute_rsi(closes, 14)
    vol_today = round(vols_lots[-1], 1)
    avg_vol20 = max(1.0, sum(vols_lots[-20:]) / len(vols_lots[-20:]))
    vol_ratio = round(vol_today / avg_vol20, 2)

    day_high = base.safe_float(latest.get("max"), c)
    day_low = base.safe_float(latest.get("min"), c)
    close_pos = ((c - day_low) / (day_high - day_low)) if day_high > day_low else 0.5

    # Calibrated technical momentum score (responsive to today's move + MA alignment + RSI)
    s_day = base.clamp(50.0 + (chg_pct / 4.5) * 40.0, 5.0, 95.0)
    s_ma = base.clamp(50.0 + (bias20 / 10.0) * 35.0 + (6.0 if c > ma20 > ma60 else (-6.0 if c < ma20 < ma60 else 0.0)), 5.0, 95.0)
    s_rsi = base.clamp(rsi14 if rsi14 is not None else 50.0, 12.0, 88.0)
    s_bar = base.clamp(close_pos * 100.0, 15.0, 85.0)
    tech_score = round(base.clamp(0.35 * s_day + 0.30 * s_ma + 0.20 * s_rsi + 0.15 * s_bar, 5.0, 95.0), 1)

    # Build 60-day chart series with rolling MA5/MA20/MA60
    start_idx = max(0, len(valid) - 60)
    series = []
    for i in range(start_idx, len(valid)):
        sl5 = closes[max(0, i - 4):i + 1]
        sl20 = closes[max(0, i - 19):i + 1]
        sl60 = closes[max(0, i - 59):i + 1]
        series.append({
            "date": valid[i].get("date"),
            "close": round(closes[i], 2),
            "volumeLots": int(round(vols_lots[i])),
            "ma5": round(sum(sl5) / len(sl5), 2),
            "ma20": round(sum(sl20) / len(sl20), 2),
            "ma60": round(sum(sl60) / len(sl60), 2),
        })

    summary = {
        "date": latest.get("date"),
        "close": round(c, 2),
        "change": chg,
        "changePct": chg_pct,
        "volumeLots": int(round(vol_today)),
        "avgVol20Lots": int(round(avg_vol20)),
        "volRatio": vol_ratio,
        "ma5": ma5,
        "ma20": ma20,
        "ma60": ma60,
        "biasMa20Pct": bias20,
        "return5dPct": ret5,
        "return20dPct": ret20,
        "rsi14": rsi14,
    }
    return tech_score, summary, series, avg_vol20


# ---------------------------------------------------------------------------
# Institutional Chips (Per Stock)
# ---------------------------------------------------------------------------

def analyze_stock_institutional(
    inst_rows: List[Dict[str, Any]],
    avg_vol20_lots: float,
) -> Tuple[float, Dict[str, Any], Dict[str, Dict[str, int]]]:
    by_date: Dict[str, Dict[str, float]] = {}
    for r in inst_rows:
        d = r.get("date")
        name = str(r.get("name", ""))
        if not d:
            continue
        net_lots = (base.safe_float(r.get("buy")) - base.safe_float(r.get("sell"))) / 1000.0
        by_date.setdefault(d, {"foreign": 0.0, "trust": 0.0, "dealer": 0.0, "total": 0.0})
        if "Foreign" in name:
            by_date[d]["foreign"] += net_lots
        elif "Investment_Trust" in name:
            by_date[d]["trust"] += net_lots
        elif "Dealer" in name:
            by_date[d]["dealer"] += net_lots
        by_date[d]["total"] += net_lots

    dates = sorted(by_date.keys())
    daily_map = {
        d: {k: int(round(v)) for k, v in by_date[d].items()}
        for d in dates
    }

    if not dates:
        return 50.0, {
            "date": None,
            "latestForeignLots": 0, "latestTrustLots": 0, "latestDealerLots": 0, "latestTotalLots": 0,
            "sum5dForeignLots": 0, "sum5dTrustLots": 0, "sum5dTotalLots": 0,
            "streakDays": 0,
        }, daily_map

    latest_d = dates[-1]
    latest = by_date[latest_d]
    last5 = dates[-5:]
    sum5_f = sum(by_date[d]["foreign"] for d in last5)
    sum5_t = sum(by_date[d]["trust"] for d in last5)
    sum5_tot = sum(by_date[d]["total"] for d in last5)

    # Consecutive buy/sell streak (+N = consecutive net buy days, -N = consecutive net sell days)
    streak = 0
    if latest["total"] != 0:
        sign = 1 if latest["total"] > 0 else -1
        for d in reversed(dates):
            v = by_date[d]["total"]
            if (sign > 0 and v > 0) or (sign < 0 and v < 0):
                streak += sign
            else:
                break

    # Normalize net buying against stock's own 20-day average daily volume!
    # Buying 15% of avg daily vol in 1 day or 45% over 5 days is strong institutional conviction
    norm_1d = latest["total"] / max(50.0, avg_vol20_lots * 0.25)
    norm_5d = sum5_tot / max(150.0, avg_vol20_lots * 0.80)
    s_1d = base.clamp(50.0 + norm_1d * 38.0, 5.0, 95.0)
    s_5d = base.clamp(50.0 + norm_5d * 40.0, 5.0, 95.0)
    score = round(base.clamp(0.35 * s_1d + 0.65 * s_5d, 5.0, 95.0), 1)

    return score, {
        "date": latest_d,
        "latestForeignLots": int(round(latest["foreign"])),
        "latestTrustLots": int(round(latest["trust"])),
        "latestDealerLots": int(round(latest["dealer"])),
        "latestTotalLots": int(round(latest["total"])),
        "sum5dForeignLots": int(round(sum5_f)),
        "sum5dTrustLots": int(round(sum5_t)),
        "sum5dTotalLots": int(round(sum5_tot)),
        "streakDays": streak,
    }, daily_map


# ---------------------------------------------------------------------------
# Margin & Short Sale (Per Stock)
# ---------------------------------------------------------------------------

def analyze_stock_margin(
    margin_rows: List[Dict[str, Any]],
    ret5_pct: float,
) -> Tuple[float, Dict[str, Any]]:
    rows = sorted(margin_rows, key=lambda x: x.get("date", ""))
    if not rows:
        return 50.0, {
            "date": None,
            "marginBalanceLots": None, "marginChangeLots": None, "marginChange5dLots": None,
            "shortBalanceLots": None, "shortChangeLots": None, "shortMarginRatioPct": None,
        }
    latest = rows[-1]
    m_today = int(round(base.safe_float(latest.get("MarginPurchaseTodayBalance"))))
    m_yes = int(round(base.safe_float(latest.get("MarginPurchaseYesterdayBalance"))))
    m_ref5 = int(round(base.safe_float(rows[-6].get("MarginPurchaseTodayBalance")))) if len(rows) >= 6 else int(round(base.safe_float(rows[0].get("MarginPurchaseTodayBalance"))))
    s_today = int(round(base.safe_float(latest.get("ShortSaleTodayBalance"))))
    s_yes = int(round(base.safe_float(latest.get("ShortSaleYesterdayBalance"))))

    m_chg = m_today - m_yes
    m_chg5 = m_today - m_ref5
    s_chg = s_today - s_yes
    ratio = round((s_today / m_today) * 100.0, 2) if m_today > 0 else 0.0

    # Healthy chips heuristic:
    # - Falling price + surging margin = loose retail catching knives (bearish)
    # - Rising/stable price + shrinking margin or elevated short/margin ratio (>15%) = clean chips / squeeze potential (bullish)
    m_chg5_pct = (m_chg5 / max(100, m_ref5)) * 100.0
    score = 50.0
    if ret5_pct < -1.0 and m_chg5_pct > 3.0:
        score -= min(28.0, m_chg5_pct * 2.2)
    elif ret5_pct > 1.0 and m_chg5_pct < -2.0:
        score += min(22.0, abs(m_chg5_pct) * 2.0)
    else:
        score -= base.clamp(m_chg5_pct * 0.8, -12.0, 12.0)

    if ratio >= 15.0:
        score += min(16.0, (ratio - 12.0) * 0.8)

    return round(base.clamp(score, 12.0, 90.0), 1), {
        "date": latest.get("date"),
        "marginBalanceLots": m_today,
        "marginChangeLots": m_chg,
        "marginChange5dLots": m_chg5,
        "shortBalanceLots": s_today,
        "shortChangeLots": s_chg,
        "shortMarginRatioPct": ratio,
    }


# ---------------------------------------------------------------------------
# Monthly Revenue YoY (Per Stock)
# ---------------------------------------------------------------------------

def analyze_stock_revenue(rev_rows: List[Dict[str, Any]]) -> Tuple[Optional[float], Dict[str, Any]]:
    if not rev_rows:
        return None, {"latestMonth": None, "latestRevenueBillion": None, "latestYoyPct": None, "avg3mYoyPct": None, "series": []}

    by_ym: Dict[Tuple[int, int], float] = {}
    for r in rev_rows:
        y = int(base.safe_float(r.get("revenue_year")))
        m = int(base.safe_float(r.get("revenue_month")))
        rev = base.safe_float(r.get("revenue"))
        if y > 2000 and 1 <= m <= 12 and rev > 0:
            by_ym[(y, m)] = rev

    sorted_yms = sorted(by_ym.keys())
    if not sorted_yms:
        return None, {"latestMonth": None, "latestRevenueBillion": None, "latestYoyPct": None, "avg3mYoyPct": None, "series": []}

    series = []
    for y, m in sorted_yms[-12:]:
        rev_b = round(by_ym[(y, m)] / 1e8, 2)
        prev_y = by_ym.get((y - 1, m))
        yoy = round(((by_ym[(y, m)] / prev_y) - 1.0) * 100.0, 2) if (prev_y and prev_y > 0) else None
        series.append({
            "ym": f"{y}-{m:02d}",
            "revenueBillion": rev_b,
            "yoyPct": yoy,
        })

    valid_yoys = [s["yoyPct"] for s in series if s["yoyPct"] is not None]
    latest = series[-1]
    latest_yoy = latest["yoyPct"]
    avg3m = round(sum(valid_yoys[-3:]) / len(valid_yoys[-3:]), 2) if valid_yoys else None

    if latest_yoy is None:
        return None, {
            "latestMonth": latest["ym"],
            "latestRevenueBillion": latest["revenueBillion"],
            "latestYoyPct": None,
            "avg3mYoyPct": None,
            "series": series,
        }

    # Map YoY growth (-35% .. +50%) smoothly into 10..92
    ref_yoy = 0.6 * latest_yoy + 0.4 * (avg3m if avg3m is not None else latest_yoy)
    score = round(base.clamp(50.0 + (ref_yoy / 35.0) * 35.0, 10.0, 94.0), 1)
    return score, {
        "latestMonth": latest["ym"],
        "latestRevenueBillion": latest["revenueBillion"],
        "latestYoyPct": latest_yoy,
        "avg3mYoyPct": avg3m,
        "series": series,
    }


# ---------------------------------------------------------------------------
# Stock-Specific News Fetch & Lexicon Baseline
# ---------------------------------------------------------------------------

def fetch_stock_news(code: str, name: str, limit: int = 18) -> List[Dict[str, Any]]:
    query = f'"{name}" OR "{code}" 台股 when:10d'
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(query)}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
    items: List[Dict[str, Any]] = []
    try:
        items = base.fetch_rss_feed(url, "Google 新聞", limit=limit + 6)
    except Exception as e:
        print(f"[警告] {code} {name} 新聞抓取失敗: {e}")

    seen = set()
    cleaned = []
    for it in items:
        norm = re.sub(r"[\W_]+", "", it["title"]).lower()[:22]
        if len(norm) < 6 or norm in seen:
            continue
        seen.add(norm)
        scored = base.score_news_item(it)
        cleaned.append(scored)
        if len(cleaned) >= limit:
            break
    return cleaned


def summarize_stock_news(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(items)
    if total == 0:
        return {
            "score": 50.0, "totalCount": 0,
            "counts": {"bullish": 0, "neutral": 0, "bearish": 0},
            "countShare": {"bullishPct": 0.0, "neutralPct": 100.0, "bearishPct": 0.0},
            "weightedShare": {"bullishPct": 50.0, "neutralPct": 0.0, "bearishPct": 50.0},
            "netSentimentPct": 0.0,
            "bullishList": [], "bearishList": [], "neutralList": [],
        }

    bullish = [n for n in items if n["sentiment"] == "bullish"]
    bearish = [n for n in items if n["sentiment"] == "bearish"]
    neutral = [n for n in items if n["sentiment"] == "neutral"]

    b_cnt_pct = round(len(bullish) / total * 100, 1)
    r_cnt_pct = round(len(bearish) / total * 100, 1)
    n_cnt_pct = round(max(0.0, 100.0 - b_cnt_pct - r_cnt_pct), 1)

    b_pow = sum(n["effectivePower"] for n in bullish)
    r_pow = sum(n["effectivePower"] for n in bearish)
    n_pow = sum(0.6 * n.get("recencyWeight", 1.0) for n in neutral)
    t_pow = b_pow + r_pow + n_pow

    wb = round(b_pow / t_pow * 100, 1) if t_pow > 0 else 0.0
    wr = round(r_pow / t_pow * 100, 1) if t_pow > 0 else 0.0
    wn = round(max(0.0, 100.0 - wb - wr), 1)

    denom = b_pow + r_pow + 0.35 * n_pow
    score = round(base.clamp(50.0 + ((b_pow - r_pow) / denom) * 50.0, 8.0, 92.0), 1) if denom > 0 else 50.0

    for n in items:
        if n["sentiment"] == "bullish" and b_pow > 0:
            n["sideSharePct"] = round(n["effectivePower"] / b_pow * 100, 1)
        elif n["sentiment"] == "bearish" and r_pow > 0:
            n["sideSharePct"] = round(n["effectivePower"] / r_pow * 100, 1)
        else:
            n["sideSharePct"] = 0.0

    bullish.sort(key=lambda x: (x["effectivePower"], -x.get("ageHours", 0)), reverse=True)
    bearish.sort(key=lambda x: (x["effectivePower"], -x.get("ageHours", 0)), reverse=True)
    neutral.sort(key=lambda x: x.get("ageHours", 0))

    return {
        "score": score,
        "totalCount": total,
        "counts": {"bullish": len(bullish), "neutral": len(neutral), "bearish": len(bearish)},
        "countShare": {"bullishPct": b_cnt_pct, "neutralPct": n_cnt_pct, "bearishPct": r_cnt_pct},
        "weightedShare": {"bullishPct": wb, "neutralPct": wn, "bearishPct": wr},
        "netSentimentPct": round(wb - wr, 1),
        "bullishList": bullish[:12],
        "bearishList": bearish[:12],
        "neutralList": neutral[:8],
    }


# ---------------------------------------------------------------------------
# Batch Gemini AI Semantic Analysis for Tracked Stocks (2 fast calls for 13 stocks)
# ---------------------------------------------------------------------------

def enrich_stocks_with_gemini(stock_bundles: List[Dict[str, Any]]) -> Tuple[Optional[str], int]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None, 0

    models = base.discover_gemini_flash_models(api_key)
    used_model = None
    rated_stocks = 0

    # Split into 2 compact batches (e.g. 7 + 6 stocks) to stay well within output token & latency sweet spot
    chunk_size = 7
    for chunk_start in range(0, len(stock_bundles), chunk_size):
        chunk = stock_bundles[chunk_start:chunk_start + chunk_size]
        stock_blocks = []
        for sb in chunk:
            code = sb["meta"]["code"]
            name = sb["meta"]["name"]
            p = sb["price"]
            ins = sb["institutional"]
            rev = sb["revenue"]
            news_items = sb["_rawScoredNews"][:12]
            lines = [f"  {i}|{n['title']}" for i, n in enumerate(news_items)]
            stock_blocks.append(
                f"=== {code} {name} ({sb['meta']['sector']}) ===\n"
                f"數據: 收盤 {p['close']} ({p['changePct']:+.2f}%), 月線乖離 {p['biasMa20Pct']:+.1f}%, "
                f"法人5日 {ins['sum5dTotalLots']:+d}張 (外資 {ins['sum5dForeignLots']:+d}/投信 {ins['sum5dTrustLots']:+d}), "
                f"月營收YoY {rev.get('latestYoyPct')}%\n"
                f"新聞(id|標題):\n" + ("\n".join(lines) if lines else "  (無近10日新聞)")
            )

        prompt = f"""你是台灣大型投信的資深個股研究員。請針對以下 {len(chunk)} 檔台灣個股的近期新聞與籌碼數據，進行嚴格、去軟文化的個股多空語意判讀，並輸出**嚴格合法 JSON**（不要加任何說明文字）。

{chr(10).join(stock_blocks)}

【評分規則】
1. 嚴格過濾投顧喊進文、理財教學文、泛泛提及但非主角的雜訊新聞 ➔ 一律歸為 `neutral`（score -10~+10）。
2. 實質基本面（訂單、法說、財測、營收爆發／衰退、產品認證、法人大買／大賣、目標價調升／調降）才給實質正負分（-100 到 +100）。
3. 每檔個股提供 2 句精煉繁體中文 `aiSummary`（綜合股價、法人籌碼、月營收與新聞，點出核心看點與風險）、一句 `bullPoint`（主要利多支撐）與一句 `bearPoint`（主要風險壓力）。

【輸出 JSON 格式】
{{
  "stocks": {{
    "2330": {{
      "aiSummary": "2句個股深度綜合判讀",
      "bullPoint": "15字內核心利多支撐",
      "bearPoint": "15字內核心風險警戒",
      "newsRatings": [
        {{"id": 0, "sentiment": "bullish 或 neutral 或 bearish", "score": 60, "reason": "12字內理由"}}
      ]
    }}
  }}
}}"""

        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.15, "responseMimeType": "application/json"},
        }

        ai_json = None
        for model_name in models[:5]:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={urllib.parse.quote(api_key)}"
            stop_all = False
            for attempt in range(2):
                try:
                    resp = base.http_post_json(url, payload, timeout=65)
                    cands = resp.get("candidates") or []
                    if not cands:
                        raise RuntimeError("empty candidates")
                    txt = "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []) if isinstance(p, dict))
                    ai_json = base.extract_json_object(txt)
                    used_model = model_name
                    break
                except urllib.error.HTTPError as he:
                    print(f"[警告] 個股批次 Gemini {model_name} 失敗: HTTP {he.code}")
                    if he.code in (401, 403):
                        stop_all = True
                        break
                    if he.code in (500, 503) and attempt == 0:
                        time.sleep(3.5)
                        continue
                    break
                except Exception as e:
                    print(f"[警告] 個股批次 Gemini {model_name} 失敗: {e}")
                    if attempt == 0:
                        time.sleep(2.5)
                        continue
                    break
            if ai_json or stop_all:
                break

        if not ai_json or not isinstance(ai_json.get("stocks"), dict):
            continue

        for sb in chunk:
            code = sb["meta"]["code"]
            sr = ai_json["stocks"].get(code)
            if not isinstance(sr, dict):
                continue
            news_items = sb["_rawScoredNews"]
            rmap = {r["id"]: r for r in (sr.get("newsRatings") or []) if isinstance(r, dict) and isinstance(r.get("id"), int)}
            for idx, n in enumerate(news_items[:12]):
                r = rmap.get(idx)
                if not r:
                    continue
                sent = str(r.get("sentiment", "")).lower().strip()
                if sent not in ("bullish", "neutral", "bearish"):
                    continue
                sc = base.clamp(base.safe_float(r.get("score"), 0.0), -100.0, 100.0)
                n["sentiment"] = sent
                n["score"] = round(sc, 1)
                n["intensity"] = ("強利多" if sc >= 58 else "偏多") if sent == "bullish" else (("強利空" if sc <= -58 else "偏空") if sent == "bearish" else "中性")
                n["aiReason"] = str(r.get("reason", "") or "").strip()[:44]
                n["aiRated"] = True
                n["effectivePower"] = round(max(0.15, abs(sc) / 18.0) * n.get("recencyWeight", 1.0), 3)

            sb["news"] = summarize_stock_news(news_items)
            sb["aiAnalysis"] = {
                "enabled": True,
                "model": used_model,
                "aiSummary": str(sr.get("aiSummary", "") or "").strip(),
                "bullPoint": str(sr.get("bullPoint", "") or "").strip()[:36],
                "bearPoint": str(sr.get("bearPoint", "") or "").strip()[:36],
            }
            rated_stocks += 1

    return used_model, rated_stocks


# ---------------------------------------------------------------------------
# Per-Stock Fetch Worker
# ---------------------------------------------------------------------------

def fetch_one_stock(spec: Dict[str, Any]) -> Dict[str, Any]:
    code = spec["code"]
    name = spec["name"]
    is_etf = bool(spec.get("isEtf", False))

    start_110d = (NOW_TW - dt.timedelta(days=155)).strftime("%Y-%m-%d")
    start_50d = (NOW_TW - dt.timedelta(days=65)).strftime("%Y-%m-%d")
    start_35d = (NOW_TW - dt.timedelta(days=45)).strftime("%Y-%m-%d")
    start_26m = (NOW_TW - dt.timedelta(days=800)).strftime("%Y-%m-%d")

    price_rows: List[Dict[str, Any]] = []
    inst_rows: List[Dict[str, Any]] = []
    margin_rows: List[Dict[str, Any]] = []
    rev_rows: List[Dict[str, Any]] = []

    try:
        price_rows = base.fetch_finmind("TaiwanStockPrice", start_110d, data_id=code)
    except Exception as e:
        print(f"[警告] {code} 股價失敗: {e}")

    try:
        inst_rows = base.fetch_finmind("TaiwanStockInstitutionalInvestorsBuySell", start_50d, data_id=code)
    except Exception as e:
        print(f"[警告] {code} 三大法人失敗: {e}")

    try:
        margin_rows = base.fetch_finmind("TaiwanStockMarginPurchaseShortSale", start_35d, data_id=code)
    except Exception as e:
        print(f"[警告] {code} 資券失敗: {e}")

    if not is_etf:
        try:
            rev_rows = base.fetch_finmind("TaiwanStockMonthRevenue", start_26m, data_id=code)
        except Exception as e:
            print(f"[警告] {code} 月營收失敗: {e}")

    tech_score, price_info, price_series, avg_vol20 = analyze_price_and_tech(price_rows)
    inst_score, inst_info, inst_daily_map = analyze_stock_institutional(inst_rows, avg_vol20)
    margin_score, margin_info = analyze_stock_margin(margin_rows, price_info.get("return5dPct", 0.0))
    rev_score, rev_info = analyze_stock_revenue(rev_rows)

    # Merge daily institutional net lots into the 60-day price chart series
    for pt in price_series:
        inst_day = inst_daily_map.get(pt["date"], {})
        pt["foreignLots"] = inst_day.get("foreign", 0)
        pt["trustLots"] = inst_day.get("trust", 0)
        pt["instTotalLots"] = inst_day.get("total", 0)

    raw_scored_news = fetch_stock_news(code, name, limit=18)
    news_summary = summarize_stock_news(raw_scored_news)

    print(f"[OK] {code} {name}: 收盤 {price_info['close']} ({price_info['changePct']:+.2f}%) | 法人5日 {inst_info['sum5dTotalLots']:+d}張 | 新聞 {len(raw_scored_news)}則")

    return {
        "meta": {
            "code": code,
            "name": name,
            "sector": spec.get("sector", ""),
            "market": spec.get("market", "TWSE"),
            "isEtf": is_etf,
            "updatedAt": NOW_TW.isoformat(),
            "updatedAtDisplay": NOW_TW.strftime("%Y/%m/%d %H:%M (台北時間)"),
        },
        "price": price_info,
        "institutional": inst_info,
        "margin": margin_info,
        "revenue": rev_info,
        "news": news_summary,
        "chartSeries": price_series,
        "aiAnalysis": {"enabled": False, "model": None, "aiSummary": "", "bullPoint": "", "bearPoint": ""},
        "_scores": {
            "tech": tech_score,
            "inst": inst_score,
            "margin": margin_score,
            "rev": rev_score,
        },
        "_rawScoredNews": raw_scored_news,
    }


def finalize_stock_scores(sb: Dict[str, Any]) -> Dict[str, Any]:
    s_news = sb["news"]["score"]
    s_inst = sb["_scores"]["inst"]
    s_tech = sb["_scores"]["tech"]
    s_margin = sb["_scores"]["margin"]
    s_rev = sb["_scores"]["rev"]

    if s_rev is not None:
        # Standard stock weights: 35% News + 25% Inst + 20% Tech + 10% Revenue + 10% Margin
        w_news, w_inst, w_tech, w_rev, w_margin = 0.35, 0.25, 0.20, 0.10, 0.10
        composite = round(base.clamp(w_news * s_news + w_inst * s_inst + w_tech * s_tech + w_rev * s_rev + w_margin * s_margin, 0.0, 100.0), 1)
    else:
        # ETF (no monthly revenue): renormalize to 35% News + 30% Inst + 25% Tech + 10% Margin
        w_news, w_inst, w_tech, w_rev, w_margin = 0.35, 0.30, 0.25, 0.0, 0.10
        composite = round(base.clamp(w_news * s_news + w_inst * s_inst + w_tech * s_tech + w_margin * s_margin, 0.0, 100.0), 1)

    label_info = base.get_sentiment_label(composite)
    p = sb["price"]
    ins = sb["institutional"]
    m = sb["margin"]
    rev = sb["revenue"]
    ai = sb["aiAnalysis"]

    factors = [
        {
            "key": "news",
            "name": "AI 個股新聞情緒" if ai.get("enabled") else "個股新聞情緒",
            "weightPct": round(w_news * 100, 1),
            "score": s_news,
            "contribution": round(s_news * w_news, 1),
            "detail": f"利多 {sb['news']['weightedShare']['bullishPct']}% / 利空 {sb['news']['weightedShare']['bearishPct']}%（{sb['news']['totalCount']} 則）",
        },
        {
            "key": "inst",
            "name": "三大法人籌碼",
            "weightPct": round(w_inst * 100, 1),
            "score": s_inst,
            "contribution": round(s_inst * w_inst, 1),
            "detail": f"今日 {ins['latestTotalLots']:+d} 張 · 近5日 {ins['sum5dTotalLots']:+d} 張",
        },
        {
            "key": "tech",
            "name": "技術價量動能",
            "weightPct": round(w_tech * 100, 1),
            "score": s_tech,
            "contribution": round(s_tech * w_tech, 1),
            "detail": f"今日 {p['changePct']:+.2f}% · 月線乖離 {p['biasMa20Pct']:+.1f}% · RSI {p['rsi14'] if p['rsi14'] is not None else '--'}",
        },
    ]
    if s_rev is not None:
        factors.append({
            "key": "rev",
            "name": "基本面月營收動能",
            "weightPct": round(w_rev * 100, 1),
            "score": s_rev,
            "contribution": round(s_rev * w_rev, 1),
            "detail": f"{rev['latestMonth']} 營收 {rev['latestRevenueBillion']} 億（YoY {rev['latestYoyPct']:+.1f}%）",
        })
    factors.append({
        "key": "margin",
        "name": "資券籌碼健康度",
        "weightPct": round(w_margin * 100, 1),
        "score": s_margin,
        "contribution": round(s_margin * w_margin, 1),
        "detail": (
            f"融資5日 {m['marginChange5dLots']:+d} 張 · 券資比 {m['shortMarginRatioPct']:.1f}%"
            if m.get("marginChange5dLots") is not None
            else "尚無最新資券數據"
        ),
    })

    # Rule-based fallback summary
    rule_summary = (
        f"{sb['meta']['name']}({sb['meta']['code']}) 綜合情緒 {composite:.1f} 分（{label_info['label']}）。"
        f"收盤 {p['close']}（{p['changePct']:+.2f}%），近 5 日三大法人合計 {ins['sum5dTotalLots']:+d} 張；"
        f"個股新聞利多 {sb['news']['weightedShare']['bullishPct']}% vs 利空 {sb['news']['weightedShare']['bearishPct']}%。"
    )

    sb["overview"] = {
        "compositeScore": composite,
        "newsScore": s_news,
        "instScore": s_inst,
        "techScore": s_tech,
        "level": label_info["level"],
        "label": label_info["label"],
        "summary": ai.get("aiSummary") or rule_summary,
    }
    sb["factors"] = factors
    sb.pop("_scores", None)
    sb.pop("_rawScoredNews", None)
    return sb


def main() -> int:
    print(f"=== 開始抓取個股精選池真實資料 ({NOW_TW.strftime('%Y-%m-%d %H:%M:%S')} TST) ===")
    tracked = json.loads(TRACKED_PATH.read_text(encoding="utf-8"))
    print(f"追蹤名單共 {len(tracked)} 檔: {', '.join(t['code'] + t['name'] for t in tracked)}")

    bundles: List[Dict[str, Any]] = []
    # Keep concurrency moderate (4 workers) to stay polite to FinMind & Google RSS
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        future_map = {pool.submit(fetch_one_stock, spec): idx for idx, spec in enumerate(tracked)}
        ordered_results: List[Optional[Dict[str, Any]]] = [None] * len(tracked)
        for fut in concurrent.futures.as_completed(future_map):
            idx = future_map[fut]
            try:
                ordered_results[idx] = fut.result()
            except Exception as e:
                print(f"[錯誤] 第 {idx} 檔處理失敗: {e}")
        bundles = [b for b in ordered_results if b is not None]

    used_model, rated_count = enrich_stocks_with_gemini(bundles)
    print(f"[OK] 個股 Gemini AI 語意分析: model={used_model or 'lexicon'} ({rated_count}/{len(bundles)} 檔)")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    index_items = []
    for sb in bundles:
        final = finalize_stock_scores(sb)
        code = final["meta"]["code"]
        (OUT_DIR / f"{code}.json").write_text(json.dumps(final, ensure_ascii=False, indent=2), encoding="utf-8")
        index_items.append({
            "code": code,
            "name": final["meta"]["name"],
            "sector": final["meta"]["sector"],
            "market": final["meta"]["market"],
            "isEtf": final["meta"]["isEtf"],
            "close": final["price"]["close"],
            "change": final["price"]["change"],
            "changePct": final["price"]["changePct"],
            "compositeScore": final["overview"]["compositeScore"],
            "label": final["overview"]["label"],
            "newsBullPct": final["news"]["weightedShare"]["bullishPct"],
            "newsBearPct": final["news"]["weightedShare"]["bearishPct"],
            "inst5dLots": final["institutional"]["sum5dTotalLots"],
            "latestYoyPct": final["revenue"].get("latestYoyPct"),
            "aiEnabled": final["aiAnalysis"]["enabled"],
        })

    index_payload = {
        "updatedAt": NOW_TW.isoformat(),
        "updatedAtDisplay": NOW_TW.strftime("%Y/%m/%d %H:%M (台北時間)"),
        "aiEngine": used_model or "lexicon",
        "count": len(index_items),
        "stocks": index_items,
    }
    (OUT_DIR / "index.json").write_text(json.dumps(index_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n=== 完成！已輸出 {len(index_items)} 檔個股資料至 {OUT_DIR} ===")
    for it in sorted(index_items, key=lambda x: x["compositeScore"], reverse=True):
        print(f"  {it['code']} {it['name']}: {it['compositeScore']} ({it['label']}) | 收盤 {it['close']} ({it['changePct']:+.2f}%) | 法人5日 {it['inst5dLots']:+d}張")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
