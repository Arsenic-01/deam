# Changelog — PowerGrid Digital Power Management Dashboard

Summary of all fixes, upgrades, firmware enhancements, and UI redesigns made compared to the original starter version.

---

## 1. Backend Architecture & Reliability

**Files:** `app.py`, `config.py`, `storage.py`, `.env.example`

| Area | Before (Original) | After (Upgraded) |
|---|---|---|
| **Configuration** | Hardcoded MQTT broker, port, topics, and `MAX_POWER` inside `app.py` | Centralized `config.py` with zero-dependency `.env` loader and `.env.example` template |
| **Security & Server Defaults** | Flask ran with `host="0.0.0.0"` and `debug=True`; no API auth or TLS option | Defaults to `HOST=127.0.0.1` and `FLASK_DEBUG=false`; optional `MQTT_USE_TLS`, MQTT username/password, and `API_TOKEN` guard (`X-API-Key` / Bearer) on mutating routes |
| **MQTT Resilience** | `client.connect()` returned `None` with no retry if HiveMQ was down at boot; raw `on_log` packet spam | `connect_async()` + `loop_start()` automatic retry, QoS 1 command publishing, thread-safe `mqtt_lock`, structured Python `logging` |
| **State Consistency** | Initial `current_load: 1100` while all devices were `on: False`; unlocked read of `state["updated_at"]` | Consistent initial state (`0 W`); strict thread-safe snapshots under `state_lock` |
| **Event Accuracy** | First MQTT packet diffed against default `False` states, logging fake `"RESTORED"` events | First-packet diff suppression (`had_previous_data` check) eliminates false boot events |
| **Circuit Condition Tracking** | `"LOAD SHED"` badge in UI was unreachable because backend never stored/derived `condition` | Explicit 4-state lifecycle (`running`, `shed`, `waiting`, `off`) accepted from firmware or derived automatically |
| **Real-Time Transport** | `500 ms` HTTP polling only | **Server-Sent Events** (`GET /api/stream`) with `2 s` heartbeat + automatic HTTP polling fallback |
| **Persistence & Analytics** | In-memory event list capped at `50` items; no telemetry history | Thread-safe SQLite (`WAL` mode) via `storage.py`, retention pruning, **LTTB downsampling**, trapezoidal energy calculation (`Wh`), peak/avg load stats, CSV exports (`/api/export/telemetry.csv`, `/api/export/events.csv`) |
| **Stale Telemetry Handling** | `10 s` timeout triggering noisy `STALE` log spam and banner popups | `30 s` default timeout; simulator mode is never marked stale; idle MQTT shows calm `IDLE` status |

### New Backend Features
- **Dual Allocation Solver** (`_solve_allocation` in `app.py`): runtime toggle between **Greedy Priority** (`P1 → P5`) and **0/1 Knapsack DP** (`50 W` step quantization).
- **Dynamic Priority Reordering**: `POST /api/priorities` reorders `P1–P5` ranks live and rebalances active loads immediately.
- **Predictive `Next shed` Tracking**: continuously reports the lowest-priority currently active circuit in `/api/state`.
- **AC Anti-Short-Cycle Cooldown**: `15 s` demo cooldown after `AC` is shed (`cooldown_remaining` exposed per appliance; cleared on `RESET` or manual `OFF`).
- **Built-in Simulator + `Auto-Drift`**: `POST /api/simulator` enables live priority-based load shedding without Wokwi, with a bounded random-walk generator (`simulator_min`–`simulator_max`, default `500–3000 W`) that auto-pauses when real MQTT/HTTP telemetry arrives.
- **Remote Reset Endpoint**: `POST /api/reset` sends `RESET` (ported from legacy script).
- **Unified Schema Ingestion**: `POST /api/telemetry` accepts both nested `snake_case` and flat ESP32 `camelCase` payloads.
- **Health Endpoint**: `GET /api/health` for lightweight monitoring.

### API Endpoint Summary

| Method | Endpoint | Status |
|---|---|---|
| `GET` | `/` | Upgraded UI |
| `GET` | `/api/state` | Upgraded |
| `POST` | `/api/telemetry` | Upgraded |
| `POST` | `/api/control` | Upgraded |
| `POST` | `/api/all-off` | Upgraded |
| `GET` | `/api/health` | **New** |
| `GET` | `/api/stream` | **New (SSE)** |
| `GET` | `/api/history?minutes=15&limit=300` | **New (LTTB)** |
| `GET` | `/api/events?category=all&q=&limit=200` | **New** |
| `POST` | `/api/events/clear` | **New** |
| `GET` | `/api/export/telemetry.csv` | **New** |
| `GET` | `/api/export/events.csv` | **New** |
| `POST` | `/api/reset` | **New** |
| `POST` | `/api/priorities` | **New** |
| `POST` | `/api/simulator` | **New** |

---

## 2. Frontend & UI Redesign (Vercel-Inspired)

**Files:** `templates/index.html`, `static/style.css`, `static/app.js`

- **Visual System**: Authentic matte **Vercel Dark** default (`#000000` / `#0a0a0a` / `#1f1f1f` hairlines) plus a **Light** theme toggle persisted in `localStorage`.
- **Typography & Icons**: `Geist` + `Geist Mono` (`tabular-nums`) and uniform inline Lucide-style SVGs (removed emoji clutter).
- **Header & Honest Status**:
  - Sticky frosted top bar with breadcrumb (`powergrid / load-controller`).
  - Removed the misleading `● Live` SSE dot beside `Ctrl K` so the single status badge (`WAITING` / `SIMULATOR` / `LIVE MQTT` / `IDLE`) is accurate.
  - Uniform `32px`-height header controls (`Find… Ctrl K`, `Auto-Drift`, `Simulate / Stop Sim`, theme toggle).
  - Calm notice banners using subtle `2px` left accent stripes with a `×` dismiss button (removed aggressive yellow `TELEMETRY STALE` popup).
- **Responsive Navigation**: Replaced the sidebar (which vanished on mobile via `display: none`) with a horizontally scrollable tab bar (`Overview`, `Load Management`, `Logs`, `Settings`) plus smooth tab fade-in animations and `:focus-visible` keyboard outlines.
- **Command Palette (`Ctrl+K` / `Cmd+K`)**: Keyboard-navigable quick launcher for tabs, theme toggle, simulator, `Auto-Drift`, `Greedy ↔ Knapsack`, per-circuit toggles, CSV exports, `All Off`, and `Reset`.
- **Zero-Flicker Keyed DOM Patching**: Replaced full `innerHTML = ""` re-renders every `500 ms` with in-place row updates and pending command locks that wait for confirmation or timeout.
- **Charts & Visualizations**:
  - Pinned Chart.js to `4.4.7`.
  - Fixed duplicate poll plotting — chart now appends real telemetry samples only.
  - Added time-window selector (`1m`, `5m`, `15m`, `1h`, `All`) backed by SQLite + LTTB downsampling.
  - Replaced hardcoded `3000 W` bar scaling with dynamic capacity scaling.
  - Added **Load Allocation** doughnut chart and stacked **Power Budget Allocation** bar.
- **Load Management Enhancements**:
  - `Greedy | Knapsack` segmented toggle.
  - `Auto-Drift` button with rotating icon + `Min Limit (W)` / `Max Limit (W)` controls in Settings.
  - `Next shed` indicator badge and `Cooldown Xs` countdown pill.
  - `▲ / ▼` buttons for live priority reordering (`P1–P5`).
  - Confirmation modal for destructive actions (`All Off`, `Reset`, `Clear Logs`) and bottom-right toast stack.
- **Runtime Logs Console**: Displays up to `200` persisted SQLite entries (up from `15`) with live search, category filter pills (`All`, `Shed`, `Restored`, `Commands`, `MQTT`, `Errors`), CSV export, and Clear Logs.
- **Settings Tab**: Simulator switch & presets, copyable MQTT broker/topic configuration cards, data exports, and controller reset actions.

---

## 3. Wokwi / ESP32 Firmware & Circuit

**Files:** `wokwi/sketch.ino`, `wokwi/diagram.json`, `wokwi/libraries.txt`

### Critical Bugs Fixed
1. **Shorted Reset Button**: Original `diagram.json` wired `btn1:1.l` to `esp:4` and `btn1:1.r` to `esp:GND.3` (internally tied on `wokwi-pushbutton`), permanently pulling `GPIO 4` LOW. Fixed to **`1.l ↔ 2.r`**.
2. **Reversed Buzzer Polarity**: Corrected `bz1:2` (positive/signal) → `esp:33` and `bz1:1` (negative/GND) → `esp:GND.3`.
3. **Mismatched Labels & Off-Canvas Parts**: Repositioned buzzer (was at `left: -593.4`), aligned every label with its LED, and replaced green wire spaghetti with color-coded wiring.
4. **Relay Chatter & Oscillation**: Eliminated restore-before-shed loop oscillation by adding 4-sample ADC smoothing, `10 W` quantization, `600 ms` restore cooldown, and `20 W` restore hysteresis.
5. **Deprecated JSON API & LCD Flicker**: Migrated from `StaticJsonDocument<512>` to `ArduinoJson v7` `JsonDocument`, fixed `PubSubClient::publish()` byte-buffer overload, and switched LCD updates to diff-only row writes.

### Enhancements
- **`wokwi/sketch.ino`**:
  - Unified `P1 → P5` `Appliance` struct matching `config.py` 1:1.
  - Added full MQTT command support: `<CMD>:ON/OFF`, `ALL_OFF`, `RESET`, and `AUTO:ON/OFF`.
  - Added `{key}Requested` and `{key}Condition` (`running`, `shed`, `waiting`, `off`) to telemetry JSON (`768`-byte buffer).
  - Non-blocking `millis()`-based WiFi & MQTT reconnection (continues shedding offline).
  - Onboard `GPIO 2` MQTT/WiFi status LED, LCD MQTT flag (`M`/`!`), and active shed list on Row 1.
- **`wokwi/diagram.json`** (**25 parts, 48 connections**):
  - Organized 3-column layout: 5 `wokwi-relay-module` channels (`npn` active-HIGH) with `220Ω` resistors and color-matched labeled LEDs (left), ESP32 + Potentiometer starting near `1800 W` (`value: "533"`) (center), blue/white I2C 16×2 LCD + green `RESET` button (shortcut `R`) + piezo buzzer (right).
  - Preserved all original ESP32 GPIO assignments (`13, 14, 27, 26, 25, 34, 4, 33, 21, 22`).
- **`wokwi/libraries.txt`**:
  - Pinned versions: `LiquidCrystal_I2C@1.1.2`, `PubSubClient@2.8.0`, `ArduinoJson@7.3.0`.

---

## 4. Cleanup, Testing & Documentation

- **Removed** unused legacy `templates/script.js` and duplicate `!important` rules in `static/style.css`.
- **Added** `tests/test_app.py` covering **17 unit & integration tests** (`pytest` — **17/17 passing**):
  - Dashboard render, initial state consistency, power validator bounds
  - First-packet diff suppression, derived & explicit `shed` condition
  - MQTT `camelCase` ingestion, simulator shedding & controls, invalid supply rejection
  - `API_TOKEN` 401 guard, SQLite history & CSV exports, simulator never marked stale
  - `Auto-Drift` bounds & manual override, `Knapsack` solver & `next_to_shed`
  - `AC` cooldown & reset clear, `POST /api/priorities` validation, LTTB spike preservation, clear events audit entry
- **Verified** JavaScript syntax cleanly with `node --check static/app.js`.
- **Added** `.gitignore` and `.env.example`.
- **Updated** `README.md` with accurate setup, API reference, testing, and safety notes.
