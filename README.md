# PowerGrid — Digital Power Management Dashboard

A real-time Flask + MQTT web dashboard for the **ESP32 / Wokwi Automatic Load-Shedding** prototype, featuring a crisp Vercel-inspired dark/light UI, Server-Sent Events (SSE), SQLite telemetry persistence, and a built-in priority load-shedding simulator.

## Features

- **Real-time SSE stream** (`/api/stream`) with automatic HTTP polling fallback
- **Authentic Vercel-style UI** with Dark/Light theme toggle, horizontal navigation tabs, `Geist` / `Geist Mono` typography, connected KPI strip, and keyed DOM updates (zero flicker)
- **Accurate circuit states**: distinguishes `Running`, `Load Shed`, `Waiting`, and `Off` with priority tiers (`P1 Critical` → `P5 Sheddable`)
- **Live analytics**: `Supply vs. Demand` time-windowed chart (`1m` / `5m` / `15m` / `1h` / `All`), `Load Allocation` doughnut chart, stacked power budget bar, peak load & estimated energy (`Wh`)
- **Built-in simulator mode**: toggle directly from the header or Settings and drag the live supply slider (`0–3000 W`) to watch automatic priority-based shedding and restoration (auto-pauses when real MQTT/HTTP telemetry arrives)
- **Persistent SQLite storage**: telemetry history and runtime logs survive restarts, with category filters, search, and CSV export
- **Resilient MQTT client**: async connect with automatic retries, optional TLS (`8883`), username/password auth, and environment-variable configuration
- **Remote control API**: per-circuit `ON`/`OFF`, `ALL_OFF`, and `RESET`, plus optional `API_TOKEN` protection

## Quick Start

1. Install Python 3.10+.
2. Install dependencies:

   ```bash
   pip install -r requirements.txt
   ```

3. *(Optional)* Copy `.env.example` to `.env` to configure MQTT broker, TLS, topics, simulator mode, or `API_TOKEN`.
4. Run the dashboard:

   ```bash
   python app.py
   ```

5. Open `http://127.0.0.1:5000`.

> No ESP32 connected? Click **Simulate** in the top bar (or set `SIMULATOR_MODE=true` in `.env`) to preview live load shedding immediately.

## API Reference

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Dashboard web interface |
| `GET` | `/api/health` | Lightweight health & MQTT status check |
| `GET` | `/api/state` | Full current state, stats, and public config |
| `GET` | `/api/stream` | Server-Sent Events (`state` and `telemetry` events) |
| `GET` | `/api/history?minutes=15` | Historical telemetry samples (`1`, `5`, `15`, `60`, `all`) |
| `GET` | `/api/events?category=all&q=` | Filtered, searchable SQLite event log |
| `POST` | `/api/events/clear` | Clear stored event logs |
| `GET` | `/api/export/telemetry.csv` | Download telemetry history as CSV |
| `GET` | `/api/export/events.csv` | Download event log as CSV |
| `POST` | `/api/control` | Control one appliance (`{"appliance": "AC", "action": "ON"}`) |
| `POST` | `/api/all-off` | Send `ALL_OFF` command |
| `POST` | `/api/reset` | Send `RESET` command |
| `POST` | `/api/simulator` | Toggle simulator / set supply (`{"enabled": true, "supply": 1200}`) |
| `POST` | `/api/telemetry` | Push telemetry (accepts both `snake_case` nested and ESP32 `camelCase` flat payloads) |

Example `POST /api/telemetry` payload:

```json
{
  "available_power": 1800,
  "current_load": 1100,
  "appliances": {
    "Emergency Light": {"power": 100, "on": true, "requested": true},
    "Computer": {"power": 300, "on": true, "requested": true},
    "Fan": {"power": 200, "on": true, "requested": true},
    "Water Pump": {"power": 500, "on": true, "requested": true},
    "AC": {"power": 800, "on": false, "requested": true, "condition": "shed"}
  }
}
```

## Testing

```bash
pytest
```

## Safety & Production Notes

- The Wokwi simulation models appliance circuits with LEDs and does **not** control real mains-powered hardware.
- Flask runs with `HOST=127.0.0.1` and `FLASK_DEBUG=false` by default. Use a WSGI server (e.g., `waitress` or `gunicorn`) and enable `MQTT_USE_TLS=true` + `API_TOKEN` before exposing the dashboard beyond localhost.
