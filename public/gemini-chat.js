(() => {
  "use strict";

  const GEMINI_KEY_STORAGE = "tw_pulse_gemini_key_v1";
  const USAGE_STORAGE = "tw_pulse_gemini_usage_v1";
  const MODELS_CACHE_KEY = "tw_pulse_gemini_models_v1";
  const MAX_HISTORY_MSGS = 6; // Keep last 3 Q&A turns in API payload to save tokens

  const chatState = {
    isOpen: false,
    isSending: false,
    mode: "lite", // "lite" (default, highest free RPD) | "flash"
    useSearch: false, // OFF by default to preserve free quota
    showKeyPanel: false,
    messages: [], // { role: "user"|"model", text, meta?, sources?, isError? }
    resolvedModels: null,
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

  function renderMarkdownLite(raw) {
    let s = escapeHtml(raw || "");
    // Inline code
    s = s.replace(/`([^`\n]+)`/g, '<code class="gc-code">$1</code>');
    // Bold
    s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    // Lines -> paragraphs & bullet lists
    const lines = s.split(/\r?\n/);
    const out = [];
    let inList = false;
    for (const line of lines) {
      const trimmed = line.trim();
      const bulletMatch = trimmed.match(/^(?:[-•*]|\d+\.)\s+(.*)$/);
      if (bulletMatch) {
        if (!inList) {
          out.push('<ul class="gc-list">');
          inList = true;
        }
        out.push(`<li>${bulletMatch[1]}</li>`);
      } else {
        if (inList) {
          out.push("</ul>");
          inList = false;
        }
        if (trimmed.startsWith("### ")) {
          out.push(`<div class="gc-h">${trimmed.slice(4)}</div>`);
        } else if (trimmed.startsWith("## ")) {
          out.push(`<div class="gc-h">${trimmed.slice(3)}</div>`);
        } else if (trimmed === "") {
          out.push('<div class="gc-gap"></div>');
        } else {
          out.push(`<p class="gc-p">${trimmed}</p>`);
        }
      }
    }
    if (inList) out.push("</ul>");
    return out.join("");
  }

  // --- Local Storage Helpers ---
  function getApiKey() {
    try {
      return (localStorage.getItem(GEMINI_KEY_STORAGE) || "").trim();
    } catch (_) {
      return "";
    }
  }

  function setApiKey(key) {
    try {
      const clean = (key || "").trim();
      if (clean) localStorage.setItem(GEMINI_KEY_STORAGE, clean);
      else localStorage.removeItem(GEMINI_KEY_STORAGE);
      sessionStorage.removeItem(MODELS_CACHE_KEY);
      chatState.resolvedModels = null;
    } catch (_) {}
  }

  function getTodayStr() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function getTodayUsage() {
    const today = getTodayStr();
    try {
      const raw = JSON.parse(localStorage.getItem(USAGE_STORAGE) || "null");
      if (raw && raw.date === today) return raw;
    } catch (_) {}
    return { date: today, calls: 0, tokens: 0 };
  }

  function recordUsage(tokens) {
    const u = getTodayUsage();
    u.calls += 1;
    u.tokens += Number(tokens || 0);
    try {
      localStorage.setItem(USAGE_STORAGE, JSON.stringify(u));
    } catch (_) {}
    updateUsagePill();
  }

  function formatTok(n) {
    if (!n) return "0";
    if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
    return String(n);
  }

  // --- Model Discovery (cached in sessionStorage to avoid extra API calls) ---
  function parseVersionTuple(name) {
    const m = name.match(/gemini-(\d+)(?:\.(\d+))?/);
    if (!m) return [0, 0];
    return [parseInt(m[1], 10) || 0, parseInt(m[2] || "0", 10) || 0];
  }

  async function resolveCandidateModels(apiKey) {
    const fallbackLite = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-helium"];
    const fallbackFlash = ["gemini-helium", "gemini-4-hydrogen", "gemini-3.5-flash-lite"];

    if (!chatState.resolvedModels) {
      try {
        const cached = JSON.parse(sessionStorage.getItem(MODELS_CACHE_KEY) || "null");
        if (cached && cached.ts && Date.now() - cached.ts < 6 * 3600 * 1000 && cached.lite?.length) {
          chatState.resolvedModels = cached;
        }
      } catch (_) {}
    }

    if (!chatState.resolvedModels) {
      try {
        const res = await fetch(
          `https://generativelanguage.googleapis.com/v1beta/models?key=${encodeURIComponent(apiKey)}&pageSize=100`
        );
        if (res.ok) {
          const json = await res.json();
          const models = (json.models || [])
            .filter((m) => (m.supportedGenerationMethods || []).includes("generateContent"))
            .map((m) => (m.name || "").replace(/^models\//, ""))
            .filter((n) => {
              if (!/^gemini-\d/.test(n) || !n.includes("flash")) return false;
              const blocked = ["tts", "audio", "image", "vision", "exp", "preview", "thinking", "robotics", "computer", "customtools", "001", "latest"];
              return !blocked.some((b) => n.includes(b));
            });

          const cmpDesc = (a, b) => {
            const va = parseVersionTuple(a);
            const vb = parseVersionTuple(b);
            if (vb[0] !== va[0]) return vb[0] - va[0];
            if (vb[1] !== va[1]) return vb[1] - va[1];
            return a.length - b.length;
          };

          const lites = [...new Set(models.filter((n) => n.includes("flash-lite")))].sort(cmpDesc);
          const flashes = [...new Set(models.filter((n) => !n.includes("flash-lite")))].sort(cmpDesc);

          const resolved = {
            ts: Date.now(),
            lite: [...new Set([...lites, ...flashes, ...fallbackLite])].slice(0, 3),
            flash: [...new Set([...flashes, ...lites, ...fallbackFlash])].slice(0, 3),
          };
          chatState.resolvedModels = resolved;
          try {
            sessionStorage.setItem(MODELS_CACHE_KEY, JSON.stringify(resolved));
          } catch (_) {}
        }
      } catch (_) {
        // Silently use fallback list
      }
    }

    const r = chatState.resolvedModels;
    if (!r) return chatState.mode === "flash" ? fallbackFlash : fallbackLite;
    return chatState.mode === "flash" ? r.flash : r.lite;
  }

  // --- Ultra-Compact Context Builder (Saves ~90% Input Tokens) ---
  function getCtx() {
    return window.__TW_PULSE_CTX__ || null;
  }

  function buildMarketCompactContext(data) {
    if (!data) return "（大盤資料尚未載入）";
    const ov = data.overview || {};
    const mkt = data.market || {};
    const taiex = mkt.taiex || {};
    const inst = mkt.institutional || {};
    const fut = mkt.futures || {};
    const opt = mkt.options || {};
    const mgn = mkt.margin || {};
    const br = mkt.breadth || {};
    const ptt = data.ptt || {};
    const l1 = data.alphaSeekerL1 || {};
    const gl = (data.globalIndicators?.items || [])
      .map((i) => `${i.symbol}:${i.price}(${i.changePct > 0 ? "+" : ""}${i.changePct}%${i.adrPremiumPct != null ? `,溢價${i.adrPremiumPct}%` : ""})`)
      .join(" ");

    const factors = (data.factors || [])
      .map((f) => `${f.name}:${Number(f.score).toFixed(0)}`)
      .join(", ");

    const bullTitles = (data.news?.bullishList || []).slice(0, 4).map((n) => n.title).join(" / ");
    const bearTitles = (data.news?.bearishList || []).slice(0, 4).map((n) => n.title).join(" / ");
    const pttTitles = (ptt.hotPosts || []).slice(0, 4).map((p) => `[${p.pushRaw}${p.isSarcasm ? "反串" : ""}]${p.title}`).join(" / ");

    return [
      `[TW PULSE 大盤快照 ${data.meta?.updatedAtDisplay || ""}]`,
      `綜合情緒:${ov.compositeScore}(${ov.label},風險扣分:${ov.riskPenalty || 0}) | 新聞:${ov.newsSentimentScore} 硬指標:${ov.hardMarketScore} PTT散戶:${ptt.score}`,
      `加權:${taiex.close}(${taiex.changePct > 0 ? "+" : ""}${taiex.changePct}%) | 因子[${factors}]`,
      `Alpha-Seeker L1:${l1.l1Status || "--"} 係數:${l1.envCoef || "--"} DCS:${l1.dcsPct || "--"}% G3(VIX):${l1.g3VixTriggered ? "觸發" : "通過"}(${l1.vixValue || "--"})`,
      `國際:${gl || "--"}`,
      `期權:外資台指期淨OI ${fut.txForeignNetOi ?? "--"}口 | 小台散戶多空比 ${fut.mtxRetailRatioPct ?? "--"}% | P/C OI比 ${opt.oiRatioPct ?? "--"}%`,
      `現貨法人(億):外資${inst.latestForeignBillion ?? "--"} 投信${inst.latestTrustBillion ?? "--"} 自營${inst.latestDealerBillion ?? "--"} 合計${inst.latestTotalBillion ?? "--"}(5日${inst.sum5dTotalBillion ?? "--"})`,
      `融資:${mgn.balanceBillion ?? "--"}億(日${mgn.changeBillion ?? "--"}/5日${mgn.change5dBillion ?? "--"}) | 漲跌家數:${br.advancing ?? "--"}漲/${br.declining ?? "--"}跌(漲停${br.limitUp ?? 0}/跌停${br.limitDown ?? 0})`,
      ov.summary ? `摘要:${ov.summary}` : "",
      bullTitles ? `主利多:${bullTitles}` : "",
      bearTitles ? `主利空:${bearTitles}` : "",
      pttTitles ? `PTT熱門:${pttTitles}` : "",
    ]
      .filter(Boolean)
      .join("\n");
  }

  function buildStockCompactContext(ctx) {
    const s = ctx?.stockData;
    const idx = ctx?.indexData;
    const lines = [];

    if (s) {
      const m = s.meta || {};
      const p = s.price || {};
      const inst = s.institutional || {};
      const mgn = s.margin || {};
      const rev = s.revenue || {};
      const ad = s.alphaDecision || {};
      const ee = ad.entryExit || {};
      const l1 = ad.l1 || {};
      const l2 = ad.l2 || {};
      const l3 = ad.l3 || {};

      const passed = (l3.fiveInOneItems || []).filter((x) => x.passed).map((x) => x.name).join("、") || "無";
      const failed = (l3.fiveInOneItems || []).filter((x) => !x.passed).map((x) => x.name).join("、") || "無";
      const trigGates = (ad.gates || []).filter((g) => g.triggered).map((g) => `${g.id}:${g.detail}`).join("; ") || "全通過";
      const bubbles = (l3.bubbleFlags || []).filter((b) => b.triggered).map((b) => b.name).join("、") || "無";
      const bullNews = (s.news?.bullishList || []).slice(0, 3).map((n) => n.title).join(" / ");
      const bearNews = (s.news?.bearishList || []).slice(0, 3).map((n) => n.title).join(" / ");

      lines.push(`[焦點個股 ${m.code} ${m.name}(${m.sector}/${m.market}) 更新:${m.updatedAtDisplay || ""}]`);
      lines.push(`價量:收${p.close}(${p.changePct > 0 ? "+" : ""}${p.changePct}%) 量比${p.volRatio}x RSI14:${p.rsi14} 20MA乖離:${p.biasMa20Pct}% | MA5:${p.ma5} MA10:${p.ma10} MA20:${p.ma20} MA60:${p.ma60} ATR14:${p.atr14}`);
      lines.push(`籌碼:法人今日${inst.latestTotalLots}張(外${inst.latestForeignLots}/投${inst.latestTrustLots}) 5日${inst.sum5dTotalLots}張 連買賣${inst.streakDays}日 | 融資5日${mgn.marginChange5dPct}% 券資比${mgn.shortMarginRatioPct}%`);
      lines.push(`營收:${rev.latestMonth || "--"} ${rev.latestRevenueBillion ?? "--"}億 YoY ${rev.latestYoyPct ?? "--"}%(3月均${rev.avg3mYoyPct ?? "--"}%)`);
      lines.push(`情緒評分:${s.overview?.compositeScore ?? "--"}(${s.overview?.label || "--"}) 新聞多空:${s.news?.weightedShare?.bullishPct ?? "--"}%/${s.news?.weightedShare?.bearishPct ?? "--"}%(${s.news?.totalCount || 0}則)`);
      lines.push(`Alpha-Seeker V37.4: 評級[${ad.finalRating}] 最高曝險Y=${ad.maxExposurePct}% (${ad.exposureFormula || ""}) DCS:${ad.dcsPct}%`);
      lines.push(`L1大盤:${l1.status}(${l1.envCoef},VIX:${l1.vixValue}) | L2長鞭:${l2.bullwhipPp ?? "--"}pp(${l2.l2Status},存貨YoY:${l2.inventoryYoyPct ?? "--"}%/營收YoY:${l2.quarterRevYoyPct ?? "--"}%)`);
      lines.push(`L3五合一:${l3.fiveInOneScore}/5 [通過:${passed} | 未過:${failed}] | S3過熱:${l3.bubbleCount}/5(${bubbles}) | GATE:${trigGates}`);
      lines.push(`進出場(§5): 進場:${ee.entryZoneText || "--"} | 停損:${ee.stopLoss}(${ee.stopLossPct}%) | T1:${ee.target1}(+${ee.target1Pct}%) | T2:${ee.target2}(+${ee.target2Pct}%) | 盈虧比:${ee.riskRewardRatio} EV:${ee.expectedValuePct}%`);
      lines.push(`持倉出場建議:${ee.holderAdvice || "--"} | 移動停利:${ee.trailingRule || "--"}`);
      if (bullNews) lines.push(`個股利多:${bullNews}`);
      if (bearNews) lines.push(`個股利空:${bearNews}`);
    }

    if (idx?.stocks?.length) {
      const digest = idx.stocks
        .map((x) => `${x.code}${x.name}:${x.close}(${x.changePct > 0 ? "+" : ""}${x.changePct}%) ${Number(x.compositeScore).toFixed(0)}分 Y:${x.maxExposurePct}% 5in1:${x.fiveInOneScore}/5`)
        .join(" | ");
      lines.push(`[追蹤清單共${idx.stocks.length}檔]: ${digest}`);
    }

    return lines.length ? lines.join("\n") : "（個股資料尚未載入）";
  }

  function buildSystemInstruction() {
    const ctx = getCtx();
    const isStock = ctx?.page === "stock";
    const snapshot = isStock ? buildStockCompactContext(ctx) : buildMarketCompactContext(ctx?.marketData);

    return [
      "你是 TW PULSE 台股儀表板的資深量化研究助理（精簡省額度模式）。",
      "規則：",
      "1. 一律使用繁體中文，條列重點、精簡直接（控制在 180~320 字內），不說空泛客套話。",
      "2. 只能引用下方「即時儀表板數據」中的真實數字（除非使用者開啟聯網搜尋）；嚴禁捏造未提供的價格、財報或新聞。",
      "3. 嚴格遵守 Alpha-Seeker V37.4 風控紀律（重視 GATE、停損、Y% 上限、不鼓勵凹單攤平）；文末免重複落落長免責聲明（介面已有提示）。",
      "",
      "=== 即時儀表板數據 ===",
      snapshot,
    ].join("\n");
  }

  // --- UI Injection & State Sync ---
  function getQuickPrompts() {
    const ctx = getCtx();
    if (ctx?.page === "stock") {
      const code = ctx?.stockData?.meta?.code || "";
      const name = ctx?.stockData?.meta?.name || "這檔個股";
      return [
        { label: `🎯 解讀 ${code || name} 進出場`, text: `請精簡解讀 ${code} ${name} 目前的 Alpha-Seeker 評級、為何給這個 Y% 上限，以及進場與出場要盯哪幾個價位？` },
        { label: "🏆 14 檔排行比較", text: "比較目前追蹤清單裡所有個股的評分、五合一與 Y% 曝險，挑出最值得關注的前 3 檔與需避開的風險股。" },
        { label: "🛡️ 空頭壓力測試", text: `站在反方空頭角度，列出 ${code} ${name} 目前最需要注意的 3 個風險點與破線應對紀律。` },
      ];
    }
    return [
      { label: "📋 30 秒盤後總結", text: "請用 3 個重點總結今天台股盤勢情緒、籌碼避險水位與操作節奏。" },
      { label: "⚡ 籌碼與輿情背離？", text: "分析目前外資期貨空單、選擇權 P/C、小台散戶多空比與新聞情緒之間有沒有背離訊號？" },
      { label: "🧭 L1 倉位與風控", text: "依據目前的 Alpha-Seeker L1 狀態與美股 VIX/費半，現在適合積極加碼還是保守控倉？" },
    ];
  }

  function updateContextBadgeAndChips() {
    const ctx = getCtx();
    const badge = $("gcContextBadge");
    if (badge) {
      if (ctx?.page === "stock") {
        const m = ctx?.stockData?.meta;
        const cnt = ctx?.indexData?.stocks?.length || 0;
        badge.textContent = m ? `🔍 已帶入：${m.code} ${m.name} + ${cnt} 檔總覽` : "🔍 個股診斷上下文載入中...";
      } else {
        const sc = ctx?.marketData?.overview?.compositeScore;
        badge.textContent = sc !== undefined ? `📊 已帶入：台股大盤（${Number(sc).toFixed(1)} 分）` : "📊 大盤情緒上下文載入中...";
      }
    }

    const chipsEl = $("gcQuickChips");
    if (chipsEl) {
      const prompts = getQuickPrompts();
      chipsEl.innerHTML = prompts
        .map((p, i) => `<button type="button" class="gc-chip" data-chip-idx="${i}">${escapeHtml(p.label)}</button>`)
        .join("");
      chipsEl.querySelectorAll("[data-chip-idx]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const idx = Number(btn.getAttribute("data-chip-idx"));
          if (prompts[idx]) sendMessage(prompts[idx].text);
        });
      });
    }
  }

  function updateUsagePill() {
    const el = $("gcUsagePill");
    if (!el) return;
    const u = getTodayUsage();
    el.textContent = `今日 ${u.calls} 次 · ${formatTok(u.tokens)} tok`;
  }

  function syncKeyPanelUI() {
    const hasKey = Boolean(getApiKey());
    const keyBox = $("gcKeyPanel");
    const composer = $("gcComposer");
    const clearBtn = $("gcClearKeyBtn");
    const keyToggle = $("gcKeyToggleBtn");
    if (!keyBox) return;

    const shouldShow = !hasKey || chatState.showKeyPanel;
    keyBox.classList.toggle("hidden", !shouldShow);
    if (composer) composer.classList.toggle("is-disabled", !hasKey);
    if (clearBtn) clearBtn.classList.toggle("hidden", !hasKey);
    if (keyToggle) {
      keyToggle.classList.toggle("is-configured", hasKey);
      keyToggle.title = hasKey ? "管理或更換 Gemini API Key（已設定）" : "尚未設定 Gemini API Key";
    }
  }

  function buildExternalGeminiPrompt(customQ = "") {
    const ctx = getCtx();
    const ctxText = ctx?.page === "stock" ? buildStockCompactContext(ctx) : buildMarketCompactContext(ctx?.marketData);
    const q = (customQ || "").trim() || (ctx?.page === "stock"
      ? "請根據以上個股數據，用白話幫我總結多空關鍵、為什麼建議部位 Y% 是這個數字，以及進出場要注意什麼風險？"
      : "請根據以上台股大盤數據，用白話幫我總結今日多空分歧、籌碼風險與近期操作節奏建議？");
    return `${ctxText}\n\n【我的問題】\n${q}\n\n（請以繁體中文簡潔回答）`;
  }

  async function launchFreeExternalGemini(customQ = "") {
    const prompt = buildExternalGeminiPrompt(customQ);
    let copied = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(prompt);
        copied = true;
      }
    } catch (_) {}
    if (!copied) {
      try {
        const ta = document.createElement("textarea");
        ta.value = prompt;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        copied = document.execCommand("copy");
        document.body.removeChild(ta);
      } catch (_) {}
    }
    chatState.messages.push({
      role: "model",
      text: copied
        ? "✅ 已自動複製目前儀表板的精簡數據與問題！正在開啟免費 Gemini 網頁，進去後直接「貼上」即可零門檻發問（完全免 API Key）。"
        : "🌐 正在開啟 Gemini 網頁，請於頁內貼上您想詢問的個股或大盤問題。",
    });
    renderMessages();
    window.open("https://gemini.google.com/app", "_blank", "noopener,noreferrer");
  }

  function renderMessages() {
    const list = $("gcMessages");
    if (!list) return;

    if (!chatState.messages.length) {
      list.innerHTML = `
        <div class="gc-welcome">
          <div class="gc-welcome-title">🌿 兩種方式都能問 AI（免金鑰也能用！）</div>
          <p><strong>方式 1（免金鑰・零門檻）：</strong>點下方按鈕直接複製本頁核心數據並開啟免費 Gemini 網頁貼上發問。</p>
          <button type="button" id="gcWelcomeExtBtn" class="gc-ext-btn">🌐 免金鑰帶題開 Gemini（自動帶入本頁數據）</button>
          <p style="margin-top:8px;"><strong>方式 2（站內對話）：</strong>設定免費 Google AI Studio Key，直接在抽屜內一鍵發問（自動壓縮上下文省 90% 額度）。</p>
          <p class="gc-welcome-note">※ 僅供量化研究輔助，非投資建議。</p>
        </div>
      `;
      const extBtn = $("gcWelcomeExtBtn");
      if (extBtn) extBtn.addEventListener("click", () => launchFreeExternalGemini($("gcInput")?.value || ""));
      return;
    }

    list.innerHTML = chatState.messages
      .map((m) => {
        if (m.role === "user") {
          return `<div class="gc-msg is-user"><div class="gc-bubble">${escapeHtml(m.text)}</div></div>`;
        }
        const sourcesHtml = m.sources?.length
          ? `<div class="gc-sources">${m.sources
              .map((s) => `<a href="${escapeHtml(s.uri)}" target="_blank" rel="noopener noreferrer">🔗 ${escapeHtml(s.title || "來源")}</a>`)
              .join("")}</div>`
          : "";
        const metaHtml = m.meta ? `<div class="gc-meta mono">${escapeHtml(m.meta)}</div>` : "";
        return `
          <div class="gc-msg is-model ${m.isError ? "is-error" : ""}">
            <div class="gc-bubble">
              ${m.isError ? `<p class="gc-p">${escapeHtml(m.text)}</p>` : renderMarkdownLite(m.text)}
              ${sourcesHtml}
            </div>
            ${metaHtml}
          </div>
        `;
      })
      .join("");

    if (chatState.isSending) {
      list.insertAdjacentHTML(
        "beforeend",
        `<div class="gc-msg is-model"><div class="gc-bubble gc-typing"><span></span><span></span><span></span></div></div>`
      );
    }

    list.scrollTop = list.scrollHeight;
  }

  // --- Gemini REST API Call with Fallback & Quota Optimization ---
  async function callGeminiWithFallback(apiKey, contents, systemText) {
    const candidates = await resolveCandidateModels(apiKey);
    const maxOutputTokens = chatState.mode === "flash" ? 1000 : 750;
    const payload = {
      systemInstruction: { parts: [{ text: systemText }] },
      contents,
      generationConfig: {
        temperature: 0.35,
        maxOutputTokens,
      },
    };
    if (chatState.useSearch) {
      payload.tools = [{ google_search: {} }];
    }

    let lastErr = null;
    for (const model of candidates) {
      const url = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent?key=${encodeURIComponent(apiKey)}`;
      try {
        const res = await fetch(url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });

        if (res.status === 400 || res.status === 401 || res.status === 403) {
          const errJson = await res.json().catch(() => ({}));
          const msg = errJson?.error?.message || `HTTP ${res.status}`;
          if (/api key|permission|unauthenticated/i.test(msg) || res.status === 401 || res.status === 403) {
            throw new Error(`API Key 驗證失敗（${msg}），請點右上角 🔑 重新檢查或更換 Key。`);
          }
          lastErr = new Error(`${model}: ${msg}`);
          continue;
        }

        if (res.status === 429 || res.status === 503 || res.status === 500) {
          const errJson = await res.json().catch(() => ({}));
          lastErr = new Error(
            res.status === 429
              ? `免費額度達上限（429），已嘗試自動切換備援模型（${errJson?.error?.message?.slice(0, 80) || "請稍候再試"}）`
              : `模型尖峰忙碌（HTTP ${res.status}）`
          );
          continue; // Try next fallback model
        }

        if (!res.ok) {
          const txt = await res.text().catch(() => "");
          lastErr = new Error(`HTTP ${res.status}: ${txt.slice(0, 100)}`);
          continue;
        }

        const data = await res.json();
        const cand = data.candidates?.[0];
        const parts = cand?.content?.parts || [];
        const text = parts.map((p) => p.text || "").join("").trim();
        if (!text) {
          lastErr = new Error("模型未回傳文字內容，請換個問法再試。");
          continue;
        }

        const usage = data.usageMetadata || {};
        const inTok = usage.promptTokenCount || 0;
        const outTok = usage.candidatesTokenCount || 0;
        const totalTok = usage.totalTokenCount || inTok + outTok;

        const chunks = cand?.groundingMetadata?.groundingChunks || [];
        const sources = chunks
          .map((c) => c.web)
          .filter((w) => w && w.uri)
          .slice(0, 4);

        return { model, text, inTok, outTok, totalTok, sources };
      } catch (err) {
        if (/API Key 驗證失敗/.test(err.message)) throw err;
        lastErr = err;
      }
    }
    throw lastErr || new Error("目前無法連線至 Gemini API，請稍後再試。");
  }

  async function sendMessage(rawText) {
    const text = (rawText || "").trim();
    if (!text || chatState.isSending) return;

    const apiKey = getApiKey();
    if (!apiKey) {
      chatState.showKeyPanel = true;
      syncKeyPanelUI();
      $("gcKeyInput")?.focus();
      return;
    }

    chatState.messages.push({ role: "user", text });
    chatState.isSending = true;
    const inputEl = $("gcInput");
    if (inputEl) {
      inputEl.value = "";
      inputEl.style.height = "auto";
    }
    $("gcSendBtn").disabled = true;
    renderMessages();

    // Sliding window: only send last MAX_HISTORY_MSGS non-error messages
    const historyWindow = chatState.messages
      .filter((m) => !m.isError)
      .slice(-MAX_HISTORY_MSGS - 1);

    const contents = historyWindow.map((m) => ({
      role: m.role === "user" ? "user" : "model",
      parts: [{ text: m.text }],
    }));

    try {
      const systemText = buildSystemInstruction();
      const result = await callGeminiWithFallback(apiKey, contents, systemText);
      recordUsage(result.totalTok);
      const searchTag = chatState.useSearch ? " · 🌐聯網" : "";
      chatState.messages.push({
        role: "model",
        text: result.text,
        sources: result.sources,
        meta: `${result.model}${searchTag} · ${result.inTok}+${result.outTok} tok`,
      });
    } catch (err) {
      chatState.messages.push({
        role: "model",
        text: `⚠️ ${err.message}`,
        isError: true,
      });
    } finally {
      chatState.isSending = false;
      $("gcSendBtn").disabled = false;
      renderMessages();
    }
  }

  function toggleDrawer(open) {
    chatState.isOpen = open;
    const drawer = $("geminiDrawer");
    const backdrop = $("geminiDrawerBackdrop");
    const fab = $("geminiFab");
    if (!drawer) return;
    drawer.classList.toggle("hidden", !open);
    backdrop.classList.toggle("hidden", !open);
    fab.classList.toggle("is-open", open);
    if (open) {
      updateContextBadgeAndChips();
      updateUsagePill();
      syncKeyPanelUI();
      renderMessages();
      if (getApiKey()) {
        setTimeout(() => $("gcInput")?.focus(), 80);
      }
    }
  }

  function mountWidget() {
    if ($("geminiFab")) return;

    const html = `
      <button id="geminiFab" class="gc-fab" type="button" aria-label="開啟 Gemini 省額度 AI 對話窗" title="Gemini AI 儀表板助理（省額度模式）">
        <span class="gc-fab-ico">✨</span>
        <span class="gc-fab-label">AI 問答</span>
      </button>

      <div id="geminiDrawerBackdrop" class="gc-backdrop hidden"></div>
      <aside id="geminiDrawer" class="gc-drawer hidden" role="dialog" aria-modal="true" aria-label="Gemini AI 對話助理">
        <div class="gc-header">
          <div class="gc-head-left">
            <span class="gc-title">✨ Gemini 助理</span>
            <span id="gcUsagePill" class="gc-usage-pill mono">今日 0 次 · 0 tok</span>
          </div>
          <div class="gc-head-actions">
            <button id="gcKeyToggleBtn" type="button" class="gc-icon-btn" title="設定 Gemini API Key">🔑</button>
            <button id="gcClearChatBtn" type="button" class="gc-icon-btn" title="清空對話紀錄（重置上下文省 token）">🗑️</button>
            <button id="gcCloseBtn" type="button" class="gc-icon-btn" aria-label="關閉對話窗">✕</button>
          </div>
        </div>

        <div class="gc-subbar">
          <div id="gcContextBadge" class="gc-ctx-badge">📊 載入上下文中...</div>
          <div class="gc-controls">
            <select id="gcModeSelect" class="gc-mode-select" title="選擇省額度輕量模型或深度分析模型">
              <option value="lite" selected>🌿 省額度 Lite</option>
              <option value="flash">⚡ 深度 Flash</option>
            </select>
            <label class="gc-search-toggle" title="預設關閉以節省免費額度；遇盤中突發新聞可手動開啟">
              <input id="gcSearchCheck" type="checkbox" />
              <span>🌐 聯網</span>
            </label>
          </div>
        </div>

        <div id="gcKeyPanel" class="gc-key-panel hidden">
          <div class="gc-key-title">🔑 設定個人 Gemini API Key（僅存於本機瀏覽器）</div>
          <p class="gc-key-desc">
            採前端直連模式，Key 不會上傳任何伺服器。前往
            <a href="https://aistudio.google.com/apikey" target="_blank" rel="noopener noreferrer">Google AI Studio ↗</a>
            免費取得。
            <strong>💡 省額度秘訣：</strong>可在 AI Studio 另開一個免費專案建專屬 Key，與每日自動排程分開計算額度！
          </p>
          <div class="gc-key-row">
            <input id="gcKeyInput" type="password" placeholder="貼上 AIzaSy..." autocomplete="off" />
            <button id="gcSaveKeyBtn" type="button" class="btn-primary gc-save-btn">儲存</button>
          </div>
          <div class="gc-key-foot">
            <button id="gcClearKeyBtn" type="button" class="btn-danger-ghost hidden">清除已存 Key</button>
          </div>
        </div>

        <div id="gcMessages" class="gc-messages"></div>

        <div id="gcQuickChips" class="gc-chips"></div>

        <form id="gcComposer" class="gc-composer">
          <textarea id="gcInput" rows="1" placeholder="輸入問題（例：台積電籌碼）" maxlength="600"></textarea>
          <button id="gcSendBtn" type="submit" class="gc-send-btn" aria-label="送出">➤</button>
        </form>
      </aside>
    `;

    document.body.insertAdjacentHTML("beforeend", html);

    $("geminiFab").addEventListener("click", () => toggleDrawer(!chatState.isOpen));
    document.querySelectorAll(".js-open-ai").forEach((btn) => {
      btn.addEventListener("click", () => toggleDrawer(!chatState.isOpen));
    });
    $("gcCloseBtn").addEventListener("click", () => toggleDrawer(false));
    $("geminiDrawerBackdrop").addEventListener("click", () => toggleDrawer(false));

    $("gcKeyToggleBtn").addEventListener("click", () => {
      chatState.showKeyPanel = !chatState.showKeyPanel;
      syncKeyPanelUI();
      if (chatState.showKeyPanel) $("gcKeyInput")?.focus();
    });

    $("gcSaveKeyBtn").addEventListener("click", () => {
      const val = $("gcKeyInput").value.trim();
      if (!val) {
        $("gcKeyInput").focus();
        return;
      }
      setApiKey(val);
      $("gcKeyInput").value = "";
      chatState.showKeyPanel = false;
      syncKeyPanelUI();
      $("gcInput")?.focus();
    });

    $("gcClearKeyBtn").addEventListener("click", () => {
      setApiKey("");
      chatState.showKeyPanel = true;
      syncKeyPanelUI();
    });

    $("gcClearChatBtn").addEventListener("click", () => {
      chatState.messages = [];
      renderMessages();
    });

    $("gcModeSelect").addEventListener("change", (e) => {
      chatState.mode = e.target.value === "flash" ? "flash" : "lite";
    });

    $("gcSearchCheck").addEventListener("change", (e) => {
      chatState.useSearch = Boolean(e.target.checked);
    });

    const inputEl = $("gcInput");
    inputEl.addEventListener("input", () => {
      inputEl.style.height = "auto";
      inputEl.style.height = `${Math.min(110, inputEl.scrollHeight)}px`;
    });

    inputEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        sendMessage(inputEl.value);
      }
    });

    $("gcComposer").addEventListener("submit", (e) => {
      e.preventDefault();
      sendMessage(inputEl.value);
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && chatState.isOpen) toggleDrawer(false);
    });

    window.addEventListener("twpulse:context-updated", () => {
      updateContextBadgeAndChips();
    });

    updateContextBadgeAndChips();
    updateUsagePill();
    syncKeyPanelUI();
    renderMessages();
  }

  document.addEventListener("DOMContentLoaded", mountWidget);
})();
