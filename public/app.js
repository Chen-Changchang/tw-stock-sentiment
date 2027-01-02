(() => {
  "use strict";

  const GH_TOKEN_KEY = "tw_pulse_gh_pat_v1";
  const GH_REPO = "Chen-Changchang/tw-stock-sentiment";
  const GH_WORKFLOW = "update-sentiment.yml";
  const isMobileViewport = () => window.matchMedia("(max-width: 820px)").matches;

  const state = {
    data: null,
    palette: localStorage.getItem("tw_pulse_palette") || "tw",
    shareMode: "weighted",
    newsView: isMobileViewport() ? "bullish" : "split", // Mobile defaults to clean single-tab view
    searchQuery: "",
    selectedSource: "all",
    selectedKeyword: "",
    selectedTopic: "",
    isUpdating: false,
    charts: {
      gauge: null,
      trend: null,
      sector: null,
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
    const sign = num > 0 ? "+" : "";
    return `${sign}${num.toFixed(decimals)}${suffix}`;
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
    if (state.data) {
      renderGaugeChart();
      renderTrendChart();
      renderSectorChart();
      renderFactors();
      renderOverview();
      renderGlobalStrip();
    }
  }

  function syncNewsViewTabsUI() {
    document.querySelectorAll(".view-tab").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-news-view") === state.newsView);
    });
  }

  // --- Load JSON ---
  async function loadData() {
    try {
      const res = await fetch(`data/market-sentiment.json?t=${Date.now()}`, { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      state.data = await res.json();
      window.__TW_PULSE_CTX__ = { page: "market", marketData: state.data };
      window.dispatchEvent(new CustomEvent("twpulse:context-updated"));
      initSourceFilterOptions();
      syncNewsViewTabsUI();
      renderAll();
    } catch (err) {
      const banner = $("statusBanner");
      banner.classList.remove("hidden");
      banner.innerHTML = `⚠️ 無法讀取 <code>data/market-sentiment.json</code>（${escapeHtml(err.message)}）。請確認已透過本機伺服器開啟並執行過 <code>python scripts/fetch_tw_market.py</code>。`;
    }
  }

  function renderAll() {
    if (!state.data) return;
    renderHeader();
    renderGlobalStrip();
    renderOverview();
    renderFactors();
    renderAiDrivers();
    renderNewsPanel();
    renderNewsLists();
    renderHotStocks();
    renderTopicRadar();
    renderPttSection();
    renderBacktest();
    renderHardMetrics();
    renderMovers();
    renderApiStatus();
    renderGaugeChart();
    renderTrendChart();
    renderSectorChart();
  }

  // --- Freshness & Market Open/Closed Status Helper ---
  function evaluateDataFreshness(updatedAtIso, marketDateStr) {
    const now = new Date();
    // Convert current time to Taipei (UTC+8)
    const twNow = new Date(now.getTime() + (8 * 60 + now.getTimezoneOffset()) * 60000);
    const day = twNow.getDay(); // 0=Sun, 6=Sat
    const hhmm = twNow.getHours() * 100 + twNow.getMinutes();
    const mmdd = `${String(twNow.getMonth() + 1).padStart(2, "0")}-${String(twNow.getDate()).padStart(2, "0")}`;
    const isHoliday = day === 0 || day === 6 || mmdd === "01-01";
    const isTradingHours = !isHoliday && hhmm >= 900 && hhmm <= 1330;

    let ageHours = null;
    if (updatedAtIso) {
      const ts = new Date(updatedAtIso).getTime();
      if (Number.isFinite(ts)) {
        ageHours = Math.max(0, (Date.now() - ts) / 3600000);
      }
    }

    const ageLabel = ageHours === null
      ? ""
      : ageHours < 1
        ? `${Math.max(1, Math.round(ageHours * 60))} 分鐘前`
        : `${ageHours.toFixed(1)} 小時前`;

    if (isHoliday) {
      return {
        level: ageHours !== null && ageHours > 18 ? "old" : "stale",
        badge: `休市／非即時${ageLabel ? ` · ${ageLabel}` : ""}`,
        title: `台股休市中（最新收盤資料日：${marketDateStr || "--"}）`,
      };
    }
    if (ageHours !== null && ageHours > 12) {
      return {
        level: "old",
        badge: `非即時 · 已逾 ${ageHours.toFixed(0)} 小時`,
        title: `距離上次資料更新已超過 ${ageHours.toFixed(1)} 小時，非即時報價`,
      };
    }
    if (isTradingHours && (ageHours === null || ageHours <= 2)) {
      return { level: "fresh", badge: `盤中更新 · ${ageLabel || "剛剛"}`, title: "台股交易時段更新資料" };
    }
    if (!isTradingHours) {
      return {
        level: ageHours !== null && ageHours > 6 ? "stale" : "fresh",
        badge: `盤後休市${ageLabel ? ` · ${ageLabel}` : ""}`,
        title: `目前非台股盤中交易時段（資料日：${marketDateStr || "--"}）`,
      };
    }
    return {
      level: "stale",
      badge: `非即時 · ${ageLabel}`,
      title: `距離上次更新已有 ${ageLabel}`,
    };
  }

  // --- Header & Global Strip ---
  function renderHeader() {
    const { meta, market, aiAnalysis } = state.data;
    $("updatedAtText").textContent = `更新：${meta.updatedAtDisplay || meta.updatedAt}`;

    const freshness = evaluateDataFreshness(meta.updatedAt, market?.taiex?.date);
    const dotEl = $("liveDot");
    const badgeEl = $("freshnessBadge");
    if (dotEl) {
      dotEl.classList.remove("is-fresh", "is-stale", "is-old");
      dotEl.classList.add(`is-${freshness.level}`);
    }
    if (badgeEl) {
      badgeEl.textContent = freshness.badge;
      badgeEl.title = freshness.title;
      badgeEl.className = `freshness-pill is-${freshness.level}`;
    }

    const engineBadge = $("aiEngineBadge");
    if (aiAnalysis?.enabled) {
      engineBadge.textContent = `✨ Gemini AI 語意引擎`;
      engineBadge.title = `模型：${aiAnalysis.model || "Gemini Flash"}（AI 語意評分 ${aiAnalysis.ratedNewsCount || 0} 則）`;
      engineBadge.classList.add("is-ai");
      $("summaryBoxLabel").textContent = `✨ Gemini AI 盤勢情緒歸因摘要（${aiAnalysis.marketRegime || "機構視角"}）`;
      $("newsHubSubtitle").textContent = `由 Gemini AI (${aiAnalysis.model || "Flash"}) 依 FinGPT 金融評分標準進行語意辨識、事件去重與層級加權`;
    } else {
      engineBadge.textContent = `📖 規則詞典模式`;
      engineBadge.title = "在 GitHub Secrets 加入 GEMINI_API_KEY 即可自動啟用 Gemini AI 語意辨識";
      engineBadge.classList.remove("is-ai");
      $("summaryBoxLabel").textContent = "今日盤勢情緒速覽";
      $("newsHubSubtitle").textContent = "整合鉅亨網、Yahoo 奇摩股市、Google 新聞即時報導（可於 GitHub Secrets 設定 GEMINI_API_KEY 升級 AI 語意引擎）";
    }

    // Transparent news funnel reconciliation (raw fetched -> deduped scored -> AI semantic vs lexicon)
    const funnelEl = $("newsFunnelNote");
    if (funnelEl) {
      const rawStatus = String(meta?.apiStatus?.["台股財經新聞"] || "");
      const rawMatch = rawStatus.match(/(\d+)/);
      const rawCount = rawMatch ? Number(rawMatch[1]) : null;
      const scoredCount = Number(state.data?.news?.totalCount || 0);
      const aiCount = Number(aiAnalysis?.ratedNewsCount || 0);
      const parts = [];
      if (rawCount && rawCount !== scoredCount) {
        parts.push(`原始抓取 ${rawCount} 則 → 過濾去重後納入計分 ${scoredCount} 則`);
      } else {
        parts.push(`納入計分共 ${scoredCount} 則`);
      }
      if (aiAnalysis?.enabled && aiCount > 0) {
        const lexCount = Math.max(0, scoredCount - aiCount);
        parts.push(`AI 語意評分 ${aiCount} 則${lexCount > 0 ? `＋詞典補齊 ${lexCount} 則` : ""}`);
      }
      funnelEl.textContent = `📊 新聞口徑對帳：${parts.join("（")}${aiAnalysis?.enabled && aiCount > 0 ? "）" : ""}`;
    }

    const taiex = market.taiex || {};
    if (taiex.close !== null && taiex.close !== undefined) {
      $("headerTaiexValue").textContent = Number(taiex.close).toLocaleString("en-US", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      });
      const chgEl = $("headerTaiexChange");
      chgEl.textContent = `${formatSigned(taiex.change, 1)} (${formatSigned(taiex.changePct, 2, "%")})`;
      chgEl.className = `ticker-change mono ${
        taiex.change > 0 ? "bg-up-soft" : taiex.change < 0 ? "bg-down-soft" : "val-flat"
      }`;
    }
  }

  function renderGlobalStrip() {
    const g = state.data.globalIndicators || {};
    const items = g.items || [];
    const strip = $("globalStrip");
    if (!items.length) {
      strip.innerHTML = `<div class="global-pill">暫無美股與匯率指標</div>`;
      return;
    }

    const refDate = g.asOfDate || state.data?.market?.taiex?.date || (state.data?.meta?.updatedAt || "").slice(0, 10);
    const refPill = `<div class="global-pill global-ref-pill"><span class="g-name">🌐 美股／匯率參考</span><span class="g-date mono">${escapeHtml(refDate || "最新收盤")}</span></div>`;

    strip.innerHTML = refPill + items
      .map((it) => {
        // For VIX and USD/TWD, rising usually pressures TW equities; keep standard directional coloring for equity indices
        const isInverse = it.key === "vix";
        const upClass = isInverse ? "val-down" : "val-up";
        const downClass = isInverse ? "val-up" : "val-down";
        const cls = it.changePct > 0 ? upClass : it.changePct < 0 ? downClass : "val-flat";
        const premBadge =
          it.key === "tsm" && it.adrPremiumPct !== undefined && it.adrPremiumPct !== null
            ? `<span class="g-prem mono" title="台積電 ADR 換算台幣約 ${it.adrTwdEquiv} 元 vs 台股 ${g.tsmcTwClose} 元">溢價 ${formatSigned(it.adrPremiumPct, 2, "%")}</span>`
            : "";
        const itemDateTag = it.date ? `<span class="g-date mono">${escapeHtml(String(it.date).slice(5))}</span>` : "";

        return `
          <div class="global-pill">
            <span class="g-name">${escapeHtml(it.name)}</span>
            <span class="g-price mono">${Number(it.price).toLocaleString("en-US", { maximumFractionDigits: 2 })}${escapeHtml(it.unit || "")}</span>
            <span class="g-chg mono ${cls}">${formatSigned(it.changePct, 2, "%")}</span>
            ${premBadge}
            ${itemDateTag}
          </div>
        `;
      })
      .join("");
  }

  // --- Hero Overview ---
  function renderOverview() {
    const { overview, ptt } = state.data;
    const score = Number(overview.compositeScore || 50);
    const newsScore = Number(overview.newsSentimentScore || 50);
    const hardScore = Number(overview.hardMarketScore || 50);
    const pttScore = Number(ptt?.score || 50);

    const badge = $("sentimentBadge");
    badge.textContent = `${overview.label} · ${score.toFixed(1)}`;
    badge.className = `sentiment-badge ${score >= 60 ? "bg-up-soft" : score <= 42 ? "bg-down-soft" : ""}`;
    if (score > 42 && score < 60) {
      badge.style.background = "rgba(245, 158, 11, 0.16)";
      badge.style.color = "#fcd34d";
    } else {
      badge.style.background = "";
      badge.style.color = "";
    }

    // Score delta vs previous day
    const delta = overview.delta?.scoreVsPrevDay;
    const deltaEl = $("scoreDeltaBadge");
    if (delta !== null && delta !== undefined) {
      deltaEl.classList.remove("hidden");
      deltaEl.textContent = `較前日 ${formatSigned(delta, 1)} 分`;
      deltaEl.className = `delta-badge mono ${delta > 0 ? "val-up" : delta < 0 ? "val-down" : "val-flat"}`;
    } else {
      deltaEl.classList.add("hidden");
    }

    const setPillar = (scoreId, barId, val) => {
      $(scoreId).textContent = `${val.toFixed(1)} 分`;
      $(scoreId).style.color = getScoreColor(val);
      $(barId).style.width = `${val}%`;
      $(barId).style.background = getScoreColor(val);
    };
    setPillar("newsPillarScore", "newsPillarBar", newsScore);
    setPillar("hardPillarScore", "hardPillarBar", hardScore);
    setPillar("pttPillarScore", "pttPillarBar", pttScore);

    // Divergence Alert
    const gap = newsScore - hardScore;
    const pttGap = newsScore - pttScore;
    const alertEl = $("divergenceAlert");
    if (Math.abs(gap) >= 16) {
      alertEl.classList.remove("hidden");
      const pttNote =
        Math.abs(pttGap) >= 15
          ? `同時 PTT 股版散戶（${pttScore.toFixed(1)} 分）與媒體新聞存在 ${Math.abs(pttGap).toFixed(1)} 分溫差。`
          : "";
      if (gap > 0) {
        alertEl.innerHTML = `<strong>⚡ 輿情與籌碼背離：</strong>媒體新聞（${newsScore.toFixed(1)}）明顯高於市場硬指標（${hardScore.toFixed(1)}），差距 +${gap.toFixed(1)} 分。${pttNote}代表消息面偏樂觀但籌碼相對保守，追高宜留意節奏。`;
      } else {
        alertEl.innerHTML = `<strong>⚡ 輿情與籌碼背離：</strong>市場硬指標（${hardScore.toFixed(1)}）強於新聞情緒（${newsScore.toFixed(1)}），差距 ${Math.abs(gap).toFixed(1)} 分。${pttNote}代表資金支撐優於新聞氣氛，留意過度恐慌反彈契機。`;
      }
    } else {
      alertEl.classList.add("hidden");
    }

    $("dailySummaryText").textContent = overview.summary || overview.description || "";

    // Alpha-Seeker L1 Macro Strip
    const l1 = state.data.alphaSeekerL1;
    if (l1) {
      const stEl = $("l1StatusVal");
      stEl.textContent = l1.l1Status || "--";
      stEl.className = l1.l1Status === "偏多" ? "val-up" : l1.l1Status === "偏空" ? "val-down" : "val-flat";
      $("l1EnvCoefVal").textContent = Number(l1.envCoef || 0.8).toFixed(2);
      $("l1DcsVal").textContent = `${Number(l1.dcsPct || 0).toFixed(0)}%`;
      const vixEl = $("l1VixGateVal");
      vixEl.textContent = l1.g3VixTriggered ? `G3 觸發 (VIX ${l1.vixValue})` : `G3 通過 (VIX ${l1.vixValue})`;
      vixEl.className = `mono ${l1.g3VixTriggered ? "val-down" : ""}`;
    }
  }

  // --- 5 Factors ---
  function renderFactors() {
    const factors = state.data.factors || [];
    $("factorList").innerHTML = factors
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

    const contribLabels = factors.map((f) => `${Number(f.contribution).toFixed(1)}`).join(" + ");
    const rawContribSum = factors.reduce((acc, f) => acc + Number(f.contribution || 0), 0);
    const compScore = Number(state.data.overview.compositeScore || 0);
    const explicitPenalty = Number(state.data.overview.riskPenalty || 0);
    // Reconcile any implicit macro/hedging adjustment or rounding delta so the printed equation ALWAYS adds up!
    const residualDiff = Number((compScore - (rawContribSum - explicitPenalty)).toFixed(1));
    const penaltyStr = explicitPenalty > 0 ? ` − 宏觀避險修正 ${explicitPenalty.toFixed(1)}` : "";
    let adjStr = "";
    if (Math.abs(residualDiff) >= 0.2) {
      adjStr = residualDiff < 0
        ? ` − 宏觀／衍生品修正 ${Math.abs(residualDiff).toFixed(1)}`
        : ` + 進位修正 ${residualDiff.toFixed(1)}`;
    }
    $("formulaBreakdownText").textContent = `${contribLabels}${penaltyStr}${adjStr} = ${compScore.toFixed(1)} 分`;
  }

  // --- News Filter Jump Helper ---
  function jumpToNewsFilter({ search = "", topic = "", keyword = "" }) {
    state.searchQuery = search || keyword;
    state.selectedKeyword = keyword;
    state.selectedTopic = topic;
    $("newsSearchInput").value = state.searchQuery;
    if (isMobileViewport() && state.newsView === "neutral") {
      state.newsView = "bullish";
      syncNewsViewTabsUI();
    }
    updateClearButton();
    renderNewsPanel();
    renderNewsLists();
    $("sec-news").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  // --- AI Key Drivers Panel ---
  function renderAiDrivers() {
    const ai = state.data?.aiAnalysis;
    const panel = $("aiDriversPanel");
    if (!ai || !ai.enabled || !Array.isArray(ai.keyDrivers) || !ai.keyDrivers.length) {
      panel.classList.add("hidden");
      return;
    }
    panel.classList.remove("hidden");
    $("aiRegimePill").textContent = ai.marketRegime || "AI 語意歸納";
    const statsParts = [`語意評分 ${ai.ratedNewsCount || 0} 則`];
    if (ai.dedupedEventsCount > 0) statsParts.push(`合併重複事件 ${ai.dedupedEventsCount} 組`);
    if (ai.sarcasmDetectedCount > 0) statsParts.push(`識別 PTT 反串 ${ai.sarcasmDetectedCount} 篇`);
    $("aiMetaStats").textContent = statsParts.join(" · ");

    $("aiDriversGrid").innerHTML = ai.keyDrivers
      .map((kd) => {
        const cls = kd.polarity === "bullish" ? "is-bull" : kd.polarity === "bearish" ? "is-bear" : "is-neutral";
        const polText = kd.polarity === "bullish" ? "利多驅動" : kd.polarity === "bearish" ? "利空壓力" : "中性事件";
        const polColor = kd.polarity === "bullish" ? "is-bull-text" : kd.polarity === "bearish" ? "is-bear-text" : "muted";
        const macroCls = kd.scope === "大盤級" ? "is-macro" : "";
        return `
          <div class="ai-driver-card ${cls}">
            <div class="ai-driver-top">
              <div>
                <span class="scope-pill ${macroCls}">${escapeHtml(kd.scope || "大盤級")}</span>
                <span class="${polColor}" style="margin-left:5px;font-weight:700">${polText}</span>
              </div>
              <span class="impact-badge mono">影響力 ${kd.impact || 5}/10</span>
            </div>
            <div class="ai-driver-event">${escapeHtml(kd.event)}</div>
            <div class="ai-driver-reason">${escapeHtml(kd.reason)}</div>
          </div>
        `;
      })
      .join("");
  }

  // --- News Panel & Lists ---
  function renderNewsPanel() {
    const news = state.data.news || {};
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

    const dirSum = bPct + rPct;
    const bullDir = dirSum > 0 ? ((bPct / dirSum) * 100).toFixed(1) : "50.0";
    const bearDir = dirSum > 0 ? ((rPct / dirSum) * 100).toFixed(1) : "50.0";
    $("bullListShareHint").textContent = `佔多空情緒 ${bullDir}%（總新聞 ${bPct.toFixed(1)}%）`;
    $("bearListShareHint").textContent = `佔多空情緒 ${bearDir}%（總新聞 ${rPct.toFixed(1)}%）`;

    // Update mobile tab counts
    $("tabBullBtn").textContent = `利多 (${counts.bullish})`;
    $("tabBearBtn").textContent = `利空 (${counts.bearish})`;
    $("tabNeutBtn").textContent = `中性 (${counts.neutral})`;

    const renderKwList = (list, type) => {
      if (!list || !list.length) return `<span class="muted small">暫無</span>`;
      return list
        .map((k) => {
          const active = state.selectedKeyword === k.keyword ? "active" : "";
          return `<button type="button" class="kw-chip ${type} ${active}" data-kw="${escapeHtml(k.keyword)}">#${escapeHtml(k.keyword)} <small>${k.count}</small></button>`;
        })
        .join("");
    };
    $("bullKeywords").innerHTML = renderKwList(news.topBullishKeywords, "bull");
    $("bearKeywords").innerHTML = renderKwList(news.topBearishKeywords, "bear");

    document.querySelectorAll(".kw-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const kw = btn.getAttribute("data-kw") || "";
        state.selectedKeyword = state.selectedKeyword === kw ? "" : kw;
        state.searchQuery = state.selectedKeyword;
        state.selectedTopic = "";
        $("newsSearchInput").value = state.searchQuery;
        updateClearButton();
        renderNewsPanel();
        renderNewsLists();
      });
    });
  }

  function initSourceFilterOptions() {
    const allNews = state.data?.news?.allNews || [];
    const sources = Array.from(new Set(allNews.map((n) => n.source).filter(Boolean))).sort();
    const select = $("sourceFilterSelect");
    select.innerHTML = `<option value="all">全部來源 (${allNews.length})</option>`;
    sources.forEach((src) => {
      const cnt = allNews.filter((n) => n.source === src).length;
      const opt = document.createElement("option");
      opt.value = src;
      opt.textContent = `${src} (${cnt})`;
      select.appendChild(opt);
    });
  }

  function filterNewsArray(list) {
    const q = state.searchQuery.trim().toLowerCase();
    const src = state.selectedSource;
    const topic = state.selectedTopic;
    return (list || []).filter((item) => {
      if (src !== "all" && item.source !== src) return false;
      if (topic && !(item.topics || []).includes(topic)) return false;
      if (!q) return true;
      const hay = `${item.title} ${item.summary || ""} ${(item.tags || []).join(" ")} ${item.source}`.toLowerCase();
      return hay.includes(q);
    });
  }

  function buildNewsCardHtml(item, type) {
    const tagsHtml = (item.tags || []).map((t) => `<span class="news-tag">#${escapeHtml(t)}</span>`).join("");
    const scopePill = item.scope
      ? `<span class="scope-pill ${item.scope === "大盤級" ? "is-macro" : ""}">${escapeHtml(item.scope)}</span>`
      : "";
    const aiReasonHtml = item.aiReason
      ? `<div class="news-ai-reason">✨ ${escapeHtml(item.aiReason)}</div>`
      : "";
    const shareBlock =
      type === "neutral"
        ? `<span class="news-share-meter">中性資訊</span>`
        : `
          <div class="news-share-meter">
            <span class="mono">佔${type === "bull" ? "利多" : "利空"} ${Number(item.sideSharePct || 0).toFixed(1)}%</span>
            <div class="share-mini-bar ${type}">
              <span style="width:${Math.min(100, Number(item.sideSharePct || 0) * 3.2)}%"></span>
            </div>
          </div>
        `;
    return `
      <a class="news-card" href="${escapeHtml(item.url)}" target="_blank" rel="noopener noreferrer">
        <div class="news-card-top">
          <div style="display:flex;align-items:center;gap:5px;flex-wrap:wrap;">
            <span class="intensity-tag ${type}">${escapeHtml(item.intensity)}</span>
            ${scopePill}
          </div>
          <span class="news-meta">
            <span>${escapeHtml(item.source)}</span>
            <span>·</span>
            <span>${escapeHtml(formatRelativeTime(item.ageHours, item.publishedAt))}</span>
          </span>
        </div>
        <div class="news-title">${escapeHtml(item.title)}</div>
        ${aiReasonHtml}
        <div class="news-bottom">
          <div class="news-tags">${tagsHtml || `<span class="news-tag">台股快訊</span>`}</div>
          ${shareBlock}
        </div>
      </a>
    `;
  }

  function renderNewsLists() {
    const news = state.data?.news || {};
    const bullish = filterNewsArray(news.bullishList);
    const bearish = filterNewsArray(news.bearishList);
    const neutral = filterNewsArray(news.neutralList);

    $("bullListBadge").textContent = `${bullish.length} 則`;
    $("bearListBadge").textContent = `${bearish.length} 則`;
    $("neutralListBadge").textContent = `${neutral.length} 則`;

    // Active filter banner
    const notice = $("activeFilterNotice");
    const activeParts = [];
    if (state.selectedTopic) {
      const tObj = (news.topics || []).find((t) => t.key === state.selectedTopic);
      activeParts.push(`題材：${tObj ? tObj.name : state.selectedTopic}`);
    }
    if (state.searchQuery.trim()) activeParts.push(`關鍵字：「${state.searchQuery.trim()}」`);
    if (state.selectedSource !== "all") activeParts.push(`來源：${state.selectedSource}`);
    if (activeParts.length) {
      notice.classList.remove("hidden");
      $("activeFilterText").textContent = `目前篩選條件：${activeParts.join(" ｜ ")}（利多 ${bullish.length} · 利空 ${bearish.length} · 中性 ${neutral.length}）`;
    } else {
      notice.classList.add("hidden");
    }

    $("bullishNewsList").innerHTML = bullish.length
      ? bullish.map((n) => buildNewsCardHtml(n, "bull")).join("")
      : `<div class="empty-state">目前沒有符合篩選條件的利多新聞</div>`;
    $("bearishNewsList").innerHTML = bearish.length
      ? bearish.map((n) => buildNewsCardHtml(n, "bear")).join("")
      : `<div class="empty-state">目前沒有符合篩選條件的利空新聞</div>`;
    $("neutralNewsList").innerHTML = neutral.length
      ? neutral.map((n) => buildNewsCardHtml(n, "neutral")).join("")
      : `<div class="empty-state">目前沒有符合篩選條件的中性新聞</div>`;

    const wrap = $("newsColumnsWrap");
    const bullCol = $("bullishColumn");
    const bearCol = $("bearishColumn");
    const neutCol = $("neutralColumn");

    bullCol.classList.add("hidden");
    bearCol.classList.add("hidden");
    neutCol.classList.add("hidden");
    wrap.classList.remove("single-col");

    if (state.newsView === "split") {
      bullCol.classList.remove("hidden");
      bearCol.classList.remove("hidden");
    } else if (state.newsView === "bullish") {
      bullCol.classList.remove("hidden");
      wrap.classList.add("single-col");
    } else if (state.newsView === "bearish") {
      bearCol.classList.remove("hidden");
      wrap.classList.add("single-col");
    } else if (state.newsView === "neutral") {
      neutCol.classList.remove("hidden");
      wrap.classList.add("single-col");
    }
  }

  // --- Hot Stocks in News ---
  function renderHotStocks() {
    const list = state.data?.news?.hotStocks || [];
    const el = $("hotStocksList");
    if (!list.length) {
      el.innerHTML = `<div class="empty-state">今日新聞尚未偵測到集中提及之個股</div>`;
      return;
    }

    el.innerHTML = list
      .map((s) => {
        const pct = s.changePct;
        const pctCls = pct > 0 ? "val-up" : pct < 0 ? "val-down" : "val-flat";
        const cleanName = s.name.replace(/-KY創?$/, "");
        return `
          <button type="button" class="hot-stock-item" data-hot-stock="${escapeHtml(cleanName)}">
            <div class="hs-top">
              <div>
                <span class="hs-name">${escapeHtml(s.name)}</span>
                <span class="hs-code mono">${escapeHtml(s.code)}</span>
              </div>
              <span class="hs-price mono ${pctCls}">${pct !== null && pct !== undefined ? formatSigned(pct, 2, "%") : ""}</span>
            </div>
            <div class="hs-counts mono">
              <span>提及 ${s.total} 篇</span>
              <span><strong class="is-bull-text">${s.bullish}多</strong> · ${s.neutral}中 · <strong class="is-bear-text">${s.bearish}空</strong></span>
            </div>
            <div class="hs-bar">
              <div class="seg-bull" style="width:${s.bullishPct}%"></div>
              <div class="seg-neutral" style="width:${s.neutralPct}%"></div>
              <div class="seg-bear" style="width:${s.bearishPct}%"></div>
            </div>
          </button>
        `;
      })
      .join("");

    el.querySelectorAll("[data-hot-stock]").forEach((btn) => {
      btn.addEventListener("click", () => {
        jumpToNewsFilter({ search: btn.getAttribute("data-hot-stock") || "" });
      });
    });
  }

  // --- Topic Sentiment Radar ---
  function renderTopicRadar() {
    const topics = state.data?.news?.topics || [];
    const el = $("topicRadarList");
    if (!topics.length) {
      el.innerHTML = `<div class="empty-state">暫無題材分類資料</div>`;
      return;
    }

    el.innerHTML = topics
      .map(
        (t) => `
        <button type="button" class="topic-row" data-topic-key="${escapeHtml(t.key)}">
          <div class="topic-top">
            <span class="topic-name">${escapeHtml(t.name)} <small class="muted mono">(${t.total} 篇)</small></span>
            <span class="topic-stats mono">
              <strong class="is-bull-text">多 ${t.bullishPct}%</strong> · 中 ${t.neutralPct}% · <strong class="is-bear-text">空 ${t.bearishPct}%</strong>
            </span>
          </div>
          <div class="split-bar compact-bar">
            <div class="split-seg seg-bull" style="width:${t.bullishPct}%"></div>
            <div class="split-seg seg-neutral" style="width:${t.neutralPct}%"></div>
            <div class="split-seg seg-bear" style="width:${t.bearishPct}%"></div>
          </div>
        </button>
      `
      )
      .join("");

    el.querySelectorAll("[data-topic-key]").forEach((btn) => {
      btn.addEventListener("click", () => {
        jumpToNewsFilter({ topic: btn.getAttribute("data-topic-key") || "" });
      });
    });
  }

  // --- PTT Stock Retail Sentiment ---
  function renderPttSection() {
    const ptt = state.data?.ptt || {};
    const newsScore = Number(state.data?.overview?.newsSentimentScore || 50);
    const pttScore = Number(ptt.score || 50);

    $("pttBoomBadge").textContent = `爆文 ${ptt.boomCount || 0} 篇`;
    const scoreEl = $("pttScoreBadge");
    scoreEl.textContent = `散戶 ${pttScore.toFixed(1)} 分`;
    scoreEl.className = `sentiment-badge mono ${pttScore >= 60 ? "bg-up-soft" : pttScore <= 42 ? "bg-down-soft" : ""}`;
    if (pttScore > 42 && pttScore < 60) {
      scoreEl.style.background = "rgba(245, 158, 11, 0.16)";
      scoreEl.style.color = "#fcd34d";
    } else {
      scoreEl.style.background = "";
      scoreEl.style.color = "";
    }

    $("pttTotalPosts").textContent = ptt.totalPosts || 0;
    const sh = ptt.share || { bullishPct: 0, neutralPct: 100, bearishPct: 0 };
    $("pttShareText").textContent = `偏多 ${sh.bullishPct}% ｜ 中性 ${sh.neutralPct}% ｜ 偏空 ${sh.bearishPct}%`;
    $("pttBarBull").style.width = `${sh.bullishPct}%`;
    $("pttBarNeutral").style.width = `${sh.neutralPct}%`;
    $("pttBarBear").style.width = `${sh.bearishPct}%`;

    const diff = pttScore - newsScore;
    if (ptt.aiSummary) {
      $("pttVsMediaBox").innerHTML = `<strong>✨ AI 散戶解讀（${escapeHtml(ptt.aiMoodLabel || "PTT 股版")}）</strong>：${escapeHtml(ptt.aiSummary)}`;
    } else {
      $("pttVsMediaBox").innerHTML =
        Math.abs(diff) < 10
          ? `<strong>媒體與散戶方向一致</strong>：PTT 散戶（${pttScore.toFixed(1)}）與財經新聞（${newsScore.toFixed(1)}）情緒接近，市場共識明確。`
          : diff > 0
            ? `<strong>散戶比媒體更嗨（+${diff.toFixed(1)} 分）</strong>：PTT 股版氣氛明顯比新聞熱絡，留意散戶 FOMO 追價與短線過熱反指標。`
            : `<strong>媒體偏多、散戶半信半疑（${diff.toFixed(1)} 分）</strong>：新聞氣氛樂觀（${newsScore.toFixed(1)}），但 PTT 散戶仍相對觀望（${pttScore.toFixed(1)}），行情常在半信半疑中推進。`;
    }

    const posts = ptt.hotPosts || [];
    $("pttHotPostsGrid").innerHTML = posts.length
      ? posts
          .map((p) => {
            const pushCls = p.pushNum >= 99 ? "is-boom" : p.pushNum >= 30 ? "is-hot" : p.pushNum < 0 ? "is-neg" : "";
            const sentCls = p.sentiment === "bullish" ? "bull" : p.sentiment === "bearish" ? "bear" : "neutral";
            const sarcasmBadge = p.isSarcasm ? `<span class="sarcasm-pill">🎭 反串</span>` : "";
            return `
              <a class="ptt-post" href="${escapeHtml(p.url)}" target="_blank" rel="noopener noreferrer">
                <span class="ptt-push mono ${pushCls}">${escapeHtml(p.pushRaw)}</span>
                <div class="ptt-post-body">
                  <div class="ptt-post-title">${escapeHtml(p.title)}</div>
                  <div class="ptt-post-meta">
                    <span class="intensity-tag ${sentCls}">${escapeHtml(p.intensity)}</span>
                    ${sarcasmBadge}
                    <span>${escapeHtml(p.date || "")}</span>
                    ${(p.tags || []).map((t) => `<span class="news-tag">#${escapeHtml(t)}</span>`).join("")}
                  </div>
                </div>
              </a>
            `;
          })
          .join("")
      : `<div class="empty-state">暫無 PTT 股版資料</div>`;
  }

  // --- 1-Year Extreme Sentiment Backtest ---
  function renderBacktest() {
    const bt = state.data?.backtest || {};
    const score = Number(state.data?.overview?.compositeScore || 50);
    const activeKey = score < 38 ? "fear" : score > 62 ? "greed" : "neutral";

    $("backtestSampleBadge").textContent = bt.sampleDays
      ? `${bt.periodStart || ""} ~ ${bt.periodEnd || ""}（${bt.sampleDays} 交易日）`
      : "近 1 年真實數據";

    const zones = bt.zones || [];
    $("backtestGrid").innerHTML = zones.length
      ? zones
          .map((z) => {
            const isNow = z.key === activeKey;
            const cls5 = z.avg5dPct > 0 ? "val-up" : z.avg5dPct < 0 ? "val-down" : "val-flat";
            const cls20 = z.avg20dPct > 0 ? "val-up" : z.avg20dPct < 0 ? "val-down" : "val-flat";
            return `
              <div class="bt-zone ${isNow ? "is-active" : ""}">
                <div class="bt-head">
                  <span class="bt-title">${escapeHtml(z.label)}</span>
                  <div class="bt-head-right">
                    <span class="bt-days mono">${z.days} 天</span>
                    ${isNow ? `<span class="bt-now-tag">目前區間</span>` : ""}
                  </div>
                </div>
                <div class="bt-metric-row">
                  <span class="bt-label">後 5 日平均 / 勝率</span>
                  <strong class="mono ${cls5}">${formatSigned(z.avg5dPct, 2, "%")} <small class="muted">(${z.win5dPct ?? "--"}%)</small></strong>
                </div>
                <div class="bt-metric-row">
                  <span class="bt-label">後 20 日平均 / 勝率</span>
                  <strong class="mono ${cls20}">${formatSigned(z.avg20dPct, 2, "%")} <small class="muted">(${z.win20dPct ?? "--"}%)</small></strong>
                </div>
              </div>
            `;
          })
          .join("")
      : `<div class="empty-state">樣本不足，暫無回測數據</div>`;
  }

  // --- Hard Market Metrics ---
  function renderHardMetrics() {
    const { institutional, margin, futures, breadth, options } = state.data.market || {};

    // Futures & MTX Retail Contrarian
    if (futures) {
      $("futuresDateLabel").textContent = futures.date ? `(${futures.date})` : "";
      const txEl = $("txForeignNetVal");
      if (futures.txForeignNetOi !== null && futures.txForeignNetOi !== undefined) {
        const v = Number(futures.txForeignNetOi);
        txEl.textContent = `${v > 0 ? "+" : ""}${v.toLocaleString()} 口`;
        txEl.className = `futures-val mono ${v > 0 ? "val-up" : v < -35000 ? "val-down" : "val-flat"}`;
        $("txForeignHint").textContent =
          v <= -40000
            ? "外資淨空單水位偏高，留意避險或壓盤力道"
            : v >= 0
              ? "外資期貨呈淨多單，態度偏向正向"
              : "外資維持常態避險淨空單水位";
      }
      const mtxEl = $("mtxRetailRatioVal");
      if (futures.mtxRetailRatioPct !== null && futures.mtxRetailRatioPct !== undefined) {
        const r = Number(futures.mtxRetailRatioPct);
        mtxEl.textContent = formatSigned(r, 2, "%");
        // Contrarian highlight: retail short (negative) -> bullish (val-up); retail long (positive) -> bearish warning (val-down)
        mtxEl.className = `futures-val mono ${r <= -15 ? "val-up" : r >= 15 ? "val-down" : "val-flat"}`;
        $("mtxRetailHint").textContent = futures.retailSignal || "";
      }
    }

    // Institutional + Margin
    if (institutional) {
      $("instDateLabel").textContent = institutional.date ? `(${institutional.date})` : "";
      const setInst = (id, val) => {
        const el = $(id);
        el.textContent = `${formatSigned(val, 1)}億`;
        el.className = `mono ${val > 0 ? "val-up" : val < 0 ? "val-down" : "val-flat"}`;
      };
      setInst("instForeign", institutional.latestForeignBillion);
      setInst("instTrust", institutional.latestTrustBillion);
      setInst("instDealer", institutional.latestDealerBillion);
      setInst("instTotal", institutional.latestTotalBillion);

      const v5 = Number(institutional.sum5dTotalBillion || 0);
      const badge5d = $("inst5dBadge");
      badge5d.textContent = `近5日 ${formatSigned(v5, 1)} 億`;
      badge5d.className = `mono metric-pill ${v5 > 0 ? "bg-up-soft" : v5 < 0 ? "bg-down-soft" : ""}`;
    }

    if (margin) {
      $("marginBalanceVal").textContent =
        margin.balanceBillion !== null && margin.balanceBillion !== undefined
          ? `${Number(margin.balanceBillion).toLocaleString()} 億`
          : "-- 億";
      const m1 = $("marginChangeVal");
      m1.textContent = `${formatSigned(margin.changeBillion, 2)} 億`;
      m1.className = `mono ${margin.changeBillion > 0 ? "val-up" : margin.changeBillion < 0 ? "val-down" : "val-flat"}`;

      const m5 = $("marginChange5dVal");
      m5.textContent = `${formatSigned(margin.change5dBillion, 2)} 億`;
      m5.className = `mono ${margin.change5dBillion > 0 ? "val-up" : margin.change5dBillion < 0 ? "val-down" : "val-flat"}`;
    }

    // Breadth
    if (breadth) {
      const adv = Number(breadth.advancing || 0);
      const dec = Number(breadth.declining || 0);
      const flat = Number(breadth.unchanged || 0);
      const total = Math.max(1, adv + dec + flat);

      $("breadthAdv").textContent = adv;
      $("breadthDec").textContent = dec;
      $("breadthFlat").textContent = flat;
      $("breadthLimitUp").textContent = `漲停 ${breadth.limitUp || 0}`;
      $("breadthLimitDown").textContent = `跌停 ${breadth.limitDown || 0}`;

      const ratio = Number(breadth.advanceRatioPct || 50);
      const ratioEl = $("breadthRatioBadge");
      ratioEl.textContent = `上漲比 ${ratio.toFixed(1)}%`;
      ratioEl.className = `mono metric-pill ${ratio >= 55 ? "bg-up-soft" : ratio <= 45 ? "bg-down-soft" : ""}`;

      $("breadthBarUp").style.width = `${(adv / total) * 100}%`;
      $("breadthBarFlat").style.width = `${(flat / total) * 100}%`;
      $("breadthBarDown").style.width = `${(dec / total) * 100}%`;
    }

    // Options Put/Call Ratio
    if (options) {
      $("pcrDateLabel").textContent = options.date ? `資料日：${options.date}` : "";
      const oi = options.oiPutCallRatio;
      const vol = options.volPutCallRatio;
      const oiEl = $("pcrOiValue");
      if (oi !== null && oi !== undefined) {
        oiEl.textContent = `${Number(oi).toFixed(2)}%`;
        oiEl.className = `pcr-val mono ${oi >= 105 ? "val-up" : oi <= 90 ? "val-down" : "val-flat"}`;
        $("pcrOiHint").textContent =
          oi >= 105 ? "高於 105%：賣權未平倉支撐強" : oi <= 90 ? "低於 90%：市場避險壓力較重" : "接近 100%：多空力道均衡";
      }
      $("pcrVolValue").textContent = vol !== null && vol !== undefined ? `${Number(vol).toFixed(2)}%` : "--%";
    }
  }

  // --- Top Movers ---
  function renderMovers() {
    const breadth = state.data?.market?.breadth || {};
    const buildMoverList = (items, isUp) =>
      items && items.length
        ? items
            .map(
              (m) => `
            <div class="mover-item">
              <div class="mover-name-wrap">
                <span class="mover-name">${escapeHtml(m.name)}</span>
                <span class="mover-code mono">${escapeHtml(m.code)} · ${Number(m.volumeLots || 0).toLocaleString()} 張</span>
              </div>
              <div class="mover-price-wrap mono">
                <span class="mover-price">${Number(m.close).toFixed(2)}</span>
                <span class="mover-pct ${isUp ? "val-up" : "val-down"}">${formatSigned(m.changePct, 2, "%")}</span>
              </div>
            </div>
          `
            )
            .join("")
        : `<div class="empty-state">暫無資料</div>`;

    $("topGainersList").innerHTML = buildMoverList(breadth.topGainers, true);
    $("topLosersList").innerHTML = buildMoverList(breadth.topLosers, false);
  }

  function renderApiStatus() {
    const statusMap = state.data?.meta?.apiStatus || {};
    $("apiStatusBadges").innerHTML = Object.entries(statusMap)
      .map(([name, val]) => `<span class="api-badge ${String(val).startsWith("FAIL") ? "fail" : ""}">${escapeHtml(name)}：${escapeHtml(val)}</span>`)
      .join("");
  }

  // --- ECharts ---
  function ensureChart(key, domId) {
    if (!window.echarts) return null;
    if (!state.charts[key]) state.charts[key] = window.echarts.init($(domId));
    return state.charts[key];
  }

  function renderGaugeChart() {
    const loadingEl = $("gaugeLoading");
    if (loadingEl) loadingEl.classList.add("hidden");
    const chart = ensureChart("gauge", "sentimentGaugeChart");
    if (!chart) return;
    const score = Number(state.data.overview.compositeScore || 50);
    const c = getPaletteColors();
    const mobile = isMobileViewport();

    chart.setOption({
      animation: false,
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
            valueAnimation: false,
            fontSize: mobile ? 32 : 38,
            fontWeight: 800,
            fontFamily: "JetBrains Mono, monospace",
            offsetCenter: [0, "-10%"],
            color: "#f8fafc",
            formatter: (v) => `${Number(v).toFixed(1)}`,
          },
          data: [{ value: score, name: state.data.overview.label || "" }],
        },
      ],
    }, true);
  }

  function renderTrendChart() {
    const chart = ensureChart("trend", "historyTrendChart");
    if (!chart) return;
    const history = state.data.history || [];
    const c = getPaletteColors();
    const mobile = isMobileViewport();
    const taiexVals = history.map((h) => Number(h.taiex)).filter((v) => Number.isFinite(v) && v > 0);
    const minT = taiexVals.length ? Math.min(...taiexVals) : 0;
    const maxT = taiexVals.length ? Math.max(...taiexVals) : 0;
    // Add proportional vertical padding so 30-day chart amplitude is visually realistic instead of exaggerated edge-to-edge
    const yMin = taiexVals.length ? Math.floor((minT * 0.96) / 500) * 500 : undefined;
    const yMax = taiexVals.length ? Math.ceil((maxT * 1.04) / 500) * 500 : undefined;

    chart.setOption({
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        backgroundColor: "rgba(15, 23, 42, 0.95)",
        borderColor: "rgba(148, 163, 184, 0.3)",
        textStyle: { color: "#f1f5f9", fontSize: 12 },
      },
      legend: { top: 0, textStyle: { color: "#cbd5e1", fontSize: 11.5 } },
      grid: { left: mobile ? 46 : 56, right: mobile ? 34 : 46, top: 36, bottom: 26 },
      xAxis: {
        type: "category",
        data: history.map((h) => h.date.slice(5)),
        axisLine: { lineStyle: { color: "rgba(148,163,184,0.25)" } },
        axisLabel: { color: "#94a3b8", fontSize: 10.5 },
      },
      yAxis: [
        {
          type: "value",
          min: yMin,
          max: yMax,
          axisLabel: {
            color: "#94a3b8",
            fontSize: 10.5,
            formatter: (v) => (mobile ? `${(v / 1000).toFixed(1)}k` : v.toLocaleString()),
          },
          splitLine: { lineStyle: { color: "rgba(148,163,184,0.1)" } },
        },
        {
          type: "value",
          min: 0,
          max: 100,
          axisLabel: { color: "#94a3b8", fontSize: 10.5 },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: "加權指數",
          type: "line",
          yAxisIndex: 0,
          data: history.map((h) => h.taiex),
          smooth: 0.25,
          symbol: "circle",
          symbolSize: 4,
          lineStyle: { width: 2.3, color: "#38bdf8" },
          itemStyle: { color: "#38bdf8" },
        },
        {
          name: "市場情緒",
          type: "line",
          yAxisIndex: 1,
          data: history.map((h) => h.sentiment),
          smooth: 0.3,
          symbol: "none",
          lineStyle: { width: 2, color: c.bullBright },
          itemStyle: { color: c.bullBright },
          areaStyle: {
            color: new window.echarts.graphic.LinearGradient(0, 0, 0, 1, [
              { offset: 0, color: `${c.bull}44` },
              { offset: 1, color: `${c.bull}02` },
            ]),
          },
          markLine: {
            silent: true,
            symbol: "none",
            lineStyle: { type: "dashed", color: "rgba(245,158,11,0.45)" },
            data: [{ yAxis: 50 }],
          },
        },
      ],
    });
  }

  function renderSectorChart() {
    const chart = ensureChart("sector", "sectorBarChart");
    if (!chart) return;
    const sectors = (state.data.market?.sectors || []).slice().reverse();
    const c = getPaletteColors();
    const mobile = isMobileViewport();

    chart.setOption({
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "shadow" },
        backgroundColor: "rgba(15, 23, 42, 0.95)",
        borderColor: "rgba(148, 163, 184, 0.3)",
        textStyle: { color: "#f1f5f9", fontSize: 12 },
        formatter: (params) => `${params[0].name}：<strong>${formatSigned(params[0].value, 2, "%")}</strong>`,
      },
      grid: { left: mobile ? 76 : 94, right: 44, top: 8, bottom: 22 },
      xAxis: {
        type: "value",
        axisLabel: { color: "#94a3b8", fontSize: 10.5, formatter: "{value}%" },
        splitLine: { lineStyle: { color: "rgba(148,163,184,0.1)" } },
      },
      yAxis: {
        type: "category",
        data: sectors.map((s) => s.name),
        axisLine: { lineStyle: { color: "rgba(148,163,184,0.2)" } },
        axisLabel: { color: "#cbd5e1", fontSize: mobile ? 10.5 : 11.5 },
      },
      series: [
        {
          type: "bar",
          barMaxWidth: 15,
          data: sectors.map((s) => ({
            value: s.changePct,
            itemStyle: {
              color: s.changePct >= 0 ? c.bull : c.bear,
              borderRadius: s.changePct >= 0 ? [0, 5, 5, 0] : [5, 0, 0, 5],
            },
          })),
          label: {
            show: true,
            position: "right",
            fontSize: 10.5,
            fontFamily: "JetBrains Mono, monospace",
            color: "#cbd5e1",
            formatter: (p) => formatSigned(p.value, 2, "%"),
          },
        },
      ],
    });
  }

  // --- Events & Mobile Scroll Spy ---
  function updateClearButton() {
    const hasFilter = Boolean(state.searchQuery.trim() || state.selectedSource !== "all" || state.selectedTopic);
    $("clearFilterBtn").classList.toggle("hidden", !hasFilter);
  }

  function clearAllNewsFilters() {
    state.searchQuery = "";
    state.selectedKeyword = "";
    state.selectedTopic = "";
    state.selectedSource = "all";
    $("newsSearchInput").value = "";
    $("sourceFilterSelect").value = "all";
    // Restore split dual-column view on desktop when clearing filters
    if (!isMobileViewport()) {
      state.newsView = "split";
      syncNewsViewTabsUI();
    }
    updateClearButton();
    renderNewsPanel();
    renderNewsLists();
  }

  function setupMobileScrollSpy() {
    const links = Array.from(document.querySelectorAll(".mnav-item[data-target]"));
    const sections = links.map((a) => $(a.getAttribute("data-target"))).filter(Boolean);
    if (!("IntersectionObserver" in window) || !sections.length) return;

    const io = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) {
            const id = entry.target.id;
            links.forEach((a) => a.classList.toggle("active", a.getAttribute("data-target") === id));
          }
        });
      },
      { rootMargin: "-25% 0px -65% 0px", threshold: 0 }
    );
    sections.forEach((s) => io.observe(s));
  }

  function bindEvents() {
    $("paletteToggleBtn").addEventListener("click", () => {
      applyPalette(state.palette === "tw" ? "us" : "tw");
    });

    // News share mode
    document.querySelectorAll(".mode-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".mode-btn").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.shareMode = btn.getAttribute("data-share-mode") || "weighted";
        renderNewsPanel();
      });
    });

    // News view tabs
    document.querySelectorAll(".view-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.newsView = btn.getAttribute("data-news-view") || "split";
        syncNewsViewTabsUI();
        renderNewsLists();
      });
    });

    $("newsSearchInput").addEventListener("input", (e) => {
      state.searchQuery = e.target.value;
      state.selectedKeyword = "";
      updateClearButton();
      renderNewsPanel();
      renderNewsLists();
    });
    $("sourceFilterSelect").addEventListener("change", (e) => {
      state.selectedSource = e.target.value;
      updateClearButton();
      renderNewsLists();
    });
    $("clearFilterBtn").addEventListener("click", clearAllNewsFilters);
    $("clearAllFilterPill").addEventListener("click", clearAllNewsFilters);

    // Modal
    const modal = $("methodologyModal");
    $("methodologyBtn").addEventListener("click", () => modal.classList.remove("hidden"));
    $("closeModalBtn").addEventListener("click", () => modal.classList.add("hidden"));
    $("modalBackdrop").addEventListener("click", () => modal.classList.add("hidden"));

    // Manual Refresh Modal & Cloud Dispatch
    bindManualRefreshEvents();

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        modal.classList.add("hidden");
        $("refreshModal").classList.add("hidden");
      }
    });

    // Resize charts & adapt mobile sizing
    let resizeTimer = null;
    window.addEventListener("resize", () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        if (state.data) {
          renderGaugeChart();
          renderTrendChart();
          renderSectorChart();
        }
        Object.values(state.charts).forEach((ch) => ch && ch.resize());
      }, 150);
    });

    setupMobileScrollSpy();
  }

  // --- Manual Cloud Update (GitHub Actions workflow_dispatch + Live Polling) ---
  function getStoredGhToken() {
    try {
      return (localStorage.getItem(GH_TOKEN_KEY) || "").trim();
    } catch (_) {
      return "";
    }
  }

  function setStoredGhToken(token) {
    try {
      if (token) localStorage.setItem(GH_TOKEN_KEY, token.trim());
      else localStorage.removeItem(GH_TOKEN_KEY);
    } catch (_) {}
  }

  function syncRefreshModalUI(forceEditToken = false) {
    const token = getStoredGhToken();
    const hasToken = Boolean(token);
    const pill = $("tokenStatusPill");
    pill.textContent = hasToken ? "已設定 Token ✓" : "尚未設定 Token";
    pill.style.color = hasToken ? "#86efac" : "";
    pill.style.borderColor = hasToken ? "rgba(34,197,94,0.38)" : "";

    if (hasToken && !forceEditToken) {
      $("tokenConfiguredBox").classList.remove("hidden");
      $("tokenSetupBox").classList.add("hidden");
    } else {
      $("tokenConfiguredBox").classList.add("hidden");
      $("tokenSetupBox").classList.remove("hidden");
      $("clearTokenBtn").classList.toggle("hidden", !hasToken);
      if (!hasToken) $("ghTokenInput").value = "";
    }
  }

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

  function setRefreshButtonBusy(busy) {
    state.isUpdating = busy;
    const btn = $("manualRefreshBtn");
    btn.disabled = busy;
    btn.classList.toggle("is-spinning", busy);
    $("refreshBtnText").textContent = busy ? "更新中..." : "更新";
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  async function triggerCloudWorkflowUpdate(token) {
    if (state.isUpdating) return;
    $("refreshModal").classList.add("hidden");
    setRefreshButtonBusy(true);
    setUpdateBar("loading", "正在送出雲端更新指令至 GitHub Actions...");

    const dispatchStartMs = Date.now();
    const prevUpdatedAt = state.data?.meta?.updatedAt || "";
    const headers = {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${token}`,
      "X-GitHub-Api-Version": "2022-11-28",
    };

    try {
      const dispatchRes = await fetch(
        `https://api.github.com/repos/${GH_REPO}/actions/workflows/${GH_WORKFLOW}/dispatches`,
        {
          method: "POST",
          headers: { ...headers, "Content-Type": "application/json" },
          body: JSON.stringify({ ref: "main" }),
        }
      );

      if (dispatchRes.status === 401 || dispatchRes.status === 403) {
        throw new Error("GitHub Token 無效或權限不足（請確認已勾選 Actions: Read and write 權限）。");
      }
      if (!dispatchRes.ok) {
        const errText = await dispatchRes.text().catch(() => "");
        throw new Error(`觸發失敗（HTTP ${dispatchRes.status}）${errText ? "：" + errText.slice(0, 80) : ""}`);
      }

      setUpdateBar("loading", "已送出更新指令！正在等待 GitHub Actions 啟動執行（約 30–45 秒）...");

      // Poll workflow run status up to ~3 minutes
      let matchedRun = null;
      const maxAttempts = 36;
      for (let attempt = 1; attempt <= maxAttempts; attempt++) {
        await sleep(5000);
        const runsRes = await fetch(
          `https://api.github.com/repos/${GH_REPO}/actions/workflows/${GH_WORKFLOW}/runs?per_page=5&t=${Date.now()}`,
          { headers, cache: "no-store" }
        );
        if (!runsRes.ok) continue;
        const runsJson = await runsRes.json();
        const runs = runsJson.workflow_runs || [];

        if (!matchedRun) {
          matchedRun = runs.find(
            (r) => r.event === "workflow_dispatch" && new Date(r.created_at).getTime() >= dispatchStartMs - 20000
          );
        } else {
          const updated = runs.find((r) => r.id === matchedRun.id);
          if (updated) matchedRun = updated;
        }

        if (!matchedRun) {
          setUpdateBar("loading", `已送出指令，等待雲端排程啟動中（${attempt * 5} 秒）...`);
          continue;
        }

        if (matchedRun.status === "queued" || matchedRun.status === "waiting") {
          setUpdateBar("loading", `雲端機器人排隊中（${attempt * 5} 秒）...`, matchedRun.html_url);
        } else if (matchedRun.status === "in_progress") {
          setUpdateBar("loading", `正在抓取最新台股、期貨、美股、新聞與 PTT 並部署至 Firebase（${attempt * 5} 秒）...`, matchedRun.html_url);
        } else if (matchedRun.status === "completed") {
          if (matchedRun.conclusion === "success") {
            setUpdateBar("loading", "部署完成！正在拉取最新資料刷新畫面...", matchedRun.html_url);
            // Retry fetch briefly in case Firebase CDN is still propagating
            for (let retry = 0; retry < 4; retry++) {
              await sleep(2200);
              await loadData();
              if (state.data?.meta?.updatedAt && state.data.meta.updatedAt !== prevUpdatedAt) break;
            }
            const latestLabel = state.data?.meta?.updatedAtDisplay || "剛剛";
            setUpdateBar("success", `✅ 雲端更新成功！畫面已切換至最新資料（${latestLabel}）`, matchedRun.html_url);
            setRefreshButtonBusy(false);
            return;
          } else {
            throw new Error(`雲端更新任務執行異常（狀態：${matchedRun.conclusion || "failed"}），請點擊右側查看紀錄。`);
          }
        }
      }

      // Timeout fallback: reload JSON anyway
      await loadData();
      setUpdateBar(
        "loading",
        "雲端任務仍在執行中，稍後可點「更新 ➔ 重新讀取已發布資料」或查看 GitHub Actions 紀錄。",
        matchedRun?.html_url || `https://github.com/${GH_REPO}/actions`
      );
    } catch (err) {
      setUpdateBar("error", `⚠️ ${err.message || "雲端更新失敗"}`, `https://github.com/${GH_REPO}/actions`);
    } finally {
      setRefreshButtonBusy(false);
    }
  }

  function bindManualRefreshEvents() {
    const refreshModal = $("refreshModal");

    $("manualRefreshBtn").addEventListener("click", () => {
      if (state.isUpdating) return;
      syncRefreshModalUI(false);
      refreshModal.classList.remove("hidden");
    });

    $("closeRefreshModalBtn").addEventListener("click", () => refreshModal.classList.add("hidden"));
    $("refreshModalBackdrop").addEventListener("click", () => refreshModal.classList.add("hidden"));

    $("editTokenToggleBtn").addEventListener("click", () => {
      syncRefreshModalUI(true);
      $("ghTokenInput").focus();
    });

    $("clearTokenBtn").addEventListener("click", () => {
      setStoredGhToken("");
      syncRefreshModalUI(true);
    });

    $("triggerCloudUpdateBtn").addEventListener("click", () => {
      const token = getStoredGhToken();
      if (!token) {
        syncRefreshModalUI(true);
        return;
      }
      triggerCloudWorkflowUpdate(token);
    });

    $("saveAndRunTokenBtn").addEventListener("click", () => {
      const token = $("ghTokenInput").value.trim();
      if (!token) {
        $("ghTokenInput").focus();
        return;
      }
      setStoredGhToken(token);
      syncRefreshModalUI(false);
      triggerCloudWorkflowUpdate(token);
    });

    $("reloadJsonOnlyBtn").addEventListener("click", async () => {
      refreshModal.classList.add("hidden");
      setRefreshButtonBusy(true);
      setUpdateBar("loading", "正在重新讀取 Firebase 最新已發布資料...");
      await loadData();
      const latestLabel = state.data?.meta?.updatedAtDisplay || "最新";
      setUpdateBar("success", `✅ 已重新載入雲端資料（更新時間：${latestLabel}）`);
      setRefreshButtonBusy(false);
    });

    $("dismissUpdateBarBtn").addEventListener("click", () => {
      $("updateProgressBar").classList.add("hidden");
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    applyPalette(state.palette);
    bindEvents();
    loadData();
  });
})();
