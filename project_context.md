# PowerGrid — Complete Project Context & Technical Dossier

> **Purpose:** Single consolidated source of truth for building:
> 1. **Technical Stakeholder Presentation (PPT)**
> 2. **IEEE-Format Research Paper**
> 3. **Patent Disclosure / Provisional Patent Application**

> [!NOTE]
> All specifications, endpoints, pins, algorithms, and test results below reflect the actual implemented repository at `c:\Users\vedbh\OneDrive\Desktop\digital_power_dashboard`. Prototype limitations (simulated loads, no live mains hardware) are explicitly stated for IEEE peer-review rigor and patent accuracy.

---

## 1. Executive Summary

- **Project Title:** **PowerGrid** — *Digital Power Management & Automatic Priority-Based Load Shedding System*
- **Problem Statement:** When available electrical supply (grid, solar microgrid, inverter, or generator) drops below aggregate appliance demand, unmanaged systems trip main breakers or suffer brownouts—cutting power indiscriminately to critical loads (safety lighting, computing/monitoring) alongside deferrable loads (HVAC, water pumps).
- **Solution:** An end-to-end cyber-physical prototype pairing an **ESP32 microcontroller controller** (simulated in Wokwi with relay-switched LED circuits, 16×2 I2C LCD, piezo alert buzzer, potentiometer supply sensor, and hardware reset button) with a **Flask + MQTT + Server-Sent Events (SSE) + SQLite web dashboard** featuring:
  - Priority-tiered automatic load shedding and restoration (`P1 Critical` → `P5 Sheddable`)
  - Dual allocation solver (`Greedy Priority` vs. `0/1 Knapsack` dynamic programming)
  - Four-state circuit lifecycle tracking (`running`, `shed`, `waiting`, `off`)
  - Compressor **anti-short-cycle cooldown** protection (`15 s` demo cooldown for AC)
  - Live **priority reordering** (`P1 ↔ P5`) and **`Next shed`** predictive UI tag
  - **Built-in software simulator** with **`Auto-Drift`** bounded random-walk grid fluctuation mode
  - Persistent **SQLite time-series storage**, **LTTB downsampling**, trapezoidal energy estimation (`Wh`), searchable event logs, and CSV exports
  - Modern **Vercel-inspired** dark/light dashboard with `Ctrl+K` command palette and keyed zero-flicker DOM patching.

---

## 2. System Architecture

```mermaid
flowchart LR
    subgraph EDGE["Edge Controller (ESP32 / Wokwi)"]
        POT["Potentiometer (GPIO 34)<br/>500-3000 W Supply"]
        BTN["Reset Button (GPIO 4)<br/>Active-LOW, Debounced"]
        MCU["ESP32 DevKitC V4<br/>Priority Balancer + EMA/SMA<br/>+ Cooldown + Hysteresis"]
        LCD["16x2 I2C LCD (0x27)<br/>GPIO 21 SDA / 22 SCL"]
        BZ["Piezo Buzzer (GPIO 33)<br/>Audio Alerts"]
        REL["5x Relay Modules (NPN)<br/>+ 220Ω + Color LEDs"]
        POT --> MCU
        BTN --> MCU
        MCU --> LCD
        MCU --> BZ
        MCU --> REL
    end

    subgraph BROKER["MQTT Message Broker"]
        MQTT["HiveMQ (TCP 1883 / TLS 8883)<br/>telemetry & command topics"]
    end

    subgraph SERVER["Backend Server (Flask + Python)"]
        ING["MQTT Subscriber &<br/>Unified REST Validator"]
        ENG["State Engine (Thread-Safe)<br/>Condition Derivation +<br/>Greedy / 0-1 Knapsack"]
        SIM["Built-in Simulator<br/>Auto-Drift + AC Cooldown"]
        DB[("SQLite (WAL Mode)<br/>Telemetry + Events<br/>+ LTTB Downsampler")]
        SSE["SSE Broadcaster<br/>/api/stream"]
        ING --> ENG
        SIM --> ENG
        ENG --> DB
        ENG --> SSE
    end

    subgraph CLIENT["Web Dashboard (Browser)"]
        UI["Vercel-Style SPA<br/>Overview | Load Mgmt | Logs | Settings<br/>Chart.js 4.4.7 + Ctrl+K Palette"]
    end

    MCU -- "JSON Telemetry (2s / on change)" --> MQTT
    MQTT -- "Commands (QoS 1)" --> MCU
    MQTT <--> ING
    SSE -- "Real-Time State & Telemetry" --> UI
    UI -- "REST Controls (/api/control, /api/priorities, ...)" --> SERVER
```

---

## 3. Repository & Technology Inventory

### Core Files

| File | Size | Role |
|---|---|---|
| `app.py` | ~46.7 KB | Flask server, MQTT async client, thread-safe state engine, SSE broadcaster, Greedy/Knapsack allocator, simulator with Auto-Drift & AC cooldown, REST APIs |
| `config.py` | ~5.0 KB | Zero-dependency `.env` loader, typed env configuration, single-source-of-truth appliance registry (`APPLIANCES`) |
| `storage.py` | ~14.2 KB | Thread-safe SQLite store (`WAL` mode), retention pruning, trapezoidal `Wh` energy integration, LTTB downsampling, CSV export |
| `templates/index.html` | ~34.0 KB | Dashboard shell (`Overview`, `Load Management`, `Logs`, `Settings`), modals, `Ctrl+K` command palette |
| `static/style.css` | ~39.4 KB | Vercel-inspired Dark/Light design system (`Geist` & `Geist Mono`), responsive layout, animations |
| `static/app.js` | ~64.3 KB | SSE client with polling fallback, keyed DOM patching, Chart.js 4.4.7 line & doughnut charts, command reconciliation, `Ctrl+K` palette |
| `wokwi/sketch.ino` | ~19.6 KB | Enhanced ESP32 firmware matching dashboard protocol 1:1 (`ArduinoJson v7`, `PubSubClient`, `LiquidCrystal_I2C`) |
| `wokwi/diagram.json` | ~6.9 KB | Clean 3-column Wokwi circuit (**25 parts, 48 connections**) with 5 relay modules, LEDs, LCD, buzzer, potentiometer, reset button |
| `wokwi/libraries.txt` | 129 B | Pinned Wokwi libraries: `LiquidCrystal_I2C@1.1.2`, `PubSubClient@2.8.0`, `ArduinoJson@7.3.0` |
| `tests/test_app.py` | ~12.4 KB | Automated `pytest` suite (**17 passing tests**) |
| `.env.example` | 769 B | Template for broker, TLS, topics, limits, simulator, `API_TOKEN`, SQLite path |
| `requirements.txt` | 36 B | `Flask>=3.0,<4.0`, `paho-mqtt>=2.1,<3.0` |
| `README.md` | ~4.0 KB | Setup, API table, testing & safety notes |

### Key Dependencies & Versions
- **Backend:** Python 3.10+, Flask `>=3.0,<4.0`, `paho-mqtt >=2.1,<3.0`, stdlib `sqlite3`, `threading`, `queue`, `csv`, `logging`.
- **Frontend:** Vanilla ES6 JS, Chart.js `4.4.7` (pinned CDN), `Geist` + `Geist Mono` fonts with system fallbacks.
- **Embedded (Wokwi/ESP32):** `WiFi.h`, `Wire.h`, `LiquidCrystal_I2C@1.1.2`, `PubSubClient@2.8.0`, `ArduinoJson@7.3.0`.
- **Testing:** `pytest` (verified `17/17` passed in `1.37 s`) + `node --check static/app.js`.

---

## 4. Hardware & Wokwi Circuit Specification

### Appliance Registry (Default Priority Order `P1 → P5`)

| Priority | Appliance | Tier | Rated Power | ESP32 GPIO | Relay / LED | LED Color | MQTT Key | Command Prefix |
|---|---|---|---|---|---|---|---|---|
| **P1** | Emergency Light | Critical | `100 W` | `GPIO 13` | `relay_emg` / `led_emg` | Green | `emergency` | `EMERGENCY` |
| **P2** | Computer | High | `300 W` | `GPIO 27` | `relay_cmp` / `led_cmp` | Blue | `computer` | `COMPUTER` |
| **P3** | Fan | Medium | `200 W` | `GPIO 25` | `relay_fan` / `led_fan` | Purple | `fan` | `FAN` |
| **P4** | Water Pump | Low | `500 W` | `GPIO 26` | `relay_pmp` / `led_pmp` | Orange | `pump` | `PUMP` |
| **P5** | AC | Sheddable | `800 W` | `GPIO 14` | `relay_ac` / `led_ac` | Red | `ac` | `AC` |

- **Total Connected Rated Load (all 5 ON):** `100 + 300 + 200 + 500 + 800 = 1900 W`
- **Simulated Supply Range (ESP32 Potentiometer / Default Auto-Drift):** `500 W – 3000 W` (`10 W` quantization)

### Peripheral Connections (`board-esp32-devkit-c-v4`)

| Peripheral | Pin(s) | Notes |
|---|---|---|
| Potentiometer (`pot1`) | `SIG → GPIO 34`, `VCC → 3V3`, `GND → GND.1` | Initial `value: "533"` (~1800 W) |
| Reset Pushbutton (`btn_reset`) | `1.l → GPIO 4`, `2.r → GND.3` | Active-LOW (`INPUT_PULLUP`), 50 ms debounce, keyboard key `R` |
| Piezo Buzzer (`bz1`) | `2 (+) → GPIO 33`, `1 (−) → GND.3` | `mode: "smooth"`, `volume: "0.2"`, distinct shed/restore/reset tones |
| I2C 16×2 LCD (`lcd1`) | `SDA → GPIO 21`, `SCL → GPIO 22`, `VCC → 5V`, `GND → GND.2` | Address `0x27`, diff-based flicker-free updates, MQTT flag `M`/`!` |
| Onboard Status LED | `GPIO 2` | Solid = MQTT connected, slow blink = WiFi only, fast blink = offline |
| Relay Channels (×5) | `IN → GPIO`, `VCC → 5V`, `GND → GND.1`, `COM → 3V3`, `NO → 220Ω → LED → GND` | NPN active-HIGH (`HIGH` energizes relay & closes `COM–NO`) |

### Engineering Bugs Caught & Resolved in Original Wokwi Prototype
1. **Shorted reset button:** Original `diagram.json` connected `btn1:1.l` and `btn1:1.r` (internally tied), permanently pulling `GPIO 4` LOW. Fixed to `1.l ↔ 2.r`.
2. **Reversed buzzer polarity:** Fixed `bz1:2` (signal) to `GPIO 33` and `bz1:1` (GND) to `GND.3`.
3. **Relay chatter & oscillation:** Original `loop()` called `restoreLoad()` right before shedding without smoothing/cooldown. Added 4-sample smoothing, `10 W` quantization, `600 ms` restore cooldown, and `20 W` restore hysteresis.
4. **Protocol mismatch:** Added full `REQUESTED` + `CONDITION` telemetry fields and all remote commands (`<CMD>:ON/OFF`, `ALL_OFF`, `RESET`, `AUTO:ON/OFF`).
5. **LCD flicker & deprecated JSON API:** Migrated to diff-based LCD row writes and `ArduinoJson@7.3.0` (`JsonDocument`).

---

## 5. Communication Protocols & API Reference

### MQTT Topics (Configurable via `.env`)
- **Broker:** `broker.hivemq.com:1883` (supports TLS port `8883` + username/password via `MQTT_USE_TLS=true`)
- **Telemetry Topic:** `power_management/goutami/telemetry`
- **Command Topic:** `power_management/goutami/command`

**Telemetry JSON Payload (ESP32 → Broker → Flask):**
```json
{
  "availablePower": 1800,
  "currentLoad": 1400,
  "remainingPower": 400,
  "status": "POWER BALANCED",
  "timestamp": 124500,
  "emergency": true,  "emergencyRequested": true,  "emergencyCondition": "running",
  "computer": true,   "computerRequested": true,   "computerCondition": "running",
  "fan": true,        "fanRequested": true,        "fanCondition": "running",
  "pump": false,      "pumpRequested": false,      "pumpCondition": "off",
  "ac": true,         "acRequested": true,         "acCondition": "running"
}
```

**Supported Commands (Flask → Broker → ESP32, QoS 1):**
- `<PREFIX>:ON` / `<PREFIX>:OFF` where `<PREFIX> ∈ {EMERGENCY, COMPUTER, FAN, PUMP, AC}`
- `ALL_OFF` — switches off all circuits and cancels requests
- `RESET` — restores default desired requests and clears cooldowns
- `AUTO:ON` / `AUTO:OFF` — enables/disables autonomous grid-drift supply simulation on ESP32

### REST & Streaming Endpoints (Flask)

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/` | Render dashboard web app |
| `GET` | `/api/health` | Lightweight status (`ok`, `mqtt_connected`, `simulator_enabled`, `data_reliability`) |
| `GET` | `/api/state` | Full snapshot: power, reliability, appliances (`condition`, `cooldown_remaining`), `next_to_shed`, `priority_order`, stats, public config |
| `GET` | `/api/stream` | **Server-Sent Events** (`state` + `telemetry` events, 2 s heartbeat) |
| `GET` | `/api/history?minutes=15&limit=300` | SQLite time-series samples with **LTTB downsampling** (`1`, `5`, `15`, `60`, `all`) |
| `GET` | `/api/events?category=all&q=&limit=200` | Filterable, searchable persistent SQLite event logs |
| `POST` | `/api/events/clear` | Clear stored logs (token-guarded if `API_TOKEN` set) |
| `GET` | `/api/export/telemetry.csv` | Download telemetry history CSV |
| `GET` | `/api/export/events.csv` | Download event log CSV |
| `POST` | `/api/control` | Control single appliance (`{"appliance": "AC", "action": "ON"}`) |
| `POST` | `/api/all-off` | Send `ALL_OFF` |
| `POST` | `/api/reset` | Send `RESET` |
| `POST` | `/api/priorities` | Reorder priority tiers (`{"order": ["Emergency Light", ...]}`) |
| `POST` | `/api/simulator` | Configure `{ enabled, supply, auto, min_supply, max_supply, algorithm }` |
| `POST` | `/api/telemetry` | HTTP telemetry ingestion (supports both nested `snake_case` and flat `camelCase`) |

---

## 6. Algorithms & Mathematical Formulations

### 6.1 Four-State Circuit Lifecycle Finite State Machine (FSM)
Each appliance transitions cleanly across 4 explicit states:
- **`running`**: `on = true`
- **`shed`**: `on = false, requested = true`, and previously `running` (or explicitly flagged `shed`)
- **`waiting`**: `on = false, requested = true`, never started due to insufficient headroom (or in cooldown)
- **`off`**: `on = false, requested = false`

First telemetry packet after server boot skips transition diffing (`had_previous_data == False`) to eliminate false `"RESTORED"` boot log entries.

### 6.2 Load Allocation Solvers (`_solve_allocation`)
Let supply capacity be $S$ (Watts) and candidate requested, non-cooldown appliances be $\{(a_i, w_i, r_i)\}_{i=1}^{n}$, sorted by priority rank $r_i \in \{1, \dots, n\}$.

1. **Greedy Priority (`algorithm = "greedy"`):**
   - Time complexity: $O(n \log n)$
   - Iterates $i = 1 \dots n$; enables $a_i$ iff $\text{used} + w_i \le S$.

2. **0/1 Knapsack Dynamic Programming (`algorithm = "knapsack"`):**
   - Quantization step: $\Delta = 50\text{ W}$, discrete capacity $C = \lfloor S / \Delta \rfloor$.
   - Discrete weight: $\tilde{w}_i = \lceil w_i / \Delta \rceil$.
   - Utility score (current implementation):
     $$v_i = (n - \text{idx}_i) \cdot 1000 + w_i$$
   - DP recurrence:
     $$DP[i][c] = \max\big(DP[i-1][c],\; DP[i-1][c - \tilde{w}_i] + v_i\big) \quad (\tilde{w}_i \le c)$$
   - Complexity: $O(n \cdot C)$ — for $n = 5, S = 3000\text{ W}, \Delta = 50\text{ W} \Rightarrow C = 60 \implies 300$ operations (< 0.1 ms).
   - *Design Note for Paper:* The factor `1000` intentionally makes priority **lexicographically dominant** (never sacrifices a higher-priority load for a lower-priority load) while packing residual capacity cleanly. Replacing `v_i` with tunable utility weights enables exploring **priority-vs-utilization trade-offs** (e.g., increasing supply utilization from ~60% to ~90% when a lower-priority load fills stranded headroom).

### 6.3 Anti-Chatter, Hysteresis & Compressor Cooldown
- **Firmware (ESP32):** 4-sample moving average + `10 W` quantization + `600 ms` post-shed restore cooldown + `20 W` restore hysteresis margin.
- **Dashboard Simulator:** `AC` anti-short-cycle cooldown (`AC_COOLDOWN_SECONDS = 15 s` demo scale; maps to 3–5 min in real HVAC systems). While cooling down, `AC` is excluded from candidate selection even if supply surges back. Cleared on `RESET` or manual `OFF`.

### 6.4 LTTB Time-Series Downsampling (`_lttb_downsample`)
Preserves visual fidelity of brownouts and load spikes when SQLite rows exceed chart budget ($k \le 300$):
- Retains endpoints $p_0$ and $p_{n-1}$.
- Splits interior points into $k - 2$ buckets and selects the point forming the **largest triangle area** with the previously selected point and the centroid of the next bucket.

### 6.5 Energy Integration (Trapezoidal Rule)
Computed from stored SQLite telemetry samples with gap capping ($\Delta t \le 60\text{ s}$ so offline periods never inflate totals):
$$E_{\text{Wh}} = \sum_{\substack{0 < \Delta t_k \le 60}} \frac{P_{k-1} + P_k}{2} \cdot \frac{\Delta t_k}{3600}$$

### 6.6 Bounded Auto-Drift Generator (`_step_auto_supply`)
Simulates real-world grid/solar variability within $[S_{\min}, S_{\max}]$ (default `500–3000 W`):
- `78%` probability: smooth step bounded by $\pm \max(30, 0.14 \cdot (S_{\max} - S_{\min}))$
- `22%` probability: sharper dip/surge moving $45\%\text{–}85\%$ toward a random target in $[S_{\min}, S_{\max}]$
- Output quantized to `10 W` steps; auto-pauses when user drags the manual slider.

---

## 7. Security, Reliability & Verification Summary

- **Thread safety:** Separate `state_lock`, `mqtt_lock`, `sim_lock`, and SQLite WAL lock (never nested to avoid deadlocks).
- **Resilient MQTT:** `connect_async()` + `loop_start()` retries automatically even if broker is down at boot; supports TLS (`MQTT_USE_TLS=true`) and username/password credentials.
- **API & server hardening:** Safe defaults (`HOST=127.0.0.1`, `FLASK_DEBUG=false`), optional Bearer / `X-API-Key` token guard (`API_TOKEN`) on mutating routes, strict input validation (rejects booleans/out-of-range/unknown appliances).
- **Calm reliability UX:** Simulator mode never triggers false stale alerts; default idle timeout `30 s`; honest single environment badge (removed misleading SSE `Live` indicator).
- **Automated Verification (`tests/test_app.py`):** **17/17 tests passing (`pytest`)** + `node --check static/app.js`:
  - Page render, initial state consistency, power validator bounds
  - First-packet diff suppression, explicit & derived `shed` condition
  - MQTT `camelCase` ingestion, simulator priority shedding & manual controls
  - Bad supply rejection, `API_TOKEN` 401 guard, SQLite history & CSV exports
  - Simulator never marked stale, Auto-Drift bounds & manual override
  - Knapsack solver & `next_to_shed`, AC anti-short-cycle cooldown & reset clear
  - Dynamic priority reordering validation (`POST /api/priorities`), LTTB spike preservation, clear events audit entry.

### Honest Prototype Limitations (Important for Paper & Patent!)
1. **Simulated loads only:** Wokwi models relay-switched LEDs rather than AC mains current/voltage sensors (e.g., ACS712 / PZEM-004T) or solid-state/mechanical mains relays.
2. **Public broker default:** Out-of-the-box config targets `broker.hivemq.com:1883` for easy simulation demos; real deployments require private TLS broker (`8883`) + auth.
3. **Demo-scaled timings:** `15 s` AC cooldown approximates 3–5 min physical compressor protection.
4. **No live power-factor / reactive power measurement** yet (single scalar active-power Watts model).

---

## 8. Technical Stakeholder Presentation (PPT) — Slide Outline

1. **Title Slide:** PowerGrid — Intelligent Priority-Based Load Shedding & Real-Time Energy Dashboard.
2. **The Problem:** Breaker trips, brownouts, indiscriminate shutdowns, zero visibility into load priority or recovery.
3. **Solution Overview:** Closed-loop ESP32 edge controller + MQTT + Flask SSE + SQLite + Vercel-grade web console.
4. **System Architecture:** Embed the Mermaid diagram from Section 2 + key latency/reliability highlights.
5. **Hardware / Wokwi Digital Twin:** 3-column relay-switched schematic (`P1`–`P5`), pinout table, hardware bugs fixed (shorted button, buzzer polarity, chatter).
6. **Smart Shedding Engine:** 4-state FSM (`running` / `shed` / `waiting` / `off`), `Greedy` vs `0/1 Knapsack`, dynamic priority reordering (`▲`/`▼`), `Next shed` indicator.
7. **Reliability & Protection Features:** Anti-chatter hysteresis, `15 s` AC compressor cooldown, async MQTT reconnect, `API_TOKEN`, calm idle telemetry handling.
8. **Dashboard Demo Highlights:** Screenshot/live demo of Dark/Light Vercel UI, `Supply vs Demand` (LTTB), `Load Allocation` donut, `Auto-Drift` random grid simulator, `Ctrl+K` command palette.
9. **Testing & Validation:** `17/17` automated pytest checks, zero-flicker keyed DOM patching, SQLite WAL persistence & CSV export.
10. **Roadmap to Production Hardware:** Swap potentiometer/LEDs for PZEM-004T + opto-isolated relays/SSR, deploy private HiveMQ Cloud/EMQX TLS broker, add predictive `dP/dt` pre-shedding & ToU tariff savings.
11. **Q&A / Live Demo.**

---

## 9. IEEE-Format Research Paper — Structured Outline

- **Suggested Title:** *Design and Implementation of a Real-Time Cyber-Physical Power Management System with Hybrid Priority-Knapsack Load Shedding and Anti-Short-Cycle Protection*
- **Abstract (~200 words):** Problem of unmanaged supply deficits in microgrids; proposed ESP32-MQTT-SSE architecture; four-state lifecycle; dual Greedy/0-1 Knapsack allocator; AC cooldown & hysteresis; LTTB downsampling; verification results in Wokwi simulation & automated test suite.
- **Keywords:** *Automatic Load Shedding, ESP32, MQTT, 0/1 Knapsack, Smart Microgrid, Server-Sent Events, LTTB Downsampling, Anti-Short-Cycle Protection.*
- **I. Introduction:** Growth of variable renewable/backup microgrids, failure modes of binary breaker tripping, contributions bullet list (5 concrete contributions from Sections 4–6).
- **II. Related Work:** Compare fixed-threshold relay controllers, cloud-polling dashboards, rule-based HEMS, and optimization-based load schedulers (highlight gap: low-cost edge-cloud sync with explicit 4-state lifecycle, user-reorderable priorities, compressor protection, and LTTB-preserved telemetry).
- **III. System Architecture & Hardware-in-the-Loop Prototype:** Edge layer (ESP32, pinout, relay circuit, Wokwi twin), MQTT QoS 1 transport, Flask+SSE+SQLite cloud/local server, Vercel-style SPA frontend. Include architecture diagram & JSON schema.
- **IV. Algorithms & Control Logic:** Formalize 4-state FSM, Greedy vs. 0/1 Knapsack DP equations, hysteresis/cooldown rules, bounded Auto-Drift stochastic supply model, LTTB algorithm, and trapezoidal energy integral.
- **V. Implementation & Testing:** Software stack, thread-safety/locking design, resolved hardware/firmware defects, `17/17` automated unit/integration test matrix, representative test scenarios (`450 W` brownout, `1000 W` constrained, `1800 W` nominal, `2500 W` abundant, cooldown recovery).
- **VI. Results & Discussion:**
  - *Recommended live experiment to run before submission:* Sweep `Auto-Drift` or fixed supply levels (`500–2500 W`) comparing **Greedy vs. Knapsack (balanced utility weights)** on Utilization %, Priority Satisfaction Score, Shed Event Count (with vs. without hysteresis/cooldown), and SSE update latency vs. 500 ms HTTP polling.
- **VII. Limitations & Future Work:** Real mains sensing (PZEM-004T / ACS712), power-factor awareness, `dP/dt` predictive pre-shedding, ToU tariff optimization, MQTT TLS/mutual auth in hardware.
- **VIII. Conclusion.**

---

## 10. Patent Disclosure & Novelty Positioning

> [!IMPORTANT]
> The notes below are **technical disclosure preparation** for discussion with a registered patent attorney (not legal advice). Conduct a formal prior-art search before filing.

### Candidate Invention Title
*Closed-Loop Cyber-Physical Power Load Management System Combining Dynamic Priority-Weighted Knapsack Allocation, Explicit Multi-State Shed Lifecycle, and Compressor Anti-Short-Cycle Recovery*

### Potentially Differentiating Technical Features (Focus for Claims)
1. **Explicit Four-State Synchronized Telemetry & Recovery Protocol:** Differentiating `requested` intent from physical `active` state via `{running, shed, waiting, off}` condition tags synchronized across edge firmware and cloud/web UI, combined with first-packet diff suppression to prevent false recovery logs on controller restart.
2. **Runtime-Switchable Hybrid Allocator (`Greedy` ↔ Quantized `0/1 Knapsack` DP) with Live Priority Reordering:** Allowing operators to dynamically mutate priority rank order (`P1–PN`) and switch between strict sequential shedding and quantized dynamic-programming packing while preserving higher-priority dominance and surfacing a predictive `Next shed` target before overload.
3. **Integrated Compressor Cooldown + Post-Shed Hysteresis Gating:** Automatically excluding inductive/HVAC circuits from the Knapsack/Greedy candidate set during post-shed cooldown (`cooldown_remaining > 0`), preventing short-cycling while allowing non-inductive loads to immediately consume the freed supply headroom.
4. **Adaptive Dual-Source Simulation & Auto-Yield Mechanism:** Built-in bounded stochastic supply simulator (`Auto-Drift`) coupled directly to the same state engine, automatically yielding control upon receipt of authentic edge MQTT/HTTP telemetry without manual mode switching.
5. **Gap-Capped Energy Accounting + LTTB-Preserved Persistent Logging:** Combining SQLite WAL persistence with LTTB peak-preserving downsampling and capped trapezoidal integration ($\Delta t \le 60\text{ s}$) for accurate visual and numeric audit trails over intermittent IoT links.

### Draft Independent Claim Skeleton (System + Method)
- **Claim 1 (System):** A digital power management system comprising: (a) an edge controller coupled to a supply sensor and a plurality of relay-switched load circuits; (b) a telemetry broker transporting per-circuit actual state, requested state, and explicit lifecycle condition (`running`, `shed`, `waiting`, `off`); (c) a state engine executing a selectable load allocation module (greedy priority or quantized 0/1 Knapsack DP) over eligible circuits excluding circuits in active post-shed cooldown; (d) a dynamic priority-ordering interface reordering ranks at runtime; and (e) a persistent telemetry store applying peak-preserving downsampling for visualization.
- **Claim 2 (Dependent — Cooldown & Headroom Redistribution):** Wherein when an inductive circuit is shed and enters a post-shed cooldown period, remaining power headroom is dynamically reallocated to other eligible requested circuits until cooldown expires.
- **Claim 3 (Dependent — Predictive Next-to-Shed Indicator):** Wherein the system continuously identifies and displays the lowest-priority currently active circuit designated as the next circuit to shed prior to an overload event.
- **Claim 4 (Dependent — Auto-Yielding Built-in Simulator):** Wherein a local bounded random-walk supply simulator feeds the same allocation engine and automatically yields upon receipt of live external telemetry.
- **Claim 5 (Dependent — First-Packet Diff Suppression & Anti-Chatter):** Wherein initial telemetry ingestion suppresses state-transition event logging, and edge firmware enforces ADC smoothing, quantization, restore cooldown, and hysteresis margins.
- **Claim 6 (Method):** Corresponding computer-implemented method executing steps (a)–(e) above.
