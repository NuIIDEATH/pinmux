(function () {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  // Muted, matte high-distinction engineering palette
  const PALETTE = [
    "#38bdf8", "#34d399", "#f59e0b", "#ec4899", "#8b5cf6",
    "#f97316", "#14b8a6", "#60a5fa", "#4ade80", "#d946ef",
    "#eab308", "#06b6d4", "#818cf8", "#fb7185", "#84cc16"
  ];

  const MODE_COLORS = {
    SCAN_CLK: "#f43f5e",
    SCAN_RST: "#fb7185",
    SCAN_IN: "#38bdf8",
    SCAN_OUT: "#22c55e",
    SCAN_BI: "#a855f7",
    MODE_ENTRY: "#eab308",
    ANA_FORCE: "#ec4899",
    KEEP: "#14b8a6",
    HOLD: "#14b8a6",
    TIE0: "#f97316",
    TIE1: "#fb923c",
    HIGHZ: "#64748b",
    UNUSED: "#475569",
    LOCKED: "#eab308",
    FUNC: "#3b82f6",
    FUNC_KEEP: "#3b82f6",
    POR: "#6366f1",
    PG: "#dc2626",
    POC: "#c026d3",
    CORNER: "#475569",
    BREAKER: "#d97706",
    ANA_CELL: "#db2777",
    ANA_DIRECT: "#be185d"
  };

  const KIND_COLORS = {
    DIGITAL: "#38bdf8",
    ANA_MIXED: "#ec4899",
    ANA_CELL: "#db2777",
    ANA_DIRECT: "#be185d",
    PG: "#dc2626",
    POC: "#c026d3",
    CORNER: "#525b6e",
    BREAKER: "#d97706"
  };

  const AUX_KINDS = new Set(["CORNER", "BREAKER", "POC"]);

  const CSR_SHORT_NAMES = {
    FUNC_SEL: ["FUNC", ""],
    PULL: ["PULL", ""],
    DS: ["DS", ""],
    SMT: ["SMT", ""],
    SR: ["SR", ""],
    IE_OVR_EN: ["IE", "EN"],
    IE_OVR_VAL: ["IE", "VAL"],
    OE_OVR_EN: ["OE", "EN"],
    OE_OVR_VAL: ["OE", "VAL"],
    ANA_EN: ["ANA", "EN"],
    SLEEP_MODE: ["SLEEP", ""]
  };

  const dataEl = document.getElementById("pinmux-data");
  const DATA = JSON.parse(dataEl.textContent || "{}");
  const PADS = DATA.pads || [];
  const PAD_BY_NAME = new Map(PADS.map((p) => [p.pad_name, p]));
  const BANK_BY_NAME = new Map((DATA.banks || []).map((b) => [b.name, b]));
  const INMUX_BY_SIG = new Map((DATA.in_muxes || []).map((m) => [m.signal, m]));

  const state = {
    theme: "dark",
    colorBy: "io_bank",
    mode: (DATA.modes && DATA.modes.find((m) => m.id === "func")) ? "func" : ((DATA.modes && DATA.modes[0]) ? DATA.modes[0].id : "func"),
    search: "",
    view: "phys",
    cw: true,
    sidebarTab: "banks",
    selectedPad: null,
    filter: null, // { label, padSet: Set<string>, inmux: object|null }
    legendKey: null,
    sortKey: "ring_order",
    sortAsc: true,
    tx: 0,
    ty: 0,
    scale: 1,
    bounds: { x: 0, y: 0, w: 1000, h: 800 },
    padCoords: new Map(),
    animId: null
  };

  const colorMaps = {};
  function buildColorMap(keyFn) {
    const map = new Map();
    let idx = 0;
    for (const p of PADS) {
      const k = keyFn(p) || "NONE";
      if (!map.has(k)) {
        map.set(k, PALETTE[idx % PALETTE.length]);
        idx += 1;
      }
    }
    return map;
  }
  colorMaps.io_bank = buildColorMap((p) => p.io_bank);
  colorMaps.power_domain = buildColorMap((p) => p.power_domain || p.pad_kind);
  colorMaps.io_voltage = buildColorMap((p) => p.io_voltage);
  colorMaps.csr_group = buildColorMap((p) => p.csr_group || "NONE");

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function svgEl(tag, attrs) {
    const n = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        n.setAttribute(k, String(v));
      }
    }
    return n;
  }

  function clearNode(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function hexToRgba(hex, alpha) {
    if (!hex || hex[0] !== "#" || (hex.length !== 7 && hex.length !== 4)) {
      return "rgba(100,116,139," + alpha + ")";
    }
    let r, g, b;
    if (hex.length === 4) {
      r = parseInt(hex[1] + hex[1], 16);
      g = parseInt(hex[2] + hex[2], 16);
      b = parseInt(hex[3] + hex[3], 16);
    } else {
      r = parseInt(hex.slice(1, 3), 16);
      g = parseInt(hex.slice(3, 5), 16);
      b = parseInt(hex.slice(5, 7), 16);
    }
    return "rgba(" + r + "," + g + "," + b + "," + alpha + ")";
  }

  function padState(p) {
    return (p.states && p.states[state.mode]) || {};
  }

  function padCategoryKey(p) {
    if (state.colorBy === "pad_kind") return p.pad_kind;
    if (state.colorBy === "mode_state") return padState(p).badge || p.pad_kind;
    if (state.colorBy === "power_domain") return p.power_domain || p.pad_kind;
    if (state.colorBy === "csr_group") return p.csr_group || "NONE";
    return p[state.colorBy] || "NONE";
  }

  function padColor(p) {
    if (state.colorBy === "pad_kind") return KIND_COLORS[p.pad_kind] || "#64748b";
    if (state.colorBy === "mode_state") {
      const b = padState(p).badge || p.pad_kind;
      return MODE_COLORS[b] || "#64748b";
    }
    const cmap = colorMaps[state.colorBy];
    return (cmap && cmap.get(padCategoryKey(p))) || "#64748b";
  }

  function padSearchBlob(p) {
    if (!p._blob) {
      const parts = [
        p.pad_name, p.ball_no, p.pad_kind, p.io_bank, p.power_domain,
        p.csr_group, p.cell_type, p.cell_module, p.analog_sig, p.strap_sig, p.diff_pair,
        p.pad_role, p.dual_pad_partner
      ];
      for (const f of (p.funcs || [])) {
        parts.push(f.signal, f.owner_ip);
      }
      for (const d of (p.dft_rows || [])) {
        parts.push(d.mode, d.role, d.sig);
      }
      p._blob = parts.filter(Boolean).join(" ").toLowerCase();
    }
    return p._blob;
  }

  function getMatchedSet() {
    const q = state.search.trim().toLowerCase();
    const hasFilter = Boolean(state.filter);
    const hasLegend = Boolean(state.legendKey);
    if (!q && !hasFilter && !hasLegend) return null;
    const matched = new Set();
    for (const p of PADS) {
      if (hasFilter && !state.filter.padSet.has(p.pad_name)) continue;
      if (hasLegend && padCategoryKey(p) !== state.legendKey) continue;
      if (q && !padSearchBlob(p).includes(q)) continue;
      matched.add(p.pad_name);
    }
    return matched;
  }

  function getLegendEntries() {
    const seen = new Map();
    for (const p of PADS) {
      const k = padCategoryKey(p);
      if (!seen.has(k)) seen.set(k, { color: padColor(p), count: 0 });
      seen.get(k).count += 1;
    }
    return Array.from(seen.entries()).sort((a, b) => a[0].localeCompare(b[0]));
  }

  function computeIpMap() {
    const ipMap = new Map();
    for (const p of PADS) {
      for (const f of (p.funcs || [])) {
        if (!f.signal || f.signal === "RSVD") continue;
        const ip = f.owner_ip || "unassigned";
        if (!ipMap.has(ip)) ipMap.set(ip, { pads: new Set(), sigs: new Set() });
        ipMap.get(ip).pads.add(p.pad_name);
        ipMap.get(ip).sigs.add(f.signal);
      }
    }
    return ipMap;
  }

  function computeSpecialGroups() {
    return [
      ["Clocks", PADS.filter((p) => (p.funcs || []).some((f) => f.is_clock)).map((p) => p.pad_name)],
      ["Straps", PADS.filter((p) => Boolean(p.strap_sig)).map((p) => p.pad_name)],
      ["Diff Pairs", PADS.filter((p) => Boolean(p.diff_pair)).map((p) => p.pad_name)],
      ["Soft-Ret / AON Stage", PADS.filter((p) => p.aon && p.aon.needs_aon_stage).map((p) => p.pad_name)],
      ["Open-Drain (OD)", PADS.filter((p) => p.od_capable).map((p) => p.pad_name)],
      ["Analog (Mixed/Cell/Direct)", PADS.filter((p) => p.pad_kind.startsWith("ANA_")).map((p) => p.pad_name)],
      ["Unbonded (NC)", PADS.filter((p) => p.is_nc).map((p) => p.pad_name)]
    ];
  }

  // ---- DOM References ----
  const dom = {
    chipName: document.getElementById("chip-name"),
    badgeTarget: document.getElementById("badge-target"),
    badgePkg: document.getElementById("badge-pkg"),
    badgePkgVar: document.getElementById("badge-pkg-var"),
    badgeCounts: document.getElementById("badge-counts"),
    selColor: document.getElementById("sel-color"),
    selMode: document.getElementById("sel-mode"),
    inpSearch: document.getElementById("inp-search"),
    searchCount: document.getElementById("search-count"),
    btnClearSearch: document.getElementById("btn-clear-search"),
    btnViewPhys: document.getElementById("btn-view-phys"),
    btnViewTable: document.getElementById("btn-view-table"),
    badgeTableCnt: document.getElementById("badge-table-cnt"),
    btnCw: document.getElementById("btn-cw"),
    btnZoomOut: document.getElementById("btn-zoom-out"),
    btnZoomIn: document.getElementById("btn-zoom-in"),
    btnTheme: document.getElementById("btn-theme"),
    btnReset: document.getElementById("btn-reset"),
    btnExportSvg: document.getElementById("btn-export-svg"),
    btnExportCsv: document.getElementById("btn-export-csv"),
    sidebar: document.getElementById("sidebar"),
    sidebarTabs: document.getElementById("sidebar-tabs"),
    sidebarBody: document.getElementById("sidebar-body"),
    btnCollapseSidebar: document.getElementById("btn-collapse-sidebar"),
    filterBanner: document.getElementById("filter-banner"),
    filterLabel: document.getElementById("filter-label"),
    btnClearFilter: document.getElementById("btn-clear-filter"),
    physPane: document.getElementById("phys-pane"),
    tablePane: document.getElementById("table-pane"),
    svg: document.getElementById("pinmux-svg"),
    viewport: document.getElementById("viewport"),
    zoomBadge: document.getElementById("zoom-badge"),
    auxStrip: document.getElementById("aux-strip"),
    legendBar: document.getElementById("legend-bar"),
    padTbody: document.getElementById("pad-tbody"),
    drawer: document.getElementById("drawer"),
    drawerHeroBar: document.getElementById("drawer-hero-bar"),
    drawerBall: document.getElementById("drawer-ball"),
    drawerTitle: document.getElementById("drawer-title"),
    drawerSub: document.getElementById("drawer-sub"),
    drawerBody: document.getElementById("drawer-body"),
    btnCopyPad: document.getElementById("btn-copy-pad"),
    btnCloseDrawer: document.getElementById("btn-close-drawer"),
    tooltip: document.getElementById("tooltip")
  };

  function initHeader() {
    const meta = DATA.meta || {};
    const c = meta.counts || {};
    document.title = (meta.chip_name || "pinmux") + " - pinmux_gen Viewer";
    dom.chipName.textContent = meta.chip_name || "soc_top";
    dom.badgeTarget.textContent = (meta.target || "asic").toUpperCase();
    dom.badgePkg.textContent = (meta.pkg_style || "wire_bond_single").toUpperCase();
    if (dom.badgePkgVar) {
      if (meta.pkg_variant) {
        dom.badgePkgVar.textContent = String(meta.pkg_variant).toUpperCase();
        dom.badgePkgVar.classList.remove("hidden");
      } else {
        dom.badgePkgVar.classList.add("hidden");
      }
    }
    dom.badgeCounts.textContent = (c.total || PADS.length) + " PADS";
    if (meta.pkg_style === "flip_chip") {
      dom.btnCw.classList.add("hidden");
    }

    clearNode(dom.selMode);
    for (const m of (DATA.modes || [])) {
      const opt = el("option", "", m.label);
      opt.value = m.id;
      if (m.id === state.mode) opt.selected = true;
      dom.selMode.appendChild(opt);
    }

    // Populate sidebar tab count micro-badges
    const ipMap = computeIpMap();
    const specialUnique = new Set();
    for (const [, list] of computeSpecialGroups()) {
      for (const nm of list) specialUnique.add(nm);
    }
    const counts = {
      banks: (DATA.banks || []).length,
      domains: (DATA.domains || []).length,
      ips: ipMap.size,
      inmux: (DATA.in_muxes || []).length,
      special: specialUnique.size
    };
    for (const span of dom.sidebarTabs.querySelectorAll(".tab-count[data-cnt]")) {
      const key = span.dataset.cnt;
      if (Object.prototype.hasOwnProperty.call(counts, key)) {
        span.textContent = String(counts[key]);
      }
    }
  }

  // ---- Smooth Camera Animation ----
  function cancelAnim() {
    if (state.animId !== null) {
      cancelAnimationFrame(state.animId);
      state.animId = null;
    }
  }

  function animateTo(targetTx, targetTy, targetScale) {
    cancelAnim();
    const startTx = state.tx;
    const startTy = state.ty;
    const startScale = state.scale;
    const dur = 180;
    const t0 = performance.now();

    function step(now) {
      const raw = Math.min(1, (now - t0) / dur);
      const ease = 1 - Math.pow(1 - raw, 3);
      state.tx = startTx + (targetTx - startTx) * ease;
      state.ty = startTy + (targetTy - startTy) * ease;
      state.scale = startScale + (targetScale - startScale) * ease;
      applyTransform();
      if (raw < 1) {
        state.animId = requestAnimationFrame(step);
      } else {
        state.animId = null;
      }
    }
    state.animId = requestAnimationFrame(step);
  }

  function zoomByCenter(factor) {
    cancelAnim();
    const rect = dom.svg.getBoundingClientRect();
    const cx = Math.max(rect.width || 900, 200) / 2;
    const cy = Math.max(rect.height || 640, 200) / 2;
    const ns = Math.min(6, Math.max(0.1, state.scale * factor));
    const ratio = ns / state.scale;
    state.tx = cx - (cx - state.tx) * ratio;
    state.ty = cy - (cy - state.ty) * ratio;
    state.scale = ns;
    applyTransform();
  }

  function focusPadNames(names) {
    if (state.view !== "phys" || !names || !names.length) return;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    let hit = 0;
    for (const nm of names) {
      const c = state.padCoords.get(nm);
      if (!c) continue;
      minX = Math.min(minX, c.x);
      maxX = Math.max(maxX, c.x + c.w);
      minY = Math.min(minY, c.y);
      maxY = Math.max(maxY, c.y + c.h);
      hit += 1;
    }
    if (!hit) return;
    const rect = dom.svg.getBoundingClientRect();
    const vw = Math.max(rect.width || 900, 200);
    const vh = Math.max(rect.height || 640, 200);
    const pad = 96;
    const bw = Math.max(maxX - minX, 80);
    const bh = Math.max(maxY - minY, 80);
    const s = Math.min(2.2, Math.max(0.2, Math.min((vw - pad * 2) / bw, (vh - pad * 2) / bh)));
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    animateTo(vw / 2 - cx * s, vh / 2 - cy * s, s);
  }

  // ---- Sidebar ----
  function setFilter(label, padNames, inmuxObj) {
    const activating = !(state.filter && state.filter.label === label);
    if (!activating) {
      state.filter = null;
    } else {
      state.filter = { label, padSet: new Set(padNames), inmux: inmuxObj || null };
    }
    refreshAll();
    if (activating && padNames.length) focusPadNames(padNames);
  }

  function renderSidebar() {
    clearNode(dom.sidebarBody);
    if (state.filter) {
      dom.filterBanner.classList.remove("hidden");
      dom.filterLabel.textContent = state.filter.label + " (" + state.filter.padSet.size + ")";
    } else {
      dom.filterBanner.classList.add("hidden");
    }

    const tab = state.sidebarTab;
    if (tab === "banks") {
      for (const b of (DATA.banks || [])) {
        const pads = PADS.filter((p) => p.io_bank === b.name).map((p) => p.pad_name);
        const card = el("div", "idx-card" + (state.filter && state.filter.label === "Bank: " + b.name ? " active" : ""));
        const row = el("div", "idx-row");
        const title = el("span", "idx-title");
        const sw = el("span", "swatch");
        sw.style.background = colorMaps.io_bank.get(b.name) || "#38bdf8";
        title.appendChild(sw);
        title.appendChild(document.createTextNode(b.name));
        row.appendChild(title);
        row.appendChild(el("span", "pill pill-muted", b.nominal_voltage));
        card.appendChild(row);

        const pocTxt = (b.poc_nets || []).map((n) => n.net_name + "(" + n.sink_count + ")").join(", ") || "no POC";
        const vselTxt = b.vsel_ctrl ? (" | VSEL=" + b.vsel_ctrl) : "";
        card.appendChild(el("div", "idx-sub", b.io_vdd + "/" + b.io_vss + " | " + pocTxt + vselTxt));

        const ssoTxt = b.sso_limit !== null ? ("SSO " + b.out_hs_cnt + "/" + b.sso_limit + " (" + b.pg_pairs + " pairs)") : ("Out/HS " + b.out_hs_cnt);
        card.appendChild(el("div", "idx-sub", ssoTxt));
        if (b.sso_warn || (b.sso_limit !== null && b.sso_limit > 0)) {
          const bar = el("div", "sso-bar");
          const fill = el("div", "sso-fill" + (b.sso_warn ? " warn" : ""));
          const pct = (b.sso_limit === 0 && b.out_hs_cnt > 0)
            ? 100
            : Math.min(100, Math.round((b.out_hs_cnt / Math.max(b.sso_limit || 1, 1)) * 100));
          fill.style.width = pct + "%";
          bar.appendChild(fill);
          card.appendChild(bar);
        }
        card.addEventListener("click", () => setFilter("Bank: " + b.name, pads));
        dom.sidebarBody.appendChild(card);
      }
    } else if (tab === "domains") {
      for (const d of (DATA.domains || [])) {
        const pads = PADS.filter((p) => p.power_domain === d.name).map((p) => p.pad_name);
        const card = el("div", "idx-card" + (state.filter && state.filter.label === "Domain: " + d.name ? " active" : ""));
        const row = el("div", "idx-row");
        row.appendChild(el("span", "idx-title", d.name + " (" + d.pad_count + ")"));
        row.appendChild(el("span", "pill " + (d.is_aon ? "pill-accent" : ""), d.is_aon ? "AON" : "SW"));
        card.appendChild(row);
        card.appendChild(el("div", "idx-sub", "UPF: " + d.upf_domain + " | CSR: " + (d.csr_groups || []).join(",")));
        if (d.save_port || (d.iso_signals && d.iso_signals.length)) {
          card.appendChild(el("div", "idx-sub", "save=" + (d.save_port || "-") + " iso=" + ((d.iso_signals || []).join(",") || "-")));
        }
        card.addEventListener("click", () => setFilter("Domain: " + d.name, pads));
        dom.sidebarBody.appendChild(card);
      }
    } else if (tab === "ips") {
      const ipMap = computeIpMap();
      for (const ip of Array.from(ipMap.keys()).sort()) {
        const info = ipMap.get(ip);
        const card = el("div", "idx-card" + (state.filter && state.filter.label === "IP: " + ip ? " active" : ""));
        const row = el("div", "idx-row");
        row.appendChild(el("span", "idx-title", ip));
        row.appendChild(el("span", "pill pill-muted", info.sigs.size + " sig / " + info.pads.size + " pad"));
        card.appendChild(row);
        card.addEventListener("click", () => setFilter("IP: " + ip, Array.from(info.pads)));
        dom.sidebarBody.appendChild(card);
      }
    } else if (tab === "inmux") {
      if (!(DATA.in_muxes || []).length) {
        const empty = el("div", "idx-card");
        empty.appendChild(el("div", "idx-sub", "No multi-source IN_MUX signals."));
        dom.sidebarBody.appendChild(empty);
      }
      for (const im of (DATA.in_muxes || [])) {
        const pads = im.sources.map((s) => s.pad_name);
        const card = el("div", "idx-card" + (state.filter && state.filter.label === "IN_MUX: " + im.signal ? " active" : ""));
        const row = el("div", "idx-row");
        row.appendChild(el("span", "idx-title", im.signal));
        row.appendChild(el("span", "pill pill-accent", im.mode));
        card.appendChild(row);
        card.appendChild(el("div", "idx-sub", "Idle=" + im.idle_val + " | " + (im.reg_name || "PRI_ORDER") + " | " + pads.length + " srcs"));
        card.addEventListener("click", () => setFilter("IN_MUX: " + im.signal, pads, im));
        dom.sidebarBody.appendChild(card);
      }
    } else if (tab === "special") {
      for (const [label, list] of computeSpecialGroups()) {
        const card = el("div", "idx-card" + (state.filter && state.filter.label === "Special: " + label ? " active" : ""));
        const row = el("div", "idx-row");
        row.appendChild(el("span", "idx-title", label));
        row.appendChild(el("span", "pill pill-muted", String(list.length)));
        card.appendChild(row);
        card.addEventListener("click", () => setFilter("Special: " + label, list));
        dom.sidebarBody.appendChild(card);
      }
    }
  }

  // ---- Floating Legend ----
  function renderLegend() {
    clearNode(dom.legendBar);
    for (const [k, info] of getLegendEntries()) {
      const item = el("div", "legend-item" + (state.legendKey === k ? " active" : ""));
      const sw = el("span", "swatch");
      sw.style.background = info.color;
      item.appendChild(sw);
      item.appendChild(document.createTextNode(k + " (" + info.count + ")"));
      item.addEventListener("click", () => {
        state.legendKey = state.legendKey === k ? null : k;
        refreshAll();
      });
      dom.legendBar.appendChild(item);
    }
  }

  // ---- SVG Physical Renderer ----
  function applyTransform() {
    dom.viewport.setAttribute(
      "transform",
      "translate(" + state.tx.toFixed(1) + "," + state.ty.toFixed(1) + ") scale(" + state.scale.toFixed(4) + ")"
    );
    const hideLabels = state.scale < 0.52 && PADS.length > 100;
    dom.viewport.classList.toggle("lod-low", hideLabels);
    if (dom.zoomBadge) dom.zoomBadge.textContent = Math.round(state.scale * 100) + "%";
  }

  function resetView() {
    cancelAnim();
    const rect = dom.svg.getBoundingClientRect();
    const vw = Math.max(rect.width || 900, 200);
    const vh = Math.max(rect.height || 640, 200);
    const b = state.bounds;
    const pad = 40;
    const s = Math.min((vw - pad * 2) / Math.max(b.w, 1), (vh - pad * 2) / Math.max(b.h, 1), 1.8);
    state.scale = Math.max(0.12, s);
    state.tx = (vw - b.w * state.scale) / 2 - b.x * state.scale;
    state.ty = (vh - b.h * state.scale) / 2 - b.y * state.scale;
    applyTransform();
  }

  function makePadGroup(p, x, y, w, h, side, matchedSet, padWForBall) {
    const g = svgEl("g", { class: "pad-node", "data-pad": p.pad_name });
    if (matchedSet && !matchedSet.has(p.pad_name)) g.classList.add("dimmed");
    if (state.selectedPad === p.pad_name) g.classList.add("selected");

    const col = padColor(p);
    let shape;
    if (p.pad_kind === "BREAKER") {
      shape = svgEl("rect", {
        class: "pad-shape", x: x, y: y, width: w, height: h,
        fill: "#d97706", "fill-opacity": 0.88, stroke: "var(--stage-bg)", "stroke-width": 1.2, rx: 1.5
      });
    } else if (p.pad_kind === "POC") {
      const cx = x + w / 2;
      const cy = y + h / 2;
      const pts = cx + "," + y + " " + (x + w) + "," + cy + " " + cx + "," + (y + h) + " " + x + "," + cy;
      shape = svgEl("polygon", {
        class: "pad-shape", points: pts,
        fill: col, "fill-opacity": 0.88, stroke: "var(--stage-bg)", "stroke-width": 1.2
      });
    } else if (p.is_nc) {
      shape = svgEl("rect", {
        class: "pad-shape", x: x, y: y, width: w, height: h,
        fill: "#64748b", "fill-opacity": 0.24, stroke: col, "stroke-width": 1.3,
        "stroke-dasharray": "3 2", rx: 2
      });
    } else {
      shape = svgEl("rect", {
        class: "pad-shape", x: x, y: y, width: w, height: h,
        fill: col, "fill-opacity": 0.86, stroke: "var(--stage-bg)", "stroke-width": 1.2, rx: 2
      });
    }
    g.appendChild(shape);

    if (p.pad_kind === "PG") {
      g.appendChild(svgEl("rect", {
        x: x, y: y, width: w, height: h, fill: "url(#pat-pg)", "pointer-events": "none", rx: 2
      }));
    }

    const cx = x + w / 2;
    const cy = y + h / 2;

    if (padWForBall >= 14 && PADS.length <= 160 && p.ball_no && !p.is_nc && p.pad_kind !== "CORNER" && p.pad_kind !== "BREAKER" && p.pad_kind !== "POC") {
      const bLbl = svgEl("text", {
        class: "pad-ball-label pad-label-detail",
        x: cx, y: cy + 2.5, "text-anchor": "middle", "font-size": 7
      });
      bLbl.textContent = p.ball_no.length > 4 ? p.ball_no.slice(0, 4) : p.ball_no;
      g.appendChild(bLbl);
    }

    const lbl = svgEl("text", { class: "pad-label pad-label-detail", "font-size": 9 });
    lbl.textContent = p.pad_name;
    if (side === "N") {
      lbl.setAttribute("x", String(cx));
      lbl.setAttribute("y", String(y - 5));
      lbl.setAttribute("transform", "rotate(-55," + cx + "," + (y - 5) + ")");
    } else if (side === "S") {
      lbl.setAttribute("x", String(cx));
      lbl.setAttribute("y", String(y + h + 11));
      lbl.setAttribute("transform", "rotate(55," + cx + "," + (y + h + 11) + ")");
    } else if (side === "E") {
      lbl.setAttribute("x", String(x + w + 6));
      lbl.setAttribute("y", String(cy + 3));
    } else if (side === "W") {
      lbl.setAttribute("x", String(x - 6));
      lbl.setAttribute("y", String(cy + 3));
      lbl.setAttribute("text-anchor", "end");
    } else {
      lbl.setAttribute("x", String(cx));
      lbl.setAttribute("y", String(cy + 3));
      lbl.setAttribute("text-anchor", "middle");
    }
    g.appendChild(lbl);
    state.padCoords.set(p.pad_name, { cx, cy, x, y, w, h, side });
    return g;
  }

  function renderWireBond(matchedSet) {
    dom.auxStrip.classList.add("hidden");
    const isStaggered = (DATA.meta && DATA.meta.pkg_style) === "wire_bond_staggered";
    const corners = { NW: null, NE: null, SE: null, SW: null };
    const sides = { N: [], E: [], S: [], W: [] };
    for (const p of PADS) {
      if (p.pad_kind === "CORNER" && Object.prototype.hasOwnProperty.call(corners, p.side)) {
        corners[p.side] = p;
      } else if (Object.prototype.hasOwnProperty.call(sides, p.side)) {
        sides[p.side].push(p);
      }
    }

    const orderSide = (arr, reverseForCw) => {
      const copy = arr.slice().sort((a, b) => a.ring_order - b.ring_order);
      const rev = state.cw ? reverseForCw : !reverseForCw;
      return rev ? copy.reverse() : copy;
    };
    sides.N = orderSide(sides.N, false);
    sides.E = orderSide(sides.E, false);
    sides.S = orderSide(sides.S, true);
    sides.W = orderSide(sides.W, true);

    const pitch = PADS.length > 160 ? 15 : 23;
    const padW = PADS.length > 160 ? 11 : 16;
    const padD = 22;
    const ringGap = isStaggered ? 26 : 0;
    const cornerSz = 26;
    const fingerGap = 10;
    const margin = 128;

    const maxH = Math.max(sides.N.length, sides.S.length, 6);
    const maxV = Math.max(sides.E.length, sides.W.length, 6);
    const spanW = Math.max(maxH * pitch + 44, 280);
    const spanH = Math.max(maxV * pitch + 44, 220);
    const dieX = margin + cornerSz + padD + ringGap + fingerGap;
    const dieY = margin + cornerSz + padD + ringGap + fingerGap;

    // Outer package outline & Staggered guide rings
    const outPad = padD + ringGap + fingerGap + 8;
    dom.viewport.appendChild(svgEl("rect", {
      class: "die-outer",
      x: dieX - outPad, y: dieY - outPad,
      width: spanW + outPad * 2, height: spanH + outPad * 2
    }));

    if (isStaggered) {
      const inOff = fingerGap + padD / 2;
      const outOff = fingerGap + ringGap + padD / 2;
      dom.viewport.appendChild(svgEl("rect", {
        class: "stagger-guide", x: dieX - inOff, y: dieY - inOff,
        width: spanW + inOff * 2, height: spanH + inOff * 2, rx: 6
      }));
      dom.viewport.appendChild(svgEl("rect", {
        class: "stagger-guide", x: dieX - outOff, y: dieY - outOff,
        width: spanW + outOff * 2, height: spanH + outOff * 2, rx: 8
      }));
    }

    // Inner Silicon Die Core
    dom.viewport.appendChild(svgEl("rect", { class: "die-rect", x: dieX, y: dieY, width: spanW, height: spanH }));

    // 4-corner alignment crosshairs
    const chOff = 14, chLen = 5;
    for (const [cx, cy] of [
      [dieX + spanW - chOff, dieY + chOff],
      [dieX + spanW - chOff, dieY + spanH - chOff],
      [dieX + chOff, dieY + spanH - chOff]
    ]) {
      dom.viewport.appendChild(svgEl("line", { class: "die-crosshair", x1: cx - chLen, y1: cy, x2: cx + chLen, y2: cy }));
      dom.viewport.appendChild(svgEl("line", { class: "die-crosshair", x1: cx, y1: cy - chLen, x2: cx, y2: cy + chLen }));
    }

    // NW Corner Circular Pin-1 Dimple (Concentric IC Marking)
    const p1x = dieX + 18;
    const p1y = dieY + 18;
    dom.viewport.appendChild(svgEl("circle", { class: "pin1-ring", cx: p1x, cy: p1y, r: 6 }));
    dom.viewport.appendChild(svgEl("circle", { class: "pin1-dot", cx: p1x, cy: p1y, r: 2.5 }));

    // Center IC Laser Marking
    const meta = DATA.meta || {};
    const c = meta.counts || {};
    const midX = dieX + spanW / 2;
    const midY = dieY + spanH / 2;
    const title = svgEl("text", { class: "die-title", x: midX, y: midY - 12, "font-size": 19 });
    title.textContent = (meta.chip_name || "SOC").toUpperCase();
    dom.viewport.appendChild(title);

    const sub1 = svgEl("text", { class: "die-sub", x: midX, y: midY + 7, "font-size": 10.5 });
    sub1.textContent = (meta.target || "asic").toUpperCase() + " \u00b7 " + (meta.pkg_style || "wire_bond_single").toUpperCase();
    dom.viewport.appendChild(sub1);

    const sub2 = svgEl("text", { class: "die-sub", x: midX, y: midY + 23, "font-size": 9.5 });
    sub2.textContent =
      (c.total || PADS.length) + " PADS \u00b7 " + (c.signal || 0) + " SIG \u00b7 " +
      (c.pg || 0) + " PG \u00b7 " + (c.nc || 0) + " NC";
    dom.viewport.appendChild(sub2);

    // Mode status line below center laser marking (keeps S-edge clear)
    const activeModeObj = (DATA.modes || []).find((m) => m.id === state.mode);
    const modeTxt = "MODE: " + (activeModeObj ? activeModeObj.label : state.mode) + "  \u00b7  COLOR: " + state.colorBy;
    const modeLbl = svgEl("text", { class: "die-mode-bar", x: midX, y: midY + 42, "font-size": 9 });
    modeLbl.textContent = modeTxt;
    dom.viewport.appendChild(modeLbl);

    // Corners
    const cOff = fingerGap + padD + ringGap;
    const cPos = {
      NW: [dieX - cOff - cornerSz, dieY - cOff - cornerSz],
      NE: [dieX + spanW + cOff, dieY - cOff - cornerSz],
      SE: [dieX + spanW + cOff, dieY + spanH + cOff],
      SW: [dieX - cOff - cornerSz, dieY + spanH + cOff]
    };
    for (const [ck, p] of Object.entries(corners)) {
      if (p) dom.viewport.appendChild(makePadGroup(p, cPos[ck][0], cPos[ck][1], cornerSz, cornerSz, ck, matchedSet, 0));
    }

    // Sides + Bond Fingers
    const placeSide = (list, side) => {
      const n = list.length;
      if (!n) return;
      const step = (side === "N" || side === "S" ? spanW - 40 : spanH - 40) / Math.max(n, 1);
      for (let i = 0; i < n; i += 1) {
        const p = list[i];
        const isInner = isStaggered && p.ring_row === "INNER";
        const rOff = isInner ? 0 : ringGap;
        let x, y, w, h, fx1, fy1, fx2, fy2;
        if (side === "N") {
          x = dieX + 20 + i * step + (step - padW) / 2;
          y = dieY - fingerGap - padD - rOff;
          w = padW; h = padD;
          fx1 = x + w / 2; fy1 = y + h; fx2 = fx1; fy2 = dieY;
        } else if (side === "S") {
          x = dieX + 20 + i * step + (step - padW) / 2;
          y = dieY + spanH + fingerGap + rOff;
          w = padW; h = padD;
          fx1 = x + w / 2; fy1 = y; fx2 = fx1; fy2 = dieY + spanH;
        } else if (side === "E") {
          x = dieX + spanW + fingerGap + rOff;
          y = dieY + 20 + i * step + (step - padW) / 2;
          w = padD; h = padW;
          fx1 = x; fy1 = y + h / 2; fx2 = dieX + spanW; fy2 = fy1;
        } else {
          x = dieX - fingerGap - padD - rOff;
          y = dieY + 20 + i * step + (step - padW) / 2;
          w = padD; h = padW;
          fx1 = x + w; fy1 = y + h / 2; fx2 = dieX; fy2 = fy1;
        }
        dom.viewport.appendChild(svgEl("line", { class: "bond-finger", x1: fx1, y1: fy1, x2: fx2, y2: fy2 }));
        dom.viewport.appendChild(makePadGroup(p, x, y, w, h, side, matchedSet, padW));
      }
    };
    placeSide(sides.N, "N");
    placeSide(sides.E, "E");
    placeSide(sides.S, "S");
    placeSide(sides.W, "W");

    // Inner-edge Bank Color Strips inside Die (zero overlap with outer labels)
    if (state.colorBy === "io_bank") {
      const drawInnerBankStrips = (list, side) => {
        const runs = [];
        let cur = null;
        for (const p of list) {
          if (!p.io_bank || p.pad_kind === "BREAKER") {
            cur = null;
            continue;
          }
          if (!cur || cur.bank !== p.io_bank) {
            cur = { bank: p.io_bank, pads: [p] };
            runs.push(cur);
          } else {
            cur.pads.push(p);
          }
        }
        const inset = 5;
        const barT = 4;
        for (const r of runs) {
          const first = state.padCoords.get(r.pads[0].pad_name);
          const last = state.padCoords.get(r.pads[r.pads.length - 1].pad_name);
          if (!first || !last) continue;
          const bCol = colorMaps.io_bank.get(r.bank) || "#38bdf8";
          const bInfo = BANK_BY_NAME.get(r.bank);
          const lblTxt = bInfo && bInfo.nominal_voltage ? (r.bank + " \u00b7 " + bInfo.nominal_voltage) : r.bank;
          if (side === "N") {
            const x1 = Math.max(dieX + 28, Math.min(first.x, last.x));
            const x2 = Math.min(dieX + spanW - 14, Math.max(first.x + first.w, last.x + last.w));
            if (x2 <= x1 + 4) continue;
            dom.viewport.appendChild(svgEl("rect", {
              class: "bank-strip", x: x1, y: dieY + inset, width: x2 - x1, height: barT,
              rx: 2, fill: bCol, "fill-opacity": 0.85
            }));
            if (x2 - x1 >= 34) {
              const t = svgEl("text", {
                class: "bank-strip-lbl pad-label-detail", x: (x1 + x2) / 2, y: dieY + inset + barT + 10, "text-anchor": "middle"
              });
              t.textContent = lblTxt;
              dom.viewport.appendChild(t);
            }
          } else if (side === "S") {
            const x1 = Math.max(dieX + 14, Math.min(first.x, last.x));
            const x2 = Math.min(dieX + spanW - 14, Math.max(first.x + first.w, last.x + last.w));
            if (x2 <= x1 + 4) continue;
            dom.viewport.appendChild(svgEl("rect", {
              class: "bank-strip", x: x1, y: dieY + spanH - inset - barT, width: x2 - x1, height: barT,
              rx: 2, fill: bCol, "fill-opacity": 0.85
            }));
            if (x2 - x1 >= 34) {
              const t = svgEl("text", {
                class: "bank-strip-lbl pad-label-detail", x: (x1 + x2) / 2, y: dieY + spanH - inset - barT - 4, "text-anchor": "middle"
              });
              t.textContent = lblTxt;
              dom.viewport.appendChild(t);
            }
          } else if (side === "E") {
            const y1 = Math.max(dieY + 14, Math.min(first.y, last.y));
            const y2 = Math.min(dieY + spanH - 14, Math.max(first.y + first.h, last.y + last.h));
            if (y2 <= y1 + 4) continue;
            dom.viewport.appendChild(svgEl("rect", {
              class: "bank-strip", x: dieX + spanW - inset - barT, y: y1, width: barT, height: y2 - y1,
              rx: 2, fill: bCol, "fill-opacity": 0.85
            }));
            if (y2 - y1 >= 34) {
              const tx = dieX + spanW - inset - barT - 7;
              const ty = (y1 + y2) / 2;
              const t = svgEl("text", {
                class: "bank-strip-lbl pad-label-detail", x: tx, y: ty,
                transform: "rotate(-90," + tx + "," + ty + ")", "text-anchor": "middle"
              });
              t.textContent = lblTxt;
              dom.viewport.appendChild(t);
            }
          } else if (side === "W") {
            const y1 = Math.max(dieY + 28, Math.min(first.y, last.y));
            const y2 = Math.min(dieY + spanH - 14, Math.max(first.y + first.h, last.y + last.h));
            if (y2 <= y1 + 4) continue;
            dom.viewport.appendChild(svgEl("rect", {
              class: "bank-strip", x: dieX + inset, y: y1, width: barT, height: y2 - y1,
              rx: 2, fill: bCol, "fill-opacity": 0.85
            }));
            if (y2 - y1 >= 34) {
              const tx = dieX + inset + barT + 9;
              const ty = (y1 + y2) / 2;
              const t = svgEl("text", {
                class: "bank-strip-lbl pad-label-detail", x: tx, y: ty,
                transform: "rotate(90," + tx + "," + ty + ")", "text-anchor": "middle"
              });
              t.textContent = lblTxt;
              dom.viewport.appendChild(t);
            }
          }
        }
      };
      drawInnerBankStrips(sides.N, "N");
      drawInnerBankStrips(sides.E, "E");
      drawInnerBankStrips(sides.S, "S");
      drawInnerBankStrips(sides.W, "W");
    }

    // Diff pair outward arcs anchored at pad outer edge midpoints
    for (const dp of (DATA.diff_pairs || [])) {
      if (dp.pads.length !== 2) continue;
      const c0 = state.padCoords.get(dp.pads[0]);
      const c1 = state.padCoords.get(dp.pads[1]);
      if (!c0 || !c1) continue;
      let sx = c0.cx, sy = c0.cy, ex = c1.cx, ey = c1.cy;
      if (c0.side === c1.side) {
        if (c0.side === "N") { sy = c0.y; ey = c1.y; }
        else if (c0.side === "S") { sy = c0.y + c0.h; ey = c1.y + c1.h; }
        else if (c0.side === "E") { sx = c0.x + c0.w; ex = c1.x + c1.w; }
        else if (c0.side === "W") { sx = c0.x; ex = c1.x; }
      }
      let qx = (sx + ex) / 2;
      let qy = (sy + ey) / 2;
      if (c0.side === c1.side) {
        if (c0.side === "N") qy -= 22;
        else if (c0.side === "S") qy += 22;
        else if (c0.side === "E") qx += 22;
        else if (c0.side === "W") qx -= 22;
      }
      dom.viewport.appendChild(svgEl("path", {
        class: "diff-arc" + (dp.adjacent ? "" : " warn"),
        "pointer-events": "none",
        d: "M " + sx + " " + sy + " Q " + qx + " " + qy + " " + ex + " " + ey
      }));
    }

    state.bounds = { x: 0, y: 0, w: dieX * 2 + spanW, h: dieY * 2 + spanH };
  }

  function renderFlipChip(matchedSet) {
    const bonded = PADS.filter(
      (p) => !AUX_KINDS.has(p.pad_kind) && Array.isArray(p.bump_coord) && p.bump_coord.length === 2 && !p.is_nc
    );
    const aux = PADS.filter((p) => !bonded.includes(p));

    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const p of bonded) {
      minX = Math.min(minX, p.bump_coord[0]);
      maxX = Math.max(maxX, p.bump_coord[0]);
      minY = Math.min(minY, p.bump_coord[1]);
      maxY = Math.max(maxY, p.bump_coord[1]);
    }
    if (!Number.isFinite(minX)) {
      minX = 0; maxX = 100; minY = 0; maxY = 100;
    }
    const plotW = 860;
    const plotH = 620;
    const padM = 70;

    dom.viewport.appendChild(svgEl("rect", { class: "die-rect", x: padM, y: padM, width: plotW, height: plotH }));
    for (let i = 1; i < 4; i += 1) {
      const gx = padM + (plotW * i) / 4;
      const gy = padM + (plotH * i) / 4;
      dom.viewport.appendChild(svgEl("line", { x1: gx, y1: padM, x2: gx, y2: padM + plotH, stroke: "var(--grid-line)", "stroke-width": 1 }));
      dom.viewport.appendChild(svgEl("line", { x1: padM, y1: gy, x2: padM + plotW, y2: gy, stroke: "var(--grid-line)", "stroke-width": 1 }));
    }

    const r = bonded.length > 200 ? 6 : 9;
    for (const p of bonded) {
      const cx = maxX === minX
        ? padM + plotW / 2
        : padM + 30 + ((p.bump_coord[0] - minX) / (maxX - minX)) * (plotW - 60);
      const cy = maxY === minY
        ? padM + plotH / 2
        : padM + plotH - 30 - ((p.bump_coord[1] - minY) / (maxY - minY)) * (plotH - 60);
      const col = padColor(p);
      const g = svgEl("g", { class: "pad-node", "data-pad": p.pad_name });
      if (matchedSet && !matchedSet.has(p.pad_name)) g.classList.add("dimmed");
      if (state.selectedPad === p.pad_name) g.classList.add("selected");
      g.appendChild(svgEl("circle", {
        class: "pad-shape", cx: cx, cy: cy, r: r, fill: col, "fill-opacity": 0.86,
        stroke: "var(--stage-bg)", "stroke-width": 1.2
      }));
      const lbl = svgEl("text", { class: "pad-label pad-label-detail", x: cx + r + 3, y: cy + 3, "font-size": 8 });
      lbl.textContent = p.pad_name;
      g.appendChild(lbl);
      dom.viewport.appendChild(g);
      state.padCoords.set(p.pad_name, { cx, cy, x: cx - r, y: cy - r, w: r * 2, h: r * 2, side: p.side });
    }

    for (const dp of (DATA.diff_pairs || [])) {
      if (dp.pads.length !== 2) continue;
      const c0 = state.padCoords.get(dp.pads[0]);
      const c1 = state.padCoords.get(dp.pads[1]);
      if (!c0 || !c1) continue;
      dom.viewport.appendChild(svgEl("line", {
        class: "diff-arc" + (dp.adjacent ? "" : " warn"), "pointer-events": "none",
        x1: c0.cx, y1: c0.cy, x2: c1.cx, y2: c1.cy
      }));
    }

    clearNode(dom.auxStrip);
    if (aux.length) {
      dom.auxStrip.classList.remove("hidden");
      dom.auxStrip.appendChild(el("span", "pill pill-muted", "Aux / NC (" + aux.length + "):"));
      for (const p of aux) {
        const chip = el(
          "button",
          "aux-chip" + (matchedSet && !matchedSet.has(p.pad_name) ? " dimmed" : "") + (state.selectedPad === p.pad_name ? " selected" : ""),
          p.pad_name + " [" + (p.is_nc ? "NC" : p.pad_kind) + "]"
        );
        chip.type = "button";
        chip.addEventListener("click", () => selectPad(p.pad_name));
        dom.auxStrip.appendChild(chip);
      }
    } else {
      dom.auxStrip.classList.add("hidden");
    }

    state.bounds = { x: 0, y: 0, w: plotW + padM * 2, h: plotH + padM * 2 };
  }

  function renderInMuxOverlay() {
    if (!state.filter || !state.filter.inmux) return;
    const im = state.filter.inmux;
    const pts = [];
    for (const src of im.sources) {
      const c = state.padCoords.get(src.pad_name);
      if (!c) continue;
      pts.push(c);
      const badge = svgEl("circle", { cx: c.cx, cy: c.cy, r: 8, fill: "#ec4899", stroke: "#fff", "stroke-width": 1.2, "pointer-events": "none" });
      const txt = svgEl("text", { x: c.cx, y: c.cy + 3, "text-anchor": "middle", fill: "#fff", "font-size": 9, "font-weight": "700", "pointer-events": "none" });
      txt.textContent = String(src.sel_idx);
      dom.viewport.appendChild(badge);
      dom.viewport.appendChild(txt);
    }
    if (pts.length >= 2) {
      let d = "M " + pts[0].cx + " " + pts[0].cy;
      for (let i = 1; i < pts.length; i += 1) d += " L " + pts[i].cx + " " + pts[i].cy;
      dom.viewport.appendChild(svgEl("path", { class: "inmux-line", d }));
    }
  }

  function renderPhysical(resetNeeded) {
    clearNode(dom.viewport);
    state.padCoords.clear();
    const matchedSet = getMatchedSet();
    if (DATA.meta && DATA.meta.pkg_style === "flip_chip") {
      renderFlipChip(matchedSet);
    } else {
      renderWireBond(matchedSet);
    }
    renderInMuxOverlay();
    if (resetNeeded) resetView();
    else applyTransform();
  }

  // ---- Table View ----
  function getFilteredPads() {
    const matched = getMatchedSet();
    const list = matched ? PADS.filter((p) => matched.has(p.pad_name)) : PADS.slice();
    const key = state.sortKey;
    const mul = state.sortAsc ? 1 : -1;
    list.sort((a, b) => {
      let va, vb;
      if (key === "mode_badge") {
        va = padState(a).badge || ""; vb = padState(b).badge || "";
      } else if (key === "funcs_str") {
        va = (a.funcs || []).map((f) => f.signal).join(",") || a.analog_sig || "";
        vb = (b.funcs || []).map((f) => f.signal).join(",") || b.analog_sig || "";
      } else {
        va = a[key]; vb = b[key];
      }
      if (typeof va === "number" && typeof vb === "number") return (va - vb) * mul;
      if (key === "ball_no") {
        return String(va || "").localeCompare(String(vb || ""), undefined, { numeric: true, sensitivity: "base" }) * mul;
      }
      return String(va || "").localeCompare(String(vb || "")) * mul;
    });
    return list;
  }

  function makeBadgeTd(label, color) {
    const td = el("td");
    const pill = el("span", "cell-badge");
    pill.style.background = hexToRgba(color, 0.16);
    pill.style.borderColor = hexToRgba(color, 0.42);
    const dot = el("span", "badge-dot");
    dot.style.background = color;
    pill.appendChild(dot);
    pill.appendChild(document.createTextNode(label || "-"));
    td.appendChild(pill);
    return td;
  }

  function renderTable() {
    clearNode(dom.padTbody);
    const list = getFilteredPads();
    for (const p of list) {
      const tr = el("tr", state.selectedPad === p.pad_name ? "selected" : "");
      const st = padState(p);
      const funcsStr = (p.funcs || []).map((f) => "F" + f.idx + ":" + f.signal).join(" ") || p.analog_sig || "-";
      tr.appendChild(el("td", "", p.ring_order));
      tr.appendChild(el("td", "", p.pad_name));
      tr.appendChild(el("td", "", p.ball_no || "-"));
      tr.appendChild(makeBadgeTd(p.pad_kind, KIND_COLORS[p.pad_kind] || "#64748b"));
      tr.appendChild(el("td", "", p.side));
      tr.appendChild(el("td", "", p.io_bank));
      tr.appendChild(el("td", "", p.io_voltage));
      tr.appendChild(el("td", "", p.power_domain || "-"));
      tr.appendChild(el("td", "", p.csr_group || "-"));
      tr.appendChild(el("td", "", p.cell_type));
      const badge = st.badge || p.pad_kind;
      tr.appendChild(makeBadgeTd(badge, MODE_COLORS[badge] || "#64748b"));
      tr.appendChild(el("td", "", funcsStr));
      tr.addEventListener("click", () => selectPad(p.pad_name));
      dom.padTbody.appendChild(tr);
    }
  }

  // ---- Frameless Datasheet Drawer ----
  function addKv(grid, k, v) {
    grid.appendChild(el("div", "kv-k", k));
    grid.appendChild(el("div", "kv-v", v === null || v === undefined || v === "" ? "-" : String(v)));
  }

  function statusLampClass(key, val) {
    const s = String(val === null || val === undefined ? "-" : val);
    if (key === "ANA") return s === "1" ? "st-ana" : "st-dim";
    if (key === "ISO") return s === "1" ? "st-warn" : "st-dim";
    if (key === "HOLD") return (s !== "NONE" && s !== "-") ? "st-warn" : "st-dim";
    if (key === "IE") return s === "1" ? "st-on" : "st-dim";
    if (key === "OE") return (s === "1" || s === "DYN" || s === "1(0)" || s === "1(1)") ? "st-on" : "st-dim";
    if (key === "OD") return (s !== "NONE" && s !== "-") ? "st-on" : "st-dim";
    return "st-dim";
  }

  function buildPadSummaryText(p) {
    const st = padState(p);
    const funcs = (p.funcs || []).map((f) => "F" + f.idx + ":" + f.signal).join(" ") || p.analog_sig || "-";
    const csr = p.csr && p.csr.has_csr ? (p.csr.group + " @ " + p.csr.offset_hex) : "none";
    return [
      "Pad: " + p.pad_name + " (Ball " + (p.ball_no || "-") + ", " + p.pad_kind + ")",
      "Location: Side " + p.side + " / Row " + (p.ring_row || "-") + " / #" + p.ring_order,
      "Power: Bank " + p.io_bank + " (" + p.io_voltage + "), Domain " + (p.power_domain || "-"),
      "Cell: " + p.cell_type + " (" + (p.cell_module || "stub") + ")",
      "Mode [" + state.mode + "]: " + (st.badge || "-") + " | IE=" + st.ie + " OE=" + st.oe +
        " PULL=" + st.pull + " DS=" + (st.ds || "-") + " ANA_EN=" + st.ana_en + " HOLD=" + (st.hold || "NONE"),
      "Funcs: " + funcs,
      "CSR: " + csr
    ].join("\n");
  }

  function renderDrawer() {
    if (!state.selectedPad || !PAD_BY_NAME.has(state.selectedPad)) {
      dom.drawer.classList.add("hidden");
      return;
    }
    const p = PAD_BY_NAME.get(state.selectedPad);
    dom.drawer.classList.remove("hidden");
    const col = padColor(p);
    dom.drawerHeroBar.style.background = col;
    dom.drawerBall.textContent = p.ball_no || (p.is_nc ? "NC" : p.pad_kind.slice(0, 3));
    dom.drawerBall.style.borderColor = col;
    dom.drawerTitle.textContent = p.pad_name;
    dom.drawerSub.textContent = p.pad_kind + " \u00b7 " + p.io_bank + " (" + p.io_voltage + ") \u00b7 " + (p.power_domain || "-");
    clearNode(dom.drawerBody);

    // Section: PHYSICAL
    const s1 = el("section", "drawer-section");
    s1.appendChild(el("div", "section-title", "PHYSICAL"));
    const g1 = el("div", "kv-grid");
    addKv(g1, "Side / Row / Order", p.side + " / " + (p.ring_row || "-") + " / #" + p.ring_order);
    if (p.bump_coord) addKv(g1, "Bump Coord", p.bump_coord[0] + ", " + p.bump_coord[1]);
    addKv(g1, "Cell Type / Module", p.cell_type + " (" + (p.cell_module || "stub") + ")");
    addKv(g1, "IBIS Model", p.ibis_model || "-");
    const tags = [];
    if (p.fail_safe) tags.push("Fail-Safe");
    if (p.native_od) tags.push("Native-OD");
    if (p.od_capable && !p.native_od) tags.push("Virtual-OD");
    if (p.strap_sig) tags.push("Strap:" + p.strap_sig);
    if (p.diff_pair) tags.push("Diff:" + p.diff_pair);
    if (p.pad_role && p.dual_pad_partner) tags.push("DualPad:" + p.pad_role + " (" + p.dual_pad_partner + ")");
    if (p.analog_sig) tags.push("Analog:" + p.analog_sig);
    if (tags.length) addKv(g1, "Flags", tags.join(" | "));
    s1.appendChild(g1);
    dom.drawerBody.appendChild(s1);

    // Section: ACTIVE STATE (Flag Strip + Compact 2-Row Attrs)
    const st = padState(p);
    const s2 = el("section", "drawer-section");
    const t2 = el("div", "section-title", "ACTIVE STATE");
    t2.appendChild(el("span", "pill pill-accent", st.badge || state.mode));
    s2.appendChild(t2);

    const flags = el("div", "flag-strip");
    for (const [k, v] of [
      ["IE", st.ie],
      ["OE", st.oe],
      ["ANA", st.ana_en],
      ["ISO", st.in_iso],
      ["HOLD", st.hold || "NONE"],
      ["OD", st.od || "NONE"]
    ]) {
      const lamp = statusLampClass(k, v);
      const fp = el("span", "flag-pill " + lamp);
      fp.appendChild(el("span", "flag-dot"));
      fp.appendChild(document.createTextNode(k + "=" + (v === null || v === undefined ? "-" : v)));
      flags.appendChild(fp);
    }
    s2.appendChild(flags);

    const attrs = el("div", "attr-strip");
    for (const [k, v] of [
      ["PULL", st.pull || "NONE"],
      ["DS", st.ds || "-"],
      ["SMT", st.smt],
      ["SR", st.sr || "-"],
      ["ROLE", st.role || "-"],
      ["FUNC", st.active_func !== null && st.active_func !== undefined ? "F" + st.active_func : "-"]
    ]) {
      const item = el("div", "attr-item");
      item.appendChild(el("span", "attr-k", k));
      item.appendChild(el("span", "attr-v", v));
      attrs.appendChild(item);
    }
    s2.appendChild(attrs);

    if (st.note) s2.appendChild(el("div", "idx-sub", st.note));
    const pills = el("div", "mode-pills");
    for (const m of (DATA.modes || [])) {
      const b = el("button", "mode-pill" + (m.id === state.mode ? " active" : ""), m.id);
      b.type = "button";
      b.addEventListener("click", () => {
        state.mode = m.id;
        dom.selMode.value = m.id;
        if (m.id === "sleep" || m.id.startsWith("dft:") || m.id.startsWith("scen:")) {
          state.colorBy = "mode_state";
          dom.selColor.value = "mode_state";
        }
        state.legendKey = null;
        refreshAll();
      });
      pills.appendChild(b);
    }
    s2.appendChild(pills);
    dom.drawerBody.appendChild(s2);

    // Section: POWER & AON
    const bank = BANK_BY_NAME.get(p.io_bank);
    const s3 = el("section", "drawer-section");
    s3.appendChild(el("div", "section-title", "POWER & AON"));
    const g3 = el("div", "kv-grid");
    if (bank) {
      addKv(g3, "IO Rails", bank.io_vdd + " / " + bank.io_vss + " (" + bank.nominal_voltage + ")");
      addKv(g3, "Core Rails", bank.core_vdd + " / " + bank.core_vss);
      addKv(g3, "Bank POC", (bank.poc_nets || []).map((n) => n.net_name).join(", ") || "-");
      if (bank.vsel_ctrl) addKv(g3, "Bank VSEL", bank.vsel_ctrl);
    }
    addKv(g3, "Power Domain", p.power_domain || "-");
    addKv(g3, "Sleep / Hold_Ctrl", (p.sleep_mode || "NONE") + " / " + (p.hold_ctrl || "-"));
    if (p.aon) {
      const retKind = p.aon.has_hw_hold && !p.aon.emulate_rte ? "HW_RTE" : (p.aon.emulate_rte ? "EMULATE_RTE" : (p.aon.needs_soft_ret ? "SOFT_RET" : "DIRECT"));
      addKv(g3, "AON Stage", (p.aon.needs_aon_stage ? "pinmux_ret_aon" : "none") + " (" + retKind + ")");
      addKv(g3, "Save / ISO", (p.aon.save_port || "-") + " / " + (p.aon.iso_signal || "-"));
    }
    s3.appendChild(g3);
    dom.drawerBody.appendChild(s3);

    // Section: FUNCTIONS
    const s4 = el("section", "drawer-section");
    const t4 = el("div", "section-title", "FUNCTIONS");
    t4.appendChild(el("span", "pill pill-muted", p.is_passthrough ? "Passthrough" : (p.has_mux ? "Muxed" : "None")));
    s4.appendChild(t4);
    if ((p.funcs || []).length) {
      const tbl = el("table", "mini-table");
      const thead = el("thead");
      const hr = el("tr");
      for (const h of ["Idx", "Signal", "IP", "Dir", "Idle", "Flags"]) hr.appendChild(el("th", "", h));
      thead.appendChild(hr);
      tbl.appendChild(thead);
      const tb = el("tbody");
      for (const f of p.funcs) {
        const tr = el("tr", st.active_func === f.idx ? "active-row" : "");
        tr.appendChild(el("td", "", "F" + f.idx));
        const sigTd = el("td");
        if (f.in_mux && INMUX_BY_SIG.has(f.signal)) {
          const sp = el("span", "link-sig", f.signal);
          sp.addEventListener("click", () => {
            const im = INMUX_BY_SIG.get(f.signal);
            setFilter("IN_MUX: " + im.signal, im.sources.map((s) => s.pad_name), im);
          });
          sigTd.appendChild(sp);
        } else {
          sigTd.textContent = f.signal;
        }
        tr.appendChild(sigTd);
        tr.appendChild(el("td", "", f.owner_ip || "-"));
        tr.appendChild(el("td", "", f.dir || "-"));
        tr.appendChild(el("td", "", f.idle_val === null ? "-" : f.idle_val));
        const fl = [];
        if (f.is_clock) fl.push("CLK");
        if (f.is_od) fl.push("OD");
        if (f.in_mux) fl.push("IN_MUX");
        tr.appendChild(el("td", "", fl.join(",") || "-"));
        tb.appendChild(tr);
      }
      tbl.appendChild(tb);
      s4.appendChild(tbl);
    } else {
      s4.appendChild(el("div", "idx-sub", "No digital functional mappings."));
    }
    dom.drawerBody.appendChild(s4);

    // Section: CSR REGISTER
    const s5 = el("section", "drawer-section");
    const csr = p.csr || { has_csr: false, fields: [], reg_width: 32 };
    const t5 = el("div", "section-title", "CSR REGISTER");
    t5.appendChild(el("span", "pill pill-muted", csr.has_csr ? (csr.group + " @ " + csr.offset_hex) : "None"));
    s5.appendChild(t5);
    if (csr.has_csr) {
      const regW = csr.reg_width || 32;
      const bitMap = new Array(regW).fill(null);
      csr.fields.forEach((f, idx) => {
        const fc = PALETTE[idx % PALETTE.length];
        for (let b = f.lsb; b <= f.msb && b < regW; b += 1) {
          bitMap[b] = {
            key: (!f.pruned && b <= f.eff_msb) ? ("F:" + f.name) : ("P:" + f.name),
            field: f,
            color: fc,
            active: !f.pruned && b <= f.eff_msb
          };
        }
      });

      const diag = el("div", "csr-diagram");
      const rowRanges = [];
      const rowStep = regW > 16 ? 16 : regW;
      for (let hi = regW - 1; hi >= 0; hi -= rowStep) {
        rowRanges.push([hi, Math.max(0, hi - rowStep + 1)]);
      }
      for (const [hi, lo] of rowRanges) {
        const span = hi - lo + 1;
        const wrap = el("div", "csr-row-wrap");
        const scale = el("div", "csr-scale");
        scale.style.gridTemplateColumns = "repeat(" + span + ", 1fr)";
        for (let b = hi; b >= lo; b -= 1) {
          scale.appendChild(el("div", "csr-scale-tick", String(b)));
        }
        wrap.appendChild(scale);

        const blocks = el("div", "csr-blocks");
        blocks.style.gridTemplateColumns = "repeat(" + span + ", 1fr)";
        let b = hi;
        while (b >= lo) {
          const info = bitMap[b];
          const segKey = info ? (info.active ? info.key : "PRUNED") : "RSVD";
          let endB = b;
          while (endB - 1 >= lo) {
            const nxt = bitMap[endB - 1];
            const nxtKey = nxt ? (nxt.active ? nxt.key : "PRUNED") : "RSVD";
            if (nxtKey !== segKey) break;
            endB -= 1;
          }
          const len = b - endB + 1;
          const blk = el("div", "csr-block" + (info && info.active ? "" : " pruned"));
          blk.style.gridColumn = "span " + len;
          if (info && info.active) {
            blk.style.background = info.color;
            const pair = CSR_SHORT_NAMES[info.field.name] || [info.field.name.slice(0, 4), ""];
            if (len === 1 && pair[1]) {
              blk.appendChild(el("span", "", pair[0]));
              blk.appendChild(el("span", "csr-block-sub", pair[1]));
            } else {
              blk.textContent = pair[1] ? (pair[0] + "_" + pair[1]) : pair[0];
            }
            blk.title = info.field.name + "[" + info.field.eff_msb + ":" + info.field.lsb + "] = " + info.field.reset_hex;
          } else {
            blk.textContent = len >= 2 ? (segKey === "PRUNED" ? "RO/0" : "RSVD") : "0";
            blk.title = (segKey === "PRUNED" ? "Pruned (RO/0)" : "Reserved") + " [" + b + ":" + endB + "]";
          }
          blocks.appendChild(blk);
          b = endB - 1;
        }
        wrap.appendChild(blocks);
        diag.appendChild(wrap);
      }
      s5.appendChild(diag);

      const tbl = el("table", "mini-table");
      const thead = el("thead");
      const hr = el("tr");
      for (const h of ["Field", "Bits", "Access", "Reset"]) hr.appendChild(el("th", "", h));
      thead.appendChild(hr);
      tbl.appendChild(thead);
      const tb = el("tbody");
      for (const f of csr.fields) {
        const tr = el("tr");
        tr.appendChild(el("td", "", f.name + (f.pruned ? " (pruned)" : "")));
        tr.appendChild(el("td", "", f.pruned ? ("[" + f.msb + ":" + f.lsb + "]") : ("[" + f.eff_msb + ":" + f.lsb + "]")));
        tr.appendChild(el("td", "", f.sw + "/" + f.hw));
        tr.appendChild(el("td", "", f.pruned ? "-" : (f.reset_hex + (f.reset_label ? " (" + f.reset_label + ")" : ""))));
        tb.appendChild(tr);
      }
      tbl.appendChild(tb);
      s5.appendChild(tbl);
    } else {
      s5.appendChild(el("div", "idx-sub", "No CSR register allocated for this pad."));
    }
    dom.drawerBody.appendChild(s5);

    // Section: DFT ROLES
    const s6 = el("section", "drawer-section");
    s6.appendChild(el("div", "section-title", "DFT ROLES"));
    if ((p.dft_rows || []).length) {
      const tbl = el("table", "mini-table");
      const thead = el("thead");
      const hr = el("tr");
      for (const h of ["Mode", "Role", "Signal / Policy", "Override"]) hr.appendChild(el("th", "", h));
      thead.appendChild(hr);
      tbl.appendChild(thead);
      const tb = el("tbody");
      for (const r of p.dft_rows) {
        const tr = el("tr", state.mode === "dft:" + r.mode ? "active-row" : "");
        tr.appendChild(el("td", "", r.mode));
        tr.appendChild(el("td", "", r.role));
        tr.appendChild(el("td", "", r.sig || r.policy || "-"));
        tr.appendChild(el("td", "", r.override || "-"));
        tb.appendChild(tr);
      }
      tbl.appendChild(tb);
      s6.appendChild(tbl);
    } else {
      s6.appendChild(el("div", "idx-sub", "No DFT mode entries."));
    }
    dom.drawerBody.appendChild(s6);
  }

  function selectPad(padName) {
    state.selectedPad = padName;
    refreshAll();
  }

  function refreshAll(resetNeeded) {
    const matched = getMatchedSet();
    const filteredCount = matched ? matched.size : PADS.length;
    dom.searchCount.textContent = matched ? (matched.size + "/" + PADS.length) : "";
    if (dom.badgeTableCnt) dom.badgeTableCnt.textContent = String(filteredCount);
    renderSidebar();
    renderLegend();
    if (state.view === "phys") {
      dom.physPane.classList.remove("hidden");
      dom.tablePane.classList.add("hidden");
      renderPhysical(Boolean(resetNeeded));
    } else {
      dom.physPane.classList.add("hidden");
      dom.tablePane.classList.remove("hidden");
      renderTable();
    }
    renderDrawer();
  }

  // ---- Export Helpers ----
  function downloadBlob(filename, content, mime) {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function csvCell(val) {
    const s = String(val === null || val === undefined ? "" : val);
    return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  }

  function exportCsv() {
    const rows = getFilteredPads();
    const hdr = [
      "Ring_Order", "Pad_Name", "Ball_No", "Pad_Kind", "Side", "IO_Bank", "IO_Voltage",
      "Power_Domain", "CSR_Group", "Cell_Type", "Mode_Badge", "Functions",
      "IE", "OE", "Pull", "DS", "ANA_EN", "Hold"
    ];
    const lines = [hdr.join(",")];
    for (const p of rows) {
      const st = padState(p);
      const fn = (p.funcs || []).map((f) => "F" + f.idx + ":" + f.signal).join(";") || p.analog_sig || "";
      lines.push([
        p.ring_order, p.pad_name, p.ball_no, p.pad_kind, p.side, p.io_bank, p.io_voltage,
        p.power_domain, p.csr_group, p.cell_type, st.badge || "", fn,
        st.ie, st.oe, st.pull, st.ds, st.ana_en, st.hold
      ].map(csvCell).join(","));
    }
    const name = ((DATA.meta && DATA.meta.chip_name) || "pinmux") + "_" + state.mode.replace(/[:/]/g, "_") + ".csv";
    downloadBlob(name, lines.join("\r\n") + "\r\n", "text/csv;charset=utf-8");
  }

  function exportSvg() {
    if (state.view === "table") renderPhysical(false);
    const clone = dom.svg.cloneNode(true);
    const b = state.bounds;
    const isLight = state.theme === "light";
    const entries = getLegendEntries();
    const footerH = 62;
    const totalH = Math.ceil(b.h) + footerH;
    const totalW = Math.ceil(b.w);

    clone.setAttribute("viewBox", b.x + " " + b.y + " " + totalW + " " + totalH);
    clone.setAttribute("width", String(totalW));
    clone.setAttribute("height", String(totalH));
    const vp = clone.querySelector("#viewport");
    if (vp) {
      vp.setAttribute("transform", "");
      vp.classList.remove("lod-low");
    }

    const th = isLight
      ? {
          bg: "#ffffff", dieOuterFill: "#f4f6f9", dieOuterStroke: "#cbd5e1",
          dieFill: "#ffffff", dieStroke: "#94a3b8", dieTitle: "rgba(15,23,42,0.38)", dieSub: "#475569",
          padLbl: "#1e293b", ballLbl: "#ffffff", finger: "#64748b", guide: "#94a3b8",
          accent: "#0284c7", border: "#dde3ec", footerBg: "#f8fafc", footerBorder: "#cbd5e1", gridLine: "#e2e8f0"
        }
      : {
          bg: "#090b0f", dieOuterFill: "#14171e", dieOuterStroke: "#2a3140",
          dieFill: "#12151c", dieStroke: "#343d4f", dieTitle: "rgba(230,235,242,0.42)", dieSub: "#848f9f",
          padLbl: "#d0d8e4", ballLbl: "#090b0f", finger: "#848f9f", guide: "#475569",
          accent: "#38bdf8", border: "#242a36", footerBg: "#14171e", footerBorder: "#242a36", gridLine: "#1a1f2a"
        };

    const style = document.createElementNS(SVG_NS, "style");
    style.textContent =
      ":root{--stage-bg:" + th.bg + ";--accent:" + th.accent + ";--border:" + th.border + ";--grid-line:" + th.gridLine + ";}" +
      "svg{background:" + th.bg + ";}" +
      ".die-outer{fill:" + th.dieOuterFill + ";stroke:" + th.dieOuterStroke + ";stroke-width:1.2px;rx:8px;}" +
      ".die-rect{fill:" + th.dieFill + ";stroke:" + th.dieStroke + ";stroke-width:1.6px;rx:5px;}" +
      ".die-title{font-family:monospace;fill:" + th.dieTitle + ";font-weight:700;text-anchor:middle;letter-spacing:0.06em;}" +
      ".die-sub,.die-mode-bar{font-family:monospace;fill:" + th.dieSub + ";text-anchor:middle;}" +
      ".die-crosshair{stroke:" + th.dieStroke + ";stroke-width:1px;opacity:0.45;}" +
      ".pin1-ring{fill:none;stroke:" + th.dieStroke + ";stroke-width:1.3px;}" +
      ".pin1-dot{fill:" + th.accent + ";}" +
      ".bond-finger{stroke:" + th.finger + ";stroke-width:1px;opacity:0.36;}" +
      ".stagger-guide{fill:none;stroke:" + th.guide + ";stroke-width:1px;stroke-dasharray:4 4;opacity:0.35;}" +
      ".bank-strip-lbl{font-family:monospace;fill:" + th.dieSub + ";font-size:8.5px;}" +
      ".pad-label{font-family:monospace;fill:" + th.padLbl + ";}" +
      ".pad-ball-label{font-family:monospace;fill:" + th.ballLbl + ";font-weight:700;}" +
      ".pad-node.dimmed{opacity:0.14;}" +
      ".diff-arc{fill:none;stroke:" + th.accent + ";stroke-width:1.8px;}" +
      ".diff-arc.warn{stroke:#f59e0b;stroke-dasharray:4 2;}" +
      ".inmux-line{fill:none;stroke:#ec4899;stroke-width:1.6px;stroke-dasharray:4 3;}";
    clone.insertBefore(style, clone.firstChild);

    // Self-contained SVG footer: title + compact vector legend
    const fy = b.y + Math.ceil(b.h);
    const footer = svgEl("g", { class: "export-footer" });
    footer.appendChild(svgEl("rect", {
      x: b.x, y: fy, width: totalW, height: footerH, fill: th.footerBg, stroke: th.footerBorder, "stroke-width": 1
    }));
    const activeModeObj = (DATA.modes || []).find((m) => m.id === state.mode);
    const meta = DATA.meta || {};
    const hdrTxt = svgEl("text", {
      x: b.x + 16, y: fy + 20, "font-family": "monospace", "font-size": 11, "font-weight": "700",
      fill: isLight ? "#0f172a" : "#e6ebf2"
    });
    hdrTxt.textContent =
      (meta.chip_name || "pinmux") + " \u00b7 Mode: " + (activeModeObj ? activeModeObj.label : state.mode) +
      " \u00b7 Color: " + state.colorBy + " \u00b7 " + PADS.length + " pads";
    footer.appendChild(hdrTxt);

    let lx = b.x + 16;
    const ly = fy + 41;
    for (const [k, info] of entries) {
      const label = k + " (" + info.count + ")";
      const itemW = label.length * 6.2 + 24;
      if (lx + itemW > b.x + totalW - 16) break;
      footer.appendChild(svgEl("rect", { x: lx, y: ly - 9, width: 10, height: 10, rx: 2, fill: info.color }));
      const lt = svgEl("text", { x: lx + 14, y: ly, "font-family": "monospace", "font-size": 10, fill: th.dieSub });
      lt.textContent = label;
      footer.appendChild(lt);
      lx += itemW;
    }
    clone.appendChild(footer);

    const xml = new XMLSerializer().serializeToString(clone);
    const name = ((DATA.meta && DATA.meta.chip_name) || "pinmux") + "_" + state.theme + "_ring.svg";
    downloadBlob(name, xml, "image/svg+xml;charset=utf-8");
  }

  // ---- Events, Theme & Keyboard Shortcuts ----
  dom.selColor.addEventListener("change", () => {
    state.colorBy = dom.selColor.value;
    state.legendKey = null;
    refreshAll();
  });
  dom.selMode.addEventListener("change", () => {
    state.mode = dom.selMode.value;
    if (state.mode === "sleep" || state.mode.startsWith("dft:") || state.mode.startsWith("scen:")) {
      state.colorBy = "mode_state";
      dom.selColor.value = "mode_state";
    }
    state.legendKey = null;
    refreshAll();
  });
  dom.inpSearch.addEventListener("input", () => { state.search = dom.inpSearch.value; refreshAll(); });
  dom.btnClearSearch.addEventListener("click", () => { state.search = ""; dom.inpSearch.value = ""; refreshAll(); });
  dom.btnViewPhys.addEventListener("click", () => {
    state.view = "phys"; dom.btnViewPhys.classList.add("active"); dom.btnViewTable.classList.remove("active"); refreshAll(false);
  });
  dom.btnViewTable.addEventListener("click", () => {
    state.view = "table"; dom.btnViewTable.classList.add("active"); dom.btnViewPhys.classList.remove("active"); refreshAll(false);
  });
  dom.btnCw.addEventListener("click", () => {
    state.cw = !state.cw;
    dom.btnCw.textContent = state.cw ? "🔃 CW" : "🔄 CCW";
    refreshAll(false);
  });
  dom.btnZoomIn.addEventListener("click", () => zoomByCenter(1.25));
  dom.btnZoomOut.addEventListener("click", () => zoomByCenter(0.8));
  dom.btnTheme.addEventListener("click", () => {
    state.theme = state.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = state.theme;
    dom.btnTheme.textContent = state.theme === "dark" ? "🌙 Dark" : "☀️ Light";
    refreshAll(false);
  });
  dom.btnReset.addEventListener("click", () => resetView());
  dom.btnExportSvg.addEventListener("click", exportSvg);
  dom.btnExportCsv.addEventListener("click", exportCsv);
  dom.btnClearFilter.addEventListener("click", () => { state.filter = null; refreshAll(); });
  dom.btnCloseDrawer.addEventListener("click", () => { state.selectedPad = null; refreshAll(); });
  dom.btnCollapseSidebar.addEventListener("click", () => {
    dom.sidebar.classList.toggle("collapsed");
  });

  dom.btnCopyPad.addEventListener("click", () => {
    if (!state.selectedPad || !PAD_BY_NAME.has(state.selectedPad)) return;
    const text = buildPadSummaryText(PAD_BY_NAME.get(state.selectedPad));
    const showDone = () => {
      dom.btnCopyPad.textContent = "✅ Copied";
      setTimeout(() => { dom.btnCopyPad.textContent = "📋 Copy"; }, 1200);
    };
    const fallbackCopy = () => {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand("copy"); } catch (_e) { /* ignore */ }
      document.body.removeChild(ta);
      showDone();
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(showDone, fallbackCopy);
    } else {
      fallbackCopy();
    }
  });

  dom.sidebarTabs.addEventListener("click", (ev) => {
    const btn = ev.target.closest(".tab-btn");
    if (!btn) return;
    state.sidebarTab = btn.dataset.tab;
    for (const b of dom.sidebarTabs.querySelectorAll(".tab-btn")) b.classList.toggle("active", b === btn);
    renderSidebar();
  });

  document.querySelector("#pad-table thead").addEventListener("click", (ev) => {
    const th = ev.target.closest("th[data-sort]");
    if (!th) return;
    const k = th.dataset.sort;
    if (state.sortKey === k) state.sortAsc = !state.sortAsc;
    else { state.sortKey = k; state.sortAsc = true; }
    renderTable();
  });

  // Global keyboard shortcuts: /, Esc, ArrowDown, ArrowUp
  window.addEventListener("keydown", (ev) => {
    const tag = (ev.target && ev.target.tagName) ? ev.target.tagName.toUpperCase() : "";
    const inInput = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";
    if (ev.key === "/" && !inInput) {
      ev.preventDefault();
      dom.inpSearch.focus();
      dom.inpSearch.select();
      return;
    }
    if (ev.key === "Escape") {
      if (document.activeElement === dom.inpSearch) {
        dom.inpSearch.blur();
      }
      if (state.selectedPad) {
        state.selectedPad = null;
        refreshAll();
      } else if (state.filter) {
        state.filter = null;
        refreshAll();
      } else if (state.search) {
        state.search = "";
        dom.inpSearch.value = "";
        refreshAll();
      }
      return;
    }
    if (!inInput && state.selectedPad && (ev.key === "ArrowDown" || ev.key === "ArrowUp")) {
      const list = getFilteredPads();
      const idx = list.findIndex((p) => p.pad_name === state.selectedPad);
      if (idx < 0 || !list.length) return;
      ev.preventDefault();
      const nextIdx = ev.key === "ArrowDown"
        ? Math.min(list.length - 1, idx + 1)
        : Math.max(0, idx - 1);
      if (nextIdx !== idx) selectPad(list[nextIdx].pad_name);
    }
  });

  // Single-root SVG delegation (click + hover tooltip)
  dom.svg.addEventListener("click", (ev) => {
    const node = ev.target.closest("[data-pad]");
    if (node) selectPad(node.getAttribute("data-pad"));
  });

  dom.svg.addEventListener("mousemove", (ev) => {
    const node = ev.target.closest("[data-pad]");
    if (!node) {
      dom.tooltip.classList.add("hidden");
      return;
    }
    const p = PAD_BY_NAME.get(node.getAttribute("data-pad"));
    if (!p) return;
    const st = padState(p);
    dom.tooltip.textContent =
      p.pad_name + " | Ball " + (p.ball_no || "-") + " | " + p.io_bank + " | " + (st.badge || p.pad_kind) +
      (st.active_signal ? " (" + st.active_signal + ")" : "");
    dom.tooltip.classList.remove("hidden");
    const tr = dom.tooltip.getBoundingClientRect();
    const left = Math.min(ev.clientX + 14, Math.max(8, window.innerWidth - tr.width - 8));
    const top = Math.min(ev.clientY + 14, Math.max(8, window.innerHeight - tr.height - 8));
    dom.tooltip.style.left = left + "px";
    dom.tooltip.style.top = top + "px";
  });
  dom.svg.addEventListener("mouseleave", () => dom.tooltip.classList.add("hidden"));

  // Wheel zoom around pointer + drag pan + double-click reset
  dom.svg.addEventListener("wheel", (ev) => {
    ev.preventDefault();
    cancelAnim();
    const rect = dom.svg.getBoundingClientRect();
    const mx = ev.clientX - rect.left;
    const my = ev.clientY - rect.top;
    const factor = ev.deltaY < 0 ? 1.14 : 0.88;
    const ns = Math.min(6, Math.max(0.1, state.scale * factor));
    const ratio = ns / state.scale;
    state.tx = mx - (mx - state.tx) * ratio;
    state.ty = my - (my - state.ty) * ratio;
    state.scale = ns;
    applyTransform();
  }, { passive: false });

  let dragging = false, sx = 0, sy = 0, stx = 0, sty = 0;
  dom.svg.addEventListener("mousedown", (ev) => {
    if (ev.button !== 0 || ev.target.closest("[data-pad]")) return;
    cancelAnim();
    dragging = true; sx = ev.clientX; sy = ev.clientY; stx = state.tx; sty = state.ty;
    dom.svg.classList.add("dragging");
  });
  window.addEventListener("mousemove", (ev) => {
    if (!dragging) return;
    state.tx = stx + (ev.clientX - sx);
    state.ty = sty + (ev.clientY - sy);
    applyTransform();
  });
  window.addEventListener("mouseup", () => {
    if (!dragging) return;
    dragging = false;
    dom.svg.classList.remove("dragging");
  });
  dom.svg.addEventListener("dblclick", () => resetView());

  document.documentElement.dataset.theme = state.theme;
  initHeader();
  refreshAll(true);
})();
