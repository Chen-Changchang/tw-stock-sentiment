(() => {
  "use strict";

  const GH_TOKEN_KEY = "tw_pulse_gh_pat_v1";
  const GH_REPO = "Chen-Changchang/tw-stock-sentiment";
  const GH_WORKFLOW = "update-sentiment.yml";
  const isMobileViewport = () => window.matchMedia("(max-width: 820px)").matches;

  const state = {
    indexData: null,
    stockLookup: {},
    draftStocks: [],
    currentCode: null,
    stockData: null,
    sortBy: "exposure",
    palette: localStorage.getItem("tw_pulse_palette") || "tw",
    shareMode: "weighted",
    newsView: isMobileViewport() ? "bullish" : "split",
    isUpdating: false,
    charts: {
      gauge: null,
      priceInst: null,
      revenue: null,
    },
  };

  function $(id) {
    return document.getElementById(id);
  }

  function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function getPaletteColors() {
    const isTw = state.palette === "tw";
    return {
      bull: isTw ? "#ef4444" : "#10b981",
      bullBright: isTw ? "#f87171" : "#34d399",
      bear: isTw ? "#10b981" : "#ef4444",
      bearBright: isTw ? "#34d399" : "#f87171",
      neutral: "#94a3b8",
      accent: "#38bdf8",
      warn: "#f59e0b",
    };
  }

  function getScoreColor(score) {
    const c = getPaletteColors();
    if (score >= 60) return c.bullBright;
    if (score <= 42) return c.bearBright;
    return "#f59e0b";
  }

  function formatSigned(val, decimals = 2, suffix = "") {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
    const num = Number(val);
    return `${num > 0 ? "+" : ""}${num.toFixed(decimals)}${suffix}`;
  }

  function formatSignedInt(val, suffix = "") {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "--";
    const n = Math.round(Number(val));
    return `${n > 0 ? "+" : ""}${n.toLocaleString()}${suffix}`;
  }

  function formatRelativeTime(ageHours, isoStr) {
    if (typeof ageHours === "number" && !Number.isNaN(ageHours)) {
      if (ageHours < 1) return `${Math.max(1, Math.round(ageHours * 60))} 分鐘前`;
      if (ageHours < 24) return `${ageHours.toFixed(1)} 小時前`;
      return `${Math.floor(ageHours / 24)} 天前`;
    }
    return isoStr ? isoStr.slice(5, 16).replace("T", " ") : "";
  }

  function applyPalette(palette) {
    state.palette = palette;
    document.documentElement.setAttribute("data-palette", palette);
    localStorage.setItem("tw_pulse_palette", palette);
    $("paletteToggleLabel").textContent = palette === "tw" ? "紅漲綠跌" : "綠漲紅跌";
    if (state.indexData) renderSelectorStrip();
    if (state.stockData) {
      renderOverview();
      renderFactors();
      renderGaugeChart();
      renderPriceInstChart();
      renderRevenueChart();
    }
  }

  function syncNewsTabsUI() {
    document.querySelectorAll(".view-tab").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-news-view") === state.newsView);
    });
  }

  // --- Data Loading ---
  async function loadIndexAndInitialStock() {
    try {
      const res = await fetch(`data/stocks/index.json?t=${Date.now()}`, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      state.indexData = await res.json();

      $("stockUpdatedAt").textContent = `更新：${state.indexData.updatedAtDisplay || ""}`;
      const aiBadge = $("stockAiBadge");
      const engine = state.indexData.aiEngine || "lexicon";
      if (engine !== "lexicon") {
        aiBadge.textContent = "✨ Gemini AI 個股語意";
        aiBadge.title = `模型：${engine}`;
        aiBadge.classList.add("is-ai");
      } else {
        aiBadge.textContent = "📖 規則詞典模式";
        aiBadge.classList.remove("is-ai");
      }

      const params = new URLSearchParams(window.location.search);
      const requested = (params.get("id") || "").trim().toUpperCase();
      const codes = (state.indexData.stocks || []).map((s) => s.code);
      const initialCode = codes.includes(requested) ? requested : (codes[0] || "2330");

      renderSelectorStrip();
      await selectStock(initialCode, false);
    } catch (err) {
      const banner = $("statusBanner");
      banner.classList.remove("hidden");
      banner.textContent = `⚠️ 無法讀取精選個股資料（${err.message}）。請確認已執行過個股抓取腳本或點擊右上角「↻ 更新」。`;
    }
  }

  async function selectStock(code, updateUrl = true) {
    state.currentCode = code;
    renderSelectorStrip();
    if (updateUrl) {
      const url = new URL(window.location.href);
      url.searchParams.set("id", code);
      window.history.replaceState({}, "", url.toString());
    }
    try {
      const res = await fetch(`data/stocks/${encodeURIComponent(code)}.json?t=${Date.now()}`, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      state.stockData = await res.json();
      window.__TW_PULSE_CTX__ = {
        page: "stock",
        indexData: state.indexData,
        stockData: state.stockData,
        currentCode: state.currentCode,
      };
      window.dispatchEvent(new CustomEvent("twpulse:context-updated"));
      document.title = `${state.stockData.meta.code} ${state.stockData.meta.name}｜TW PULSE 個股情緒`;
      renderStockAll();
    } catch (err) {
      const banner = $("statusBanner");
      banner.classList.remove("hidden");
      banner.textContent = `⚠️ 無法載入 ${code} 個股資料（${err.message}）。`;
    }
  }

  function renderSelectorStrip() {
    const list = (state.indexData?.stocks || []).slice();
    if (state.sortBy === "exposure") {
      list.sort((a, b) => (b.maxExposurePct || 0) - (a.maxExposurePct || 0) || b.compositeScore - a.compositeScore);
    } else if (state.sortBy === "score") {
      list.sort((a, b) => b.compositeScore - a.compositeScore);
    } else if (state.sortBy === "change") {
      list.sort((a, b) => (b.changePct || 0) - (a.changePct || 0));
    }

    const strip = $("stockPillStrip");
    strip.innerHTML = list
      .map((s) => {
        const active = s.code === state.currentCode ? "is-active" : "";
        const chgCls = s.changePct > 0 ? "val-up" : s.changePct < 0 ? "val-down" : "val-flat";
        const scColor = getScoreColor(s.compositeScore);
        const yTag = s.maxExposurePct !== undefined ? `<span class="sp-y">Y:${s.maxExposurePct}%</span>` : "";
        return `
          <button type="button" class="stock-pill-btn ${active}" data-stock-code="${escapeHtml(s.code)}">
            <span class="sp-name">${escapeHtml(s.name)} <small class="mono">${escapeHtml(s.code)}</small> ${yTag}</span>
            <span class="sp-metrics mono">
              <strong style="color:${scColor}">${Number(s.compositeScore).toFixed(0)}分</strong>
              <span class="${chgCls}">${formatSigned(s.changePct, 2, "%")}</span>
            </span>
          </button>
        `;
      })
      .join("");

    strip.querySelectorAll("[data-stock-code]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const c = btn.getAttribute("data-stock-code");
        if (c && c !== state.currentCode) selectStock(c, true);
      });
    });
  }

  function renderStockAll() {
    if (!state.stockData) return;
    renderOverview();
    renderAlphaDecision();
    renderFactors();
    renderNewsPanel();
    renderNewsLists();
    renderChipsAndMargin();
    renderGaugeChart();
    renderPriceInstChart();
    renderRevenueChart();
  }

  // --- Alpha-Seeker V37.4 Risk Chain & Entry/Exit Decision Card ---
  function renderAlphaDecision() {
    const ad = state.stockData.alphaDecision;
    const sec = $("sec-stock-decision");
    if (!ad) {
      sec.classList.add("hidden");
      return;
    }
    sec.classList.remove("hidden");

    const yPct = Number(ad.maxExposurePct || 0);
    $("stockDcsPill").textContent = `DCS ${Number(ad.dcsPct || 0).toFixed(0)}%`;

    const rBadge = $("alphaRatingBadge");
    rBadge.textContent = ad.finalRating || "--";
    rBadge.className = `sentiment-badge ${
      yPct >= 45 ? "bg-up-soft" : yPct === 0 ? "bg-down-soft" : ""
    }`;
    if (yPct > 0 && yPct < 45) {
      rBadge.style.background = "rgba(245, 158, 11, 0.16)";
      rBadge.style.color = "#fcd34d";
    } else {
      rBadge.style.background = "";
      rBadge.style.color = "";
    }

    $("alphaExposureBadge").textContent = `建議最高曝險 Y% = ${yPct}%`;
    $("chainL1Text").textContent = `${ad.l1.status} (${Number(ad.l1.envCoef).toFixed(2)})`;
    $("chainL2Text").textContent = `${ad.l2.l2Status} (${Number(ad.l2.l2Coef).toFixed(2)})`;
    $("chainL3Text").textContent = `${ad.l3.fiveInOneScore}/5 (${Number(ad.l3.coef).toFixed(2)})`;
    $("chainGateText").textContent = `×${Number(ad.gateDiscount).toFixed(2)}`;
    $("chainResultY").textContent = `${yPct}%`;

    $("tacticalGuidanceText").textContent = ad.tacticalGuidance || "";
    $("exposureFormulaText").textContent = ad.exposureFormula ? `（${ad.exposureFormula}）` : "";

    // Entry / Exit Plan
    const ee = ad.entryExit || {};
    $("eeActionTag").textContent = ad.actionBadge || "--";
    $("eeEntryZone").textContent = ee.entryZoneText || "--";
    $("eeAtrInfo").textContent = `ATR(14): ${Number(ee.atr14 || 0).toFixed(2)} 元 · 基準價: ${Number(ee.entryRef || 0).toFixed(2)} 元`;

    $("eeStopPrice").textContent = ee.stopLoss ? `${Number(ee.stopLoss).toFixed(2)} 元` : "--";
    $("eeStopPct").textContent = formatSigned(ee.stopLossPct, 1, "%");
    $("eeStopRule").textContent = ee.stopLossRule || "";

    $("eeT1Price").textContent = ee.target1 ? `${Number(ee.target1).toFixed(2)} 元` : "--";
    $("eeT1Pct").textContent = formatSigned(ee.target1Pct, 1, "%");
    $("eeT1Rule").textContent = ee.target1Rule || "";

    $("eeT2Price").textContent = ee.target2 ? `${Number(ee.target2).toFixed(2)} 元` : "--";
    $("eeT2Pct").textContent = formatSigned(ee.target2Pct, 1, "%");
    $("eeT2Rule").textContent = ee.target2Rule || "";

    const rrEl = $("eeRrVal");
    rrEl.textContent = `${Number(ee.riskRewardRatio || 0).toFixed(2)}`;
    rrEl.className = ee.riskRewardRatio >= 1.5 ? "val-up" : "val-down";

    const evEl = $("eeEvVal");
    evEl.textContent = formatSigned(ee.expectedValuePct, 2, "%");
    evEl.className = ee.expectedValuePct > 0 ? "val-up" : "val-down";

    if (ee.probs) {
      $("eeProbsVal").textContent = `${ee.probs.bull}% / ${ee.probs.base}% / ${ee.probs.bear}%`;
    }
    $("eeHolderAdvice").textContent = ee.holderAdvice || "";
    $("eeTrailingRule").textContent = ee.trailingRule ? ` ｜ ${ee.trailingRule}` : "";

    // S2 5-in-1 Boolean Matrix
    const fiveScore = ad.l3.fiveInOneScore || 0;
    const fBadge = $("fiveScoreBadge");
    fBadge.textContent = `${fiveScore}/5 · ${ad.l3.status}`;
    fBadge.className = `metric-pill mono ${fiveScore >= 4 ? "bg-up-soft" : fiveScore <= 2 ? "bg-down-soft" : ""}`;

    $("fiveInOneList").innerHTML = (ad.l3.fiveInOneItems || [])
      .map(
        (it) => `
        <div class="check-row ${it.passed ? "is-pass" : "is-fail"}">
          <span class="chk-ico">${it.passed ? "✅" : "❌"}</span>
          <div class="chk-body">
            <strong>${escapeHtml(it.name)}</strong>
            <span>${escapeHtml(it.rule)}</span>
          </div>
        </div>
      `
      )
      .join("");

    // GATE Checks
    const gBadge = $("gateDiscountBadge");
    gBadge.textContent = `折扣 ×${Number(ad.gateDiscount).toFixed(2)}`;
    gBadge.className = `metric-pill mono ${ad.gateDiscount < 1 ? "bg-down-soft" : "bg-up-soft"}`;

    $("gateList").innerHTML = (ad.gates || [])
      .map(
        (g) => `
        <div class="check-row ${g.triggered ? "is-fail" : "is-pass"}">
          <span class="chk-ico">${g.triggered ? "🛑" : "✅"}</span>
          <div class="chk-body">
            <strong>${escapeHtml(g.id)} ${escapeHtml(g.name)}</strong>
            <span>${escapeHtml(g.detail)}</span>
          </div>
        </div>
      `
      )
      .join("");

    // S3 Bubble Check
    const bCnt = ad.l3.bubbleCount || 0;
    const bBadge = $("bubbleScoreBadge");
    bBadge.textContent = ad.l3.overheatWarning ? `${bCnt}/5 過熱警示 (L3×0.7)` : `${bCnt}/5 正常`;
    bBadge.className = `metric-pill mono ${ad.l3.overheatWarning ? "bg-down-soft" : ""}`;

    $("bubbleList").innerHTML = (ad.l3.bubbleFlags || [])
      .map(
        (bf) => `<span class="bubble-chip ${bf.triggered ? "is-hot" : ""}">${bf.triggered ? "🔥 " : ""}${escapeHtml(bf.name)}</span>`
      )
      .join("");

    // S7 Bullwhip
    const s7 = ad.l2 || {};
    const s7Badge = $("s7StatusBadge");
    s7Badge.textContent = s7.l2Status || "--";
    s7Badge.className = `metric-pill ${
      s7.l2Coef >= 1.0 ? "bg-up-soft" : s7.l2Coef <= 0.55 ? "bg-down-soft" : ""
    }`;

    const ppEl = $("s7BullwhipPp");
    if (s7.available && s7.bullwhipPp !== null && s7.bullwhipPp !== undefined) {
      ppEl.textContent = `${formatSigned(s7.bullwhipPp, 1, " pp")}`;
      ppEl.className = `s7-big mono ${s7.bullwhipPp <= -5 ? "val-up" : s7.bullwhipPp > 5 ? "val-down" : "val-flat"}`;
      $("s7QuarterMeta").textContent = `季報同口徑期別：${s7.quarterDate}（存貨 YoY − 季營收 YoY）`;
      $("s7InvYoy").textContent = formatSigned(s7.inventoryYoyPct, 1, "%");
      $("s7RevYoy").textContent = formatSigned(s7.quarterRevYoyPct, 1, "%");
    } else {
      ppEl.textContent = s7.isEtf ? "ETF 不適用" : "缺季報";
      ppEl.className = "s7-big mono val-flat";
      $("s7QuarterMeta").textContent = s7.isEtf ? "市值型 ETF 無供應鏈存貨結構" : "尚無足夠跨年同季財報數據";
      $("s7InvYoy").textContent = "--";
      $("s7RevYoy").textContent = "--";
    }
    $("s7L2Coef").textContent = Number(s7.l2Coef || 0.8).toFixed(2);
  }

  // --- Overview ---
  function renderOverview() {
    const { meta, price, overview, aiAnalysis } = state.stockData;
    $("stockTitleName").textContent = meta.name;
    $("stockCodePill").textContent = meta.code;
    $("stockSectorPill").textContent = meta.sector || "台股";
    $("stockMarketPill").textContent = meta.market === "TPEx" ? "上櫃" : "上市";

    $("stockCloseVal").textContent = price.close !== null ? Number(price.close).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : "--";
    const chgEl = $("stockChangeBadge");
    chgEl.textContent = `${formatSigned(price.change, 2)} (${formatSigned(price.changePct, 2, "%")})`;
    chgEl.className = `ticker-change mono ${price.change > 0 ? "bg-up-soft" : price.change < 0 ? "bg-down-soft" : "val-flat"}`;
    $("stockPriceDate").textContent = `收盤 ${price.date || ""}`;

    const score = Number(overview.compositeScore || 50);
    const badge = $("stockSentimentBadge");
    badge.textContent = `${overview.label} · ${score.toFixed(1)}`;
    badge.className = `sentiment-badge ${score >= 60 ? "bg-up-soft" : score <= 42 ? "bg-down-soft" : ""}`;
    if (score > 42 && score < 60) {
      badge.style.background = "rgba(245, 158, 11, 0.16)";
      badge.style.color = "#fcd34d";
    } else {
      badge.style.background = "";
      badge.style.color = "";
    }

    const setMa = (id, maVal) => {
      const el = $(id);
      el.textContent = maVal !== null && maVal !== undefined ? Number(maVal).toFixed(1) : "--";
      if (price.close && maVal) {
        el.className = price.close >= maVal ? "val-up" : "val-down";
      }
    };
    setMa("valMa5", price.ma5);
    setMa("valMa20", price.ma20);
    setMa("valMa60", price.ma60);

    const rsiEl = $("valRsi");
    rsiEl.textContent = price.rsi14 !== null && price.rsi14 !== undefined ? Number(price.rsi14).toFixed(1) : "--";
    rsiEl.className = price.rsi14 >= 70 ? "val-up" : price.rsi14 <= 30 ? "val-down" : "";

    $("valVolRatio").textContent = `${Number(price.volRatio || 1).toFixed(2)}x`;

    const aiBox = $("stockAiPoints");
    if (aiAnalysis?.enabled && (aiAnalysis.bullPoint || aiAnalysis.bearPoint)) {
      aiBox.classList.remove("hidden");
      $("aiBullPointText").textContent = aiAnalysis.bullPoint || "暫無顯著利多";
      $("aiBearPointText").textContent = aiAnalysis.bearPoint || "暫無顯著風險";
      $("stockSummaryLabel").textContent = `✨ Gemini AI 個股深度判讀（${aiAnalysis.model || "Flash"}）`;
    } else {
      aiBox.classList.add("hidden");
      $("stockSummaryLabel").textContent = "個股情緒綜合判讀";
    }
    $("stockSummaryText").textContent = overview.summary || "";
  }

  // --- Factors ---
  function renderFactors() {
    const factors = state.stockData.factors || [];
    $("stockFactorList").innerHTML = factors
      .map((f) => {
        const color = getScoreColor(f.score);
        const isNews = f.key === "news";
        return `
          <div class="factor-row ${isNews ? "is-primary" : ""}">
            <div class="factor-top">
              <div class="factor-name-group">
                <span class="factor-name">${escapeHtml(f.name)}</span>
                <span class="factor-weight mono ${isNews ? "is-news" : ""}">權重 ${f.weightPct}%</span>
              </div>
              <div class="factor-score-group">
                <span class="factor-score mono" style="color:${color}">${Number(f.score).toFixed(1)}</span>
                <span class="factor-contrib mono">貢獻 +${Number(f.contribution).toFixed(1)}</span>
              </div>
            </div>
            <div class="factor-bar-track">
              <div class="factor-bar-fill" style="width:${f.score}%; background:${color};"></div>
            </div>
            <div class="factor-detail">${escapeHtml(f.detail || "")}</div>
          </div>
        `;
      })
      .join("");

    const sumStr = factors.map((f) => Number(f.contribution).toFixed(1)).join(" + ");
    $("stockFormulaText").textContent = `${sumStr} = ${Number(state.stockData.overview.compositeScore).toFixed(1)} 分`;
  }

  // --- Stock News ---
  function renderNewsPanel() {
    const { meta, news, aiAnalysis } = state.stockData;
    $("stockNewsTitle").textContent = `${meta.name} (${meta.code}) 利多／利空新聞與情緒占比`;
    $("stockNewsSub").textContent = aiAnalysis?.enabled
      ? `由 Gemini AI (${aiAnalysis.model}) 語意評分並過濾投顧軟文（共 ${news.totalCount} 則）`
      : `近 10 日個股專屬新聞多空加權分析（共 ${news.totalCount} 則）`;

    const share = state.shareMode === "weighted" ? news.weightedShare : news.countShare;
    const counts = news.counts || { bullish: 0, neutral: 0, bearish: 0 };
    const bPct = Number(share?.bullishPct || 0);
    const nPct = Number(share?.neutralPct || 0);
    const rPct = Number(share?.bearishPct || 0);

    $("bullSharePct").textContent = `${bPct.toFixed(1)}%`;
    $("neutralSharePct").textContent = `${nPct.toFixed(1)}%`;
    $("bearSharePct").textContent = `${rPct.toFixed(1)}%`;
    $("bullCountSub").textContent = `(${counts.bullish} 則)`;
    $("neutralCountSub").textContent = `(${counts.neutral} 則)`;
    $("bearCountSub").textContent = `(${counts.bearish} 則)`;

    $("splitBarBull").style.width = `${bPct}%`;
    $("splitBarNeutral").style.width = `${nPct}%`;
    $("splitBarBear").style.width = `${rPct}%`;

    const netVal = bPct - rPct;
    const netEl = $("netSentimentValue");
    netEl.textContent = `${formatSigned(netVal, 1, "%")} ${netVal > 5 ? "偏多" : netVal < -5 ? "偏空" : "平衡"}`;
    netEl.className = `net-value mono ${netVal > 5 ? "val-up" : netVal < -5 ? "val-down" : "val-flat"}`;

    $("tabBullBtn").textContent = `利多 (${counts.bullish})`;
    $("tabBearBtn").textContent = `利空 (${counts.bearish})`;
    $("tabNeutBtn").textContent = `中性 (${counts.neutral})`;
  }

  function buildNewsCard(item, type) {
    const aiReasonHtml = item.aiReason ? `<div class="news-ai-reason">✨ ${escapeHtml(item.aiReason)}</div>` : "";
    const shareBlock =
      type === "neutral"
        ? `<span class="news-share-meter">中性資訊</span>`
        : `
          <div class="news-share-meter">
            <span class="mono">佔${type === "bull" ? "利多" : "利空"} ${Number(item.sideSharePct || 0).toFixed(1)}%</span>
            <div class="share-mini-bar ${type}">
              <span style="width:${Math.min(100, Number(item.sideSharePct || 0) * 2.5)}%"></span>
            </div>
          </div>
        `;
    return `
      <a class="news-card" href="${escapeHtml(item.url)}" target="_blank" rel="noopener noreferrer">
        <div class="news-card-top">
          <span class="intensity-tag ${type}">${escapeHtml(item.intensity)}</span>
          <span class="news-meta">
            <span>${escapeHtml(item.source)}</span>
            <span>·</span>
            <span>${escapeHtml(formatRelativeTime(item.ageHours, item.publishedAt))}</span>
          </span>
        </div>
        <div class="news-title">${escapeHtml(item.title)}</div>
        ${aiReasonHtml}
        <div class="news-bottom">
          <div class="news-tags">${(item.tags || []).map((t) => `<span class="news-tag">#${escapeHtml(t)}</span>`).join("") || `<span class="news-tag">個股新聞</span>`}</div>
          ${shareBlock}
        </div>
      </a>
    `;
  }

  function renderNewsLists() {
    const news = state.stockData.news || {};
    const bull = news.bullishList || [];
    const bear = news.bearishList || [];
    const neut = news.neutralList || [];

    $("bullListBadge").textContent = `${bull.length} 則`;
    $("bearListBadge").textContent = `${bear.length} 則`;
    $("neutralListBadge").textContent = `${neut.length} 則`;

    $("bullishNewsList").innerHTML = bull.length
      ? bull.map((n) => buildNewsCard(n, "bull")).join("")
      : `<div class="empty-state">近 10 日暫無明顯利多新聞</div>`;
    $("bearishNewsList").innerHTML = bear.length
      ? bear.map((n) => buildNewsCard(n, "bear")).join("")
      : `<div class="empty-state">近 10 日暫無明顯利空新聞</div>`;
    $("neutralNewsList").innerHTML = neut.length
      ? neut.map((n) => buildNewsCard(n, "neutral")).join("")
      : `<div class="empty-state">暫無中性新聞</div>`;

    const wrap = $("newsColumnsWrap");
    $("bullishColumn").classList.add("hidden");
    $("bearishColumn").classList.add("hidden");
    $("neutralColumn").classList.add("hidden");
    wrap.classList.remove("single-col");

    if (state.newsView === "split") {
      $("bullishColumn").classList.remove("hidden");
      $("bearishColumn").classList.remove("hidden");
    } else if (state.newsView === "bullish") {
      $("bullishColumn").classList.remove("hidden");
      wrap.classList.add("single-col");
    } else if (state.newsView === "bearish") {
      $("bearishColumn").classList.remove("hidden");
      wrap.classList.add("single-col");
    } else {
      $("neutralColumn").classList.remove("hidden");
      wrap.classList.add("single-col");
    }
  }

  // --- Institutional & Margin ---
  function renderChipsAndMargin() {
    const { institutional: ins, margin: m, price, revenue } = state.stockData;

    // Streak badge
    const st = Number(ins.streakDays || 0);
    const stEl = $("stockStreakBadge");
    if (st > 0) {
      stEl.textContent = `三大法人連買 ${st} 日`;
      stEl.className = "metric-pill mono bg-up-soft";
    } else if (st < 0) {
      stEl.textContent = `三大法人連賣 ${Math.abs(st)} 日`;
      stEl.className = "metric-pill mono bg-down-soft";
    } else {
      stEl.textContent = "法人多空持平";
      stEl.className = "metric-pill mono";
    }

    $("sInstDate").textContent = ins.date ? `(${ins.date})` : "";
    const setLots = (id, v, suffix = "") => {
      const el = $(id);
      el.textContent = formatSignedInt(v, suffix);
      el.className = `mono ${v > 0 ? "val-up" : v < 0 ? "val-down" : "val-flat"}`;
    };
    setLots("sInstForeign", ins.latestForeignLots);
    setLots("sInstTrust", ins.latestTrustLots);
    setLots("sInstDealer", ins.latestDealerLots);
    setLots("sInstTotal", ins.latestTotalLots);
    setLots("sInst5dForeign", ins.sum5dForeignLots, " 張");
    setLots("sInst5dTrust", ins.sum5dTrustLots, " 張");

    const b5 = $("sInst5dBadge");
    b5.textContent = `近5日 ${formatSignedInt(ins.sum5dTotalLots, " 張")}`;
    b5.className = `metric-pill mono ${ins.sum5dTotalLots > 0 ? "bg-up-soft" : ins.sum5dTotalLots < 0 ? "bg-down-soft" : ""}`;

    const r20 = $("sRet20d");
    r20.textContent = formatSigned(price.return20dPct, 2, "%");
    r20.className = `mono ${price.return20dPct > 0 ? "val-up" : price.return20dPct < 0 ? "val-down" : "val-flat"}`;

    // Margin & Short
    $("sMarginDate").textContent = m.date ? `(${m.date})` : "";
    $("sMarginBal").textContent = m.marginBalanceLots !== null ? Number(m.marginBalanceLots).toLocaleString() : "--";
    $("sMarginChg").textContent = `單日 ${formatSignedInt(m.marginChangeLots)} · 近5日 ${formatSignedInt(m.marginChange5dLots)} 張`;
    $("sShortBal").textContent = m.shortBalanceLots !== null ? Number(m.shortBalanceLots).toLocaleString() : "--";
    $("sShortChg").textContent = `單日 ${formatSignedInt(m.shortChangeLots)} 張 · 券資比 >15% 具軋空潛力`;

    const ratioEl = $("sShortRatioBadge");
    const ratio = m.shortMarginRatioPct;
    ratioEl.textContent = ratio !== null && ratio !== undefined ? `券資比 ${Number(ratio).toFixed(1)}%` : "券資比 --%";
    ratioEl.className = `metric-pill mono ${ratio >= 15 ? "bg-up-soft" : ""}`;

    // Revenue latest YoY badge
    const yoy = revenue?.latestYoyPct;
    const revBadge = $("revLatestYoyBadge");
    if (yoy !== null && yoy !== undefined) {
      revBadge.textContent = `${revenue.latestMonth} YoY ${formatSigned(yoy, 1, "%")}`;
      revBadge.className = `metric-pill mono ${yoy > 0 ? "bg-up-soft" : yoy < 0 ? "bg-down-soft" : ""}`;
    } else {
      revBadge.textContent = "ETF 無月營收";
      revBadge.className = "metric-pill mono";
    }
  }

  // --- ECharts ---
  function ensureChart(key, domId) {
    if (!window.echarts) return null;
    if (!state.charts[key]) state.charts[key] = window.echarts.init($(domId));
    return state.charts[key];
  }

  function renderGaugeChart() {
    const chart = ensureChart("gauge", "stockGaugeChart");
    if (!chart) return;
    const score = Number(state.stockData.overview.compositeScore || 50);
    const c = getPaletteColors();
    const mobile = isMobileViewport();

    chart.setOption({
      backgroundColor: "transparent",
      series: [
        {
          type: "gauge",
          startAngle: 200,
          endAngle: -20,
          min: 0,
          max: 100,
          splitNumber: 5,
          radius: mobile ? "96%" : "98%",
          center: ["50%", "66%"],
          axisLine: {
            lineStyle: {
              width: mobile ? 14 : 18,
              color: [
                [0.28, c.bear],
                [0.45, c.bearBright],
                [0.60, "#f59e0b"],
                [0.75, c.bullBright],
                [1.0, c.bull],
              ],
            },
          },
          pointer: {
            icon: "path://M12.8,0.7l12,40.1H0.7L12.8,0.7z",
            length: "55%",
            width: mobile ? 8 : 10,
            offsetCenter: [0, "-18%"],
            itemStyle: { color: "#f8fafc" },
          },
          axisTick: { length: 6, lineStyle: { color: "rgba(255,255,255,0.28)", width: 1.5 } },
          splitLine: { length: 12, lineStyle: { color: "rgba(255,255,255,0.45)", width: 2 } },
          axisLabel: {
            color: "#94a3b8",
            fontSize: mobile ? 10 : 11,
            distance: mobile ? -38 : -46,
            formatter: (v) => (v === 0 ? "極恐" : v === 50 ? "中性" : v === 100 ? "極貪" : ""),
          },
          title: { offsetCenter: [0, "15%"], fontSize: 13, color: "#94a3b8" },
          detail: {
            valueAnimation: true,
            fontSize: mobile ? 32 : 38,
            fontWeight: 800,
            fontFamily: "JetBrains Mono, monospace",
            offsetCenter: [0, "-10%"],
            color: "#f8fafc",
            formatter: (v) => `${Number(v).toFixed(1)}`,
          },
          data: [{ value: score, name: state.stockData.overview.label || "" }],
        },
      ],
    });
  }

  function renderPriceInstChart() {
    const chart = ensureChart("priceInst", "stockPriceInstChart");
    if (!chart) return;
    const series = state.stockData.chartSeries || [];
    const c = getPaletteColors();
    const mobile = isMobileViewport();
    const dates = series.map((s) => s.date.slice(5));

    chart.setOption({
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross" },
        backgroundColor: "rgba(15, 23, 42, 0.96)",
        borderColor: "rgba(148, 163, 184, 0.3)",
        textStyle: { color: "#f1f5f9", fontSize: 12 },
      },
      legend: {
        top: 0,
        textStyle: { color: "#cbd5e1", fontSize: 11.5 },
        data: ["收盤價", "MA5", "MA20", "MA60", "三大法人(張)"],
      },
      axisPointer: { link: [{ xAxisIndex: "all" }] },
      grid: [
        { left: mobile ? 46 : 56, right: 16, top: 36, height: "54%" },
        { left: mobile ? 46 : 56, right: 16, top: "72%", height: "21%" },
      ],
      xAxis: [
        {
          type: "category",
          data: dates,
          gridIndex: 0,
          axisLabel: { show: false },
          axisLine: { lineStyle: { color: "rgba(148,163,184,0.2)" } },
        },
        {
          type: "category",
          data: dates,
          gridIndex: 1,
          axisLabel: { color: "#94a3b8", fontSize: 10.5 },
          axisLine: { lineStyle: { color: "rgba(148,163,184,0.2)" } },
        },
      ],
      yAxis: [
        {
          type: "value",
          scale: true,
          gridIndex: 0,
          axisLabel: { color: "#94a3b8", fontSize: 10.5 },
          splitLine: { lineStyle: { color: "rgba(148,163,184,0.1)" } },
        },
        {
          type: "value",
          gridIndex: 1,
          splitNumber: 2,
          axisLabel: {
            color: "#94a3b8",
            fontSize: 10,
            formatter: (v) => (Math.abs(v) >= 1000 ? `${(v / 1000).toFixed(0)}k` : `${v}`),
          },
          splitLine: { lineStyle: { color: "rgba(148,163,184,0.08)" } },
        },
      ],
      series: [
        {
          name: "收盤價",
          type: "line",
          xAxisIndex: 0,
          yAxisIndex: 0,
          data: series.map((s) => s.close),
          symbol: "none",
          lineStyle: { width: 2.5, color: "#f8fafc" },
        },
        {
          name: "MA5",
          type: "line",
          xAxisIndex: 0,
          yAxisIndex: 0,
          data: series.map((s) => s.ma5),
          symbol: "none",
          lineStyle: { width: 1.3, color: "#f59e0b" },
        },
        {
          name: "MA20",
          type: "line",
          xAxisIndex: 0,
          yAxisIndex: 0,
          data: series.map((s) => s.ma20),
          symbol: "none",
          lineStyle: { width: 1.6, color: "#38bdf8" },
        },
        {
          name: "MA60",
          type: "line",
          xAxisIndex: 0,
          yAxisIndex: 0,
          data: series.map((s) => s.ma60),
          symbol: "none",
          lineStyle: { width: 1.5, color: "#a78bfa", type: "dashed" },
        },
        {
          name: "三大法人(張)",
          type: "bar",
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: series.map((s) => ({
            value: s.instTotalLots,
            itemStyle: { color: s.instTotalLots >= 0 ? c.bull : c.bear },
          })),
        },
      ],
    });
  }

  function renderRevenueChart() {
    const revSeries = state.stockData.revenue?.series || [];
    const dom = $("stockRevenueChart");
    const etfNotice = $("revEtfNotice");

    if (!revSeries.length) {
      dom.classList.add("hidden");
      etfNotice.classList.remove("hidden");
      return;
    }
    dom.classList.remove("hidden");
    etfNotice.classList.add("hidden");

    const chart = ensureChart("revenue", "stockRevenueChart");
    if (!chart) return;
    const c = getPaletteColors();
    const mobile = isMobileViewport();

    chart.setOption({
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        backgroundColor: "rgba(15, 23, 42, 0.96)",
        borderColor: "rgba(148, 163, 184, 0.3)",
        textStyle: { color: "#f1f5f9", fontSize: 12 },
      },
      legend: { top: 0, textStyle: { color: "#cbd5e1", fontSize: 11.5 } },
      grid: { left: mobile ? 44 : 52, right: mobile ? 42 : 48, top: 36, bottom: 26 },
      xAxis: {
        type: "category",
        data: revSeries.map((r) => r.ym.slice(2)),
        axisLabel: { color: "#94a3b8", fontSize: 10.5 },
        axisLine: { lineStyle: { color: "rgba(148,163,184,0.2)" } },
      },
      yAxis: [
        {
          type: "value",
          name: "億元",
          nameTextStyle: { color: "#94a3b8", fontSize: 10.5 },
          axisLabel: { color: "#94a3b8", fontSize: 10.5 },
          splitLine: { lineStyle: { color: "rgba(148,163,184,0.1)" } },
        },
        {
          type: "value",
          name: "YoY%",
          nameTextStyle: { color: "#94a3b8", fontSize: 10.5 },
          axisLabel: { color: "#94a3b8", fontSize: 10.5, formatter: "{value}%" },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: "月營收(億)",
          type: "bar",
          yAxisIndex: 0,
          barMaxWidth: 22,
          data: revSeries.map((r) => r.revenueBillion),
          itemStyle: { color: "rgba(56, 189, 248, 0.55)", borderRadius: [4, 4, 0, 0] },
        },
        {
          name: "年增率 YoY%",
          type: "line",
          yAxisIndex: 1,
          data: revSeries.map((r) => r.yoyPct),
          smooth: 0.25,
          symbol: "circle",
          symbolSize: 6,
          lineStyle: { width: 2.3, color: c.bullBright },
          itemStyle: { color: c.bullBright },
          markLine: {
            silent: true,
            symbol: "none",
            lineStyle: { type: "dashed", color: "rgba(245,158,11,0.45)" },
            data: [{ yAxis: 0 }],
          },
        },
      ],
    });
  }

  // --- Shared Cloud Manual Update Trigger ---
  function setUpdateBar(mode, message, runUrl = null) {
    const bar = $("updateProgressBar");
    bar.classList.remove("hidden", "is-success", "is-error");
    if (mode === "success") bar.classList.add("is-success");
    if (mode === "error") bar.classList.add("is-error");
    $("updateProgressText").textContent = message;
    const link = $("updateRunLink");
    if (runUrl) {
      link.href = runUrl;
      link.classList.remove("hidden");
    } else {
      link.classList.add("hidden");
    }
  }

  function setRefreshBusy(busy) {
    state.isUpdating = busy;
    const btn = $("stockRefreshBtn");
    btn.disabled = busy;
    btn.classList.toggle("is-spinning", busy);
    $("stockRefreshText").textContent = busy ? "更新中..." : "更新";
  }

  function sleep(ms) {
    return new Promise((r) => setTimeout(r, ms));
  }

  async function handleStockManualRefresh(trackedStocksOverride = null, focusCodeAfter = null) {
    if (state.isUpdating) return;
    const token = (localStorage.getItem(GH_TOKEN_KEY) || "").trim();
    if (!token) {
      setUpdateBar(
        "error",
        "尚未於本瀏覽器設定 GitHub Token，請先到大盤首頁點「↻ 更新」設定一次，或在「⚙️ 管理個股」貼上即可共用！",
        "index.html"
      );
      return;
    }

    setRefreshBusy(true);
    const isListUpdate = Boolean(trackedStocksOverride);
    setUpdateBar(
      "loading",
      isListUpdate
        ? "正在送出新的追蹤個股清單至 GitHub Actions..."
        : "正在觸發 GitHub Actions 同步更新大盤與全部精選個股..."
    );
    const startMs = Date.now();
    const prevUpd = state.indexData?.updatedAt || "";
    const headers = {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${token}`,
      "X-GitHub-Api-Version": "2022-11-28",
    };

    const dispatchBody = isListUpdate
      ? { ref: "main", inputs: { tracked_stocks: trackedStocksOverride } }
      : { ref: "main" };

    try {
      const r = await fetch(
        `https://api.github.com/repos/${GH_REPO}/actions/workflows/${GH_WORKFLOW}/dispatches`,
        { method: "POST", headers: { ...headers, "Content-Type": "application/json" }, body: JSON.stringify(dispatchBody) }
      );
      if (!r.ok) throw new Error(`觸發失敗（HTTP ${r.status}），請確認 Token 具備 Actions: Read and write 權限`);
      setUpdateBar(
        "loading",
        isListUpdate
          ? "新清單已送出！雲端正在自動查詢新個股財報／籌碼／AI 新聞並部署（約 55–80 秒）..."
          : "已送出更新指令，雲端正在抓取大盤＋全部個股與 Gemini AI 評分（約 50–70 秒）..."
      );

      let matchedRun = null;
      for (let i = 1; i <= 48; i++) {
        await sleep(5000);
        const rr = await fetch(
          `https://api.github.com/repos/${GH_REPO}/actions/workflows/${GH_WORKFLOW}/runs?per_page=5&t=${Date.now()}`,
          { headers, cache: "no-store" }
        );
        if (!rr.ok) continue;
        const runs = (await rr.json()).workflow_runs || [];
        matchedRun = matchedRun
          ? (runs.find((x) => x.id === matchedRun.id) || matchedRun)
          : runs.find((x) => x.event === "workflow_dispatch" && new Date(x.created_at).getTime() >= startMs - 20000);

        if (!matchedRun) continue;
        if (matchedRun.status === "in_progress") {
          setUpdateBar("loading", `雲端抓取、AI 評分與部署進行中（${i * 5} 秒）...`, matchedRun.html_url);
        } else if (matchedRun.status === "completed") {
          if (matchedRun.conclusion === "success") {
            setUpdateBar("loading", "部署完成！正在刷新最新個股清單與數據...", matchedRun.html_url);
            for (let k = 0; k < 5; k++) {
              await sleep(2200);
              const res = await fetch(`data/stocks/index.json?t=${Date.now()}`, { cache: "no-store" });
              if (res.ok) {
                const fresh = await res.json();
                if (fresh.updatedAt && fresh.updatedAt !== prevUpd) {
                  state.indexData = fresh;
                  break;
                }
              }
            }
            const codes = (state.indexData?.stocks || []).map((s) => s.code);
            const nextCode =
              focusCodeAfter && codes.includes(focusCodeAfter)
                ? focusCodeAfter
                : codes.includes(state.currentCode)
                  ? state.currentCode
                  : (codes[0] || "2330");
            $("stockUpdatedAt").textContent = `更新：${state.indexData?.updatedAtDisplay || ""}`;
            renderSelectorStrip();
            await selectStock(nextCode, true);
            setUpdateBar(
              "success",
              `✅ 已完成更新（共 ${codes.length} 檔個股 · ${state.indexData?.updatedAtDisplay || "剛剛"}）`,
              matchedRun.html_url
            );
            setRefreshBusy(false);
            return;
          }
          throw new Error(`雲端更新失敗（${matchedRun.conclusion}）`);
        }
      }
      await loadIndexAndInitialStock();
      setUpdateBar("loading", "雲端任務仍在進行中，稍後重新整理即可。", matchedRun?.html_url);
    } catch (err) {
      setUpdateBar("error", `⚠️ ${err.message}`, `https://github.com/${GH_REPO}/actions`);
    } finally {
      setRefreshBusy(false);
    }
  }

  // --- Manage Tracked Stocks Modal (Add / Remove & Sync to Cloud) ---
  async function loadStockLookupForAutocomplete() {
    try {
      const res = await fetch(`data/market-sentiment.json?t=${Date.now()}`, { cache: "no-store" });
      if (!res.ok) return;
      const m = await res.json();
      state.stockLookup = m.stockLookup || {};
      const dl = $("allTwStocksDatalist");
      dl.innerHTML = Object.entries(state.stockLookup)
        .slice(0, 1400)
        .map(([code, info]) => `<option value="${escapeHtml(code)} ${escapeHtml(info.name)}"></option>`)
        .join("");
    } catch (_) {}
  }

  function showManageError(msg) {
    const el = $("manageStocksError");
    if (!msg) {
      el.classList.add("hidden");
      el.textContent = "";
    } else {
      el.classList.remove("hidden");
      el.textContent = msg;
    }
  }

  function renderDraftStocksList() {
    $("draftStockCountPill").textContent = `${state.draftStocks.length} / 20 檔`;
    const listEl = $("draftStocksList");
    if (!state.draftStocks.length) {
      listEl.innerHTML = `<div class="empty-state">至少需保留 1 檔追蹤個股</div>`;
      return;
    }
    listEl.innerHTML = state.draftStocks
      .map(
        (s) => `
        <div class="draft-stock-row ${s.isNew ? "is-new" : ""}">
          <div class="dsr-info">
            <strong class="mono">${escapeHtml(s.code)}</strong>
            <span>${escapeHtml(s.name || s.code)}</span>
            ${s.sector ? `<small class="muted">${escapeHtml(s.sector)}</small>` : ""}
            ${s.isNew ? `<span class="badge-local">待雲端抓取</span>` : ""}
          </div>
          <button type="button" class="btn-remove-stock" data-remove-draft="${escapeHtml(s.code)}">移除</button>
        </div>
      `
      )
      .join("");

    listEl.querySelectorAll("[data-remove-draft]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (state.draftStocks.length <= 1) {
          showManageError("至少需保留 1 檔個股。");
          return;
        }
        const code = btn.getAttribute("data-remove-draft");
        state.draftStocks = state.draftStocks.filter((x) => x.code !== code);
        showManageError("");
        renderDraftStocksList();
      });
    });
  }

  function openManageStocksModal() {
    state.draftStocks = (state.indexData?.stocks || []).map((s) => ({
      code: s.code,
      name: s.name,
      sector: s.sector || "",
      isNew: false,
    }));
    showManageError("");
    $("addTrackedInput").value = "";
    const hasToken = Boolean((localStorage.getItem(GH_TOKEN_KEY) || "").trim());
    $("manageTokenInlineBox").classList.toggle("hidden", hasToken);
    $("manageTokenHint").textContent = hasToken
      ? "✓ 已偵測本機 GitHub Token，儲存後直接雲端更新"
      : "請先貼上 GitHub Token（與大盤頁共用）";
    renderDraftStocksList();
    $("manageStocksModal").classList.remove("hidden");
  }

  function addDraftStockFromInput() {
    const raw = $("addTrackedInput").value.trim();
    if (!raw) return;
    if (state.draftStocks.length >= 20) {
      showManageError("為維持雲端免費 API 額度與更新速度，追蹤名單上限為 20 檔；請先移除一檔再新增。");
      return;
    }

    let code = "";
    let name = "";
    const firstToken = raw.split(/\s+/)[0].toUpperCase();
    if (/^\d{4,6}[A-Z]?$/.test(firstToken)) {
      code = firstToken;
      name = state.stockLookup[code]?.name || raw.split(/\s+/).slice(1).join(" ") || "";
    } else {
      // Search by Chinese stock name in stockLookup
      for (const [c, info] of Object.entries(state.stockLookup)) {
        if (info.name === raw || info.name.includes(raw)) {
          code = c;
          name = info.name;
          break;
        }
      }
    }

    if (!code) {
      showManageError("找不到該股名（上櫃股票請直接輸入 4 碼數字代號，例如 8299、6223，系統會自動向 FinMind 查詢股名）。");
      return;
    }
    if (state.draftStocks.some((x) => x.code === code)) {
      showManageError(`${code} ${name} 已經在追蹤清單中囉！`);
      return;
    }

    state.draftStocks.unshift({
      code,
      name: name || `${code}（雲端自動查名）`,
      sector: "",
      isNew: true,
    });
    $("addTrackedInput").value = "";
    showManageError("");
    renderDraftStocksList();
  }

  function bindManageStocksEvents() {
    const modal = $("manageStocksModal");
    $("manageStocksBtn").addEventListener("click", openManageStocksModal);
    $("closeManageStocksBtn").addEventListener("click", () => modal.classList.add("hidden"));
    $("manageStocksBackdrop").addEventListener("click", () => modal.classList.add("hidden"));
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") modal.classList.add("hidden");
    });

    $("addDraftStockBtn").addEventListener("click", addDraftStockFromInput);
    $("addTrackedInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addDraftStockFromInput();
      }
    });

    $("saveTrackedStocksBtn").addEventListener("click", () => {
      if (!state.draftStocks.length) {
        showManageError("追蹤清單不可為空。");
        return;
      }
      let token = (localStorage.getItem(GH_TOKEN_KEY) || "").trim();
      if (!token) {
        token = $("manageGhTokenInput").value.trim();
        if (!token) {
          showManageError("請先貼上你的 GitHub Token（與大盤頁手動更新同一串）才能觸發雲端儲存與更新。");
          $("manageGhTokenInput").focus();
          return;
        }
        try {
          localStorage.setItem(GH_TOKEN_KEY, token);
        } catch (_) {}
      }

      const newlyAdded = state.draftStocks.find((s) => s.isNew);
      const overrideStr = state.draftStocks.map((s) => s.code).join(",");
      modal.classList.add("hidden");
      handleStockManualRefresh(overrideStr, newlyAdded ? newlyAdded.code : null);
    });
  }

  function setupMobileScrollSpy() {
    const links = Array.from(document.querySelectorAll(".mnav-item[data-target]"));
    const sections = links.map((a) => $(a.getAttribute("data-target"))).filter(Boolean);
    if (!("IntersectionObserver" in window) || !sections.length) return;
    const io = new IntersectionObserver(
      (entries) => {
        entries.forEach((e) => {
          if (e.isIntersecting) {
            links.forEach((a) => a.classList.toggle("active", a.getAttribute("data-target") === e.target.id));
          }
        });
      },
      { rootMargin: "-25% 0px -65% 0px", threshold: 0 }
    );
    sections.forEach((s) => io.observe(s));
  }

  function bindEvents() {
    $("paletteToggleBtn").addEventListener("click", () => applyPalette(state.palette === "tw" ? "us" : "tw"));
    $("stockRefreshBtn").addEventListener("click", () => handleStockManualRefresh());
    $("dismissUpdateBarBtn").addEventListener("click", () => $("updateProgressBar").classList.add("hidden"));
    bindManageStocksEvents();

    $("stockSortSelect").addEventListener("change", (e) => {
      state.sortBy = e.target.value;
      renderSelectorStrip();
    });

    document.querySelectorAll(".mode-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".mode-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.shareMode = btn.getAttribute("data-share-mode") || "weighted";
        renderNewsPanel();
      });
    });

    document.querySelectorAll(".view-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.newsView = btn.getAttribute("data-news-view") || "split";
        syncNewsTabsUI();
        renderNewsLists();
      });
    });

    let timer = null;
    window.addEventListener("resize", () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (state.stockData) {
          renderGaugeChart();
          renderPriceInstChart();
          renderRevenueChart();
        }
        Object.values(state.charts).forEach((ch) => ch && ch.resize());
      }, 150);
    });

    setupMobileScrollSpy();
  }

  document.addEventListener("DOMContentLoaded", () => {
    applyPalette(state.palette);
    syncNewsTabsUI();
    bindEvents();
    loadIndexAndInitialStock();
    loadStockLookupForAutocomplete();
  });
})();
