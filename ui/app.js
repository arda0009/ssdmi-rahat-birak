(() => {
  "use strict";

  const el = (id) => document.getElementById(id);

  const CAT_META = {
    dev: { label: "Geliştirici", color: "#a78bfa" },
    cache: { label: "Önbellek", color: "#34d399" },
    media: { label: "Medya / ISO", color: "#fbbf24" },
    games: { label: "Oyun / App", color: "#fb7185" },
    system: { label: "Sistem", color: "#64748b" },
    other: { label: "Diğer", color: "#38bdf8" },
  };

  let scanMode = "fast"; // fast | full
  let pollTimer = null;
  let currentSummary = null;
  let currentNode = null;
  let treemapRects = [];
  let donutSlices = [];
  let hoveredSlice = null;

  function fmtBytes(bytes) {
    if (!bytes || bytes <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let val = bytes;
    let i = 0;
    while (val >= 1024 && i < units.length - 1) {
      val /= 1024;
      i++;
    }
    return `${val.toFixed(i >= 2 ? 2 : 0)} ${units[i]}`;
  }

  function escHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(msg) {
    const t = el("toast");
    t.textContent = msg;
    t.classList.remove("hidden");
    clearTimeout(window.__srbToast);
    window.__srbToast = setTimeout(() => t.classList.add("hidden"), 2800);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    return res.json();
  }

  // =========================================================================
  // Görsel Sürücü Halkaları
  // =========================================================================
  async function loadDrives() {
    const data = await api("/api/drives");
    const grid = el("drives-grid");
    if (!data.ok) return;

    const circ = 2 * Math.PI * 18;
    grid.innerHTML = data.drives
      .map((d) => {
        const dash = ((d.percent / 100) * circ).toFixed(1);
        const strokeCol = d.percent >= 85 ? "#fb7185" : d.percent >= 65 ? "#fbbf24" : "#38bdf8";
        return `
        <div class="drive-tile" data-scan-path="${escHtml(d.path)}">
          <div class="drive-ring">
            <svg viewBox="0 0 46 46">
              <circle cx="23" cy="23" r="18" fill="none" stroke="rgba(148,163,184,0.16)" stroke-width="4.5" />
              <circle cx="23" cy="23" r="18" fill="none" stroke="${strokeCol}" stroke-width="4.5" stroke-dasharray="${dash} ${circ.toFixed(1)}" stroke-linecap="round" />
            </svg>
            <span class="drive-ring-pct">%${Math.round(d.percent)}</span>
          </div>
          <div class="drive-meta">
            <div class="drive-title">${escHtml(d.letter)}:\\ ${escHtml(d.label)}</div>
            <div class="drive-sub">${fmtBytes(d.free)} boş / ${fmtBytes(d.total)}</div>
          </div>
          <span class="drive-go">Tara</span>
        </div>`;
      })
      .join("");

    grid.querySelectorAll("[data-scan-path]").forEach((tile) => {
      tile.addEventListener("click", () => startScan(tile.dataset.scanPath));
    });
  }

  async function startScan(path) {
    if (!path) return;
    el("empty-state").classList.add("hidden");
    el("scan-progress-card").classList.remove("hidden");
    el("prog-title").textContent = `${path} (${scanMode === "fast" ? "Hızlı" : "Tam"})`;
    el("prog-path").textContent = path;

    const res = await api("/api/scan/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path, fast_mode: scanMode === "fast" }),
    });
    if (!res.ok) {
      showToast(res.error || "Başlatılamadı.");
      el("scan-progress-card").classList.add("hidden");
      return;
    }
    startPolling();
  }

  function startPolling() {
    clearInterval(pollTimer);
    pollTimer = setInterval(async () => {
      const data = await api("/api/scan/status");
      if (!data.active) {
        clearInterval(pollTimer);
        return;
      }
      const p = data.progress;
      el("prog-path").textContent = p.current_path;
      el("prog-metrics").textContent = `${p.scanned_files.toLocaleString("tr-TR")} dosya • ${fmtBytes(p.total_bytes)} • ${p.elapsed}s`;

      if (p.status === "done" || p.status === "cancelled" || p.status === "error") {
        clearInterval(pollTimer);
        el("scan-progress-card").classList.add("hidden");
        if (p.status === "error") {
          showToast(p.error);
          return;
        }
        await loadFullResults(p.elapsed);
      }
    }, 200);
  }

  // =========================================================================
  // Sonuçlar + Radial Donut Chart
  // =========================================================================
  async function loadFullResults(elapsedSec = null) {
    const sum = await api("/api/summary");
    if (!sum.ok) return;
    currentSummary = sum;

    el("empty-state").classList.add("hidden");
    el("results-workspace").classList.remove("hidden");

    el("kpi-total").textContent = fmtBytes(sum.total_bytes);
    el("kpi-counts").textContent = sum.file_count.toLocaleString("tr-TR");
    el("kpi-bloat").textContent = fmtBytes(sum.dev_cache.reduce((a, b) => a + b.size, 0));
    if (elapsedSec !== null) el("kpi-elapsed").textContent = `${elapsedSec}s`;

    renderDiagnosis(sum);
    renderLargestFiles();
    renderDevCache(sum.dev_cache);
    await loadTreeNode(sum.root);
    await loadHistory(sum.root);
  }

  function drawDonutChart(entries, total) {
    const canvas = el("donut-canvas");
    const ctx = canvas.getContext("2d");
    const cx = canvas.width / 2;
    const cy = canvas.height / 2;
    const outerR = 112;
    const innerR = 72;

    ctx.clearRect(0, 0, canvas.width, canvas.height);
    donutSlices = [];

    let angle = -Math.PI / 2;
    for (const [k, val] of entries) {
      if (val <= 0) continue;
      const sweep = (val / total) * Math.PI * 2;
      const meta = CAT_META[k] || CAT_META.other;
      const isHover = hoveredSlice && hoveredSlice.key === k;
      const rOut = isHover ? outerR + 7 : outerR;

      ctx.beginPath();
      ctx.arc(cx, cy, rOut, angle, angle + sweep - 0.02);
      ctx.arc(cx, cy, innerR, angle + sweep - 0.02, angle, true);
      ctx.closePath();
      ctx.fillStyle = meta.color;
      ctx.fill();

      donutSlices.push({ key: k, label: meta.label, val, start: angle, end: angle + sweep });
      angle += sweep;
    }

    if (hoveredSlice) {
      el("donut-center-label").textContent = hoveredSlice.label.toUpperCase();
      el("donut-center-val").textContent = fmtBytes(hoveredSlice.val);
    } else {
      el("donut-center-label").textContent = "TOPLAM";
      el("donut-center-val").textContent = fmtBytes(total);
    }
  }

  function renderDiagnosis(sum) {
    el("diag-root-label").textContent = sum.root;
    const total = Math.max(1, sum.total_bytes);
    const entries = Object.entries(sum.categories).sort((a, b) => b[1] - a[1]);

    drawDonutChart(entries, total);

    el("cat-stacked-bar").innerHTML = entries
      .map(([k, val]) => {
        const pct = Math.max(1.5, (val / total) * 100);
        const m = CAT_META[k] || CAT_META.other;
        return `<div class="cat-seg" style="width:${pct}%; background:${m.color}"></div>`;
      })
      .join("");

    el("cat-legend").innerHTML = entries
      .map(([k, val]) => {
        const m = CAT_META[k] || CAT_META.other;
        const pct = ((val / total) * 100).toFixed(1);
        return `
        <div class="cat-pill-row">
          <span class="cat-pill-left"><i class="dot" style="background:${m.color}"></i>${m.label}</span>
          <strong>${fmtBytes(val)} <span style="color:var(--muted); font-weight:500">%${pct}</span></strong>
        </div>`;
      })
      .join("");

    const grid = el("insights-grid");
    grid.innerHTML = sum.insights
      .map(
        (ins) => `
      <div class="vtile tone-${ins.tone}" data-jump-tab="${ins.action_tab}">
        <div class="vtile-head">
          <span class="vtile-size">${fmtBytes(ins.bytes)}</span>
          <span class="vtile-pct">%${ins.pct}</span>
        </div>
        <div class="vtile-title">${escHtml(ins.title)}</div>
        <div class="vtile-sub">${escHtml(ins.summary)}</div>
        <div class="vtile-bar"><i style="width:${Math.min(100, ins.pct)}%"></i></div>
      </div>`
      )
      .join("");

    grid.querySelectorAll("[data-jump-tab]").forEach((b) => {
      b.addEventListener("click", () => switchTab(b.dataset.jumpTab));
    });
  }

  // =========================================================================
  // Treemap & Gezgin
  // =========================================================================
  async function loadTreeNode(path) {
    const res = await api(`/api/tree?path=${encodeURIComponent(path)}`);
    if (!res.ok || !res.node) return;
    currentNode = res.node;

    el("tree-node-total").textContent = fmtBytes(currentNode.total_size);
    el("tree-breadcrumbs").innerHTML = currentNode.breadcrumbs
      .map((b, idx) => `${idx > 0 ? "<span style='color:var(--muted)'>/</span>" : ""}<button class="crumb-btn" data-crumb="${escHtml(b.path)}">${escHtml(b.name)}</button>`)
      .join("");

    el("tree-breadcrumbs")
      .querySelectorAll("[data-crumb]")
      .forEach((btn) => btn.addEventListener("click", () => loadTreeNode(btn.dataset.crumb)));

    drawTreemap();
    renderTreeTable();
  }

  function layoutTreemap(items, x, y, w, h) {
    if (!items.length || w <= 2 || h <= 2) return [];
    const total = items.reduce((a, b) => a + b.size, 0);
    if (total <= 0) return [];
    if (items.length === 1) return [{ ...items[0], rx: x, ry: y, rw: w, rh: h }];

    let acc = 0;
    let splitIdx = 1;
    const half = total / 2;
    for (let i = 0; i < items.length - 1; i++) {
      acc += items[i].size;
      splitIdx = i + 1;
      if (acc >= half) break;
    }

    const leftItems = items.slice(0, splitIdx);
    const rightItems = items.slice(splitIdx);
    const ratio = leftItems.reduce((a, b) => a + b.size, 0) / total;

    if (w >= h) {
      const lw = w * ratio;
      return [...layoutTreemap(leftItems, x, y, lw, h), ...layoutTreemap(rightItems, x + lw, y, w - lw, h)];
    }
    const lh = h * ratio;
    return [...layoutTreemap(leftItems, x, y, w, lh), ...layoutTreemap(rightItems, x, y + lh, w, h - lh)];
  }

  function drawTreemap() {
    const canvas = el("treemap-canvas");
    const ctx = canvas.getContext("2d");
    const W = canvas.width;
    const H = canvas.height;
    ctx.clearRect(0, 0, W, H);
    if (!currentNode) return;

    const combined = [...currentNode.children.slice(0, 34), ...currentNode.files.slice(0, 12)].filter((x) => x.size > 0);
    combined.sort((a, b) => b.size - a.size);

    treemapRects = layoutTreemap(combined, 3, 3, W - 6, H - 6);
    for (const r of treemapRects) {
      const catColor = (CAT_META[r.category] || CAT_META.other).color;
      const rw = Math.max(0, r.rw - 3);
      const rh = Math.max(0, r.rh - 3);
      if (rw < 2 || rh < 2) continue;

      ctx.save();
      ctx.beginPath();
      ctx.roundRect(r.rx + 1.5, r.ry + 1.5, rw, rh, 6);
      ctx.fillStyle = catColor;
      ctx.globalAlpha = r.is_dir ? 0.88 : 0.62;
      ctx.fill();

      ctx.globalAlpha = 0.16;
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.restore();

      if (rw > 66 && rh > 30) {
        ctx.fillStyle = "#06101c";
        ctx.font = "700 12px Segoe UI, sans-serif";
        ctx.fillText(r.name.slice(0, Math.floor(rw / 8)), r.rx + 8, r.ry + 18);
        if (rh > 44) {
          ctx.font = "600 11px Consolas, monospace";
          ctx.fillText(fmtBytes(r.size), r.rx + 8, r.ry + 34);
        }
      }
    }
  }

  function renderTreeTable() {
    const items = [...currentNode.children, ...currentNode.files];
    items.sort((a, b) => b.size - a.size);
    const box = el("tree-table");
    if (!items.length) {
      box.innerHTML = `<p class="empty-inline">Boş klasör</p>`;
      return;
    }
    box.innerHTML = items.slice(0, 120).map((item) => buildItemRow(item, true)).join("");
    bindRowActions(box);
  }

  function buildItemRow(item, allowDrill = false) {
    const dotCls = item.risk === "safe" ? "dot-safe" : item.risk === "system" ? "dot-sys" : "dot-warn";
    const pct = item.pct !== undefined ? item.pct : currentSummary ? ((item.size / Math.max(1, currentSummary.total_bytes)) * 100).toFixed(1) : 0;
    const prefix = item.is_dir ? "/" : "";

    return `
      <div class="data-row ${allowDrill && item.is_dir ? "clickable" : ""}" ${allowDrill && item.is_dir ? `data-drill-row="${escHtml(item.path)}"` : ""}>
        <i class="dot ${dotCls}" title="${escHtml(item.reason || "")}"></i>
        <div class="row-main">
          <div class="row-title">${escHtml(item.name)}${prefix}</div>
          <div class="row-sub">${escHtml(item.path)}</div>
        </div>
        <div class="row-size-col">
          <span>${fmtBytes(item.size)}</span>
          <div class="mini-track"><div class="mini-fill" style="width:${Math.min(100, pct)}%"></div></div>
        </div>
        <div class="row-actions">
          <button class="act-btn" data-reveal="${escHtml(item.path)}">Aç</button>
          <button class="act-btn trash" data-trash="${escHtml(item.path)}" ${item.protected ? "disabled" : ""}>Sil</button>
        </div>
      </div>`;
  }

  function bindRowActions(container) {
    container.querySelectorAll("[data-drill-row]").forEach((row) => {
      row.addEventListener("click", (e) => {
        if (e.target.closest("button")) return;
        loadTreeNode(row.dataset.drillRow);
      });
    });
    container.querySelectorAll("[data-reveal]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const res = await api("/api/open-explorer", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: btn.dataset.reveal }),
        });
        if (!res.ok) showToast(res.message || "Açılamadı.");
      });
    });
    container.querySelectorAll("[data-trash]").forEach((btn) => {
      btn.addEventListener("click", () => trashPath(btn.dataset.trash));
    });
  }

  async function trashPath(path) {
    if (!confirm(`Geri Dönüşüm Kutusu'na taşınsın mı?\n\n${path}`)) return;
    const res = await api("/api/trash", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    });
    showToast(res.message || (res.ok ? "Taşındı." : "Hata."));
    if (res.ok) {
      await loadDrives();
      await loadFullResults();
    }
  }

  function renderLargestFiles() {
    if (!currentSummary) return;
    const q = el("files-search").value.trim().toLowerCase();
    const rFilter = el("files-risk-filter").value;
    const list = currentSummary.largest_files.filter((f) => {
      if (rFilter !== "all" && f.risk !== rFilter) return false;
      if (q && !f.name.toLowerCase().includes(q) && !f.path.toLowerCase().includes(q)) return false;
      return true;
    });
    const box = el("files-table");
    box.innerHTML = list.length ? list.map((f) => buildItemRow({ ...f, is_dir: false })).join("") : `<p class="empty-inline">Kayıt yok</p>`;
    bindRowActions(box);
  }

  function renderDevCache(items) {
    el("devcache-total-pill").textContent = fmtBytes(items.reduce((a, b) => a + b.size, 0));
    const box = el("devcache-table");
    box.innerHTML = items.length ? items.map((d) => buildItemRow({ ...d, is_dir: true })).join("") : `<p class="empty-inline">Önbellek adayı bulunamadı</p>`;
    bindRowActions(box);
  }

  async function scanDuplicates() {
    const btn = el("btn-scan-dups");
    btn.disabled = true;
    btn.textContent = "Taranıyor...";
    const res = await api("/api/duplicates");
    btn.disabled = false;
    btn.textContent = "Tara";
    if (!res.ok) return showToast(res.error || "Hata");

    const d = res.duplicates;
    el("dups-summary").textContent = `${d.group_count} GRUP • BOŞA GİDEN: ${fmtBytes(d.total_wasted)}`;
    const box = el("dups-list");
    if (!d.groups.length) {
      box.innerHTML = `<p class="empty-inline">5 MB üstünde kopya bulunamadı.</p>`;
      return;
    }
    box.innerHTML = d.groups
      .map(
        (g) => `
      <div class="dup-group">
        <div class="dup-head">
          <span>${g.count}× ${fmtBytes(g.size)}</span>
          <span style="color:var(--safe)">-${fmtBytes(g.wasted)}</span>
        </div>
        ${g.files
          .map(
            (fp) => `
          <div class="dup-file-row">
            <span>${escHtml(fp)}</span>
            <div class="row-actions">
              <button class="act-btn" data-reveal="${escHtml(fp)}">Aç</button>
              <button class="act-btn trash" data-trash="${escHtml(fp)}">Sil</button>
            </div>
          </div>`
          )
          .join("")}
      </div>`
      )
      .join("");
    bindRowActions(box);
  }

  async function loadHistory(root) {
    const res = await api(`/api/history?root=${encodeURIComponent(root)}`);
    const box = el("history-content");
    if (!res.ok) return;
    const h = res.history;
    if (h.scans.length < 2) {
      box.innerHTML = `<p class="empty-inline">İlk snapshot kaydedildi. Sonraki taramada büyüme farkları burada görünecek.</p>`;
      return;
    }
    const deltaSign = h.total_delta >= 0 ? "+" : "-";
    box.innerHTML = `
      <div class="card-head-min">
        <span class="mono-tag">SON İKİ TARAMA FARKI</span>
        <span class="mono-tag accent">${deltaSign}${fmtBytes(Math.abs(h.total_delta))}</span>
      </div>
      <div class="rows-list">
        ${h.deltas
          .map(
            (d) => `
          <div class="data-row">
            <i class="dot ${d.delta > 0 ? "dot-warn" : "dot-safe"}"></i>
            <div class="row-main">
              <div class="row-title">${escHtml(d.name)}/</div>
              <div class="row-sub">${escHtml(d.path)}</div>
            </div>
            <div class="row-size-col"><span>${d.delta >= 0 ? "+" : "-"}${fmtBytes(Math.abs(d.delta))}</span></div>
            <div class="row-actions"><button class="act-btn" data-reveal="${escHtml(d.path)}">Aç</button></div>
          </div>`
          )
          .join("")}
      </div>`;
    bindRowActions(box);
  }

  // =========================================================================
  // Etkileşimler
  // =========================================================================
  function switchTab(tabId) {
    document.querySelectorAll(".ntab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("hidden", p.id !== `tab-${tabId}`));
    if (tabId === "treemap") drawTreemap();
  }

  document.querySelectorAll(".ntab").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));

  document.querySelectorAll("[data-scan-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      scanMode = btn.dataset.scanMode;
      document.querySelectorAll("[data-scan-mode]").forEach((b) => b.classList.toggle("active", b.dataset.scanMode === scanMode));
    });
  });

  // Donut Hover
  const dCanvas = el("donut-canvas");
  dCanvas.addEventListener("mousemove", (e) => {
    if (!currentSummary) return;
    const rect = dCanvas.getBoundingClientRect();
    const dx = ((e.clientX - rect.left) / rect.width) * dCanvas.width - dCanvas.width / 2;
    const dy = ((e.clientY - rect.top) / rect.height) * dCanvas.height - dCanvas.height / 2;
    const r = Math.hypot(dx, dy);
    let ang = Math.atan2(dy, dx);
    if (ang < -Math.PI / 2) ang += Math.PI * 2;

    const hit = r >= 70 && r <= 120 ? donutSlices.find((s) => ang >= s.start && ang <= s.end) : null;
    if ((hit?.key || null) !== (hoveredSlice?.key || null)) {
      hoveredSlice = hit || null;
      const entries = Object.entries(currentSummary.categories).sort((a, b) => b[1] - a[1]);
      drawDonutChart(entries, Math.max(1, currentSummary.total_bytes));
    }
  });
  dCanvas.addEventListener("mouseleave", () => {
    if (!currentSummary || !hoveredSlice) return;
    hoveredSlice = null;
    const entries = Object.entries(currentSummary.categories).sort((a, b) => b[1] - a[1]);
    drawDonutChart(entries, Math.max(1, currentSummary.total_bytes));
  });

  // Treemap Hover & Click
  const tmCanvas = el("treemap-canvas");
  const tmTip = el("treemap-tooltip");
  tmCanvas.addEventListener("mousemove", (e) => {
    const rect = tmCanvas.getBoundingClientRect();
    const mx = ((e.clientX - rect.left) / rect.width) * tmCanvas.width;
    const my = ((e.clientY - rect.top) / rect.height) * tmCanvas.height;
    const hit = treemapRects.find((r) => mx >= r.rx && mx <= r.rx + r.rw && my >= r.ry && my <= r.ry + r.rh);
    if (!hit) return tmTip.classList.add("hidden");
    tmTip.classList.remove("hidden");
    tmTip.style.left = `${Math.min(rect.width - 200, e.clientX - rect.left + 12)}px`;
    tmTip.style.top = `${Math.max(8, e.clientY - rect.top - 12)}px`;
    tmTip.innerHTML = `<strong>${escHtml(hit.name)}</strong> • ${fmtBytes(hit.size)} (%${hit.pct})`;
  });
  tmCanvas.addEventListener("mouseleave", () => tmTip.classList.add("hidden"));
  tmCanvas.addEventListener("click", (e) => {
    const rect = tmCanvas.getBoundingClientRect();
    const mx = ((e.clientX - rect.left) / rect.width) * tmCanvas.width;
    const my = ((e.clientY - rect.top) / rect.height) * tmCanvas.height;
    const hit = treemapRects.find((r) => mx >= r.rx && mx <= r.rx + r.rw && my >= r.ry && my <= r.ry + r.rh);
    if (hit && hit.is_dir) loadTreeNode(hit.path);
  });

  el("btn-pick-folder").addEventListener("click", async () => {
    const res = await api("/api/pick-folder", { method: "POST", body: "{}" });
    if (res.path) startScan(res.path);
  });
  el("btn-refresh-drives").addEventListener("click", loadDrives);
  el("btn-cancel-scan").addEventListener("click", () => api("/api/scan/cancel", { method: "POST", body: "{}" }));
  el("files-search").addEventListener("input", renderLargestFiles);
  el("files-risk-filter").addEventListener("change", renderLargestFiles);
  el("btn-scan-dups").addEventListener("click", scanDuplicates);

  el("btn-theme").addEventListener("click", () => {
    const cur = document.documentElement.getAttribute("data-theme") || "dark";
    const next = cur === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    localStorage.setItem("srb_theme", next);
  });

  document.documentElement.setAttribute("data-theme", localStorage.getItem("srb_theme") || "dark");
  loadDrives();
})();
