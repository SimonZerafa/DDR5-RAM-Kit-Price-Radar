/**
 * UK DDR5 RAM Kit Price Radar — Frontend Controller
 *
 * State invariants & browser workarounds:
 * - `state.selectedSpeeds`: Set of MT/s integers; empty Set (`size === 0`) means all speeds active.
 * - `state.cooldownUntilMs`: Monotonic wall deadline (`Date.now() + rem * 1000`) shared by the
 *   Rescan button, `#scanMeta` status text, and optional SSE cooldown progress drawer.
 * - `STORAGE_KEY`: Local browser persistence (`localStorage`) for tabs, filters, colours, and speeds.
 * - `isExpoUllItem`: Inspects legacy title/MPN patterns as well as `profile` so cached snapshots
 *   from earlier versions still surface EXPO 1.2 / ULL badges cleanly.
 * - `buildMpnGoogleSearchUrl`: Generates `"MPN" OR (<Brand> DDR5 ...)` fallback search links when
 *   `item.mfg_url` is absent, keeping verified manufacturer links visually distinct from searches.
 * - Copy-to-clipboard uses an off-screen textarea + `document.execCommand("copy")` workaround when
 *   `navigator.clipboard` is restricted over plain `http://127.0.0.1` contexts.
 */
(() => {
  const DEFAULT_SPEED_CATALOG = [
    4800, 5200, 5600, 6000, 6200, 6400, 6600, 6800, 7000, 7200, 7400,
    7600, 7800, 8000, 8200, 8400, 8600, 8800, 9000, 9200, 9600,
  ];

  const KIT_ORDER = ["1x16GB", "1x24GB", "1x32GB", "2x8GB", "2x16GB", "2x24GB", "2x32GB", "2x64GB"];
  const VALID_KITS = new Set(KIT_ORDER);
  const KIT_PRESETS = {
    all: KIT_ORDER,
    single: ["1x16GB", "1x24GB", "1x32GB"],
    dual: ["2x8GB", "2x16GB", "2x24GB", "2x32GB", "2x64GB"],
    "16gb": ["1x16GB", "2x8GB"],
    "32gb": ["1x32GB", "2x16GB"],
    "64gb": ["2x32GB"],
  };
  const KIT_PCPP_Z = {
    "1x16GB": "16384001",
    "1x24GB": "24576001",
    "1x32GB": "32768001",
    "2x8GB": "16384002",
    "2x16GB": "32768002",
    "2x24GB": "49152002",
    "2x32GB": "65536002",
    "2x64GB": "131072002",
  };

  const state = {
    listings: [],
    ambiguousListings: [],
    sources: [],
    kitBaselines: {},
    activeKits: new Set(["2x16GB"]),
    selectedSpeeds: new Set(),
    view: "table",
    ambiguousExpanded: false,
    scanning: false,
    activeEventSource: null,
    sodimmSwitchSeq: 0,
    cooldownTimerId: null,
    cooldownUntilMs: 0,
    cooldownTotalS: 45,
    progressCooldownActive: false,
    metaContext: null,
  };

  const els = {
    localClock: document.getElementById("localClock"),
    unixClock: document.getElementById("unixClock"),
    localClockLink: document.getElementById("localClockLink"),
    unixClockLink: document.getElementById("unixClockLink"),
    scanMeta: document.getElementById("scanMeta"),
    ebayQuotaPill: document.getElementById("ebayQuotaPill"),
    themeSwitch: document.getElementById("themeSwitch"),
    rescanBtn: document.getElementById("rescanBtn"),
    rescanLabel: document.getElementById("rescanLabel"),
    scanDot: document.getElementById("scanDot"),
    scanProgressPanel: document.getElementById("scanProgressPanel"),
    progressTitle: document.getElementById("progressTitle"),
    progressCounter: document.getElementById("progressCounter"),
    progressBarFill: document.getElementById("progressBarFill"),
    sourcePills: document.getElementById("sourcePills"),
    kitSummary: document.getElementById("kitSummary"),
    kpiLowestLabel: document.getElementById("kpiLowestLabel"),
    kpiLowestPrice: document.getElementById("kpiLowestPrice"),
    kpiLowestSub: document.getElementById("kpiLowestSub"),
    kpiLowestJedec: document.getElementById("kpiLowestJedec"),
    kpiLowestJedecSub: document.getElementById("kpiLowestJedecSub"),
    kpiLowestMainstream: document.getElementById("kpiLowestMainstream"),
    kpiLowestMainstreamSub: document.getElementById("kpiLowestMainstreamSub"),
    kpiLowestExtreme: document.getElementById("kpiLowestExtreme"),
    kpiLowestExtremeSub: document.getElementById("kpiLowestExtremeSub"),
    kpiSalesCount: document.getElementById("kpiSalesCount"),
    kpiSalesSub: document.getElementById("kpiSalesSub"),
    speedChips: document.getElementById("speedChips"),
    speedSummary: document.getElementById("speedSummary"),
    pcppManualLink: document.getElementById("pcppManualLink"),
    tableKitHeader: document.getElementById("tableKitHeader"),
    salesSpotlight: document.getElementById("salesSpotlight"),
    salesCarousel: document.getElementById("salesCarousel"),
    toggleSalesOnlyBtn: document.getElementById("toggleSalesOnlyBtn"),
    searchInput: document.getElementById("searchInput"),
    clFilter: document.getElementById("clFilter"),
    retailerFilter: document.getElementById("retailerFilter"),
    profileFilter: document.getElementById("profileFilter"),
    colorFilter: document.getElementById("colorFilter"),
    conditionFilter: document.getElementById("conditionFilter"),
    sortSelect: document.getElementById("sortSelect"),
    maxPriceInput: document.getElementById("maxPriceInput"),
    maxHeightInput: document.getElementById("maxHeightInput"),
    maxItemsInput: document.getElementById("maxItemsInput"),
    ebayCacheMinInput: document.getElementById("ebayCacheMinInput"),
    showInStock: document.getElementById("showInStock"),
    showPreorder: document.getElementById("showPreorder"),
    showOutOfStock: document.getElementById("showOutOfStock"),
    stockCountIn: document.getElementById("stockCountIn"),
    stockCountPre: document.getElementById("stockCountPre"),
    stockCountOut: document.getElementById("stockCountOut"),
    salesOnly: document.getElementById("salesOnly"),
    rgbOnly: document.getElementById("rgbOnly"),
    nonRgbOnly: document.getElementById("nonRgbOnly"),
    includeSodimm: document.getElementById("includeSodimm"),
    hideProblematic: document.getElementById("hideProblematic"),
    baselineBanner: document.getElementById("baselineBanner"),
    tabAllListings: document.getElementById("tabAllListings"),
    tabCompareMpn: document.getElementById("tabCompareMpn"),
    filteredCount: document.getElementById("filteredCount"),
    listingsView: document.getElementById("listingsView"),
    listingsBody: document.getElementById("listingsBody"),
    compareView: document.getElementById("compareView"),
    sourcesSummary: document.getElementById("sourcesSummary"),
    sourcesGrid: document.getElementById("sourcesGrid"),
    ambiguousSection: document.getElementById("ambiguousSection"),
    ambiguousBody: document.getElementById("ambiguousBody"),
    toggleAmbiguousBtn: document.getElementById("toggleAmbiguousBtn"),
    ambiguousCountBadge: document.getElementById("ambiguousCountBadge"),
    ambiguousStatusFilter: document.getElementById("ambiguousStatusFilter"),
    ambiguousVendorFilter: document.getElementById("ambiguousVendorFilter"),
    ambiguousGrid: document.getElementById("ambiguousGrid"),
    exportCsvBtn: document.getElementById("exportCsvBtn"),
    exportMdBtn: document.getElementById("exportMdBtn"),
  };

  // ---------------------------------------------------------------------------
  // Formatting, profile detection, and kit filtering
  // ---------------------------------------------------------------------------
  /** Escape plain text before injecting into HTML template strings. */
  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtGbp(val) {
    if (val == null || Number.isNaN(Number(val))) return "—";
    return `£${Number(val).toFixed(2)}`;
  }

  function getVisibleBaseListings() {
    if (els.includeSodimm && !els.includeSodimm.checked) {
      return state.listings.filter((item) => item.form_factor !== "SODIMM");
    }
    return state.listings;
  }

  function getSelectedKits() {
    const ordered = KIT_ORDER.filter((k) => state.activeKits.has(k));
    return ordered.length ? ordered : ["2x16GB"];
  }

  function getKitQueryValue() {
    const selected = getSelectedKits();
    if (selected.length === KIT_ORDER.length) return "all";
    return selected.join(",");
  }

  function formatSelectedKitsLabel() {
    const selected = getSelectedKits();
    if (selected.length === KIT_ORDER.length) return "All 8 Kits";
    if (selected.length === KIT_PRESETS.single.length && KIT_PRESETS.single.every((k) => state.activeKits.has(k))) {
      return "All Single Modules (1×)";
    }
    if (selected.length === KIT_PRESETS.dual.length && KIT_PRESETS.dual.every((k) => state.activeKits.has(k))) {
      return "All Dual Kits (2×)";
    }
    return selected.map((k) => k.replace("x", "×")).join(" + ");
  }

  function renderKitBadge(item) {
    if (getSelectedKits().length <= 1) return "";
    const cfg = (item.kit_config || "2x16GB").replace("x", "×");
    return `<span class="badge badge-kit">${esc(cfg)}</span>`;
  }

  function syncKitTabsUi() {
    const selected = getSelectedKits();
    document.querySelectorAll(".kit-tab").forEach((t) => {
      const on = state.activeKits.has(t.dataset.kit);
      t.classList.toggle("active", on);
      t.setAttribute("aria-pressed", on ? "true" : "false");
    });
    document.querySelectorAll(".kit-preset-btn").forEach((btn) => {
      const preset = KIT_PRESETS[btn.dataset.kitPreset];
      const on = Boolean(preset) && selected.length === preset.length && preset.every((k) => state.activeKits.has(k));
      btn.classList.toggle("active", on);
    });
    if (els.kitSummary) {
      const label = formatSelectedKitsLabel();
      els.kitSummary.textContent = selected.length === 1
        ? `${label} selected — click tabs to toggle multiple`
        : `${selected.length} kit types selected (${label})`;
    }
  }

  function getKitListings() {
    return getVisibleBaseListings().filter((item) => state.activeKits.has(item.kit_config || "2x16GB"));
  }

  function updateKitTabCounts() {
    const base = getVisibleBaseListings();
    for (const kit of ["1x16GB", "1x24GB", "1x32GB", "2x8GB", "2x16GB", "2x24GB", "2x32GB", "2x64GB"]) {
      const el = document.getElementById(`kitCount-${kit}`);
      if (el) {
        const cnt = base.filter((x) => (x.kit_config || "2x16GB") === kit).length;
        el.textContent = String(cnt);
      }
    }
  }

  function updateStockCounts() {
    let inCnt = 0;
    let preCnt = 0;
    let outCnt = 0;
    for (const item of getKitListings()) {
      const st = item.stock_status || "in_stock";
      if (st === "in_stock") inCnt += 1;
      else if (st === "preorder") preCnt += 1;
      else outCnt += 1;
    }
    if (els.stockCountIn) els.stockCountIn.textContent = String(inCnt);
    if (els.stockCountPre) els.stockCountPre.textContent = String(preCnt);
    if (els.stockCountOut) els.stockCountOut.textContent = String(outCnt);
  }

  function populateRetailerDropdown() {
    const current = state.savedRetailer || els.retailerFilter.value;
    state.savedRetailer = null;
    const retailers = Array.from(new Set(getKitListings().map((x) => x.retailer))).sort();
    els.retailerFilter.innerHTML = `<option value="all">All UK Sources (${retailers.length})</option>`;
    for (const r of retailers) {
      const opt = document.createElement("option");
      opt.value = r;
      opt.textContent = r;
      els.retailerFilter.appendChild(opt);
    }
    if (retailers.includes(current)) {
      els.retailerFilter.value = current;
    }
  }

  function populateColorDropdown() {
    if (!els.colorFilter) return;
    const current = state.savedColor || els.colorFilter.value || "all";
    state.savedColor = null;
    const counts = new Map();
    let unknownCount = 0;
    for (const item of getKitListings()) {
      if (item.color) {
        counts.set(item.color, (counts.get(item.color) || 0) + 1);
      } else {
        unknownCount += 1;
      }
    }
    const colors = Array.from(counts.keys()).sort((a, b) => (counts.get(b) - counts.get(a)) || a.localeCompare(b));
    els.colorFilter.innerHTML = `<option value="all">All Colours</option>`;
    for (const c of colors) {
      const opt = document.createElement("option");
      opt.value = c;
      opt.textContent = `${c} (${counts.get(c)})`;
      els.colorFilter.appendChild(opt);
    }
    if (unknownCount > 0) {
      const opt = document.createElement("option");
      opt.value = "__unknown";
      opt.textContent = `Unspecified (${unknownCount})`;
      els.colorFilter.appendChild(opt);
    }
    if (colors.includes(current) || (current === "__unknown" && unknownCount > 0)) {
      els.colorFilter.value = current;
    } else {
      els.colorFilter.value = "all";
    }
  }

  /** Detect EXPO 1.2 / Ultra-Low Latency kits across both fresh scans and older saved snapshots. */
  function isExpoUllItem(item) {
    const prof = String(item.profile || "").toLowerCase();
    if (prof.includes("1.2") || prof.includes("ull")) return true;
    const text = `${item.title || ""} ${item.mpn || ""}`.toLowerCase();
    if (/\bexpo\s*v?1\.2\b/.test(text)) return true;
    return text.includes("expo") && (
      /\bull\b/.test(text) ||
      text.includes("ultra low latency") ||
      text.includes("ultra-low latency") ||
      text.includes("xot1") ||
      text.includes("tz5nx")
    );
  }

  function getProfileBadgeMeta(item) {
    const isUll = isExpoUllItem(item);
    const prof = String(item.profile || "XMP / EXPO");
    if (!isUll) {
      return { label: prof, isUll: false };
    }
    if (prof.toLowerCase().includes("1.2") || prof.toLowerCase().includes("ull")) {
      return { label: prof, isUll: true };
    }
    const label = prof.toLowerCase().includes("xmp") ? "EXPO 1.2 / ULL + XMP" : "EXPO 1.2 / ULL";
    return { label, isUll: true };
  }

  function getNumericLimit(el, isInt) {
    const raw = (el.value || "").trim();
    if (!raw) return null;
    const val = isInt ? parseInt(raw, 10) : parseFloat(raw);
    if (!Number.isFinite(val) || val <= 0) return null;
    return val;
  }

  /** Apply all active UI filters, sorting, and optional item count limits to the active kit tab. */
  function getFilteredListings() {
    const q = els.searchInput.value.trim().toLowerCase();
    const clMode = els.clFilter.value;
    const retailer = els.retailerFilter.value;
    const profile = els.profileFilter.value;
    const colorVal = els.colorFilter ? els.colorFilter.value : "all";
    const condition = els.conditionFilter.value;
    const showInStock = els.showInStock ? els.showInStock.checked : true;
    const showPreorder = els.showPreorder ? els.showPreorder.checked : false;
    const showOutOfStock = els.showOutOfStock ? els.showOutOfStock.checked : false;
    const salesOnly = els.salesOnly.checked;
    const rgbOnly = els.rgbOnly.checked;
    const nonRgbOnly = els.nonRgbOnly.checked;
    const hideProblematic = els.hideProblematic.checked;
    const maxPrice = getNumericLimit(els.maxPriceInput, false);
    const maxHeight = getNumericLimit(els.maxHeightInput, false);
    const sortBy = els.sortSelect.value;

    let items = getKitListings().filter((item) => {
      if (state.selectedSpeeds.size > 0 && !state.selectedSpeeds.has(Number(item.speed_mt))) return false;
      if (retailer !== "all" && item.retailer !== retailer) return false;
      const st = item.stock_status || "in_stock";
      if (st === "in_stock" && !showInStock) return false;
      if (st === "preorder" && !showPreorder) return false;
      if (st === "out_of_stock" && !showOutOfStock) return false;
      if (st !== "in_stock" && st !== "preorder" && st !== "out_of_stock" && !showOutOfStock) return false;
      if (salesOnly && !item.is_short_term_sale) return false;
      if (rgbOnly && !item.rgb) return false;
      if (nonRgbOnly && item.rgb) return false;
      if (hideProblematic && item.is_problematic) return false;
      if (maxPrice !== null && item.price_gbp > maxPrice) return false;
      // Option B: exclude kits known to exceed maxHeight, keep unmeasured kits visible with warning badge
      if (maxHeight !== null && item.height_mm != null && Number(item.height_mm) > maxHeight) return false;

      if (profile === "expo" && !item.profile.toLowerCase().includes("expo") && !isExpoUllItem(item)) return false;
      if (profile === "expo_ull" && !isExpoUllItem(item)) return false;
      if (profile === "xmp" && !item.profile.toLowerCase().includes("xmp")) return false;

      if (colorVal === "__unknown" && item.color) return false;
      if (colorVal !== "all" && colorVal !== "__unknown" && String(item.color || "").toLowerCase() !== colorVal.toLowerCase()) return false;

      if (condition === "new" && (item.condition || "New") !== "New") return false;
      if (condition === "used" && (item.condition || "New") === "New") return false;

      if (clMode !== "all") {
        const cl = item.cas_latency;
        if (clMode === "tight" && (!cl || cl > 30)) return false;
        if (clMode === "28" && cl !== 28) return false;
        if (clMode === "30" && cl !== 30) return false;
        if (clMode === "32" && cl !== 32) return false;
        if (clMode === "36" && cl !== 36) return false;
        if (clMode === "38-40" && (!cl || cl < 38 || cl > 40)) return false;
        if (clMode === "42-44" && (!cl || cl < 42 || cl > 44)) return false;
        if (clMode === "46+" && (!cl || cl < 46)) return false;
      }

      if (q) {
        const hay = `${item.title} ${item.brand} ${item.mpn || ""} ${item.color || ""} ${item.form_factor || ""} ${item.retailer} ${item.timings || ""} ${item.speed_mt}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }

      return true;
    });

    items.sort((a, b) => {
      if (sortBy === "price_per_gb_asc") {
        const pa = a.price_gbp / Math.max(1, Number(a.capacity_gb) || 32);
        const pb = b.price_gbp / Math.max(1, Number(b.capacity_gb) || 32);
        return pa - pb || a.price_gbp - b.price_gbp;
      }
      if (sortBy === "latency_asc") {
        const la = a.latency_ns ?? 999;
        const lb = b.latency_ns ?? 999;
        return la - lb || a.price_gbp - b.price_gbp;
      }
      if (sortBy === "cas_asc") {
        const ca = a.cas_latency ?? 999;
        const cb = b.cas_latency ?? 999;
        return ca - cb || a.price_gbp - b.price_gbp;
      }
      if (sortBy === "discount_desc") {
        const da = a.discount_pct ?? (a.is_short_term_sale ? 1 : 0);
        const db = b.discount_pct ?? (b.is_short_term_sale ? 1 : 0);
        return db - da || a.price_gbp - b.price_gbp;
      }
      return a.price_gbp - b.price_gbp || (a.cas_latency ?? 99) - (b.cas_latency ?? 99);
    });

    const totalMatched = items.length;
    const maxItems = getNumericLimit(els.maxItemsInput, true);
    const limited = maxItems !== null ? items.slice(0, maxItems) : items;
    return { items: limited, totalMatched };
  }

  // ---------------------------------------------------------------------------
  // Primary KPI, Sales Spotlight, Main Table, and MPN Comparison Renderers
  // ---------------------------------------------------------------------------
  /** Update the 5 summary KPI cards for the current filtered kit pool. */
  function renderKpis(filtered) {
    const selected = getSelectedKits();
    const kitLabel = formatSelectedKitsLabel();
    const isSingle = selected.length === 1 && selected[0].startsWith("1x");
    els.kpiLowestLabel.textContent = `Lowest UK Price (${kitLabel})`;
    els.tableKitHeader.textContent = selected.length === 1
      ? `DDR5 ${kitLabel} ${isSingle ? "Single Module" : "Kit"}`
      : `DDR5 Kits (${kitLabel})`;

    const purchasable = filtered.filter((x) => x.stock_status !== "out_of_stock");
    const pool = purchasable.length ? purchasable : filtered;
    const lowest = pool[0];
    if (lowest) {
      els.kpiLowestPrice.textContent = fmtGbp(lowest.price_gbp);
      els.kpiLowestSub.textContent = `${lowest.retailer} • ${lowest.speed_mt} MT/s ${lowest.cas_latency ? "CL" + lowest.cas_latency : ""} • ${lowest.brand}`;
    } else {
      els.kpiLowestPrice.textContent = "—";
      els.kpiLowestSub.textContent = "No matching kits";
    }

    const bestJedec = pool.find((x) => x.speed_mt >= 4000 && x.speed_mt <= 5600);
    if (bestJedec) {
      els.kpiLowestJedec.textContent = fmtGbp(bestJedec.price_gbp);
      els.kpiLowestJedecSub.textContent = `${bestJedec.retailer} • ${bestJedec.speed_mt} MT/s ${bestJedec.timings || ""}`;
    } else {
      els.kpiLowestJedec.textContent = "—";
      els.kpiLowestJedecSub.textContent = "No 4800–5600 MT/s kits in filter";
    }

    const bestMain = pool.find((x) => x.speed_mt >= 6000 && x.speed_mt <= 6400);
    if (bestMain) {
      els.kpiLowestMainstream.textContent = fmtGbp(bestMain.price_gbp);
      els.kpiLowestMainstreamSub.textContent = `${bestMain.retailer} • ${bestMain.speed_mt} MT/s ${bestMain.timings || ""}`;
    } else {
      els.kpiLowestMainstream.textContent = "—";
      els.kpiLowestMainstreamSub.textContent = "No 6000–6400 MT/s kits in filter";
    }

    const bestExtreme = pool.find((x) => x.speed_mt >= 6600);
    if (bestExtreme) {
      els.kpiLowestExtreme.textContent = fmtGbp(bestExtreme.price_gbp);
      els.kpiLowestExtremeSub.textContent = `${bestExtreme.retailer} • ${bestExtreme.speed_mt} MT/s ${bestExtreme.timings || ""}`;
    } else {
      els.kpiLowestExtreme.textContent = "—";
      els.kpiLowestExtremeSub.textContent = "No 6600+ MT/s kits in filter";
    }

    const sales = getKitListings().filter((x) => x.is_short_term_sale);
    els.kpiSalesCount.textContent = String(sales.length);
    if (sales.length > 0) {
      const topPct = sales.toSorted((a, b) => (b.discount_pct ?? 0) - (a.discount_pct ?? 0))[0];
      els.kpiSalesSub.textContent = topPct.discount_pct
        ? `Up to ${topPct.discount_pct.toFixed(0)}% off (-${fmtGbp(topPct.discount_gbp)}) at ${topPct.retailer}`
        : `Active deals & markdowns across UK stores`;
    } else {
      els.kpiSalesSub.textContent = `No active flash sales for ${kitLabel}`;
    }
  }

  function renderSalesSpotlight() {
    const sales = getKitListings()
      .filter((x) => x.is_short_term_sale)
      .toSorted((a, b) => {
        const priceDiff = (a.price_gbp ?? Number.POSITIVE_INFINITY) - (b.price_gbp ?? Number.POSITIVE_INFINITY);
        if (priceDiff !== 0) return priceDiff;
        const pctDiff = (b.discount_pct ?? 0) - (a.discount_pct ?? 0);
        if (pctDiff !== 0) return pctDiff;
        return (a.cas_latency ?? 99) - (b.cas_latency ?? 99);
      })
      .slice(0, 8);

    if (!sales.length) {
      els.salesSpotlight.classList.add("hidden");
      return;
    }

    els.salesSpotlight.classList.remove("hidden");
    els.salesCarousel.innerHTML = sales
      .map(
        (item) => `
      <a class="sale-card ${item.is_problematic ? "card-problematic" : ""}" href="${esc(item.url)}" target="_blank" rel="noopener noreferrer" title="${esc(item.problematic_reason || "")}">
        <div class="sale-card-top">
          <span class="sale-tag">${item.is_problematic ? "⚠ Potentially Problematic" : esc(item.sale_badge || "Short-Term Sale")}</span>
          <span class="sale-retailer">${renderKitBadge(item)} ${renderFormFactorBadge(item)} ${esc(item.retailer)}</span>
        </div>
        <div class="sale-title">${esc(item.title)}</div>
        <div class="sale-bottom">
          <div>
            <span class="sale-price-now">${fmtGbp(item.price_gbp)}</span>
            ${item.original_price_gbp ? `<span class="sale-price-was">${fmtGbp(item.original_price_gbp)}</span>` : ""}
          </div>
          <span class="sale-spec-mini">${item.speed_mt}MT${item.timings ? " • " + esc(item.timings) : ""}</span>
        </div>
      </a>
    `
      )
      .join("");
  }

  function stockBadge(item) {
    if (item.stock_status === "in_stock") return `<span class="badge badge-stock-in">${esc(item.stock_text)}</span>`;
    if (item.stock_status === "preorder") return `<span class="badge badge-stock-pre">${esc(item.stock_text)}</span>`;
    return `<span class="badge badge-stock-out">${esc(item.stock_text)}</span>`;
  }

  /**
   * Build a Google Search URL matching both the exact unverified MPN and close DDR5 alternatives.
   * Workaround: When fewer than 3 spec tokens exist (e.g. partial Ambiguous Description records),
   * falls back from Boolean `OR` grouping to a plain "<MPN> DDR5 ..." query.
   */
  function buildMpnGoogleSearchUrl(item) {
    const mpn = String(item.mpn || "").trim();
    const kit = item.kit_config || (Array.isArray(item.detected_kits) && item.detected_kits.length === 1 ? item.detected_kits[0] : "");
    const altParts = [];
    if (item.brand && !["Other", "Unknown"].includes(item.brand)) {
      altParts.push(item.brand);
    }
    altParts.push("DDR5");
    if (kit) altParts.push(kit);
    if (item.speed_mt) altParts.push(String(item.speed_mt));
    if (item.cas_latency) altParts.push(`CL${item.cas_latency}`);

    const query = altParts.length >= 3
      ? `"${mpn}" OR (${altParts.join(" ")})`
      : `${mpn} ${altParts.join(" ")}`.trim();
    return `https://www.google.com/search?q=${encodeURIComponent(query)}`;
  }

  function renderMpnBadge(item) {
    const kindLabels = {
      datasheet: "manufacturer PDF datasheet",
      product: "manufacturer product page",
      series: "manufacturer series page",
      database: "manufacturer SKU database",
      spec_sheet: "manufacturer specification matrix",
    };
    const kindDesc = kindLabels[item.mfg_url_kind] || "manufacturer reference page";
    if (!item.mpn) {
      if (item.mfg_url) {
        const label = item.dimm_series ? `${item.dimm_series} Specs` : "Official Specs";
        return `<a class="badge badge-mpn badge-mpn-link" href="${esc(item.mfg_url)}" target="_blank" rel="noopener noreferrer" title="Open ${esc(kindDesc)} in a new window">${esc(label)} ↗</a>`;
      }
      return "";
    }
    const cls = item.mpn_warning ? "badge badge-mpn-warn" : "badge badge-mpn";
    const prefix = item.mpn_warning ? "⚠ " : "";
    if (item.mfg_url) {
      const tip = item.mpn_warning
        ? `${item.mpn_warning} • Click to open ${kindDesc} in a new window`
        : `Open ${kindDesc} for ${item.mpn} in a new window`;
      return `<a class="${cls} badge-mpn-link" href="${esc(item.mfg_url)}" target="_blank" rel="noopener noreferrer" title="${esc(tip)}">${prefix}${esc(item.mpn)} ↗</a>`;
    }
    const gUrl = buildMpnGoogleSearchUrl(item);
    const searchTip = item.mpn_warning
      ? `${item.mpn_warning} • No direct manufacturer URL cached — Search Google for ${item.mpn} and close DDR5 alternatives`
      : `No direct manufacturer URL cached — Search Google for ${item.mpn} and close DDR5 alternatives`;
    return `<a class="${cls} badge-mpn-link badge-mpn-search" href="${esc(gUrl)}" target="_blank" rel="noopener noreferrer" title="${esc(searchTip)}">${prefix}${esc(item.mpn)} 🔍</a>`;
  }

  function renderHeightBadge(item, maxHeight) {
    if (item.height_mm != null) {
      const hVal = Number(item.height_mm);
      const lowProfile = hVal <= 35;
      const cls = item.height_warning
        ? "badge-height-warn"
        : (lowProfile ? "badge-height-low" : "badge-height");
      const series = item.dimm_series ? `${item.dimm_series} • ` : "";
      const src = item.height_source || "Manufacturer Spec";
      const baseTitle = `${lowProfile ? "Low-profile " : ""}${hVal} mm module height (${series}${src})`;
      const title = item.height_warning ? `${baseTitle} — ⚠ ${item.height_warning}` : baseTitle;
      const label = item.height_warning ? `⚠ Height ${hVal} mm` : `Height ${hVal} mm`;
      return `<span class="badge ${cls}" title="${esc(title)}">${label}</span>`;
    }
    if (item.height_warning) {
      return `<span class="badge badge-height-unknown" title="${esc(item.height_warning)}">⚠ Height Unconfirmed</span>`;
    }
    if (maxHeight !== null) {
      return `<span class="badge badge-height-unknown" title="Module height not verified yet — check CPU cooler clearance before ordering">⚠ Height Unknown</span>`;
    }
    return "";
  }

  function renderColorBadge(item) {
    if (!item.color) return "";
    const swatchClasses = {
      black: "swatch-black",
      blackout: "swatch-blackout",
      obsidian: "swatch-obsidian",
      charcoal: "swatch-charcoal",
      white: "swatch-white",
      silver: "swatch-silver",
      chrome: "swatch-chrome",
      grey: "swatch-grey",
      "cool grey": "swatch-cool-grey",
      graphite: "swatch-graphite",
      gunmetal: "swatch-gunmetal",
      titanium: "swatch-titanium",
      gold: "swatch-gold",
      red: "swatch-red",
      pink: "swatch-pink",
      blue: "swatch-blue",
      green: "swatch-green",
      "orange tuf": "swatch-orange-tuf",
      torque: "swatch-torque",
    };
    const key = String(item.color).toLowerCase();
    const swatchCls = swatchClasses[key] || "swatch-default";
    const cls = item.color_warning ? "badge badge-color-warn" : "badge badge-color";
    const src = item.color_source ? ` (${item.color_source})` : "";
    const tip = item.color_warning
      ? `${item.color_warning}${src}`
      : `Kit heatspreader / module colour: ${item.color}${src}`;
    const prefix = item.color_warning ? "⚠ " : "";
    return `<span class="${cls}" title="${esc(tip)}"><span class="color-swatch ${swatchCls}" aria-hidden="true"></span>${prefix}${esc(item.color)}</span>`;
  }

  /** Render a high-contrast form-factor pill when a listing is a laptop SODIMM / CSODIMM module. */
  function renderFormFactorBadge(item) {
    if (item.form_factor !== "SODIMM") return "";
    const isCsodimm = /\bcso-?dimm\b/i.test(item.title || "");
    const label = isCsodimm ? "Laptop CSODIMM" : "Laptop SODIMM";
    const tip = isCsodimm
      ? "Clocked Small Outline DIMM (DDR5 laptop CSODIMM with CKD clock driver — verify laptop/mini-PC support)"
      : "262-pin DDR5 SO-DIMM laptop / mini-PC module (does not fit standard desktop UDIMM slots)";
    return `<span class="badge badge-sodimm" title="${esc(tip)}">${label}</span>`;
  }

  function renderBaselineBanner() {
    const selected = getSelectedKits();
    if (selected.length === 1) {
      const k = selected[0];
      const b = state.kitBaselines?.[k];
      if (!b) {
        els.baselineBanner.classList.add("hidden");
        return;
      }
      const kitLabel = k.replace("x", "×");
      els.baselineBanner.classList.remove("hidden");
      els.baselineBanner.innerHTML = `
        <div>
          <strong>${kitLabel} Direct UK Baseline:</strong>
          Lowest direct UK supplier price is <strong>${fmtGbp(b.direct_uk_min_gbp)}</strong> (${esc(b.direct_uk_min_retailer)}).
          Listings at or below <strong>${fmtGbp(b.threshold_gbp)}</strong> (−5%+) are flagged as <strong>Potentially Problematic</strong>.
        </div>
        <div>${b.flagged_count} flagged in ${kitLabel}</div>
      `;
      return;
    }

    const withBase = selected.filter((k) => state.kitBaselines?.[k]);
    if (!withBase.length) {
      els.baselineBanner.classList.add("hidden");
      return;
    }
    const summaryParts = withBase.map((k) => {
      const b = state.kitBaselines[k];
      return `<strong>${k.replace("x", "×")}:</strong> ${fmtGbp(b.direct_uk_min_gbp)} (flag ≤${fmtGbp(b.threshold_gbp)})`;
    });
    const totalFlagged = withBase.reduce((acc, k) => acc + (state.kitBaselines[k].flagged_count || 0), 0);
    els.baselineBanner.classList.remove("hidden");
    els.baselineBanner.innerHTML = `
      <div>
        <strong>Direct UK Baselines (−5%+ flagged):</strong> ${summaryParts.join(" · ")}
      </div>
      <div>${totalFlagged} flagged across selected kits</div>
    `;
  }

  function renderTable(filtered, totalMatched) {
    renderBaselineBanner();
    const captionEl = document.getElementById("listingsCaption");
    if (captionEl) {
      captionEl.textContent = `DDR5 Kits (${formatSelectedKitsLabel()}) — ${filtered.length} shown`;
    }
    els.filteredCount.textContent =
      totalMatched > filtered.length ? `${filtered.length} of ${totalMatched}` : String(filtered.length);
    if (!filtered.length) {
      const kitLabel = formatSelectedKitsLabel();
      const anyStockEnabled =
        (els.showInStock && els.showInStock.checked) ||
        (els.showPreorder && els.showPreorder.checked) ||
        (els.showOutOfStock && els.showOutOfStock.checked);
      const hint = anyStockEnabled
        ? `No DDR5 ${kitLabel} kits match your current filters. Try toggling Pre-Order, Out of Stock, or clearing CAS latency / retailer filters.`
        : `All stock availability toggles are off for DDR5 ${kitLabel}. Enable In Stock, Pre-Order, or Out of Stock above.`;
      els.listingsBody.innerHTML = `<tr><td colspan="7" class="empty-state">${hint}</td></tr>`;
      return;
    }

    const maxHeight = getNumericLimit(els.maxHeightInput, false);
    els.listingsBody.innerHTML = filtered
      .map((item, idx) => {
        const rankClass = idx === 0 ? "rank-num rank-1" : "rank-num";
        const profMeta = getProfileBadgeMeta(item);
        const profileBadgeHtml = profMeta.isUll
          ? `<span class="badge badge-expo-ull" title="Confirmed AMD EXPO 1.2 / Ultra-Low Latency (ULL) profile kit">${esc(profMeta.label)}</span>`
          : `<span class="badge">${esc(profMeta.label)}</span>`;
        const heightBadgeHtml = renderHeightBadge(item, maxHeight);
        return `
      <tr class="${item.is_problematic ? "row-problematic" : ""}">
        <td class="${rankClass}">#${idx + 1}</td>
        <td>
          <a class="kit-title-link" href="${esc(item.url)}" target="_blank" rel="noopener noreferrer">${esc(item.title)}</a>
          <div class="kit-badges">
            ${renderKitBadge(item)}
            ${renderFormFactorBadge(item)}
            <span class="badge">${esc(item.brand)}</span>
            ${item.brand === "Origin Storage" || (item.mpn && (item.mpn.endsWith("-OS") || /^OM\d+G5/i.test(item.mpn))) ? `<span class="badge badge-oem" title="Origin Storage OEM-matched replacement module (bare JEDEC PCB)">OEM Matched</span>` : ""}
            ${item.condition && item.condition !== "New" ? `<span class="badge badge-sale">${esc(item.condition)}</span>` : ""}
            ${item.buying_format ? `<span class="badge ${item.buying_format.startsWith("Auction") ? "badge-ebay-auction" : item.buying_format.startsWith("Best Offer") ? "badge-ebay-offer" : "badge-ebay-bin"}" title="eBay buying format">${esc(item.buying_format)}</span>` : ""}
            ${item.ebay_item_id ? `<button type="button" class="badge badge-ebay-details" data-ebay-item-id="${esc(item.ebay_item_id)}" data-ebay-title="${esc(item.title)}" data-ebay-url="${esc(item.url)}" title="View cached eBay Item Specifics &amp; seller description">Details</button>` : ""}
            ${profileBadgeHtml}
            ${heightBadgeHtml}
            ${renderColorBadge(item)}
            ${item.rgb ? `<span class="badge badge-rgb" title="Addressable RGB lighting"><span class="rgb-dot" aria-hidden="true"></span><span><span class="rgb-r">R</span><span class="rgb-g">G</span><span class="rgb-b">B</span></span></span>` : ""}
            ${item.resolution_badge ? `<span class="badge badge-resolved" title="${esc(item.resolution_note || "")}">✓ ${esc(item.resolution_badge)}</span>` : ""}
            ${renderMpnBadge(item)}
          </div>
        </td>
        <td>
          <div class="kit-badges">
            <span class="badge badge-speed">${item.speed_mt} MT/s</span>
            ${item.timings ? `<span class="badge badge-cl">${esc(item.timings)}</span>` : ""}
          </div>
          <div class="latency-ns">${item.latency_ns ? `${item.latency_ns.toFixed(2)} ns` : "—"}${item.timings_source ? ` • ${esc(item.timings_source)}` : ""}</div>
        </td>
        <td>
          <div class="retailer-name">${esc(item.retailer)}</div>
          ${stockBadge(item)}
          ${item.shipping_note ? `<div class="shipping-note">${esc(item.shipping_note)}</div>` : ""}
        </td>
        <td>
          <div class="kit-badges">
            ${item.is_problematic ? `<span class="badge badge-problematic" title="${esc(item.problematic_reason || "")}">⚠ Potentially Problematic</span>` : ""}
            ${item.sale_badge ? `<span class="badge badge-sale">${esc(item.sale_badge)}</span>` : (!item.is_problematic ? `<span class="muted" style="color:var(--muted);font-size:12px;">Standard</span>` : "")}
            ${item.voucher_code ? `<span class="badge badge-voucher">Code: ${esc(item.voucher_code)}</span>` : ""}
          </div>
          ${item.is_problematic && item.problematic_reason ? `<div class="problematic-note">${esc(item.problematic_reason)}</div>` : ""}
        </td>
        <td>
          <div class="price-now">${item.buying_format && item.buying_format.startsWith("Auction") ? `<span class="price-label-inline">Bid</span> ` : ""}${fmtGbp(item.price_gbp)}</div>
          ${item.bin_price_gbp ? `<div class="price-bin">BIN ${fmtGbp(item.bin_price_gbp)}</div>` : ""}
          ${item.original_price_gbp ? `<div class="price-was">Was ${fmtGbp(item.original_price_gbp)}</div>` : ""}
        </td>
        <td>
          <a class="btn-buy" href="${esc(item.url)}" target="_blank" rel="noopener noreferrer">View Deal ↗</a>
        </td>
      </tr>
    `;
      })
      .join("");
  }

  function renderCompareView(filtered) {
    if (!filtered.length) {
      els.compareView.innerHTML = `<div class="empty-state">No kits match your current filters.</div>`;
      return;
    }

    const groups = new Map();
    for (const item of filtered) {
      const key = item.mpn || `${item.brand.toLowerCase()}|${item.speed_mt}|${item.cas_latency || "x"}|${item.title.toLowerCase().replace(/[^a-z0-9]/g, "").slice(0, 26)}`;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(item);
    }

    const sortedGroups = Array.from(groups.values()).sort((a, b) => {
      // Multi-retailer matches first or lowest price
      return a[0].price_gbp - b[0].price_gbp;
    });

    const maxHeight = getNumericLimit(els.maxHeightInput, false);
    els.compareView.innerHTML = sortedGroups
      .slice(0, 60)
      .map((offers) => {
        offers.sort((a, b) => a.price_gbp - b.price_gbp);
        const lead = offers[0];
        const leadProf = getProfileBadgeMeta(lead);
        const leadHeightHtml = renderHeightBadge(lead, maxHeight);
        return `
      <article class="compare-card">
        <div class="compare-head">
          <div>
            ${lead.url
              ? `<a class="kit-title-link compare-title-link" href="${esc(lead.url)}" target="_blank" rel="noopener noreferrer" title="Open lowest-priced vendor product page (${esc(lead.retailer)}) in a new window">${esc(lead.title)} ↗</a>`
              : `<div class="compare-title-link">${esc(lead.title)}</div>`}
            <div class="kit-badges">
              ${renderKitBadge(lead)}
              ${renderFormFactorBadge(lead)}
              <span class="badge badge-speed">${lead.speed_mt} MT/s</span>
              ${lead.timings ? `<span class="badge badge-cl">${esc(lead.timings)}</span>` : ""}
              ${leadProf.isUll ? `<span class="badge badge-expo-ull" title="Confirmed AMD EXPO 1.2 / Ultra-Low Latency (ULL) profile kit">${esc(leadProf.label)}</span>` : ""}
              ${leadHeightHtml}
              ${renderColorBadge(lead)}
              ${lead.resolution_badge ? `<span class="badge badge-resolved" title="${esc(lead.resolution_note || "")}">✓ ${esc(lead.resolution_badge)}</span>` : ""}
              ${lead.rgb ? `<span class="badge badge-rgb" title="Addressable RGB lighting"><span class="rgb-dot" aria-hidden="true"></span><span><span class="rgb-r">R</span><span class="rgb-g">G</span><span class="rgb-b">B</span></span></span>` : ""}
              ${renderMpnBadge(lead)}
            </div>
          </div>
          <div class="price-now">${fmtGbp(lead.price_gbp)}</div>
        </div>
        <div class="compare-offers">
          ${offers
            .map((o) => {
              const rowTip = o.problematic_reason
                ? `${o.problematic_reason} — Open ${o.retailer} product page in a new window`
                : `Open ${o.retailer} product page in a new window`;
              if (!o.url) {
                return `
            <div class="compare-offer-row ${o.is_problematic ? "row-problematic" : ""}" title="${esc(rowTip)}">
              <div class="compare-offer-info">
                <div class="compare-offer-retailer">${esc(o.retailer)}${o.is_problematic ? " • ⚠ Potentially Problematic" : ""}</div>
                <div class="compare-offer-meta">${esc(o.stock_text)}${o.buying_format ? " • " + esc(o.buying_format) : ""}${o.sale_badge ? " • " + esc(o.sale_badge) : ""}</div>
              </div>
              <div class="compare-offer-right">
                <div class="price-now compare-offer-price">${o.buying_format && o.buying_format.startsWith("Auction") ? `<span class="price-label-inline">Bid</span> ` : ""}${fmtGbp(o.price_gbp)}</div>
                ${o.bin_price_gbp ? `<div class="price-bin">BIN ${fmtGbp(o.bin_price_gbp)}</div>` : ""}
              </div>
            </div>`;
              }
              return `
            <a class="compare-offer-row ${o.is_problematic ? "row-problematic" : ""}" href="${esc(o.url)}" target="_blank" rel="noopener noreferrer" title="${esc(rowTip)}">
              <div class="compare-offer-info">
                <div class="compare-offer-retailer">${esc(o.retailer)}${o.is_problematic ? " • ⚠ Potentially Problematic" : ""}</div>
                <div class="compare-offer-meta">${esc(o.stock_text)}${o.buying_format ? " • " + esc(o.buying_format) : ""}${o.sale_badge ? " • " + esc(o.sale_badge) : ""}</div>
              </div>
              <div class="compare-offer-right">
                <div class="price-now compare-offer-price">${o.buying_format && o.buying_format.startsWith("Auction") ? `<span class="price-label-inline">Bid</span> ` : ""}${fmtGbp(o.price_gbp)}</div>
                ${o.bin_price_gbp ? `<div class="price-bin">BIN ${fmtGbp(o.bin_price_gbp)}</div>` : ""}
                <span class="compare-offer-link">Product ↗</span>
              </div>
            </a>`;
            })
            .join("")}
        </div>
      </article>
    `;
      })
      .join("");
  }

  // ---------------------------------------------------------------------------
  // Multi-select DDR5 speed picker & external comparison links
  // ---------------------------------------------------------------------------
  /** Merge canonical speed catalog with any extra MT/s values discovered in live listings. */
  function getAvailableSpeeds() {
    const set = new Set(DEFAULT_SPEED_CATALOG);
    for (const item of state.listings) {
      const spd = Number(item.speed_mt);
      if (Number.isFinite(spd) && spd >= 3200) set.add(spd);
    }
    return Array.from(set).sort((a, b) => a - b);
  }

  function getPresetSpeeds(preset) {
    const all = getAvailableSpeeds();
    if (preset === "jedec") return all.filter((s) => s <= 6400);
    if (preset === "mainstream") return all.filter((s) => s >= 5600 && s <= 6400);
    if (preset === "extreme") return all.filter((s) => s >= 6600);
    return [];
  }

  function setsEqual(a, arr) {
    if (a.size !== arr.length) return false;
    return arr.every((v) => a.has(v));
  }

  function renderSpeedSelector() {
    const speeds = getAvailableSpeeds();
    const counts = new Map();
    for (const item of getKitListings()) {
      const spd = Number(item.speed_mt);
      counts.set(spd, (counts.get(spd) || 0) + 1);
    }

    els.speedChips.innerHTML = speeds
      .map((spd) => {
        const cnt = counts.get(spd) || 0;
        const active = state.selectedSpeeds.has(spd);
        const cls = ["speed-chip", active ? "active" : "", cnt === 0 ? "empty" : ""].filter(Boolean).join(" ");
        return `<button class="${cls}" data-speed="${spd}" type="button" aria-pressed="${active ? "true" : "false"}" title="Toggle ${spd} MT/s (${cnt} kits in ${esc(formatSelectedKitsLabel())})"><span>${spd}</span><span class="speed-chip-count">${cnt}</span></button>`;
      })
      .join("");

    els.speedChips.querySelectorAll(".speed-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const spd = Number(btn.dataset.speed);
        if (state.selectedSpeeds.has(spd)) {
          state.selectedSpeeds.delete(spd);
        } else {
          state.selectedSpeeds.add(spd);
        }
        renderAll();
      });
    });

    document.querySelectorAll(".speed-preset-btn").forEach((btn) => {
      const preset = btn.dataset.speedPreset;
      let isActive = false;
      if (preset === "all") isActive = state.selectedSpeeds.size === 0;
      else isActive = setsEqual(state.selectedSpeeds, getPresetSpeeds(preset));
      btn.classList.toggle("active", isActive);
    });

    if (els.speedSummary) {
      if (state.selectedSpeeds.size === 0) {
        const minSpd = speeds[0] || 4800;
        const maxSpd = speeds[speeds.length - 1] || 9600;
        els.speedSummary.textContent = `All speeds active (${minSpd}–${maxSpd}+ MT/s)`;
      } else {
        const sorted = Array.from(state.selectedSpeeds).sort((a, b) => a - b);
        const preview = sorted.length > 6 ? `${sorted.slice(0, 6).join(", ")} +${sorted.length - 6} more` : sorted.join(", ");
        els.speedSummary.textContent = `Selected (${sorted.length}): ${preview} MT/s`;
      }
    }
  }

  function updateManualLinks() {
    if (!els.pcppManualLink) return;
    let minS = 4800;
    let maxS = 9600;
    if (state.selectedSpeeds.size > 0) {
      const sorted = Array.from(state.selectedSpeeds).sort((a, b) => a - b);
      minS = sorted[0];
      maxS = sorted[sorted.length - 1];
    }
    const zCodes = getSelectedKits().map((k) => KIT_PCPP_Z[k]).filter(Boolean).join(",");
    els.pcppManualLink.href = `https://uk.pcpartpicker.com/products/memory/#Z=${zCodes || "32768002"}&S=${minS},${maxS}&X=100,2399999&sort=price`;
  }

  // ---------------------------------------------------------------------------
  // Ambiguous Description reporting & pre-formatted vendor emails
  // ---------------------------------------------------------------------------
  /** Build pre-filled `mailto:` and clipboard correction report for an ambiguous listing. */
  function buildVendorEmailPayload(item) {
    const subject = `Product Listing Specification Correction: ${item.title}`.slice(0, 140);
    const lines = [
      `Hello ${item.retailer} Catalog / Customer Support Team,`,
      "",
      "While checking UK DDR5 desktop memory kits, an automated listing check flagged a specification ambiguity or typo on the following product:",
      "",
      `- Product Title: ${item.title}`,
      `- Store URL: ${item.url}`,
      `- Listed Price: ${fmtGbp(item.price_gbp)}`,
    ];
    if (item.mpn) lines.push(`- Detected MPN: ${item.mpn}`);
    if (item.speed_mt) lines.push(`- Detected Speed: ${item.speed_mt} MT/s`);
    lines.push(
      `- Category: Ambiguous Description (${item.issue_type || "Specification Mismatch"})`,
      `- Detected Issue: ${item.issue_summary || ""}`,
      ...(item.color_check_status && item.color_check_status !== "match" && item.color_check_summary
        ? [`- Colour Check: ${item.color_check_summary}`]
        : []),
      `- Observed Details: ${item.issue_details || ""}`,
      "",
      "Suggested Correction:",
      item.suggested_fix || "Please review and align the title, module count (e.g. 2x16GB / 2x32GB), and description specs.",
      "",
      "Updating the listing will help buyers verify module configuration and compatibility accurately.",
      "",
      "Thank you!"
    );
    const body = lines.join("\n");
    const to = item.vendor_email || "";
    const mailtoHref = `mailto:${encodeURIComponent(to)}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
    const copyText = `${to ? `To: ${to}\n` : ""}Subject: ${subject}\n\n${body}`;
    return { to, subject, body, mailtoHref, copyText };
  }

  function setAmbiguousExpanded(expanded) {
    state.ambiguousExpanded = Boolean(expanded);
    if (els.ambiguousBody) {
      els.ambiguousBody.classList.toggle("hidden", !state.ambiguousExpanded);
    }
    if (els.ambiguousSection) {
      els.ambiguousSection.classList.toggle("is-collapsed", !state.ambiguousExpanded);
    }
    if (els.toggleAmbiguousBtn) {
      els.toggleAmbiguousBtn.setAttribute("aria-expanded", String(state.ambiguousExpanded));
      els.toggleAmbiguousBtn.innerHTML = state.ambiguousExpanded
        ? 'Hide <span aria-hidden="true">▴</span>'
        : 'Show <span aria-hidden="true">▾</span>';
    }
  }

  function populateAmbiguousVendorDropdown() {
    if (!els.ambiguousVendorFilter) return;
    const prev = els.ambiguousVendorFilter.value;
    const vendors = Array.from(new Set(state.ambiguousListings.map((x) => x.retailer))).sort();
    els.ambiguousVendorFilter.innerHTML = `<option value="all">All Vendors (${state.ambiguousListings.length})</option>`;
    for (const v of vendors) {
      const cnt = state.ambiguousListings.filter((x) => x.retailer === v).length;
      const opt = document.createElement("option");
      opt.value = v;
      opt.textContent = `${v} (${cnt})`;
      els.ambiguousVendorFilter.appendChild(opt);
    }
    if (vendors.includes(prev)) {
      els.ambiguousVendorFilter.value = prev;
    }
  }

  async function submitAmbiguousResolution(payload) {
    const res = await fetch("/api/ambiguous/resolve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        allow_sodimm: Boolean(els.includeSodimm && els.includeSodimm.checked),
        ...payload,
      }),
    });
    const json = await res.json();
    if (!res.ok || !json.ok) {
      throw new Error(json.error || `HTTP ${res.status}`);
    }
    if (json.data) {
      applyPayload(json.data);
    }
    return json.result;
  }

  function renderAmbiguousSection() {
    if (!els.ambiguousGrid) return;
    const statusFilter = els.ambiguousStatusFilter ? els.ambiguousStatusFilter.value : "pending";
    const vendor = els.ambiguousVendorFilter ? els.ambiguousVendorFilter.value : "all";
    const pendingCount = state.ambiguousListings.filter((i) => (i.resolution_status || "pending") === "pending").length;
    const doneCount = state.ambiguousListings.length - pendingCount;
    if (els.ambiguousStatusFilter) {
      const opts = els.ambiguousStatusFilter.options;
      if (opts[0]) opts[0].textContent = `Open Issues (${pendingCount})`;
      if (opts[1]) opts[1].textContent = `Resolved & Excluded (${doneCount})`;
      if (opts[2]) opts[2].textContent = `All Entries (${state.ambiguousListings.length})`;
    }
    const items = state.ambiguousListings.filter((item) => {
      const vOk = vendor === "all" || item.retailer === vendor;
      const st = item.resolution_status || "pending";
      if (statusFilter === "pending") return vOk && st === "pending";
      if (statusFilter === "done") return vOk && st !== "pending";
      return vOk;
    });
    if (els.ambiguousCountBadge) {
      els.ambiguousCountBadge.textContent = String(pendingCount);
    }
    if (!items.length) {
      const emptyLabel = statusFilter === "pending"
        ? "No open ambiguous DDR5 descriptions remaining"
        : "No ambiguous DDR5 descriptions match the current filter";
      els.ambiguousGrid.innerHTML = `<div class="empty-state">${emptyLabel}${vendor !== "all" ? ` for ${esc(vendor)}` : ""}.</div>`;
      return;
    }

    els.ambiguousGrid.innerHTML = items
      .map((item, idx) => {
        const emailInfo = buildVendorEmailPayload(item);
        const emailBtnLabel = item.vendor_email ? "✉ Email Vendor" : "✉ Draft Email";
        const contactMeta = item.vendor_email
          ? `Email: ${item.vendor_email}`
          : (item.vendor_contact_method || "Webticket / Support Form");
        const rStatus = item.resolution_status || "pending";
        const cardStateCls = rStatus === "resolved" ? "is-resolved" : (rStatus === "excluded" ? "is-excluded" : "");
        const statusBadge = rStatus === "resolved"
          ? `<span class="badge badge-resolved">✓ Resolved</span>`
          : (rStatus === "excluded" ? `<span class="badge badge-excluded">✕ Excluded</span>` : "");
        const neededList = Array.isArray(item.needed_info) ? item.needed_info : [];
        const neededHtml = neededList.length
          ? `<div class="ambiguous-needed"><strong>Information needed to resolve:</strong><ul>${neededList.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></div>`
          : "";
        const resOpts = Array.isArray(item.resolution_options) ? item.resolution_options : [];
        const optHtml = resOpts.map((o) => {
          const sel = item.resolved_option_id === o.id ? " selected" : "";
          return `<option value="${esc(o.id)}"${sel} title="${esc(o.description || "")}">${esc(o.label)}</option>`;
        }).join("");
        const diagHtml = item.resolution_diagnosis
          ? `<div class="ambiguous-diagnosis ${rStatus === "resolved" ? "is-resolved" : ""}">${esc(item.resolution_diagnosis)}</div>`
          : "";
        const colStatus = item.color_check_status || "";
        const colBadge = colStatus === "mismatch"
          ? `<span class="badge badge-problematic" title="${esc(item.color_check_summary || "")}">⚠ Colour Mismatch</span>`
          : (colStatus === "unclear"
            ? `<span class="badge badge-ambiguous" title="${esc(item.color_check_summary || "")}">? Colour Unclear</span>`
            : "");
        const colNoteHtml = (colStatus === "mismatch" || colStatus === "unclear") && item.color_check_summary
          ? `<div class="ambiguous-color-note is-${esc(colStatus)}">${esc(item.color_check_summary)}</div>`
          : "";
        return `
      <article class="ambiguous-card ${cardStateCls}" data-amb-index="${idx}">
        <div class="ambiguous-vendor-bar">
          <span class="ambiguous-vendor">${esc(item.retailer)}</span>
          <span class="price-now">${fmtGbp(item.price_gbp)}</span>
        </div>
        <div class="ambiguous-head">
          <div>
            <a class="kit-title-link" href="${esc(item.url)}" target="_blank" rel="noopener noreferrer">${esc(item.title)}</a>
            <div class="kit-badges">
              <span class="badge badge-ambiguous">Ambiguous Description</span>
              <span class="badge badge-issue-type">${esc(item.issue_type || "Specification Issue")}</span>
              ${statusBadge}
              ${colBadge}
              ${renderMpnBadge(item)}
              ${item.speed_mt ? `<span class="badge badge-speed">${item.speed_mt} MT/s</span>` : ""}
            </div>
          </div>
        </div>
        <div class="ambiguous-summary">${esc(item.issue_summary)}</div>
        ${colNoteHtml}
        <div class="ambiguous-details">${esc(item.issue_details)}</div>
        ${neededHtml}
        <div class="ambiguous-fix"><strong>Suggested fix:</strong> ${esc(item.suggested_fix)}</div>
        <div class="ambiguous-resolution-box">
          ${resOpts.length ? `
            <div class="ambiguous-res-label">Pick a likely resolution</div>
            <div class="ambiguous-opt-row">
              <select class="ambiguous-opt-select" aria-label="Likely resolutions for ${esc(item.title)}">${optHtml}</select>
              <button class="btn-apply-resolution btn-apply-option" type="button" data-amb-index="${idx}">Apply Choice</button>
            </div>
          ` : ""}
          <div class="ambiguous-res-label">Notes (saved to database &amp; auto-analysed)</div>
          <textarea class="ambiguous-note-input" placeholder="Paste vendor reply or verified specs (e.g. 'Confirmed 1x24GB single stick', 'Trust MPN', 'Timings 32-44-44-76', 'Exclude')...">${esc(item.note || "")}</textarea>
          <div class="ambiguous-note-actions">
            <button class="btn-apply-resolution btn-save-note" type="button" data-amb-index="${idx}">Save &amp; Analyse Note</button>
            ${rStatus !== "pending" ? `<button class="btn-reset-resolution" type="button" data-amb-index="${idx}">Re-open Issue</button>` : ""}
          </div>
          ${diagHtml}
        </div>
        <div class="ambiguous-contact-bar">
          <span class="vendor-contact-meta">${esc(contactMeta)}</span>
          <div class="ambiguous-actions">
            <a class="btn-email" href="${esc(emailInfo.mailtoHref)}" title="${esc(item.vendor_email ? `Email ${item.vendor_email}` : "Open pre-filled email draft")}">${emailBtnLabel}</a>
            ${item.vendor_contact_url ? `<a class="btn-buy" href="${esc(item.vendor_contact_url)}" target="_blank" rel="noopener noreferrer">Support Form ↗</a>` : ""}
            <button class="btn-copy-report" type="button" data-amb-index="${idx}">Copy Report</button>
          </div>
        </div>
      </article>
    `;
      })
      .join("");

    els.ambiguousGrid.querySelectorAll(".btn-apply-option").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const idx = Number(btn.dataset.ambIndex);
        const item = items[idx];
        const card = btn.closest(".ambiguous-card");
        const sel = card ? card.querySelector(".ambiguous-opt-select") : null;
        const noteEl = card ? card.querySelector(".ambiguous-note-input") : null;
        if (!item || !sel) return;
        btn.disabled = true;
        try {
          await submitAmbiguousResolution({
            mode: "option",
            source_id: item.source_id,
            url: item.url,
            option_id: sel.value,
            note: noteEl ? noteEl.value : "",
          });
        } catch (err) {
          btn.disabled = false;
          alert(`Could not apply resolution: ${err.message}`);
        }
      });
    });

    els.ambiguousGrid.querySelectorAll(".btn-save-note").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const idx = Number(btn.dataset.ambIndex);
        const item = items[idx];
        const card = btn.closest(".ambiguous-card");
        const noteEl = card ? card.querySelector(".ambiguous-note-input") : null;
        if (!item || !noteEl) return;
        btn.disabled = true;
        try {
          await submitAmbiguousResolution({
            mode: "note",
            source_id: item.source_id,
            url: item.url,
            note: noteEl.value,
            auto_apply: true,
          });
        } catch (err) {
          btn.disabled = false;
          alert(`Could not save note: ${err.message}`);
        }
      });
    });

    els.ambiguousGrid.querySelectorAll(".btn-reset-resolution").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const idx = Number(btn.dataset.ambIndex);
        const item = items[idx];
        const card = btn.closest(".ambiguous-card");
        const noteEl = card ? card.querySelector(".ambiguous-note-input") : null;
        if (!item) return;
        btn.disabled = true;
        try {
          await submitAmbiguousResolution({
            mode: "reset",
            source_id: item.source_id,
            url: item.url,
            note: noteEl ? noteEl.value : "",
          });
        } catch (err) {
          btn.disabled = false;
          alert(`Could not re-open issue: ${err.message}`);
        }
      });
    });

    els.ambiguousGrid.querySelectorAll(".btn-copy-report").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const idx = Number(btn.dataset.ambIndex);
        const item = items[idx];
        if (!item) return;
        const { copyText } = buildVendorEmailPayload(item);
        try {
          await navigator.clipboard.writeText(copyText);
        } catch (_) {
          const ta = document.createElement("textarea");
          ta.value = copyText;
          document.body.appendChild(ta);
          ta.select();
          document.execCommand("copy");
          ta.remove();
        }
        const orig = btn.textContent;
        btn.textContent = "Copied ✓";
        setTimeout(() => {
          btn.textContent = orig;
        }, 1600);
      });
    });
  }

  function renderSources() {
    const okCount = state.sources.filter((s) => s.status === "ok").length;
    const spdDesc = state.selectedSpeeds.size > 0
      ? `${Array.from(state.selectedSpeeds).sort((a, b) => a - b).join("/")} MT/s`
      : "4800–9600+ MT/s";
    els.sourcesSummary.textContent = `${okCount} of ${state.sources.length} UK sources returned matching 1×16–1×32GB & 2×8–2×64GB DDR5 (${spdDesc}) listings`;
    els.sourcesGrid.innerHTML = state.sources
      .map((s) => {
        const cls = s.status === "ok" ? "source-count" : s.status === "empty" || s.status === "needs_key" ? "source-count zero" : "source-count err";
        const statusLabel = s.status === "needs_key" ? "API keys needed" : s.status;
        return `
      <a class="source-card" href="${esc(s.url)}" target="_blank" rel="noopener noreferrer" title="${esc(s.error || "")}">
        <div>
          <div class="source-name">${esc(s.name)}</div>
          <div class="source-stats">${s.duration_ms} ms • ${esc(statusLabel)}</div>
        </div>
        <div class="${cls}">${s.count}</div>
      </a>
    `;
      })
      .join("");
  }

  // ---------------------------------------------------------------------------
  // Local UI state persistence (`localStorage`)
  // ---------------------------------------------------------------------------
  const STORAGE_KEY = "uk_ddr5_radar_ui_state_v1";

  function saveUiState() {
    try {
      const selected = getSelectedKits();
      const payload = {
        activeKits: selected,
        activeKit: selected[0],
        selectedSpeeds: Array.from(state.selectedSpeeds).sort((a, b) => a - b),
        view: state.view,
        search: els.searchInput.value,
        cl: els.clFilter.value,
        retailer: els.retailerFilter.value,
        profile: els.profileFilter.value,
        color: els.colorFilter ? els.colorFilter.value : "all",
        condition: els.conditionFilter.value,
        sort: els.sortSelect.value,
        maxPrice: els.maxPriceInput.value,
        maxHeight: els.maxHeightInput.value,
        maxItems: els.maxItemsInput.value,
        ebayCacheMin: els.ebayCacheMinInput ? els.ebayCacheMinInput.value : "15",
        showInStock: els.showInStock.checked,
        showPreorder: els.showPreorder.checked,
        showOutOfStock: els.showOutOfStock.checked,
        salesOnly: els.salesOnly.checked,
        rgbOnly: els.rgbOnly.checked,
        nonRgbOnly: els.nonRgbOnly.checked,
        includeSodimm: els.includeSodimm.checked,
        hideProblematic: els.hideProblematic.checked,
        ambiguousExpanded: Boolean(state.ambiguousExpanded),
      };
      localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
    } catch (_) {}
  }

  function restoreUiState() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const saved = JSON.parse(raw);
      if (Array.isArray(saved.activeKits)) {
        const cleaned = saved.activeKits.filter((k) => VALID_KITS.has(k));
        if (cleaned.length) state.activeKits = new Set(cleaned);
      } else if (saved.activeKit && VALID_KITS.has(saved.activeKit)) {
        state.activeKits = new Set([saved.activeKit]);
      }
      if (Array.isArray(saved.selectedSpeeds)) {
        state.selectedSpeeds = new Set(saved.selectedSpeeds.map(Number).filter((n) => Number.isFinite(n) && n >= 3200));
      } else if (saved.speed && saved.speed !== "all") {
        const legacySpeed = Number(saved.speed);
        if (Number.isFinite(legacySpeed) && legacySpeed >= 3200) {
          state.selectedSpeeds = new Set([legacySpeed]);
        }
      }
      if (saved.view) state.view = saved.view;
      if (typeof saved.search === "string") els.searchInput.value = saved.search;
      if (saved.cl) els.clFilter.value = saved.cl;
      if (saved.profile) els.profileFilter.value = saved.profile;
      state.savedColor = saved.color || "all";
      if (saved.condition) els.conditionFilter.value = saved.condition;
      if (saved.sort) els.sortSelect.value = saved.sort;
      if (typeof saved.maxPrice === "string") els.maxPriceInput.value = saved.maxPrice;
      if (typeof saved.maxHeight === "string") els.maxHeightInput.value = saved.maxHeight;
      if (typeof saved.maxItems === "string") els.maxItemsInput.value = saved.maxItems;
      if (els.ebayCacheMinInput && typeof saved.ebayCacheMin === "string") {
        els.ebayCacheMinInput.value = saved.ebayCacheMin;
      }
      if (typeof saved.showInStock === "boolean") els.showInStock.checked = saved.showInStock;
      if (typeof saved.showPreorder === "boolean") els.showPreorder.checked = saved.showPreorder;
      if (typeof saved.showOutOfStock === "boolean") els.showOutOfStock.checked = saved.showOutOfStock;
      if (
        saved.showInStock === undefined &&
        saved.showPreorder === undefined &&
        saved.showOutOfStock === undefined &&
        typeof saved.inStockOnly === "boolean"
      ) {
        els.showInStock.checked = true;
        els.showPreorder.checked = !saved.inStockOnly;
        els.showOutOfStock.checked = !saved.inStockOnly;
      }
      if (typeof saved.salesOnly === "boolean") els.salesOnly.checked = saved.salesOnly;
      if (typeof saved.rgbOnly === "boolean") els.rgbOnly.checked = saved.rgbOnly;
      if (typeof saved.nonRgbOnly === "boolean") els.nonRgbOnly.checked = saved.nonRgbOnly;
      if (typeof saved.includeSodimm === "boolean") els.includeSodimm.checked = saved.includeSodimm;
      if (typeof saved.hideProblematic === "boolean") els.hideProblematic.checked = saved.hideProblematic;
      setAmbiguousExpanded(Boolean(saved.ambiguousExpanded));
      state.savedRetailer = saved.retailer || "all";

      syncKitTabsUi();
      renderSpeedSelector();
      if (state.view === "compare") {
        els.tabCompareMpn.classList.add("active");
        els.tabAllListings.classList.remove("active");
        els.tabCompareMpn.setAttribute("aria-selected", "true");
        els.tabAllListings.setAttribute("aria-selected", "false");
        els.compareView.classList.remove("hidden");
        els.listingsView.classList.add("hidden");
      } else {
        els.tabAllListings.setAttribute("aria-selected", "true");
        els.tabCompareMpn.setAttribute("aria-selected", "false");
      }
      els.toggleSalesOnlyBtn.textContent = els.salesOnly.checked ? "Show all listings" : "Filter table to sales only";
    } catch (_) {}
  }

  function renderAll() {
    const { items: filtered, totalMatched } = getFilteredListings();
    saveUiState();
    updateExportHref();
    updateManualLinks();
    updateStockCounts();
    renderSpeedSelector();
    renderKpis(filtered);
    renderSalesSpotlight();
    renderTable(filtered, totalMatched);
    renderCompareView(filtered);
    renderSources();
  }

  // ---------------------------------------------------------------------------
  // Live cooldown countdown timer & export helpers (CSV / GFM Markdown)
  // ---------------------------------------------------------------------------
  /** Return remaining polite rate-limit cooldown in whole ceiling seconds. */
  function getCooldownRemainingSeconds() {
    if (!state.cooldownUntilMs) return 0;
    return Math.max(0, Math.ceil((state.cooldownUntilMs - Date.now()) / 1000));
  }

  function formatScanMetaText(remaining) {
    const ctx = state.metaContext;
    if (!ctx) return els.scanMeta.textContent;
    let baseText = `live in ${(ctx.durationMs / 1000).toFixed(1)}s${ctx.ts ? ` (${ctx.ts})` : ""}`;
    if (ctx.cached) {
      if (ctx.savedOnDisk) {
        baseText = ctx.ts ? `Saved locally at ${ctx.ts}` : "Saved locally";
      } else {
        const elapsedS = ctx.cacheAgeStartS + Math.max(0, Math.floor((Date.now() - ctx.receivedAtMs) / 1000));
        const mins = Math.floor(elapsedS / 60);
        const ageStr = mins >= 1 ? `${mins}m ago` : `${elapsedS}s ago`;
        baseText = `cached ${ageStr}${ctx.ts ? ` (${ctx.ts})` : ""}`;
      }
    }
    const cdPart = remaining > 0 ? ` • Cooldown ${remaining}s` : "";
    return `${ctx.count} UK kits • ${baseText}${cdPart}`;
  }

  function syncCooldownUi() {
    const remaining = getCooldownRemainingSeconds();

    if (state.metaContext) {
      els.scanMeta.textContent = formatScanMetaText(remaining);
    }

    if (!state.scanning) {
      if (remaining > 0) {
        els.rescanBtn.disabled = true;
        els.rescanBtn.classList.add("is-cooldown");
        els.rescanLabel.textContent = `Cooldown ${remaining}s`;
        els.rescanBtn.title = `Polite rate-limit cooldown: next live UK scan available in ${remaining}s`;
      } else {
        els.rescanBtn.disabled = false;
        els.rescanBtn.classList.remove("is-cooldown");
        els.rescanLabel.textContent = "Live Rescan UK";
        els.rescanBtn.title = "";
      }
    }

    if (state.progressCooldownActive) {
      if (remaining > 0) {
        const total = Math.max(1, state.cooldownTotalS || 45);
        const pct = Math.max(2, Math.min(100, Math.round((remaining / total) * 100)));
        els.progressTitle.textContent = `Polite rate-limit cooldown active (${remaining}s remaining) — showing recent scan`;
        els.progressBarFill.style.width = `${pct}%`;
        els.progressCounter.textContent = `${remaining}s`;
      } else {
        state.progressCooldownActive = false;
        els.progressTitle.textContent = "Cooldown expired — ready for live rescan";
        els.progressBarFill.style.width = "0%";
        els.progressCounter.textContent = "Ready";
        setTimeout(() => {
          if (!state.scanning && !state.progressCooldownActive) {
            els.scanProgressPanel.classList.add("hidden");
          }
        }, 1200);
      }
    }

    if (remaining <= 0 && state.cooldownTimerId !== null) {
      clearInterval(state.cooldownTimerId);
      state.cooldownTimerId = null;
      state.cooldownUntilMs = 0;
    }
  }

  function startCooldownTimer(remainingSeconds, totalSeconds = 45) {
    const rem = Math.max(0, Number(remainingSeconds) || 0);
    if (rem <= 0) {
      if (state.cooldownTimerId !== null) {
        clearInterval(state.cooldownTimerId);
        state.cooldownTimerId = null;
      }
      state.cooldownUntilMs = 0;
      syncCooldownUi();
      return;
    }
    state.cooldownTotalS = Math.max(rem, Number(totalSeconds) || 45);
    state.cooldownUntilMs = Date.now() + rem * 1000;
    if (state.cooldownTimerId === null) {
      state.cooldownTimerId = setInterval(syncCooldownUi, 200);
    }
    syncCooldownUi();
  }

  function setScanningUi(active) {
    state.scanning = active;
    els.scanDot.classList.toggle("spinning", active);
    if (active) {
      els.rescanBtn.classList.remove("is-cooldown");
      els.rescanBtn.disabled = true;
      els.rescanLabel.textContent = "Scanning UK...";
      els.rescanBtn.title = "";
    } else {
      syncCooldownUi();
    }
  }

  function updateExportHref() {
    const params = new URLSearchParams({
      kit: getKitQueryValue(),
      allow_sodimm: els.includeSodimm.checked ? "1" : "0",
    });
    const maxPrice = getNumericLimit(els.maxPriceInput, false);
    const maxHeight = getNumericLimit(els.maxHeightInput, false);
    const maxItems = getNumericLimit(els.maxItemsInput, true);
    if (state.selectedSpeeds.size > 0) {
      params.set("speeds", Array.from(state.selectedSpeeds).sort((a, b) => a - b).join(","));
    }
    if (maxPrice !== null) params.set("max_price", String(maxPrice));
    if (maxHeight !== null) params.set("max_height", String(maxHeight));
    if (maxItems !== null) params.set("limit", String(maxItems));
    const colorVal = els.colorFilter ? els.colorFilter.value : "all";
    if (colorVal && colorVal !== "all") params.set("color", colorVal);
    const activeStocks = [];
    if (els.showInStock && els.showInStock.checked) activeStocks.push("in_stock");
    if (els.showPreorder && els.showPreorder.checked) activeStocks.push("preorder");
    if (els.showOutOfStock && els.showOutOfStock.checked) activeStocks.push("out_of_stock");
    if (activeStocks.length < 3) {
      params.set("stock", activeStocks.length ? activeStocks.join(",") : "none");
    }
    const qsStr = params.toString();
    els.exportCsvBtn.href = `/api/export.csv?${qsStr}`;
    if (els.ambiguousVendorFilter) {
    els.ambiguousVendorFilter.addEventListener("change", renderAmbiguousSection);
  }
  if (els.exportMdBtn) {
      els.exportMdBtn.href = `/api/export.md?${qsStr}`;
    }
  }

  function mdEscCell(val) {
    return String(val ?? "")
      .replace(/\s+/g, " ")
      .trim()
      .replace(/\|/g, "\\|");
  }

  function mdLink(label, url) {
    const safeLabel = mdEscCell(label).replace(/\[/g, "\\[").replace(/\]/g, "\\]");
    if (!url) return safeLabel;
    const safeUrl = String(url).trim().replace(/ /g, "%20").replace(/\(/g, "%28").replace(/\)/g, "%29");
    return `[${safeLabel}](${safeUrl})`;
  }

  /** Build a GitHub-Flavored Markdown report for the currently filtered/sorted kit view. */
  function buildCurrentGfmMarkdown() {
    const { items, totalMatched } = getFilteredListings();
    const selected = getSelectedKits();
    const kitLabel = formatSelectedKitsLabel();
    const speedsDesc = state.selectedSpeeds.size > 0
      ? Array.from(state.selectedSpeeds).sort((a, b) => a - b).map((s) => `${s} MT/s`).join(", ")
      : "All speeds (4800–9600+ MT/s)";
    const maxHeight = getNumericLimit(els.maxHeightInput, false);
    const stockModes = [];
    if (els.showInStock && els.showInStock.checked) stockModes.push("In Stock");
    if (els.showPreorder && els.showPreorder.checked) stockModes.push("Pre-Order");
    if (els.showOutOfStock && els.showOutOfStock.checked) stockModes.push("Out of Stock");
    const stockSummary = stockModes.length ? stockModes.join(" + ") : "No Stock Statuses";
    const lines = [
      `# UK DDR5 Price Radar — ${kitLabel}`,
      "",
      `- **View**: ${state.view === "compare" ? "Compare by Kit / MPN" : "All Listings"}`,
      `- **Speeds**: ${speedsDesc}`,
      `- **Shown Listings**: ${items.length}${totalMatched > items.length ? ` of ${totalMatched} matched` : ""}`,
      `- **Filters**: ${stockSummary}${els.salesOnly.checked ? ", Sales Only" : ""}${els.hideProblematic.checked ? ", Hide Problematic" : ""}${maxHeight !== null ? `, Max Height ≤ ${maxHeight} mm (unverified kept)` : ""}`,
      "",
    ];
    for (const k of selected) {
      const base = state.kitBaselines[k];
      if (base) {
        const kLbl = k.replace("x", "×");
        lines.push(
          `> **Direct UK Baseline (${kLbl})**: Lowest purchasable price **£${Number(base.direct_uk_min_gbp).toFixed(2)}** (${mdEscCell(base.direct_uk_min_retailer)}). Flagged \`≤ £${Number(base.threshold_gbp).toFixed(2)}\` (−5%+).`
        );
      }
    }
    if (selected.some((k) => state.kitBaselines[k])) lines.push("");

    lines.push(
      "| # | Kit | MPN | Speed | Timings | Latency | Retailer | Stock | Offer / Notes | Price (£) |",
      "| ---: | :--- | :--- | :--- | :--- | ---: | :--- | :--- | :--- | ---: |"
    );

    if (items.length === 0) {
      lines.push("| — | _No matching DDR5 listings._ | — | — | — | — | — | — | — | — |");
      return `${lines.join("\n")}\n`;
    }

    items.forEach((item, idx) => {
      const titleMd = mdLink(item.title || "Listing", item.url);
      const mpnMd = item.mpn ? `\`${mdEscCell(item.mpn)}\`` : "—";
      const speedMd = item.speed_mt ? `${item.speed_mt} MT/s` : "—";
      const timRaw = item.timings || (item.cas_latency ? `CL${item.cas_latency}` : "");
      const timMd = timRaw ? mdEscCell(timRaw) : "—";
      const latMd = item.latency_ns != null ? `${Number(item.latency_ns).toFixed(2)} ns` : "—";
      const cond = item.condition && item.condition !== "New" ? ` (${item.condition})` : "";
      const retMd = mdEscCell(`${item.retailer || "Unknown"}${cond}`);
      const stockMd = mdEscCell(item.stock_text || item.stock_status || "—");

      const notes = [];
      if (item.height_mm != null) {
        notes.push(`${item.height_warning ? "⚠️ " : ""}Height: ${Number(item.height_mm)} mm`);
      } else if (item.height_warning) {
        notes.push("⚠️ Height Unconfirmed");
      } else if (maxHeight !== null) {
        notes.push("⚠️ Height Unknown");
      }
      if (item.mpn_warning) {
        notes.push("⚠️ MPN Mismatch");
      }
      if (item.color) {
        notes.push(`${item.color_warning ? "⚠️ " : ""}Colour: ${item.color}`);
      }
      if (item.form_factor === "SODIMM") {
        notes.push(/\bcso-?dimm\b/i.test(item.title || "") ? "Laptop CSODIMM" : "Laptop SODIMM");
      }
      if (isExpoUllItem(item)) {
        notes.push(getProfileBadgeMeta(item).label);
      }
      if (item.is_problematic) {
        notes.push(`⚠️ Problematic (${item.problematic_reason || "Below direct UK baseline"})`);
      }
      if (item.sale_badge) notes.push(item.sale_badge);
      if (item.voucher_code) notes.push(`Code: \`${item.voucher_code}\``);
      const notesMd = notes.length ? mdEscCell(notes.join(" · ")) : "—";

      const pNow = Number(item.price_gbp || 0).toFixed(2);
      const priceMd = item.original_price_gbp && item.original_price_gbp > item.price_gbp
        ? `**£${pNow}** ~~£${Number(item.original_price_gbp).toFixed(2)}~~`
        : `**£${pNow}**`;

      lines.push(
        `| ${idx + 1} | ${titleMd} | ${mpnMd} | ${speedMd} | ${timMd} | ${latMd} | ${retMd} | ${stockMd} | ${notesMd} | ${priceMd} |`
      );
    });

    return `${lines.join("\n")}\n`;
  }

  function downloadCurrentGfmMarkdown(ev) {
    if (ev) ev.preventDefault();
    const md = buildCurrentGfmMarkdown();
    const blob = new Blob([md], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    const selected = getSelectedKits();
    a.download = selected.length === 1
      ? `uk-ddr5-${selected[0].toLowerCase()}-prices.md`
      : (selected.length === KIT_ORDER.length ? "uk-ddr5-all-kits-prices.md" : "uk-ddr5-selected-kits-prices.md");
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  // ---------------------------------------------------------------------------
  // Data hydration, Server-Sent Events (SSE) live UK scan, and real-time clocks
  // ---------------------------------------------------------------------------
  /** Hydrate UI state from a `/api/listings` or SSE `complete` payload. */
  function getEbayCacheMinutesParam() {
    if (!els.ebayCacheMinInput) return 15;
    const raw = String(els.ebayCacheMinInput.value || "").trim();
    if (raw === "") return 15;
    const n = Number(raw);
    if (!Number.isFinite(n) || n < 0) return 15;
    return Math.min(1440, n);
  }

  function renderEbayQuota(quota) {
    const el = els.ebayQuotaPill;
    if (!el || !quota || typeof quota.calls_today !== "number") return;
    const used = Number(quota.calls_today || 0);
    const limit = Number(quota.daily_limit || 5000);
    const rem = Number(quota.remaining ?? Math.max(0, limit - used));
    const pct = Number(quota.pct_used ?? (limit ? (used / limit) * 100 : 0));
    const cacheMin = getEbayCacheMinutesParam();
    el.textContent = `eBay API: ${used.toLocaleString("en-GB")} / ${limit.toLocaleString("en-GB")}`;
    el.title = `eBay Browse API daily quota (${quota.date || "UTC"}): ${used.toLocaleString("en-GB")} used, ${rem.toLocaleString("en-GB")} remaining (${pct.toFixed(1)}%) • RAM cache: ${cacheMin} min`;
    el.classList.remove("hidden", "quota-warn", "quota-crit");
    if (pct >= 95) el.classList.add("quota-crit");
    else if (pct >= 80) el.classList.add("quota-warn");
  }

  function applyPayload(data) {
    renderEbayQuota(data && data.ebay_quota);
    state.listings = data.listings || [];
    state.ambiguousListings = data.ambiguous_listings || [];
    state.sources = data.sources || [];
    state.kitBaselines = data.kit_baselines || {};
    const ts = data.scanned_at ? new Date(data.scanned_at).toLocaleTimeString("en-GB") : "";
    state.metaContext = {
      count: state.listings.length,
      cached: Boolean(data.cached),
      savedOnDisk: Boolean(data.saved_on_disk),
      ts,
      durationMs: Number(data.duration_ms || 0),
      cacheAgeStartS: Number(data.cache_age_s || 0),
      receivedAtMs: Date.now(),
    };
    if (data.cooldown_active && Number(data.cooldown_remaining_s) > 0) {
      startCooldownTimer(data.cooldown_remaining_s, data.cooldown_seconds || 45);
    } else {
      startCooldownTimer(0);
    }
    updateKitTabCounts();
    syncKitTabsUi();
    updateExportHref();
    populateRetailerDropdown();
    populateColorDropdown();
    populateAmbiguousVendorDropdown();
    renderAmbiguousSection();
    renderAll();
  }

  async function initLoad() {
    restoreUiState();
    const sodimm = els.includeSodimm.checked ? "1" : "0";
    try {
      const res = await fetch(`/api/listings?saved_only=1&allow_sodimm=${sodimm}`);
      if (res.ok) {
        const data = await res.json();
        renderEbayQuota(data && data.ebay_quota);
        if (data && data.listings && data.listings.length > 0) {
          applyPayload(data);
          return;
        }
      }
    } catch (_) {}
    runLiveStreamScan();
  }

  async function loadCachedInitial() {
    state.progressCooldownActive = false;
    setScanningUi(true);
    try {
      const sodimm = els.includeSodimm.checked ? "1" : "0";
      const ecm = encodeURIComponent(String(getEbayCacheMinutesParam()));
      const res = await fetch(`/api/listings?allow_sodimm=${sodimm}&ebay_cache_min=${ecm}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      applyPayload(data);
    } catch (err) {
      els.scanMeta.textContent = `Scan error: ${err.message}`;
    } finally {
      setScanningUi(false);
    }
  }

  function cancelActiveScan() {
    if (state.activeEventSource) {
      try {
        state.activeEventSource.close();
      } catch (_) {}
      state.activeEventSource = null;
    }
    if (state.scanning) {
      setScanningUi(false);
    }
    if (!state.progressCooldownActive && els.scanProgressPanel) {
      els.scanProgressPanel.classList.add("hidden");
    }
  }

  function runLiveStreamScan() {
    if (state.scanning) return;
    state.progressCooldownActive = false;
    setScanningUi(true);
    const sodimm = els.includeSodimm.checked ? "1" : "0";
    const ecm = encodeURIComponent(String(getEbayCacheMinutesParam()));
    els.scanProgressPanel.classList.remove("hidden");
    els.progressBarFill.style.width = "4%";
    els.progressCounter.textContent = "0 / 12";
    els.sourcePills.replaceChildren();

    const es = new EventSource(`/api/scan-stream?allow_sodimm=${sodimm}&ebay_cache_min=${ecm}`);
    state.activeEventSource = es;

    es.addEventListener("started", (ev) => {
      if (state.activeEventSource !== es) return;
      const d = JSON.parse(ev.data);
      els.progressTitle.textContent = "Scanning live UK hardware retailers & deal feeds...";
      els.progressCounter.textContent = `0 / ${d.total_sources}`;
      els.sourcePills.innerHTML = d.sources
        .map((s) => `<span class="source-pill" id="pill-${esc(s.source_id)}">${esc(s.name)}: scanning...</span>`)
        .join("");
    });

    es.addEventListener("source_done", (ev) => {
      if (state.activeEventSource !== es) return;
      const d = JSON.parse(ev.data);
      const s = d.source;
      const pct = Math.round((d.completed / d.total_sources) * 80);
      els.progressBarFill.style.width = `${pct}%`;
      els.progressCounter.textContent = `${d.completed} / ${d.total_sources}`;
      const pill = document.getElementById(`pill-${s.source_id}`);
      if (pill) {
        pill.className = `source-pill ${s.status}`;
        pill.textContent = `${s.name}: ${s.count} (${s.duration_ms}ms)`;
      }
    });

    es.addEventListener("enriching_timings", (ev) => {
      if (state.activeEventSource !== es) return;
      const d = JSON.parse(ev.data);
      els.progressTitle.textContent = "Discovering full timings from retailer & manufacturer specs...";
      if (d.total > 0) {
        const pct = 80 + Math.round((d.done / d.total) * 20);
        els.progressBarFill.style.width = `${pct}%`;
        els.progressCounter.textContent = `${d.done} / ${d.total} specs`;
      }
    });

    es.addEventListener("cooldown", (ev) => {
      if (state.activeEventSource !== es) return;
      const d = JSON.parse(ev.data);
      state.progressCooldownActive = true;
      startCooldownTimer(d.cooldown_remaining_s, d.cooldown_seconds || 45);
    });

    es.addEventListener("complete", (ev) => {
      if (state.activeEventSource !== es) return;
      state.activeEventSource = null;
      const data = JSON.parse(ev.data);
      applyPayload(data);
      setScanningUi(false);
      es.close();
      if (!state.progressCooldownActive) {
        setTimeout(() => {
          els.scanProgressPanel.classList.add("hidden");
        }, 2200);
      }
    });

    es.onerror = () => {
      if (state.activeEventSource !== es) return;
      state.activeEventSource = null;
      es.close();
      setScanningUi(false);
      els.scanProgressPanel.classList.add("hidden");
      loadCachedInitial();
    };
  }

  /**
   * Toggle Laptop SODIMM inclusion instantaneously using saved/cached snapshots when available,
   * cancelling any stale live scan and falling back to a live scan only if no SODIMM snapshot exists.
   */
  async function handleIncludeSodimmChange() {
    const allowSodimm = Boolean(els.includeSodimm && els.includeSodimm.checked);
    const seq = ++state.sodimmSwitchSeq;
    saveUiState();
    updateExportHref();
    cancelActiveScan();

    if (!allowSodimm) {
      updateKitTabCounts();
      populateRetailerDropdown();
      populateColorDropdown();
      renderAll();
    }

    try {
      const res = await fetch(`/api/listings?saved_only=1&allow_sodimm=${allowSodimm ? "1" : "0"}`);
      if (seq !== state.sodimmSwitchSeq) return;
      if (res.ok) {
        const data = await res.json();
        if (seq !== state.sodimmSwitchSeq) return;
        if (data && Array.isArray(data.listings) && data.listings.length > 0) {
          applyPayload(data);
          return;
        }
      }
    } catch (_) {
      if (seq !== state.sodimmSwitchSeq) return;
    }

    if (!allowSodimm && state.listings.some((item) => item.form_factor !== "SODIMM")) {
      return;
    }
    runLiveStreamScan();
  }

  // Event listeners
  els.rescanBtn.addEventListener("click", runLiveStreamScan);
  if (els.toggleAmbiguousBtn) {
    els.toggleAmbiguousBtn.addEventListener("click", () => {
      setAmbiguousExpanded(!state.ambiguousExpanded);
      saveUiState();
    });
  }
  if (els.ambiguousVendorFilter) {
    els.ambiguousVendorFilter.addEventListener("change", renderAmbiguousSection);
  }
  if (els.ambiguousStatusFilter) {
    els.ambiguousStatusFilter.addEventListener("change", renderAmbiguousSection);
  }
  if (els.exportMdBtn) {
    els.exportMdBtn.addEventListener("click", downloadCurrentGfmMarkdown);
  }

  document.querySelectorAll(".kit-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      const k = tab.dataset.kit;
      if (!VALID_KITS.has(k)) return;
      if (state.activeKits.has(k)) {
        if (state.activeKits.size === 1) return;
        state.activeKits.delete(k);
      } else {
        state.activeKits.add(k);
      }
      syncKitTabsUi();
      updateExportHref();
      populateRetailerDropdown();
      populateColorDropdown();
      renderAll();
    });
  });

  document.querySelectorAll(".kit-preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const preset = KIT_PRESETS[btn.dataset.kitPreset];
      if (!preset) return;
      state.activeKits = new Set(preset);
      syncKitTabsUi();
      updateExportHref();
      populateRetailerDropdown();
      populateColorDropdown();
      renderAll();
    });
  });

  document.querySelectorAll(".speed-preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const preset = btn.dataset.speedPreset;
      state.selectedSpeeds = new Set(getPresetSpeeds(preset));
      renderAll();
    });
  });

  async function openEbayDetailDialog(itemId, title, url) {
    const dlg = document.getElementById("ebayDetailDialog");
    const titleEl = document.getElementById("ebayDialogTitle");
    const subEl = document.getElementById("ebayDialogSub");
    const bodyEl = document.getElementById("ebayDialogBody");
    const linkEl = document.getElementById("ebayDialogLink");
    if (!dlg || !bodyEl) return;

    if (titleEl) titleEl.textContent = title || "eBay UK Item Details";
    if (subEl) subEl.textContent = `Item ID: ${itemId}`;
    if (linkEl && url) linkEl.href = url;
    bodyEl.innerHTML = `<p class="ebay-dialog-loading">Loading cached description &amp; Item Specifics…</p>`;
    if (typeof dlg.showModal === "function") dlg.showModal();

    try {
      const res = await fetch(`/api/ebay-item?item_id=${encodeURIComponent(itemId)}`);
      const d = await res.json();
      if (!res.ok) {
        bodyEl.innerHTML = `<p class="ebay-dialog-error">${esc(d.error || `HTTP ${res.status}`)}</p>`;
        return;
      }
      const aspects = Array.isArray(d.aspects) ? d.aspects : [];
      const aspectsHtml = aspects.length
        ? `<div class="ebay-aspects-section">
             <h4>Item Specifics</h4>
             <dl class="ebay-aspects-grid">
               ${aspects.map((a) => `<div class="ebay-aspect-row"><dt>${esc(a.name)}</dt><dd>${esc(a.value)}</dd></div>`).join("")}
             </dl>
           </div>`
        : "";
      const shortHtml = d.short_description
        ? `<div class="ebay-desc-section"><h4>Summary</h4><p>${esc(d.short_description)}</p></div>`
        : "";
      const descHtml = d.description_text
        ? `<div class="ebay-desc-section"><h4>Seller Description</h4><p>${esc(d.description_text)}</p></div>`
        : "";
      bodyEl.innerHTML = aspectsHtml + shortHtml + descHtml || `<p class="ebay-dialog-loading">No extra description text provided by seller.</p>`;
    } catch (err) {
      bodyEl.innerHTML = `<p class="ebay-dialog-error">Failed to load item details: ${esc(err.message)}</p>`;
    }
  }

  if (els.listingsBody) {
    els.listingsBody.addEventListener("click", (ev) => {
      const btn = ev.target.closest(".badge-ebay-details");
      if (!btn) return;
      openEbayDetailDialog(
        btn.getAttribute("data-ebay-item-id") || "",
        btn.getAttribute("data-ebay-title") || "",
        btn.getAttribute("data-ebay-url") || ""
      );
    });
  }

  const ebayDlg = document.getElementById("ebayDetailDialog");
  const ebayDlgClose = document.getElementById("ebayDialogCloseBtn");
  if (ebayDlg && ebayDlgClose) {
    ebayDlgClose.addEventListener("click", () => ebayDlg.close());
    ebayDlg.addEventListener("click", (ev) => {
      if (ev.target === ebayDlg) ebayDlg.close();
    });
  }

  if (els.ebayCacheMinInput) {
    els.ebayCacheMinInput.addEventListener("change", () => {
      saveUiState();
      if (state.rawPayload && state.rawPayload.ebay_quota) {
        renderEbayQuota(state.rawPayload.ebay_quota);
      }
    });
  }
  [els.searchInput, els.clFilter, els.retailerFilter, els.profileFilter, els.colorFilter, els.conditionFilter, els.sortSelect, els.maxPriceInput, els.maxHeightInput, els.maxItemsInput].filter(Boolean).forEach((el) => {
    el.addEventListener("input", renderAll);
    el.addEventListener("change", renderAll);
  });

  els.rgbOnly.addEventListener("change", () => {
    if (els.rgbOnly.checked) els.nonRgbOnly.checked = false;
    renderAll();
  });
  els.nonRgbOnly.addEventListener("change", () => {
    if (els.nonRgbOnly.checked) els.rgbOnly.checked = false;
    renderAll();
  });
  [els.showInStock, els.showPreorder, els.showOutOfStock, els.salesOnly, els.hideProblematic].forEach((el) => {
    if (el) el.addEventListener("change", renderAll);
  });

  els.includeSodimm.addEventListener("change", handleIncludeSodimmChange);

  els.toggleSalesOnlyBtn.addEventListener("click", () => {
    els.salesOnly.checked = !els.salesOnly.checked;
    els.toggleSalesOnlyBtn.textContent = els.salesOnly.checked ? "Show all listings" : "Filter table to sales only";
    renderAll();
  });

  function setViewMode(mode, focusTab = false) {
    state.view = mode === "compare" ? "compare" : "table";
    const isCompare = state.view === "compare";
    els.tabCompareMpn.classList.toggle("active", isCompare);
    els.tabAllListings.classList.toggle("active", !isCompare);
    els.tabCompareMpn.setAttribute("aria-selected", isCompare ? "true" : "false");
    els.tabAllListings.setAttribute("aria-selected", !isCompare ? "true" : "false");
    els.compareView.classList.toggle("hidden", !isCompare);
    els.listingsView.classList.toggle("hidden", isCompare);
    if (focusTab) {
      (isCompare ? els.tabCompareMpn : els.tabAllListings).focus();
    }
    saveUiState();
  }

  els.tabAllListings.addEventListener("click", () => setViewMode("table"));
  els.tabCompareMpn.addEventListener("click", () => setViewMode("compare"));
  [els.tabAllListings, els.tabCompareMpn].forEach((tabEl) => {
    tabEl.addEventListener("keydown", (ev) => {
      if (ev.key === "ArrowRight" || ev.key === "ArrowLeft") {
        ev.preventDefault();
        setViewMode(tabEl === els.tabAllListings ? "compare" : "table", true);
      }
    });
  });

  /** Open external time reference URLs in a centered, suitably sized browser window. */
  function openClockPopup(ev, url, windowName) {
    if (ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.altKey || ev.button !== 0) {
      return;
    }
    const width = Math.min(980, Math.max(640, Math.round((window.screen?.availWidth || 1280) * 0.72)));
    const height = Math.min(720, Math.max(520, Math.round((window.screen?.availHeight || 900) * 0.75)));
    const baseLeft = typeof window.screenX === "number" ? window.screenX : 0;
    const baseTop = typeof window.screenY === "number" ? window.screenY : 0;
    const outerW = window.outerWidth || width;
    const outerH = window.outerHeight || height;
    const left = Math.max(0, Math.round(baseLeft + (outerW - width) / 2));
    const top = Math.max(0, Math.round(baseTop + (outerH - height) / 2));
    const features = `popup=yes,width=${width},height=${height},left=${left},top=${top},resizable=yes,scrollbars=yes,noopener,noreferrer`;
    const popup = window.open(url, windowName, features);
    if (popup) {
      ev.preventDefault();
      try {
        popup.opener = null;
        popup.focus();
      } catch (_) {}
    }
  }

  if (els.localClockLink) {
    els.localClockLink.addEventListener("click", (ev) => {
      openClockPopup(ev, "https://time.is/", "timeIsLocalWindow");
    });
  }
  if (els.unixClockLink) {
    els.unixClockLink.addEventListener("click", (ev) => {
      openClockPopup(ev, "https://time.is/Unix_time", "timeIsUnixWindow");
    });
  }

  function startLiveClocks() {
    function tick() {
      const nowMs = Date.now();
      const now = new Date(nowMs);
      if (els.localClock) {
        els.localClock.textContent = now.toLocaleTimeString("en-GB", {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
          hour12: false,
        });
      }
      if (els.unixClock) {
        els.unixClock.textContent = String(Math.floor(nowMs / 1000));
      }
      const nextTickMs = 1000 - (nowMs % 1000) + 5;
      setTimeout(tick, nextTickMs);
    }
    tick();
  }

  // ---------------------------------------------------------------------------
  // Theme controller (`data-theme="dark" | "slate" | "light"` persisted in localStorage)
  // UI labels on the 3-way slider: Dark | Dawn (`slate`) | Light
  // ---------------------------------------------------------------------------
  const THEME_STORAGE_KEY = "uk_ddr5_radar_theme_v1";
  const THEME_ORDER = ["dark", "slate", "light"];

  function normalizeThemeChoice(raw) {
    if (raw === "dawn") return "slate";
    return THEME_ORDER.includes(raw) ? raw : null;
  }

  function resolveInitialTheme() {
    try {
      const attr = normalizeThemeChoice(document.documentElement.getAttribute("data-theme"));
      if (attr) return attr;
      const saved = normalizeThemeChoice(localStorage.getItem(THEME_STORAGE_KEY));
      if (saved) return saved;
    } catch (_) {}
    if (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches) {
      return "light";
    }
    return "dark";
  }

  function applyTheme(theme, persist = false) {
    const mode = normalizeThemeChoice(theme) || "dark";
    document.documentElement.setAttribute("data-theme", mode);
    const schemeMeta = document.querySelector('meta[name="color-scheme"]');
    if (schemeMeta) {
      schemeMeta.setAttribute("content", mode === "light" ? "light" : "dark");
    }
    if (persist) {
      try {
        localStorage.setItem(THEME_STORAGE_KEY, mode);
      } catch (_) {}
    }
    if (els.themeSwitch) {
      const idx = Math.max(0, THEME_ORDER.indexOf(mode));
      els.themeSwitch.setAttribute("data-active-index", String(idx));
      els.themeSwitch.querySelectorAll(".theme-opt").forEach((btn) => {
        const active = btn.dataset.themeChoice === mode;
        btn.classList.toggle("active", active);
        btn.setAttribute("aria-checked", active ? "true" : "false");
      });
    }
  }

  function initThemeToggle() {
    applyTheme(resolveInitialTheme(), false);
    if (els.themeSwitch) {
      els.themeSwitch.querySelectorAll(".theme-opt").forEach((btn) => {
        btn.addEventListener("click", () => {
          applyTheme(btn.dataset.themeChoice, true);
        });
      });
    }
    if (window.matchMedia) {
      const mq = window.matchMedia("(prefers-color-scheme: light)");
      const onOsChange = (ev) => {
        try {
          if (normalizeThemeChoice(localStorage.getItem(THEME_STORAGE_KEY))) return;
        } catch (_) {}
        applyTheme(ev.matches ? "light" : "dark", false);
      };
      if (mq.addEventListener) mq.addEventListener("change", onOsChange);
      else if (mq.addListener) mq.addListener(onOsChange);
    }
  }

  // Start theme, live clocks, and load locally saved snapshot if present
  initThemeToggle();
  startLiveClocks();
  initLoad();
})();
