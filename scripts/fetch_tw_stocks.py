#!/usr/bin/env python3
"""
TW PULSE｜台股個股情緒與量化風控儀表板（融合 Alpha-Seeker V37.4 紀律框架）
零外部相依（僅使用 Python 3 標準函式庫），重用 fetch_tw_market.py 之共用連線與 Gemini AI 模組。

整合模組（方法論參考 MIT 開源專案 LHH76/alpha-seeker-v37）：
1. 技術價量動能 + MACD(12,26,9) + ATR(14) + MA5/10/20/60/120/200 + 52 週高點
2. S2 五合一純布林技術籌碼共振矩陣（0/5 ~ 5/5，嚴格二元判定）
3. S3 過熱與泡沫紅旗檢查（0/5 ~ 5/5，>=3 觸發過熱折扣）
4. S7 供應鏈長鞭效應（FinMind 季報同口徑：最近一季存貨 YoY − 同季營收 YoY）
5. GATE 閘門封頂器（G1 數據誠信 DCS / G3 VIX 防禦 / G5 營收背離 / G6 期望值與盈虧比）
6. 三層決策鏈（L1 大盤環境 × L2 季報長鞭 × L3 五合一 ➔ 建議最高曝險 Y% ＋ §9.5 戰術指導字典）
7. §5 E1 進出場紀律計畫（進場參考區、ATR/前低停損價、T1 出 1/3 移至成本、T2 出 1/3、最後 1/3 移動停利）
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
MARKET_JSON_PATH = ROOT_DIR / "public" / "data" / "market-sentiment.json"
OUT_DIR = ROOT_DIR / "public" / "data" / "stocks"
NOW_TW = dt.datetime.now(base.TAIPEI_TZ)


# ---------------------------------------------------------------------------
# Load L1 Macro Envelope from Market Dashboard
# ---------------------------------------------------------------------------

def load_market_l1() -> Dict[str, Any]:
    default_l1 = {
        "l1Status": "中性",
        "envCoef": 0.80,
        "dcsPct": 90.0,
        "vixValue": 20.0,
        "g3VixTriggered": False,
        "compositeScore": 50.0,
        "updatedAt": NOW_TW.strftime("%Y-%m-%d"),
    }
    if not MARKET_JSON_PATH.exists():
        return default_l1
    try:
        m = json.loads(MARKET_JSON_PATH.read_text(encoding="utf-8"))
        l1 = m.get("alphaSeekerL1")
        if isinstance(l1, dict) and l1.get("envCoef") is not None:
            return l1
        # Derive gracefully if older market JSON lacked alphaSeekerL1
        comp = base.safe_float(m.get("overview", {}).get("compositeScore"), 50.0)
        vix_it = next((x for x in (m.get("globalIndicators", {}).get("items") or []) if x.get("key") == "vix"), None)
        vix = base.safe_float(vix_it.get("price"), 20.0) if vix_it else 20.0
        g3 = vix > 30.0
        status = "偏空" if (g3 or comp < 42) else ("偏多" if comp >= 60 else "中性")
        coef = 0.55 if g3 else (0.65 if comp < 42 else (0.95 if comp >= 60 else 0.80))
        return {
            "l1Status": status,
            "envCoef": coef,
            "dcsPct": 90.0,
            "vixValue": round(vix, 2),
            "g3VixTriggered": g3,
            "compositeScore": comp,
            "updatedAt": NOW_TW.strftime("%Y-%m-%d"),
        }
    except Exception:
        return default_l1


# ---------------------------------------------------------------------------
# Technical Indicators (MA5/10/20/60/120/200, RSI14, MACD, ATR14)
# ---------------------------------------------------------------------------

def compute_ema(values: List[float], span: int) -> List[float]:
    if not values:
        return []
    alpha = 2.0 / (span + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(alpha * v + (1.0 - alpha) * out[-1])
    return out


def compute_macd(closes: List[float]) -> Dict[str, Any]:
    if len(closes) < 35:
        return {"dif": 0.0, "dea": 0.0, "osc": 0.0, "bullishCross": False, "bearishDivergence": False}
    ema12 = compute_ema(closes, 12)
    ema26 = compute_ema(closes, 26)
    dif = [a - b for a, b in zip(ema12, ema26)]
    dea = compute_ema(dif, 9)
    osc = [d - e for d, e in zip(dif, dea)]

    # Simple high-level bearish divergence check: price made a 20d high in last 3 days while DIF is lower than its 20d peak
    recent_price_max = max(closes[-20:])
    price_near_high = max(closes[-3:]) >= recent_price_max * 0.99
    dif_peak_20 = max(dif[-20:-3]) if len(dif) >= 20 else dif[-1]
    bearish_div = bool(price_near_high and dif[-1] > 0 and dif[-1] < dif_peak_20 * 0.82)

    return {
        "dif": round(dif[-1], 2),
        "dea": round(dea[-1], 2),
        "osc": round(osc[-1], 2),
        "aboveZeroBull": bool(dif[-1] > 0 and dif[-1] >= dea[-1]),
        "bearishDivergence": bearish_div,
    }


def compute_atr(rows: List[Dict[str, Any]], period: int = 14) -> float:
    if len(rows) < 2:
        return 0.0
    trs = []
    for i in range(1, len(rows)):
        h = base.safe_float(rows[i].get("max"), base.safe_float(rows[i].get("close")))
        l = base.safe_float(rows[i].get("min"), base.safe_float(rows[i].get("close")))
        prev_c = base.safe_float(rows[i - 1].get("close"))
        tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
        if tr >= 0:
            trs.append(tr)
    if not trs:
        return 0.0
    sl = trs[-period:] if len(trs) >= period else trs
    return round(sum(sl) / len(sl), 2)


def compute_rsi(closes: List[float], period: int = 14) -> Optional[float]:
    if len(closes) < period + 1:
        return None
    gains = [max(0.0, closes[i] - closes[i - 1]) for i in range(len(closes) - period, len(closes))]
    losses = [max(0.0, closes[i - 1] - closes[i]) for i in range(len(closes) - period, len(closes))]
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
            "volumeLots": 0, "avgVol5Lots": 1.0, "avgVol20Lots": 1.0, "volRatio": 1.0,
            "ma5": None, "ma10": None, "ma20": None, "ma60": None, "ma120": None, "ma200": None,
            "high52w": None, "distHigh52wPct": 0.0, "low10d": None, "high20dPrev": None,
            "biasMa20Pct": 0.0, "biasMa200Pct": 0.0, "return5dPct": 0.0, "return20dPct": 0.0,
            "rsi14": None, "atr14": 0.0, "closePosPct": 50.0, "macd": {},
        }, [], 1.0

    closes = [base.safe_float(r.get("close")) for r in valid]
    highs = [base.safe_float(r.get("max"), closes[i]) for i, r in enumerate(valid)]
    lows = [base.safe_float(r.get("min"), closes[i]) for i, r in enumerate(valid)]
    vols_lots = [base.safe_float(r.get("Trading_Volume")) / 1000.0 for r in valid]

    latest = valid[-1]
    c = closes[-1]
    prev = closes[-2] if len(closes) >= 2 else c
    chg = round(c - prev, 2)
    chg_pct = round((chg / prev * 100.0), 2) if prev > 0 else 0.0

    def ma(n: int) -> float:
        sl = closes[-n:] if len(closes) >= n else closes
        return round(sum(sl) / len(sl), 2)

    ma5, ma10, ma20, ma60 = ma(5), ma(10), ma(20), ma(60)
    ma120 = ma(120) if len(closes) >= 60 else ma60
    ma200 = ma(200) if len(closes) >= 120 else ma120

    bias20 = round((c - ma20) / ma20 * 100.0, 2) if ma20 > 0 else 0.0
    bias200 = round((c - ma200) / ma200 * 100.0, 2) if ma200 > 0 else 0.0

    ref5 = closes[-6] if len(closes) >= 6 else closes[0]
    ref20 = closes[-21] if len(closes) >= 21 else closes[0]
    ret5 = round((c - ref5) / ref5 * 100.0, 2) if ref5 > 0 else 0.0
    ret20 = round((c - ref20) / ref20 * 100.0, 2) if ref20 > 0 else 0.0

    high52w = round(max(highs[-245:]), 2)
    dist_high52w = round((high52w - c) / high52w * 100.0, 2) if high52w > 0 else 0.0
    low10d = round(min(lows[-10:]), 2)
    high20d_prev = round(max(highs[-21:-1]), 2) if len(highs) >= 21 else round(max(highs), 2)

    rsi14 = compute_rsi(closes, 14)
    atr14 = compute_atr(valid, 14)
    macd = compute_macd(closes)

    vol_today = round(vols_lots[-1], 1)
    avg_vol5 = max(1.0, sum(vols_lots[-5:]) / len(vols_lots[-5:]))
    avg_vol20 = max(1.0, sum(vols_lots[-20:]) / len(vols_lots[-20:]))
    vol_ratio = round(vol_today / avg_vol20, 2)

    day_high, day_low = highs[-1], lows[-1]
    close_pos = ((c - day_low) / (day_high - day_low)) if day_high > day_low else 0.5

    s_day = base.clamp(50.0 + (chg_pct / 4.5) * 40.0, 5.0, 95.0)
    s_ma = base.clamp(50.0 + (bias20 / 10.0) * 35.0 + (6.0 if c > ma20 > ma60 else (-6.0 if c < ma20 < ma60 else 0.0)), 5.0, 95.0)
    s_rsi = base.clamp(rsi14 if rsi14 is not None else 50.0, 12.0, 88.0)
    s_bar = base.clamp(close_pos * 100.0, 15.0, 85.0)
    tech_score = round(base.clamp(0.35 * s_day + 0.30 * s_ma + 0.20 * s_rsi + 0.15 * s_bar, 5.0, 95.0), 1)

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
        "avgVol5Lots": int(round(avg_vol5)),
        "avgVol20Lots": int(round(avg_vol20)),
        "volRatio": vol_ratio,
        "ma5": ma5,
        "ma10": ma10,
        "ma20": ma20,
        "ma60": ma60,
        "ma120": ma120,
        "ma200": ma200,
        "high52w": high52w,
        "distHigh52wPct": dist_high52w,
        "low10d": low10d,
        "high20dPrev": high20d_prev,
        "biasMa20Pct": bias20,
        "biasMa200Pct": bias200,
        "return5dPct": ret5,
        "return20dPct": ret20,
        "rsi14": rsi14,
        "atr14": atr14,
        "closePosPct": round(close_pos * 100.0, 1),
        "macd": macd,
    }
    return tech_score, summary, series, avg_vol20


# ---------------------------------------------------------------------------
# Institutional Chips, Margin, Monthly Revenue & Quarterly S7 Bullwhip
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
    daily_map = {d: {k: int(round(v)) for k, v in by_date[d].items()} for d in dates}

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

    streak = 0
    if latest["total"] != 0:
        sign = 1 if latest["total"] > 0 else -1
        for d in reversed(dates):
            v = by_date[d]["total"]
            if (sign > 0 and v > 0) or (sign < 0 and v < 0):
                streak += sign
            else:
                break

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


def analyze_stock_margin(
    margin_rows: List[Dict[str, Any]],
    ret5_pct: float,
) -> Tuple[float, Dict[str, Any]]:
    rows = sorted(margin_rows, key=lambda x: x.get("date", ""))
    if not rows:
        return 50.0, {
            "date": None,
            "marginBalanceLots": None, "marginChangeLots": None, "marginChange5dLots": None,
            "marginChange5dPct": 0.0,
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
    m_chg5_pct = round((m_chg5 / max(100, m_ref5)) * 100.0, 2)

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
        "marginChange5dPct": m_chg5_pct,
        "shortBalanceLots": s_today,
        "shortChangeLots": s_chg,
        "shortMarginRatioPct": ratio,
    }


def analyze_stock_revenue(rev_rows: List[Dict[str, Any]]) -> Tuple[Optional[float], Dict[str, Any]]:
    if not rev_rows:
        return None, {
            "latestMonth": None, "latestRevenueBillion": None,
            "latestYoyPct": None, "prevYoyPct": None, "avg3mYoyPct": None, "series": [],
        }

    by_ym: Dict[Tuple[int, int], float] = {}
    for r in rev_rows:
        y = int(base.safe_float(r.get("revenue_year")))
        m = int(base.safe_float(r.get("revenue_month")))
        rev = base.safe_float(r.get("revenue"))
        if y > 2000 and 1 <= m <= 12 and rev > 0:
            by_ym[(y, m)] = rev

    sorted_yms = sorted(by_ym.keys())
    if not sorted_yms:
        return None, {
            "latestMonth": None, "latestRevenueBillion": None,
            "latestYoyPct": None, "prevYoyPct": None, "avg3mYoyPct": None, "series": [],
        }

    series = []
    for y, m in sorted_yms[-12:]:
        rev_b = round(by_ym[(y, m)] / 1e8, 2)
        prev_y = by_ym.get((y - 1, m))
        yoy = round(((by_ym[(y, m)] / prev_y) - 1.0) * 100.0, 2) if (prev_y and prev_y > 0) else None
        series.append({"ym": f"{y}-{m:02d}", "revenueBillion": rev_b, "yoyPct": yoy})

    valid_yoys = [s["yoyPct"] for s in series if s["yoyPct"] is not None]
    latest = series[-1]
    latest_yoy = latest["yoyPct"]
    prev_yoy = series[-2]["yoyPct"] if len(series) >= 2 else None
    avg3m = round(sum(valid_yoys[-3:]) / len(valid_yoys[-3:]), 2) if valid_yoys else None

    if latest_yoy is None:
        return None, {
            "latestMonth": latest["ym"], "latestRevenueBillion": latest["revenueBillion"],
            "latestYoyPct": None, "prevYoyPct": prev_yoy, "avg3mYoyPct": None, "series": series,
        }

    ref_yoy = 0.6 * latest_yoy + 0.4 * (avg3m if avg3m is not None else latest_yoy)
    score = round(base.clamp(50.0 + (ref_yoy / 35.0) * 35.0, 10.0, 94.0), 1)
    return score, {
        "latestMonth": latest["ym"],
        "latestRevenueBillion": latest["revenueBillion"],
        "latestYoyPct": latest_yoy,
        "prevYoyPct": prev_yoy,
        "avg3mYoyPct": avg3m,
        "series": series,
    }


def analyze_s7_bullwhip(
    bs_rows: List[Dict[str, Any]],
    fs_rows: List[Dict[str, Any]],
    is_etf: bool,
) -> Dict[str, Any]:
    """
    Alpha-Seeker V37.4 S7 同口徑期別斷言機：
    嚴格使用同一季報期別（YYYY-MM-DD vs (YYYY-1)-MM-DD）計算：
    長鞭指標 (pp) = 該季存貨 YoY% − 同季營收 YoY%
    """
    if is_etf:
        return {
            "available": False,
            "isEtf": True,
            "quarterDate": None,
            "inventoryYoyPct": None,
            "quarterRevYoyPct": None,
            "bullwhipPp": None,
            "l2Status": "ETF 不適用（中性）",
            "l2Coef": 0.80,
        }

    inv_by_date: Dict[str, float] = {}
    for r in bs_rows:
        if r.get("type") == "Inventories" and r.get("date"):
            v = base.safe_float(r.get("value"))
            if v > 0:
                inv_by_date[str(r["date"])] = v

    rev_by_date: Dict[str, float] = {}
    for r in fs_rows:
        if r.get("type") == "Revenue" and r.get("date"):
            v = base.safe_float(r.get("value"))
            if v > 0:
                rev_by_date[str(r["date"])] = v

    # Find latest quarter present in BOTH balance sheet & income statement that also has same quarter 1 year earlier
    common_dates = sorted(set(inv_by_date.keys()) & set(rev_by_date.keys()), reverse=True)
    matched = None
    for d in common_dates:
        if len(d) != 10:
            continue
        prev_y_d = f"{int(d[:4]) - 1}{d[4:]}"
        if prev_y_d in inv_by_date and prev_y_d in rev_by_date:
            matched = (d, prev_y_d)
            break

    if not matched:
        return {
            "available": False,
            "isEtf": False,
            "quarterDate": None,
            "inventoryYoyPct": None,
            "quarterRevYoyPct": None,
            "bullwhipPp": None,
            "l2Status": "財報缺漏（保守）",
            "l2Coef": 0.55,
        }

    cur_d, prev_d = matched
    inv_yoy = round((inv_by_date[cur_d] / inv_by_date[prev_d] - 1.0) * 100.0, 1)
    rev_yoy = round((rev_by_date[cur_d] / rev_by_date[prev_d] - 1.0) * 100.0, 1)
    pp = round(inv_yoy - rev_yoy, 1)

    if pp <= -5.0:
        l2_status, l2_coef = "正向去化", 1.00
    elif pp <= 5.0:
        l2_status, l2_coef = "庫存中性", 0.80
    elif pp <= 15.0:
        l2_status, l2_coef = "庫存堆積風險", 0.55
    else:
        l2_status, l2_coef = "重度庫存警戒", 0.30

    return {
        "available": True,
        "isEtf": False,
        "quarterDate": cur_d,
        "inventoryYoyPct": inv_yoy,
        "quarterRevYoyPct": rev_yoy,
        "bullwhipPp": pp,
        "l2Status": l2_status,
        "l2Coef": l2_coef,
    }


# ---------------------------------------------------------------------------
# Alpha-Seeker V37.4: S2 (5-in-1), S3 (Bubble), GATE, Entry/Exit & 3-Layer Chain
# ---------------------------------------------------------------------------

def build_alpha_seeker_decision(
    sb: Dict[str, Any],
    l1_macro: Dict[str, Any],
    composite_score: float,
) -> Dict[str, Any]:
    p = sb["price"]
    ins = sb["institutional"]
    m = sb["margin"]
    rev = sb["revenue"]
    s7 = sb["bullwhip"]
    is_etf = sb["meta"]["isEtf"]

    close = p.get("close") or 0.0
    ma5 = p.get("ma5") or close
    ma10 = p.get("ma10") or close
    ma20 = p.get("ma20") or close
    ma60 = p.get("ma60") or close
    ma120 = p.get("ma120") or ma60
    atr14 = p.get("atr14") or (close * 0.025)
    macd = p.get("macd") or {}

    # 1. DCS (Data Credibility Score, 0-100%)
    checks = [
        ("股價與均線", close > 0),
        ("三大法人籌碼", ins.get("date") is not None),
        ("融資融券", m.get("date") is not None),
        ("個股新聞", sb["news"]["totalCount"] > 0),
    ]
    if not is_etf:
        checks.append(("月營收 YoY", rev.get("latestYoyPct") is not None))
        checks.append(("季報長鞭 S7", s7.get("available", False)))
    ok_cnt = sum(1 for _, ok in checks if ok)
    dcs_pct = round((ok_cnt / len(checks)) * 100.0, 1)
    missing_fields = [lbl for lbl, ok in checks if not ok]

    # 2. S2 Five-in-One Pure Boolean Matrix (Alpha-Seeker V37.4)
    c1_ma = bool(close > ma20 and ma20 > ma60 and ma60 >= ma120)
    c2_brk = bool((p.get("distHigh52wPct", 99) <= 5.0) or (close >= (p.get("high20dPrev") or close * 1.1) * 0.99))
    c3_short = bool(close > ma5 and close > ma10)
    c4_vol = bool((p.get("volRatio", 0) >= 1.2) and (p.get("avgVol5Lots", 0) >= p.get("avgVol20Lots", 1)))
    c5_macd = bool(macd.get("aboveZeroBull", False) and not macd.get("bearishDivergence", False))

    five_items = [
        {"key": "ma", "name": "均線多頭排列", "passed": c1_ma, "rule": "現價>20MA 且 20>60≥120MA"},
        {"key": "breakout", "name": "型態強勢突破", "passed": c2_brk, "rule": f"距年高 {p.get('distHigh52wPct', 0):.1f}%（≤5% 或創20日高）"},
        {"key": "short_ma", "name": "短均防守", "passed": c3_short, "rule": f"站穩 5MA({ma5:.1f}) 與 10MA({ma10:.1f})"},
        {"key": "volume", "name": "量能動能", "passed": c4_vol, "rule": f"量能比 {p.get('volRatio', 0):.2f}x（≥1.2x 且5日均量≥20日）"},
        {"key": "macd", "name": "MACD零軸多頭", "passed": c5_macd, "rule": f"DIF {macd.get('dif', 0):+.2f} / 無高檔頂背離"},
    ]
    five_score = sum(1 for x in five_items if x["passed"])
    if five_score == 5:
        l3_status, l3_coef = "動能匯聚", 1.00
    elif five_score == 4:
        l3_status, l3_coef = "動能匯聚", 0.85
    elif five_score == 3:
        l3_status, l3_coef = "動能發散", 0.50
    else:
        l3_status, l3_coef = "發散（僅觀察）", 0.25

    # 3. S3 Bubble / Overheat Check (0/5 ~ 5/5)
    b1_bias200 = bool(p.get("biasMa200Pct", 0) > 35.0)
    b2_slope20 = bool(p.get("return20dPct", 0) > 25.0)
    b3_margin = bool((m.get("marginChange5dPct", 0) > max(4.0, p.get("return5dPct", 0) + 2.0)))
    b4_rsi = bool((p.get("rsi14") or 50) >= 75.0)
    b5_churn = bool(p.get("volRatio", 0) >= 1.8 and (p.get("changePct", 0) < 0 or p.get("closePosPct", 50) < 35.0))

    bubble_flags = [
        {"name": "200MA 嚴重正乖離 (>35%)", "triggered": b1_bias200},
        {"name": "20 日急漲斜率加速 (>25%)", "triggered": b2_slope20},
        {"name": "融資增速超越股價增速", "triggered": b3_margin},
        {"name": "RSI14 超買區 (≥75)", "triggered": b4_rsi},
        {"name": "高檔爆量不漲／長上影", "triggered": b5_churn},
    ]
    bubble_count = sum(1 for x in bubble_flags if x["triggered"])
    overheat_warning = bubble_count >= 3
    if overheat_warning:
        l3_coef = round(l3_coef * 0.70, 2)

    # 4. Disciplined Entry / Stop-Loss / §5 E1 Tranche Exit Plan
    # Reference entry price: current close if converging, else breakout confirmation above max(close, ma10)
    entry_ref = round(close, 2) if close > 0 else 0.0
    low10 = p.get("low10d") or (close * 0.94)
    atr_stop = close - 1.8 * atr14
    struct_stop = low10 * 0.99
    # Keep stop-loss cleanly bounded between -4% and -11% below entry_ref
    raw_stop = max(atr_stop, struct_stop)
    min_stop = close * 0.89
    max_stop = close * 0.96
    stop_loss = round(base.clamp(raw_stop, min_stop, max_stop), 2) if close > 0 else 0.0
    risk_unit = max(0.01, entry_ref - stop_loss)
    stop_loss_pct = round(((stop_loss - entry_ref) / entry_ref) * 100.0, 2) if entry_ref > 0 else -6.0

    # §5 E1 Targets: T1 = +1.5R (sell 1/3, move stop to breakeven), T2 = +2.5R (sell 1/3, switch to trailing MA)
    target1 = round(entry_ref + 1.5 * risk_unit, 2)
    target2 = round(entry_ref + 2.5 * risk_unit, 2)
    t1_pct = round(((target1 - entry_ref) / entry_ref) * 100.0, 2) if entry_ref > 0 else 9.0
    t2_pct = round(((target2 - entry_ref) / entry_ref) * 100.0, 2) if entry_ref > 0 else 15.0
    rr_ratio = round((target2 - entry_ref) / risk_unit, 2) if risk_unit > 0 else 0.0

    # Objective Bull / Base / Bear Probabilities from composite score + S3 overheat adjustment
    bull_prob = base.clamp(0.15 + (composite_score / 100.0) * 0.45 - (0.15 if overheat_warning else 0.0), 0.10, 0.55)
    bear_prob = base.clamp(0.55 - (composite_score / 100.0) * 0.40 + (0.15 if l1_macro.get("g3VixTriggered") else 0.0), 0.15, 0.65)
    base_prob = max(0.10, 1.0 - bull_prob - bear_prob)
    tot_p = bull_prob + base_prob + bear_prob
    bull_prob, base_prob, bear_prob = round(bull_prob / tot_p, 2), round(base_prob / tot_p, 2), round(bear_prob / tot_p, 2)

    # Expected Value (%) net of Taiwan round-trip fee + tax (~0.585%)
    ev_pct = round(
        bull_prob * t2_pct + base_prob * t1_pct + bear_prob * stop_loss_pct - 0.585,
        2,
    )

    # 5. §3 GATE Capping & Discounting Engine (G1, G3, G5, G6)
    g1_trig = dcs_pct < 60.0
    g3_trig = bool(l1_macro.get("g3VixTriggered", False))
    g5_trig = bool(
        (not is_etf)
        and rev.get("latestYoyPct") is not None
        and rev.get("prevYoyPct") is not None
        and rev["latestYoyPct"] < 0
        and rev["prevYoyPct"] < 0
        and p.get("distHigh52wPct", 99) <= 5.0
    )
    g6_trig = bool(ev_pct <= 0.0 or rr_ratio < 1.5)

    gates = [
        {
            "id": "G1", "name": "數據誠信", "triggered": g1_trig, "discount": 0.5 if g1_trig else 1.0,
            "detail": f"DCS 覆蓋率 {dcs_pct:.0f}%" + (f"（缺：{','.join(missing_fields)}）" if missing_fields else "（全數驗證）"),
        },
        {
            "id": "G3", "name": "VIX 波動防禦", "triggered": g3_trig, "discount": 0.5 if g3_trig else 1.0,
            "detail": f"美股 VIX {l1_macro.get('vixValue', '--')}" + ("（>30 觸發防禦）" if g3_trig else "（安全區間）"),
        },
        {
            "id": "G5", "name": "基本面背離", "triggered": g5_trig, "discount": 0.4 if g5_trig else 1.0,
            "detail": "月營收連兩月負成長卻創高（強制降級）" if g5_trig else "無營收連兩月負成長創高背離",
        },
        {
            "id": "G6", "name": "期望值與盈虧比", "triggered": g6_trig, "discount": 0.0 if g6_trig else 1.0,
            "detail": f"淨期望值 {ev_pct:+.2f}% · 盈虧比 {rr_ratio:.2f}" + ("（未達門檻，禁止建倉）" if g6_trig else "（>0 且 ≥1.5 通過）"),
        },
    ]

    gate_discount = 1.0
    for g in gates:
        gate_discount *= g["discount"]
    gate_discount = round(gate_discount, 2)

    # 6. §9.4 Max Exposure Y% Calculation (Rounded to nearest 5%)
    l1_status = l1_macro.get("l1Status", "中性")
    env_coef = float(l1_macro.get("envCoef", 0.80))
    l2_coef = float(s7.get("l2Coef", 0.80))

    raw_y = 100.0 * env_coef * l2_coef * l3_coef * gate_discount
    raw_y_rounded = round(raw_y, 1)
    y_pct = int(round(raw_y / 5.0) * 5)
    y_pct = max(0, min(80, y_pct))
    zero_reasons = []
    if five_score <= 2:
        zero_reasons.append(f"L3 五合一僅 {five_score}/5（未達 3/5 進場門檻）")
    if g6_trig:
        zero_reasons.append("觸發 G6 期望值／盈虧比風控閘門")
    if y_pct < 10:
        zero_reasons.append(f"折算部位 {y_pct}% 低於 10% 最小建倉門檻")
    if zero_reasons:
        y_pct = 0
    zero_reason_text = "、".join(zero_reasons) if y_pct == 0 else ""

    # 7. §9.5 Tactical Dictionary & Entry/Exit Action Guidance
    is_converging = five_score >= 4
    tactical_dict = {
        ("偏多", True): "突破關鍵均線分批建倉，嚴格依 E1 三批出場紀律執行。",
        ("偏多", False): "大盤偏多但個股五合一未達 4/5，先掛觀察清單，待站穩 5/10MA 再動作。",
        ("中性", True): "大盤中性震盪，縮小單筆部位分批試單，觸及第一目標即減碼 1/3 鎖利。",
        ("中性", False): "大盤中性且個股動能發散，紀律觀望、不新增部位。",
        ("偏空", True): "大盤偏空警戒，僅允許極輕倉短打，觸第一目標即出 1/3 並將停損上移至成本。",
        ("偏空", False): "大盤偏空且個股發散，嚴禁接刀攤平；持倉者依跌破均線紀律逢高減碼。",
    }
    tactical_guidance = tactical_dict.get((l1_status, is_converging), "紀律觀望，等待五合一動能匯聚。")

    # Final Arbitration Rating (Capped by GATE + 5-in-1)
    if g6_trig or y_pct == 0:
        final_rating = "觀望不建倉"
        action_badge = "觀望"
        entry_zone_text = f"暫不建倉｜須待站穩 5MA({ma5:.1f}) & 10MA({ma10:.1f}) 且五合一達 4/5 以上"
    elif g1_trig or g5_trig or not is_converging:
        final_rating = "中性持有 / 觀察"
        action_badge = "觀察"
        entry_zone_text = f"先觀察不追價｜關鍵轉強點 {max(ma5, ma10):.1f} 元以上"
    elif y_pct >= 55 and composite_score >= 65 and not overheat_warning:
        final_rating = "偏多順勢分批建倉"
        action_badge = "分批建倉"
        entry_low = round(min(close, max(ma10, close - 0.6 * atr14)), 2)
        entry_zone_text = f"右側分批區 {entry_low:.1f} ～ {entry_ref:.1f} 元（不追高於 5MA 過遠）"
    else:
        final_rating = "輕倉試單 / 嚴守風控"
        action_badge = "輕倉試單"
        entry_low = round(min(close, max(ma20, close - 0.8 * atr14)), 2)
        entry_zone_text = f"回測支撐試單區 {entry_low:.1f} ～ {entry_ref:.1f} 元（嚴守停損）"

    # Trailing exit reference for existing holders
    trail_ma = ma10 if close > ma10 else ma20
    exit_hold_guidance = (
        f"若已持倉：跌破 10MA({ma10:.1f}) 減碼一半，跌破 20MA({ma20:.1f}) 或停損 {stop_loss:.1f} 元紀律出場；嚴禁向下攤平（E2）。"
        if close >= ma20
        else f"若已持倉：現價已低於月線 20MA({ma20:.1f})，反彈至 10MA({ma10:.1f})～20MA 壓力區逢高減碼，破 {stop_loss:.1f} 元停損。"
    )

    return {
        "dcsPct": dcs_pct,
        "missingFields": missing_fields,
        "l1": {
            "status": l1_status,
            "envCoef": env_coef,
            "marketScore": l1_macro.get("compositeScore"),
            "vixValue": l1_macro.get("vixValue"),
        },
        "l2": s7,
        "l3": {
            "status": l3_status,
            "coef": l3_coef,
            "fiveInOneScore": five_score,
            "fiveInOneItems": five_items,
            "bubbleCount": bubble_count,
            "overheatWarning": overheat_warning,
            "bubbleFlags": bubble_flags,
        },
        "gates": gates,
        "gateDiscount": gate_discount,
        "finalRating": final_rating,
        "actionBadge": action_badge,
        "maxExposurePct": y_pct,
        "rawExposurePct": raw_y_rounded,
        "zeroReason": zero_reason_text,
        "exposureFormula": f"100% × L1({env_coef:.2f}) × L2({l2_coef:.2f}) × L3({l3_coef:.2f}) × GATE({gate_discount:.2f})",
        "tacticalGuidance": tactical_guidance,
        "entryExit": {
            "entryRef": entry_ref,
            "entryZoneText": entry_zone_text,
            "stopLoss": stop_loss,
            "stopLossPct": stop_loss_pct,
            "stopLossRule": f"跌破 {stop_loss:.1f} 元（{stop_loss_pct:+.1f}%，依 1.8×ATR14 與 10 日前低取嚴）",
            "target1": target1,
            "target1Pct": t1_pct,
            "target1Rule": f"觸 {target1:.1f} 元（+{t1_pct:.1f}% / 1.5R）出 1/3，停損上移至成本 {entry_ref:.1f} 元",
            "target2": target2,
            "target2Pct": t2_pct,
            "target2Rule": f"觸 {target2:.1f} 元（+{t2_pct:.1f}% / 2.5R）再出 1/3，剩餘改守均線移動停利",
            "trailingRule": f"最後 1/3 順勢抱波段，收盤跌破 {trail_ma:.1f} 元（關鍵均線）全數停利",
            "holderAdvice": exit_hold_guidance,
            "riskRewardRatio": rr_ratio,
            "expectedValuePct": ev_pct,
            "atr14": atr14,
            "probs": {"bull": int(round(bull_prob * 100)), "base": int(round(base_prob * 100)), "bear": int(round(bear_prob * 100))},
        },
    }


# ---------------------------------------------------------------------------
# Stock-Specific News Fetch & Batch Gemini AI Analysis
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
        cleaned.append(base.score_news_item(it))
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


def enrich_stocks_with_gemini(stock_bundles: List[Dict[str, Any]]) -> Tuple[Optional[str], int]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None, 0

    models = base.discover_gemini_flash_models(api_key)
    used_model = None
    rated_stocks = 0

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
            s7 = sb["bullwhip"]
            news_items = sb["_rawScoredNews"][:12]
            lines = [f"  {i}|{n['title']}" for i, n in enumerate(news_items)]
            stock_blocks.append(
                f"=== {code} {name} ({sb['meta']['sector']}) ===\n"
                f"數據: 收盤 {p['close']} ({p['changePct']:+.2f}%), 月線乖離 {p['biasMa20Pct']:+.1f}%, "
                f"法人5日 {ins['sum5dTotalLots']:+d}張, 月營收YoY {rev.get('latestYoyPct')}%, "
                f"季報長鞭 {s7.get('bullwhipPp')}pp ({s7.get('l2Status')})\n"
                f"新聞(id|標題):\n" + ("\n".join(lines) if lines else "  (無近10日新聞)")
            )

        prompt = f"""你是台灣大型投信的資深個股量化分析師。請針對以下 {len(chunk)} 檔台灣個股的近期新聞、籌碼與季報庫存長鞭數據，進行嚴格去軟文化的語意判讀，並輸出**嚴格合法 JSON**（不要加任何說明文字）。

{chr(10).join(stock_blocks)}

【評分規則】
1. 嚴格過濾投顧喊進文、理財教學文、泛泛提及但非主角的雜訊新聞 ➔ 一律歸為 `neutral`（score -10~+10）。
2. 實質基本面（訂單、法說、財測、營收爆發／衰退、產品認證、法人大買／大賣、目標價調升／調降）才給實質正負分（-100 到 +100）。
3. 每檔個股提供 2 句精煉繁體中文 `aiSummary`（點出操作紀律核心：多空共振或籌碼／長鞭風險）、一句 `bullPoint`（主要利多支撐）與一句 `bearPoint`（主要風險警戒）。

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
        for model_name in models[:6]:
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

    start_1y = (NOW_TW - dt.timedelta(days=375)).strftime("%Y-%m-%d")
    start_50d = (NOW_TW - dt.timedelta(days=65)).strftime("%Y-%m-%d")
    start_35d = (NOW_TW - dt.timedelta(days=45)).strftime("%Y-%m-%d")
    start_26m = (NOW_TW - dt.timedelta(days=800)).strftime("%Y-%m-%d")

    price_rows: List[Dict[str, Any]] = []
    inst_rows: List[Dict[str, Any]] = []
    margin_rows: List[Dict[str, Any]] = []
    rev_rows: List[Dict[str, Any]] = []
    bs_rows: List[Dict[str, Any]] = []
    fs_rows: List[Dict[str, Any]] = []

    try:
        price_rows = base.fetch_finmind("TaiwanStockPrice", start_1y, data_id=code)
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
        try:
            bs_rows = base.fetch_finmind("TaiwanStockBalanceSheet", start_26m, data_id=code)
        except Exception as e:
            print(f"[警告] {code} 資產負債表失敗: {e}")
        try:
            fs_rows = base.fetch_finmind("TaiwanStockFinancialStatements", start_26m, data_id=code)
        except Exception as e:
            print(f"[警告] {code} 損益表失敗: {e}")

    tech_score, price_info, price_series, avg_vol20 = analyze_price_and_tech(price_rows)
    inst_score, inst_info, inst_daily_map = analyze_stock_institutional(inst_rows, avg_vol20)
    margin_score, margin_info = analyze_stock_margin(margin_rows, price_info.get("return5dPct", 0.0))
    rev_score, rev_info = analyze_stock_revenue(rev_rows)
    s7_info = analyze_s7_bullwhip(bs_rows, fs_rows, is_etf)

    for pt in price_series:
        inst_day = inst_daily_map.get(pt["date"], {})
        pt["foreignLots"] = inst_day.get("foreign", 0)
        pt["trustLots"] = inst_day.get("trust", 0)
        pt["instTotalLots"] = inst_day.get("total", 0)

    raw_scored_news = fetch_stock_news(code, name, limit=18)
    news_summary = summarize_stock_news(raw_scored_news)

    print(
        f"[OK] {code} {name}: 收盤 {price_info['close']} ({price_info['changePct']:+.2f}%) | "
        f"法人5日 {inst_info['sum5dTotalLots']:+d}張 | 長鞭 {s7_info['bullwhipPp']}pp | 新聞 {len(raw_scored_news)}則"
    )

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
        "bullwhip": s7_info,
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


def finalize_stock_scores(sb: Dict[str, Any], l1_macro: Dict[str, Any]) -> Dict[str, Any]:
    s_news = sb["news"]["score"]
    s_inst = sb["_scores"]["inst"]
    s_tech = sb["_scores"]["tech"]
    s_margin = sb["_scores"]["margin"]
    s_rev = sb["_scores"]["rev"]

    if s_rev is not None:
        w_news, w_inst, w_tech, w_rev, w_margin = 0.35, 0.25, 0.20, 0.10, 0.10
        composite = round(base.clamp(w_news * s_news + w_inst * s_inst + w_tech * s_tech + w_rev * s_rev + w_margin * s_margin, 0.0, 100.0), 1)
    else:
        w_news, w_inst, w_tech, w_rev, w_margin = 0.35, 0.30, 0.25, 0.0, 0.10
        composite = round(base.clamp(w_news * s_news + w_inst * s_inst + w_tech * s_tech + w_margin * s_margin, 0.0, 100.0), 1)

    label_info = base.get_sentiment_label(composite)
    alpha_decision = build_alpha_seeker_decision(sb, l1_macro, composite)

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
            "detail": f"今日 {p['changePct']:+.2f}% · 月線乖離 {p['biasMa20Pct']:+.1f}% · 五合一 {alpha_decision['l3']['fiveInOneScore']}/5",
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

    rule_summary = (
        f"{sb['meta']['name']}({sb['meta']['code']}) 綜合情緒 {composite:.1f} 分（{label_info['label']}），"
        f"三層決策鏈仲裁為【{alpha_decision['finalRating']}】（建議最高曝險 {alpha_decision['maxExposurePct']}%，"
        f"五合一 {alpha_decision['l3']['fiveInOneScore']}/5，長鞭 {sb['bullwhip']['l2Status']}）。"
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
    sb["alphaDecision"] = alpha_decision
    sb["factors"] = factors
    sb.pop("_scores", None)
    sb.pop("_rawScoredNews", None)
    return sb


def resolve_new_stock_metadata(code: str, fallback_name: str = "") -> Dict[str, Any]:
    """Auto-resolve official stock name, sector, and market (TWSE/TPEx) from FinMind TaiwanStockInfo."""
    is_etf = code.startswith("00")
    info = {
        "code": code,
        "name": fallback_name or code,
        "sector": "ETF" if is_etf else "台股",
        "market": "TWSE",
        "isEtf": is_etf,
    }
    try:
        rows = base.fetch_finmind("TaiwanStockInfo", (NOW_TW - dt.timedelta(days=30)).strftime("%Y-%m-%d"), data_id=code)
        if rows:
            latest = rows[-1]
            if latest.get("stock_name"):
                info["name"] = str(latest["stock_name"]).strip()
            if latest.get("industry_category"):
                cat = str(latest["industry_category"]).strip()
                if cat and cat != "ETF":
                    info["sector"] = cat.replace("業", "")
            mtype = str(latest.get("type", "")).lower()
            info["market"] = "TPEx" if "tpex" in mtype else "TWSE"
            if "etf" in str(latest.get("industry_category", "")).lower() or code.startswith("00"):
                info["isEtf"] = True
                info["sector"] = "ETF"
    except Exception as e:
        print(f"[警告] FinMind 查詢新個股 {code} 基本資料失敗: {e}")
    return info


def apply_tracked_stocks_override(tracked: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    If TRACKED_STOCKS_OVERRIDE env var is provided (from web UI 'Manage Stocks' dispatch),
    update scripts/tracked_stocks.json cleanly while preserving existing metadata and resolving new codes.
    """
    override_raw = os.environ.get("TRACKED_STOCKS_OVERRIDE", "").strip()
    if not override_raw:
        return tracked

    print(f"[追蹤清單更新] 收到前端傳入新清單: {override_raw}")
    existing_map = {str(item["code"]).upper(): item for item in tracked}

    # Parse comma-separated codes or "code:name" pairs (e.g. "2330,2317,8299:群聯")
    new_list: List[Dict[str, Any]] = []
    seen = set()
    for token in re.split(r"[,;\s]+", override_raw):
        token = token.strip()
        if not token:
            continue
        if ":" in token:
            raw_code, raw_name = token.split(":", 1)
        else:
            raw_code, raw_name = token, ""
        code = re.sub(r"[^0-9A-Za-z]", "", raw_code).upper()
        if not re.match(r"^\d{4,6}[A-Z]?$", code) or code in seen:
            continue
        seen.add(code)
        if code in existing_map:
            new_list.append(existing_map[code])
        else:
            meta = resolve_new_stock_metadata(code, raw_name.strip())
            print(f"[新增個股] {meta['code']} {meta['name']} ({meta['sector']} / {meta['market']})")
            new_list.append(meta)
        if len(new_list) >= 20:
            break

    if not new_list:
        print("[警告] 新清單解析為空，維持原清單不變")
        return tracked

    TRACKED_PATH.write_text(json.dumps(new_list, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[OK] 已將新追蹤清單（共 {len(new_list)} 檔）寫入 {TRACKED_PATH}")
    return new_list


def main() -> int:
    print(f"=== 開始抓取個股＋Alpha-Seeker V37 風控與進出場決策 ({NOW_TW.strftime('%Y-%m-%d %H:%M:%S')} TST) ===")
    l1_macro = load_market_l1()
    print(f"[L1 宏觀封包] 狀態={l1_macro['l1Status']} | 環境係數={l1_macro['envCoef']} | VIX={l1_macro['vixValue']}")

    tracked = json.loads(TRACKED_PATH.read_text(encoding="utf-8"))
    tracked = apply_tracked_stocks_override(tracked)
    bundles: List[Dict[str, Any]] = []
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
    active_codes = {sb["meta"]["code"] for sb in bundles}
    for old_file in OUT_DIR.glob("*.json"):
        if old_file.name != "index.json" and old_file.stem not in active_codes:
            try:
                old_file.unlink()
            except Exception:
                pass
    index_items = []
    for sb in bundles:
        final = finalize_stock_scores(sb, l1_macro)
        code = final["meta"]["code"]
        ad = final["alphaDecision"]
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
            "actionBadge": ad["actionBadge"],
            "finalRating": ad["finalRating"],
            "maxExposurePct": ad["maxExposurePct"],
            "fiveInOneScore": ad["l3"]["fiveInOneScore"],
            "bullwhipPp": final["bullwhip"].get("bullwhipPp"),
            "inst5dLots": final["institutional"]["sum5dTotalLots"],
            "latestYoyPct": final["revenue"].get("latestYoyPct"),
            "aiEnabled": final["aiAnalysis"]["enabled"],
        })

    index_payload = {
        "updatedAt": NOW_TW.isoformat(),
        "updatedAtDisplay": NOW_TW.strftime("%Y/%m/%d %H:%M (台北時間)"),
        "aiEngine": used_model or "lexicon",
        "l1Macro": l1_macro,
        "count": len(index_items),
        "stocks": index_items,
    }
    (OUT_DIR / "index.json").write_text(json.dumps(index_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n=== 完成！已輸出 {len(index_items)} 檔個股 Alpha-Seeker 決策資料至 {OUT_DIR} ===")
    for it in sorted(index_items, key=lambda x: (x["maxExposurePct"], x["compositeScore"]), reverse=True):
        print(
            f"  {it['code']} {it['name']}: 評級={it['actionBadge']} | Y%={it['maxExposurePct']}% | "
            f"五合一={it['fiveInOneScore']}/5 | 長鞭={it['bullwhipPp']}pp | 情緒={it['compositeScore']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
