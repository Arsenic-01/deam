/* =========================================================
   POWERGRID — VERCEL-STYLE REAL-TIME FRONTEND
   Uses SSE (/api/stream) with graceful polling fallback,
   keyed DOM patching (zero flicker), persistent SQLite logs,
   time-windowed Chart.js graphs, and theme toggle.
   ========================================================= */

(() => {
    "use strict";

    // ---------------------------------------------------------
    // CRISP INLINE SVG ICONS (LUCIDE-STYLE 1.7px)
    // ---------------------------------------------------------
    const CIRCUIT_ICONS = {
        "Emergency Light": `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>`,
        "Computer": `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>`,
        "Fan": `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M9.59 4.59A2 2 0 1 1 11 8H2m10.59 11.41A2 2 0 1 0 14 16H2m15.73-8.27A2.5 2.5 0 1 1 19.5 12H2"/></svg>`,
        "Water Pump": `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2.69l5.66 5.66a8 8 0 1 1-11.31 0z"/></svg>`,
        "AC": `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="2" x2="12" y2="22"/><path d="m20 16-4-4 4-4M4 8l4 4-4 4M16 4l-4 4-4-4M8 20l4-4 4 4"/></svg>`,
    };
    const DEFAULT_ICON = `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>`;

    // ---------------------------------------------------------
    // CLIENT STATE
    // ---------------------------------------------------------
    let latestState = null;
    let powerChart = null;
    let allocationChart = null;
    let eventSource = null;
    let pollTimer = null;

    let selectedMinutes = "15";
    let lastChartSampleEpoch = null;
    let logCategory = "all";
    let logSearchQuery = "";
    let logSearchDebounce = null;
    let sliderDebounce = null;
    let lastRenderedEventId = null;
    let isSliderDragging = false;
    let bannerDismissed = false;

    // Track pending commands until matching ESP32 telemetry arrives (or timeout)
    const pendingCommands = new Map(); // name -> { targetOn: bool, timerId: number }

    // ---------------------------------------------------------
    // DOM SHORTCUT
    // ---------------------------------------------------------
    const $ = (id) => document.getElementById(id);

    // ---------------------------------------------------------
    // THEME
    // ---------------------------------------------------------
    function initTheme() {
        const saved = localStorage.getItem("powergrid-theme");
        const theme = saved === "light" || saved === "dark" ? saved : "dark";
        document.documentElement.setAttribute("data-theme", theme);

        $("themeToggle")?.addEventListener("click", () => {
            const current = document.documentElement.getAttribute("data-theme");
            const next = current === "dark" ? "light" : "dark";
            document.documentElement.setAttribute("data-theme", next);
            localStorage.setItem("powergrid-theme", next);
            updateChartTheme();
        });
    }

    function cssVar(name) {
        return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    }

    // ---------------------------------------------------------
    // TOAST NOTIFICATIONS
    // ---------------------------------------------------------
    function showToast(message, type = "info", duration = 4000) {
        const stack = $("toastStack");
        if (!stack) return;

        const el = document.createElement("div");
        el.className = `toast ${type}`;

        const dot = document.createElement("span");
        dot.className = "toast-dot";

        const text = document.createElement("span");
        text.textContent = message;

        el.append(dot, text);
        stack.appendChild(el);

        setTimeout(() => {
            el.style.opacity = "0";
            el.style.transform = "translateY(6px)";
            el.style.transition = "opacity 0.18s, transform 0.18s";
            setTimeout(() => el.remove(), 200);
        }, duration);
    }

    // ---------------------------------------------------------
    // CONFIRMATION MODAL
    // ---------------------------------------------------------
    function confirmAction(title, message, confirmLabel = "Confirm") {
        return new Promise((resolve) => {
            const backdrop = $("confirmModal");
            const titleEl = $("modalTitle");
            const msgEl = $("modalMessage");
            const cancelBtn = $("modalCancel");
            const confirmBtn = $("modalConfirm");

            titleEl.textContent = title;
            msgEl.textContent = message;
            confirmBtn.textContent = confirmLabel;
            backdrop.classList.remove("hidden");

            const cleanup = (result) => {
                backdrop.classList.add("hidden");
                cancelBtn.removeEventListener("click", onCancel);
                confirmBtn.removeEventListener("click", onConfirm);
                backdrop.removeEventListener("click", onBackdrop);
                resolve(result);
            };

            const onCancel = () => cleanup(false);
            const onConfirm = () => cleanup(true);
            const onBackdrop = (e) => {
                if (e.target === backdrop) cleanup(false);
            };

            cancelBtn.addEventListener("click", onCancel);
            confirmBtn.addEventListener("click", onConfirm);
            backdrop.addEventListener("click", onBackdrop);
        });
    }

    // ---------------------------------------------------------
    // NAVIGATION TABS
    // ---------------------------------------------------------
    function switchPage(pageId) {
        document.querySelectorAll(".tab").forEach((tab) => {
            const active = tab.dataset.page === pageId;
            tab.classList.toggle("active", active);
            if (active) tab.setAttribute("aria-current", "page");
            else tab.removeAttribute("aria-current");
        });

        document.querySelectorAll(".page").forEach((page) => {
            page.classList.toggle("active", page.id === `page-${pageId}`);
        });

        if (pageId === "overview") {
            setTimeout(() => {
                powerChart?.resize();
                allocationChart?.resize();
            }, 60);
        } else if (pageId === "logs") {
            fetchLogs();
        }
    }

    function initNavigation() {
        document.querySelectorAll(".tab").forEach((tab) => {
            tab.addEventListener("click", () => switchPage(tab.dataset.page));
        });
        document.querySelectorAll("[data-goto]").forEach((btn) => {
            btn.addEventListener("click", () => switchPage(btn.dataset.goto));
        });
        $("brandLink")?.addEventListener("click", (e) => {
            e.preventDefault();
            switchPage("overview");
        });
    }

    // ---------------------------------------------------------
    // CHARTS INITIALIZATION
    // ---------------------------------------------------------
    function initCharts() {
        if (typeof Chart === "undefined") {
            $("chartEmpty")?.classList.remove("hidden");
            if ($("chartEmpty")) {
                $("chartEmpty").textContent = "Chart.js could not be loaded (offline mode). KPI readouts remain live.";
            }
            return;
        }

        const fontMono = '"Geist Mono", ui-monospace, monospace';
        const gridColor = cssVar("--grid-line") || "rgba(255,255,255,0.07)";
        const tickColor = cssVar("--fg-muted") || "#737373";

        const powerCtx = $("powerChart")?.getContext("2d");
        if (powerCtx) {
            const blueGrad = powerCtx.createLinearGradient(0, 0, 0, 240);
            blueGrad.addColorStop(0, "rgba(0, 112, 243, 0.22)");
            blueGrad.addColorStop(1, "rgba(0, 112, 243, 0.0)");

            const greenGrad = powerCtx.createLinearGradient(0, 0, 0, 240);
            greenGrad.addColorStop(0, "rgba(16, 185, 129, 0.20)");
            greenGrad.addColorStop(1, "rgba(16, 185, 129, 0.0)");

            powerChart = new Chart(powerCtx, {
                type: "line",
                data: {
                    labels: [],
                    datasets: [
                        {
                            label: "Available supply",
                            data: [],
                            borderColor: "#0070f3",
                            backgroundColor: blueGrad,
                            borderWidth: 1.75,
                            fill: true,
                            tension: 0.28,
                            pointRadius: 0,
                            pointHoverRadius: 4,
                            pointHoverBackgroundColor: "#0070f3",
                        },
                        {
                            label: "Active load",
                            data: [],
                            borderColor: "#10b981",
                            backgroundColor: greenGrad,
                            borderWidth: 1.75,
                            fill: true,
                            tension: 0.28,
                            pointRadius: 0,
                            pointHoverRadius: 4,
                            pointHoverBackgroundColor: "#10b981",
                        },
                    ],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    animation: false,
                    interaction: {
                        mode: "index",
                        intersect: false,
                    },
                    plugins: {
                        legend: { display: false },
                        tooltip: {
                            backgroundColor: cssVar("--bg-elevated") || "#0a0a0a",
                            titleColor: cssVar("--fg") || "#ededed",
                            bodyColor: cssVar("--fg-secondary") || "#a1a1a1",
                            borderColor: cssVar("--border-strong") || "#2e2e2e",
                            borderWidth: 1,
                            padding: 10,
                            titleFont: { family: fontMono, size: 11 },
                            bodyFont: { family: fontMono, size: 11 },
                            callbacks: {
                                label: (ctx) => ` ${ctx.dataset.label}: ${ctx.parsed.y} W`,
                            },
                        },
                    },
                    scales: {
                        x: {
                            grid: { display: false },
                            border: { color: gridColor },
                            ticks: {
                                color: tickColor,
                                maxTicksLimit: 6,
                                font: { family: fontMono, size: 10 },
                            },
                        },
                        y: {
                            beginAtZero: true,
                            grid: { color: gridColor },
                            border: { display: false, dash: [3, 3] },
                            ticks: {
                                color: tickColor,
                                maxTicksLimit: 5,
                                font: { family: fontMono, size: 10 },
                                callback: (v) => `${v}W`,
                            },
                        },
                    },
                },
            });
        }

        const allocCtx = $("allocationChart")?.getContext("2d");
        if (allocCtx) {
            allocationChart = new Chart(allocCtx, {
                type: "doughnut",
                data: {
                    labels: ["Idle"],
                    datasets: [
                        {
                            data: [1],
                            backgroundColor: [cssVar("--border") || "#1f1f1f"],
                            borderWidth: 0,
                            hoverOffset: 3,
                        },
                    ],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    cutout: "74%",
                    animation: { duration: 220 },
                    plugins: {
                        legend: { display: false },
                        tooltip: {
                            backgroundColor: cssVar("--bg-elevated") || "#0a0a0a",
                            titleColor: cssVar("--fg") || "#ededed",
                            bodyColor: cssVar("--fg-secondary") || "#a1a1a1",
                            borderColor: cssVar("--border-strong") || "#2e2e2e",
                            borderWidth: 1,
                            bodyFont: { family: fontMono, size: 11 },
                            callbacks: {
                                label: (ctx) =>
                                    ctx.label === "Idle" ? " No active load" : ` ${ctx.label}: ${ctx.parsed} W`,
                            },
                        },
                    },
                },
            });
        }
    }

    function updateChartTheme() {
        const gridColor = cssVar("--grid-line");
        const tickColor = cssVar("--fg-muted");
        const bgEl = cssVar("--bg-elevated");
        const fg = cssVar("--fg");
        const fgSec = cssVar("--fg-secondary");
        const border = cssVar("--border-strong");

        if (powerChart) {
            powerChart.options.scales.x.border.color = gridColor;
            powerChart.options.scales.x.ticks.color = tickColor;
            powerChart.options.scales.y.grid.color = gridColor;
            powerChart.options.scales.y.ticks.color = tickColor;
            Object.assign(powerChart.options.plugins.tooltip, {
                backgroundColor: bgEl,
                titleColor: fg,
                bodyColor: fgSec,
                borderColor: border,
            });
            powerChart.update("none");
        }

        if (allocationChart) {
            Object.assign(allocationChart.options.plugins.tooltip, {
                backgroundColor: bgEl,
                titleColor: fg,
                bodyColor: fgSec,
                borderColor: border,
            });
            if (latestState) updateAllocationChart(latestState.appliances);
        }
    }

    async function loadHistory(minutes) {
        selectedMinutes = minutes;
        try {
            const res = await fetch(`/api/history?minutes=${encodeURIComponent(minutes)}&limit=300`, {
                cache: "no-store",
            });
            if (!res.ok) return;
            const data = await res.json();
            if (!data.ok || !powerChart) return;

            const samples = data.samples || [];
            powerChart.data.labels = samples.map((s) => s.ts_label);
            powerChart.data.datasets[0].data = samples.map((s) => s.available_power);
            powerChart.data.datasets[1].data = samples.map((s) => s.current_load);
            powerChart.update("none");

            if (samples.length > 0) {
                lastChartSampleEpoch = samples[samples.length - 1].ts_epoch;
                $("chartEmpty")?.classList.add("hidden");
            } else {
                $("chartEmpty")?.classList.remove("hidden");
            }
        } catch (err) {
            console.error("Failed to fetch history:", err);
        }
    }

    function appendLiveSample(sample) {
        if (!powerChart || !sample) return;
        if (lastChartSampleEpoch !== null && sample.ts_epoch <= lastChartSampleEpoch) return;

        lastChartSampleEpoch = sample.ts_epoch;
        powerChart.data.labels.push(sample.ts_label);
        powerChart.data.datasets[0].data.push(sample.available_power);
        powerChart.data.datasets[1].data.push(sample.current_load);

        const maxPoints = selectedMinutes === "1" ? 40 : selectedMinutes === "5" ? 150 : 300;
        while (powerChart.data.labels.length > maxPoints) {
            powerChart.data.labels.shift();
            powerChart.data.datasets[0].data.shift();
            powerChart.data.datasets[1].data.shift();
        }

        $("chartEmpty")?.classList.add("hidden");
        powerChart.update("none");
    }

    function updateAllocationChart(appliances) {
        const entries = Object.entries(appliances || {}).sort(
            (a, b) => (a[1].priority || 99) - (b[1].priority || 99)
        );
        const active = entries.filter(([, item]) => item.on);
        const total = active.reduce((sum, [, item]) => sum + (Number(item.power) || 0), 0);

        $("allocationTotal").textContent = `${total} W`;
        $("donutVal").textContent = total;

        if (allocationChart) {
            if (active.length === 0) {
                allocationChart.data.labels = ["Idle"];
                allocationChart.data.datasets[0].data = [1];
                allocationChart.data.datasets[0].backgroundColor = [cssVar("--border") || "#1f1f1f"];
            } else {
                allocationChart.data.labels = active.map(([name]) => name);
                allocationChart.data.datasets[0].data = active.map(([, item]) => item.power);
                allocationChart.data.datasets[0].backgroundColor = active.map(
                    ([, item]) => item.color || "#0070f3"
                );
            }
            allocationChart.update();
        }

        // Update legend rows cleanly
        const legend = $("allocationLegend");
        if (!legend) return;
        legend.innerHTML = "";
        if (entries.length === 0) return;

        entries.forEach(([name, item]) => {
            const row = document.createElement("div");
            row.className = "alloc-row";

            const dot = document.createElement("span");
            dot.className = "alloc-dot";
            dot.style.background = item.on ? (item.color || "#0070f3") : cssVar("--border-strong");

            const label = document.createElement("span");
            label.className = "alloc-name";
            label.textContent = name;

            const val = document.createElement("span");
            val.className = "alloc-val mono";
            const pct = item.on && total > 0 ? ` (${Math.round((item.power / total) * 100)}%)` : "";
            val.textContent = item.on ? `${item.power} W${pct}` : "OFF";
            if (!item.on) val.style.color = "var(--fg-muted)";

            row.append(dot, label, val);
            legend.appendChild(row);
        });
    }

    // ---------------------------------------------------------
    // APPLIANCE STATUS META
    // ---------------------------------------------------------
    function getStatusMeta(item) {
        const cond = item.condition || (item.on ? "running" : item.requested ? "waiting" : "off");
        if (cond === "running" || item.on) {
            return {
                label: "Running",
                badgeClass: "badge-green",
                reason: "",
                reasonClass: "",
            };
        }
        if (cond === "shed") {
            return {
                label: "Load Shed",
                badgeClass: "badge-red",
                reason: `Shed to protect higher-priority circuits. Needs ${item.power} W headroom to restore.`,
                reasonClass: "shed",
            };
        }
        if (cond === "waiting" || item.requested) {
            return {
                label: "Waiting",
                badgeClass: "badge-amber",
                reason: `Waiting for ${item.power} W of available headroom.`,
                reasonClass: "",
            };
        }
        return {
            label: "Off",
            badgeClass: "badge-neutral",
            reason: "",
            reasonClass: "",
        };
    }

    function reconcilePendingCommands(appliances) {
        for (const [key, entry] of pendingCommands.entries()) {
            if (key === "ALL") continue;
            const item = appliances?.[key];
            if (!item) continue;
            const currentRequested = item.requested === true || item.on === true;
            if (currentRequested === entry.targetRequested) {
                clearTimeout(entry.timerId);
                pendingCommands.delete(key);
            }
        }
    }

    // ---------------------------------------------------------
    // COMMAND DISPATCHERS
    // ---------------------------------------------------------
    async function sendApplianceCommand(name, action) {
        if (pendingCommands.has(name) || pendingCommands.has("ALL")) return;

        const targetRequested = action === "ON";
        const timerId = setTimeout(() => {
            if (pendingCommands.has(name)) {
                pendingCommands.delete(name);
                showToast(`No confirmation received for ${name} ${action} yet.`, "warn");
                if (latestState) renderApplianceTable(latestState.appliances);
            }
        }, 6000);

        pendingCommands.set(name, { targetRequested, timerId });
        if (latestState) renderApplianceTable(latestState.appliances);

        try {
            const res = await fetch("/api/control", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ appliance: name, action }),
            });
            const result = await res.json();
            if (!res.ok || !result.ok) {
                throw new Error(result.error || "Command failed");
            }
            showToast(`${name} → ${action} (${result.target})`, "success", 2800);
            if (result.target === "simulator") {
                clearTimeout(timerId);
                pendingCommands.delete(name);
            }
        } catch (err) {
            clearTimeout(timerId);
            pendingCommands.delete(name);
            showToast(`Failed: ${err.message}`, "error");
        } finally {
            if (latestState) renderApplianceTable(latestState.appliances);
        }
    }

    async function sendAllOff() {
        const ok = await confirmAction(
            "Turn Off All Circuits?",
            "This will send ALL_OFF to the load controller and switch off every active appliance.",
            "Turn All Off"
        );
        if (!ok) return;

        try {
            const res = await fetch("/api/all-off", { method: "POST" });
            const result = await res.json();
            if (!res.ok || !result.ok) throw new Error(result.error || "Failed");
            showToast(`ALL_OFF sent (${result.target})`, "success");
        } catch (err) {
            showToast(`ALL_OFF failed: ${err.message}`, "error");
        }
    }

    async function sendReset() {
        const ok = await confirmAction(
            "Reset Load Controller?",
            "This will send RESET to restore the controller's default circuit configuration.",
            "Send Reset"
        );
        if (!ok) return;

        try {
            const res = await fetch("/api/reset", { method: "POST" });
            const result = await res.json();
            if (!res.ok || !result.ok) throw new Error(result.error || "Failed");
            showToast(`RESET command sent (${result.target})`, "success");
        } catch (err) {
            showToast(`RESET failed: ${err.message}`, "error");
        }
    }

    async function updateSimulator(payload) {
        try {
            const res = await fetch("/api/simulator", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload),
            });
            const result = await res.json();
            if (!res.ok || !result.ok) throw new Error(result.error || "Failed");
            if (typeof payload.enabled === "boolean") {
                showToast(
                    result.simulator_enabled
                        ? "Built-in simulator enabled — drag the supply slider to test load shedding."
                        : "Built-in simulator paused.",
                    "info"
                );
            }
        } catch (err) {
            showToast(`Simulator error: ${err.message}`, "error");
        }
    }

    // ---------------------------------------------------------
    // KEYED APPLIANCE TABLE RENDERING (NO FLICKER!)
    // ---------------------------------------------------------
    function renderApplianceTable(appliances) {
        const tbody = $("applianceTableBody");
        if (!tbody) return;

        const entries = Object.entries(appliances || {}).sort(
            (a, b) => (a[1].priority || 99) - (b[1].priority || 99)
        );
        const existingRows = new Map();
        tbody.querySelectorAll("tr[data-device]").forEach((tr) => {
            existingRows.set(tr.dataset.device, tr);
        });

        const seen = new Set();
        entries.forEach(([name, item]) => {
            seen.add(name);
            const meta = getStatusMeta(item);
            const action = item.on || item.requested ? "OFF" : "ON";
            const busy = pendingCommands.has(name) || pendingCommands.has("ALL");
            const btnLabel = busy
                ? "Pending…"
                : action === "OFF" && !item.on
                    ? "Cancel Request"
                    : action === "ON"
                        ? "Turn On"
                        : "Turn Off";
            const btnClass = busy
                ? "btn btn-secondary btn-xs"
                : action === "OFF" && !item.on
                    ? "btn btn-warn-subtle btn-xs"
                    : action === "ON"
                        ? "btn btn-success-subtle btn-xs"
                        : "btn btn-danger btn-xs";

            let tr = existingRows.get(name);
            if (!tr) {
                tr = document.createElement("tr");
                tr.dataset.device = name;

                tr.innerHTML = `
                    <td>
                        <div class="circuit-cell">
                            <span class="circuit-icon">${CIRCUIT_ICONS[name] || DEFAULT_ICON}</span>
                            <div>
                                <div class="circuit-title"></div>
                                <div class="circuit-desc"></div>
                                <div class="circuit-reason hidden"></div>
                            </div>
                        </div>
                    </td>
                    <td>
                        <div class="priority-cell">
                            <span class="badge badge-neutral mono js-tier"></span>
                            <span class="prio-arrows">
                                <button type="button" class="prio-btn js-up" title="Raise priority" aria-label="Raise priority">▲</button>
                                <button type="button" class="prio-btn js-down" title="Lower priority" aria-label="Lower priority">▼</button>
                            </span>
                        </div>
                    </td>
                    <td class="num mono js-power"></td>
                    <td>
                        <div class="state-tags">
                            <span class="badge js-status"><span class="state-dot"></span><span class="js-status-text"></span></span>
                            <span class="mini-tag js-extra hidden"></span>
                        </div>
                    </td>
                    <td class="hide-sm mono muted-sm js-changed"></td>
                    <td class="right"><button type="button" class="js-action"></button></td>
                `;

                tr.querySelector(".circuit-title").textContent = name;
                const actionBtn = tr.querySelector(".js-action");
                actionBtn.addEventListener("click", () => {
                    const currentAction = actionBtn.dataset.action;
                    if (currentAction) sendApplianceCommand(name, currentAction);
                });
                tr.querySelector(".js-up")?.addEventListener("click", () => movePriority(name, -1));
                tr.querySelector(".js-down")?.addEventListener("click", () => movePriority(name, 1));

                tbody.appendChild(tr);
            }

            // Reorder DOM row to match current priority sort cleanly
            tbody.appendChild(tr);

            // Patch only changing values in place
            tr.querySelector(".circuit-desc").textContent = item.description || "Simulated load circuit";

            const reasonEl = tr.querySelector(".circuit-reason");
            if (meta.reason) {
                reasonEl.textContent = meta.reason;
                reasonEl.className = `circuit-reason ${meta.reasonClass}`;
            } else {
                reasonEl.textContent = "";
                reasonEl.className = "circuit-reason hidden";
            }

            tr.querySelector(".js-tier").textContent = `P${item.priority || "-"} ${item.tier || ""}`.trim();
            const idx = entries.findIndex(([n]) => n === name);
            tr.querySelector(".js-up").disabled = idx <= 0;
            tr.querySelector(".js-down").disabled = idx >= entries.length - 1;

            tr.querySelector(".js-power").textContent = `${item.power} W`;

            const badge = tr.querySelector(".js-status");
            badge.className = `badge ${meta.badgeClass} js-status`;
            badge.querySelector(".js-status-text").textContent = meta.label;

            const extraTag = tr.querySelector(".js-extra");
            const cooldownSec = Number(item.cooldown_remaining || 0);
            if (cooldownSec > 0 && !item.on) {
                extraTag.textContent = `Cooldown ${cooldownSec}s`;
                extraTag.className = "mini-tag cooldown mono js-extra";
            } else if (latestState?.next_to_shed === name && item.on) {
                extraTag.textContent = "Next shed";
                extraTag.className = "mini-tag js-extra";
            } else {
                extraTag.textContent = "";
                extraTag.className = "mini-tag js-extra hidden";
            }

            tr.querySelector(".js-changed").textContent = item.last_changed || "--:--:--";

            const actionBtn = tr.querySelector(".js-action");
            actionBtn.dataset.action = action;
            actionBtn.disabled = busy;
            actionBtn.className = `${btnClass} js-action`;
            actionBtn.textContent = btnLabel;
        });

        existingRows.forEach((tr, key) => {
            if (!seen.has(key)) tr.remove();
        });
    }

    function renderOverviewAppliances(appliances) {
        const container = $("overviewAppliances");
        if (!container) return;

        const entries = Object.entries(appliances || {}).sort(
            (a, b) => (a[1].priority || 99) - (b[1].priority || 99)
        );
        container.innerHTML = "";

        entries.forEach(([name, item]) => {
            const meta = getStatusMeta(item);
            const row = document.createElement("div");
            row.className = "list-row";

            const icon = document.createElement("span");
            icon.className = "circuit-icon";
            icon.innerHTML = CIRCUIT_ICONS[name] || DEFAULT_ICON;

            const main = document.createElement("div");
            main.className = "list-row-main";

            const title = document.createElement("div");
            title.className = "list-row-name";
            title.textContent = name;

            const sub = document.createElement("div");
            sub.className = "list-row-meta mono";
            sub.textContent = `P${item.priority || "-"} · ${item.tier || "Standard"} · ${item.power} W`;

            main.append(title, sub);

            const badge = document.createElement("span");
            badge.className = `badge ${meta.badgeClass}`;
            badge.innerHTML = `<span class="state-dot"></span>`;
            const lbl = document.createElement("span");
            lbl.textContent = meta.label;
            badge.appendChild(lbl);

            row.append(icon, main, badge);
            container.appendChild(row);
        });
    }

    function renderBudgetBar(available, appliances) {
        const bar = $("budgetBar");
        const legend = $("budgetLegend");
        if (!bar || !legend) return;

        const entries = Object.entries(appliances || {}).sort(
            (a, b) => (a[1].priority || 99) - (b[1].priority || 99)
        );
        const active = entries.filter(([, item]) => item.on);
        const used = active.reduce((sum, [, item]) => sum + (Number(item.power) || 0), 0);
        const free = available - used;
        const pct = available > 0 ? Math.round((used / available) * 100) : 0;

        $("budgetUsed").textContent = `${used} W`;
        $("budgetTotal").textContent = `${available} W`;
        $("budgetFree").textContent = `${free} W`;
        const pctBadge = $("budgetPct");
        pctBadge.textContent = `${pct}%`;
        pctBadge.className = `badge mono ${
            pct > 100 ? "badge-red" : pct > 85 ? "badge-amber" : "badge-green"
        }`;

        bar.innerHTML = "";
        legend.innerHTML = "";

        const scale = Math.max(available, used, 1);
        active.forEach(([name, item]) => {
            const seg = document.createElement("div");
            seg.className = "budget-seg";
            seg.style.width = `${(item.power / scale) * 100}%`;
            seg.style.background = item.color || "#0070f3";
            seg.title = `${name}: ${item.power} W`;
            bar.appendChild(seg);

            const li = document.createElement("span");
            li.className = "budget-legend-item";
            const dot = document.createElement("span");
            dot.className = "alloc-dot";
            dot.style.background = item.color || "#0070f3";
            const txt = document.createElement("span");
            txt.textContent = `${name} (${item.power} W)`;
            li.append(dot, txt);
            legend.appendChild(li);
        });

        if (active.length === 0) {
            const empty = document.createElement("span");
            empty.className = "muted-sm";
            empty.textContent = "No active loads drawing from supply budget.";
            legend.appendChild(empty);
        }
    }

    // ---------------------------------------------------------
    // LOGS RENDERING & FILTERING
    // ---------------------------------------------------------
    function renderOverviewLogs(events) {
        const container = $("overviewLogs");
        if (!container) return;
        container.innerHTML = "";

        const list = (events || []).slice(0, 6);
        if (list.length === 0) {
            container.innerHTML = `<div class="empty-state">No events recorded yet.</div>`;
            return;
        }

        list.forEach((ev) => {
            const row = document.createElement("div");
            row.className = "mini-log-row";

            const sev = typeof ev === "object" ? ev.severity || "info" : "info";
            const dot = document.createElement("span");
            dot.className = "notice-dot";
            dot.style.background =
                sev === "ok"
                    ? "var(--accent-green)"
                    : sev === "warn"
                        ? "var(--accent-amber)"
                        : sev === "error"
                            ? "var(--accent-red)"
                            : "var(--accent-blue)";

            const time = document.createElement("span");
            time.className = "mini-log-time mono";
            time.textContent = typeof ev === "object" ? ev.ts_time : "--:--:--";

            const msg = document.createElement("span");
            msg.className = "mini-log-msg";
            msg.textContent = typeof ev === "object" ? ev.message : String(ev);

            row.append(dot, time, msg);
            container.appendChild(row);
        });
    }

    async function fetchLogs() {
        const params = new URLSearchParams({
            category: logCategory,
            q: logSearchQuery,
            limit: "200",
        });
        try {
            const res = await fetch(`/api/events?${params.toString()}`, { cache: "no-store" });
            if (!res.ok) return;
            const data = await res.json();
            if (!data.ok) return;
            renderFullLogs(data.events || []);
        } catch (err) {
            console.error("Failed to fetch logs:", err);
        }
    }

    function renderFullLogs(events) {
        const container = $("logsList");
        if (!container) return;
        container.innerHTML = "";

        if (!events || events.length === 0) {
            container.innerHTML = `<div class="empty-state">No log entries match your filter.</div>`;
            return;
        }

        events.forEach((ev) => {
            const row = document.createElement("div");
            row.className = "log-line";

            const ts = document.createElement("span");
            ts.className = "log-ts";
            ts.textContent = ev.ts_time || "--:--:--";

            const sev = document.createElement("span");
            const sevName = ev.severity || "info";
            sev.className = `log-sev ${sevName}`;
            sev.textContent = sevName;

            const cat = document.createElement("span");
            cat.className = "log-cat";
            cat.textContent = ev.category || "sys";

            const msg = document.createElement("span");
            msg.className = "log-msg";
            msg.textContent = ev.message || "";

            row.append(ts, sev, cat, msg);
            container.appendChild(row);
        });
    }

    async function movePriority(name, delta) {
        if (!latestState?.appliances) return;
        const order = Object.entries(latestState.appliances)
            .sort((a, b) => (a[1].priority || 99) - (b[1].priority || 99))
            .map(([n]) => n);
        const i = order.indexOf(name);
        const j = i + delta;
        if (i < 0 || j < 0 || j >= order.length) return;
        [order[i], order[j]] = [order[j], order[i]];

        try {
            const res = await fetch("/api/priorities", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ order }),
            });
            const result = await res.json();
            if (!res.ok || !result.ok) throw new Error(result.error || "Failed");
            showToast(`${name} moved to P${j + 1}.`, "success", 2200);
        } catch (err) {
            showToast(`Priority update failed: ${err.message}`, "error");
        }
    }

    // ---------------------------------------------------------
    // COMMAND PALETTE (CTRL+K)
    // ---------------------------------------------------------
    let cmdSelectedIdx = 0;

    function getPaletteCommands() {
        const simOn = Boolean(latestState?.simulator_enabled);
        const autoOn = Boolean(latestState?.simulator_auto);
        const algo = latestState?.simulator_algorithm || "greedy";
        const cmds = [
            { label: "Go to Overview", hint: "Tab", run: () => switchPage("overview") },
            { label: "Go to Load Management", hint: "Tab", run: () => switchPage("load-management") },
            { label: "Go to Logs", hint: "Tab", run: () => switchPage("logs") },
            { label: "Go to Settings", hint: "Tab", run: () => switchPage("settings") },
            { label: "Toggle Dark / Light Theme", hint: "Theme", run: () => $("themeToggle")?.click() },
            { label: simOn ? "Stop Simulator" : "Start Simulator", hint: "Sim", run: () => updateSimulator({ enabled: !simOn }) },
            { label: autoOn ? "Stop Auto-Drift" : "Start Auto-Drift (Random Pot)", hint: "Sim", run: () => updateSimulator({ auto: !autoOn }) },
            { label: algo === "knapsack" ? "Switch to Greedy Priority" : "Switch to 0/1 Knapsack (Optimal)", hint: "Algo", run: () => updateSimulator({ enabled: true, algorithm: algo === "knapsack" ? "greedy" : "knapsack" }) },
            { label: "Export Telemetry CSV", hint: "Data", run: () => { window.location.href = "/api/export/telemetry.csv"; } },
            { label: "Export Events CSV", hint: "Data", run: () => { window.location.href = "/api/export/events.csv"; } },
            { label: "Reset Load Controller", hint: "Action", run: sendReset },
            { label: "Turn Off All Circuits", hint: "Action", run: sendAllOff },
        ];
        Object.entries(latestState?.appliances || {}).forEach(([name, item]) => {
            const action = item.on || item.requested ? "OFF" : "ON";
            cmds.push({
                label: `${action === "ON" ? "Turn On" : "Turn Off"} ${name}`,
                hint: `${item.power} W`,
                run: () => sendApplianceCommand(name, action),
            });
        });
        return cmds;
    }

    function openCmdPalette() {
        const backdrop = $("cmdPalette");
        const input = $("cmdInput");
        if (!backdrop || !input) return;
        backdrop.classList.remove("hidden");
        input.value = "";
        cmdSelectedIdx = 0;
        renderCmdList("");
        setTimeout(() => input.focus(), 10);
    }

    function closeCmdPalette() {
        $("cmdPalette")?.classList.add("hidden");
    }

    function renderCmdList(query) {
        const list = $("cmdList");
        if (!list) return;
        const q = query.trim().toLowerCase();
        const items = getPaletteCommands().filter((c) => c.label.toLowerCase().includes(q));
        list.innerHTML = "";
        if (items.length === 0) {
            list.innerHTML = `<div class="empty-state">No matching commands.</div>`;
            return;
        }
        cmdSelectedIdx = Math.min(cmdSelectedIdx, items.length - 1);
        items.forEach((cmd, idx) => {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = `cmd-item ${idx === cmdSelectedIdx ? "selected" : ""}`;
            btn.innerHTML = `<span></span><small class="mono"></small>`;
            btn.querySelector("span").textContent = cmd.label;
            btn.querySelector("small").textContent = cmd.hint;
            btn.addEventListener("click", () => {
                closeCmdPalette();
                cmd.run();
            });
            list.appendChild(btn);
        });
    }

    // ---------------------------------------------------------
    // MASTER STATE RENDER
    // ---------------------------------------------------------
    function applyState(data) {
        latestState = data;
        reconcilePendingCommands(data.appliances);

        const available = Number(data.available_power) || 0;
        const load = Number(data.current_load) || 0;
        const headroom = available - load;
        const loadPct = available > 0 ? Math.round((load / available) * 100) : 0;
        const stats = data.stats || {};
        const cfg = data.config || {};
        const nominalCap = Number(cfg.nominal_capacity) || 3000;
        const barScale = Math.max(nominalCap, available);

        // Header Environment Badge & Simulator Button
        const envBadge = $("envBadge");
        const envText = $("envBadgeText");
        const simBtnText = $("headerSimBtnText");
        const bannerSimBtn = $("bannerSimBtn");

        if (data.simulator_enabled) {
            envBadge.className = "env-badge sim";
            envText.textContent = "SIMULATOR";
            simBtnText.textContent = "Stop Sim";
            bannerSimBtn.classList.add("hidden");
        } else if (data.source === "none") {
            envBadge.className = "env-badge";
            envText.textContent = "WAITING";
            simBtnText.textContent = "Simulate";
            bannerSimBtn.classList.remove("hidden");
        } else if (data.data_stale) {
            envBadge.className = "env-badge";
            envText.textContent = "IDLE";
            simBtnText.textContent = "Simulate";
            bannerSimBtn.classList.remove("hidden");
        } else {
            envBadge.className = "env-badge live";
            envText.textContent = data.source === "http" ? "LIVE HTTP" : "LIVE MQTT";
            simBtnText.textContent = "Simulate";
            bannerSimBtn.classList.add("hidden");
        }

        // Context Notice Banner (calm & dismissible — no noisy stale popups!)
        const banner = $("statusBanner");
        const titleEl = $("statusTitle");
        const descEl = $("statusDescription");
        const balanced = load <= available;
        const isCritical = data.source !== "none" && !data.data_stale && (!balanced || stats.shed_devices > 0);

        if (isCritical) {
            bannerDismissed = false;
        }

        if (bannerDismissed && !isCritical) {
            banner.classList.add("hidden");
        } else if (data.source === "none") {
            banner.className = "notice-banner";
            titleEl.textContent = "WAITING FOR ESP32";
            descEl.textContent =
                "No telemetry received yet. Connect Wokwi/ESP32 MQTT or enable the built-in simulator to preview load shedding.";
        } else if (data.simulator_enabled && balanced && stats.shed_devices === 0) {
            banner.className = "notice-banner sim";
            titleEl.textContent = "SIMULATOR ACTIVE · BALANCED";
            descEl.textContent = "Streaming live priority-based load-shedding simulation. Adjust supply in Load Management or Settings.";
        } else if (!balanced && !data.data_stale) {
            banner.className = "notice-banner danger";
            titleEl.textContent = data.status || "POWER SHORTAGE";
            descEl.textContent = `Active demand exceeds available supply by ${Math.abs(headroom)} W. Controller is shedding lowest-priority loads.`;
        } else if (stats.shed_devices > 0 && !data.data_stale) {
            banner.className = "notice-banner warn";
            titleEl.textContent = "LOAD SHEDDING ACTIVE";
            descEl.textContent = `${stats.shed_devices} circuit(s) shed to maintain balance (${headroom} W headroom remaining).`;
        } else if (data.data_stale) {
            // Keep idle telemetry quiet and neutral (no scary yellow popup banner)
            banner.classList.add("hidden");
        } else {
            banner.className = "notice-banner ok";
            titleEl.textContent = data.status || "POWER BALANCED";
            descEl.textContent = `Connected load is within the available power limit (${headroom} W headroom).`;
        }

        // Tab Counts
        const totalDevices = stats.total_devices ?? Object.keys(data.appliances || {}).length;
        $("tabDeviceCount").textContent = totalDevices;
        $("tabEventCount").textContent = (data.events || []).length;
        $("deviceSummaryPill").textContent = `${stats.active_devices ?? 0} / ${totalDevices} active`;
        $("updatedAt").textContent = `Updated ${data.updated_at || "--:--:--"}`;

        // KPI Strip
        $("available").textContent = available;
        $("supplySourceTag").textContent = (data.source || "none").toUpperCase();
        $("availableBar").style.width = `${Math.min(100, (available / barScale) * 100)}%`;
        $("nominalCapText").textContent = `${barScale} W`;

        $("load").textContent = load;
        $("loadPercent").textContent = `${loadPct}%`;
        const loadBar = $("loadBar");
        loadBar.style.width = `${Math.min(100, loadPct)}%`;
        loadBar.className = `progress-fill ${loadPct > 100 ? "red" : loadPct > 85 ? "amber" : "green"}`;
        $("peakLoadText").textContent = `${stats.peak_load ?? 0} W`;

        $("headroom").textContent = headroom;
        const balanceChip = $("balanceChip");
        if (data.source === "none") {
            balanceChip.className = "badge badge-neutral";
            balanceChip.textContent = "WAITING";
        } else if (balanced) {
            balanceChip.className = "badge badge-green";
            balanceChip.textContent = "WITHIN LIMIT";
        } else {
            balanceChip.className = "badge badge-red";
            balanceChip.textContent = "OVER LIMIT";
        }

        $("activeCount").textContent = stats.active_devices ?? 0;
        $("totalCount").textContent = totalDevices;
        $("shedCount").textContent = stats.shed_devices ?? 0;
        $("energyWh").textContent = `${Number(stats.energy_wh || 0).toFixed(2)} Wh`;
        $("sampleCountText").textContent = `${stats.sample_count ?? 0} samples`;

        // Health KPI
        const relBadge = $("reliabilityBadge");
        const rel = data.data_reliability || "NO DATA";
        relBadge.textContent = data.simulator_enabled ? "SIMULATED" : rel;
        relBadge.className = `badge ${
            data.simulator_enabled
                ? "badge-blue"
                : rel === "RELIABLE"
                    ? "badge-green"
                    : rel === "IDLE"
                        ? "badge-neutral"
                        : "badge-neutral"
        }`;

        const mqttEl = $("mqttStatus");
        mqttEl.textContent = data.mqtt_connected ? "CONNECTED" : "DISCONNECTED";
        mqttEl.className = `mono ${data.mqtt_connected ? "ok" : "bad"}`;

        $("telemetryAge").textContent =
            data.data_age_seconds !== null && data.data_age_seconds !== undefined
                ? `${Number(data.data_age_seconds).toFixed(1)} s`
                : "--";
        $("lastTelemetry").textContent = data.last_message_time || "--:--:--";
        $("reliabilityWarning").textContent =
            data.simulator_enabled
                ? "Built-in simulator running"
                : rel === "RELIABLE"
                    ? "Receiving fresh packets"
                    : rel === "IDLE"
                        ? "No recent packets (device idle)"
                        : "Waiting for ESP32 telemetry";

        // Settings & Simulator Sync
        $("cfgBroker").textContent = `${cfg.mqtt_broker || "broker.hivemq.com"}:${cfg.mqtt_port || 1883}`;
        $("cfgTls").textContent = cfg.mqtt_use_tls ? "TLS Enabled (encrypted)" : "Plain TCP (TLS disabled)";
        $("cfgTelemetryTopic").textContent = cfg.telemetry_topic || "—";
        $("cfgCommandTopic").textContent = cfg.command_topic || "—";
        $("cfgTimeout").textContent = `${cfg.telemetry_timeout ?? 10} s`;
        $("cfgMaxPower").textContent = `${cfg.max_power ?? 10000} W`;

        $("settingsSimToggle").checked = Boolean(data.simulator_enabled);
        $("simControlBar").classList.toggle("hidden", !data.simulator_enabled);

        const autoOn = Boolean(data.simulator_auto);
        const headerAutoBtn = $("headerAutoBtn");
        const simBarAutoBtn = $("simBarAutoBtn");
        if (headerAutoBtn) {
            headerAutoBtn.classList.toggle("btn-auto-active", autoOn);
            $("headerAutoBtnText").textContent = autoOn ? "Drifting…" : "Auto-Drift";
        }
        if (simBarAutoBtn) {
            simBarAutoBtn.classList.toggle("btn-auto-active", autoOn);
            $("simBarAutoBtnText").textContent = autoOn ? "Drifting…" : "Auto-Drift";
        }
        const curAlgo = data.simulator_algorithm || "greedy";
        document.querySelectorAll("#simAlgoSelector .seg-btn").forEach((b) => {
            b.classList.toggle("active", b.dataset.algo === curAlgo);
        });
        if ($("settingsAutoToggle")) {
            $("settingsAutoToggle").checked = autoOn;
        }
        const activeEl = document.activeElement;
        if (activeEl !== $("simMinInput") && $("simMinInput") && data.simulator_min !== undefined) {
            $("simMinInput").value = data.simulator_min;
        }
        if (activeEl !== $("simMaxInput") && $("simMaxInput") && data.simulator_max !== undefined) {
            $("simMaxInput").value = data.simulator_max;
        }

        if (!isSliderDragging) {
            const simSupply = Number(data.simulator_supply ?? 1800);
            $("simSupplySlider").value = simSupply;
            $("simSupplyVal").textContent = `${simSupply} W`;
            $("settingsSupplySlider").value = simSupply;
            $("settingsSupplyVal").textContent = `${simSupply} W`;
        }

        // Sub-views
        updateAllocationChart(data.appliances);
        renderOverviewAppliances(data.appliances);
        renderBudgetBar(available, data.appliances);
        renderApplianceTable(data.appliances);
        renderOverviewLogs(data.events);

        // Refresh full logs tab only when a new event arrived
        const topEventId = data.events?.[0]?.id ?? null;
        if (topEventId !== lastRenderedEventId) {
            lastRenderedEventId = topEventId;
            if ($("page-logs")?.classList.contains("active")) {
                fetchLogs();
            }
        }
    }

    // ---------------------------------------------------------
    // REAL-TIME TRANSPORT: SSE WITH POLLING FALLBACK
    // ---------------------------------------------------------
    let offlineNotified = false;

    async function pollOnce() {
        try {
            const res = await fetch("/api/state", { cache: "no-store" });
            if (!res.ok) throw new Error("API offline");
            const data = await res.json();
            offlineNotified = false;
            applyState(data);
        } catch (err) {
            if (!offlineNotified) {
                offlineNotified = true;
                showToast("Dashboard backend unreachable — retrying…", "warn");
            }
        }
    }

    function startPollingFallback() {
        if (pollTimer) return;
        pollOnce();
        pollTimer = setInterval(pollOnce, 2000);
    }

    function stopPollingFallback() {
        if (pollTimer) {
            clearInterval(pollTimer);
            pollTimer = null;
        }
    }

    function connectStream() {
        if (typeof EventSource === "undefined") {
            startPollingFallback();
            return;
        }

        eventSource = new EventSource("/api/stream");

        eventSource.addEventListener("open", () => {
            stopPollingFallback();
            offlineNotified = false;
        });

        eventSource.addEventListener("state", (event) => {
            try {
                const data = JSON.parse(event.data);
                applyState(data);
            } catch (err) {
                console.error("Bad SSE state payload:", err);
            }
        });

        eventSource.addEventListener("telemetry", (event) => {
            try {
                const sample = JSON.parse(event.data);
                appendLiveSample(sample);
            } catch (err) {
                console.error("Bad SSE telemetry payload:", err);
            }
        });

        eventSource.addEventListener("error", () => {
            if (!pollTimer) startPollingFallback();
        });
    }

    // ---------------------------------------------------------
    // UI EVENT BINDINGS
    // ---------------------------------------------------------
    function bindControls() {
        $("headerSimBtn")?.addEventListener("click", () => {
            const next = !(latestState?.simulator_enabled);
            updateSimulator({ enabled: next });
        });

        const toggleAutoDrift = () => {
            const next = !(latestState?.simulator_auto);
            updateSimulator({ auto: next });
        };
        $("headerAutoBtn")?.addEventListener("click", toggleAutoDrift);
        $("simBarAutoBtn")?.addEventListener("click", toggleAutoDrift);
        $("settingsAutoToggle")?.addEventListener("change", (e) => {
            updateSimulator({ auto: e.target.checked });
        });

        $("saveLimitsBtn")?.addEventListener("click", () => {
            const minVal = Number($("simMinInput").value);
            const maxVal = Number($("simMaxInput").value);
            if (Number.isNaN(minVal) || Number.isNaN(maxVal) || minVal >= maxVal) {
                showToast("Min limit must be less than Max limit.", "error");
                return;
            }
            updateSimulator({ min_supply: minVal, max_supply: maxVal });
            showToast(`Auto-drift limits set to ${minVal}–${maxVal} W.`, "success");
        });

        // Algorithm selector (Greedy vs 0/1 Knapsack)
        document.querySelectorAll("#simAlgoSelector .seg-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
                updateSimulator({ enabled: true, algorithm: btn.dataset.algo });
                showToast(
                    btn.dataset.algo === "knapsack"
                        ? "Switched to 0/1 Knapsack (Optimal utilization)."
                        : "Switched to Greedy Priority (P1 → P5).",
                    "info",
                    2500
                );
            });
        });

        // Command Palette (Ctrl+K / Cmd+K)
        $("cmdPaletteBtn")?.addEventListener("click", openCmdPalette);
        $("cmdPalette")?.addEventListener("click", (e) => {
            if (e.target === $("cmdPalette")) closeCmdPalette();
        });
        $("cmdInput")?.addEventListener("input", (e) => {
            cmdSelectedIdx = 0;
            renderCmdList(e.target.value);
        });
        $("cmdInput")?.addEventListener("keydown", (e) => {
            const buttons = $("cmdList")?.querySelectorAll(".cmd-item") || [];
            if (e.key === "ArrowDown" && buttons.length) {
                e.preventDefault();
                cmdSelectedIdx = (cmdSelectedIdx + 1) % buttons.length;
                renderCmdList(e.target.value);
            } else if (e.key === "ArrowUp" && buttons.length) {
                e.preventDefault();
                cmdSelectedIdx = (cmdSelectedIdx - 1 + buttons.length) % buttons.length;
                renderCmdList(e.target.value);
            } else if (e.key === "Enter" && buttons[cmdSelectedIdx]) {
                e.preventDefault();
                buttons[cmdSelectedIdx].click();
            } else if (e.key === "Escape") {
                closeCmdPalette();
            }
        });
        window.addEventListener("keydown", (e) => {
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
                e.preventDefault();
                const open = !$("cmdPalette")?.classList.contains("hidden");
                open ? closeCmdPalette() : openCmdPalette();
            } else if (e.key === "Escape") {
                closeCmdPalette();
            }
        });

        $("bannerSimBtn")?.addEventListener("click", () => {
            updateSimulator({ enabled: true });
        });

        $("bannerDismissBtn")?.addEventListener("click", () => {
            bannerDismissed = true;
            $("statusBanner")?.classList.add("hidden");
        });

        $("settingsSimToggle")?.addEventListener("change", (e) => {
            updateSimulator({ enabled: e.target.checked });
        });

        // Both sliders stay synchronized and debounce API writes
        window.addEventListener("pointerup", () => { isSliderDragging = false; });
        window.addEventListener("pointercancel", () => { isSliderDragging = false; });
        const wireSlider = (sliderEl, valEl) => {
            if (!sliderEl) return;
            sliderEl.addEventListener("pointerdown", () => { isSliderDragging = true; });
            sliderEl.addEventListener("input", () => {
                const v = Number(sliderEl.value);
                if (valEl) valEl.textContent = `${v} W`;
                $("simSupplySlider").value = v;
                $("simSupplyVal").textContent = `${v} W`;
                $("settingsSupplySlider").value = v;
                $("settingsSupplyVal").textContent = `${v} W`;
                clearTimeout(sliderDebounce);
                sliderDebounce = setTimeout(() => updateSimulator({ supply: v }), 120);
            });
        };
        wireSlider($("simSupplySlider"), $("simSupplyVal"));
        wireSlider($("settingsSupplySlider"), $("settingsSupplyVal"));

        document.querySelectorAll("[data-preset]").forEach((btn) => {
            btn.addEventListener("click", () => {
                const supply = Number(btn.dataset.preset);
                updateSimulator({ enabled: true, supply });
            });
        });

        $("allOffBtn")?.addEventListener("click", sendAllOff);
        $("resetBtn")?.addEventListener("click", sendReset);
        $("settingsResetBtn")?.addEventListener("click", sendReset);

        const handleClearLogs = async () => {
            const ok = await confirmAction(
                "Clear Event Logs?",
                "This permanently deletes stored runtime logs from the local SQLite database.",
                "Clear Logs"
            );
            if (!ok) return;
            try {
                const res = await fetch("/api/events/clear", { method: "POST" });
                const result = await res.json();
                if (!res.ok || !result.ok) throw new Error(result.error || "Failed");
                showToast(`Cleared ${result.deleted} log entries.`, "success");
                fetchLogs();
            } catch (err) {
                showToast(`Could not clear logs: ${err.message}`, "error");
            }
        };
        $("clearLogsBtn")?.addEventListener("click", handleClearLogs);
        $("settingsClearLogsBtn")?.addEventListener("click", handleClearLogs);

        // Chart time range selector
        document.querySelectorAll("#rangeSelector .seg-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
                document.querySelectorAll("#rangeSelector .seg-btn").forEach((b) =>
                    b.classList.toggle("active", b === btn)
                );
                loadHistory(btn.dataset.minutes);
            });
        });

        // Log category filter
        document.querySelectorAll("#logCategoryFilter .seg-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
                document.querySelectorAll("#logCategoryFilter .seg-btn").forEach((b) =>
                    b.classList.toggle("active", b === btn)
                );
                logCategory = btn.dataset.cat;
                fetchLogs();
            });
        });

        // Log search
        $("logSearch")?.addEventListener("input", (e) => {
            logSearchQuery = e.target.value;
            clearTimeout(logSearchDebounce);
            logSearchDebounce = setTimeout(fetchLogs, 180);
        });

        // Copy buttons
        document.querySelectorAll("[data-copy]").forEach((btn) => {
            btn.addEventListener("click", async () => {
                const target = $(btn.dataset.copy);
                if (!target) return;
                try {
                    await navigator.clipboard.writeText(target.textContent.trim());
                    const orig = btn.textContent;
                    btn.textContent = "Copied";
                    setTimeout(() => { btn.textContent = orig; }, 1400);
                } catch {
                    showToast("Clipboard unavailable.", "warn");
                }
            });
        });
    }

    // ---------------------------------------------------------
    // BOOT
    // ---------------------------------------------------------
    document.addEventListener("DOMContentLoaded", () => {
        initTheme();
        initNavigation();
        initCharts();
        bindControls();
        loadHistory(selectedMinutes);
        connectStream();
    });
})();
